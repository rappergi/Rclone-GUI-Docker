import os
import tempfile
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_local_config_env() -> None:
    """Đọc bổ sung config.env khi chạy trực tiếp ngoài Docker (không ghi đè biến môi trường đã truyền sẵn)."""
    env_file = BASE_DIR / "config.env"
    if not env_file.is_file():
        return
    try:
        for raw_line in env_file.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            k = key.strip()
            v = val.strip().strip("'\"")
            if k and k not in os.environ:
                os.environ[k] = v
    except OSError:
        pass


_load_local_config_env()

# Trên Docker dùng /config, /data và /host_sa; khi chạy trực tiếp trên máy dùng thư mục cục bộ
CONFIG_DIR = Path(os.getenv("CONFIG_DIR", str(BASE_DIR / "config"))).resolve()
DATA_DIR = Path(os.getenv("DATA_DIR", str(BASE_DIR / "sample_data"))).resolve()
HOST_SA_DIR = Path(os.getenv("HOST_SA_DIR", str(BASE_DIR / "sa_host"))).resolve()

SA_DIR = CONFIG_DIR / "sa"
DB_PATH = CONFIG_DIR / "rclone_gui.db"

# Ưu tiên lưu file rclone.conf tạm trên RAM Disk (/dev/shm) của Linux/Docker để bảo vệ 100% thẻ nhớ SD trên Raspberry Pi
_SHM_PATH = Path("/dev/shm")
if _SHM_PATH.is_dir() and os.access(_SHM_PATH, os.W_OK):
    TMP_CONF_DIR = (_SHM_PATH / "rclone_pi_gui_conf").resolve()
else:
    TMP_CONF_DIR = (Path(tempfile.gettempdir()) / "rclone_pi_gui_conf").resolve()

APP_PASSWORD = os.getenv("APP_PASSWORD", "").strip()
SECRET_KEY = os.getenv("SECRET_KEY", "rclone-pi4-default-secret-key").strip()
DEFAULT_SA_DAILY_LIMIT_GB = float(os.getenv("SA_DAILY_LIMIT_GB", "720"))
DEFAULT_SESSION_TIMEOUT_MINUTES = int(os.getenv("SESSION_TIMEOUT_MINUTES", "30"))
TZ = os.getenv("TZ", "Asia/Ho_Chi_Minh")


def ensure_directories() -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    SA_DIR.mkdir(parents=True, exist_ok=True)
    TMP_CONF_DIR.mkdir(parents=True, exist_ok=True)
    for ro_dir in (DATA_DIR, HOST_SA_DIR):
        if not ro_dir.exists():
            try:
                ro_dir.mkdir(parents=True, exist_ok=True)
            except OSError:
                pass


def resolve_sa_file_path(sa_filename: str) -> Path:
    """Phân giải an toàn đường dẫn file JSON của SA (hỗ trợ cả file upload vào /config/sa và file mount sẵn tại /host_sa)."""
    if sa_filename.startswith("host:"):
        rel = sa_filename[5:].strip().lstrip("/\\")
        base = HOST_SA_DIR.resolve()
        target = (base / rel).resolve() if rel else base
    else:
        rel = sa_filename.strip().lstrip("/\\")
        base = SA_DIR.resolve()
        target = (base / rel).resolve() if rel else base

    if target != base and base not in target.parents:
        raise ValueError("Đường dẫn Service Account không hợp lệ.")
    return target
