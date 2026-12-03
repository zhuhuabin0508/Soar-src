"""统一资产 Celery 任务：归集、同步策略扫描（策略定时在 M5 补齐）。"""
from __future__ import annotations

import logging

from app.core.celery_app import celery_app
from app.core.unified_asset.constants import RECONCILE_TASK_SOFT_TIME_LIMIT, RECONCILE_TASK_TIME_LIMIT
from app.core.unified_asset.reconcile import ReconcileError, reconcile_unified_assets
from app.database import SessionLocal

logger = logging.getLogger(__name__)


@celery_app.task(
    name="reconcile_unified_assets",
    soft_time_limit=RECONCILE_TASK_SOFT_TIME_LIMIT,
    time_limit=RECONCILE_TASK_TIME_LIMIT,
)
def reconcile_unified_assets_task(
    source_types: list[str] | None = None,
    device_ids: list[int] | None = None,
    trigger: str = "scheduled",
    deactivate_missing_links: bool = False,
) -> dict:
    db = SessionLocal()
    try:
        result = reconcile_unified_assets(
            db,
            source_types=source_types,
            device_ids=device_ids,
            trigger=trigger,
            deactivate_missing_links=deactivate_missing_links,
            raise_on_error=True,
        )
        logger.info("归集任务完成 trigger=%s result=%s", trigger, result.get("status"))
        return result
    except ReconcileError:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.exception("归集任务异常: %s", exc)
        db.rollback()
        raise
    finally:
        db.close()