import asyncio
import json
import os
import re
import shutil
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Generator, List, Optional, Tuple

from app.config import TMP_CONF_DIR, ensure_directories, resolve_sa_file_path


def get_rclone_binary() -> Optional[str]:
    return shutil.which("rclone")


async def get_rclone_version() -> Dict[str, Any]:
    binary = get_rclone_binary()
    if not binary:
        return {"available": False, "version": "Chưa cài đặt rclone", "arch": ""}
    try:
        proc = await asyncio.create_subprocess_exec(
            binary,
            "version",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=5.0)
        lines = [ln.strip() for ln in stdout.decode("utf-8", errors="replace").splitlines() if ln.strip()]
        version_line = lines[0] if lines else "rclone"
        arch_line = next((ln for ln in lines if "go/arch" in ln or "os/arch" in ln), "")
        return {
            "available": True,
            "version": version_line,
            "arch": arch_line.split(":")[-1].strip() if ":" in arch_line else arch_line,
        }
    except Exception as exc:
        return {"available": False, "version": f"Lỗi kiểm tra rclone: {exc}", "arch": ""}


def extract_google_drive_id(raw_value: str) -> str:
    """Tách mã ID sạch từ chuỗi người dùng nhập (hỗ trợ cả ID trực tiếp lẫn nguyên đường link URL Google Drive)."""
    text = (raw_value or "").strip()
    if not text:
        return ""
    m_folder = re.search(r"/folders/([a-zA-Z0-9_-]+)", text)
    if m_folder:
        return m_folder.group(1)
    m_query = re.search(r"[?&]id=([a-zA-Z0-9_-]+)", text)
    if m_query:
        return m_query.group(1)
    return text.split("?")[0].split("#")[0].strip("/")


def is_team_drive_root_id(drive_id: str) -> bool:
    """Phân biệt ID gốc của cả Bộ nhớ dùng chung (0A..., ~19 ký tự) với ID của 1 Thư mục cụ thể (1..., ~33 ký tự)."""
    clean = extract_google_drive_id(drive_id)
    return bool(clean.startswith("0A") and 15 <= len(clean) <= 25)


def _drive_root_config_line(drive_id: str) -> str:
    clean = extract_google_drive_id(drive_id)
    if is_team_drive_root_id(clean):
        return f"team_drive = {clean}"
    return f"root_folder_id = {clean}"


@contextmanager
def temp_gdrive_config(
    sa_filename: str,
    shared_drive_id: Optional[str] = None,
    src_shared_drive_id: Optional[str] = None,
) -> Generator[Path, None, None]:
    """Tạo file cấu hình Rclone cô lập cho từng tác vụ (tự nhận diện team_drive 0A... hoặc root_folder_id 1...)."""
    ensure_directories()
    sa_path = resolve_sa_file_path(sa_filename)
    if not sa_path.is_file():
        raise FileNotFoundError(f"Không tìm thấy file Service Account: {sa_filename}")

    conf_path = TMP_CONF_DIR / f"rclone_{uuid.uuid4().hex}.conf"
    sa_posix = str(sa_path).replace("\\", "/")
    lines = [
        "[gdrive]",
        "type = drive",
        "scope = drive",
        f"service_account_file = {sa_posix}",
        "stop_on_upload_limit = true",
        "server_side_across_configs = true",
    ]
    if shared_drive_id and extract_google_drive_id(shared_drive_id):
        lines.append(_drive_root_config_line(shared_drive_id))

    if src_shared_drive_id and extract_google_drive_id(src_shared_drive_id):
        lines.extend(
            [
                "",
                "[gdrive_src]",
                "type = drive",
                "scope = drive",
                f"service_account_file = {sa_posix}",
                "stop_on_upload_limit = true",
                "server_side_across_configs = true",
                _drive_root_config_line(src_shared_drive_id),
            ]
        )

    conf_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        if os.name != "nt":
            os.chmod(conf_path, 0o600)
        yield conf_path
    finally:
        try:
            conf_path.unlink(missing_ok=True)
        except OSError:
            pass


def translate_gdrive_error(stderr_text: str) -> str:
    low = stderr_text.lower()
    if "accessnotconfigured" in low or "drive api has not been used" in low:
        return "Google Drive API chưa được bật trong Google Cloud Project của Service Account này."
    if "service accounts do not have storage quota" in low:
        return "Thư mục đích đang nằm trên My Drive cá nhân (Service Account bắt buộc phải tải lên Thư mục thuộc Bộ nhớ dùng chung / Shared Drive)."
    if (
        "shared drive not found" in low
        or "directory not found" in low
        or "file not found" in low
        or ("teamdrive" in low and "404" in low)
        or ("error 404:" in low and "notfound" in low)
    ):
        return "Service Account chưa được cấp quyền truy cập vào Bộ nhớ dùng chung / Thư mục Drive này (hoặc ID không tồn tại). Hãy chia sẻ quyền cho email SA/Google Group rồi bấm '🛡 Kiểm tra SA'."
    if "insufficientfilepermissions" in low or "insufficient permissions" in low:
        return "Service Account thiếu quyền ghi/quản lý nội dung trên Bộ nhớ dùng chung / Thư mục này."
    if "invalid_grant" in low or "unauthorized_client" in low:
        return "Khóa Private Key của Service Account không hợp lệ hoặc đã bị thu hồi."
    if "userratelimitexceeded" in low or "upload limit" in low or "storagequotaexceeded" in low:
        return "Service Account đã chạm trần băng thông upload 750GB/24h của Google."
    lines = [ln.strip() for ln in stderr_text.splitlines() if ln.strip()]
    return lines[-1][:300] if lines else "Lỗi không xác định từ Rclone."


async def scan_shared_drives(sa_filename: str) -> Tuple[bool, List[Dict[str, str]], str]:
    """Liệt kê tất cả Bộ nhớ dùng chung (Shared Drives) mà Service Account có quyền truy cập."""
    binary = get_rclone_binary()
    if not binary:
        return False, [], "Không tìm thấy binary rclone trong hệ thống (hãy chạy qua Docker)."

    try:
        with temp_gdrive_config(sa_filename) as conf_path:
            proc = await asyncio.create_subprocess_exec(
                binary,
                "backend",
                "drives",
                "gdrive:",
                "--config",
                str(conf_path),
                "--contimeout",
                "10s",
                "--timeout",
                "20s",
                "--retries",
                "1",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=25.0)
            out_str = stdout.decode("utf-8", errors="replace").strip()
            err_str = stderr.decode("utf-8", errors="replace").strip()

            if proc.returncode != 0:
                return False, [], translate_gdrive_error(err_str or out_str)

            raw_list = json.loads(out_str) if out_str else []
            drives = [
                {"id": item["id"], "name": item.get("name", item["id"])}
                for item in raw_list
                if isinstance(item, dict) and item.get("id")
            ]
            return True, drives, f"Tìm thấy {len(drives)} Bộ nhớ dùng chung."
    except asyncio.TimeoutError:
        return False, [], "Quá thời gian chờ khi kết nối tới Google Drive API."
    except Exception as exc:
        return False, [], f"Lỗi quét Shared Drive: {exc}"


async def verify_sa_access(sa_filename: str, shared_drive_id: str) -> Tuple[bool, str]:
    """Kiểm tra nhanh quyền truy cập của 1 Service Account trên Shared Drive cụ thể."""
    binary = get_rclone_binary()
    if not binary:
        return False, "Không tìm thấy binary rclone."

    try:
        with temp_gdrive_config(sa_filename, shared_drive_id=shared_drive_id) as conf_path:
            proc = await asyncio.create_subprocess_exec(
                binary,
                "lsf",
                "gdrive:",
                "--max-depth",
                "1",
                "--config",
                str(conf_path),
                "--contimeout",
                "10s",
                "--timeout",
                "15s",
                "--retries",
                "1",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            _, stderr = await asyncio.wait_for(proc.communicate(), timeout=20.0)
            if proc.returncode == 0:
                return True, "Truy cập hợp lệ"
            err_str = stderr.decode("utf-8", errors="replace")
            return False, translate_gdrive_error(err_str)
    except asyncio.TimeoutError:
        return False, "Hết thời gian chờ kết nối Google Drive."
    except Exception as exc:
        return False, str(exc)


async def list_remote_directories(
    sa_filename: str,
    shared_drive_id: str,
    remote_subpath: str = "",
    include_files: bool = False,
) -> Tuple[bool, List[Dict[str, str]], List[Dict[str, Any]], str]:
    """Duyệt cây thư mục (và tệp tin nếu bật include_files) trên Google Shared Drive."""
    binary = get_rclone_binary()
    if not binary:
        return False, [], [], "Không tìm thấy binary rclone."

    clean_sub = remote_subpath.strip("/")
    target = f"gdrive:{clean_sub}" if clean_sub else "gdrive:"
    try:
        with temp_gdrive_config(sa_filename, shared_drive_id=shared_drive_id) as conf_path:
            cmd = [
                binary,
                "lsjson",
                target,
                "--max-depth",
                "1",
                "--no-modtime",
                "--no-mimetype",
                "--config",
                str(conf_path),
                "--contimeout",
                "10s",
                "--timeout",
                "20s",
                "--retries",
                "1",
            ]
            if not include_files:
                cmd.append("--dirs-only")

            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=25.0)
            if proc.returncode != 0:
                return False, [], [], translate_gdrive_error(stderr.decode("utf-8", errors="replace"))
            items = json.loads(stdout.decode("utf-8", errors="replace") or "[]")
            folders: List[Dict[str, str]] = []
            files: List[Dict[str, Any]] = []
            for it in items:
                name = it.get("Name", "")
                if not name:
                    continue
                full_path = f"{clean_sub}/{name}" if clean_sub else name
                if it.get("IsDir", not include_files):
                    folders.append({"name": name, "path": full_path})
                elif include_files:
                    files.append({"name": name, "path": full_path, "size": int(it.get("Size") or 0)})
            folders.sort(key=lambda x: x["name"].lower())
            files.sort(key=lambda x: x["name"].lower())
            return True, folders, files, "OK"
    except Exception as exc:
        return False, [], [], f"Không đọc được dữ liệu Shared Drive: {exc}"


async def create_remote_directory(
    sa_filename: str,
    shared_drive_id: str,
    remote_subpath: str,
) -> Tuple[bool, str]:
    binary = get_rclone_binary()
    if not binary:
        return False, "Không tìm thấy binary rclone."
    clean_sub = remote_subpath.strip("/")
    if not clean_sub:
        return False, "Tên thư mục không được để trống."
    try:
        with temp_gdrive_config(sa_filename, shared_drive_id=shared_drive_id) as conf_path:
            proc = await asyncio.create_subprocess_exec(
                binary,
                "mkdir",
                f"gdrive:{clean_sub}",
                "--config",
                str(conf_path),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            _, stderr = await asyncio.wait_for(proc.communicate(), timeout=20.0)
            if proc.returncode == 0:
                return True, f"Đã tạo thư mục '{clean_sub}' trên Shared Drive."
            return False, translate_gdrive_error(stderr.decode("utf-8", errors="replace"))
    except Exception as exc:
        return False, str(exc)


async def get_shared_drive_stats(
    sa_filename: str,
    shared_drive_id: str,
) -> Tuple[bool, Dict[str, int], str]:
    """Đếm tổng dung lượng và tổng số lượng file trên Shared Drive (kiểm tra giới hạn 400.000 mục của Google)."""
    binary = get_rclone_binary()
    if not binary:
        return False, {}, "Không tìm thấy binary rclone."
    try:
        with temp_gdrive_config(sa_filename, shared_drive_id=shared_drive_id) as conf_path:
            proc = await asyncio.create_subprocess_exec(
                binary,
                "size",
                "gdrive:",
                "--json",
                "--fast-list",
                "--config",
                str(conf_path),
                "--contimeout",
                "10s",
                "--timeout",
                "60s",
                "--retries",
                "1",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=90.0)
            if proc.returncode != 0:
                return False, {}, translate_gdrive_error(stderr.decode("utf-8", errors="replace"))
            data = json.loads(stdout.decode("utf-8", errors="replace") or "{}")
            return (
                True,
                {
                    "count": int(data.get("count") or 0),
                    "bytes": int(data.get("bytes") or 0),
                },
                "OK",
            )
    except asyncio.TimeoutError:
        return False, {}, "Quá thời gian chờ (90s) khi đếm file trên Shared Drive quá lớn."
    except Exception as exc:
        return False, {}, f"Không thể thống kê Shared Drive: {exc}"
