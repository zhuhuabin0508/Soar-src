"""P4 分析溯源 API：分析运行、证据时间线与分析包导出。"""
import json
from typing import Optional

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response

from app.core.analysis_ledger import export_pack, timeline
from app.dependencies import get_current_user, require_permission

router = APIRouter(
    prefix="/event-analysis",
    tags=["event-analysis"],
    dependencies=[Depends(get_current_user)],
)


@router.get("/events/{event_id}/timeline")
def get_timeline(
    event_id: int,
    include_summary: bool = Query(True),
    current_user=Depends(require_permission("alert", "view")),
):
    return timeline(event_id, include_summary=include_summary)


@router.get("/events/{event_id}/export")
def export_event_pack(
    event_id: int,
    current_user=Depends(require_permission("alert", "view")),
):
    pack = export_pack(event_id)
    body = json.dumps(pack, ensure_ascii=False, indent=2)
    filename = f"event-analysis-{event_id}.json"
    return Response(
        content=body,
        media_type="application/json; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
