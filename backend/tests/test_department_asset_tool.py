"""部门资产检索工具（search_department_assets）权限与组织范围测试。"""
import asyncio
import os
import sys

sys.path.insert(
    0,
    "/app" if os.path.isdir("/app") else os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
)

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.agent.department_asset_search import execute_search_department_assets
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


def _db():
    return _SessionLocal()


def _node(db, name: str, parent_id: int | None = None) -> OrgNode:
    node = OrgNode(name=name, parent_id=parent_id, status="active")
    db.add(node)
    db.commit()
    db.refresh(node)
    db.expunge(node)
    return node


def _role(db, name: str, permissions: dict) -> Role:
    role = Role(name=name, permissions=permissions, is_system=False)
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


def _dept_asset(db, org_node_id: int, name: str, ip: str = "") -> DepartmentAsset:
    record = DepartmentAsset(
        org_node_id=org_node_id,
        system_name=f"{name}系统",
        subsystem_name=f"{name}子系统",
        deploy_env="生产",
        asset_name=name,
        ip=ip or f"10.0.0.{org_node_id}",
        category_l1="业务系统",
        category_l2="Web应用",
        app_ops_dept=f"{name}运维部",
        app_ops_owner=f"{name}运维",
        network_security_dept="安全部",
        security_owner="安全负责人",
        cloud="政务云",
        network_segment="10.0.0.0/24",
        remark="",
    )
    db.add(record)
    db.commit()
    db.refresh(record)
    db.expunge(record)
    return record


def _setup(monkeypatch):
    monkeypatch.setattr("app.database.SessionLocal", _SessionLocal)
    db = _db()
    try:
        root = _node(db, "ROOT")
        node_a = _node(db, "A部门", root.id)
        node_b = _node(db, "B部门", root.id)
        asset_a = _dept_asset(db, node_a.id, "A资产", "10.0.0.1")
        asset_b = _dept_asset(db, node_b.id, "B资产", "10.0.0.2")

        viewer_role = _role(db, "dept_viewer", {"asset_department": ["view"]})
        # 非空矩阵但未勾选 asset_department：矩阵为准，不回退默认角色
        no_perm_role = _role(db, "no_perm", {"asset_list": ["view"]})
        admin_role = _role(db, "admin", {"asset_department": ["view"]})

        user_a = _user(db, "user_a", viewer_role, node_a.id)
        user_b = _user(db, "user_b", viewer_role, node_b.id)
        user_root = _user(
            db, "user_root", viewer_role, root.id, include_descendants=True
        )
        user_no_perm = _user(db, "user_no_perm", no_perm_role, node_a.id)
        admin = _user(db, "admin", admin_role, root.id, admin=True)
        return {
            "root": root,
            "a": node_a,
            "b": node_b,
            "asset_a": asset_a,
            "asset_b": asset_b,
            "user_a": user_a,
            "user_b": user_b,
            "user_root": user_root,
            "user_no_perm": user_no_perm,
            "admin": admin,
        }
    finally:
        db.close()


def test_without_caller_returns_error(monkeypatch):
    monkeypatch.setattr("app.database.SessionLocal", _SessionLocal)
    result = asyncio.run(execute_search_department_assets(keyword=""))
    assert result["count"] == 0
    assert result["assets"] == []
    assert "缺少调用人" in result["error"]


def test_without_permission_returns_error(monkeypatch):
    data = _setup(monkeypatch)
    result = asyncio.run(
        execute_search_department_assets(user_id=data["user_no_perm"].id)
    )
    assert result["count"] == 0
    assert result["assets"] == []
    assert "没有部门资产查看权限" in result["error"]


def test_user_sees_only_own_department(monkeypatch):
    data = _setup(monkeypatch)
    result = asyncio.run(
        execute_search_department_assets(user_id=data["user_a"].id)
    )
    assert result["count"] == 1
    assert result["assets"][0]["asset_name"] == "A资产"
    assert result["assets"][0]["org_node_id"] == data["a"].id
    assert result["assets"][0]["org_name"] == "A部门"
    assert result["scope"]["all"] is False
    assert result["scope"]["node_ids"] == [data["a"].id]


def test_include_descendants_expands_scope(monkeypatch):
    data = _setup(monkeypatch)
    result = asyncio.run(
        execute_search_department_assets(user_id=data["user_root"].id)
    )
    names = {item["asset_name"] for item in result["assets"]}
    assert names == {"A资产", "B资产"}
    assert set(result["scope"]["node_ids"]) == {
        data["root"].id,
        data["a"].id,
        data["b"].id,
    }


def test_admin_scope_all(monkeypatch):
    data = _setup(monkeypatch)
    result = asyncio.run(
        execute_search_department_assets(user_id=data["admin"].id)
    )
    assert result["count"] == 2
    assert result["scope"]["all"] is True
    assert "admin" in result["scope"]["roles"]


def test_org_node_filter_out_of_scope_returns_empty(monkeypatch):
    data = _setup(monkeypatch)
    result = asyncio.run(
        execute_search_department_assets(
            org_node_id=data["b"].id, user_id=data["user_a"].id
        )
    )
    assert result["count"] == 0
    assert result["assets"] == []


def test_keyword_filter_within_scope(monkeypatch):
    data = _setup(monkeypatch)
    hit = asyncio.run(
        execute_search_department_assets(keyword="A资产", user_id=data["user_a"].id)
    )
    miss = asyncio.run(
        execute_search_department_assets(keyword="B资产", user_id=data["user_a"].id)
    )
    assert hit["count"] == 1
    assert hit["assets"][0]["asset_name"] == "A资产"
    assert miss["count"] == 0
