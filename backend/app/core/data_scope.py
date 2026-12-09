"""组织数据范围计算。

页面和智能体工具共用同一套范围：
- ``resolve_org_scope``：当前用户能看哪些组织节点上的数据。
- ``resolve_org_maintain_scope``：当前用户能维护哪些组织节点。
- ``scope_filter`` / ``assert_in_scope``：查询和详情校验的通用写法。

权限判断顺序始终是：先角色功能权限，再组织数据范围。
节点级的查看/维护能力来自 ``user_org_grants`` 的 ``can_view`` / ``can_maintain``。
"""
from dataclasses import dataclass, field
from typing import Iterable

from sqlalchemy import true
from sqlalchemy.orm import Session

from app.core.timezone import beijing_now
from app.models.org_node import OrgNode, UserOrgGrant
from app.models.user import User


@dataclass(frozen=True)
class OrgScope:
    """组织范围。

    ``all`` 为真时不做节点条件；否则只允许 ``node_ids`` 内的节点。
    """

    all: bool = False
    node_ids: frozenset[int] = field(default_factory=frozenset)

    @property
    def is_empty(self) -> bool:
        return not self.all and not self.node_ids


def _is_admin(db: Session, user: User) -> bool:
    # 延迟导入，避免 core 与 dependencies 的循环依赖
    from app.dependencies import is_admin

    return is_admin(user, db)


def _has_permission(db: Session, user: User, module: str, action: str) -> bool:
    from app.dependencies import has_permission_for_user

    return has_permission_for_user(db, user, module, action)


def _descendant_ids(db: Session, root_ids: Iterable[int]) -> set[int]:
    """按当前组织树展开根节点及其全部下级。

    使用内存 BFS，树规模很小；同时带 visited 防御脏数据成环。
    """
    roots = {int(node_id) for node_id in root_ids if node_id is not None}
    if not roots:
        return set()

    rows = db.query(OrgNode.id, OrgNode.parent_id).all()
    children: dict[int | None, list[int]] = {}
    for node_id, parent_id in rows:
        children.setdefault(parent_id, []).append(node_id)

    result: set[int] = set()
    stack = list(roots)
    while stack:
        current = stack.pop()
        if current in result:
            continue
        result.add(current)
        stack.extend(children.get(current, []))
    return result


def expand_descendants(db: Session, node_ids: Iterable[int]) -> set[int]:
    """公开的树展开：返回给定节点及其当前全部下级。

    供列表筛选使用（选中父节点时同时匹配下级资产）。
    """
    return _descendant_ids(db, node_ids)


def resolve_org_scope(db: Session, user: User | None) -> OrgScope:
    """计算用户可见的数据节点集合。

    - 用户不存在或已停用：空范围。
    - ``data_scope_all`` 为真且用户是 admin：全量。
    - 否则：所属节点（``org_include_descendants`` 为真时含全部下级）
      加 ``can_view`` 的未过期授权；含下级的授权按当前树实时展开。
    """
    if user is None or not getattr(user, "is_active", False):
        return OrgScope()

    if bool(getattr(user, "data_scope_all", False)) and _is_admin(db, user):
        return OrgScope(all=True)

    node_ids: set[int] = set()
    own_node_id = getattr(user, "org_node_id", None)
    if own_node_id is not None:
        node_ids.add(int(own_node_id))
        if bool(getattr(user, "org_include_descendants", False)):
            node_ids.update(_descendant_ids(db, [own_node_id]))

    now = beijing_now()
    grants = (
        db.query(UserOrgGrant)
        .filter(UserOrgGrant.user_id == user.id)
        .all()
    )
    for grant in grants:
        if grant.expires_at is not None and grant.expires_at <= now:
            continue
        if not grant.can_view:
            continue
        node_ids.add(int(grant.org_node_id))
        if grant.include_descendants:
            node_ids.update(_descendant_ids(db, [grant.org_node_id]))

    return OrgScope(node_ids=frozenset(node_ids))


def resolve_org_maintain_scope(db: Session, user: User | None) -> OrgScope:
    """计算用户可维护的组织节点集合。

    - admin 或 ``org:edit``：整棵树。
    - 否则：``can_maintain`` 的未过期授权节点；含下级的授权按当前树展开。
    - 其余：空范围。
    """
    if user is None or not getattr(user, "is_active", False):
        return OrgScope()

    if _is_admin(db, user) or _has_permission(db, user, "org", "edit"):
        return OrgScope(all=True)

    node_ids: set[int] = set()
    now = beijing_now()
    grants = (
        db.query(UserOrgGrant)
        .filter(UserOrgGrant.user_id == user.id)
        .all()
    )
    for grant in grants:
        if grant.expires_at is not None and grant.expires_at <= now:
            continue
        if not grant.can_maintain:
            continue
        node_ids.add(int(grant.org_node_id))
        if grant.include_descendants:
            node_ids.update(_descendant_ids(db, [grant.org_node_id]))

    return OrgScope(node_ids=frozenset(node_ids))


def scope_filter(column, scope: OrgScope):
    """返回可直接用于 ``query.filter(...)`` 的组织范围条件。

    全量返回恒真条件；空范围返回恒假条件，调用方不需要额外判断。
    """
    if scope.all:
        return true()
    return column.in_(scope.node_ids)


def assert_in_scope(org_node_id: int | None, scope: OrgScope) -> bool:
    """判断某条记录的 ``org_node_id`` 是否在范围内。

    全量范围放行；普通范围内 ``org_node_id`` 为空的数据不可见。
    """
    if scope.all:
        return True
    if org_node_id is None:
        return False
    return int(org_node_id) in scope.node_ids


def build_scope_payload(
    scope: OrgScope | None,
    user_id: int | None = None,
    roles: Iterable[str] | None = None,
) -> dict:
    """统一的 scope 返回体（页面与智能体工具共用）。

    ``scope`` 为空表示调用人/权限解析失败，此时返回空范围。
    """
    return {
        "user_id": user_id,
        "roles": sorted({str(role) for role in (roles or ()) if role}),
        "all": bool(scope and scope.all),
        "node_ids": sorted(scope.node_ids) if scope is not None else [],
    }


def org_name_map(db: Session, node_ids: Iterable[int | None]) -> dict[int, str]:
    """批量取组织节点名称，避免列表序列化时的 N+1 查询。"""
    ids = {int(node_id) for node_id in node_ids if node_id is not None}
    if not ids:
        return {}
    return {
        int(node_id): name
        for node_id, name in db.query(OrgNode.id, OrgNode.name).filter(OrgNode.id.in_(ids))
    }
