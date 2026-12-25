"""资产清单接口测试。

资产清单只走功能权限，不再按组织范围裁剪；A/B 同标识仍可按节点各存一条。
写入时仍校验目标组织节点是否在调用人范围内。
"""
import os
import sys

sys.path.insert(
    0,
    "/app" if os.path.isdir("/app") else os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
)

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.v1.assets import router as assets_router
from app.core import asset_ip_index
from app.database import Base, get_db
from app.dependencies import get_current_user
from app.models.asset import (
    Asset,
    AssetChange,
    AssetCustomField,
    AssetTag,
    AssetTypeTemplate,
    asset_tag_association,
)
from app.models.audit_log import AuditLog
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
    AssetTypeTemplate.__table__,
    AssetCustomField.__table__,
    Asset.__table__,
    AssetTag.__table__,
    asset_tag_association,
    AssetChange.__table__,
    AuditLog.__table__,
]

_app = FastAPI()
_app.include_router(assets_router)

# SQLite 不支持 int8range/numrange；测试里关闭 PostgreSQL 专用的 IP 区间索引写入。
asset_ip_index._replace_intervals = lambda *args, **kwargs: None
asset_ip_index._delete_intervals = lambda *args, **kwargs: None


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


def _user(db, username: str, role: Role, org_node_id: int, *, admin: bool = False) -> User:
    user = User(
        username=username,
        password_hash="x",
        role="admin" if admin else "analyst",
        role_id=role.id,
        org_node_id=org_node_id,
        data_scope_all=admin,
        is_active=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    db.expunge(user)
    return user


def _asset(db, identifier: str, org_node_id: int, name: str = "") -> Asset:
    asset = Asset(
        agent_id=0,
        type_code="host_asset",
        kb_id=0,
        identifier=identifier,
        identifier_type="ip",
        name=name or identifier,
        ip=identifier,
        org_node_id=org_node_id,
        source="manual",
        extra_fields={},
    )
    db.add(asset)
    db.commit()
    db.refresh(asset)
    db.expunge(asset)
    return asset


def _client(current_user: User) -> TestClient:
    def _override_db():
        db = _SessionLocal()
        try:
            yield db
        finally:
            db.close()

    _app.dependency_overrides[get_db] = _override_db
    _app.dependency_overrides[get_current_user] = lambda: current_user
    return TestClient(_app)


def _setup():
    db = _db()
    try:
        root = _node(db, "ROOT")
        node_a = _node(db, "A", root.id)
        node_b = _node(db, "B", root.id)
        role = _role(db, "asset_user", {
            "asset_list": ["view", "edit", "delete", "export"],
            "asset_overview": ["view"],
        })
        admin_role = _role(db, "admin", {
            "asset_list": ["view", "edit", "delete", "export"],
            "asset_overview": ["view"],
        })
        user_a = _user(db, "user_a", role, node_a.id)
        user_b = _user(db, "user_b", role, node_b.id)
        admin = _user(db, "admin", admin_role, root.id, admin=True)
        asset_a = _asset(db, "10.0.0.1", node_a.id, "资产A")
        asset_b = _asset(db, "10.0.0.2", node_b.id, "资产B")
        return {
            "root": root,
            "a": node_a,
            "b": node_b,
            "user_a": user_a,
            "user_b": user_b,
            "admin": admin,
            "asset_a": asset_a,
            "asset_b": asset_b,
        }
    finally:
        db.close()


def test_list_returns_all_assets_with_view_permission():
    ctx = _setup()
    client = _client(ctx["user_a"])
    response = client.get("/assets?page=1&page_size=20")
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    assert {item["identifier"] for item in items} == {"10.0.0.1", "10.0.0.2"}

    client = _client(ctx["admin"])
    response = client.get("/assets?page=1&page_size=20")
    assert {item["identifier"] for item in response.json()["items"]} == {"10.0.0.1", "10.0.0.2"}


def test_detail_update_delete_other_node_allowed_with_permission():
    ctx = _setup()
    client = _client(ctx["user_a"])
    assert client.get(f"/assets/{ctx['asset_b'].id}").status_code == 200
    assert client.put(f"/assets/{ctx['asset_b'].id}", json={"name": "可改"}).status_code == 200
    assert client.delete(f"/assets/{ctx['asset_b'].id}").status_code == 200


def test_export_includes_all_assets_with_permission():
    ctx = _setup()
    client = _client(ctx["user_a"])
    response = client.get("/assets/export")
    assert response.status_code == 200
    text = response.text
    assert "10.0.0.1" in text
    assert "10.0.0.2" in text


def test_stats_and_overview_not_org_scoped():
    ctx = _setup()
    client = _client(ctx["user_a"])
    stats = client.get("/assets/stats")
    assert stats.status_code == 200
    assert stats.json()["total"] == 2

    overview = client.get("/assets/overview")
    assert overview.status_code == 200
    assert overview.json()["total"] == 2


def test_create_same_identifier_in_two_nodes():
    ctx = _setup()
    client = _client(ctx["user_a"])
    response = client.post("/assets", json={
        "identifier": "10.0.0.9",
        "ip": "10.0.0.9",
        "name": "A新增",
        "org_node_id": ctx["a"].id,
    })
    assert response.status_code == 201, response.text
    assert response.json()["org_node_id"] == ctx["a"].id

    client = _client(ctx["user_b"])
    response = client.post("/assets", json={
        "identifier": "10.0.0.9",
        "ip": "10.0.0.9",
        "name": "B新增",
        "org_node_id": ctx["b"].id,
    })
    assert response.status_code == 201, response.text
    assert response.json()["org_node_id"] == ctx["b"].id


def test_create_out_of_scope_node_403():
    ctx = _setup()
    client = _client(ctx["user_a"])
    response = client.post("/assets", json={
        "identifier": "10.0.0.10",
        "ip": "10.0.0.10",
        "org_node_id": ctx["b"].id,
    })
    assert response.status_code == 403
