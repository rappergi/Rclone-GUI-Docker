import hashlib
import hmac
import time
from typing import Optional

from fastapi import HTTPException, Request, status

from app.config import APP_PASSWORD, SECRET_KEY

COOKIE_NAME = "rclone_pi_session"
SESSION_TTL_SECONDS = 30 * 24 * 3600  # 30 ngày


def is_auth_enabled() -> bool:
    return bool(APP_PASSWORD)


def verify_password(candidate: str) -> bool:
    if not is_auth_enabled():
        return True
    return hmac.compare_digest(candidate.encode("utf-8"), APP_PASSWORD.encode("utf-8"))


def create_session_token() -> str:
    expires = str(int(time.time()) + SESSION_TTL_SECONDS)
    sig = hmac.new(
        SECRET_KEY.encode("utf-8"),
        f"admin:{expires}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"{expires}.{sig}"


def verify_session_token(token: Optional[str]) -> bool:
    if not is_auth_enabled():
        return True
    if not token or "." not in token:
        return False
    expires_str, sig = token.split(".", 1)
    if not expires_str.isdigit():
        return False
    if int(expires_str) < int(time.time()):
        return False
    expected = hmac.new(
        SECRET_KEY.encode("utf-8"),
        f"admin:{expires_str}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(sig, expected)


def require_auth(request: Request) -> None:
    if not is_auth_enabled():
        return
    token = request.cookies.get(COOKIE_NAME)
    if not verify_session_token(token):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Phiên đăng nhập không hợp lệ hoặc đã hết hạn.",
        )
