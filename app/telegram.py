import html
import logging
from typing import Optional, Tuple

import httpx

from app.database import get_all_settings

logger = logging.getLogger(__name__)


def format_bytes(num_bytes: float) -> str:
    units = ["B", "KB", "MB", "GB", "TB"]
    val = float(max(0.0, num_bytes))
    for unit in units:
        if val < 1024.0 or unit == "TB":
            return f"{val:.2f} {unit}" if unit not in ("B",) else f"{int(val)} B"
        val /= 1024.0
    return f"{val:.2f} TB"


async def send_telegram_raw(bot_token: str, chat_id: str, html_message: str) -> Tuple[bool, str]:
    if not bot_token or not chat_id:
        return False, "Thiếu Bot Token hoặc Chat ID."
    url = f"https://api.telegram.org/bot{bot_token.strip()}/sendMessage"
    payload = {
        "chat_id": chat_id.strip(),
        "text": html_message,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(url, json=payload)
            if resp.status_code == 200:
                return True, "Đã gửi thông báo Telegram thành công."
            return False, f"Telegram API trả lỗi ({resp.status_code}): {resp.text[:200]}"
    except Exception as exc:
        logger.warning("Telegram notification failed: %s", exc)
        return False, f"Không kết nối được Telegram: {exc}"


async def notify_event(event_type: str, title: str, lines: list[str]) -> None:
    """
    event_type: 'success' | 'rotation' | 'error'
    """
    settings = get_all_settings()
    if settings.get("telegram_enabled") != "1":
        return

    flag_map = {
        "success": "notify_on_success",
        "rotation": "notify_on_rotation",
        "error": "notify_on_error",
    }
    setting_key = flag_map.get(event_type)
    if setting_key and settings.get(setting_key) != "1":
        return

    token = settings.get("telegram_bot_token", "").strip()
    chat_id = settings.get("telegram_chat_id", "").strip()
    if not token or not chat_id:
        return

    icon = {"success": "✅", "rotation": "🔄", "error": "⚠️"}.get(event_type, "ℹ️")
    safe_title = html.escape(title)
    body = "\n".join(f"• {html.escape(line)}" for line in lines)
    text = f"<b>{icon} [Pi4 Rclone] {safe_title}</b>\n{body}"
    await send_telegram_raw(token, chat_id, text)
