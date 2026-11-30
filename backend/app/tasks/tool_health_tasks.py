"""工具健康检查定时任务（治理层：连通性探测/自动下线/恢复）。"""
from __future__ import annotations

import logging

from app.core.celery_app import celery_app
from app.core.tool_health import check_all_tools_health
from app.database import SessionLocal

logger = logging.getLogger(__name__)


@celery_app.task(name="check_tool_health")
def check_tool_health() -> dict:
    """每 15 分钟探测全部工具连通性；连续失败 3 次自动下线，恢复自动上线。"""
    db = SessionLocal()
    try:
        summary = check_all_tools_health(db)
        logger.info(
            "工具健康检查完成: total=%s checked=%s skipped=%s 下线=%s 恢复=%s",
            summary["total"], summary["checked"], summary["skipped"],
            summary["auto_disabled_now"], summary["recovered_now"],
        )
        return {k: v for k, v in summary.items() if k != "results"}
    finally:
        db.close()
