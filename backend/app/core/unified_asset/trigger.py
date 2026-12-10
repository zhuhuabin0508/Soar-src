"""手动触发归集：dry_run / 同步 / Celery 异步。"""
from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.orm import Session

from app.core.unified_asset.reconcile import ReconcileError, reconcile_unified_assets
from app.database import SessionLocal

logger = logging.getLogger(__name__)


class ReconcileDispatchError(RuntimeError):
    """Celery 派发失败。"""


def trigger_reconcile(
    db: Session,
    *,
    source_types: list[str] | None,
    device_ids: list[int] | None,
    dry_run: bool,
    deactivate_missing_links: bool,
    async_run: bool,
    actor_user_id: int = 0,
    actor_username: str = "system",
) -> dict[str, Any]:
    if dry_run:
        db_dry = SessionLocal()
        try:
            result = reconcile_unified_assets(
                db_dry,
                source_types=source_types,
                device_ids=device_ids,
                trigger="manual",
                dry_run=True,
                deactivate_missing_links=False,
                actor_user_id=actor_user_id,
                actor_username=actor_username,
            )
            return {"mode": "dry_run", **result}
        finally:
            db_dry.close()

    if not async_run:
        try:
            result = reconcile_unified_assets(
                db,
                source_types=source_types,
                device_ids=device_ids,
                trigger="manual",
                dry_run=False,
                deactivate_missing_links=deactivate_missing_links,
                raise_on_error=True,
                actor_user_id=actor_user_id,
                actor_username=actor_username,
            )
        except ReconcileError as exc:
            return {
                "mode": "sync",
                "status": "failed",
                "error": str(exc),
            }
        return {"mode": "sync", **result}

    from app.tasks.unified_asset_tasks import reconcile_unified_assets_task

    try:
        task = reconcile_unified_assets_task.delay(
            source_types=source_types,
            device_ids=device_ids,
            trigger="manual",
            deactivate_missing_links=deactivate_missing_links,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("归集任务派发失败: %s", exc)
        raise ReconcileDispatchError(str(exc)) from exc

    return {
        "mode": "async",
        "task_id": task.id,
        "message": "归集任务已派发",
    }