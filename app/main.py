import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Request, Response, status
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.auth import (
    COOKIE_NAME,
    check_rate_limit,
    clear_failed_attempts,
    clear_session_cookie,
    create_session_token,
    get_client_ip,
    get_configured_credentials,
    is_password_configured,
    record_failed_attempt,
    require_user,
    set_session_cookie,
    verify_credentials,
    verify_session_token,
)
from app.key_pool import DEFAULT_SYSTEM_PROMPT, MultiKeyPool

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"

key_pool = MultiKeyPool()


@asynccontextmanager
async def lifespan(_: FastAPI):
    await key_pool.startup()
    yield
    await key_pool.shutdown()


app = FastAPI(
    title="Screen Vision AI",
    description="Authenticated browser screen-sharing AI assistant with zero-delay multi-key failover",
    version="1.0.0",
    lifespan=lifespan,
)


class LoginRequest(BaseModel):
    username: str
    password: str


class AddKeysRequest(BaseModel):
    keys: str = Field(..., min_length=5)
    provider: str = Field(default="gemini")


class ChatTurn(BaseModel):
    role: str
    text: str


class AnalyzeRequest(BaseModel):
    prompt: str = Field(..., min_length=1, max_length=12000)
    history: list[ChatTurn] = Field(default_factory=list)
    image_base64: Optional[str] = None
    image_mime: str = "image/jpeg"
    model: Optional[str] = None
    system_prompt: Optional[str] = None


@app.get("/api/health")
async def health_check():
    return {"ok": True, "service": "screen-vision-ai"}


@app.get("/api/auth/me")
async def auth_me(request: Request):
    token = request.cookies.get(COOKIE_NAME)
    username = verify_session_token(token)
    expected_user, _ = get_configured_credentials()
    return {
        "authenticated": bool(username),
        "username": username,
        "expected_username_hint": expected_user if not is_password_configured() else None,
        "password_configured": is_password_configured(),
    }


@app.post("/api/auth/login")
async def auth_login(body: LoginRequest, request: Request, response: Response):
    if not is_password_configured():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "APP_PASSWORD is not configured yet. Set APP_PASSWORD in your Render "
                "Environment Variables (or local .env file) and restart."
            ),
        )

    ip = get_client_ip(request)
    check_rate_limit(ip)

    if not verify_credentials(body.username, body.password):
        record_failed_attempt(ip)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password.",
        )

    clear_failed_attempts(ip)
    token = create_session_token(body.username.strip())
    set_session_cookie(response, request, token)
    return {"ok": True, "username": body.username.strip()}


@app.post("/api/auth/logout")
async def auth_logout(response: Response):
    clear_session_cookie(response)
    return {"ok": True}


@app.get("/api/pool/status")
async def pool_status(_: str = Depends(require_user)):
    return key_pool.status_summary()


@app.post("/api/pool/keys")
async def pool_add_keys(body: AddKeysRequest, _: str = Depends(require_user)):
    added = key_pool.add_runtime_keys(body.keys, provider=body.provider)
    return {"ok": True, "added": added, "pool": key_pool.status_summary()}


@app.delete("/api/pool/keys/{slot_id}")
async def pool_remove_key(slot_id: str, _: str = Depends(require_user)):
    removed = key_pool.remove_slot(slot_id)
    if not removed:
        raise HTTPException(status_code=404, detail="Key slot not found.")
    return {"ok": True, "pool": key_pool.status_summary()}


@app.post("/api/pool/reset-cooldowns")
async def pool_reset_cooldowns(_: str = Depends(require_user)):
    key_pool.reset_cooldowns()
    return {"ok": True, "pool": key_pool.status_summary()}


@app.get("/api/models")
async def get_models(_: str = Depends(require_user)):
    models = await key_pool.list_available_models()
    return {"models": models}


@app.post("/api/analyze/stream")
async def analyze_stream(body: AnalyzeRequest, _: str = Depends(require_user)):
    clean_b64 = body.image_base64
    image_mime = body.image_mime or "image/jpeg"
    if clean_b64 and clean_b64.startswith("data:"):
        header, _, remainder = clean_b64.partition(",")
        clean_b64 = remainder
        if ";" in header and ":" in header:
            image_mime = header.split(":", 1)[1].split(";", 1)[0] or image_mime

    history_dicts = [{"role": t.role, "text": t.text} for t in body.history]
    sys_prompt = (body.system_prompt or "").strip() or DEFAULT_SYSTEM_PROMPT

    async def event_generator():
        async for event in key_pool.stream_vision(
            prompt=body.prompt,
            history=history_dicts,
            image_b64=clean_b64,
            image_mime=image_mime,
            model_override=body.model,
            system_prompt=sys_prompt,
        ):
            yield f"data: {json.dumps(event)}\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.post("/api/analyze")
async def analyze_json(body: AnalyzeRequest, _: str = Depends(require_user)):
    """Non-streaming JSON endpoint for webhooks or external scripts."""
    clean_b64 = body.image_base64
    image_mime = body.image_mime or "image/jpeg"
    if clean_b64 and clean_b64.startswith("data:"):
        header, _, remainder = clean_b64.partition(",")
        clean_b64 = remainder
        if ";" in header and ":" in header:
            image_mime = header.split(":", 1)[1].split(";", 1)[0] or image_mime

    history_dicts = [{"role": t.role, "text": t.text} for t in body.history]
    sys_prompt = (body.system_prompt or "").strip() or DEFAULT_SYSTEM_PROMPT

    meta_info: dict = {}
    chunks: list[str] = []
    total_ms: Optional[int] = None

    async for event in key_pool.stream_vision(
        prompt=body.prompt,
        history=history_dicts,
        image_b64=clean_b64,
        image_mime=image_mime,
        model_override=body.model,
        system_prompt=sys_prompt,
    ):
        etype = event.get("type")
        if etype == "meta":
            meta_info = event
        elif etype == "delta":
            chunks.append(event.get("text", ""))
        elif etype == "done":
            total_ms = event.get("total_ms")
        elif etype == "error":
            raise HTTPException(status_code=502, detail=event.get("message", "AI gateway error"))

    return {
        "ok": True,
        "reply": "".join(chunks),
        "slot_id": meta_info.get("slot_id"),
        "provider": meta_info.get("provider"),
        "model": meta_info.get("model"),
        "total_ms": total_ms,
    }


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
async def index():
    return FileResponse(
        STATIC_DIR / "index.html",
        headers={"Cache-Control": "no-cache"},
    )
