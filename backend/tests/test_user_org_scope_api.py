"""用户组织归属、额外授权与全量范围 API 测试。"""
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

from app.api.v1 import users as users_module
from app.api.v1.users import router as users_router
from app.database import Base, get_db
from app.dependencies import get_current_user
from app.models.audit_log import AuditLog
from app.models.org_node import OrgNode, UserOrgGrant
from app.models.role import Role
from app.models.system_config import SystemConfig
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
    SystemConfig.__table__,
    AuditLog.__table__,
]

_app = FastAPI()
_app.include_router(users_router)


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


def _user(db, username: str, role: Role, org_node_id: int | None = None, *, is_admin_role: bool = False) -> User:
    user = User(
        username=username,
        password_hash="x",
        role="admin" if is_admin_role else "analyst",
        role_id=role.id,
        org_node_id=org_node_id,
        data_scope_all=is_admin_role,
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


def _setup_users():
    db = _db()
    try:
        root = _node(db, "ROOT")
        node_a = _node(db, "A", root.id)
        node_b = _node(db, "B", root.id)
        admin_role = _role(db, "admin", {"user": ["view", "edit", "delete"], "role": ["view"]})
        manager_role = _role(db, "user_manager", {"user": ["view", "edit"]})
        admin = _user(db, "admin", admin_role, root.id, is_admin_role=True)
        manager = _user(db, "manager", manager_role, node_a.id)
        target = _user(db, "target", manager_role, node_a.id)
        return admin, manager, target, root, node_a, node_b
    finally:
        db.close()


def test_admin_create_non_admin_requires_org_node(monkeypatch):
    monkeypatch.setattr(users_module, "hash_password", lambda _pw: "x")
    admin, *_ = _setup_users()
    client = _client(admin)
    response = client.post("/users", json={
        "username": "new_user",
        "password": "Str0ng@Pass",
    })
    assert response.status_code == 422


def test_admin_create_non_admin_with_org_node(monkeypatch):
    monkeypatch.setattr(users_module, "hash_password", lambda _pw: "x")
    admin, _, _, root, *_ = _setup_users()
    client = _client(admin)
    response = client.post("/users", json={
        "username": "new_user",
        "password": "Str0ng@Pass",
        "org_node_id": root.id,
    })
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["org_node_id"] == root.id
    assert body["data_scope_all"] is False


def test_admin_create_admin_defaults_root_and_all(monkeypatch):
    monkeypatch.setattr(users_module, "hash_password", lambda _pw: "x")
    admin, *_ = _setup_users()
    client = _client(admin)
    response = client.post("/users", json={
        "username": "admin2",
        "password": "Str0ng@Pass",
        "role": "admin",
    })
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["org_node_id"] is not None
    assert body["data_scope_all"] is True


def test_non_admin_cannot_assign_outside_scope(monkeypatch):
    monkeypatch.setattr(users_module, "hash_password", lambda _pw: "x")
    _, manager, target, _, node_a, node_b = _setup_users()
    client = _client(manager)
    response = client.put(f"/users/{target.id}", json={"org_node_id": node_b.id})
    assert response.status_code == 403

    response = client.put(f"/users/{target.id}", json={"org_node_id": node_a.id})
    assert response.status_code == 200, response.text


def test_non_admin_cannot_change_own_org_node():
    _, manager, _, _, node_a, node_b = _setup_users()
    client = _client(manager)
    response = client.put(f"/users/{manager.id}", json={"org_node_id": node_b.id})
    assert response.status_code == 403


def test_admin_can_replace_org_grants():
    admin, _, target, _, node_a, node_b = _setup_users()
    client = _client(admin)
    response = client.put(f"/users/{target.id}/org-grants", json={
        "grants": [
            {
                "org_node_id": node_a.id,
                "include_descendants": True,
                "can_view": True,
                "can_maintain": True,
                "reason": "项目协作",
            },
            {"org_node_id": node_b.id, "include_descendants": False, "can_view": True},
        ]
    })
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    assert {item["org_node_id"] for item in items} == {node_a.id, node_b.id}
    by_node = {item["org_node_id"]: item for item in items}
    assert by_node[node_a.id]["can_view"] is True
    assert by_node[node_a.id]["can_maintain"] is True
    assert by_node[node_b.id]["can_view"] is True
    assert by_node[node_b.id]["can_maintain"] is False

    response = client.get(f"/users/{target.id}/org-grants")
    assert response.status_code == 200
    assert len(response.json()["items"]) == 2


def test_org_grant_requires_at_least_one_capability():
    admin, _, target, _, node_a, _ = _setup_users()
    client = _client(admin)
    response = client.put(f"/users/{target.id}/org-grants", json={
        "grants": [{"org_node_id": node_a.id, "can_view": False, "can_maintain": False}]
    })
    assert response.status_code == 400


def test_admin_can_toggle_org_include_descendants():
    admin, _, target, _, _, _ = _setup_users()
    client = _client(admin)
    response = client.put(f"/users/{target.id}", json={"org_include_descendants": True})
    assert response.status_code == 200, response.text
    assert response.json()["org_include_descendants"] is True

    response = client.put(f"/users/{target.id}", json={"org_include_descendants": False})
    assert response.status_code == 200
    assert response.json()["org_include_descendants"] is False


def test_non_admin_cannot_change_org_include_descendants():
    _, manager, target, _, _, _ = _setup_users()
    client = _client(manager)
    response = client.put(f"/users/{target.id}", json={"org_include_descendants": True})
    assert response.status_code == 403


def test_non_admin_cannot_replace_org_grants():
    _, manager, target, _, node_a, _ = _setup_users()
    client = _client(manager)
    response = client.put(f"/users/{target.id}/org-grants", json={
        "grants": [{"org_node_id": node_a.id}]
    })
    assert response.status_code == 403


def test_admin_can_toggle_data_scope_all():
    admin, _, target, root, *_ = _setup_users()
    client = _client(admin)

    response = client.patch(f"/users/{admin.id}/data-scope-all", json={"data_scope_all": False})
    assert response.status_code == 200
    assert response.json()["data_scope_all"] is False

    response = client.patch(f"/users/{target.id}/data-scope-all", json={"data_scope_all": True})
    assert response.status_code == 400


def test_delete_user_purges_org_grants():
    """删除用户时同步清理其节点授权，避免孤儿授权阻塞组织节点删除。"""
    admin, _, target, _, node_a, _ = _setup_users()
    db = _db()
    try:
        db.add(UserOrgGrant(
            user_id=target.id,
            org_node_id=node_a.id,
            can_view=True,
            can_maintain=False,
        ))
        db.commit()
    finally:
        db.close()

    client = _client(admin)
    response = client.delete(f"/users/{target.id}")
    assert response.status_code == 204, response.text

    db = _db()
    try:
        left = (
            db.query(UserOrgGrant)
            .filter(UserOrgGrant.user_id == target.id)
            .count()
        )
    finally:
        db.close()
    assert left == 0


def test_user_directory_follows_assignable_org_scope():
    """非 admin 的用户列表、导出和单用户修改只覆盖自己可分配的节点。"""
    import io

    from openpyxl import load_workbook

    admin, manager, _, _, _, node_b = _setup_users()
    db = _db()
    try:
        role = db.query(Role).filter(Role.id == manager.role_id).one()
        role.permissions = {"user": ["view", "edit", "export"]}
        db.commit()
        db.refresh(role)
        outsider = _user(db, "outsider", role, node_b.id)
    finally:
        db.close()

    listed = _client(manager).get("/users")
    assert listed.status_code == 200, listed.text
    assert {item["username"] for item in listed.json()} == {"manager", "target"}

    admin_names = {item["username"] for item in _client(admin).get("/users").json()}
    assert {"admin", "manager", "target", "outsider"} <= admin_names

    denied = _client(manager).put(f"/users/{outsider.id}", json={"display_name": "越权"})
    assert denied.status_code == 404

    exported = _client(manager).get(f"/users/export?ids={outsider.id},{manager.id}")
    assert exported.status_code == 200, exported.text
    workbook = load_workbook(io.BytesIO(exported.content))
    usernames = [row[0] for row in workbook.active.iter_rows(min_row=2, values_only=True)]
    assert usernames == ["manager"]


def test_view_only_grant_can_select_but_not_manage_users():
    """仅 can_view 授权可供协作选择器使用，但不授予用户管理能力。"""
    _, manager, _, _, _, node_b = _setup_users()
    db = _db()
    try:
        role = db.query(Role).filter(Role.id == manager.role_id).one()
        outsider = _user(db, "outsider", role, node_b.id)
        db.add(UserOrgGrant(
            user_id=manager.id,
            org_node_id=node_b.id,
            can_view=True,
            can_maintain=False,
        ))
        db.commit()
    finally:
        db.close()

    listed = _client(manager).get("/users")
    assert listed.status_code == 200, listed.text
    assert {item["username"] for item in listed.json()} == {"manager", "target"}

    denied = _client(manager).put(f"/users/{outsider.id}", json={"display_name": "越权"})
    assert denied.status_code == 404

    options = _client(manager).get("/users/options")
    assert options.status_code == 200, options.text
    assert {item["username"] for item in options.json()} == {"manager", "target", "outsider"}


def test_user_import_rejects_disabled_operator_node(monkeypatch):
    """导入新用户时，操作人所属节点须为启用状态。"""
    import io

    from openpyxl import Workbook

    import app.core.security_policy as security_policy

    _, manager, *_ = _setup_users()
    db = _db()
    try:
        role = db.query(Role).filter(Role.id == manager.role_id).one()
        role.permissions = {"user": ["view", "edit", "import"]}
        node = db.query(OrgNode).filter(OrgNode.id == manager.org_node_id).one()
        node.status = "disabled"
        db.commit()
    finally:
        db.close()

    monkeypatch.setattr(users_module, "hash_password", lambda _pw: "x")
    monkeypatch.setattr(security_policy, "validate_password_complexity", lambda _pw, _policy: [])

    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["用户名", "初始密码", "显示名", "邮箱", "角色", "状态", "允许登录方式", "手机", "部门"])
    sheet.append(["new_user", "Abc12345", "新用户", "", "", "", "", "", ""])
    buffer = io.BytesIO()
    workbook.save(buffer)

    res = _client(manager).post(
        "/users/import",
        files={
            "file": (
                "users.xlsx",
                buffer.getvalue(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["inserted"] == 0
    assert body["skipped"] == 1
    assert body["errors"][0]["msg"] == "所属组织节点已停用"
