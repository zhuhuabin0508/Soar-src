"""组织架构 API。

维护全平台唯一的组织树。角色权限只分两档：
- ``org:view``：查看整棵树；
- ``org:edit``：全局维护（新增、改名、排序、停用、调整上级）。

节点级维护权在用户管理里按授权配置（``user_org_grants.can_maintain``，
可选含下级），接口按维护范围实时计算每个节点的 ``editable`` /
``can_create_child``。
"""
import logging
import re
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
from app.models.org_node import OrgNode, UserOrgGrant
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


class OrgNodeGrantCreate(BaseModel):
    """组织节点授权：给用户授予该节点的数据查看 / 节点维护能力。"""

    user_id: int
    can_view: bool = True
    can_maintain: bool = False
    include_descendants: bool = False


def _clean_name(raw: str) -> str:
    name = (raw or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="组织节点名称不能为空")
    if len(name) > 128:
        raise HTTPException(status_code=400, detail="组织节点名称不能超过 128 个字符")
    return name


def _norm_sibling_name(name: str) -> str:
    """同级重名比较：去掉空白，统一全角半角括号。"""
    return re.sub(r"\s+", "", name or "").replace("（", "(").replace("）", ")").lower()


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
    query = db.query(OrgNode.id, OrgNode.name).filter(
        OrgNode.parent_id.is_(None) if parent_id is None else OrgNode.parent_id == parent_id,
    )
    if exclude_id is not None:
        query = query.filter(OrgNode.id != exclude_id)
    wanted = _norm_sibling_name(name)
    return any(_norm_sibling_name(item_name) == wanted for _id, item_name in query.all())


def _next_org_code(db: Session) -> str:
    """生成未占用的数字编码。现有编码能转成数字时，从最大值往后排。"""
    used = {
        str(code).strip().lower()
        for (code,) in db.query(OrgNode.code).filter(OrgNode.code.isnot(None)).all()
        if str(code).strip()
    }
    max_n = 0
    for code in used:
        if code.isdigit():
            max_n = max(max_n, int(code))
    candidate = max_n + 1
    while str(candidate) in used:
        candidate += 1
    return str(candidate)


def _ensure_org_code(db: Session, raw: str | None, exclude_id: int | None = None) -> str:
    code = _clean_code(raw)
    if not code:
        code = _next_org_code(db)
    if _code_exists(db, code, exclude_id=exclude_id):
        raise HTTPException(status_code=400, detail="组织节点编码已存在")
    return code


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


def _can_manage_node(node: OrgNode, scope: OrgScope) -> bool:
    """全局维护者可维护整棵树，否则仅能维护授权节点。"""
    return scope.all or node.id in scope.node_ids


def _node_payload(node: OrgNode, scope: OrgScope) -> dict:
    return {
        "id": node.id,
        "parent_id": node.parent_id,
        "name": node.name,
        "code": node.code,
        "status": node.status,
        "sort_order": node.sort_order,
        "created_at": to_beijing_iso(node.created_at),
        "updated_at": to_beijing_iso(node.updated_at),
        "editable": _can_manage_node(node, scope),
        "can_create_child": _can_manage_node(node, scope),
        # 仅全局维护者可删除，且根节点不允许删除
        "deletable": scope.all and node.parent_id is not None,
    }


def _scope_payload(scope: OrgScope) -> dict:
    return {
        "all": scope.all,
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
            payload = _node_payload(node, scope)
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
            ("asset_department", "view"),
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
    current: User = Depends(require_permission("org", "view")),
) -> dict:
    scope = resolve_org_maintain_scope(db, current)
    if not scope.all and not scope.node_ids:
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
    if _sibling_name_exists(db, body.parent_id, name):
        raise HTTPException(status_code=400, detail="同级已存在同名组织节点")
    code = _ensure_org_code(db, body.code)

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
    return _node_payload(node, scope)


@router.patch("/{node_id}")
def update_org_node(
    node_id: int,
    body: OrgNodeUpdate,
    request: Request,
    db: Session = Depends(get_db),
    current: User = Depends(require_permission("org", "view")),
) -> dict:
    node = db.query(OrgNode).filter(OrgNode.id == node_id).first()
    if node is None:
        raise HTTPException(status_code=404, detail="组织节点不存在")

    scope = resolve_org_maintain_scope(db, current)
    if not scope.all and node.id not in scope.node_ids:
        raise HTTPException(status_code=403, detail="组织节点不在维护范围内")
    if not scope.all and "parent_id" in body.model_fields_set:
        raise HTTPException(status_code=403, detail="只有全局维护者可以调整上级节点")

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
        incoming = _clean_code(body.code)
        if not incoming and (node.code or "").strip():
            raise HTTPException(status_code=400, detail="组织节点编码不能为空")
        node.code = _ensure_org_code(db, incoming, exclude_id=node.id)
    elif not (node.code or "").strip():
        node.code = _ensure_org_code(db, None, exclude_id=node.id)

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
    return _node_payload(node, scope)


@router.delete("/{node_id}", status_code=204)
def delete_org_node(
    node_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current: User = Depends(require_permission("org", "view")),
) -> None:
    """删除组织节点。

    仅全局维护者（admin / ``org:edit``）可操作；只允许删除无下级、且没有
    用户、授权、资产、部门资产引用的叶子节点。根节点不允许删除。
    有引用的节点请先迁移数据，或改用停用。
    """
    scope = resolve_org_maintain_scope(db, current)
    if not scope.all:
        raise HTTPException(status_code=403, detail="只有全局维护者可以删除组织节点")

    node = db.query(OrgNode).filter(OrgNode.id == node_id).first()
    if node is None:
        raise HTTPException(status_code=404, detail="组织节点不存在")
    if node.parent_id is None:
        raise HTTPException(status_code=400, detail="根节点不能删除")
    if db.query(OrgNode.id).filter(OrgNode.parent_id == node.id).first():
        raise HTTPException(status_code=400, detail="该节点还有下级节点，请先处理下级节点")

    from app.models.asset import Asset
    from app.models.department_asset import DepartmentAsset
    from app.models.org_node import UserOrgGrant

    user_count = db.query(User).filter(User.org_node_id == node.id).count()
    grant_count = db.query(UserOrgGrant).filter(UserOrgGrant.org_node_id == node.id).count()
    asset_count = db.query(Asset).filter(Asset.org_node_id == node.id).count()
    dept_count = db.query(DepartmentAsset).filter(DepartmentAsset.org_node_id == node.id).count()
    if user_count or grant_count or asset_count or dept_count:
        raise HTTPException(
            status_code=400,
            detail=(
                f"该节点仍关联 {user_count} 个用户、{grant_count} 条节点授权、"
                f"{asset_count} 条资产、{dept_count} 条部门资产，无法删除；"
                "请先迁移数据或改用停用"
            ),
        )

    detail = {"name": node.name, "parent_id": node.parent_id}
    db.delete(node)
    db.commit()
    log_audit(
        db,
        user_id=current.id,
        username=current.username,
        action="delete",
        resource_type="org_node",
        resource_id=str(node_id),
        detail=detail,
        ip_address=get_client_ip(request) if request else None,
    )
    db.commit()


def _grant_payload(grant: UserOrgGrant, user: User | None) -> dict:
    return {
        "id": grant.id,
        "user_id": grant.user_id,
        "username": user.username if user else "",
        "display_name": (user.display_name or "") if user else "",
        "is_active": bool(user.is_active) if user else False,
        "can_view": bool(grant.can_view),
        "can_maintain": bool(grant.can_maintain),
        "include_descendants": bool(grant.include_descendants),
        "created_at": to_beijing_iso(grant.created_at),
    }


@router.get("/{node_id}/data-access")
def get_node_data_access(
    node_id: int,
    db: Session = Depends(get_db),
    current: User = Depends(require_permission("org", "view")),
) -> dict:
    """节点数据权限面板：所属用户 + 该节点的额外授权。

    组织树统一管理数据查看权限；功能权限仍在角色管理中配置。
    """
    node = db.query(OrgNode).filter(OrgNode.id == node_id).first()
    if node is None:
        raise HTTPException(status_code=404, detail="组织节点不存在")

    own_users = (
        db.query(User)
        .filter(User.org_node_id == node.id)
        .order_by(User.username)
        .all()
    )
    grants = (
        db.query(UserOrgGrant)
        .filter(UserOrgGrant.org_node_id == node.id)
        .order_by(UserOrgGrant.id)
        .all()
    )
    grant_user_ids = {grant.user_id for grant in grants}
    users_map = (
        {
            user.id: user
            for user in db.query(User).filter(User.id.in_(grant_user_ids)).all()
        }
        if grant_user_ids
        else {}
    )

    return {
        "node": {
            "id": node.id,
            "name": node.name,
            "parent_id": node.parent_id,
            "status": node.status,
        },
        "own_users": [
            {
                "id": user.id,
                "username": user.username,
                "display_name": user.display_name or "",
                "role": user.role,
                "is_active": bool(user.is_active),
                "org_include_descendants": bool(user.org_include_descendants),
            }
            for user in own_users
        ],
        "grants": [_grant_payload(grant, users_map.get(grant.user_id)) for grant in grants],
        # 与用户管理里的节点授权保持一致：仅超级管理员可增删授权
        "can_grant": is_admin(current, db),
    }


@router.post("/{node_id}/grants", status_code=201)
def create_node_grant(
    node_id: int,
    body: OrgNodeGrantCreate,
    request: Request,
    db: Session = Depends(get_db),
    current: User = Depends(require_permission("org", "view")),
) -> dict:
    """给用户添加/更新该节点的数据权限（仅超级管理员）。"""
    if not is_admin(current, db):
        raise HTTPException(status_code=403, detail="仅管理员可配置节点授权")

    node = db.query(OrgNode).filter(OrgNode.id == node_id).first()
    if node is None:
        raise HTTPException(status_code=404, detail="组织节点不存在")
    if node.status != "active":
        raise HTTPException(status_code=400, detail="组织节点已停用，不能新增授权")

    user = db.query(User).filter(User.id == body.user_id).first()
    if user is None:
        raise HTTPException(status_code=404, detail="用户不存在")
    if not body.can_view and not body.can_maintain:
        raise HTTPException(status_code=400, detail="至少勾选「查看数据」或「维护节点」")

    grant = (
        db.query(UserOrgGrant)
        .filter(UserOrgGrant.user_id == user.id, UserOrgGrant.org_node_id == node.id)
        .first()
    )
    if grant is None:
        grant = UserOrgGrant(
            user_id=user.id,
            org_node_id=node.id,
            granted_by=current.id,
        )
        db.add(grant)
    grant.can_view = body.can_view
    grant.can_maintain = body.can_maintain
    grant.include_descendants = body.include_descendants
    db.commit()
    db.refresh(grant)

    log_audit(
        db,
        user_id=current.id,
        username=current.username,
        action="grant",
        resource_type="org_node",
        resource_id=str(node.id),
        detail={
            "user_id": user.id,
            "username": user.username,
            "can_view": grant.can_view,
            "can_maintain": grant.can_maintain,
            "include_descendants": grant.include_descendants,
        },
        ip_address=get_client_ip(request) if request else None,
    )
    db.commit()
    return _grant_payload(grant, user)


@router.delete("/{node_id}/grants/{grant_id}", status_code=204)
def delete_node_grant(
    node_id: int,
    grant_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current: User = Depends(require_permission("org", "view")),
) -> None:
    """撤销该节点上的一条用户授权（仅超级管理员）。"""
    if not is_admin(current, db):
        raise HTTPException(status_code=403, detail="仅管理员可配置节点授权")

    grant = (
        db.query(UserOrgGrant)
        .filter(UserOrgGrant.id == grant_id, UserOrgGrant.org_node_id == node_id)
        .first()
    )
    if grant is None:
        raise HTTPException(status_code=404, detail="节点授权不存在")

    user_id = grant.user_id
    db.delete(grant)
    db.commit()
    log_audit(
        db,
        user_id=current.id,
        username=current.username,
        action="revoke_grant",
        resource_type="org_node",
        resource_id=str(node_id),
        detail={"grant_id": grant_id, "user_id": user_id},
        ip_address=get_client_ip(request) if request else None,
    )
    db.commit()
