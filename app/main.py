import asyncio
import json
import re
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import Depends, FastAPI, File, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.auth import (
    COOKIE_MAX_AGE_SECONDS,
    COOKIE_NAME,
    check_login_rate_limit,
    clear_login_failures,
    create_session_token,
    get_client_ip,
    get_session_timeout_minutes,
    inspect_session_token,
    is_auth_enabled,
    record_login_failure,
    require_auth,
    revoke_session_token,
    verify_password,
)
from app.config import DATA_DIR, SA_DIR, TMP_CONF_DIR, TZ, ensure_directories
from app.database import (
    get_all_settings,
    get_db,
    get_host_sa_dir_info,
    init_db,
    list_service_accounts_with_usage,
    prune_job_runs_history,
    scan_host_sa_directory,
    select_best_available_sa,
    update_settings,
    utc_now_iso,
)
from app.job_runner import (
    cancel_running_job,
    get_active_jobs_snapshot,
    is_job_running,
    resolve_local_source_path,
    trigger_job_background,
)
from app.rclone_engine import (
    create_remote_directory,
    extract_google_drive_id,
    get_rclone_version,
    get_shared_drive_stats,
    is_team_drive_root_id,
    list_remote_directories,
    scan_shared_drives,
    verify_sa_access,
)
from app.scheduler import get_next_run_map, reload_schedules, start_scheduler, stop_scheduler, validate_cron_expression
from app.system_health import get_pi_system_health
from app.telegram import send_telegram_raw

STATIC_DIR = Path(__file__).resolve().parent / "static"

_RCLONE_INFO_CACHE: Optional[Dict[str, Any]] = None


@asynccontextmanager
async def lifespan(_: FastAPI):
    global _RCLONE_INFO_CACHE
    ensure_directories()
    init_db()
    # Tự động quét thư mục Service Account có sẵn trên Pi (/host_sa) ngay khi khởi động
    try:
        scan_host_sa_directory(subpath="", recursive=True)
    except Exception:
        pass
    _RCLONE_INFO_CACHE = await get_rclone_version()
    start_scheduler()
    yield
    stop_scheduler()


app = FastAPI(
    title="Rclone Pi 4 Shared Drive GUI",
    version="1.0.0",
    lifespan=lifespan,
)

STATIC_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


# -------------------- Pydantic Schemas --------------------


class LoginRequest(BaseModel):
    password: str


class SAUpdateRequest(BaseModel):
    name: Optional[str] = None
    enabled: Optional[bool] = None


class ScanHostSARequest(BaseModel):
    subpath: str = ""
    recursive: bool = True


class ManualSharedDriveRequest(BaseModel):
    id: str = Field(..., min_length=3)
    name: str = Field(..., min_length=1)


class ScanSharedDriveRequest(BaseModel):
    sa_id: Optional[int] = None


class RemoteMkdirRequest(BaseModel):
    shared_drive_id: str
    path: str


class SyncJobPayload(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    job_type: str = "local_to_drive"
    src_shared_drive_id: str = ""
    src_shared_drive_name: str = ""
    source_path: str = ""
    source_is_file: bool = False
    shared_drive_id: str = Field(..., min_length=3)
    shared_drive_name: str = ""
    dest_path: str = ""
    sync_mode: str = "copy"
    cron_expr: str = ""
    enabled: bool = True
    bwlimit: str = ""
    transfers: int = Field(default=4, ge=1, le=16)
    chunk_size: str = "32M"
    tpslimit: int = Field(default=0, ge=0, le=50)
    fast_list: bool = False
    exclude_patterns: str = ""


class RunJobRequest(BaseModel):
    dry_run: bool = False


class SettingsPayload(BaseModel):
    sa_daily_limit_gb: float = Field(default=720.0, ge=1.0, le=750.0)
    sa_cooldown_hours: float = Field(default=24.0, ge=1.0, le=72.0)
    session_timeout_minutes: int = Field(default=30, ge=1, le=43200)
    max_concurrent_jobs: int = Field(default=2, ge=1, le=8)
    max_history_runs: int = Field(default=200, ge=20, le=5000)
    telegram_enabled: bool = False
    telegram_bot_token: str = ""
    clear_telegram_token: bool = False
    telegram_chat_id: str = ""
    notify_on_success: bool = True
    notify_on_rotation: bool = True
    notify_on_error: bool = True


class TelegramTestRequest(BaseModel):
    bot_token: str = ""
    chat_id: str


# -------------------- Frontend & Auth --------------------


@app.middleware("http")
async def disable_static_browser_cache(request: Request, call_next):
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
    return response


@app.get("/", include_in_schema=False)
async def serve_spa():
    return FileResponse(
        str(STATIC_DIR / "index.html"),
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
    )


@app.get("/api/health")
async def health_check():
    return {"status": "ok", "timezone": TZ}


@app.get("/api/auth/status")
async def auth_status(request: Request):
    enabled = is_auth_enabled()
    token = request.cookies.get(COOKIE_NAME)
    info = inspect_session_token(token)
    return {
        "auth_enabled": enabled,
        "authenticated": True if not enabled else info["valid"],
        "timeout_minutes": info["timeout_minutes"],
        "remaining_seconds": info["remaining_seconds"],
        "expires_at": info["expires_at"],
    }


@app.post("/api/auth/login")
async def login(payload: LoginRequest, request: Request, response: Response):
    client_ip = get_client_ip(request)
    allowed, wait_sec = check_login_rate_limit(client_ip)
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail=f"Tạm khóa đăng nhập do nhập sai nhiều lần. Vui lòng thử lại sau {wait_sec} giây.",
        )

    if not verify_password(payload.password):
        lock_sec = record_login_failure(client_ip)
        if lock_sec:
            raise HTTPException(
                status_code=429,
                detail=f"Nhập sai mật khẩu quá 5 lần. Tạm khóa IP trong {lock_sec // 60} phút.",
            )
        raise HTTPException(status_code=401, detail="Mật khẩu không chính xác.")

    clear_login_failures(client_ip)
    token = create_session_token()
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        max_age=COOKIE_MAX_AGE_SECONDS,
        httponly=True,
        samesite="lax",
    )
    info = inspect_session_token(token)
    return {
        "ok": True,
        "timeout_minutes": info["timeout_minutes"],
        "remaining_seconds": info["remaining_seconds"],
        "expires_at": info["expires_at"],
    }


@app.post("/api/auth/logout")
async def logout(request: Request, response: Response):
    revoke_session_token(request.cookies.get(COOKIE_NAME))
    response.delete_cookie(COOKIE_NAME)
    return {"ok": True}


# -------------------- Dashboard Overview --------------------


@app.get("/api/dashboard", dependencies=[Depends(require_auth)])
async def dashboard_summary():
    global _RCLONE_INFO_CACHE
    if not _RCLONE_INFO_CACHE or not _RCLONE_INFO_CACHE.get("available"):
        _RCLONE_INFO_CACHE = await get_rclone_version()

    accounts = list_service_accounts_with_usage()
    settings = get_all_settings()
    limit_gb = float(settings.get("sa_daily_limit_gb", "720") or 720.0)

    ready_count = sum(1 for sa in accounts if sa["status"] == "ready")
    cooldown_count = sum(1 for sa in accounts if sa["status"] == "cooldown")
    disabled_count = sum(1 for sa in accounts if sa["status"] == "disabled")
    bytes_24h_total = sum(int(sa["bytes_24h"] or 0) for sa in accounts)

    with get_db() as conn:
        jobs_count = conn.execute("SELECT COUNT(*) AS c FROM sync_jobs").fetchone()["c"]
        drives_count = conn.execute("SELECT COUNT(*) AS c FROM shared_drives").fetchone()["c"]

    active_jobs = get_active_jobs_snapshot()
    return {
        "rclone": _RCLONE_INFO_CACHE,
        "timezone": TZ,
        "data_dir": str(DATA_DIR),
        "tmp_conf_in_ram": str(TMP_CONF_DIR).startswith("/dev/shm"),
        "system_health": get_pi_system_health(),
        "sa_summary": {
            "total": len(accounts),
            "ready": ready_count,
            "cooldown": cooldown_count,
            "disabled": disabled_count,
            "bytes_24h_total": bytes_24h_total,
            "daily_capacity_gb": round(ready_count * limit_gb, 1),
            "per_sa_limit_gb": limit_gb,
        },
        "jobs_total": jobs_count,
        "shared_drives_total": drives_count,
        "active_jobs": active_jobs,
    }


# -------------------- Service Accounts --------------------


@app.get("/api/service-accounts", dependencies=[Depends(require_auth)])
async def get_service_accounts():
    return {
        "items": list_service_accounts_with_usage(),
        "host_dir": get_host_sa_dir_info(),
    }


@app.post("/api/service-accounts/scan-host", dependencies=[Depends(require_auth)])
async def scan_host_service_accounts(payload: ScanHostSARequest = ScanHostSARequest()):
    try:
        res = scan_host_sa_directory(subpath=payload.subpath, recursive=payload.recursive)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {
        **res,
        "items": list_service_accounts_with_usage(),
        "host_dir": get_host_sa_dir_info(),
    }


@app.post("/api/service-accounts/upload", dependencies=[Depends(require_auth)])
async def upload_service_accounts(files: List[UploadFile] = File(...)):
    ensure_directories()
    imported = 0
    updated = 0
    errors: List[str] = []

    for upload in files:
        orig_name = upload.filename or "sa.json"
        try:
            raw_bytes = await upload.read()
            if len(raw_bytes) > 512 * 1024:
                errors.append(f"{orig_name}: File quá lớn (>512KB).")
                continue
            data = json.loads(raw_bytes.decode("utf-8"))
        except Exception:
            errors.append(f"{orig_name}: Không phải định dạng JSON hợp lệ.")
            continue

        if data.get("type") != "service_account" or not data.get("client_email") or not data.get("private_key"):
            errors.append(f"{orig_name}: Thiếu trường chuẩn của Google Service Account (client_email / private_key).")
            continue

        client_email = str(data["client_email"]).strip()
        project_id = str(data.get("project_id") or "").strip()
        private_key_id = str(data.get("private_key_id") or "").strip()
        safe_stem = re.sub(r"[^a-zA-Z0-9._-]", "_", Path(orig_name).stem)[:50] or "sa"

        with get_db() as conn:
            existing = conn.execute(
                "SELECT id, filename FROM service_accounts WHERE client_email = ?",
                (client_email,),
            ).fetchone()

            if existing:
                dest_filename = existing["filename"]
                (SA_DIR / dest_filename).write_text(json.dumps(data, indent=2), encoding="utf-8")
                conn.execute(
                    """
                    UPDATE service_accounts
                    SET project_id = ?, private_key_id = ?, last_error = NULL
                    WHERE id = ?
                    """,
                    (project_id, private_key_id, existing["id"]),
                )
                updated += 1
            else:
                dest_filename = f"{safe_stem}_{uuid.uuid4().hex[:8]}.json"
                (SA_DIR / dest_filename).write_text(json.dumps(data, indent=2), encoding="utf-8")
                conn.execute(
                    """
                    INSERT INTO service_accounts
                        (filename, name, client_email, project_id, private_key_id, enabled, created_at)
                    VALUES (?, ?, ?, ?, ?, 1, ?)
                    """,
                    (
                        dest_filename,
                        Path(orig_name).stem,
                        client_email,
                        project_id,
                        private_key_id,
                        utc_now_iso(),
                    ),
                )
                imported += 1

    return {
        "imported": imported,
        "updated": updated,
        "errors": errors,
        "items": list_service_accounts_with_usage(),
    }


@app.patch("/api/service-accounts/{sa_id}", dependencies=[Depends(require_auth)])
async def update_service_account(sa_id: int, payload: SAUpdateRequest):
    with get_db() as conn:
        row = conn.execute("SELECT id FROM service_accounts WHERE id = ?", (sa_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Không tìm thấy Service Account.")
        if payload.name is not None:
            conn.execute("UPDATE service_accounts SET name = ? WHERE id = ?", (payload.name.strip(), sa_id))
        if payload.enabled is not None:
            conn.execute("UPDATE service_accounts SET enabled = ? WHERE id = ?", (1 if payload.enabled else 0, sa_id))
    return {"ok": True}


@app.post("/api/service-accounts/{sa_id}/reset-cooldown", dependencies=[Depends(require_auth)])
async def reset_sa_cooldown(sa_id: int):
    with get_db() as conn:
        conn.execute(
            "UPDATE service_accounts SET cooldown_until = NULL, last_error = NULL WHERE id = ?",
            (sa_id,),
        )
    return {"ok": True}


@app.post("/api/service-accounts/reset-all-cooldowns", dependencies=[Depends(require_auth)])
async def reset_all_cooldowns():
    with get_db() as conn:
        conn.execute("UPDATE service_accounts SET cooldown_until = NULL, last_error = NULL")
    return {"ok": True}


@app.delete("/api/service-accounts/{sa_id}", dependencies=[Depends(require_auth)])
async def delete_service_account(sa_id: int):
    with get_db() as conn:
        row = conn.execute("SELECT filename FROM service_accounts WHERE id = ?", (sa_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Không tìm thấy Service Account.")
        conn.execute("DELETE FROM service_accounts WHERE id = ?", (sa_id,))
    if not str(row["filename"]).startswith("host:"):
        try:
            (SA_DIR / row["filename"]).unlink(missing_ok=True)
        except OSError:
            pass
    return {"ok": True}


# -------------------- Shared Drives --------------------


@app.get("/api/shared-drives", dependencies=[Depends(require_auth)])
async def list_saved_shared_drives():
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM shared_drives ORDER BY name COLLATE NOCASE ASC").fetchall()
    return {"items": [dict(r) for r in rows]}


@app.post("/api/shared-drives/scan", dependencies=[Depends(require_auth)])
async def scan_and_save_shared_drives(payload: ScanSharedDriveRequest):
    accounts = list_service_accounts_with_usage()
    if not accounts:
        raise HTTPException(status_code=400, detail="Vui lòng tải lên ít nhất 1 file JSON Service Account trước khi quét.")

    if payload.sa_id:
        candidates = [sa for sa in accounts if sa["id"] == payload.sa_id]
    else:
        candidates = [sa for sa in accounts if sa["enabled"]] or accounts

    if not candidates:
        raise HTTPException(status_code=404, detail="Không tìm thấy Service Account được chọn.")

    found_drives: Dict[str, Tuple[str, str]] = {}
    last_msg = ""
    any_success = False

    # Quét tối đa qua 3 SA đại diện để gom tất cả Shared Drive mà nhóm SA đang tham gia
    for sa in candidates[:3]:
        ok, drives, msg = await scan_shared_drives(sa["filename"])
        last_msg = msg
        if ok:
            any_success = True
            for d in drives:
                found_drives[d["id"]] = (d["name"], sa["client_email"])
            if payload.sa_id:
                break

    if not any_success:
        raise HTTPException(status_code=400, detail=last_msg or "Không thể quét danh sách Bộ nhớ dùng chung.")

    now = utc_now_iso()
    with get_db() as conn:
        for d_id, (d_name, sa_email) in found_drives.items():
            conn.execute(
                """
                INSERT INTO shared_drives (id, name, discovered_by_sa, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name = excluded.name,
                    discovered_by_sa = excluded.discovered_by_sa,
                    updated_at = excluded.updated_at
                """,
                (d_id, d_name, sa_email, now),
            )
        rows = conn.execute("SELECT * FROM shared_drives ORDER BY name COLLATE NOCASE ASC").fetchall()

    return {
        "discovered_count": len(found_drives),
        "items": [dict(r) for r in rows],
    }


@app.post("/api/shared-drives/manual", dependencies=[Depends(require_auth)])
async def add_manual_shared_drive(payload: ManualSharedDriveRequest):
    clean_id = extract_google_drive_id(payload.id)
    if not re.fullmatch(r"[A-Za-z0-9_-]{10,80}", clean_id):
        raise HTTPException(
            status_code=400,
            detail="Mã ID hoặc đường link Google Drive không hợp lệ.",
        )
    kind_label = (
        "Nhập thủ công (Shared Drive)"
        if is_team_drive_root_id(clean_id)
        else "Nhập thủ công (Folder ID)"
    )
    now = utc_now_iso()
    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO shared_drives (id, name, discovered_by_sa, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                name = excluded.name,
                discovered_by_sa = excluded.discovered_by_sa,
                updated_at = excluded.updated_at
            """,
            (clean_id, payload.name.strip(), kind_label, now),
        )
    return {"ok": True, "id": clean_id, "is_team_drive": is_team_drive_root_id(clean_id)}


@app.delete("/api/shared-drives/{drive_id}", dependencies=[Depends(require_auth)])
async def delete_shared_drive(drive_id: str):
    with get_db() as conn:
        conn.execute("DELETE FROM shared_drives WHERE id = ?", (drive_id,))
    return {"ok": True}


@app.post("/api/shared-drives/{drive_id}/verify-pool", dependencies=[Depends(require_auth)])
async def verify_sa_pool_on_shared_drive(drive_id: str):
    """Kiểm tra đồng loạt toàn bộ Service Account đang bật xem đã được cấp quyền vào Shared Drive chưa."""
    accounts = [sa for sa in list_service_accounts_with_usage() if sa["enabled"]]
    if not accounts:
        raise HTTPException(status_code=400, detail="Chưa có Service Account nào đang bật để kiểm tra.")

    sem = asyncio.Semaphore(4)  # Giới hạn 4 tiến trình song song để nhẹ CPU cho Raspberry Pi 4

    async def _check_one(sa: Dict[str, Any]) -> Dict[str, Any]:
        async with sem:
            ok, msg = await verify_sa_access(sa["filename"], drive_id)
            with get_db() as conn:
                conn.execute(
                    "UPDATE service_accounts SET last_error = ? WHERE id = ?",
                    (None if ok else msg, sa["id"]),
                )
            return {
                "sa_id": sa["id"],
                "name": sa["name"],
                "client_email": sa["client_email"],
                "ok": ok,
                "message": msg,
            }

    results = await asyncio.gather(*(_check_one(sa) for sa in accounts))
    passed = sum(1 for r in results if r["ok"])
    return {
        "total": len(results),
        "passed": passed,
        "failed": len(results) - passed,
        "results": results,
    }


@app.post("/api/shared-drives/{drive_id}/stats", dependencies=[Depends(require_auth)])
async def check_shared_drive_capacity_stats(drive_id: str):
    """Đếm tổng dung lượng và số lượng file trên Shared Drive (so với trần 400.000 mục của Google)."""
    sa = select_best_available_sa()
    if not sa:
        accounts = [a for a in list_service_accounts_with_usage() if a["enabled"]]
        sa = accounts[0] if accounts else None
    if not sa:
        raise HTTPException(status_code=400, detail="Chưa có Service Account nào khả dụng.")

    ok, stats, msg = await get_shared_drive_stats(sa["filename"], drive_id)
    if not ok:
        raise HTTPException(status_code=400, detail=msg)

    now = utc_now_iso()
    with get_db() as conn:
        conn.execute(
            """
            UPDATE shared_drives
            SET last_files_count = ?, last_bytes_total = ?, stats_checked_at = ?
            WHERE id = ?
            """,
            (stats["count"], stats["bytes"], now, drive_id),
        )

    limit_items = 400_000
    return {
        "drive_id": drive_id,
        "files_count": stats["count"],
        "bytes_total": stats["bytes"],
        "limit_items": limit_items,
        "items_percent": round(min(100.0, (stats["count"] / limit_items) * 100.0), 2),
        "checked_at": now,
    }


# -------------------- Visual Folder Browser --------------------


@app.get("/api/fs/local", dependencies=[Depends(require_auth)])
async def browse_local_pi_folders(subpath: str = Query(default="")):
    try:
        target = resolve_local_source_path(subpath)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    base = DATA_DIR.resolve()
    selected_file_rel: Optional[str] = None

    # Nếu đường dẫn đang trỏ tới 1 file cụ thể, mở thư mục chứa file đó và đánh dấu sẵn file
    if target.exists() and target.is_file():
        selected_file_rel = str(target.relative_to(base)).replace("\\", "/")
        target = target.parent

    if not target.exists() or not target.is_dir():
        raise HTTPException(status_code=404, detail=f"Đường dẫn không tồn tại: {target}")

    rel_current = "" if target == base else str(target.relative_to(base)).replace("\\", "/")
    parent_rel = None if target == base else (
        "" if target.parent == base else str(target.parent.relative_to(base)).replace("\\", "/")
    )

    folders = []
    files = []
    try:
        for entry in sorted(target.iterdir(), key=lambda p: p.name.lower()):
            rel_entry = str(entry.relative_to(base)).replace("\\", "/")
            if entry.is_dir():
                folders.append({"name": entry.name, "path": rel_entry})
            elif entry.is_file():
                try:
                    sz = entry.stat().st_size
                except OSError:
                    sz = 0
                files.append({"name": entry.name, "path": rel_entry, "size": sz})
    except PermissionError:
        raise HTTPException(status_code=403, detail="Không có quyền đọc thư mục này trên Pi.")

    return {
        "root_mount": str(base),
        "current_path": rel_current,
        "parent_path": parent_rel,
        "selected_file": selected_file_rel,
        "file_count_here": len(files),
        "folders": folders,
        "files": files,
    }


@app.get("/api/fs/remote", dependencies=[Depends(require_auth)])
async def browse_remote_shared_drive_folders(
    shared_drive_id: str = Query(...),
    subpath: str = Query(default=""),
    include_files: bool = Query(default=False),
):
    sa = select_best_available_sa()
    if not sa:
        accounts = [a for a in list_service_accounts_with_usage() if a["enabled"]]
        sa = accounts[0] if accounts else None
    if not sa:
        raise HTTPException(status_code=400, detail="Chưa có Service Account nào khả dụng để duyệt Shared Drive.")

    clean_sub = subpath.strip("/")
    selected_file_rel: Optional[str] = None
    ok, folders, files, msg = await list_remote_directories(
        sa["filename"],
        shared_drive_id,
        clean_sub,
        include_files=include_files,
    )
    if not ok:
        raise HTTPException(status_code=400, detail=msg)

    # Nếu đường dẫn đang trỏ trực tiếp tới 1 file trên Shared Drive nguồn, mở thư mục cha và đánh dấu file đó
    if include_files and clean_sub and not folders and len(files) == 1 and files[0]["name"] == clean_sub.split("/")[-1]:
        selected_file_rel = clean_sub
        clean_sub = "/".join(clean_sub.split("/")[:-1])
        ok, folders, files, msg = await list_remote_directories(
            sa["filename"],
            shared_drive_id,
            clean_sub,
            include_files=True,
        )
        if not ok:
            raise HTTPException(status_code=400, detail=msg)

    parent_sub = None if not clean_sub else ("/".join(clean_sub.split("/")[:-1]))
    return {
        "current_path": clean_sub,
        "parent_path": parent_sub,
        "selected_file": selected_file_rel,
        "folders": folders,
        "files": files,
    }


@app.post("/api/fs/remote/mkdir", dependencies=[Depends(require_auth)])
async def mkdir_on_remote_shared_drive(payload: RemoteMkdirRequest):
    sa = select_best_available_sa()
    if not sa:
        raise HTTPException(status_code=400, detail="Không có Service Account sẵn sàng.")
    ok, msg = await create_remote_directory(sa["filename"], payload.shared_drive_id, payload.path)
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {"ok": True, "message": msg}


# -------------------- Sync Jobs & Scheduler --------------------


def _validate_job_payload(payload: SyncJobPayload) -> None:
    if payload.job_type not in ("local_to_drive", "drive_to_drive"):
        raise HTTPException(status_code=400, detail="Loại tác vụ không hợp lệ.")
    if payload.sync_mode not in ("copy", "sync", "move"):
        raise HTTPException(status_code=400, detail="Chế độ đồng bộ chỉ nhận copy, sync hoặc move.")
    if payload.job_type == "drive_to_drive":
        if not payload.src_shared_drive_id.strip():
            raise HTTPException(status_code=400, detail="Vui lòng chọn Bộ nhớ dùng chung nguồn.")
        if (
            payload.src_shared_drive_id.strip() == payload.shared_drive_id.strip()
            and payload.source_path.strip("/") == payload.dest_path.strip("/")
        ):
            raise HTTPException(
                status_code=400,
                detail="Nguồn và đích trên cùng một Bộ nhớ dùng chung không được trùng đường dẫn.",
            )
    else:
        try:
            resolve_local_source_path(payload.source_path)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    ok, msg = validate_cron_expression(payload.cron_expr)
    if not ok:
        raise HTTPException(status_code=400, detail=msg)


@app.get("/api/jobs", dependencies=[Depends(require_auth)])
async def list_jobs():
    next_runs = get_next_run_map()
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM sync_jobs ORDER BY id DESC").fetchall()

    items = []
    for r in rows:
        d = dict(r)
        jid = int(d["id"])
        d["is_running"] = is_job_running(jid)
        d["next_run_at"] = next_runs.get(jid)
        d["job_type"] = d.get("job_type") or "local_to_drive"
        if d["job_type"] == "drive_to_drive":
            d["source_is_file"] = bool(d.get("source_is_file"))
        else:
            try:
                sp = resolve_local_source_path(d.get("source_path") or "")
                d["source_is_file"] = sp.is_file()
            except Exception:
                d["source_is_file"] = bool(d.get("source_is_file"))
        items.append(d)
    return {"items": items}


@app.post("/api/jobs", dependencies=[Depends(require_auth)])
async def create_job(payload: SyncJobPayload):
    _validate_job_payload(payload)
    now = utc_now_iso()
    is_d2d = payload.job_type == "drive_to_drive"
    src_clean = payload.source_path.strip().strip("/" if is_d2d else "/\\")
    source_is_file = payload.source_is_file
    if not is_d2d:
        try:
            source_is_file = resolve_local_source_path(src_clean).is_file()
        except Exception:
            pass

    with get_db() as conn:
        cur = conn.execute(
            """
            INSERT INTO sync_jobs (
                name, job_type, src_shared_drive_id, src_shared_drive_name,
                source_path, source_is_file, shared_drive_id, shared_drive_name, dest_path,
                sync_mode, cron_expr, enabled, bwlimit, transfers, chunk_size,
                tpslimit, fast_list, exclude_patterns, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                payload.name.strip(),
                payload.job_type,
                payload.src_shared_drive_id.strip() if is_d2d else "",
                payload.src_shared_drive_name.strip() if is_d2d else "",
                src_clean,
                1 if source_is_file else 0,
                payload.shared_drive_id.strip(),
                payload.shared_drive_name.strip(),
                payload.dest_path.strip().strip("/"),
                payload.sync_mode,
                payload.cron_expr.strip(),
                1 if payload.enabled else 0,
                payload.bwlimit.strip(),
                payload.transfers,
                payload.chunk_size.strip() or "32M",
                payload.tpslimit,
                1 if payload.fast_list else 0,
                payload.exclude_patterns.strip(),
                now,
            ),
        )
        job_id = int(cur.lastrowid)
    reload_schedules()
    return {"ok": True, "id": job_id}


@app.put("/api/jobs/{job_id}", dependencies=[Depends(require_auth)])
async def update_job(job_id: int, payload: SyncJobPayload):
    _validate_job_payload(payload)
    is_d2d = payload.job_type == "drive_to_drive"
    src_clean = payload.source_path.strip().strip("/" if is_d2d else "/\\")
    source_is_file = payload.source_is_file
    if not is_d2d:
        try:
            source_is_file = resolve_local_source_path(src_clean).is_file()
        except Exception:
            pass

    with get_db() as conn:
        exists = conn.execute("SELECT id FROM sync_jobs WHERE id = ?", (job_id,)).fetchone()
        if not exists:
            raise HTTPException(status_code=404, detail="Không tìm thấy Job.")
        conn.execute(
            """
            UPDATE sync_jobs
            SET name = ?, job_type = ?, src_shared_drive_id = ?, src_shared_drive_name = ?,
                source_path = ?, source_is_file = ?, shared_drive_id = ?, shared_drive_name = ?,
                dest_path = ?, sync_mode = ?, cron_expr = ?, enabled = ?, bwlimit = ?,
                transfers = ?, chunk_size = ?, tpslimit = ?, fast_list = ?, exclude_patterns = ?
            WHERE id = ?
            """,
            (
                payload.name.strip(),
                payload.job_type,
                payload.src_shared_drive_id.strip() if is_d2d else "",
                payload.src_shared_drive_name.strip() if is_d2d else "",
                src_clean,
                1 if source_is_file else 0,
                payload.shared_drive_id.strip(),
                payload.shared_drive_name.strip(),
                payload.dest_path.strip().strip("/"),
                payload.sync_mode,
                payload.cron_expr.strip(),
                1 if payload.enabled else 0,
                payload.bwlimit.strip(),
                payload.transfers,
                payload.chunk_size.strip() or "32M",
                payload.tpslimit,
                1 if payload.fast_list else 0,
                payload.exclude_patterns.strip(),
                job_id,
            ),
        )
    reload_schedules()
    return {"ok": True}


@app.delete("/api/jobs/{job_id}", dependencies=[Depends(require_auth)])
async def delete_job(job_id: int):
    if is_job_running(job_id):
        await cancel_running_job(job_id)
    with get_db() as conn:
        conn.execute("DELETE FROM sync_jobs WHERE id = ?", (job_id,))
    reload_schedules()
    return {"ok": True}


@app.post("/api/jobs/{job_id}/run", dependencies=[Depends(require_auth)])
async def run_job_now(job_id: int, payload: RunJobRequest = RunJobRequest()):
    trigger = "dry_run" if payload.dry_run else "manual"
    ok, msg, run_id = await trigger_job_background(job_id, trigger_type=trigger)
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {"ok": True, "message": msg, "run_id": run_id}


@app.post("/api/jobs/{job_id}/stop", dependencies=[Depends(require_auth)])
async def stop_job_now(job_id: int):
    stopped = await cancel_running_job(job_id)
    if not stopped:
        raise HTTPException(status_code=400, detail="Job này hiện không chạy.")
    return {"ok": True}


@app.get("/api/jobs/active", dependencies=[Depends(require_auth)])
async def active_jobs_live():
    return {
        "items": get_active_jobs_snapshot(),
        "system_health": get_pi_system_health(),
    }


# -------------------- Run History & Logs --------------------


@app.get("/api/runs", dependencies=[Depends(require_auth)])
async def list_job_runs(limit: int = Query(default=30, ge=1, le=200), job_id: Optional[int] = None):
    with get_db() as conn:
        if job_id is not None:
            rows = conn.execute(
                """
                SELECT id, job_id, job_name, trigger_type, status, started_at, finished_at,
                       bytes_transferred, files_transferred, sa_rotations, sa_used_list, error_message
                FROM job_runs
                WHERE job_id = ?
                ORDER BY id DESC LIMIT ?
                """,
                (job_id, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT id, job_id, job_name, trigger_type, status, started_at, finished_at,
                       bytes_transferred, files_transferred, sa_rotations, sa_used_list, error_message
                FROM job_runs
                ORDER BY id DESC LIMIT ?
                """,
                (limit,),
            ).fetchall()

    items = []
    for r in rows:
        d = dict(r)
        try:
            d["sa_used"] = json.loads(d.pop("sa_used_list", "[]"))
        except Exception:
            d["sa_used"] = []
        items.append(d)
    return {"items": items}


@app.get("/api/runs/{run_id}", dependencies=[Depends(require_auth)])
async def get_run_detail(run_id: int):
    with get_db() as conn:
        row = conn.execute("SELECT * FROM job_runs WHERE id = ?", (run_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Không tìm thấy bản ghi lịch sử.")
    d = dict(row)
    try:
        d["sa_used"] = json.loads(d.pop("sa_used_list", "[]"))
    except Exception:
        d["sa_used"] = []
    return d


@app.delete("/api/runs", dependencies=[Depends(require_auth)])
async def clear_completed_runs():
    with get_db() as conn:
        conn.execute("DELETE FROM job_runs WHERE status NOT IN ('running', 'queued')")
    return {"ok": True}


# -------------------- Settings & Telegram --------------------


def _mask_bot_token(token: str) -> str:
    tok = token.strip()
    if not tok:
        return ""
    if ":" in tok:
        prefix, secret = tok.split(":", 1)
        tail = secret[-4:] if len(secret) > 4 else ""
        return f"{prefix}:******{tail}"
    return "******"


@app.get("/api/settings", dependencies=[Depends(require_auth)])
async def get_settings_api():
    s = get_all_settings()
    raw_token = s.get("telegram_bot_token", "").strip()
    return {
        "sa_daily_limit_gb": float(s.get("sa_daily_limit_gb", "720")),
        "sa_cooldown_hours": float(s.get("sa_cooldown_hours", "24")),
        "session_timeout_minutes": get_session_timeout_minutes(),
        "max_concurrent_jobs": int(float(s.get("max_concurrent_jobs", "2"))),
        "max_history_runs": int(float(s.get("max_history_runs", "200"))),
        "telegram_enabled": s.get("telegram_enabled") == "1",
        "has_telegram_token": bool(raw_token),
        "telegram_bot_token_masked": _mask_bot_token(raw_token),
        "telegram_chat_id": s.get("telegram_chat_id", ""),
        "notify_on_success": s.get("notify_on_success") == "1",
        "notify_on_rotation": s.get("notify_on_rotation") == "1",
        "notify_on_error": s.get("notify_on_error") == "1",
    }


@app.put("/api/settings", dependencies=[Depends(require_auth)])
async def save_settings_api(payload: SettingsPayload):
    current = get_all_settings()
    existing_token = current.get("telegram_bot_token", "").strip()
    if payload.clear_telegram_token:
        new_token = ""
    elif payload.telegram_bot_token.strip():
        new_token = payload.telegram_bot_token.strip()
    else:
        new_token = existing_token

    update_settings(
        {
            "sa_daily_limit_gb": str(payload.sa_daily_limit_gb),
            "sa_cooldown_hours": str(payload.sa_cooldown_hours),
            "session_timeout_minutes": str(payload.session_timeout_minutes),
            "max_concurrent_jobs": str(payload.max_concurrent_jobs),
            "max_history_runs": str(payload.max_history_runs),
            "telegram_enabled": "1" if payload.telegram_enabled else "0",
            "telegram_bot_token": new_token,
            "telegram_chat_id": payload.telegram_chat_id.strip(),
            "notify_on_success": "1" if payload.notify_on_success else "0",
            "notify_on_rotation": "1" if payload.notify_on_rotation else "0",
            "notify_on_error": "1" if payload.notify_on_error else "0",
        }
    )
    prune_job_runs_history()
    return {"ok": True, "session_timeout_minutes": payload.session_timeout_minutes}


@app.post("/api/settings/test-telegram", dependencies=[Depends(require_auth)])
async def test_telegram_api(payload: TelegramTestRequest):
    token_to_use = payload.bot_token.strip() or get_all_settings().get("telegram_bot_token", "").strip()
    ok, msg = await send_telegram_raw(
        token_to_use,
        payload.chat_id,
        "<b>🚀 [Pi4 Rclone GUI] Kết nối thành công!</b>\n"
        "• Raspberry Pi 4 đã sẵn sàng gửi báo cáo đồng bộ Google Shared Drive và trạng thái xoay vòng Service Account.",
    )
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {"ok": True, "message": msg}
