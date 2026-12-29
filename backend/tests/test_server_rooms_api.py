"""机房信息管理接口测试（列表/新增/编辑/删除 + 绑定校验 + 总览机房名称）。

覆盖：列表同时返回在用和停用、历史状态值按在用显示、按名称/物理位置搜索、
新增自动生成编码且默认在用、重名拒绝、编辑可改状态、
删除前按 room_id 和 extra_fields.room_name 做绑定校验、
总览序列化带 room_name、导入只认在用机房。
"""
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import JSON, create_engine
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api.v1.asset_v7 import _room_name_map, _serialize_asset, router as v7_router
from app.api.v1.asset_v7_import import RowError, _asset_room, _find_room, _find_room_disabled, _room_rows
from app.api.v1.asset_v7_meta import router as meta_router
from app.database import Base, get_db
from app.dependencies import get_current_user
from app.models.asset_v7 import ServerRoom
from app.models.audit_log import AuditLog
from app.models.department_asset import DepartmentAsset
from app.models.user import User

_TABLES = [ServerRoom.__table__, DepartmentAsset.__table__, User.__table__, AuditLog.__table__]


@pytest.fixture()
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    swapped = [
        (column, column.type)
        for table in _TABLES
        for column in table.columns
        if isinstance(column.type, (JSONB, ARRAY))
    ]
    for column, _ in swapped:
        column.type = JSON()
    try:
        Base.metadata.create_all(engine, tables=_TABLES)
        session = sessionmaker(bind=engine, autoflush=False, autocommit=False)()
        session.add(User(id=1, username="admin", password_hash="x", role="admin", is_active=True, data_scope_all=True))
        session.commit()
        yield session
        session.close()
    finally:
        for column, original_type in swapped:
            column.type = original_type
        engine.dispose()


@pytest.fixture()
def client(db):
    app = FastAPI()
    app.include_router(v7_router)
    app.include_router(meta_router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: db.query(User).filter(User.id == 1).one()
    with TestClient(app) as test_client:
        yield test_client


def _room(db, name, status="ACTIVE", **kwargs):
    room = ServerRoom(room_code=f"R-{name}", room_name=name, status=status, source="MANUAL", version=1, **kwargs)
    db.add(room)
    db.commit()
    return room


def _asset(db, ip, room_id=None, lifecycle="IN_USE", extra=None):
    asset = DepartmentAsset(
        asset_code=f"ZA-{ip.replace('.', '-')}",
        ip=ip,
        room_id=room_id,
        lifecycle_status=lifecycle,
        review_status="APPROVED",
        extra_fields=extra,
    )
    db.add(asset)
    db.commit()
    return asset


# ---------- 列表 ----------

def test_list_returns_active_and_disabled_with_legacy_status(db, client):
    _room(db, "在用机房", status="ACTIVE", location="福田", created_by=1)
    _room(db, "停用机房", status="DISABLED")
    _room(db, "历史机房", status="启用")

    body = client.get("/asset/v7/rooms").json()
    assert body["total"] == 3
    labels = {item["room_name"]: item["status_label"] for item in body["items"]}
    assert labels == {"在用机房": "在用", "停用机房": "停用", "历史机房": "在用"}
    item = next(i for i in body["items"] if i["room_name"] == "在用机房")
    assert item["location"] == "福田"
    assert item["created_by_name"] == "admin"
    assert item["created_at"]
    assert all("room_type" not in i for i in body["items"])


def test_list_search_by_name_and_location(db, client):
    _room(db, "深业上城机房", location="深圳市福田区")
    _room(db, "方大城机房", location="深圳市南山区")

    by_name = client.get("/asset/v7/rooms", params={"keyword": "方大城"}).json()
    assert by_name["total"] == 1 and by_name["items"][0]["room_name"] == "方大城机房"
    by_location = client.get("/asset/v7/rooms", params={"keyword": "福田"}).json()
    assert by_location["total"] == 1 and by_location["items"][0]["room_name"] == "深业上城机房"


# ---------- 新增 / 编辑 ----------

def test_create_generates_code_and_defaults_active(db, client):
    resp = client.post("/asset/v7/rooms", json={"room_name": "新机房", "location": "罗湖"})
    assert resp.status_code == 201
    room = db.query(ServerRoom).filter(ServerRoom.room_name == "新机房").one()
    assert room.room_code.startswith("ROOM-") and room.status == "ACTIVE" and room.created_by == 1

    dup = client.post("/asset/v7/rooms", json={"room_name": "新机房"})
    assert dup.status_code == 409

    missing = client.post("/asset/v7/rooms", json={"location": "没有名称"})
    assert missing.status_code == 422


def test_update_changes_name_location_status_remark(db, client):
    room = _room(db, "旧机房", location="旧址", remark="旧备注")
    resp = client.put(f"/asset/v7/rooms/{room.id}", json={
        "room_name": "新机房名", "location": "新址", "status": "DISABLED", "remark": "新备注", "version": 1,
    })
    assert resp.status_code == 200
    db.refresh(room)
    assert room.room_name == "新机房名" and room.location == "新址"
    assert room.status == "DISABLED" and room.remark == "新备注"
    assert room.room_code == "R-旧机房"  # 编码不由页面维护

    other = _room(db, "另一个机房")
    dup = client.put(f"/asset/v7/rooms/{other.id}", json={"room_name": "新机房名"})
    assert dup.status_code == 409


# ---------- 删除绑定校验 ----------

def test_delete_blocked_by_room_id_any_lifecycle(db, client):
    room = _room(db, "绑定机房")
    for index, lifecycle in enumerate(("IN_USE", "PENDING_INBOUND", "OUT_OF_USE")):
        _asset(db, f"10.0.0.{index + 1}", room_id=room.id, lifecycle=lifecycle)
    resp = client.delete(f"/asset/v7/rooms/{room.id}")
    assert resp.status_code == 409
    assert resp.json()["detail"] == "该机房仍有资产绑定，不能删除"


def test_delete_blocked_by_extra_fields_room_name(db, client):
    room = _room(db, "名称绑定机房")
    _asset(db, "10.0.1.1", extra={"room_name": "名称绑定机房"})
    resp = client.delete(f"/asset/v7/rooms/{room.id}")
    assert resp.status_code == 409
    assert resp.json()["detail"] == "该机房仍有资产绑定，不能删除"


def test_delete_allowed_without_binding(db, client):
    room = _room(db, "空闲机房")
    _asset(db, "10.0.2.1", room_id=None)
    resp = client.delete(f"/asset/v7/rooms/{room.id}")
    assert resp.status_code == 200
    assert db.query(ServerRoom).filter(ServerRoom.id == room.id).count() == 0

    missing = client.delete("/asset/v7/rooms/999")
    assert missing.status_code == 404


# ---------- 总览机房名称 ----------

def test_serialize_asset_includes_room_name(db):
    room = _room(db, "展示机房")
    asset = _asset(db, "10.1.1.1", room_id=room.id)
    data = _serialize_asset(
        asset,
        org_names={},
        risks={},
        host_ips=set(),
        terminal_ips=set(),
        pending_outbound={},
        room_names=_room_name_map(db, [room.id]),
    )
    assert data["room_name"] == "展示机房"

    unbound = _asset(db, "10.1.1.2", room_id=None)
    data = _serialize_asset(
        unbound,
        org_names={},
        risks={},
        host_ips=set(),
        terminal_ips=set(),
        pending_outbound={},
    )
    assert data["room_name"] is None


# ---------- 导入机房绑定：在用通过 / 停用待确认 / 对不上失败 ----------

def test_find_room_matches_active_and_disabled_by_plain_or_suffix_name(db):
    disabled = _room(db, "停用机房", status="DISABLED")
    _room(db, "在用机房")

    # 在用机房直接绑定；停用机房不在在用匹配里
    assert _find_room(db, "在用机房") is not None
    assert _find_room(db, "停用机房") is None
    # 「机房名称」和「机房名称（停用）」都识别成同一个停用机房
    found = _find_room_disabled(db, "停用机房（停用）")
    assert found is not None and found.id == disabled.id
    assert _find_room_disabled(db, "在用机房") is None


def test_asset_room_binds_active_pending_disabled_fails_missing(db):
    disabled = _room(db, "停用机房", status="DISABLED")
    out = {}
    _asset_room(db, out, {"所属机房": "停用机房"})
    assert out["room_id"] == disabled.id and out["room_disabled"] == "停用机房"

    out = {}
    _asset_room(db, out, {"所属机房": "停用机房（停用）"})
    assert out["room_id"] == disabled.id and out["room_disabled"] == "停用机房"

    active = _room(db, "在用机房")
    out = {}
    _asset_room(db, out, {"所属机房": "在用机房"})
    assert out["room_id"] == active.id and "room_disabled" not in out

    # 完全对不上仍然失败
    with pytest.raises(RowError) as exc:
        _asset_room(db, {}, {"所属机房": "不存在的机房"})
    assert exc.value.code == "E-ROOM-404"


def test_template_room_rows_include_active_and_disabled_with_suffix(db):
    _room(db, "在用机房", status="ACTIVE")
    _room(db, "停用机房", status="DISABLED")
    rows = _room_rows(db)
    names = {row[1] for row in rows}
    assert names == {"在用机房", "停用机房（停用）"}
