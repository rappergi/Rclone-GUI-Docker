import json
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Generator, List, Optional

from app.config import (
    DB_PATH,
    DEFAULT_SA_DAILY_LIMIT_GB,
    DEFAULT_SESSION_TIMEOUT_MINUTES,
    HOST_SA_DIR,
    ensure_directories,
)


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
                last_files_count INTEGER DEFAULT NULL,
                last_bytes_total INTEGER DEFAULT NULL,
                stats_checked_at TEXT DEFAULT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS sync_jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                job_type TEXT DEFAULT 'local_to_drive',
                src_shared_drive_id TEXT DEFAULT '',
                src_shared_drive_name TEXT DEFAULT '',
                source_path TEXT NOT NULL,
                source_is_file INTEGER DEFAULT 0,
                shared_drive_id TEXT NOT NULL,
                shared_drive_name TEXT DEFAULT '',
                dest_path TEXT DEFAULT '',
                sync_mode TEXT DEFAULT 'copy',
                cron_expr TEXT DEFAULT '',
                enabled INTEGER DEFAULT 1,
                bwlimit TEXT DEFAULT '',
                transfers INTEGER DEFAULT 4,
                chunk_size TEXT DEFAULT '32M',
                tpslimit INTEGER DEFAULT 0,
                fast_list INTEGER DEFAULT 0,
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

        # Tự động nâng cấp schema cho các database đã tạo từ phiên bản trước
        existing_cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(sync_jobs)").fetchall()
        }
        migrations = [
            ("job_type", "TEXT DEFAULT 'local_to_drive'"),
            ("src_shared_drive_id", "TEXT DEFAULT ''"),
            ("src_shared_drive_name", "TEXT DEFAULT ''"),
            ("source_is_file", "INTEGER DEFAULT 0"),
            ("tpslimit", "INTEGER DEFAULT 0"),
            ("fast_list", "INTEGER DEFAULT 0"),
        ]
        for col_name, col_def in migrations:
            if col_name not in existing_cols:
                conn.execute(f"ALTER TABLE sync_jobs ADD COLUMN {col_name} {col_def}")

        existing_drive_cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(shared_drives)").fetchall()
        }
        drive_migrations = [
            ("last_files_count", "INTEGER DEFAULT NULL"),
            ("last_bytes_total", "INTEGER DEFAULT NULL"),
            ("stats_checked_at", "TEXT DEFAULT NULL"),
        ]
        for col_name, col_def in drive_migrations:
            if col_name not in existing_drive_cols:
                conn.execute(f"ALTER TABLE shared_drives ADD COLUMN {col_name} {col_def}")

        # Khởi tạo cài đặt mặc định nếu chưa có
        defaults = {
            "sa_daily_limit_gb": str(DEFAULT_SA_DAILY_LIMIT_GB),
            "sa_cooldown_hours": "24",
            "session_timeout_minutes": str(DEFAULT_SESSION_TIMEOUT_MINUTES),
            "max_concurrent_jobs": "2",
            "max_history_runs": "200",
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
            WHERE status IN ('running', 'queued')
            """,
            (utc_now_iso(),),
        )
        conn.execute(
            "UPDATE sync_jobs SET last_status = 'failed' WHERE last_status IN ('running', 'queued')"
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


def prune_job_runs_history() -> None:
    """Giữ lại tối đa max_history_runs bản ghi lịch sử đã kết thúc để SQLite luôn gọn nhẹ trên Pi."""
    settings = get_all_settings()
    try:
        keep_limit = max(20, min(5000, int(float(settings.get("max_history_runs", "200")))))
    except ValueError:
        keep_limit = 200
    with get_db() as conn:
        conn.execute(
            """
            DELETE FROM job_runs
            WHERE status NOT IN ('running', 'queued')
              AND id NOT IN (
                  SELECT id FROM job_runs
                  WHERE status NOT IN ('running', 'queued')
                  ORDER BY id DESC
                  LIMIT ?
              )
            """,
            (keep_limit,),
        )


def prune_old_usage_logs() -> None:
    cutoff = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
    with get_db() as conn:
        conn.execute("DELETE FROM sa_usage_log WHERE recorded_at < ?", (cutoff,))
    prune_job_runs_history()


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
        item["source"] = "host" if str(item["filename"]).startswith("host:") else "upload"
        item["limit_bytes_24h"] = limit_bytes
        item["usage_percent_24h"] = round(min(100.0, (bytes_24h / limit_bytes) * 100.0), 1) if limit_bytes > 0 else 0.0
        result.append(item)
    return result


def _natural_sort_key(path_obj: Path) -> List[Any]:
    parts_key: List[Any] = [len(path_obj.parts)]
    for seg in path_obj.parts:
        parts_key.extend(int(tok) if tok.isdigit() else tok.lower() for tok in re.split(r"(\d+)", seg))
    return parts_key


def get_host_sa_dir_info() -> Dict[str, Any]:
    base = HOST_SA_DIR.resolve()
    if not base.exists() or not base.is_dir():
        return {"mounted": False, "path": str(base), "json_count_root": 0, "subdirs": []}
    subdirs: List[str] = []
    json_count = 0
    try:
        for entry in sorted(base.iterdir(), key=_natural_sort_key):
            if entry.is_dir() and not entry.name.startswith("."):
                subdirs.append(entry.name)
            elif entry.is_file() and entry.suffix.lower() == ".json":
                json_count += 1
    except OSError:
        pass
    return {
        "mounted": True,
        "path": str(base),
        "json_count_root": json_count,
        "subdirs": subdirs,
    }


def scan_host_sa_directory(subpath: str = "", recursive: bool = False) -> Dict[str, Any]:
    """Quét và nạp tự động các file Service Account .json có sẵn trên Raspberry Pi (mount tại /host_sa)."""
    base = HOST_SA_DIR.resolve()
    clean_sub = subpath.strip().lstrip("/\\")
    target = (base / clean_sub).resolve() if clean_sub else base
    if target != base and base not in target.parents:
        raise ValueError("Thư mục con không hợp lệ.")
    if not target.exists() or not target.is_dir():
        return {"imported": 0, "updated": 0, "skipped": 0, "errors": []}

    iterator = target.rglob("*.json") if recursive else target.glob("*.json")
    json_files = sorted([p for p in iterator if p.is_file()], key=_natural_sort_key)

    imported = 0
    updated = 0
    skipped = 0
    errors: List[str] = []
    now = utc_now_iso()

    with get_db() as conn:
        existing_rows = conn.execute("SELECT id, filename, client_email FROM service_accounts").fetchall()
        by_email = {r["client_email"]: dict(r) for r in existing_rows}
        seen_emails_this_scan: set[str] = set()

        for jf in json_files:
            rel_posix = str(jf.relative_to(base)).replace("\\", "/")
            try:
                if jf.stat().st_size > 512 * 1024:
                    skipped += 1
                    continue
                data = json.loads(jf.read_text(encoding="utf-8"))
            except Exception:
                errors.append(f"{rel_posix}: File JSON lỗi định dạng.")
                continue

            if data.get("type") != "service_account" or not data.get("client_email") or not data.get("private_key"):
                skipped += 1
                continue

            client_email = str(data["client_email"]).strip()
            if client_email in seen_emails_this_scan:
                skipped += 1
                continue
            seen_emails_this_scan.add(client_email)
            project_id = str(data.get("project_id") or "").strip()
            private_key_id = str(data.get("private_key_id") or "").strip()
            host_ref = f"host:{rel_posix}"
            display_name = jf.stem if "/" not in rel_posix else rel_posix[:-5]

            existing = by_email.get(client_email)
            if existing:
                # Nếu trước đó đã là host SA thì cập nhật lại đường dẫn/metadata mới nhất
                if str(existing["filename"]).startswith("host:"):
                    conn.execute(
                        """
                        UPDATE service_accounts
                        SET filename = ?, name = ?, project_id = ?, private_key_id = ?
                        WHERE id = ?
                        """,
                        (host_ref, display_name, project_id, private_key_id, existing["id"]),
                    )
                    updated += 1
                else:
                    skipped += 1
            else:
                cur = conn.execute(
                    """
                    INSERT INTO service_accounts
                        (filename, name, client_email, project_id, private_key_id, enabled, created_at)
                    VALUES (?, ?, ?, ?, ?, 1, ?)
                    """,
                    (host_ref, display_name, client_email, project_id, private_key_id, now),
                )
                by_email[client_email] = {
                    "id": cur.lastrowid,
                    "filename": host_ref,
                    "client_email": client_email,
                }
                imported += 1

    return {
        "imported": imported,
        "updated": updated,
        "skipped": skipped,
        "errors": errors[:10],
    }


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
