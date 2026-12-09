"""数据访问公共层测试：范围上下文、过滤钩子、写入节点与详情校验。"""
import os
import sys

sys.path.insert(
    0,
    "/app" if os.path.isdir("/app") else os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
)

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.data_access import (
    DataScopeContext,
    apply_org_node,
    apply_scope,
    clear_scope_hooks,
    ensure_in_scope,
    get_scope_context,
    register_scope_hook,
    resolve_write_org_node,
)
from app.core.data_scope import OrgScope, build_scope_payload
from app.database import Base
from app.models.department_asset import DepartmentAsset
from app.models.org_node import OrgNode, UserOrgGrant
from app.models.role import Role
from app.models.user import User

_engine = create_engine(
    "sqlite://",
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
_SessionLocal = sessionmaker(bind=_engine, autoflush=False, autocommit=False)
_TABLES = [
    User.__table__,
    Role.__table__,
    OrgNode.__table__,
    UserOrgGrant.__table__,
    DepartmentAsset.__table__,
]


def setup_function():
    Base.metadata.drop_all(_engine, tables=_TABLES)
    Base.metadata.create_all(_engine, tables=_TABLES)
    clear_scope_hooks()


def _db():
    return _SessionLocal()


def _node(db, name: str, parent_id: int | None = None, status: str = "active") -> OrgNode:
    node = OrgNode(name=name, parent_id=parent_id, status=status)
    db.add(node)
    db.commit()
    db.refresh(node)
    db.expunge(node)
    return node


def _role(db, name: str) -> Role:
    role = Role(name=name, permissions={}, is_system=False)
    db.add(role)
    db.commit()
    db.refresh(role)
    db.expunge(role)
    return role


def _user(
    db,
    username: str,
    role: Role,
    org_node_id: int | None,
    *,
    admin: bool = False,
    include_descendants: bool = False,
) -> User:
    user = User(
        username=username,
        password_hash="x",
        role="admin" if admin else "analyst",
        role_id=role.id,
        org_node_id=org_node_id,
        org_include_descendants=include_descendants,
        data_scope_all=admin,
        is_active=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    db.expunge(user)
    return user


def _asset(db, org_node_id: int, name: str) -> DepartmentAsset:
    record = DepartmentAsset(org_node_id=org_node_id, asset_name=name, ip="10.0.0.1")
    db.add(record)
    db.commit()
    db.refresh(record)
    db.expunge(record)
    return record


def _setup():
    db = _db()
    try:
        root = _node(db, "ROOT")
        node_a = _node(db, "A", root.id)
        node_a1 = _node(db, "A-1", node_a.id)
        node_b = _node(db, "B", root.id)
        node_disabled = _node(db, "DISABLED", root.id, status="disabled")
        role = _role(db, "dept_viewer")
        admin_role = _role(db, "admin")
        user_a = _user(db, "user_a", role, node_a.id)
        user_root = _user(db, "user_root", role, root.id, include_descendants=True)
        user_no_node = _user(db, "user_no_node", role, None)
        admin = _user(db, "admin_user", admin_role, None, admin=True)
        asset_a = _asset(db, node_a.id, "A资产")
        asset_a1 = _asset(db, node_a1.id, "A-1资产")
        asset_b = _asset(db, node_b.id, "B资产")
        return {
            "root": root,
            "a": node_a,
            "a1": node_a1,
            "b": node_b,
            "disabled": node_disabled,
            "user_a": user_a,
            "user_root": user_root,
            "user_no_node": user_no_node,
            "admin": admin,
            "asset_a": asset_a,
            "asset_a1": asset_a1,
            "asset_b": asset_b,
        }
    finally:
        db.close()


def test_build_scope_payload_shapes():
    assert build_scope_payload(None) == {
        "user_id": None, "roles": [], "all": False, "node_ids": [],
    }
    all_scope = build_scope_payload(OrgScope(all=True), 1, {"viewer", "analyst"})
    assert all_scope["all"] is True
    assert all_scope["roles"] == ["analyst", "viewer"]
    node_scope = build_scope_payload(OrgScope(node_ids=frozenset({2, 1})), 2)
    assert node_scope["node_ids"] == [1, 2]


def test_get_scope_context_includes_descendants_and_roles():
    data = _setup()
    db = _db()
    try:
        own = get_scope_context(db, data["user_a"])
        assert own.scope.all is False
        assert own.scope.node_ids == frozenset({data["a"].id})
        assert "dept_viewer" in own.roles
        assert own.payload()["user_id"] == data["user_a"].id

        root = get_scope_context(db, data["user_root"])
        assert root.scope.node_ids == frozenset({
            data["root"].id, data["a"].id, data["a1"].id, data["b"].id,
            data["disabled"].id,
        })
    finally:
        db.close()


def test_apply_scope_filters_rows_and_runs_hooks():
    data = _setup()
    db = _db()
    try:
        ctx = get_scope_context(db, data["user_a"])
        query = apply_scope(db.query(DepartmentAsset), DepartmentAsset, ctx)
        names = {row.asset_name for row in query.all()}
        assert names == {"A资产"}

        register_scope_hook(
            "department_assets",
            lambda query, _ctx: query.filter(DepartmentAsset.asset_name != "A资产"),
        )
        apply_scope_hook = apply_scope(db.query(DepartmentAsset), DepartmentAsset, ctx)
        assert [row.asset_name for row in apply_scope_hook.all()] == []
    finally:
        db.close()
        clear_scope_hooks()


def test_apply_org_node_includes_descendants_within_scope():
    data = _setup()
    db = _db()
    try:
        ctx = get_scope_context(db, data["user_root"])
        query = apply_scope(db.query(DepartmentAsset), DepartmentAsset, ctx)
        filtered = apply_org_node(query, DepartmentAsset.org_node_id, data["a"].id, db)
        names = {row.asset_name for row in filtered.all()}
        assert names == {"A资产", "A-1资产"}

        # 普通用户范围只有 A，按 B 过滤时与范围取交集为空
        own_ctx = DataScopeContext(data["user_a"].id, OrgScope(node_ids=frozenset({data["a"].id})))
        own_query = apply_scope(db.query(DepartmentAsset), DepartmentAsset, own_ctx)
        out_of_scope = apply_org_node(
            own_query, DepartmentAsset.org_node_id, data["b"].id, db
        )
        assert out_of_scope.all() == []
    finally:
        db.close()


def test_resolve_write_org_node_rules():
    data = _setup()
    db = _db()
    try:
        user_a = data["user_a"]
        assert resolve_write_org_node(db, user_a, None, resource_label="测试") == data["a"].id
        assert resolve_write_org_node(db, user_a, data["a"].id, resource_label="测试") == data["a"].id
        assert resolve_write_org_node(db, data["admin"], None, resource_label="测试") == data["root"].id

        with pytest.raises(HTTPException) as out_of_scope:
            resolve_write_org_node(db, user_a, data["b"].id, resource_label="测试")
        assert out_of_scope.value.status_code == 403

        with pytest.raises(HTTPException) as disabled:
            resolve_write_org_node(db, user_a, data["disabled"].id, resource_label="测试")
        assert disabled.value.status_code == 400

        with pytest.raises(HTTPException) as no_node:
            resolve_write_org_node(db, data["user_no_node"], None, resource_label="测试")
        assert no_node.value.status_code == 403
    finally:
        db.close()


def test_ensure_in_scope_returns_record_or_404():
    data = _setup()
    db = _db()
    try:
        ctx = get_scope_context(db, data["user_a"])
        record = db.query(DepartmentAsset).filter(DepartmentAsset.id == data["asset_a"].id).first()
        assert ensure_in_scope(record, ctx) is record

        other = db.query(DepartmentAsset).filter(DepartmentAsset.id == data["asset_b"].id).first()
        with pytest.raises(HTTPException) as exc:
            ensure_in_scope(other, ctx)
        assert exc.value.status_code == 404
    finally:
        db.close()
