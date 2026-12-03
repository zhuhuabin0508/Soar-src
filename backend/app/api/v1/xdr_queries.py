"""D3 XDR 查询游标 API：预算消耗与游标查看。"""
from typing import Optional

from fastapi import APIRouter, Depends, Query

from app.dependencies import get_current_user, require_permission
from app.tools.xdr_query import cursor_stats, list_cursors

router = APIRouter(
    prefix="/xdr-queries",
    tags=["xdr-queries"],
    dependencies=[Depends(get_current_user)],
)


@router.get("/stats")
def get_stats(current_user=Depends(require_permission("device", "view"))):
    return cursor_stats()


@router.get("/cursors")
def get_cursors(
    run_id: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=500),
    current_user=Depends(require_permission("device", "view")),
):
    return {"items": list_cursors(run_id=run_id, status=status, limit=limit)}
