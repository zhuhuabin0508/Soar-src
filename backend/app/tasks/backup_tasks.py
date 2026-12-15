"""备份定时任务：由 Celery Beat 每分钟触发，检查是否到达自动备份计划时间。"""
import logging

from app.core.celery_app import celery_app

logger = logging.getLogger(__name__)

# 策略允许的最大执行超时为 720 分钟，任务时间限制需覆盖它并留出余量
_MAX_SECONDS = 720 * 60 + 600


@celery_app.task(name="scan_backup_schedule", soft_time_limit=_MAX_SECONDS, time_limit=_MAX_SECONDS + 120)
def scan_backup_schedule() -> dict:
    """到达计划时间时在 Worker 中执行备份并清理过期备份。"""
    from app.api.v1.backup import run_scheduled_backup_if_due

    result = run_scheduled_backup_if_due()
    if result.get("ran"):
        logger.info("定时备份执行完成: %s", result)
    return result
