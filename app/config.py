import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

# Trên Docker dùng /config và /data; khi chạy test trực tiếp trên máy dùng ./config và ./sample_data
CONFIG_DIR = Path(os.getenv("CONFIG_DIR", str(BASE_DIR / "config"))).resolve()
DATA_DIR = Path(os.getenv("DATA_DIR", str(BASE_DIR / "sample_data"))).resolve()

SA_DIR = CONFIG_DIR / "sa"
TMP_CONF_DIR = CONFIG_DIR / "tmp_conf"
DB_PATH = CONFIG_DIR / "rclone_gui.db"

APP_PASSWORD = os.getenv("APP_PASSWORD", "").strip()
SECRET_KEY = os.getenv("SECRET_KEY", "rclone-pi4-default-secret-key").strip()
DEFAULT_SA_DAILY_LIMIT_GB = float(os.getenv("SA_DAILY_LIMIT_GB", "720"))
TZ = os.getenv("TZ", "Asia/Ho_Chi_Minh")


def ensure_directories() -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    SA_DIR.mkdir(parents=True, exist_ok=True)
    TMP_CONF_DIR.mkdir(parents=True, exist_ok=True)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
