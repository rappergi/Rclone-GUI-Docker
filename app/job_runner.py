import asyncio
import json
import logging
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional, Tuple

from app.config import DATA_DIR
from app.database import (
    get_all_settings,
    get_db,
    mark_sa_cooldown,
    prune_job_runs_history,
    record_sa_usage,
    select_best_available_sa,
    utc_now_iso,
)
from app.rclone_engine import get_rclone_binary, temp_gdrive_config, translate_gdrive_error
from app.telegram import format_bytes, notify_event

logger = logging.getLogger(__name__)

QUOTA_KEYWORDS = (
    "upload limit",
    "stop_on_upload_limit",
    "userratelimitexceeded",
    "user rate limit exceeded",
    "storagequotaexceeded",
    "daily limit",
    "domain policy",
    "quota exceeded",
)

MAX_TRANSFER_KEYWORDS = (
    "max transfer limit",
    "max-transfer",
    "exceeded --max-transfer",
)


@dataclass
class LiveJobState:
    run_id: int
    job_id: int
    job_name: str
    sync_mode: str
    trigger_type: str
    started_at: str
    job_type: str = "local_to_drive"
    phase: str = "running"  # 'queued' | 'running'
    current_sa_id: int = 0
    current_sa_email: str = ""
    sa_rotations: int = 0
    sa_used_emails: List[str] = field(default_factory=list)
    completed_attempts_bytes: int = 0
    current_attempt_bytes: int = 0
    total_bytes_estimate: int = 0
    completed_attempts_files: int = 0
    current_attempt_files: int = 0
    total_files_estimate: int = 0
    speed_bps: float = 0.0
    eta_seconds: Optional[int] = None
    percentage: float = 0.0
    transferring: List[Dict[str, Any]] = field(default_factory=list)
    logs: Deque[str] = field(default_factory=lambda: deque(maxlen=250))
    cancel_requested: bool = False
    process: Optional[asyncio.subprocess.Process] = None

    def add_log(self, msg: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        self.logs.append(f"[{ts}] {msg}")

    def to_dict(self) -> Dict[str, Any]:
        total_transferred = self.completed_attempts_bytes + self.current_attempt_bytes
        total_files = self.completed_attempts_files + self.current_attempt_files
        return {
            "run_id": self.run_id,
            "job_id": self.job_id,
            "job_name": self.job_name,
            "job_type": self.job_type,
            "phase": self.phase,
            "sync_mode": self.sync_mode,
            "trigger_type": self.trigger_type,
            "started_at": self.started_at,
            "current_sa_email": self.current_sa_email,
            "sa_rotations": self.sa_rotations,
            "sa_used_emails": self.sa_used_emails,
            "bytes_transferred": total_transferred,
            "total_bytes": max(total_transferred, self.total_bytes_estimate),
            "files_transferred": total_files,
            "total_files": max(total_files, self.total_files_estimate),
            "speed_bps": self.speed_bps,
            "eta_seconds": self.eta_seconds,
            "percentage": round(self.percentage, 1),
            "transferring": self.transferring,
            "logs": list(self.logs)[-80:],
        }


# Lưu các job đang chạy hoặc xếp hàng chờ theo job_id
ACTIVE_JOBS: Dict[int, LiveJobState] = {}
# Khóa bảo vệ cấp phát slot chạy đồng thời & khóa riêng từng Service Account không bị 2 Job dùng trùng
_ALLOC_LOCK = asyncio.Lock()
RESERVED_SA_IDS: set[int] = set()


def is_job_running(job_id: int) -> bool:
    return job_id in ACTIVE_JOBS


def get_active_jobs_snapshot() -> List[Dict[str, Any]]:
    return [state.to_dict() for state in ACTIVE_JOBS.values()]


def _get_max_concurrent_jobs() -> int:
    settings = get_all_settings()
    try:
        return max(1, min(8, int(float(settings.get("max_concurrent_jobs", "2")))))
    except ValueError:
        return 2


def _count_running_phase_jobs() -> int:
    return sum(1 for st in ACTIVE_JOBS.values() if st.phase == "running")


async def cancel_running_job(job_id: int) -> bool:
    state = ACTIVE_JOBS.get(job_id)
    if not state:
        return False
    state.cancel_requested = True
    state.add_log("Nhận yêu cầu dừng tiến trình từ người dùng...")
    if state.process and state.process.returncode is None:
        try:
            state.process.terminate()
        except ProcessLookupError:
            pass
    return True


def resolve_local_source_path(rel_or_subpath: str) -> Path:
    clean = rel_or_subpath.strip().lstrip("/\\")
    base = DATA_DIR.resolve()
    target = (base / clean).resolve() if clean else base
    if target != base and base not in target.parents:
        raise ValueError("Đường dẫn nguồn không hợp lệ (nằm ngoài DATA_DIR).")
    return target


def _looks_like_quota_error(text: str) -> bool:
    low = text.lower()
    return any(kw in low for kw in QUOTA_KEYWORDS)


def _looks_like_soft_cutoff(return_code: int, text: str) -> bool:
    if return_code == 8:
        return True
    low = text.lower()
    return any(kw in low for kw in MAX_TRANSFER_KEYWORDS)


async def trigger_job_background(job_id: int, trigger_type: str = "manual") -> Tuple[bool, str, Optional[int]]:
    if is_job_running(job_id):
        return False, "Job này hiện đang chạy hoặc đang xếp hàng chờ.", None

    binary = get_rclone_binary()
    if not binary:
        return False, "Không tìm thấy binary rclone (hãy chạy ứng dụng trong Docker).", None

    with get_db() as conn:
        job_row = conn.execute("SELECT * FROM sync_jobs WHERE id = ?", (job_id,)).fetchone()
        if not job_row:
            return False, "Không tìm thấy cấu hình Job.", None
        job = dict(job_row)

    job_type = (job.get("job_type") or "local_to_drive").strip()
    src_path: Optional[Path] = None

    if job_type == "drive_to_drive":
        src_drive_id = (job.get("src_shared_drive_id") or "").strip()
        dst_drive_id = (job.get("shared_drive_id") or "").strip()
        if not src_drive_id:
            return False, "Thiếu thông tin Shared Drive nguồn cho tác vụ Clone.", None
        if src_drive_id == dst_drive_id and (job.get("source_path") or "").strip("/") == (job.get("dest_path") or "").strip("/"):
            return False, "Đường dẫn nguồn và đích trên cùng một Shared Drive không được trùng nhau.", None
    else:
        try:
            src_path = resolve_local_source_path(job["source_path"])
        except ValueError as exc:
            return False, str(exc), None

        if not src_path.exists():
            return False, f"Đường dẫn nguồn (file hoặc thư mục) không tồn tại trên Pi: {src_path}", None

    first_sa = select_best_available_sa()
    if not first_sa:
        return (
            False,
            "Không có Service Account nào đang sẵn sàng (chưa tải lên hoặc toàn bộ SA đang nghỉ cooldown 24h).",
            None,
        )

    started_at = utc_now_iso()
    async with _ALLOC_LOCK:
        max_conc = _get_max_concurrent_jobs()
        initial_phase = "running" if _count_running_phase_jobs() < max_conc else "queued"

        with get_db() as conn:
            cur = conn.execute(
                """
                INSERT INTO job_runs (job_id, job_name, trigger_type, status, started_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (job_id, job["name"], trigger_type, initial_phase, started_at),
            )
            run_id = int(cur.lastrowid)
            conn.execute(
                "UPDATE sync_jobs SET last_run_at = ?, last_status = ? WHERE id = ?",
                (started_at, initial_phase, job_id),
            )

        state = LiveJobState(
            run_id=run_id,
            job_id=job_id,
            job_name=job["name"],
            sync_mode=job["sync_mode"],
            trigger_type=trigger_type,
            started_at=started_at,
            job_type=job_type,
            phase=initial_phase,
        )
        ACTIVE_JOBS[job_id] = state

    asyncio.create_task(_execute_job_with_rotation(job, state, src_path))
    msg = (
        "Đã xếp vào hàng đợi chờ slot chạy."
        if initial_phase == "queued"
        else "Đã bắt đầu thực thi Job."
    )
    return True, msg, run_id


async def _wait_for_execution_slot(job_id: int, state: LiveJobState) -> bool:
    """Đợi đến khi số Job đang chạy < max_concurrent_jobs; trả về False nếu bị hủy trong lúc chờ."""
    if state.phase == "running":
        return True

    state.add_log(
        f"Đang xếp hàng chờ đến lượt chạy (Giới hạn tối đa {_get_max_concurrent_jobs()} tiến trình đồng thời trên Pi 4)..."
    )
    while not state.cancel_requested:
        async with _ALLOC_LOCK:
            if _count_running_phase_jobs() < _get_max_concurrent_jobs():
                state.phase = "running"
                with get_db() as conn:
                    conn.execute("UPDATE job_runs SET status = 'running' WHERE id = ?", (state.run_id,))
                    conn.execute("UPDATE sync_jobs SET last_status = 'running' WHERE id = ?", (job_id,))
                return True
        await asyncio.sleep(1.2)
    return False


async def _acquire_next_sa(
    tried_sa_ids: set[int],
    state: LiveJobState,
) -> Tuple[Optional[Dict[str, Any]], bool]:
    """
    Chọn và khóa tạm 1 Service Account chưa bị Job khác chiếm giữ.
    Trả về (sa_dict, all_exhausted).
    """
    logged_waiting = False
    while not state.cancel_requested:
        async with _ALLOC_LOCK:
            candidate = select_best_available_sa(exclude_ids=tried_sa_ids | RESERVED_SA_IDS)
            if candidate:
                RESERVED_SA_IDS.add(int(candidate["id"]))
                return candidate, False

            # Kiểm tra xem còn SA nào hợp lệ nhưng đang bận ở Job song song khác không
            any_if_unreserved = select_best_available_sa(exclude_ids=tried_sa_ids)
            if not any_if_unreserved:
                return None, True

        if not logged_waiting:
            state.add_log("Các Service Account khả dụng hiện đang bận ở tiến trình khác, đang chờ SA rảnh...")
            logged_waiting = True
        await asyncio.sleep(2.5)

    return None, False


async def _execute_job_with_rotation(
    job: Dict[str, Any],
    state: LiveJobState,
    src_path: Optional[Path],
) -> None:
    job_id = int(job["id"])
    binary = get_rclone_binary() or "rclone"
    is_dry_run = state.trigger_type == "dry_run"

    tried_sa_ids: set[int] = set()
    final_status = "failed"
    final_error: Optional[str] = None
    start_monotonic = time.monotonic()

    is_drive_to_drive = (job.get("job_type") or "local_to_drive") == "drive_to_drive"
    if is_drive_to_drive:
        is_single_file = bool(job.get("source_is_file"))
        src_clean = (job.get("source_path") or "").strip("/")
        source_arg = f"gdrive_src:{src_clean}" if src_clean else "gdrive_src:"
        src_display = f"SharedDrive({job.get('src_shared_drive_name') or job.get('src_shared_drive_id')})/{src_clean}"
    else:
        assert src_path is not None
        is_single_file = src_path.is_file()
        source_arg = str(src_path)
        src_display = str(src_path)

    raw_mode = job["sync_mode"] if job["sync_mode"] in ("copy", "sync", "move") else "copy"
    mode = "copy" if (is_single_file and raw_mode == "sync") else raw_mode
    dest_clean = (job.get("dest_path") or "").strip("/")
    remote_target = f"gdrive:{dest_clean}" if dest_clean else "gdrive:"

    try:
        got_slot = await _wait_for_execution_slot(job_id, state)
        if not got_slot or state.cancel_requested:
            final_status = "cancelled"
            final_error = "Đã hủy trong lúc chờ hàng đợi."
            state.add_log(final_error)
            return

        start_monotonic = time.monotonic()
        settings = get_all_settings()
        cooldown_hours = float(settings.get("sa_cooldown_hours", "24") or 24.0)
        limit_gb = float(settings.get("sa_daily_limit_gb", "720") or 720.0)
        limit_bytes = int(limit_gb * (1024**3))

        state.add_log(
            f"Khởi chạy Job '{job['name']}' [{'SERVER-SIDE CLONE' if is_drive_to_drive else 'PI -> DRIVE'}] | "
            f"Nguồn ({'FILE' if is_single_file else 'THƯ MỤC'}): {src_display} -> "
            f"Shared Drive ({job.get('shared_drive_name') or job['shared_drive_id']})/{dest_clean} | "
            f"Chế độ: {mode.upper()}{' (DRY-RUN)' if is_dry_run else ''}"
        )

        while not state.cancel_requested:
            sa, all_exhausted = await _acquire_next_sa(tried_sa_ids, state)
            if state.cancel_requested:
                final_status = "cancelled"
                final_error = "Đã dừng theo yêu cầu người dùng."
                break

            if not sa or all_exhausted:
                final_status = "quota_exhausted"
                final_error = "Đã sử dụng hết toàn bộ Service Account khả dụng trong danh sách."
                state.add_log(f"DỪNG: {final_error}")
                await notify_event(
                    "error",
                    f"Cạn kiệt Service Account - {job['name']}",
                    [
                        final_error,
                        f"Đã truyền tải được: {format_bytes(state.completed_attempts_bytes)}",
                        f"Số lần xoay vòng SA: {state.sa_rotations}",
                    ],
                )
                break

            sa_id = int(sa["id"])
            sa_email = sa["client_email"]
            sa_prior_24h = int(sa.get("bytes_24h") or 0)
            tried_sa_ids.add(sa_id)

            state.current_sa_id = sa_id
            state.current_sa_email = sa_email
            if sa_email not in state.sa_used_emails:
                state.sa_used_emails.append(sa_email)

            state.current_attempt_bytes = 0
            state.current_attempt_files = 0
            remaining_bytes = max(1024 * 1024, limit_bytes - sa_prior_24h)
            remaining_mb = max(1, remaining_bytes // (1024 * 1024))

            state.add_log(
                f"Khóa & sử dụng SA: {sa_email} (Đã dùng 24h: {format_bytes(sa_prior_24h)} / {limit_gb:.0f} GB | "
                f"Ngân sách lượt này: {format_bytes(remaining_bytes)} ở chế độ soft-cutoff)"
            )

            quota_hit_detected = False
            stderr_error_lines: Deque[str] = deque(maxlen=40)
            return_code = 1

            try:
                with temp_gdrive_config(
                    sa["filename"],
                    shared_drive_id=job["shared_drive_id"],
                    src_shared_drive_id=job.get("src_shared_drive_id") if is_drive_to_drive else None,
                ) as conf_path:
                    cmd: List[str] = [
                        binary,
                        mode,
                        source_arg,
                        remote_target,
                        "--config",
                        str(conf_path),
                        "--drive-stop-on-upload-limit",
                        "--drive-server-side-across-configs",
                        "--drive-chunk-size",
                        (job.get("chunk_size") or "32M").strip(),
                        "--transfers",
                        str(max(1, min(16, int(job.get("transfers") or 4)))),
                        "--checkers",
                        "8",
                        "--stats",
                        "1500ms",
                        "--use-json-log",
                        "-v",
                    ]

                    # Soft-cutoff: Khi đạt ngưỡng an toàn 720GB, ngừng mở file mới nhưng tải nốt file đang dở tới 100%
                    if not is_dry_run:
                        cmd.extend(["--max-transfer", f"{remaining_mb}M", "--cutoff-mode", "soft"])

                    tpslimit = int(job.get("tpslimit") or 0)
                    if tpslimit > 0:
                        cmd.extend(["--tpslimit", str(tpslimit), "--tpslimit-burst", str(max(8, tpslimit))])

                    if bool(job.get("fast_list")) and not is_single_file:
                        cmd.append("--fast-list")

                    if mode == "move" and not is_single_file and not is_drive_to_drive:
                        cmd.append("--delete-empty-src-dirs")

                    if is_dry_run:
                        cmd.append("--dry-run")

                    bwlimit = (job.get("bwlimit") or "").strip()
                    if bwlimit and not is_drive_to_drive:
                        cmd.extend(["--bwlimit", bwlimit])

                    raw_excludes = (job.get("exclude_patterns") or "").strip()
                    if raw_excludes and not is_single_file:
                        for pat in raw_excludes.replace(",", "\n").splitlines():
                            p = pat.strip()
                            if p:
                                cmd.extend(["--exclude", p])

                    proc = await asyncio.create_subprocess_exec(
                        *cmd,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                    )
                    state.process = proc

                    assert proc.stderr is not None
                    while True:
                        line_bytes = await proc.stderr.readline()
                        if not line_bytes:
                            break
                        line_str = line_bytes.decode("utf-8", errors="replace").strip()
                        if not line_str:
                            continue

                        try:
                            entry = json.loads(line_str)
                        except json.JSONDecodeError:
                            stderr_error_lines.append(line_str)
                            if _looks_like_quota_error(line_str):
                                quota_hit_detected = True
                            continue

                        msg = str(entry.get("msg") or "")
                        level = str(entry.get("level") or "info").lower()
                        stats_obj = entry.get("stats")

                        if stats_obj and isinstance(stats_obj, dict):
                            cur_bytes = max(
                                int(stats_obj.get("bytes") or 0),
                                int(stats_obj.get("serverSideCopyBytes") or 0),
                                int(stats_obj.get("serverSideMoveBytes") or 0),
                            )
                            tot_bytes = int(stats_obj.get("totalBytes") or 0)
                            cur_files = max(
                                int(stats_obj.get("transfers") or 0),
                                int(stats_obj.get("serverSideCopies") or 0),
                                int(stats_obj.get("serverSideMoves") or 0),
                            )
                            tot_files = int(stats_obj.get("totalTransfers") or 0)
                            speed = float(stats_obj.get("speed") or 0.0)
                            eta = stats_obj.get("eta")

                            state.current_attempt_bytes = cur_bytes
                            state.total_bytes_estimate = state.completed_attempts_bytes + tot_bytes
                            state.current_attempt_files = cur_files
                            state.total_files_estimate = state.completed_attempts_files + tot_files
                            state.speed_bps = speed
                            state.eta_seconds = int(eta) if isinstance(eta, (int, float)) else None

                            overall_total = state.total_bytes_estimate
                            overall_done = state.completed_attempts_bytes + cur_bytes
                            if overall_total > 0:
                                state.percentage = min(100.0, (overall_done / overall_total) * 100.0)

                            raw_transferring = stats_obj.get("transferring") or []
                            state.transferring = [
                                {
                                    "name": tf.get("name", ""),
                                    "size": int(tf.get("size") or 0),
                                    "bytes": int(tf.get("bytes") or 0),
                                    "percentage": int(tf.get("percentage") or 0),
                                    "speed": float(tf.get("speed") or 0.0),
                                }
                                for tf in raw_transferring[:6]
                                if isinstance(tf, dict)
                            ]

                            last_err = str(stats_obj.get("lastError") or "")
                            if last_err and _looks_like_quota_error(last_err):
                                quota_hit_detected = True
                        else:
                            obj_name = entry.get("object")
                            if level in ("error", "critical"):
                                err_line = f"{obj_name + ': ' if obj_name else ''}{msg}"
                                stderr_error_lines.append(err_line)
                                state.add_log(f"LỖI: {err_line}")
                                if _looks_like_quota_error(err_line):
                                    quota_hit_detected = True
                            elif obj_name and ("Copied" in msg or "Moved" in msg or "Deleted" in msg or is_dry_run):
                                state.add_log(f"{msg}: {obj_name}")
                            elif _looks_like_quota_error(msg):
                                quota_hit_detected = True
                                state.add_log(f"Cảnh báo Quota: {msg}")

                    return_code = await proc.wait()
                    state.process = None
            finally:
                async with _ALLOC_LOCK:
                    RESERVED_SA_IDS.discard(sa_id)

            if not is_dry_run and state.current_attempt_bytes > 0:
                record_sa_usage(sa_id, state.current_attempt_bytes, job_id=job_id)

            state.completed_attempts_bytes += state.current_attempt_bytes
            state.completed_attempts_files += state.current_attempt_files
            state.current_attempt_bytes = 0
            state.current_attempt_files = 0
            state.speed_bps = 0.0
            state.transferring = []

            if state.cancel_requested:
                final_status = "cancelled"
                final_error = "Đã dừng theo yêu cầu người dùng."
                state.add_log("Đã dừng tiến trình thành công.")
                break

            if return_code == 0:
                final_status = "success"
                state.percentage = 100.0
                with get_db() as conn:
                    conn.execute(
                        "UPDATE service_accounts SET last_error = NULL WHERE id = ?",
                        (sa_id,),
                    )
                state.add_log(
                    f"HOÀN TẤT THÀNH CÔNG! Tổng truyền tải: {format_bytes(state.completed_attempts_bytes)} "
                    f"({state.completed_attempts_files} file)."
                )
                break

            combined_err = "\n".join(stderr_error_lines)
            soft_cutoff_hit = _looks_like_soft_cutoff(return_code, combined_err)
            if soft_cutoff_hit or quota_hit_detected or _looks_like_quota_error(combined_err):
                reason = (
                    f"Đạt ngưỡng an toàn {limit_gb:.0f}GB/24h (soft-cutoff hoàn tất file đang dở)"
                    if soft_cutoff_hit
                    else "Chạm giới hạn upload 750GB/ngày của Google Drive"
                )
                mark_sa_cooldown(sa_id, hours=cooldown_hours, reason=reason)
                state.sa_rotations += 1
                next_candidate = select_best_available_sa(exclude_ids=tried_sa_ids)
                next_email = next_candidate["client_email"] if next_candidate else "Không còn SA dự phòng"
                state.add_log(
                    f"Xoay vòng SA #{state.sa_rotations}: {sa_email} -> Nghỉ {cooldown_hours:.0f}h ({reason}). Kế tiếp: {next_email}"
                )
                await notify_event(
                    "rotation",
                    f"Tự động xoay vòng SA - {job['name']}",
                    [
                        f"SA vừa chạm ngưỡng: {sa_email}",
                        f"Lý do: {reason}",
                        f"SA tiếp theo: {next_email}",
                        f"Tiến độ tích lũy: {format_bytes(state.completed_attempts_bytes)}",
                    ],
                )
                continue

            readable_err = translate_gdrive_error(combined_err)
            with get_db() as conn:
                conn.execute(
                    "UPDATE service_accounts SET last_error = ? WHERE id = ?",
                    (readable_err, sa_id),
                )

            if (
                "thành viên" in readable_err
                or "thiếu quyền" in readable_err
                or "Private Key" in readable_err
                or "Drive API" in readable_err
            ) and select_best_available_sa(exclude_ids=tried_sa_ids):
                state.sa_rotations += 1
                state.add_log(f"SA {sa_email} gặp lỗi ({readable_err}) -> Thử sang SA khác trong nhóm...")
                continue

            final_status = "failed"
            final_error = readable_err
            state.add_log(f"THẤT BẠI: {readable_err}")
            break

    except Exception as exc:
        logger.exception("Unexpected error in job %s", job_id)
        final_status = "failed"
        final_error = f"Lỗi hệ thống: {exc}"
        state.add_log(final_error)
    finally:
        finished_at = utc_now_iso()
        elapsed = max(1.0, time.monotonic() - start_monotonic)
        total_bytes = state.completed_attempts_bytes + state.current_attempt_bytes
        total_files = state.completed_attempts_files + state.current_attempt_files
        avg_speed = total_bytes / elapsed

        with get_db() as conn:
            conn.execute(
                """
                UPDATE job_runs
                SET status = ?,
                    finished_at = ?,
                    bytes_transferred = ?,
                    files_transferred = ?,
                    sa_rotations = ?,
                    sa_used_list = ?,
                    log_text = ?,
                    error_message = ?
                WHERE id = ?
                """,
                (
                    final_status,
                    finished_at,
                    total_bytes,
                    total_files,
                    state.sa_rotations,
                    json.dumps(state.sa_used_emails),
                    "\n".join(state.logs),
                    final_error,
                    state.run_id,
                ),
            )
            conn.execute(
                "UPDATE sync_jobs SET last_status = ? WHERE id = ?",
                ("success" if (is_dry_run and final_status == "success") else final_status, job_id),
            )

        ACTIVE_JOBS.pop(job_id, None)
        try:
            prune_job_runs_history()
        except Exception:
            pass

        if not is_dry_run:
            if final_status == "success":
                await notify_event(
                    "success",
                    f"Đồng bộ hoàn tất - {job['name']}",
                    [
                        f"Loại: {'SERVER-SIDE CLONE' if is_drive_to_drive else mode.upper()}",
                        f"Dung lượng truyền tải: {format_bytes(total_bytes)} ({total_files} file)",
                        f"Tốc độ trung bình: {format_bytes(avg_speed)}/s",
                        f"Thời gian chạy: {int(elapsed)} giây",
                        f"SA sử dụng: {len(state.sa_used_emails)} (Xoay vòng: {state.sa_rotations} lần)",
                    ],
                )
            elif final_status == "failed":
                await notify_event(
                    "error",
                    f"Job gặp lỗi - {job['name']}",
                    [
                        f"Lỗi: {final_error or 'Không xác định'}",
                        f"Đã tải trước khi dừng: {format_bytes(total_bytes)}",
                    ],
                )
