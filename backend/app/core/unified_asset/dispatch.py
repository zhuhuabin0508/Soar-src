"""同步成功后派发归集任务（不依赖 FastAPI，可供 API 与 Celery 回调使用）。"""
from __future__ import annotations

import logging

from app.config import settings

logger = logging.getLogger(__name__)


def dispatch_reconcile_after_sync(
    *,
    source_types: list[str],
    device_ids: list[int] | None = None,
    full_snapshot: bool = False,
    trigger: str = "after_sync",
) -> None:
    """失败仅记日志，不阻断上游同步响应。"""
    if not settings.UNIFIED_ASSET_ENABLED:
        logger.debug("统一资产归集未启用，跳过派发 source_types=%s", source_types)
        return
    from app.tasks.unified_asset_tasks import reconcile_unified_assets_task

    try:
        reconcile_unified_assets_task.delay(
            source_types=source_types,
            device_ids=device_ids,
            trigger=trigger,
            deactivate_missing_links=full_snapshot,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "同步后派发归集失败 source_types=%s err=%s",
            source_types,
            exc,
        )