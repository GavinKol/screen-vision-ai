import json
import os
import re
import time
from dataclasses import dataclass
from typing import Any, AsyncIterator, Optional

import httpx

GEMINI_CURRENT_MODELS = [
    "gemini-4-hydrogen",
    "gemini-3.5-flash-lite",
    "gemini-4-neon",
    "gemini-4-carbon",
]

DEFAULT_SYSTEM_PROMPT = (
    "You are a fast, sharp real-time Screen Vision Assistant. "
    "The user is sharing their screen with you from their browser. "
    "Examine the shared screen image carefully—read exact code, UI text, charts, errors, or questions visible on screen—"
    "and answer directly, clearly, and concisely. Use markdown and code blocks where helpful."
)


def mask_key(raw: str) -> str:
    clean = raw.strip()
    if len(clean) <= 10:
        return clean[:2] + "••••" + clean[-2:]
    return f"{clean[:6]}••••{clean[-4:]}"


def parse_key_list(raw: str) -> list[str]:
    if not raw:
        return []
    tokens = re.split(r"[,;\s\r\n]+", raw.strip())
    keys: list[str] = []
    seen: set[str] = set()
    for token in tokens:
        cleaned = token.strip().strip("\"'")
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            keys.append(cleaned)
    return keys


@dataclass
class KeySlot:
    slot_id: str
    provider: str  # "gemini" | "openrouter"
    api_key: str
    source: str = "env"  # "env" | "runtime"
    in_flight: int = 0
    cooldown_until: float = 0.0
    total_requests: int = 0
    total_failures: int = 0
    last_latency_ms: Optional[int] = None
    last_error: Optional[str] = None

    @property
    def masked(self) -> str:
        return mask_key(self.api_key)

    def is_healthy(self, now: Optional[float] = None) -> bool:
        t = time.monotonic() if now is None else now
        return t >= self.cooldown_until

    def cooldown_remaining_s(self, now: Optional[float] = None) -> int:
        t = time.monotonic() if now is None else now
        rem = self.cooldown_until - t
        return max(0, int(round(rem)))

    def to_public_dict(self) -> dict[str, Any]:
        now = time.monotonic()
        return {
            "slot_id": self.slot_id,
            "provider": self.provider,
            "masked": self.masked,
            "source": self.source,
            "healthy": self.is_healthy(now),
            "in_flight": self.in_flight,
            "cooldown_remaining_s": self.cooldown_remaining_s(now),
            "total_requests": self.total_requests,
            "total_failures": self.total_failures,
            "last_latency_ms": self.last_latency_ms,
            "last_error": self.last_error,
        }


class MultiKeyPool:
    """
    Zero-delay async key pool with warm HTTP keep-alive connections,
    least-busy round-robin dispatch, and instant failover on 429 / 5xx errors.
    """

    def __init__(self) -> None:
        self.slots: list[KeySlot] = []
        self._rr_cursor: int = 0
        self._slot_counter: int = 0
        self._client: Optional[httpx.AsyncClient] = None
        self._cached_models: list[str] = []
        self._models_cached_at: float = 0.0

    async def startup(self) -> None:
        self._client = httpx.AsyncClient(
            limits=httpx.Limits(
                max_keepalive_connections=24,
                max_connections=64,
                keepalive_expiry=90.0,
            ),
            timeout=httpx.Timeout(connect=8.0, read=75.0, write=20.0, pool=5.0),
        )
        self.reload_env_keys()

    async def shutdown(self) -> None:
        if self._client:
            await self._client.aclose()
            self._client = None

    def reload_env_keys(self) -> None:
        gemini_raw = ",".join(
            filter(
                None,
                [
                    os.getenv("GEMINI_API_KEYS", ""),
                    os.getenv("GEMINI_API_KEY", ""),
                ],
            )
        )
        openrouter_raw = ",".join(
            filter(
                None,
                [
                    os.getenv("OPENROUTER_API_KEYS", ""),
                    os.getenv("OPENROUTER_API_KEY", ""),
                ],
            )
        )

        existing_keys = {s.api_key for s in self.slots}
        for key in parse_key_list(gemini_raw):
            if key not in existing_keys:
                self._slot_counter += 1
                self.slots.append(
                    KeySlot(
                        slot_id=f"gemini-{self._slot_counter}",
                        provider="gemini",
                        api_key=key,
                        source="env",
                    )
                )
                existing_keys.add(key)

        for key in parse_key_list(openrouter_raw):
            if key not in existing_keys:
                self._slot_counter += 1
                self.slots.append(
                    KeySlot(
                        slot_id=f"openrouter-{self._slot_counter}",
                        provider="openrouter",
                        api_key=key,
                        source="env",
                    )
                )
                existing_keys.add(key)

    def add_runtime_keys(self, raw_keys: str, provider: str = "gemini") -> int:
        provider = "openrouter" if provider == "openrouter" else "gemini"
        existing = {s.api_key for s in self.slots}
        added = 0
        for key in parse_key_list(raw_keys):
            if key not in existing:
                self._slot_counter += 1
                self.slots.append(
                    KeySlot(
                        slot_id=f"{provider}-{self._slot_counter}",
                        provider=provider,
                        api_key=key,
                        source="runtime",
                    )
                )
                existing.add(key)
                added += 1
        self._models_cached_at = 0.0
        return added

    def remove_slot(self, slot_id: str) -> bool:
        before = len(self.slots)
        self.slots = [s for s in self.slots if s.slot_id != slot_id]
        return len(self.slots) < before

    def reset_cooldowns(self) -> None:
        for slot in self.slots:
            slot.cooldown_until = 0.0
            slot.last_error = None

    def pick_candidates(self) -> list[KeySlot]:
        n = len(self.slots)
        if n == 0:
            return []

        start = self._rr_cursor % n
        self._rr_cursor = (self._rr_cursor + 1) % max(1, n)

        ordered = [self.slots[(start + i) % n] for i in range(n)]
        now = time.monotonic()

        # Healthy keys first, sorted by lowest active in_flight count while preserving round-robin tie-break
        healthy = [
            (idx, slot) for idx, slot in enumerate(ordered) if slot.is_healthy(now)
        ]
        healthy.sort(key=lambda pair: (pair[1].in_flight, pair[0]))

        # Cooling-down keys as emergency tail (soonest recovery first) so requests never dead-end unnecessarily
        cooling = [slot for slot in ordered if not slot.is_healthy(now)]
        cooling.sort(key=lambda s: s.cooldown_until)

        return [slot for _, slot in healthy] + cooling

    def status_summary(self) -> dict[str, Any]:
        now = time.monotonic()
        healthy_count = sum(1 for s in self.slots if s.is_healthy(now))
        return {
            "total_keys": len(self.slots),
            "healthy_keys": healthy_count,
            "default_gemini_model": os.getenv("GEMINI_MODEL", "gemini-4-hydrogen").strip()
            or "gemini-4-hydrogen",
            "default_openrouter_model": os.getenv(
                "OPENROUTER_MODEL", "google/gemini-4-hydrogen"
            ).strip()
            or "google/gemini-4-hydrogen",
            "slots": [s.to_public_dict() for s in self.slots],
        }

    async def list_available_models(self) -> list[str]:
        now = time.monotonic()
        if self._cached_models and (now - self._models_cached_at) < 300:
            return self._cached_models

        configured_default = (
            os.getenv("GEMINI_MODEL", "gemini-4-hydrogen").strip() or "gemini-4-hydrogen"
        )
        preferred_order: list[str] = [configured_default]
        for candidate in GEMINI_CURRENT_MODELS:
            if candidate not in preferred_order:
                preferred_order.append(candidate)

        self._cached_models = preferred_order
        self._models_cached_at = now
        return self._cached_models

    async def stream_vision(
        self,
        prompt: str,
        history: list[dict[str, str]],
        image_b64: Optional[str] = None,
        image_mime: str = "image/jpeg",
        model_override: Optional[str] = None,
        system_prompt: str = DEFAULT_SYSTEM_PROMPT,
    ) -> AsyncIterator[dict[str, Any]]:
        if not self._client:
            raise RuntimeError("HTTP client is not initialized.")

        candidates = self.pick_candidates()
        if not candidates:
            yield {
                "type": "error",
                "message": (
                    "No API keys configured yet. Add GEMINI_API_KEYS in Render Environment Variables "
                    "(or click 'API Keys' in the top bar to add keys immediately)."
                ),
            }
            return

        errors_seen: list[str] = []

        for slot in candidates:
            slot.in_flight += 1
            slot.total_requests += 1
            t_start = time.monotonic()
            try:
                if slot.provider == "gemini":
                    success = False
                    async for event in self._stream_gemini_slot(
                        slot=slot,
                        prompt=prompt,
                        history=history,
                        image_b64=image_b64,
                        image_mime=image_mime,
                        model_override=model_override,
                        system_prompt=system_prompt,
                        t_start=t_start,
                        errors_seen=errors_seen,
                    ):
                        success = True
                        yield event
                    if success:
                        return
                else:
                    success = False
                    async for event in self._stream_openrouter_slot(
                        slot=slot,
                        prompt=prompt,
                        history=history,
                        image_b64=image_b64,
                        image_mime=image_mime,
                        model_override=model_override,
                        system_prompt=system_prompt,
                        t_start=t_start,
                        errors_seen=errors_seen,
                    ):
                        success = True
                        yield event
                    if success:
                        return
            finally:
                slot.in_flight = max(0, slot.in_flight - 1)

        summary = " | ".join(errors_seen[-3:]) if errors_seen else "All configured keys failed."
        yield {
            "type": "error",
            "message": f"All {len(candidates)} API key(s) failed or hit limits. Details: {summary}",
        }

    def _mark_slot_failure(
        self, slot: KeySlot, status_code: Optional[int], reason: str, retry_after: Optional[str] = None
    ) -> None:
        slot.total_failures += 1
        slot.last_error = reason[:160]
        now = time.monotonic()

        cooldown = 15.0
        if retry_after and retry_after.isdigit():
            cooldown = min(120.0, max(5.0, float(retry_after)))
        elif status_code == 429:
            cooldown = 35.0
        elif status_code in (401, 403):
            cooldown = 300.0
        elif status_code and status_code >= 500:
            cooldown = 15.0

        slot.cooldown_until = now + cooldown

    async def _stream_gemini_slot(
        self,
        slot: KeySlot,
        prompt: str,
        history: list[dict[str, str]],
        image_b64: Optional[str],
        image_mime: str,
        model_override: Optional[str],
        system_prompt: str,
        t_start: float,
        errors_seen: list[str],
    ) -> AsyncIterator[dict[str, Any]]:
        assert self._client is not None

        primary_model = (
            (model_override or "").strip()
            or os.getenv("GEMINI_MODEL", "gemini-4-hydrogen").strip()
            or "gemini-4-hydrogen"
        )
        # Never send deprecated 1.5 / 2.0 / 2.5 models; substitute gemini-4-hydrogen automatically
        if any(dep in primary_model for dep in ("gemini-2.5", "gemini-2.0", "gemini-1.5", "gemini-4-argon")):
            primary_model = "gemini-4-hydrogen"

        models_to_try = [primary_model] + [
            m for m in ("gemini-4-hydrogen", "gemini-3.5-flash-lite") if m != primary_model
        ]

        current_content: list[dict[str, Any]] = []
        if image_b64:
            current_content.append(
                {
                    "type": "image",
                    "mime_type": image_mime or "image/jpeg",
                    "data": image_b64,
                }
            )
        current_content.append({"type": "text", "text": prompt})

        # Build Interactions API input (stateless steps when history is present, content list on first turn)
        clean_history = [
            turn for turn in history[-12:] if (turn.get("text") or "").strip()
        ]
        if clean_history:
            steps_input: list[dict[str, Any]] = []
            for turn in clean_history:
                step_type = "model_output" if turn.get("role") == "assistant" else "user_input"
                steps_input.append(
                    {
                        "type": step_type,
                        "content": [{"type": "text", "text": turn["text"].strip()}],
                    }
                )
            steps_input.append({"type": "user_input", "content": current_content})
            interaction_input: Any = steps_input
        else:
            interaction_input = current_content

        url = "https://generativelanguage.googleapis.com/v1/interactions"

        for model_name in models_to_try:
            payload: dict[str, Any] = {
                "model": model_name,
                "system_instruction": system_prompt,
                "input": interaction_input,
                "stream": True,
                "store": False,
                "generation_config": {
                    # Low thinking effort keeps real-time screen answers snappy; no deprecated temperature param
                    "thinking_level": "low",
                },
            }
            try:
                async with self._client.stream(
                    "POST",
                    url,
                    headers={
                        "x-goog-api-key": slot.api_key,
                        "Content-Type": "application/json",
                        "Accept": "text/event-stream",
                        "Api-Revision": "2026-05-20",
                    },
                    json=payload,
                ) as resp:
                    if resp.status_code == 404:
                        continue

                    if resp.status_code != 200:
                        err_body = (await resp.aread()).decode("utf-8", errors="replace")
                        short_err = self._extract_error_message(resp.status_code, err_body)
                        if resp.status_code == 400 and "API_KEY_INVALID" not in err_body:
                            errors_seen.append(f"{slot.slot_id}: {short_err}")
                            return
                        self._mark_slot_failure(
                            slot,
                            resp.status_code,
                            short_err,
                            resp.headers.get("retry-after"),
                        )
                        errors_seen.append(f"{slot.slot_id} ({resp.status_code}): {short_err}")
                        return  # Instantly fail over to next key slot!

                    connect_ms = int((time.monotonic() - t_start) * 1000)
                    slot.cooldown_until = 0.0
                    slot.last_error = None
                    slot.last_latency_ms = connect_ms

                    yield {
                        "type": "meta",
                        "slot_id": slot.slot_id,
                        "masked": slot.masked,
                        "provider": "gemini",
                        "model": model_name,
                        "connect_ms": connect_ms,
                    }

                    emitted_any = False
                    async for line in resp.aiter_lines():
                        if not line or not line.startswith("data:"):
                            continue
                        data_str = line[5:].strip()
                        if not data_str or data_str == "[DONE]":
                            continue
                        try:
                            chunk = json.loads(data_str)
                        except json.JSONDecodeError:
                            continue

                        event_type = chunk.get("event_type")
                        if event_type == "step.delta":
                            delta = chunk.get("delta", {})
                            if delta.get("type") == "text":
                                text_piece = delta.get("text")
                                if text_piece:
                                    emitted_any = True
                                    yield {"type": "delta", "text": text_piece}
                        elif event_type == "error":
                            err_msg = chunk.get("error", {}).get("message", "Stream error")
                            yield {"type": "error", "message": err_msg}
                            return

                    total_ms = int((time.monotonic() - t_start) * 1000)
                    slot.last_latency_ms = total_ms
                    if not emitted_any:
                        yield {
                            "type": "delta",
                            "text": "_(No text returned by model for this frame/prompt.)_",
                        }
                    yield {"type": "done", "total_ms": total_ms}
                    return

            except httpx.HTTPError as exc:
                reason = f"Network error: {exc.__class__.__name__}"
                self._mark_slot_failure(slot, None, reason)
                errors_seen.append(f"{slot.slot_id}: {reason}")
                return

        errors_seen.append(f"{slot.slot_id}: No compatible Gemini 4 model found (404).")

    async def _stream_openrouter_slot(
        self,
        slot: KeySlot,
        prompt: str,
        history: list[dict[str, str]],
        image_b64: Optional[str],
        image_mime: str,
        model_override: Optional[str],
        system_prompt: str,
        t_start: float,
        errors_seen: list[str],
    ) -> AsyncIterator[dict[str, Any]]:
        assert self._client is not None

        default_or_model = (
            os.getenv("OPENROUTER_MODEL", "google/gemini-4-hydrogen").strip()
            or "google/gemini-4-hydrogen"
        )
        model_name = default_or_model
        if model_override and "/" in model_override:
            model_name = model_override

        messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
        for turn in history[-12:]:
            role = "assistant" if turn.get("role") == "assistant" else "user"
            text = (turn.get("text") or "").strip()
            if text:
                messages.append({"role": role, "content": text})

        if image_b64:
            data_url = f"data:{image_mime or 'image/jpeg'};base64,{image_b64}"
            messages.append(
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": data_url}},
                        {"type": "text", "text": prompt},
                    ],
                }
            )
        else:
            messages.append({"role": "user", "content": prompt})

        try:
            async with self._client.stream(
                "POST",
                "https://openrouter.ai/api/v1/chat/completions",
                headers={
                    "Authorization": f"Bearer {slot.api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": model_name,
                    "messages": messages,
                    "stream": True,
                    "temperature": 0.35,
                },
            ) as resp:
                if resp.status_code != 200:
                    err_body = (await resp.aread()).decode("utf-8", errors="replace")
                    short_err = self._extract_error_message(resp.status_code, err_body)
                    self._mark_slot_failure(
                        slot,
                        resp.status_code,
                        short_err,
                        resp.headers.get("retry-after"),
                    )
                    errors_seen.append(f"{slot.slot_id} ({resp.status_code}): {short_err}")
                    return

                connect_ms = int((time.monotonic() - t_start) * 1000)
                slot.cooldown_until = 0.0
                slot.last_error = None
                slot.last_latency_ms = connect_ms

                yield {
                    "type": "meta",
                    "slot_id": slot.slot_id,
                    "masked": slot.masked,
                    "provider": "openrouter",
                    "model": model_name,
                    "connect_ms": connect_ms,
                }

                async for line in resp.aiter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if not data_str or data_str == "[DONE]":
                        continue
                    try:
                        chunk = json.loads(data_str)
                    except json.JSONDecodeError:
                        continue
                    choices = chunk.get("choices", [])
                    if choices:
                        delta_text = choices[0].get("delta", {}).get("content")
                        if delta_text:
                            yield {"type": "delta", "text": delta_text}

                total_ms = int((time.monotonic() - t_start) * 1000)
                slot.last_latency_ms = total_ms
                yield {"type": "done", "total_ms": total_ms}
        except httpx.HTTPError as exc:
            reason = f"Network error: {exc.__class__.__name__}"
            self._mark_slot_failure(slot, None, reason)
            errors_seen.append(f"{slot.slot_id}: {reason}")

    @staticmethod
    def _extract_error_message(status_code: int, raw_body: str) -> str:
        try:
            parsed = json.loads(raw_body)
            if isinstance(parsed, dict) and "error" in parsed:
                err = parsed["error"]
                if isinstance(err, dict) and err.get("message"):
                    return str(err["message"])
                return str(err)
        except Exception:
            pass
        snippet = raw_body.strip().replace("\n", " ")[:120]
        return snippet or f"HTTP {status_code}"
