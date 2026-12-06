import hashlib
import hmac
import time
from typing import Any, Dict, Optional

from fastapi import HTTPException, Request, status

from app.config import APP_PASSWORD, DEFAULT_SESSION_TIMEOUT_MINUTES, SECRET_KEY
from app.database import get_all_settings

COOKIE_NAME = "rclone_pi_session"
# Đặt max_age của cookie đủ rộng (30 ngày) để quyền hết hạn thực tế được quyết định linh hoạt bởi cài đặt trên Web
COOKIE_MAX_AGE_SECONDS = 30 * 24 * 3600


def is_auth_enabled() -> bool:
    return bool(APP_PASSWORD)


def get_session_timeout_minutes() -> int:
    try:
        settings = get_all_settings()
        val = int(float(settings.get("session_timeout_minutes", str(DEFAULT_SESSION_TIMEOUT_MINUTES))))
        return max(1, min(43200, val))
    except Exception:
        return max(1, DEFAULT_SESSION_TIMEOUT_MINUTES)


def verify_password(candidate: str) -> bool:
    if not is_auth_enabled():
        return True
    return hmac.compare_digest(candidate.encode("utf-8"), APP_PASSWORD.encode("utf-8"))


def create_session_token() -> str:
    """Tạo token phiên chứa thời điểm đăng nhập (issued_at) được ký HMAC-SHA256."""
    issued_at = str(int(time.time()))
    sig = hmac.new(
        SECRET_KEY.encode("utf-8"),
        f"iat:{issued_at}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"{issued_at}.{sig}"


def inspect_session_token(token: Optional[str]) -> Dict[str, Any]:
    timeout_min = get_session_timeout_minutes()
    if not is_auth_enabled():
        return {
            "valid": True,
            "timeout_minutes": timeout_min,
            "remaining_seconds": None,
            "expires_at": None,
        }

    if not token or "." not in token:
        return {
            "valid": False,
            "timeout_minutes": timeout_min,
            "remaining_seconds": 0,
            "expires_at": None,
        }

    issued_str, sig = token.split(".", 1)
    if not issued_str.isdigit():
        return {
            "valid": False,
            "timeout_minutes": timeout_min,
            "remaining_seconds": 0,
            "expires_at": None,
        }

    expected = hmac.new(
        SECRET_KEY.encode("utf-8"),
        f"iat:{issued_str}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return {
            "valid": False,
            "timeout_minutes": timeout_min,
            "remaining_seconds": 0,
            "expires_at": None,
        }

    issued_at = int(issued_str)
    expires_at = issued_at + (timeout_min * 60)
    remaining = expires_at - int(time.time())
    if remaining <= 0:
        return {
            "valid": False,
            "timeout_minutes": timeout_min,
            "remaining_seconds": 0,
            "expires_at": expires_at,
        }

    return {
        "valid": True,
        "timeout_minutes": timeout_min,
        "remaining_seconds": remaining,
        "expires_at": expires_at,
    }


def verify_session_token(token: Optional[str]) -> bool:
    return bool(inspect_session_token(token)["valid"])


def require_auth(request: Request) -> None:
    if not is_auth_enabled():
        return
    token = request.cookies.get(COOKIE_NAME)
    if not verify_session_token(token):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Phiên đăng nhập đã hết hạn, vui lòng đăng nhập lại.",
        )
