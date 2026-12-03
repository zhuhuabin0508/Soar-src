"""L2 事件脊柱 API：状态统计、DLQ 列表、单条/批量重放。"""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.api.v1.alert_rules import _log_audit
from app.core.event_spine import list_spine, replay_by_status, replay_one, spine_stats
from app.dependencies import get_current_user, require_permission

router = APIRouter(
    prefix="/event-spine",
    tags=["event-spine"],
    dependencies=[Depends(get_current_user)],
)


class ReplayBody(BaseModel):
    status: str = Field("failed", description="待重放状态：failed / pending")
    limit: int = Field(50, ge=1, le=500)


@router.get("/stats")
def get_stats(current_user=Depends(require_permission("device", "view"))):
    return spine_stats()


@router.get("/events")
def get_events(
    status: Optional[str] = Query(None),
    limit: int = Query(100, ge=1, le=500),
    current_user=Depends(require_permission("device", "view")),
):
    return {"items": list_spine(status=status, limit=limit)}


@router.post("/{spine_id}/replay")
def replay_event(
    spine_id: int,
    request: Request,
    current_user=Depends(require_permission("device", "edit")),
):
    if not replay_one(spine_id):
        raise HTTPException(404, detail="事件不存在")
    _log_audit(request, "event_spine.replay", f"重放事件脊柱 #{spine_id}", current_user)
    return {"id": spine_id, "status": "pending"}


@router.post("/replay")
def replay_batch(
    body: ReplayBody,
    request: Request,
    current_user=Depends(require_permission("device", "edit")),
):
    # 仅允许重放待处理/失败事件，避免把 done/processing 重置为 pending 造成批量重复入库
    if body.status not in ("pending", "failed"):
        raise HTTPException(422, detail="status 仅支持 pending / failed")
    count = replay_by_status(status=body.status, limit=body.limit)
    _log_audit(request, "event_spine.replay_batch", f"批量重放 {count} 条（{body.status}）", current_user)
    return {"replayed": count, "status": body.status}
