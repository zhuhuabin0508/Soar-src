"""数据范围摘要 API。

供页面展示「当前数据范围」提示，让用户明确列表数据是按组织权限过滤过的。
只返回调用人本来就有权看到的节点名称，不泄露范围外组织信息。
"""
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.data_scope import resolve_org_scope
from app.database import get_db
from app.dependencies import get_current_user
from app.models.org_node import OrgNode
from app.models.user import User

router = APIRouter(
    prefix="/data-scope",
    tags=["data-scope"],
    dependencies=[Depends(get_current_user)],
)

# 名称最多返回 20 个，避免全量范围或大子树导致响应过大
_NAME_LIMIT = 20


@router.get("/summary")
def get_data_scope_summary(
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """返回当前账号的可见组织节点摘要（用于页面范围提示）。"""
    scope = resolve_org_scope(db, current)
    if scope.all:
        return {"all": True, "node_count": 0, "node_names": [], "truncated": False}

    node_ids = sorted(scope.node_ids)
    if not node_ids:
        return {"all": False, "node_count": 0, "node_names": [], "truncated": False}

    rows = (
        db.query(OrgNode.id, OrgNode.name)
        .filter(OrgNode.id.in_(node_ids))
        .order_by(OrgNode.sort_order, OrgNode.id)
        .all()
    )
    names = [row.name for row in rows]
    return {
        "all": False,
        "node_count": len(node_ids),
        "node_names": names[:_NAME_LIMIT],
        "truncated": len(names) > _NAME_LIMIT,
    }
