import os
import shutil
from pathlib import Path
from typing import Any, Dict, Optional

from app.config import DATA_DIR


def _read_cpu_temp_celsius() -> Optional[float]:
    """Đọc nhiệt độ CPU Raspberry Pi / Linux trực tiếp từ kernel sysfs (0 tốn CPU)."""
    thermal_paths = (
        Path("/sys/class/thermal/thermal_zone0/temp"),
        Path("/sys/devices/virtual/thermal/thermal_zone0/temp"),
    )
    for p in thermal_paths:
        try:
            if p.is_file():
                raw = p.read_text(encoding="utf-8").strip()
                if raw.isdigit() or (raw.startswith("-") and raw[1:].isdigit()):
                    val = float(raw)
                    return round(val / 1000.0 if val > 200 else val, 1)
        except OSError:
            pass
    return None


def _read_meminfo() -> Optional[Dict[str, Any]]:
    """Đọc thông số RAM hệ thống từ /proc/meminfo trên Linux."""
    mem_path = Path("/proc/meminfo")
    if not mem_path.is_file():
        return None
    try:
        info: Dict[str, int] = {}
        for line in mem_path.read_text(encoding="utf-8").splitlines():
            if ":" not in line:
                continue
            k, rest = line.split(":", 1)
            parts = rest.strip().split()
            if parts and parts[0].isdigit():
                info[k.strip()] = int(parts[0]) * 1024  # kB -> Bytes
        total = info.get("MemTotal", 0)
        avail = info.get("MemAvailable", info.get("MemFree", 0))
        if total <= 0:
            return None
        used = max(0, total - avail)
        return {
            "total_bytes": total,
            "used_bytes": used,
            "available_bytes": avail,
            "percent": round((used / total) * 100.0, 1),
        }
    except OSError:
        return None


def _read_loadavg() -> Optional[float]:
    try:
        if hasattr(os, "getloadavg"):
            return round(os.getloadavg()[0], 2)
    except OSError:
        pass
    load_path = Path("/proc/loadavg")
    if load_path.is_file():
        try:
            first = load_path.read_text(encoding="utf-8").split()[0]
            return round(float(first), 2)
        except (OSError, ValueError, IndexError):
            pass
    return None


def get_pi_system_health() -> Dict[str, Any]:
    disk_info: Optional[Dict[str, Any]] = None
    try:
        target = DATA_DIR if DATA_DIR.exists() else Path("/")
        du = shutil.disk_usage(str(target))
        if du.total > 0:
            disk_info = {
                "total_bytes": du.total,
                "used_bytes": du.used,
                "free_bytes": du.free,
                "percent": round((du.used / du.total) * 100.0, 1),
            }
    except OSError:
        pass

    return {
        "cpu_temp_c": _read_cpu_temp_celsius(),
        "load_1m": _read_loadavg(),
        "memory": _read_meminfo(),
        "data_disk": disk_info,
    }
