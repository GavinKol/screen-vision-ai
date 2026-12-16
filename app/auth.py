import base64
import hashlib
import hmac
import os
import secrets
import time
from collections import defaultdict
from typing import Optional

from fastapi import HTTPException, Request, Response, status

COOKIE_NAME = "sv_session"
SESSION_TTL_SECONDS = 60 * 60 * 24 * 7  # 7 days
MAX_FAILED_ATTEMPTS = 8
LOCKOUT_WINDOW_SECONDS = 300  # 5 minutes

# Ephemeral fallback secret if SESSION_SECRET is not set in local dev
_FALLBACK_SECRET = secrets.token_hex(32)
_failed_attempts: dict[str, list[float]] = defaultdict(list)


def get_session_secret() -> bytes:
    secret = os.getenv("SESSION_SECRET", "").strip() or _FALLBACK_SECRET
    return secret.encode("utf-8")


def get_configured_credentials() -> tuple[str, str]:
    username = os.getenv("APP_USERNAME", "admin").strip() or "admin"
    password = os.getenv("APP_PASSWORD", "").strip()
    return username, password


def is_password_configured() -> bool:
    _, password = get_configured_credentials()
    return bool(password)


def get_client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        # Render appends the connecting client IP safely
        parts = [p.strip() for p in forwarded.split(",") if p.strip()]
        if parts:
            return parts[-1]
    return request.client.host if request.client else "unknown"


def check_rate_limit(ip: str) -> None:
    now = time.monotonic()
    recent = [t for t in _failed_attempts[ip] if now - t < LOCKOUT_WINDOW_SECONDS]
    _failed_attempts[ip] = recent
    if len(recent) >= MAX_FAILED_ATTEMPTS:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed login attempts. Please wait 5 minutes and try again.",
        )


def record_failed_attempt(ip: str) -> None:
    _failed_attempts[ip].append(time.monotonic())


def clear_failed_attempts(ip: str) -> None:
    _failed_attempts.pop(ip, None)


def create_session_token(username: str) -> str:
    expires = int(time.time()) + SESSION_TTL_SECONDS
    user_b64 = base64.urlsafe_b64encode(username.encode("utf-8")).decode("ascii")
    payload = f"{user_b64}.{expires}"
    sig = hmac.new(get_session_secret(), payload.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def verify_session_token(token: Optional[str]) -> Optional[str]:
    if not token:
        return None
    parts = token.split(".")
    if len(parts) != 3:
        return None
    user_b64, expires_str, provided_sig = parts
    payload = f"{user_b64}.{expires_str}"
    expected_sig = hmac.new(
        get_session_secret(), payload.encode("ascii"), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(provided_sig, expected_sig):
        return None
    try:
        expires = int(expires_str)
        if time.time() > expires:
            return None
        username = base64.urlsafe_b64decode(user_b64.encode("ascii")).decode("utf-8")
        return username
    except Exception:
        return None


def verify_credentials(username: str, password: str) -> bool:
    expected_user, expected_pass = get_configured_credentials()
    if not expected_pass:
        return False
    user_ok = hmac.compare_digest(username.strip().encode("utf-8"), expected_user.encode("utf-8"))
    pass_ok = hmac.compare_digest(password.encode("utf-8"), expected_pass.encode("utf-8"))
    return user_ok and pass_ok


def set_session_cookie(response: Response, request: Request, token: str) -> None:
    is_https = (
        request.url.scheme == "https"
        or request.headers.get("x-forwarded-proto", "").lower() == "https"
    )
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        samesite="lax",
        secure=is_https,
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(key=COOKIE_NAME, path="/")


def require_user(request: Request) -> str:
    # Support session cookie for browser UI
    token = request.cookies.get(COOKIE_NAME)
    username = verify_session_token(token)
    if username:
        return username

    # Optional: Also allow X-App-Password header for programmatic API/webhook calls
    api_secret = request.headers.get("x-app-password", "")
    _, expected_pass = get_configured_credentials()
    if api_secret and expected_pass and hmac.compare_digest(api_secret, expected_pass):
        return "api-client"

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authentication required. Please log in.",
    )
