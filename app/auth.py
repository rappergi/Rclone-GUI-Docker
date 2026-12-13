import hashlib
import hmac
import secrets
import time
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException, Request, status

from app.config import APP_PASSWORD, DEFAULT_SESSION_TIMEOUT_MINUTES, SECRET_KEY
from app.database import get_all_settings

COOKIE_NAME = "rclone_pi_session"
COOKIE_MAX_AGE_SECONDS = 30 * 24 * 3600

# Chống Brute-Force mật khẩu đăng nhập: tối đa 5 lần sai trong 5 phút -> khóa IP 5 phút
MAX_LOGIN_ATTEMPTS = 5
LOGIN_WINDOW_SECONDS = 300
LOCKOUT_SECONDS = 300

_FAILED_LOGINS: Dict[str, List[float]] = {}
_LOCKED_IPS: Dict[str, float] = {}

# Danh sách chữ ký phiên đã chủ động bấm Đăng xuất (thu hồi phía server trước hạn)
_REVOKED_SIGS: Dict[str, int] = {}


def is_auth_enabled() -> bool:
    return bool(APP_PASSWORD)


def get_client_ip(request: Request) -> str:
    xff = request.headers.get("x-forwarded-for", "").strip()
    if xff:
        return xff.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def check_login_rate_limit(client_ip: str) -> Tuple[bool, int]:
    """Kiểm tra xem IP có đang bị tạm khóa do nhập sai mật khẩu quá nhiều lần không."""
    now = time.time()
    locked_until = _LOCKED_IPS.get(client_ip)
    if locked_until:
        if now < locked_until:
            return False, int(locked_until - now) + 1
        _LOCKED_IPS.pop(client_ip, None)
    return True, 0


def record_login_failure(client_ip: str) -> Optional[int]:
    """Ghi nhận 1 lần đăng nhập thất bại; trả về số giây bị khóa nếu vượt ngưỡng."""
    now = time.time()
    recent = [ts for ts in _FAILED_LOGINS.get(client_ip, []) if now - ts < LOGIN_WINDOW_SECONDS]
    recent.append(now)
    if len(recent) >= MAX_LOGIN_ATTEMPTS:
        _LOCKED_IPS[client_ip] = now + LOCKOUT_SECONDS
        _FAILED_LOGINS.pop(client_ip, None)
        return LOCKOUT_SECONDS
    _FAILED_LOGINS[client_ip] = recent
    return None


def clear_login_failures(client_ip: str) -> None:
    _FAILED_LOGINS.pop(client_ip, None)
    _LOCKED_IPS.pop(client_ip, None)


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
    """Tạo token phiên chứa thời điểm đăng nhập (issued_at) + nonce ngẫu nhiên được ký HMAC-SHA256."""
    issued_at = str(int(time.time()))
    nonce = secrets.token_hex(6)
    sig = hmac.new(
        SECRET_KEY.encode("utf-8"),
        f"iat:{issued_at}:{nonce}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"{issued_at}.{nonce}.{sig}"


def revoke_session_token(token: Optional[str]) -> None:
    """Thu hồi ngay lập tức hiệu lực của token trên server khi người dùng bấm Đăng xuất."""
    if not token:
        return
    parts = token.split(".")
    sig = parts[-1] if len(parts) in (2, 3) else ""
    if not sig:
        return
    now = int(time.time())
    # Dọn các chữ ký thu hồi đã quá cũ (> 31 ngày)
    expired_keys = [k for k, ts in _REVOKED_SIGS.items() if now - ts > COOKIE_MAX_AGE_SECONDS]
    for k in expired_keys:
        _REVOKED_SIGS.pop(k, None)
    _REVOKED_SIGS[sig] = now


def inspect_session_token(token: Optional[str]) -> Dict[str, Any]:
    timeout_min = get_session_timeout_minutes()
    if not is_auth_enabled():
        return {
            "valid": True,
            "timeout_minutes": timeout_min,
            "remaining_seconds": None,
            "expires_at": None,
        }

    invalid_resp = {
        "valid": False,
        "timeout_minutes": timeout_min,
        "remaining_seconds": 0,
        "expires_at": None,
    }

    if not token or "." not in token:
        return invalid_resp

    parts = token.split(".")
    if len(parts) == 3:
        issued_str, nonce, sig = parts
        payload_msg = f"iat:{issued_str}:{nonce}"
    elif len(parts) == 2:
        issued_str, sig = parts
        payload_msg = f"iat:{issued_str}"
    else:
        return invalid_resp

    if not issued_str.isdigit() or sig in _REVOKED_SIGS:
        return invalid_resp

    expected = hmac.new(
        SECRET_KEY.encode("utf-8"),
        payload_msg.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return invalid_resp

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
