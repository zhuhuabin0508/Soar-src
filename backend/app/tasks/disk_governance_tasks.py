"""磁盘管控 Celery 任务：定时（或配置保存 / 手动触发后）执行一轮清理。"""
import logging

from app.core.celery_app import celery_app
from app.core.disk_governance import run_enforcement
from app.database import SessionLocal

logger = logging.getLogger(__name__)


@celery_app.task(name="disk_governance_check")
def disk_governance_check(trigger: str = "scheduled", module: str | None = None,
                          operator: str = "system") -> dict:
    """执行一轮磁盘管控；``module`` 非空时仅处理该模块（手动触发）。"""
    db = SessionLocal()
    try:
        result = run_enforcement(db, trigger=trigger, only=module, operator=operator)
    except Exception:  # noqa: BLE001
        logger.exception("磁盘管控执行失败: trigger=%s, module=%s", trigger, module)
        raise
    finally:
        db.close()
    if result.get("skipped"):
        logger.info("磁盘管控跳过（已有任务在执行）: trigger=%s", trigger)
    else:
        logger.info(
            "磁盘管控完成: trigger=%s, timed_out=%s, modules=%s",
            trigger, result.get("timed_out"), result.get("modules"),
        )
    return result
