"""数据访问公共层：业务查询/写入统一叠加组织数据范围。

分层约定：
1. 功能权限（能否进入该模块）由路由 ``require_permission`` 负责；
2. 数据范围（能看/能写哪些节点）统一通过本模块叠加，业务代码不再手写
   ``org_node_id.in_(...)``；
3. 新模块只需声明归属列（默认 ``org_node_id``），即可复用列表、详情、
   写入节点的统一规则；
4. 需要追加模块级过滤（字段级、数据源级等）时，用 ``register_scope_hook``
   注册钩子，无需修改业务查询。

本模块只依赖 ``data_scope`` 的纯计算能力，不反向依赖具体业务模块。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core.data_scope import (
    OrgScope,
    assert_in_scope,
    build_scope_payload,
    expand_descendants,
    resolve_org_scope,
    scope_filter,
)
from app.models.org_node import OrgNode
from app.models.user import User

# 模块级范围过滤钩子：``hook(query, ctx) -> query``
ScopeHook = Callable[..., object]

_SCOPE_HOOKS: dict[str, list[ScopeHook]] = {}


@dataclass(frozen=True)
class DataScopeContext:
    """一次请求内的数据范围上下文（功能权限之后计算）。"""

    user_id: int
    scope: OrgScope
    roles: tuple[str, ...] = ()

    def payload(self) -> dict:
        return build_scope_payload(self.scope, self.user_id, self.roles)


def get_scope_context(db: Session, user: User) -> DataScopeContext:
    """计算调用人的数据范围与角色名（页面接口/智能体工具共用口径）。"""
    from app.dependencies import resolve_role_names

    return DataScopeContext(
        user_id=user.id,
        scope=resolve_org_scope(db, user),
        roles=tuple(sorted(resolve_role_names(user, db))),
    )


def register_scope_hook(key: str, hook: ScopeHook) -> None:
    """注册模块级过滤钩子。

    后续接入字段级权限、数据源隔离等能力时，在模块初始化处注册即可，
    不需要改业务查询；``key`` 默认使用模型表名。
    """
    _SCOPE_HOOKS.setdefault(key, []).append(hook)


def clear_scope_hooks(key: str | None = None) -> None:
    """清空钩子（测试或模块卸载用）。"""
    if key is None:
        _SCOPE_HOOKS.clear()
    else:
        _SCOPE_HOOKS.pop(key, None)


def apply_scope(
    query,
    model,
    ctx: DataScopeContext,
    *,
    org_column=None,
    hook_key: str | None = None,
):
    """给查询叠加组织范围 + 已注册的模块级过滤钩子。"""
    column = org_column if org_column is not None else getattr(model, "org_node_id")
    query = query.filter(scope_filter(column, ctx.scope))
    for hook in _SCOPE_HOOKS.get(hook_key or getattr(model, "__tablename__", ""), ()):
        query = hook(query, ctx)
    return query


def apply_org_node(query, column, org_node_id: int | None, db: Session):
    """按请求的节点筛选（包含全部下级），与调用人范围取交集。"""
    if org_node_id is None:
        return query
    return query.filter(column.in_(expand_descendants(db, [int(org_node_id)])))


def ensure_in_scope(
    record,
    ctx: DataScopeContext,
    *,
    org_attr: str = "org_node_id",
    detail: str = "数据不存在",
):
    """详情/改删的统一范围校验；范围外按 404 处理，避免暴露记录存在。"""
    if not assert_in_scope(getattr(record, org_attr, None), ctx.scope):
        raise HTTPException(status_code=404, detail=detail)
    return record


def resolve_write_org_node(
    db: Session,
    user: User,
    requested_node_id: int | None,
    *,
    resource_label: str = "数据",
) -> int:
    """解析写入归属节点。

    - 显式传节点：必须存在、active，且在调用人数据范围内；
    - 未传：写调用人所属节点；
    - admin 无所属节点：写根节点；
    - 其余情况拒绝写入。
    """
    scope = resolve_org_scope(db, user)

    def _active_node(node_id: int) -> OrgNode:
        node = db.query(OrgNode).filter(OrgNode.id == int(node_id)).first()
        if node is None:
            raise HTTPException(status_code=400, detail="所属组织节点不存在")
        if node.status != "active":
            raise HTTPException(status_code=400, detail="所属组织节点已停用")
        return node

    if requested_node_id is not None:
        node = _active_node(int(requested_node_id))
        if not assert_in_scope(node.id, scope):
            raise HTTPException(
                status_code=403, detail=f"不能在权限范围外写入{resource_label}"
            )
        return node.id

    if user.org_node_id is not None:
        return _active_node(int(user.org_node_id)).id

    if scope.all:
        root = (
            db.query(OrgNode)
            .filter(OrgNode.parent_id.is_(None), OrgNode.status == "active")
            .order_by(OrgNode.id)
            .first()
        )
        if root is None:
            raise HTTPException(status_code=400, detail="组织树没有可用的根节点")
        return root.id

    raise HTTPException(
        status_code=403,
        detail=f"当前账号没有所属组织节点，不能写入{resource_label}",
    )
