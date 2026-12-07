"""部门资产台账检索（智能体工具入口）。

只读查询 ``department_assets``，统一走「功能权限 + 组织数据范围」：
- 无调用人 / 用户停用 / 无 ``asset_department:view`` → 返回空结果并说明原因；
- 有权限时按 ``resolve_org_scope`` 过滤 ``org_node_id``，只返回调用人所属节点
  （含下级，按用户配置）及其被授权节点内的数据，部门之间数据互不可见。
"""
import asyncio
import logging

from sqlalchemy import or_

logger = logging.getLogger(__name__)

_MAX_LIMIT = 50
_DEFAULT_LIMIT = 20


def _clamp_limit(limit) -> int:
    try:
        value = int(limit)
    except (TypeError, ValueError):
        value = _DEFAULT_LIMIT
    return min(max(value, 1), _MAX_LIMIT)


def _scope_payload(user_id, roles, scope) -> dict:
    return {
        "user_id": user_id,
        "roles": list(roles or []),
        "all": bool(scope.all) if scope is not None else False,
        "node_ids": sorted(scope.node_ids) if scope is not None else [],
    }


def _org_name_map(db, rows) -> dict[int, str]:
    from app.models.org_node import OrgNode

    node_ids = {int(r.org_node_id) for r in rows if r.org_node_id is not None}
    if not node_ids:
        return {}
    return {
        int(node_id): name
        for node_id, name in db.query(OrgNode.id, OrgNode.name).filter(OrgNode.id.in_(node_ids))
    }


def _serialize(row, org_names: dict[int, str]) -> dict:
    node_id = row.org_node_id
    return {
        "id": row.id,
        "org_node_id": node_id,
        "org_name": org_names.get(int(node_id)) if node_id is not None else None,
        "system_name": row.system_name,
        "subsystem_name": row.subsystem_name,
        "deploy_env": row.deploy_env,
        "asset_name": row.asset_name,
        "ip": row.ip,
        "category_l1": row.category_l1,
        "category_l2": row.category_l2,
        "app_ops_dept": row.app_ops_dept,
        "app_ops_owner": row.app_ops_owner,
        "network_security_dept": row.network_security_dept,
        "security_owner": row.security_owner,
        "cloud": row.cloud,
        "network_segment": row.network_segment,
        "remark": row.remark,
        "updated_at": str(row.updated_at) if row.updated_at else "",
    }


def _run_sync(
    keyword: str,
    system_name: str,
    ip: str,
    deploy_env: str,
    category_l1: str,
    category_l2: str,
    cloud: str,
    org_node_id,
    limit: int,
    user_id: int | None,
) -> dict:
    from app.core.data_scope import (
        expand_descendants,
        resolve_org_scope,
        scope_filter,
    )
    from app.database import SessionLocal
    from app.dependencies import has_permission_for_user, resolve_role_names
    from app.models.department_asset import DepartmentAsset
    from app.models.user import User

    if not user_id:
        return {
            "count": 0,
            "assets": [],
            "error": "缺少调用人（current_user_id），无法检索部门资产",
            "scope": _scope_payload(None, [], None),
        }

    db = SessionLocal()
    try:
        user = db.query(User).filter(User.id == int(user_id)).first()
        if user is None or not getattr(user, "is_active", False):
            return {
                "count": 0,
                "assets": [],
                "error": "调用人不存在或已停用，无法检索部门资产",
                "scope": _scope_payload(user_id, [], None),
            }
        roles = sorted(resolve_role_names(user, db))
        if not has_permission_for_user(db, user, "asset_department", "view"):
            return {
                "count": 0,
                "assets": [],
                "error": "当前账号没有部门资产查看权限",
                "scope": _scope_payload(user.id, roles, None),
            }

        scope = resolve_org_scope(db, user)
        query = db.query(DepartmentAsset).filter(
            scope_filter(DepartmentAsset.org_node_id, scope)
        )
        if org_node_id not in (None, ""):
            try:
                node_id = int(org_node_id)
            except (TypeError, ValueError):
                return {
                    "count": 0,
                    "assets": [],
                    "error": "org_node_id 必须是整数",
                    "scope": _scope_payload(user.id, roles, scope),
                }
            # 选中父节点时同时匹配其全部下级；与调用人范围取交集，不会越界
            query = query.filter(
                DepartmentAsset.org_node_id.in_(expand_descendants(db, [node_id]))
            )
        if keyword:
            like = f"%{keyword.strip()}%"
            query = query.filter(
                or_(
                    DepartmentAsset.system_name.ilike(like),
                    DepartmentAsset.subsystem_name.ilike(like),
                    DepartmentAsset.asset_name.ilike(like),
                    DepartmentAsset.ip.ilike(like),
                    DepartmentAsset.app_ops_owner.ilike(like),
                    DepartmentAsset.security_owner.ilike(like),
                    DepartmentAsset.app_ops_dept.ilike(like),
                    DepartmentAsset.network_security_dept.ilike(like),
                )
            )
        if system_name:
            query = query.filter(
                DepartmentAsset.system_name.ilike(f"%{system_name.strip()}%")
            )
        if ip:
            query = query.filter(DepartmentAsset.ip.ilike(f"%{ip.strip()}%"))
        if deploy_env:
            query = query.filter(DepartmentAsset.deploy_env == deploy_env.strip())
        if category_l1:
            query = query.filter(DepartmentAsset.category_l1 == category_l1.strip())
        if category_l2:
            query = query.filter(DepartmentAsset.category_l2 == category_l2.strip())
        if cloud:
            query = query.filter(DepartmentAsset.cloud == cloud.strip())

        rows = (
            query.order_by(DepartmentAsset.id.desc())
            .limit(_clamp_limit(limit))
            .all()
        )
        org_names = _org_name_map(db, rows)
        return {
            "count": len(rows),
            "assets": [_serialize(row, org_names) for row in rows],
            "scope": _scope_payload(user.id, roles, scope),
        }
    except Exception as exc:  # noqa: BLE001
        logger.exception("部门资产检索失败: %s", exc)
        return {"count": 0, "assets": [], "error": f"部门资产检索失败: {exc}"}
    finally:
        db.close()


async def execute_search_department_assets(
    keyword: str = "",
    system_name: str = "",
    ip: str = "",
    deploy_env: str = "",
    category_l1: str = "",
    category_l2: str = "",
    cloud: str = "",
    org_node_id: int | None = None,
    limit: int = _DEFAULT_LIMIT,
    user_id: int | None = None,
) -> dict:
    """检索部门资产台账（只读）。

    ``user_id`` 为调用人：无调用人、停用或无 ``asset_department:view`` 时
    返回空结果与原因；有权限时只返回调用人组织范围内的记录。
    """
    return await asyncio.to_thread(
        _run_sync,
        (keyword or "").strip(),
        (system_name or "").strip(),
        (ip or "").strip(),
        (deploy_env or "").strip(),
        (category_l1 or "").strip(),
        (category_l2 or "").strip(),
        (cloud or "").strip(),
        org_node_id,
        limit,
        user_id,
    )
