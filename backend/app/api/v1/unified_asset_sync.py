"""统一资产：归集触发、历史与同步策略（策略扫描在 M5 补齐）。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.core.unified_asset.read import (
    get_reconcile_run,
    list_reconcile_runs,
    list_sync_policies,
)
from app.core.unified_asset.trigger import ReconcileDispatchError, trigger_reconcile
from app.database import get_db
from app.dependencies import require_permission
from app.models.user import User
from app.schemas.unified_asset import ReconcileRequest

router = APIRouter(prefix="/unified-asset-sync", tags=["unified-asset-sync"])


@router.post("/reconcile", dependencies=[Depends(require_permission("asset_discovery", "edit"))])
def unified_asset_sync_reconcile(
    body: ReconcileRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("asset_discovery", "edit")),
) -> dict:
    """手动触发归集。"""
    source_types = body.source_types or None
    device_ids = body.device_ids or None
    try:
        result = trigger_reconcile(
            db,
            source_types=source_types,
            device_ids=device_ids,
            dry_run=body.dry_run,
            deactivate_missing_links=body.deactivate_missing_links,
            async_run=body.async_run,
            actor_user_id=int(user.id),
            actor_username=user.username or "",
        )
    except ReconcileDispatchError as exc:
        raise HTTPException(
            status_code=503,
            detail="归集任务派发失败，请检查 Celery/Redis",
        ) from exc
    if result.get("mode") == "sync" and result.get("status") == "failed":
        raise HTTPException(
            status_code=500,
            detail=result.get("error") or "归集失败",
        )
    return result


@router.get(
    "/reconcile/runs",
    dependencies=[Depends(require_permission("asset_discovery", "view"))],
)
def unified_asset_sync_reconcile_runs(
    limit: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
) -> dict:
    return list_reconcile_runs(db, limit=limit)


@router.get(
    "/reconcile/runs/{run_id}",
    dependencies=[Depends(require_permission("asset_discovery", "view"))],
)
def unified_asset_sync_reconcile_run(
    run_id: int,
    db: Session = Depends(get_db),
) -> dict:
    data = get_reconcile_run(db, run_id)
    if data is None:
        raise HTTPException(status_code=404, detail="归集记录不存在")
    return data


@router.get(
    "/policies",
    dependencies=[Depends(require_permission("asset_discovery", "view"))],
)
def unified_asset_sync_policies(
    device_id: int | None = Query(None),
    db: Session = Depends(get_db),
) -> dict:
    """M5 补齐默认策略后返回；当前仅列出已有行。"""
    return list_sync_policies(db, device_id=device_id)


@router.put(
    "/policies/{policy_id}",
    dependencies=[Depends(require_permission("asset_discovery", "edit"))],
)
def unified_asset_sync_policy_update(policy_id: int) -> None:
    _ = policy_id
    raise HTTPException(status_code=501, detail="同步策略写接口依赖 M5，尚未实现")


@router.post(
    "/policies/{policy_id}/run",
    dependencies=[Depends(require_permission("asset_discovery", "edit"))],
)
def unified_asset_sync_policy_run(policy_id: int) -> None:
    _ = policy_id
    raise HTTPException(status_code=501, detail="策略即时执行依赖 M5，尚未实现")