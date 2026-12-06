import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Generator, List, Optional

from app.config import DB_PATH, DEFAULT_SA_DAILY_LIMIT_GB, ensure_directories


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def get_db() -> Generator[sqlite3.Connection, None, None]:
    ensure_directories()
    conn = sqlite3.connect(str(DB_PATH), timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    with get_db() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS service_accounts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                filename TEXT UNIQUE NOT NULL,
                name TEXT NOT NULL,
                client_email TEXT NOT NULL,
                project_id TEXT DEFAULT '',
                private_key_id TEXT DEFAULT '',
                enabled INTEGER DEFAULT 1,
                cooldown_until TEXT DEFAULT NULL,
                last_used_at TEXT DEFAULT NULL,
                last_error TEXT DEFAULT NULL,
                total_bytes_uploaded INTEGER DEFAULT 0,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS sa_usage_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sa_id INTEGER NOT NULL,
                job_id INTEGER DEFAULT NULL,
                bytes_uploaded INTEGER NOT NULL,
                recorded_at TEXT NOT NULL,
                FOREIGN KEY (sa_id) REFERENCES service_accounts(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_sa_usage_recorded
                ON sa_usage_log(sa_id, recorded_at);

            CREATE TABLE IF NOT EXISTS shared_drives (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                discovered_by_sa TEXT DEFAULT '',
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS sync_jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                source_path TEXT NOT NULL,
                shared_drive_id TEXT NOT NULL,
                shared_drive_name TEXT DEFAULT '',
                dest_path TEXT DEFAULT '',
                sync_mode TEXT DEFAULT 'copy',
                cron_expr TEXT DEFAULT '',
                enabled INTEGER DEFAULT 1,
                bwlimit TEXT DEFAULT '',
                transfers INTEGER DEFAULT 4,
                chunk_size TEXT DEFAULT '32M',
                exclude_patterns TEXT DEFAULT '',
                last_run_at TEXT DEFAULT NULL,
                last_status TEXT DEFAULT 'idle',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS job_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id INTEGER NOT NULL,
                job_name TEXT NOT NULL,
                trigger_type TEXT DEFAULT 'manual',
                status TEXT NOT NULL,
                started_at TEXT NOT NULL,
                finished_at TEXT DEFAULT NULL,
                bytes_transferred INTEGER DEFAULT 0,
                files_transferred INTEGER DEFAULT 0,
                sa_rotations INTEGER DEFAULT 0,
                sa_used_list TEXT DEFAULT '[]',
                log_text TEXT DEFAULT '',
                error_message TEXT DEFAULT NULL,
                FOREIGN KEY (job_id) REFERENCES sync_jobs(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_job_runs_started
                ON job_runs(started_at DESC);

            CREATE TABLE IF NOT EXISTS app_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            """
        )

        # Khởi tạo cài đặt mặc định nếu chưa có
        defaults = {
            "sa_daily_limit_gb": str(DEFAULT_SA_DAILY_LIMIT_GB),
            "sa_cooldown_hours": "24",
            "telegram_enabled": "0",
            "telegram_bot_token": "",
            "telegram_chat_id": "",
            "notify_on_success": "1",
            "notify_on_rotation": "1",
            "notify_on_error": "1",
        }
        for k, v in defaults.items():
            conn.execute(
                "INSERT OR IGNORE INTO app_settings (key, value) VALUES (?, ?)",
                (k, v),
            )

        # Đánh dấu lại các phiên chạy bị treo nếu container từng mất điện đột ngột
        conn.execute(
            """
            UPDATE job_runs
            SET status = 'failed',
                finished_at = ?,
                error_message = 'Tiến trình bị gián đoạn do khởi động lại hệ thống/container.'
            WHERE status = 'running'
            """,
            (utc_now_iso(),),
        )
        conn.execute(
            "UPDATE sync_jobs SET last_status = 'failed' WHERE last_status = 'running'"
        )


def get_all_settings() -> Dict[str, str]:
    with get_db() as conn:
        rows = conn.execute("SELECT key, value FROM app_settings").fetchall()
        return {r["key"]: r["value"] for r in rows}


def update_settings(updates: Dict[str, Any]) -> Dict[str, str]:
    with get_db() as conn:
        for k, v in updates.items():
            conn.execute(
                "INSERT INTO app_settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (k, str(v)),
            )
    return get_all_settings()


def prune_old_usage_logs() -> None:
    cutoff = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
    with get_db() as conn:
        conn.execute("DELETE FROM sa_usage_log WHERE recorded_at < ?", (cutoff,))


def record_sa_usage(sa_id: int, bytes_uploaded: int, job_id: Optional[int] = None) -> None:
    if bytes_uploaded <= 0:
        return
    now = utc_now_iso()
    with get_db() as conn:
        conn.execute(
            "INSERT INTO sa_usage_log (sa_id, job_id, bytes_uploaded, recorded_at) VALUES (?, ?, ?, ?)",
            (sa_id, job_id, int(bytes_uploaded), now),
        )
        conn.execute(
            """
            UPDATE service_accounts
            SET total_bytes_uploaded = total_bytes_uploaded + ?,
                last_used_at = ?
            WHERE id = ?
            """,
            (int(bytes_uploaded), now, sa_id),
        )


def mark_sa_cooldown(sa_id: int, hours: float = 24.0, reason: str = "Chạm ngưỡng quota 24h") -> str:
    until = (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()
    with get_db() as conn:
        conn.execute(
            """
            UPDATE service_accounts
            SET cooldown_until = ?, last_error = ?, last_used_at = ?
            WHERE id = ?
            """,
            (until, reason, utc_now_iso(), sa_id),
        )
    return until


def list_service_accounts_with_usage() -> List[Dict[str, Any]]:
    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.isoformat()
    since_24h = (now_dt - timedelta(hours=24)).isoformat()
    settings = get_all_settings()
    limit_gb = float(settings.get("sa_daily_limit_gb", DEFAULT_SA_DAILY_LIMIT_GB) or 720)
    limit_bytes = int(limit_gb * (1024**3))

    with get_db() as conn:
        # Tự động gỡ trạng thái cooldown đã hết hạn
        conn.execute(
            """
            UPDATE service_accounts
            SET cooldown_until = NULL
            WHERE cooldown_until IS NOT NULL AND cooldown_until <= ?
            """,
            (now_iso,),
        )
        rows = conn.execute(
            """
            SELECT sa.*,
                   COALESCE((
                       SELECT SUM(u.bytes_uploaded)
                       FROM sa_usage_log u
                       WHERE u.sa_id = sa.id AND u.recorded_at >= ?
                   ), 0) AS bytes_24h
            FROM service_accounts sa
            ORDER BY sa.id ASC
            """,
            (since_24h,),
        ).fetchall()

    result: List[Dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        bytes_24h = int(item["bytes_24h"] or 0)
        in_cooldown = bool(item["cooldown_until"] and item["cooldown_until"] > now_iso)
        over_24h_limit = bytes_24h >= limit_bytes
        if not item["enabled"]:
            status = "disabled"
        elif in_cooldown or over_24h_limit:
            status = "cooldown"
        else:
            status = "ready"
        item["status"] = status
        item["limit_bytes_24h"] = limit_bytes
        item["usage_percent_24h"] = round(min(100.0, (bytes_24h / limit_bytes) * 100.0), 1) if limit_bytes > 0 else 0.0
        result.append(item)
    return result


def select_best_available_sa(exclude_ids: Optional[set[int]] = None) -> Optional[Dict[str, Any]]:
    """Chọn Service Account sẵn sàng có lượng upload 24h thấp nhất (cân bằng tải & tránh chạm trần)."""
    exclude_ids = exclude_ids or set()
    accounts = list_service_accounts_with_usage()
    candidates = [
        sa for sa in accounts
        if sa["status"] == "ready" and sa["id"] not in exclude_ids
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda x: (x["bytes_24h"], x["last_used_at"] or ""))
    return candidates[0]
