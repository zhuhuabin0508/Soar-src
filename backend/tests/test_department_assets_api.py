"""部门资产 API 测试：组织范围、CRUD、导入。"""
import io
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

from app.api.v1.department_assets import router as department_assets_router
from app.database import Base, get_db
from app.dependencies import get_current_user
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
    DepartmentAsset.__table__,
    AuditLog.__table__,
]

_app = FastAPI()
_app.include_router(department_assets_router)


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
    db, username: str, role: Role, org_node_id: int | None = None, *,
    admin: bool = False, include_descendants: bool = False,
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
        role = _role(db, "dept_operator", {
            "asset_department": ["view", "edit", "delete", "import", "export"],
        })
        user_a = _user(db, "user_a", role, node_a.id)
        user_b = _user(db, "user_b", role, node_b.id)
        admin_role = _role(db, "admin", {"asset_department": ["view", "edit", "delete", "import", "export"]})
        admin = _user(db, "admin", admin_role, root.id, admin=True)
        asset_a = DepartmentAsset(org_node_id=node_a.id, asset_name="资产A", ip="10.0.0.1")
        asset_b = DepartmentAsset(org_node_id=node_b.id, asset_name="资产B", ip="10.0.0.2")
        db.add_all([asset_a, asset_b])
        db.commit()
        db.refresh(asset_a)
        db.refresh(asset_b)
        ids = (asset_a.id, asset_b.id)
        return root, node_a, node_b, user_a, user_b, admin, ids
    finally:
        db.close()


def test_list_only_own_node():
    _, node_a, node_b, user_a, _, _, (asset_a_id, asset_b_id) = _setup()
    client = _client(user_a)
    response = client.get("/department-assets")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total"] == 1
    assert body["items"][0]["id"] == asset_a_id
    assert body["items"][0]["org_name"] == node_a.name

    # 按节点筛选 B 仍为空
    response = client.get(f"/department-assets?org_node_id={node_b.id}")
    assert response.json()["total"] == 0


def test_detail_outside_scope_404():
    _, _, _, user_a, _, _, (_, asset_b_id) = _setup()
    client = _client(user_a)
    response = client.get(f"/department-assets/{asset_b_id}")
    assert response.status_code == 404


def test_admin_sees_all_nodes():
    _, _, _, _, _, admin, (_, asset_b_id) = _setup()
    client = _client(admin)
    body = client.get("/department-assets").json()
    assert body["total"] == 2
    assert client.get(f"/department-assets/{asset_b_id}").status_code == 200


def test_create_defaults_to_own_node():
    _, node_a, node_b, user_a, _, _, _ = _setup()
    client = _client(user_a)
    response = client.post("/department-assets", json={
        "system_name": "系统1",
        "asset_name": "新资产",
        "ip": "10.0.0.9",
    })
    assert response.status_code == 201, response.text
    assert response.json()["org_node_id"] == node_a.id

    # 显式写到范围外节点拒绝
    response = client.post("/department-assets", json={
        "org_node_id": node_b.id,
        "asset_name": "越界资产",
    })
    assert response.status_code == 403


def test_update_and_delete_scope_checked():
    _, _, _, user_a, _, _, (_, asset_b_id) = _setup()
    client = _client(user_a)
    assert client.put(f"/department-assets/{asset_b_id}", json={"asset_name": "改"}).status_code == 404
    assert client.delete(f"/department-assets/{asset_b_id}").status_code == 404


def test_create_requires_name_or_ip():
    _, _, _, user_a, _, _, _ = _setup()
    client = _client(user_a)
    response = client.post("/department-assets", json={"system_name": "只有系统"})
    assert response.status_code == 400


def test_import_csv_with_headers_and_org_node():
    _, node_a, _, user_a, _, _, _ = _setup()
    client = _client(user_a)
    csv_content = (
        "组织节点,序号,系统名称,子系统名称,部署环境,资产名称,IP,资产一级分类,资产二级分类,"
        "应用运维单位/部门,运维负责人,网络资产安全责任单位/部门,安全责任人,所属云,网段,备注\n"
        f"{node_a.name},1,导入系统,子1,生产,导入资产,10.0.0.11,一级,二级,运维部,张三,安全部,李四,公有云,10.0.0.0/24,备注\n"
        ",2,导入系统2,,测试,导入资产2,10.0.0.12,,,,,,,,,\n"
        ",3,,,,,,,,,,,,,,,\n"
        ",4,缺资产名/IP,,,,,,,,,,,,,,\n"
    )
    response = client.post(
        "/department-assets/import",
        files={"file": ("dept.csv", io.BytesIO(csv_content.encode("utf-8")), "text/csv")},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["success"] == 2
    assert body["failed"] == 1
    assert body["errors"][0]["row"] == 5

    listed = client.get("/department-assets").json()
    # 初始化时已有一条「资产A」，再加导入的 2 条
    assert listed["total"] == 3
    names = {item["asset_name"] for item in listed["items"]}
    assert {"导入资产", "导入资产2"} <= names


def test_import_with_selected_org_node():
    """超管导入时选择目标部门：未填组织节点列的行落到所选节点。"""
    _, node_a, node_b, _, _, admin, _ = _setup()
    client = _client(admin)
    csv_content = "系统名称,资产名称,IP\n导入系统,选节点资产,10.0.0.21\n"
    response = client.post(
        f"/department-assets/import?org_node_id={node_b.id}",
        files={"file": ("dept.csv", io.BytesIO(csv_content.encode("utf-8")), "text/csv")},
    )
    assert response.status_code == 200, response.text
    assert response.json()["success"] == 1

    listed = client.get(f"/department-assets?org_node_id={node_b.id}").json()
    names = {item["asset_name"] for item in listed["items"]}
    assert "选节点资产" in names


def test_import_selected_node_outside_scope_rejected():
    """普通用户不能把导入目标指定到范围外节点。"""
    _, _, node_b, user_a, _, _, _ = _setup()
    client = _client(user_a)
    csv_content = "资产名称,IP\n越界导入,10.0.0.22\n"
    response = client.post(
        f"/department-assets/import?org_node_id={node_b.id}",
        files={"file": ("dept.csv", io.BytesIO(csv_content.encode("utf-8")), "text/csv")},
    )
    assert response.status_code == 403


def test_import_options_scoped_to_data_scope():
    """部门用户只拿到自己节点及下级，超管拿到全部。"""
    db = _db()
    try:
        root = _node(db, "ROOT")
        node_a = _node(db, "A", root.id)
        child = _node(db, "A-1", node_a.id)
        node_b = _node(db, "B", root.id)
        role = _role(db, "dept_importer", {
            "asset_department": ["view", "edit", "import"],
        })
        dept_user = _user(
            db, "dept_a", role, node_a.id, include_descendants=True,
        )
        admin_role = _role(db, "admin2", {"asset_department": ["view", "edit", "import"]})
        admin = _user(db, "admin2", admin_role, root.id, admin=True)
    finally:
        db.close()

    dept_client = _client(dept_user)
    items = dept_client.get("/department-assets/import-options").json()["items"]
    ids = {item["id"] for item in items}
    assert ids == {node_a.id, child.id}
    assert node_b.id not in ids

    admin_client = _client(admin)
    admin_ids = {
        item["id"] for item in admin_client.get("/department-assets/import-options").json()["items"]
    }
    assert {root.id, node_a.id, child.id, node_b.id} <= admin_ids


def test_list_filter_parent_includes_descendants():
    """按父节点筛选时包含其全部下级；选根节点可看整棵树。"""
    db = _db()
    try:
        root = _node(db, "ROOT")
        node_a = _node(db, "A", root.id)
        child = _node(db, "A-1", node_a.id)
        node_b = _node(db, "B", root.id)
        role = _role(db, "viewer_role", {"asset_department": ["view"]})
        admin_role = _role(db, "admin_role", {"asset_department": ["view"]})
        admin = _user(db, "admin", admin_role, root.id, admin=True)
        _user(db, "viewer", role, node_a.id)
        db.add_all([
            DepartmentAsset(org_node_id=child.id, asset_name="子节点资产", ip="10.0.1.1"),
            DepartmentAsset(org_node_id=node_b.id, asset_name="B节点资产", ip="10.0.2.1"),
        ])
        db.commit()
    finally:
        db.close()

    client = _client(admin)
    a_items = client.get(f"/department-assets?org_node_id={node_a.id}").json()["items"]
    assert {item["asset_name"] for item in a_items} == {"子节点资产"}

    root_items = client.get(f"/department-assets?org_node_id={root.id}").json()["items"]
    assert {item["asset_name"] for item in root_items} == {"子节点资产", "B节点资产"}


def test_org_options_respects_data_scope():
    """页面节点下拉：仅本节点 / 含下级 / 多节点授权分别返回正确集合。"""
    db = _db()
    try:
        root = _node(db, "ROOT")
        node_a = _node(db, "A", root.id)
        child = _node(db, "A-1", node_a.id)
        node_b = _node(db, "B", root.id)
        node_c = _node(db, "C", root.id)
        role = _role(db, "viewer_role", {"asset_department": ["view"]})
        own_only = _user(db, "own_only", role, node_a.id)
        with_sub = _user(
            db, "with_sub", role, node_a.id, include_descendants=True,
        )
        multi = _user(db, "multi", role, node_a.id)
        db.add(UserOrgGrant(
            user_id=multi.id,
            org_node_id=node_c.id,
            can_view=True,
            can_maintain=False,
        ))
        admin_role = _role(db, "admin_role", {"asset_department": ["view"]})
        admin = _user(db, "admin", admin_role, root.id, admin=True)
        db.commit()
    finally:
        db.close()

    def ids(user):
        client = _client(user)
        items = client.get("/department-assets/org-options").json()["items"]
        return {item["id"] for item in items}

    assert ids(own_only) == {node_a.id}
    assert ids(with_sub) == {node_a.id, child.id}
    assert ids(multi) == {node_a.id, node_c.id}
    assert {root.id, node_a.id, child.id, node_b.id, node_c.id} <= ids(admin)


def test_import_permission_denied_without_import():
    db = _db()
    try:
        root = _node(db, "ROOT2")
        role = _role(db, "viewer_only", {"asset_department": ["view"]})
        user = _user(db, "viewer", role, root.id)
    finally:
        db.close()
    client = _client(user)
    response = client.post(
        "/department-assets/import",
        files={"file": ("dept.csv", io.BytesIO(b"asset_name\nx\n"), "text/csv")},
    )
    assert response.status_code == 403


def test_import_overlong_field_row_fails_without_aborting_others():
    """字段超长只让该行失败，其他行继续导入，不整批 500。"""
    _, _, _, user_a, _, _, _ = _setup()
    client = _client(user_a)
    long_remark = "x" * 4001
    csv_content = (
        "系统名称,资产名称,IP,备注\n"
        "系统1,正常资产,10.0.0.31,ok\n"
        f"系统2,超长资产,10.0.0.32,{long_remark}\n"
    )
    response = client.post(
        "/department-assets/import",
        files={"file": ("dept.csv", io.BytesIO(csv_content.encode("utf-8")), "text/csv")},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["success"] == 1
    assert body["failed"] == 1
    assert "备注超长" in body["errors"][0]["message"]


def test_import_rejects_oversized_file(monkeypatch):
    """超过大小上限直接 413，不进入逐行解析。"""
    from app.api.v1 import department_assets as module

    _, _, _, user_a, _, _, _ = _setup()
    monkeypatch.setattr(module, "_MAX_IMPORT_BYTES", 50)
    client = _client(user_a)
    csv_content = "资产名称,IP\n" + ("x" * 100) + ",10.0.0.41\n"
    response = client.post(
        "/department-assets/import",
        files={"file": ("dept.csv", io.BytesIO(csv_content.encode("utf-8")), "text/csv")},
    )
    assert response.status_code == 413


def test_import_rejects_too_many_rows(monkeypatch):
    """超过行数上限直接 400，避免长事务。"""
    from app.api.v1 import department_assets as module

    _, _, _, user_a, _, _, _ = _setup()
    monkeypatch.setattr(module, "_MAX_IMPORT_ROWS", 1)
    client = _client(user_a)
    csv_content = "资产名称,IP\n资产1,10.0.0.51\n资产2,10.0.0.52\n"
    response = client.post(
        "/department-assets/import",
        files={"file": ("dept.csv", io.BytesIO(csv_content.encode("utf-8")), "text/csv")},
    )
    assert response.status_code == 400
    assert "最多导入" in response.json()["detail"]
