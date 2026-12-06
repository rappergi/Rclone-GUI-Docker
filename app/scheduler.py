import logging
from typing import Dict, Optional, Tuple

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from app.config import TZ
from app.database import get_db, prune_old_usage_logs
from app.job_runner import trigger_job_background

logger = logging.getLogger(__name__)

scheduler = AsyncIOScheduler(timezone=TZ)


def validate_cron_expression(expr: str) -> Tuple[bool, str]:
    clean = expr.strip()
    if not clean:
        return True, "Chạy thủ công (không đặt lịch)"
    try:
        CronTrigger.from_crontab(clean, timezone=TZ)
        return True, "Biểu thức Cron hợp lệ"
    except Exception as exc:
        return False, f"Biểu thức Cron 5 trường không hợp lệ: {exc}"


async def _scheduled_job_entry(job_id: int) -> None:
    ok, msg, _ = await trigger_job_background(job_id, trigger_type="schedule")
    if not ok:
        logger.info("Scheduled job %s skipped: %s", job_id, msg)


def reload_schedules() -> None:
    if not scheduler.running:
        return

    # Xóa các lịch job đồng bộ cũ và giữ lại job dọn dẹp hệ thống
    for existing in scheduler.get_jobs():
        if existing.id.startswith("sync_job_"):
            scheduler.remove_job(existing.id)

    with get_db() as conn:
        rows = conn.execute(
            "SELECT id, name, cron_expr, enabled FROM sync_jobs WHERE enabled = 1"
        ).fetchall()

    for row in rows:
        expr = (row["cron_expr"] or "").strip()
        if not expr:
            continue
        try:
            trigger = CronTrigger.from_crontab(expr, timezone=TZ)
            scheduler.add_job(
                _scheduled_job_entry,
                trigger=trigger,
                args=[int(row["id"])],
                id=f"sync_job_{row['id']}",
                name=row["name"],
                replace_existing=True,
                coalesce=True,
                max_instances=1,
            )
        except Exception as exc:
            logger.warning("Invalid cron expression on job %s (%s): %s", row["id"], expr, exc)


def get_next_run_map() -> Dict[int, Optional[str]]:
    result: Dict[int, Optional[str]] = {}
    if not scheduler.running:
        return result
    for sj in scheduler.get_jobs():
        if sj.id.startswith("sync_job_"):
            try:
                jid = int(sj.id.replace("sync_job_", ""))
                result[jid] = sj.next_run_time.isoformat() if sj.next_run_time else None
            except ValueError:
                pass
    return result


def start_scheduler() -> None:
    if not scheduler.running:
        scheduler.add_job(
            prune_old_usage_logs,
            "interval",
            hours=6,
            id="system_prune_usage",
            replace_existing=True,
        )
        scheduler.start()
    reload_schedules()


def stop_scheduler() -> None:
    if scheduler.running:
        scheduler.shutdown(wait=False)
