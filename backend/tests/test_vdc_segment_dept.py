"""VDC 网段反查部门测试。

覆盖：三级单位精确同名绑定、三级单位对不上启用节点时回退二级、三级单位同名不唯一不绑定也不回退、
名称对不上不绑定、同一 CIDR 出现多个三级单位不绑定（一行能对上、另一行对不上也不绑定）、
同 CIDR 多部门不绑定、不覆盖已有绑定、可重复执行、
最长掩码优先、最长掩码多条部门不同给不出部门、命中网段没有部门、查不到返回空部门。
"""
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api.v1.asset_v7 import router
from app.core.vdc_segment_dept import bind_vdc_segments_to_org, lookup_vdc_dept
from app.database import Base, get_db
from app.dependencies import get_current_user
from app.models.asset import Asset
from app.models.asset_v7 import NetworkSegment
from app.models.org_node import OrgNode
from app.models.user import User

_TABLES = [OrgNode.__table__, NetworkSegment.__table__, Asset.__table__]


@pytest.fixture()
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=_TABLES)
    session = sessionmaker(bind=engine, autoflush=False, autocommit=False)()
    yield session
    session.close()
    engine.dispose()


def _org(db, node_id, name, status="active"):
    db.add(OrgNode(id=node_id, name=name, status=status))
    db.commit()
    return node_id


def _segment(db, cidr, org_node_id=None, status="ACTIVE", segment_type="VDC_SAFETY"):
    db.add(NetworkSegment(segment_name=f"VDC-{cidr}", segment_type=segment_type, cidr=cidr,
                          org_node_id=org_node_id, status=status, source="VDC_MIGRATION", version=1))
    db.commit()


def _vdc(db, cidr, level3, level2="大数据资源管理中心"):
    db.add(Asset(agent_id=0, type_code="vdc", identifier=cidr, extra_fields={
        "level1_unit": "深圳市政务服务和数据管理局", "level2_unit": level2, "level3_unit": level3, "cidr": cidr,
    }))
    db.commit()


def _dept_of(db, cidr):
    return db.query(NetworkSegment).filter_by(cidr=cidr).one().org_node_id


# ---------- 绑定 ----------

def test_level3_exact_name_is_bound(db):
    _org(db, 1, "云平台部")
    _segment(db, "10.134.86.0/24")
    _vdc(db, "10.134.86.0/24", "云平台部")
    stats = bind_vdc_segments_to_org(db)
    assert stats["bound"] == 1 and stats["name_unmatched"] == 0
    assert _dept_of(db, "10.134.86.0/24") == 1


def test_level2_is_used_only_when_level3_does_not_match(db):
    _org(db, 1, "大数据资源管理中心")
    _org(db, 2, "别的部门")
    _segment(db, "10.226.13.0/24")
    _vdc(db, "10.226.13.0/24", "网络管理部")
    assert bind_vdc_segments_to_org(db)["bound"] == 1
    assert _dept_of(db, "10.226.13.0/24") == 1


def test_level1_is_not_used_for_binding(db):
    _org(db, 1, "深圳市政务服务和数据管理局")
    _segment(db, "10.0.0.0/24")
    _vdc(db, "10.0.0.0/24", "对不上的三级", level2="也对不上的二级")
    stats = bind_vdc_segments_to_org(db)
    assert stats["bound"] == 0 and stats["name_unmatched"] == 1
    assert _dept_of(db, "10.0.0.0/24") is None


@pytest.mark.parametrize("name", ["网络管理", "网络管理部。", "网络部", "市网络管理部"])
def test_name_must_match_exactly(db, name):
    _org(db, 1, "网络管理部")
    _segment(db, "10.0.0.0/24")
    _vdc(db, "10.0.0.0/24", name)
    assert bind_vdc_segments_to_org(db)["name_unmatched"] == 1
    assert _dept_of(db, "10.0.0.0/24") is None


def test_duplicate_active_level3_name_is_not_bound_and_does_not_fall_back_to_level2(db):
    # 三级单位同名不唯一：不绑定，也不退到二级单位
    _org(db, 1, "信息中心")
    _org(db, 2, "信息中心")
    _org(db, 3, "大数据资源管理中心")
    _segment(db, "10.0.0.0/24")
    _vdc(db, "10.0.0.0/24", "信息中心")
    assert bind_vdc_segments_to_org(db)["name_unmatched"] == 1
    assert _dept_of(db, "10.0.0.0/24") is None


def test_inactive_node_with_same_name_is_ignored(db):
    _org(db, 1, "信息中心", status="disabled")
    _segment(db, "10.0.0.0/24")
    _vdc(db, "10.0.0.0/24", "信息中心")
    assert bind_vdc_segments_to_org(db)["name_unmatched"] == 1
    # 停用节点不会被当成部门
    assert _dept_of(db, "10.0.0.0/24") is None
    _org(db, 2, "信息中心")
    assert bind_vdc_segments_to_org(db)["bound"] == 1
    assert _dept_of(db, "10.0.0.0/24") == 2


def test_same_cidr_with_different_departments_is_not_bound(db):
    # 三级单位相同（都对不上组织架构），按二级单位对出来的部门不一致
    _org(db, 1, "信息安全管理中心")
    _org(db, 2, "大数据资源管理中心")
    _segment(db, "10.1.0.0/24")
    _vdc(db, "10.1.0.0/24", "对不上的三级", level2="信息安全管理中心")
    _vdc(db, "10.1.0.0/24", "对不上的三级", level2="大数据资源管理中心")
    stats = bind_vdc_segments_to_org(db)
    assert stats["multi_dept"] == 1 and stats["multi_unit"] == 0 and stats["bound"] == 0
    assert _dept_of(db, "10.1.0.0/24") is None


def test_same_cidr_with_multiple_level3_units_is_not_bound(db):
    # 线上被退回的情况：10.226.22.0/24 有两行，一行能对上、一行对不上，仍然不绑定
    _org(db, 1, "深圳市公园管理中心")
    _segment(db, "10.226.22.0/24")
    _vdc(db, "10.226.22.0/24", "深圳市公园管理中心")
    _vdc(db, "10.226.22.0/24", "一期迁移_市城管和综合执法局")
    stats = bind_vdc_segments_to_org(db)
    assert stats["multi_unit"] == 1 and stats["bound"] == 0
    assert _dept_of(db, "10.226.22.0/24") is None
    assert lookup_vdc_dept(db, "10.226.22.1")["org_node_id"] is None


def test_same_cidr_with_multiple_level3_units_is_not_bound_even_when_all_match(db):
    _org(db, 1, "一期迁移市规自局")
    _org(db, 2, "信息安全管理中心")
    _segment(db, "10.1.1.0/24")
    _vdc(db, "10.1.1.0/24", "一期迁移市规自局")
    _vdc(db, "10.1.1.0/24", "信息安全管理中心")
    stats = bind_vdc_segments_to_org(db)
    assert stats["multi_unit"] == 1 and stats["multi_dept"] == 0 and stats["bound"] == 0
    assert _dept_of(db, "10.1.1.0/24") is None


def test_same_cidr_with_same_level3_unit_is_bound(db):
    # 同一个 CIDR 多行的三级单位相同，才按这个单位绑定
    _org(db, 1, "网络管理部")
    _segment(db, "10.2.0.0/24")
    _vdc(db, "10.2.0.0/24", "网络管理部")
    _vdc(db, "10.2.0.0/24", "网络管理部")
    assert bind_vdc_segments_to_org(db)["bound"] == 1
    assert _dept_of(db, "10.2.0.0/24") == 1


def test_existing_binding_is_not_overwritten_and_rerun_is_idempotent(db):
    _org(db, 1, "云平台部")
    _org(db, 2, "网络管理部")
    _vdc(db, "10.3.0.0/24", "网络管理部")
    # 人工绑定：不覆盖
    _segment(db, "10.3.0.0/24", org_node_id=1)
    _segment(db, "10.3.1.0/24")
    _vdc(db, "10.3.1.0/24", "云平台部")

    first = bind_vdc_segments_to_org(db)
    assert first == {"total": 2, "already_bound": 1, "bound": 1, "multi_unit": 0, "multi_dept": 0,
                     "name_unmatched": 0, "no_vdc_rows": 0}
    assert _dept_of(db, "10.3.0.0/24") == 1 and _dept_of(db, "10.3.1.0/24") == 1

    second = bind_vdc_segments_to_org(db)
    assert second["bound"] == 0 and second["already_bound"] == 2


def test_segment_without_vdc_rows_is_not_bound(db):
    _org(db, 1, "云平台部")
    _segment(db, "10.4.0.0/24")
    assert bind_vdc_segments_to_org(db)["no_vdc_rows"] == 1
    assert _dept_of(db, "10.4.0.0/24") is None


def test_only_vdc_safety_segments_are_processed(db):
    _org(db, 1, "云平台部")
    _segment(db, "10.5.0.0/24", segment_type="DEPT_BUSINESS")
    _vdc(db, "10.5.0.0/24", "云平台部")
    stats = bind_vdc_segments_to_org(db)
    assert stats["total"] == 0 and stats["bound"] == 0
    assert _dept_of(db, "10.5.0.0/24") is None


# ---------- 反查 ----------

def test_lookup_returns_cidr_and_department(db):
    _org(db, 1, "云平台部")
    _segment(db, "10.134.86.0/24", org_node_id=1)
    result = lookup_vdc_dept(db, "10.134.86.20")
    assert result["matched"] is True and result["dept_status"] == "ok"
    assert result["org_node_id"] == 1 and result["org_name"] == "云平台部"
    assert [(s["cidr"], s["org_name"]) for s in result["segments"]] == [("10.134.86.0/24", "云平台部")]


def test_longest_prefix_wins(db):
    _org(db, 1, "云平台部")
    _org(db, 2, "网络管理部")
    _segment(db, "10.0.0.0/16", org_node_id=1)
    _segment(db, "10.0.5.0/24", org_node_id=2)
    result = lookup_vdc_dept(db, "10.0.5.9")
    assert [s["cidr"] for s in result["segments"]] == ["10.0.5.0/24"]
    assert result["org_node_id"] == 2
    # 不在 /24 里的 IP 落到 /16
    assert lookup_vdc_dept(db, "10.0.9.9")["org_node_id"] == 1


def test_same_longest_prefix_with_different_departments_gives_no_department(db):
    # 网段按 (类型, CIDR 文本) 唯一，掩码相同又同时包含一个 IP 只会是写法不同的同一个网段
    _org(db, 1, "云平台部")
    _org(db, 2, "网络管理部")
    _segment(db, "10.0.5.0/24", org_node_id=1)
    _segment(db, "10.0.5.200/24", org_node_id=2)
    result = lookup_vdc_dept(db, "10.0.5.9")
    assert result["matched"] is True and result["dept_status"] == "multi_dept"
    assert result["org_node_id"] is None and result["org_name"] is None
    assert len(result["segments"]) == 2


def test_hit_segment_without_department_returns_segment_and_empty_department(db):
    _segment(db, "10.0.5.0/24")
    result = lookup_vdc_dept(db, "10.0.5.9")
    assert result["matched"] is True and result["dept_status"] == "empty"
    assert result["segments"][0]["cidr"] == "10.0.5.0/24"
    assert result["org_node_id"] is None and result["org_name"] is None


def test_miss_returns_empty_department(db):
    _org(db, 1, "云平台部")
    _segment(db, "10.0.5.0/24", org_node_id=1)
    result = lookup_vdc_dept(db, "10.0.6.9")
    assert result == {"ip": "10.0.6.9", "matched": False, "segments": [],
                      "org_node_id": None, "org_name": None, "dept_status": "miss"}


def test_only_active_vdc_safety_segments_are_looked_up(db):
    _org(db, 1, "云平台部")
    _segment(db, "10.0.5.0/24", org_node_id=1, status="DELETED")
    _segment(db, "10.0.6.0/24", org_node_id=1, segment_type="DEPT_BUSINESS")
    assert lookup_vdc_dept(db, "10.0.5.9")["matched"] is False
    assert lookup_vdc_dept(db, "10.0.6.9")["matched"] is False


def test_invalid_cidr_is_skipped_and_host_bits_are_tolerated(db):
    _org(db, 1, "云平台部")
    _segment(db, "10.0.5.3/33", org_node_id=1)
    _segment(db, "10.0.9.7/24", org_node_id=1)
    assert lookup_vdc_dept(db, "10.0.5.9")["matched"] is False
    assert lookup_vdc_dept(db, "10.0.9.7")["org_node_id"] == 1


# ---------- 只读接口 ----------

@pytest.fixture()
def client(db):
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: User(
        username="admin", password_hash="x", role="admin", is_active=True, data_scope_all=True)
    with TestClient(app) as test_client:
        yield test_client


def test_api_lookup(client, db):
    _org(db, 1, "云平台部")
    _segment(db, "10.0.5.0/24", org_node_id=1)
    body = client.get("/asset/v7/segments/dept-by-ip", params={"ip": "10.0.5.9"}).json()
    assert (body["matched"], body["dept_status"], body["org_node_id"]) == (True, "ok", 1)
    miss = client.get("/asset/v7/segments/dept-by-ip", params={"ip": "10.9.9.9"}).json()
    assert (miss["matched"], miss["org_node_id"], miss["segments"]) == (False, None, [])
    bad = client.get("/asset/v7/segments/dept-by-ip", params={"ip": "not-an-ip"})
    assert bad.status_code == 422
    assert client.get("/asset/v7/segments/dept-by-ip").status_code == 422
