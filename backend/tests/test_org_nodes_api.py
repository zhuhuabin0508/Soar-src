"""组织架构 API 权限与维护范围测试。"""
import os
import sys

sys.path.insert(
    0,
    "/app" if os.path.isdir("/app") else os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
)

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import JSON, create_engine
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.v1.org_nodes import router as org_nodes_router
from app.database import Base, get_db
from app.dependencies import get_current_user
from app.models.asset import Asset, AssetTag, asset_tag_association
from app.models.audit_log import AuditLog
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
    AuditLog.__table__,
    Asset.__table__,
    AssetTag.__table__,
    asset_tag_association,
    DepartmentAsset.__table__,
]

_app = FastAPI()
_app.include_router(org_nodes_router)


def setup_function():
    swapped = [
        (column, column.type)
        for table in _TABLES
        for column in table.columns
        if isinstance(column.type, (ARRAY, JSONB))
    ]
    for column, _ in swapped:
        column.type = JSON()
    try:
        Base.metadata.drop_all(_engine, tables=_TABLES)
        Base.metadata.create_all(_engine, tables=_TABLES)
    finally:
        for column, original_type in swapped:
            column.type = original_type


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


def _user(db, username: str, role: Role, org_node_id: int | None = None) -> User:
    user = User(
        username=username,
        password_hash="x",
        role="analyst",
        role_id=role.id,
        org_node_id=org_node_id,
        is_active=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    db.expunge(user)
    return user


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


def test_org_view_only_cannot_edit():
    db = _db()
    try:
        root = _node(db, "ROOT")
        role = _role(db, "org_viewer", {"org": ["view"]})
        user = _user(db, "viewer1", role, root.id)
    finally:
        db.close()

    client = _client(user)
    response = client.get("/org-nodes")
    assert response.status_code == 200
    assert response.json()["items"][0]["editable"] is False

    response = client.post("/org-nodes", json={"name": "A", "parent_id": root.id})
    assert response.status_code == 403


def test_node_grant_maintainer_scope():
    db = _db()
    try:
        root = _node(db, "ROOT")
        node_a = _node(db, "A", root.id)
        node_b = _node(db, "B", root.id)
        role = _role(db, "org_viewer", {"org": ["view"]})
        user = _user(db, "dept1", role, None)
        db.add(UserOrgGrant(
            user_id=user.id,
            org_node_id=node_a.id,
            include_descendants=True,
            can_view=True,
            can_maintain=True,
        ))
        db.commit()
    finally:
        db.close()

    client = _client(user)
    tree = client.get("/org-nodes").json()
    a_payload = _find_node(tree["items"], node_a.id)
    # 授权节点本身可维护，含下级后子节点也可维护
    assert a_payload["editable"] is True
    assert a_payload["can_create_child"] is True
    b_payload = _find_node(tree["items"], node_b.id)
    assert b_payload["editable"] is False
    assert b_payload["can_create_child"] is False

    response = client.post("/org-nodes", json={"name": "A-1", "parent_id": node_a.id})
    assert response.status_code == 200
    assert response.json()["code"]
    child_id = response.json()["id"]

    response = client.post("/org-nodes", json={"name": "B-1", "parent_id": node_b.id})
    assert response.status_code == 403

    response = client.patch(f"/org-nodes/{node_a.id}", json={"name": "A2"})
    assert response.status_code == 200

    response = client.patch(f"/org-nodes/{child_id}", json={"name": "A-1-1"})
    assert response.status_code == 200

    response = client.patch(f"/org-nodes/{child_id}", json={"parent_id": root.id})
    assert response.status_code == 403


def test_global_editor_can_move_and_reject_cycle():
    db = _db()
    try:
        root = _node(db, "ROOT")
        node_a = _node(db, "A", root.id)
        node_b = _node(db, "B", root.id)
        role = _role(db, "org_admin", {"org": ["view", "edit"]})
        user = _user(db, "orgadmin", role, root.id)
    finally:
        db.close()

    client = _client(user)
    response = client.patch(f"/org-nodes/{node_b.id}", json={"parent_id": node_a.id})
    assert response.status_code == 200

    # 把 A 挂到 A 的子节点 B 下会成环
    response = client.patch(f"/org-nodes/{node_a.id}", json={"parent_id": node_b.id})
    assert response.status_code == 400

    response = client.post("/org-nodes", json={"name": "ROOT2", "parent_id": None})
    assert response.status_code == 400


def test_options_allows_user_edit_without_org_view():
    db = _db()
    try:
        root = _node(db, "ROOT")
        role = _role(db, "user_manager", {"user": ["view", "edit"]})
        user = _user(db, "manager1", role, root.id)
    finally:
        db.close()

    client = _client(user)
    response = client.get("/org-nodes/options")
    assert response.status_code == 200
    assert any(item["id"] == root.id for item in response.json()["items"])


def _find_node(items: list[dict], node_id: int) -> dict:
    for item in items:
        if item["id"] == node_id:
            return item
        found = _find_node(item.get("children", []), node_id)
        if found:
            return found
    return {}


def test_global_editor_can_delete_empty_leaf():
    db = _db()
    try:
        root = _node(db, "ROOT")
        node_a = _node(db, "A", root.id)
        node_b = _node(db, "B", root.id)
        role = _role(db, "org_admin", {"org": ["view", "edit"]})
        user = _user(db, "orgadmin", role, root.id)
    finally:
        db.close()

    client = _client(user)
    tree = client.get("/org-nodes").json()
    assert _find_node(tree["items"], node_b.id)["deletable"] is True
    assert _find_node(tree["items"], root.id)["deletable"] is False

    response = client.delete(f"/org-nodes/{node_b.id}")
    assert response.status_code == 204

    tree = client.get("/org-nodes").json()
    assert _find_node(tree["items"], node_b.id) == {}


def test_cannot_delete_root_or_parent_node():
    db = _db()
    try:
        root = _node(db, "ROOT")
        node_a = _node(db, "A", root.id)
        _node(db, "A-1", node_a.id)
        role = _role(db, "org_admin", {"org": ["view", "edit"]})
        user = _user(db, "orgadmin", role, root.id)
    finally:
        db.close()

    client = _client(user)
    assert client.delete(f"/org-nodes/{root.id}").status_code == 400
    response = client.delete(f"/org-nodes/{node_a.id}")
    assert response.status_code == 400
    assert "下级节点" in response.json()["detail"]


def test_cannot_delete_node_with_references():
    db = _db()
    try:
        root = _node(db, "ROOT")
        node_a = _node(db, "A", root.id)
        role = _role(db, "org_admin", {"org": ["view", "edit"]})
        user = _user(db, "orgadmin", role, root.id)
        _user(db, "member", role, node_a.id)
    finally:
        db.close()

    client = _client(user)
    response = client.delete(f"/org-nodes/{node_a.id}")
    assert response.status_code == 400
    assert "无法删除" in response.json()["detail"]


def test_node_maintainer_cannot_delete():
    db = _db()
    try:
        root = _node(db, "ROOT")
        node_a = _node(db, "A", root.id)
        child = _node(db, "A-1", node_a.id)
        role = _role(db, "org_viewer", {"org": ["view"]})
        user = _user(db, "dept1", role, None)
        db.add(UserOrgGrant(
            user_id=user.id,
            org_node_id=node_a.id,
            include_descendants=True,
            can_view=True,
            can_maintain=True,
        ))
        db.commit()
    finally:
        db.close()

    client = _client(user)
    tree = client.get("/org-nodes").json()
    assert _find_node(tree["items"], child.id)["deletable"] is False
    assert client.delete(f"/org-nodes/{child.id}").status_code == 403


def test_create_org_node_generates_code_and_rejects_sibling_alias():
    db = _db()
    try:
        root = _node(db, "ROOT")
        role = _role(db, "org_admin", {"org": ["view", "edit"]})
        user = _user(db, "orgadmin2", role, root.id)
        parent = _node(db, "运维单位", root.id)
        db.add(OrgNode(name="平安科技（深圳）有限公司", code="574", parent_id=parent.id, status="active"))
        db.commit()
        parent_id = parent.id
        root_id = root.id
    finally:
        db.close()

    client = _client(user)
    created = client.post("/org-nodes", json={"name": "新部门", "parent_id": root_id})
    assert created.status_code == 200
    assert created.json()["code"]

    duplicated = client.post("/org-nodes", json={
        "name": "平安科技(深圳)有限公司",
        "parent_id": parent_id,
    })
    assert duplicated.status_code == 400
    assert "同级已存在同名组织节点" in duplicated.json()["detail"]

    cleared = client.patch(f"/org-nodes/{created.json()['id']}", json={"code": ""})
    assert cleared.status_code == 400
    assert "编码不能为空" in cleared.json()["detail"]
