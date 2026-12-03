"""组织架构 API。

维护全平台唯一的组织树。权限分三档：
- ``org:view``：查看整棵树；
- ``org:edit``：全局维护（新增、改名、排序、停用、调整上级）；
- ``org:edit_subtree``：只维护自己所属节点及其下级，不能改锚点、不能移动节点。
"""
import logging
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.audit import get_client_ip, log_audit
from app.core.data_scope import (
    OrgScope,
    resolve_org_maintain_scope,
    resolve_org_scope,
)
from app.core.timezone import to_beijing_iso
from app.database import get_db
from app.dependencies import (
    get_current_user,
    has_permission_for_user,
    is_admin,
    require_any_permission,
    require_permission,
)
from app.models.org_node import OrgNode
from app.models.user import User

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/org-nodes",
    tags=["org-nodes"],
    dependencies=[Depends(get_current_user)],
)


class OrgNodeCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=128)
    code: str | None = Field(None, max_length=64)
    parent_id: int | None = None
    sort_order: int = 0
    status: Literal["active", "disabled"] = "active"


class OrgNodeUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=128)
    code: str | None = Field(None, max_length=64)
    parent_id: int | None = None
    sort_order: int | None = None
    status: Literal["active", "disabled"] | None = None


def _clean_name(raw: str) -> str:
    name = (raw or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="组织节点名称不能为空")
    if len(name) > 128:
        raise HTTPException(status_code=400, detail="组织节点名称不能超过 128 个字符")
    return name


def _clean_code(raw: str | None) -> str | None:
    if raw is None:
        return None
    code = raw.strip()
    if not code:
        return None
    if len(code) > 64:
        raise HTTPException(status_code=400, detail="组织节点编码不能超过 64 个字符")
    return code


def _sibling_name_exists(
    db: Session,
    parent_id: int | None,
    name: str,
    exclude_id: int | None = None,
) -> bool:
    query = db.query(OrgNode.id).filter(
        OrgNode.parent_id.is_(None) if parent_id is None else OrgNode.parent_id == parent_id,
        func.lower(OrgNode.name) == name.lower(),
    )
    if exclude_id is not None:
        query = query.filter(OrgNode.id != exclude_id)
    return query.first() is not None


def _code_exists(db: Session, code: str, exclude_id: int | None = None) -> bool:
    query = db.query(OrgNode.id).filter(func.lower(OrgNode.code) == code.lower())
    if exclude_id is not None:
        query = query.filter(OrgNode.id != exclude_id)
    return query.first() is not None


def _would_create_cycle(db: Session, node_id: int, new_parent_id: int | None) -> bool:
    """把 node 挂到 new_parent 下是否会成环。"""
    if new_parent_id is None:
        return False
    current: int | None = new_parent_id
    seen: set[int] = set()
    while current is not None and current not in seen:
        if current == node_id:
            return True
        seen.add(current)
        current = (
            db.query(OrgNode.parent_id)
            .filter(OrgNode.id == current)
            .scalar()
        )
    return False


def _anchor_active(db: Session, scope: OrgScope) -> bool:
    if scope.all or scope.root_node_id is None:
        return False
    anchor = db.query(OrgNode).filter(OrgNode.id == scope.root_node_id).first()
    return bool(anchor and anchor.status == "active")


def _can_edit_node(node: OrgNode, scope: OrgScope, anchor_active: bool) -> bool:
    if scope.all:
        return True
    if scope.root_node_id is None or not anchor_active:
        return False
    return node.id in scope.node_ids and node.id != scope.root_node_id


def _can_create_child(node: OrgNode, scope: OrgScope, anchor_active: bool) -> bool:
    if scope.all:
        return True
    if scope.root_node_id is None or not anchor_active:
        return False
    return node.id in scope.node_ids


def _node_payload(node: OrgNode, scope: OrgScope, anchor_active: bool) -> dict:
    return {
        "id": node.id,
        "parent_id": node.parent_id,
        "name": node.name,
        "code": node.code,
        "status": node.status,
        "sort_order": node.sort_order,
        "created_at": to_beijing_iso(node.created_at),
        "updated_at": to_beijing_iso(node.updated_at),
        "editable": _can_edit_node(node, scope, anchor_active),
        "can_create_child": _can_create_child(node, scope, anchor_active),
    }


def _scope_payload(scope: OrgScope) -> dict:
    return {
        "all": scope.all,
        "root_node_id": scope.root_node_id,
        "node_ids": sorted(scope.node_ids),
    }


def _audit(
    db: Session,
    request: Request,
    user: User,
    action: str,
    node: OrgNode,
    detail: dict,
) -> None:
    log_audit(
        db,
        user_id=user.id,
        username=user.username,
        action=action,
        resource_type="org_node",
        resource_id=str(node.id),
        detail=detail,
        ip_address=get_client_ip(request) if request else None,
    )


@router.get("")
def list_org_nodes(
    db: Session = Depends(get_db),
    current: User = Depends(require_permission("org", "view")),
) -> dict:
    """返回整棵树（含停用节点），每个节点带 editable / can_create_child。"""
    scope = resolve_org_maintain_scope(db, current)
    anchor_active = _anchor_active(db, scope)
    nodes = db.query(OrgNode).order_by(OrgNode.sort_order, OrgNode.id).all()
    node_ids = {node.id for node in nodes}
    children: dict[int | None, list[OrgNode]] = {}
    for node in nodes:
        parent_key = node.parent_id if node.parent_id in node_ids else None
        children.setdefault(parent_key, []).append(node)

    def build(parent_id: int | None, seen: set[int]) -> list[dict]:
        result: list[dict] = []
        for node in children.get(parent_id, []):
            if node.id in seen:
                continue
            seen.add(node.id)
            payload = _node_payload(node, scope, anchor_active)
            payload["children"] = build(node.id, seen)
            result.append(payload)
        return result

    items = build(None, set())
    return {
        "items": items,
        "total": len(nodes),
        "scope": _scope_payload(scope),
    }


@router.get("/options")
def org_node_options(
    db: Session = Depends(get_db),
    current: User = Depends(
        require_any_permission(
            ("org", "view"),
            ("user", "edit"),
            ("asset_list", "view"),
        )
    ),
) -> dict:
    """活跃节点选项，供用户管理、资产表单下拉使用。

    admin 或 ``org:view`` 返回整棵树；其他调用人只返回自己数据/维护范围内的节点。
    """
    query = db.query(OrgNode).filter(OrgNode.status == "active")
    if not (is_admin(current, db) or has_permission_for_user(db, current, "org", "view")):
        data_scope = resolve_org_scope(db, current)
        maintain_scope = resolve_org_maintain_scope(db, current)
        if not (data_scope.all or maintain_scope.all):
            allowed = set(data_scope.node_ids) | set(maintain_scope.node_ids)
            query = query.filter(OrgNode.id.in_(allowed))
    nodes = query.order_by(OrgNode.sort_order, OrgNode.id).all()
    return {
        "items": [
            {
                "id": node.id,
                "parent_id": node.parent_id,
                "name": node.name,
                "code": node.code,
            }
            for node in nodes
        ]
    }


@router.post("")
def create_org_node(
    body: OrgNodeCreate,
    request: Request,
    db: Session = Depends(get_db),
    current: User = Depends(
        require_any_permission(("org", "edit"), ("org", "edit_subtree"))
    ),
) -> dict:
    scope = resolve_org_maintain_scope(db, current)
    if not scope.all and scope.root_node_id is None:
        raise HTTPException(status_code=403, detail="没有组织架构维护权限")

    parent: OrgNode | None = None
    if body.parent_id is None:
        if not scope.all:
            raise HTTPException(status_code=403, detail="只有全局维护者可以创建根节点")
        if db.query(OrgNode).filter(OrgNode.parent_id.is_(None)).first():
            raise HTTPException(status_code=400, detail="组织树已存在根节点")
    else:
        parent = db.query(OrgNode).filter(OrgNode.id == body.parent_id).first()
        if parent is None:
            raise HTTPException(status_code=404, detail="上级组织节点不存在")
        if parent.status != "active":
            raise HTTPException(status_code=400, detail="上级组织节点已停用")
        if not scope.all and parent.id not in scope.node_ids:
            raise HTTPException(status_code=403, detail="不能在维护范围外新增节点")

    name = _clean_name(body.name)
    code = _clean_code(body.code)
    if _sibling_name_exists(db, body.parent_id, name):
        raise HTTPException(status_code=400, detail="同级已存在同名组织节点")
    if code and _code_exists(db, code):
        raise HTTPException(status_code=400, detail="组织节点编码已存在")

    node = OrgNode(
        parent_id=body.parent_id,
        name=name,
        code=code,
        status=body.status,
        sort_order=body.sort_order,
    )
    db.add(node)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail="组织节点名称或编码重复") from exc
    db.refresh(node)
    _audit(
        db, request, current, "create", node,
        {"name": node.name, "code": node.code, "parent_id": node.parent_id},
    )
    db.commit()
    return _node_payload(node, scope, _anchor_active(db, scope))


@router.patch("/{node_id}")
def update_org_node(
    node_id: int,
    body: OrgNodeUpdate,
    request: Request,
    db: Session = Depends(get_db),
    current: User = Depends(
        require_any_permission(("org", "edit"), ("org", "edit_subtree"))
    ),
) -> dict:
    node = db.query(OrgNode).filter(OrgNode.id == node_id).first()
    if node is None:
        raise HTTPException(status_code=404, detail="组织节点不存在")

    scope = resolve_org_maintain_scope(db, current)
    anchor_active = _anchor_active(db, scope)
    if not scope.all:
        if scope.root_node_id is None or node.id not in scope.node_ids:
            raise HTTPException(status_code=403, detail="组织节点不在维护范围内")
        if node.id == scope.root_node_id:
            raise HTTPException(status_code=403, detail="不能修改维护范围的锚点节点")
        if not anchor_active:
            raise HTTPException(status_code=403, detail="锚点节点已停用，当前为只读")
        if "parent_id" in body.model_fields_set:
            raise HTTPException(status_code=403, detail="子树维护者不能调整上级节点")

    fields_set = body.model_fields_set
    old_data = {
        "name": node.name,
        "code": node.code,
        "parent_id": node.parent_id,
        "status": node.status,
        "sort_order": node.sort_order,
    }

    if "parent_id" in fields_set:
        new_parent_id = body.parent_id
        if new_parent_id == node.id:
            raise HTTPException(status_code=400, detail="不能把节点挂到自己下面")
        if new_parent_id is None:
            existing_root = (
                db.query(OrgNode)
                .filter(OrgNode.parent_id.is_(None), OrgNode.id != node.id)
                .first()
            )
            if existing_root:
                raise HTTPException(status_code=400, detail="组织树只允许一个根节点")
        else:
            new_parent = db.query(OrgNode).filter(OrgNode.id == new_parent_id).first()
            if new_parent is None:
                raise HTTPException(status_code=404, detail="上级组织节点不存在")
            if new_parent.status != "active":
                raise HTTPException(status_code=400, detail="上级组织节点已停用")
            if _would_create_cycle(db, node.id, new_parent_id):
                raise HTTPException(status_code=400, detail="不能把节点挂到自己的子孙下面")
        node.parent_id = new_parent_id

    if "name" in fields_set:
        if body.name is None:
            raise HTTPException(status_code=400, detail="组织节点名称不能为空")
        name = _clean_name(body.name)
        parent_id = node.parent_id
        if _sibling_name_exists(db, parent_id, name, exclude_id=node.id):
            raise HTTPException(status_code=400, detail="同级已存在同名组织节点")
        node.name = name

    if "code" in fields_set:
        code = _clean_code(body.code)
        if code and _code_exists(db, code, exclude_id=node.id):
            raise HTTPException(status_code=400, detail="组织节点编码已存在")
        node.code = code

    if "sort_order" in fields_set and body.sort_order is not None:
        node.sort_order = body.sort_order
    if "status" in fields_set and body.status is not None:
        node.status = body.status

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail="组织节点名称或编码重复") from exc
    db.refresh(node)
    _audit(
        db, request, current, "update", node,
        {"before": old_data, "after": {
            "name": node.name,
            "code": node.code,
            "parent_id": node.parent_id,
            "status": node.status,
            "sort_order": node.sort_order,
        }},
    )
    db.commit()
    return _node_payload(node, scope, anchor_active)
