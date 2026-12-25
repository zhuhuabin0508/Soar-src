"""IP 段配发按 VDC 网段维护的接口测试。

覆盖：列表带绑定状态和原始单位、按绑定状态筛选、按三级单位搜索、
人工绑定后反查得到部门、部门不存在时拒绝保存。
"""
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import JSON, BigInteger, Integer, create_engine
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api.v1.asset_v7 import router as v7_router
from app.api.v1.asset_v7_meta import router as meta_router
from app.core.vdc_segment_dept import lookup_vdc_dept
from app.database import Base, get_db
from app.dependencies import get_current_user
from app.models.asset import Asset
from app.models.asset_v7 import BusinessSystem, NetworkSegment, NetworkSegmentSystem
from app.models.audit_log import AuditLog
from app.models.org_node import OrgNode
from app.models.user import User

_TABLES = [
    OrgNode.__table__,
    NetworkSegment.__table__,
    NetworkSegmentSystem.__table__,
    BusinessSystem.__table__,
    Asset.__table__,
    AuditLog.__table__,
]


@pytest.fixture()
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    swapped = [
        (column, column.type)
        for table in _TABLES
        for column in table.columns
        if isinstance(column.type, (JSONB, BigInteger, ARRAY))
    ]
    for column, _ in swapped:
        column.type = Integer() if isinstance(column.type, BigInteger) else JSON()
    try:
        Base.metadata.create_all(engine, tables=_TABLES)
        session = sessionmaker(bind=engine, autoflush=False, autocommit=False)()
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
    app.dependency_overrides[get_current_user] = lambda: User(
        id=1, username="admin", password_hash="x", role="admin", is_active=True, data_scope_all=True
    )
    with TestClient(app) as test_client:
        yield test_client


def _org(db, node_id, name):
    db.add(OrgNode(id=node_id, name=name, status="active"))
    db.commit()


def _segment(db, cidr, org_node_id=None, name=None):
    db.add(NetworkSegment(
        segment_name=name or f"VDC-{cidr}",
        segment_type="VDC_SAFETY",
        cidr=cidr,
        org_node_id=org_node_id,
        status="ACTIVE",
        source="VDC_MIGRATION",
        version=1,
    ))
    db.commit()


def _vdc(db, cidr, level3, level2="大数据资源管理中心"):
    db.add(Asset(agent_id=0, type_code="vdc", identifier=cidr, extra_fields={
        "level1_unit": "深圳市政务服务和数据管理局",
        "level2_unit": level2,
        "level3_unit": level3,
        "business_system": "演示系统",
        "cidr": cidr,
    }))
    db.commit()


def test_list_shows_bind_status_and_vdc_units(client, db):
    _org(db, 1, "云平台部")
    _segment(db, "10.255.250.0/24", org_node_id=1)
    _segment(db, "10.255.251.0/24")
    _vdc(db, "10.255.250.0/24", "云平台部")
    _vdc(db, "10.255.251.0/24", "办公室")

    body = client.get("/asset/v7/segments", params={"segment_type": "VDC_SAFETY"}).json()
    assert body["summary"] == {"total": 2, "bound": 1, "unbound": 1}
    by_cidr = {item["cidr"]: item for item in body["items"]}
    assert by_cidr["10.255.251.0/24"]["bind_status"] == "unbound"
    assert by_cidr["10.255.251.0/24"]["level3_unit"] == "办公室"
    assert by_cidr["10.255.250.0/24"]["org_name"] == "云平台部"
    assert body["items"][0]["cidr"] == "10.255.251.0/24"


def test_unbound_filter_and_level3_keyword(client, db):
    _org(db, 1, "云平台部")
    _segment(db, "10.255.250.0/24", org_node_id=1)
    _segment(db, "10.255.251.0/24")
    _vdc(db, "10.255.251.0/24", "办公室")

    unbound = client.get("/asset/v7/segments", params={
        "segment_type": "VDC_SAFETY", "bind_status": "unbound",
    }).json()
    assert unbound["total"] == 1
    assert unbound["items"][0]["cidr"] == "10.255.251.0/24"

    found = client.get("/asset/v7/segments", params={
        "segment_type": "VDC_SAFETY", "keyword": "办公室",
    }).json()
    assert found["total"] == 1
    assert found["items"][0]["level3_unit"] == "办公室"


def test_manual_bind_then_lookup_returns_department(client, db):
    _org(db, 8, "演示部门")
    _segment(db, "10.255.252.0/24", name="DEMO-VDC-MANUAL")
    listed = client.get("/asset/v7/segments", params={"keyword": "10.255.252.0/24"}).json()
    segment = listed["items"][0]

    saved = client.put(f"/asset/v7/segments/{segment['id']}", json={
        "segment_name": "DEMO-VDC-MANUAL",
        "segment_type": "VDC_SAFETY",
        "cidr": "10.255.252.0/24",
        "org_node_id": 8,
        "version": segment["version"],
    })
    assert saved.status_code == 200
    lookup = lookup_vdc_dept(db, "10.255.252.10")
    assert lookup["dept_status"] == "ok"
    assert lookup["org_node_id"] == 8
    api_lookup = client.get("/asset/v7/segments/dept-by-ip", params={"ip": "10.255.252.10"}).json()
    assert api_lookup["org_name"] == "演示部门"


def test_unknown_department_is_rejected(client, db):
    _segment(db, "10.255.252.0/24", name="DEMO-VDC-MANUAL")
    listed = client.get("/asset/v7/segments", params={"keyword": "10.255.252.0/24"}).json()
    segment = listed["items"][0]
    resp = client.put(f"/asset/v7/segments/{segment['id']}", json={
        "segment_name": "DEMO-VDC-MANUAL",
        "segment_type": "VDC_SAFETY",
        "cidr": "10.255.252.0/24",
        "org_node_id": 999,
        "version": segment["version"],
    })
    assert resp.status_code == 422


def test_bind_keeps_vlan_gateway_and_system_links(client, db):
    _org(db, 8, "演示部门")
    db.add(NetworkSegment(
        segment_name="DEMO-VDC-MANUAL",
        segment_type="VDC_SAFETY",
        cidr="10.255.252.0/24",
        vlan="100",
        gateway="10.255.252.1",
        remark="keep-me",
        status="ACTIVE",
        source="VDC_MIGRATION",
        version=1,
    ))
    db.add(BusinessSystem(id=3, system_name="演示系统", is_critical_infra=False))
    db.commit()
    segment = db.query(NetworkSegment).filter(NetworkSegment.cidr == "10.255.252.0/24").one()
    db.add(NetworkSegmentSystem(segment_id=segment.id, system_id=3))
    db.commit()

    saved = client.put(f"/asset/v7/segments/{segment.id}", json={
        "segment_name": "DEMO-VDC-MANUAL",
        "segment_type": "VDC_SAFETY",
        "cidr": "10.255.252.0/24",
        "org_node_id": 8,
        "remark": "keep-me",
        "version": 1,
    })
    assert saved.status_code == 200
    db.refresh(segment)
    assert segment.org_node_id == 8
    assert segment.vlan == "100"
    assert segment.gateway == "10.255.252.1"
    assert segment.remark == "keep-me"
    rels = db.query(NetworkSegmentSystem).filter(NetworkSegmentSystem.segment_id == segment.id).all()
    assert [row.system_id for row in rels] == [3]
