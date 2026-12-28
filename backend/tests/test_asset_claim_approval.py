"""待认领入池后的匹配、认领、审批通过后写入或补全总览。

覆盖：
- 比较规则：VDC 有部门按部门 + IP 匹配；VDC 查不到部门只比 IP；只比 IP 命中多条不猜；
  空 MAC 原行补充 MAC；MAC 相同只补 IPv6；已经齐了不再要求认领；多 MAC；另一条；测绘 IP 行同一套规则。
- 认领：认领即开入库单进入入库确认；审批通过前不写总览、不补 MAC、不补 IPv6；退回不写总览。
- 审批通过后：补进空 MAC 原行、只补 IPv6、新写一行；多 MAC 先补原行再增行。
- 不再自动补 MAC：入库确认通过后不自动补 MAC；提交人不能审批自己的入库。
"""
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import JSON, Integer, create_engine, event, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api.v1 import asset_v7
from app.api.v1.asset_v7 import AssetIn, ClaimIn, OrderActionIn
from app.core import asset_pool_status
from app.core.asset_pool_status import sync_pool_inbound_status
from app.database import Base
from app.models.asset_v7 import (
    AssetApiEndpoint,
    AssetDiscoveryLink,
    AssetDiscoveryMark,
    AssetFieldChange,
    AssetLifecycleOrder,
    AssetSourceSyncState,
    AssetSystemRel,
    AssetTagDict,
    AssetTagRel,
    NetworkSegment,
)
from app.models.audit_log import AuditLog
from app.models.department_asset import DepartmentAsset
from app.models.org_node import OrgNode, UserOrgGrant
from app.models.role import Role
from app.models.std_asset import StdAssetHost, StdAssetSurface
from app.models.user import User

_TABLES = [
    User.__table__, Role.__table__, UserOrgGrant.__table__,
    StdAssetHost.__table__, StdAssetSurface.__table__, DepartmentAsset.__table__,
    AssetDiscoveryMark.__table__, AssetDiscoveryLink.__table__, AssetLifecycleOrder.__table__,
    AssetFieldChange.__table__, AssetSystemRel.__table__, AssetTagDict.__table__, AssetTagRel.__table__,
    AssetSourceSyncState.__table__, OrgNode.__table__, AuditLog.__table__, AssetApiEndpoint.__table__,
    NetworkSegment.__table__,
]
_DB = None
_DEPT = 1
_OTHER_DEPT = 2
_SEQ = [0]


@pytest.fixture(autouse=True)
def db():
    global _DB
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)

    @event.listens_for(engine, "connect")
    def _register_pg_functions(dbapi_connection, _record):
        dbapi_connection.create_function("concat", -1, lambda *parts: "".join(str(p) for p in parts if p is not None))
        dbapi_connection.create_function("btrim", 1, lambda value: value.strip() if isinstance(value, str) else value)
        dbapi_connection.create_function(
            "split_part", 3,
            lambda value, delimiter, index: (
                str(value).split(delimiter)[int(index) - 1]
                if value is not None and 0 <= int(index) - 1 < len(str(value).split(delimiter))
                else ""
            ),
        )

    swapped = []
    for table in _TABLES:
        for column in table.columns:
            if isinstance(column.type, (ARRAY, JSONB)):
                swapped.append((column, column.type))
                column.type = JSON()
            elif column.primary_key and column.table.name.startswith("std_asset_"):
                swapped.append((column, column.type))
                column.type = Integer()
    Base.metadata.create_all(engine, tables=_TABLES)
    with engine.begin() as conn:
        for name in ("ux_asset_org_ip_mac", "ux_asset_org_ip_nomac"):
            conn.execute(text(f"DROP INDEX {name}"))
    session = sessionmaker(bind=engine, autoflush=False, autocommit=False)()
    session.add(OrgNode(id=_DEPT, name="运维部", status="active"))
    session.add(OrgNode(id=_OTHER_DEPT, name="教育局", status="active"))
    session.commit()
    _DB = session
    _SEQ[0] = 0
    yield session
    _DB = None
    session.close()
    engine.dispose()
    for column, original_type in swapped:
        column.type = original_type


# 认领人和审批人是两个不同的账号，都有数据范围内的全部权限
CLAIMER = User(id=1, username="claimer", password_hash="x", role="admin", is_active=True, data_scope_all=True)
APPROVER = User(id=2, username="approver", password_hash="x", role="admin", is_active=True, data_scope_all=True)
ADMIN = User(id=3, username="admin", password_hash="x", role="admin", is_active=True, data_scope_all=True)


def _host(source, source_id, ip, mac, asset_type="server", ipv6=""):
    _DB.add(StdAssetHost(source_code=source, source_id=source_id, device_id=1, host_key=source_id, ip=ip, mac=mac,
                         ipv6=ipv6, asset_name=f"host-{source_id}", status="online", asset_type=asset_type))
    _DB.commit()
    return f"{source}:{source_id}"


def _surface(source_id, ip, mac, ipv6=""):
    _DB.add(StdAssetSurface(source_code="FY", source_id=source_id, device_id=2, surface_kind="ip", ip=ip,
                            mac=mac, ipv6=ipv6, hostname=f"ip-{source_id}", state="online"))
    _DB.commit()
    return f"FY:{source_id}"


def _vdc(cidr, org_node_id):
    """VDC 网段和它绑定的部门（组织节点）。"""
    _DB.add(NetworkSegment(segment_name=f"VDC-{cidr}", segment_type="VDC_SAFETY", cidr=cidr,
                           org_node_id=org_node_id, status="ACTIVE", source="VDC_MIGRATION", version=1))
    _DB.commit()


def _ledger(ip, mac=None, *, org_node_id=_DEPT, ipv6="", category_l1="VM", lifecycle="IN_USE", name=None):
    _SEQ[0] += 1
    asset = DepartmentAsset(
        asset_code=f"ZA-TEST-{_SEQ[0]:06d}", asset_name=name or f"台账-{ip}", ip=ip, mac=mac, ipv6=ipv6,
        org_node_id=org_node_id, category_l1=category_l1, lifecycle_status=lifecycle,
        review_status="APPROVED" if lifecycle == "IN_USE" else "PENDING", inbound_mode="BATCH_IMPORT",
        version=1,
    )
    _DB.add(asset)
    _DB.commit()
    return asset


def _rows(ip):
    return _DB.query(DepartmentAsset).filter(DepartmentAsset.ip == ip).order_by(DepartmentAsset.id).all()


def _synced(key):
    """回写一次比较结果后，按接口读取这条待认领池记录。"""
    sync_pool_inbound_status(_DB)
    _DB.commit()
    result = asset_v7.list_discovery_pool(
        keyword="", source=None, claim_status="all", risk=None, asset_type=None, online_status=None,
        page=1, page_size=100, db=_DB, current=ADMIN,
    )
    return next(item for item in result["items"] if item["discovery_key"] == key)


def _claim(key, user=CLAIMER):
    return asset_v7.claim_discovery(ClaimIn(discovery_key=key), db=_DB, current=user)


def _approve(order_no, user=APPROVER):
    return asset_v7.approve_inbound(order_no, OrderActionIn(), db=_DB, current=user)


def _order_of(key):
    mark = _DB.query(AssetDiscoveryMark).filter_by(discovery_key=key).one()
    return _DB.query(AssetLifecycleOrder).filter_by(asset_id=mark.ledger_asset_id).one()


# ---------- 比较规则 ----------

def test_vdc_dept_matches_ledger_by_dept_and_ip():
    # VDC 给出部门 1：只和同部门的记录比
    _vdc("10.0.0.0/24", _DEPT)
    _ledger("10.0.0.1", "AA:BB:CC:DD:EE:01", org_node_id=_DEPT)
    _ledger("10.0.0.1", "AA:BB:CC:DD:EE:01", org_node_id=_OTHER_DEPT)
    key = _host("QT", "qt-1", "10.0.0.1", "AA:BB:CC:DD:EE:01")
    item = _synced(key)
    assert item["match_kind"] == "DONE" and item["pool_status"] == "IN_STORAGE"
    assert item["vdc_org_node_id"] == _DEPT and item["vdc_org_name"] == "运维部"


def test_vdc_dept_is_not_matched_by_ledger_row_in_another_dept():
    # VDC 给出部门 1，总览里只有部门 2 的同 IP 同 MAC 记录：对不上，按新增处理
    _vdc("10.0.0.0/24", _DEPT)
    _ledger("10.0.0.1", "AA:BB:CC:DD:EE:01", org_node_id=_OTHER_DEPT)
    key = _host("QT", "qt-1", "10.0.0.1", "AA:BB:CC:DD:EE:01")
    item = _synced(key)
    assert item["match_kind"] == "NEW" and item["pool_status"] == "PENDING_CLAIM"


def test_without_vdc_dept_matches_by_ip_only():
    # VDC 查不到部门：只比 IP，总览记录在哪个部门都算对上
    _ledger("10.0.0.2", "AA:BB:CC:DD:EE:02", org_node_id=_OTHER_DEPT)
    key = _host("QT", "qt-2", "10.0.0.2", "AA:BB:CC:DD:EE:02")
    item = _synced(key)
    assert item["match_kind"] == "DONE" and item["vdc_org_node_id"] is None and item["vdc_org_name"] is None


def test_ip_matching_multiple_ledger_rows_is_treated_as_no_hit():
    # 只比 IP 时命中两条：不猜是哪一条，按未命中处理，继续待认领
    _ledger("10.0.0.3", "AA:BB:CC:DD:EE:31", org_node_id=_DEPT)
    _ledger("10.0.0.3", "AA:BB:CC:DD:EE:31", org_node_id=_OTHER_DEPT)
    key = _host("QT", "qt-3", "10.0.0.3", "AA:BB:CC:DD:EE:31")
    item = _synced(key)
    assert item["match_kind"] == "NEW" and item["pool_status"] == "PENDING_CLAIM"


def test_empty_mac_ledger_row_is_fill_mac_and_other_mac_row_is_other():
    _vdc("10.0.0.0/24", _DEPT)
    _ledger("10.0.0.4", None)
    _ledger("10.0.0.5", "AA:BB:CC:DD:EE:50")
    fill = _synced(_host("QT", "qt-4", "10.0.0.4", "AA:BB:CC:DD:EE:04"))
    other = _synced(_host("QT", "qt-5", "10.0.0.5", "AA:BB:CC:DD:EE:51"))
    assert fill["match_kind"] == "FILL_MAC" and fill["need_claim"] is True
    assert other["match_kind"] == "OTHER" and other["need_claim"] is True
    # 需要认领的记录都还在待认领清单里（「待补全MAC」这个状态名过渡使用）
    assert fill["pool_status"] == other["pool_status"] == "PENDING_CLAIM"


def test_same_mac_with_ipv6_needed_is_fill_ipv6_and_otherwise_done():
    _ledger("10.0.0.6", "AA:BB:CC:DD:EE:06", ipv6="")
    _ledger("10.0.0.7", "AA:BB:CC:DD:EE:07", ipv6="fe80::7")
    fill = _synced(_host("QT", "qt-6", "10.0.0.6", "AA:BB:CC:DD:EE:06", ipv6="fe80::6"))
    done = _synced(_host("QT", "qt-7", "10.0.0.7", "aa-bb-cc-dd-ee-07", ipv6="fe80::7"))
    assert fill["match_kind"] == "FILL_IPV6" and fill["need_claim"] is True
    assert done["match_kind"] == "DONE" and done["need_claim"] is False and done["pool_status"] == "IN_STORAGE"


def test_surface_ip_row_follows_the_same_rule():
    _vdc("10.0.0.0/24", _DEPT)
    _ledger("10.0.0.8", None)
    item = _synced(_surface("fy-8", "10.0.0.8", "AA:BB:CC:DD:EE:08"))
    assert item["match_kind"] == "FILL_MAC"


def test_terminal_follows_the_same_rule_as_host():
    _vdc("10.0.0.0/24", _DEPT)
    _ledger("10.0.0.9", "AA:BB:CC:DD:EE:09", category_l1="TERMINAL")
    key = _host("TQ", "tq-9", "10.0.0.9", "AA:BB:CC:DD:EE:09", asset_type="terminal")
    assert _synced(key)["match_kind"] == "DONE"


# ---------- 认领、审批、写入 ----------

def test_fill_mac_into_empty_mac_row_only_after_approval():
    # 导入时 MAC 空着；清洗表随后出现同一 IP 的一个真实 MAC
    _vdc("10.0.1.0/24", _DEPT)
    original = _ledger("10.0.1.1", None, name="人工填写的名称")
    key = _host("QT", "qt-11", "10.0.1.1", "AA:BB:CC:DD:EE:11", ipv6="fe80::11")
    _DB.expire_all()
    item = _synced(key)
    assert item["match_kind"] == "FILL_MAC" and item["pool_status"] == "PENDING_CLAIM"
    assert _rows("10.0.1.1") == [original] and original.mac is None

    result = _claim(key)
    _DB.expire_all()
    # 认领后进入入库确认，审批前总览没有被写入
    assert result["order_no"].startswith("RK-")
    order = _order_of(key)
    assert order.status == "PENDING"
    assert _synced(key)["pool_status"] == "IN_FLOW"
    original = _DB.query(DepartmentAsset).filter_by(id=original.id).one()
    assert original.mac is None and original.ipv6 == ""

    approved = _approve(order.order_no)
    _DB.expire_all()
    rows = _rows("10.0.1.1")
    # MAC 补进原来那条导入记录，不另起一行；清洗表有 IPv6 也补上；人工字段不变
    assert len(rows) == 1 and rows[0].id == original.id
    assert rows[0].mac == "AA:BB:CC:DD:EE:11" and rows[0].ipv6 == "fe80::11"
    assert rows[0].asset_name == "人工填写的名称" and rows[0].inbound_mode == "BATCH_IMPORT"
    assert approved["merged"] is True and approved["asset_code"] == rows[0].asset_code
    # 合并进原行的入库单连同占位记录一起删除
    assert _DB.query(AssetLifecycleOrder).filter_by(order_no=order.order_no).count() == 0
    assert _synced(key)["pool_status"] == "IN_STORAGE"


def test_same_mac_only_fills_empty_ipv6():
    _ledger("10.0.2.1", "AA:BB:CC:DD:EE:21", ipv6="")
    key = _host("QT", "qt-21", "10.0.2.1", "AA:BB:CC:DD:EE:21", ipv6="fe80::21")
    assert _synced(key)["match_kind"] == "FILL_IPV6"
    _claim(key)
    order = _order_of(key)
    _approve(order.order_no)
    _DB.expire_all()
    rows = _rows("10.0.2.1")
    assert len(rows) == 1
    assert rows[0].mac == "AA:BB:CC:DD:EE:21" and rows[0].ipv6 == "fe80::21"


def test_existing_ipv6_is_not_overwritten_when_mac_is_filled():
    # 补 MAC 时原行已经有 IPv6：保留原值，不用清洗表的覆盖
    _vdc("10.0.2.0/24", _DEPT)
    _ledger("10.0.2.2", None, ipv6="fe80::old")
    key = _host("QT", "qt-22", "10.0.2.2", "AA:BB:CC:DD:EE:22", ipv6="fe80::new")
    _claim(key)
    _approve(_order_of(key).order_no)
    _DB.expire_all()
    rows = _rows("10.0.2.2")
    assert len(rows) == 1 and rows[0].mac == "AA:BB:CC:DD:EE:22" and rows[0].ipv6 == "fe80::old"


def test_new_row_is_written_only_after_approval():
    _vdc("10.0.3.0/24", _DEPT)
    key = _host("QT", "qt-31", "10.0.3.1", "AA:BB:CC:DD:EE:31", ipv6="fe80::31")
    assert _synced(key)["match_kind"] == "NEW"
    _claim(key)
    order = _order_of(key)
    # 认领后只有一条待审批的占位记录，总览（已入库）里还没有这个 IP
    pending = _rows("10.0.3.1")
    assert len(pending) == 1 and pending[0].lifecycle_status == "PENDING_INBOUND"
    _approve(order.order_no)
    _DB.expire_all()
    rows = _rows("10.0.3.1")
    # 新写一行：IP、MAC、IPv6，匹配用到了部门就写入该部门
    assert len(rows) == 1 and rows[0].id == pending[0].id and rows[0].lifecycle_status == "IN_USE"
    assert (rows[0].mac, rows[0].ipv6, rows[0].org_node_id) == ("AA:BB:CC:DD:EE:31", "fe80::31", _DEPT)
    assert _synced(key)["pool_status"] == "IN_STORAGE"


def test_new_row_without_vdc_dept_has_no_department():
    key = _host("QT", "qt-32", "10.0.3.2", "AA:BB:CC:DD:EE:32")
    _claim(key)
    _approve(_order_of(key).order_no)
    _DB.expire_all()
    rows = _rows("10.0.3.2")
    assert len(rows) == 1 and rows[0].org_node_id is None and rows[0].ipv6 == ""


def test_other_mac_is_written_as_a_new_row():
    _vdc("10.0.4.0/24", _DEPT)
    original = _ledger("10.0.4.1", "AA:BB:CC:DD:EE:41")
    key = _host("JT", "jt-41", "10.0.4.1", "AA:BB:CC:DD:EE:42")
    assert _synced(key)["match_kind"] == "OTHER"
    _claim(key)
    _approve(_order_of(key).order_no)
    _DB.expire_all()
    rows = _rows("10.0.4.1")
    assert [row.mac for row in rows] == ["AA:BB:CC:DD:EE:41", "AA:BB:CC:DD:EE:42"]
    assert rows[0].id == original.id and rows[1].org_node_id == _DEPT


def test_multi_mac_first_fills_original_then_adds_row():
    # 同一 IP 两个真实 MAC，总览先有一条 MAC 空着的导入记录
    _vdc("10.0.5.0/24", _DEPT)
    original = _ledger("10.0.5.1", None)
    key_a = _host("QT", "qt-a", "10.0.5.1", "AA:BB:CC:DD:EE:A1")
    key_b = _host("JT", "jt-b", "10.0.5.1", "AA:BB:CC:DD:EE:B1")
    assert _synced(key_a)["match_kind"] == "MULTI_MAC"
    assert _synced(key_b)["match_kind"] == "MULTI_MAC"

    _claim(key_a)
    order_a = _order_of(key_a)
    _approve(order_a.order_no)
    _DB.expire_all()
    rows = _rows("10.0.5.1")
    # 先审批通过的补进原来那条空 MAC 记录
    assert len(rows) == 1 and rows[0].id == original.id and rows[0].mac == "AA:BB:CC:DD:EE:A1"

    _claim(key_b)
    _approve(_order_of(key_b).order_no)
    _DB.expire_all()
    rows = _rows("10.0.5.1")
    # 后面审批通过的其他 MAC：总览再增一行，没有留下空 MAC 的旧行
    assert [(row.id, row.mac) for row in rows] == [
        (original.id, "AA:BB:CC:DD:EE:A1"), (rows[1].id, "AA:BB:CC:DD:EE:B1"),
    ]
    assert all(row.mac for row in rows)
    assert _synced(key_a)["pool_status"] == _synced(key_b)["pool_status"] == "IN_STORAGE"


def test_second_mac_approved_while_original_still_empty_fills_original():
    # 两条不同 MAC 的认领，后审批的那条先到：补进原行的是它，先到的那条另起一行
    _vdc("10.0.6.0/24", _DEPT)
    original = _ledger("10.0.6.1", None)
    key_a = _host("QT", "qt-a", "10.0.6.1", "AA:BB:CC:DD:EE:A2")
    key_b = _host("JT", "jt-b", "10.0.6.1", "AA:BB:CC:DD:EE:B2")
    _claim(key_a)
    order_a = _order_of(key_a)
    _claim(key_b)
    _approve(_order_of(key_b).order_no)
    _approve(order_a.order_no)
    _DB.expire_all()
    rows = _rows("10.0.6.1")
    assert len(rows) == 2
    assert [(row.id, row.mac) for row in rows] == sorted(
        [(original.id, "AA:BB:CC:DD:EE:B2"), (rows[1].id, "AA:BB:CC:DD:EE:A2")]
    )


def test_rejection_does_not_write_ledger():
    _vdc("10.0.7.0/24", _DEPT)
    original = _ledger("10.0.7.1", None)
    key = _host("QT", "qt-71", "10.0.7.1", "AA:BB:CC:DD:EE:71")
    _claim(key)
    order = _order_of(key)
    asset_v7.reject_inbound(order.order_no, OrderActionIn(reason="归属单位填错了"), db=_DB, current=APPROVER)
    _DB.expire_all()
    original = _DB.query(DepartmentAsset).filter_by(id=original.id).one()
    # 被退回的占位记录还在审批里，总览里已入库的记录没有被写入
    assert original.mac is None
    assert [row for row in _rows("10.0.7.1") if row.lifecycle_status == "IN_USE"] == [original]
    assert _synced(key)["pool_status"] == "IN_FLOW"

    # 原提交人重新提交，审批通过后才写入
    asset_v7.resubmit_inbound(order.order_no, OrderActionIn(), db=_DB, current=CLAIMER)
    _approve(order.order_no)
    _DB.expire_all()
    assert len(_rows("10.0.7.1")) == 1 and _rows("10.0.7.1")[0].mac == "AA:BB:CC:DD:EE:71"


def test_already_aligned_record_cannot_be_claimed():
    _ledger("10.0.8.1", "AA:BB:CC:DD:EE:81")
    key = _host("QT", "qt-81", "10.0.8.1", "AA:BB:CC:DD:EE:81")
    assert _synced(key)["need_claim"] is False
    with pytest.raises(HTTPException) as exc:
        _claim(key)
    assert exc.value.status_code == 409


def test_record_cannot_be_claimed_twice():
    key = _host("QT", "qt-91", "10.0.9.1", "AA:BB:CC:DD:EE:91")
    _claim(key)
    with pytest.raises(HTTPException) as exc:
        _claim(key)
    assert exc.value.status_code == 409
    assert _DB.query(AssetLifecycleOrder).count() == 1


def test_submitter_cannot_approve_own_inbound():
    key = _host("QT", "qt-92", "10.0.9.2", "AA:BB:CC:DD:EE:92")
    _claim(key)
    with pytest.raises(HTTPException) as exc:
        _approve(_order_of(key).order_no, user=CLAIMER)
    assert exc.value.status_code == 409
    # 提交人审批被拒绝后，占位记录还在待入库，没有写进总览
    assert [row.lifecycle_status for row in _rows("10.0.9.2")] == ["PENDING_INBOUND"]


def test_claim_requires_record_in_cleaned_tables():
    with pytest.raises(HTTPException) as exc:
        _claim("QT:not-exist")
    assert exc.value.status_code == 404


def test_manual_entry_approval_does_not_fill_mac():
    # 手工录入（不是认领来的）入库单审批通过：清洗表里有同一 IP 的 MAC 也不自动补
    _host("QT", "qt-93", "10.0.9.3", "AA:BB:CC:DD:EE:93")
    asset_v7.create_asset(
        AssetIn(asset_name="手工录入的资产", ip="10.0.9.3", org_node_id=_DEPT, category_l1="VM"),
        db=_DB, current=CLAIMER,
    )
    order = _DB.query(AssetLifecycleOrder).one()
    _approve(order.order_no)
    _DB.expire_all()
    rows = _rows("10.0.9.3")
    assert len(rows) == 1 and rows[0].lifecycle_status == "IN_USE" and rows[0].mac is None


def test_registration_form_with_claim_key_is_approved_by_the_same_rule():
    # 带着发现键去登记页提交入库单：审批通过后按同一套规则写入
    key = _host("QT", "qt-94", "10.0.9.4", "AA:BB:CC:DD:EE:94", ipv6="fe80::94")
    asset_v7.create_asset(
        AssetIn(asset_name="登记的资产", ip="10.0.9.4", org_node_id=_OTHER_DEPT, category_l1="VM",
                mac="AA:BB:CC:DD:EE:94", claim_key=key),
        db=_DB, current=CLAIMER,
    )
    order = _DB.query(AssetLifecycleOrder).one()
    assert _rows("10.0.9.4")[0].lifecycle_status == "PENDING_INBOUND"
    _approve(order.order_no)
    _DB.expire_all()
    rows = _rows("10.0.9.4")
    assert len(rows) == 1 and rows[0].lifecycle_status == "IN_USE"
    assert (rows[0].mac, rows[0].ipv6, rows[0].org_node_id) == ("AA:BB:CC:DD:EE:94", "fe80::94", _OTHER_DEPT)
    assert _DB.query(AssetDiscoveryMark).filter_by(discovery_key=key).one().ledger_asset_id == rows[0].id
def _synced_status(claim_status):
    """按接口读取指定筛选下的待认领清单（只读回写结果）。"""
    return asset_v7.list_discovery_pool(
        keyword="", source=None, claim_status=claim_status, risk=None, asset_type=None, online_status=None,
        page=1, page_size=100, db=_DB, current=ADMIN,
    )["items"]

def test_rejected_claim_is_still_in_flow_until_approved():
    # 已退回、还没有重新提交走完：流转中；审批通过后才算入库
    _ledger("10.0.0.12", mac=None)
    key = _host("QT", "qt-12", "10.0.0.12", "AA:BB:CC:DD:EE:12")
    sync_pool_inbound_status(_DB)
    _DB.commit()
    admin = User(id=1, username="admin", password_hash="x", role="admin", is_active=True, data_scope_all=True)
    other = User(id=2, username="other", password_hash="x", role="admin", is_active=True, data_scope_all=True)
    from app.api.v1.asset_v7 import ClaimIn, OrderActionIn
    order_no = asset_v7.claim_discovery(ClaimIn(discovery_key=key), db=_DB, current=admin)["order_no"]
    assert _synced_status("claimed")[0]["discovery_key"] == key
    asset_v7.reject_inbound(order_no, OrderActionIn(reason="归属单位填错了"), db=_DB, current=other)
    _DB.commit()
    assert _synced_status("claimed")[0]["discovery_key"] == key
    assert _DB.query(DepartmentAsset).filter(DepartmentAsset.lifecycle_status == "IN_USE").one().mac is None
    asset_v7.resubmit_inbound(order_no, OrderActionIn(), db=_DB, current=admin)
    _DB.commit()
    assert _synced_status("claimed")[0]["discovery_key"] == key
    _approve(order_no, user=other)
    _DB.commit()
    assert _synced_status("claimed") == []
    assert _synced_status("registered")[0]["discovery_key"] == key


def test_registration_rejects_done_or_mismatched_claim_key():
    done = _host("QT", "qt-95", "10.0.9.5", "AA:BB:CC:DD:EE:95")
    _ledger("10.0.9.5", "AA:BB:CC:DD:EE:95")
    sync_pool_inbound_status(_DB)
    _DB.commit()
    with pytest.raises(HTTPException) as done_exc:
        asset_v7.create_asset(
            AssetIn(asset_name="已对齐还登记", ip="10.0.9.5", org_node_id=_DEPT, category_l1="VM",
                    mac="AA:BB:CC:DD:EE:95", claim_key=done),
            db=_DB, current=CLAIMER,
        )
    assert done_exc.value.status_code == 409

    key = _host("QT", "qt-96", "10.0.9.6", "AA:BB:CC:DD:EE:96")
    with pytest.raises(HTTPException) as ip_exc:
        asset_v7.create_asset(
            AssetIn(asset_name="IP不一致", ip="10.0.9.7", org_node_id=_DEPT, category_l1="VM",
                    mac="AA:BB:CC:DD:EE:96", claim_key=key),
            db=_DB, current=CLAIMER,
        )
    assert ip_exc.value.status_code == 422


def test_inbound_auto_link_uses_ip_and_mac_for_host_and_surface():
    key = _host("QT", "qt-97", "10.0.9.7", "AA:BB:CC:DD:EE:97")
    _host("JT", "jt-97", "10.0.9.7", "AA:BB:CC:DD:EE:97")
    _host("TQ", "tq-97", "10.0.9.7", "AA:BB:CC:DD:EE:98", asset_type="terminal")
    _surface("fy-97", "10.0.9.7", "AA:BB:CC:DD:EE:97")
    asset_v7.claim_discovery(ClaimIn(discovery_key=key), db=_DB, current=CLAIMER)
    _approve(_order_of(key).order_no)
    _DB.expire_all()
    asset = _rows("10.0.9.7")[0]
    linked = {
        row.discovery_key
        for row in _DB.query(AssetDiscoveryLink).filter_by(asset_id=asset.id, is_active=True)
    }
    assert "QT:qt-97" in linked
    assert "JT:jt-97" in linked
    assert "FY:fy-97" in linked
    assert "TQ:tq-97" not in linked


def test_mac_select_saves_mac_even_when_pool_sync_fails(monkeypatch):
    """选 MAC 时回写失败只记警告：MAC 仍然保存成功，接口不报错。"""
    asset = _ledger("10.0.9.31", mac=None)
    _host("QT", "qt-931", "10.0.9.31", "AA:BB:CC:DD:EE:31")

    def _boom(*args, **kwargs):
        raise RuntimeError("模拟回写失败")

    monkeypatch.setattr(asset_pool_status, "sync_pool_inbound_status_for_ips", _boom)

    result = asset_v7.ledger_select_mac(
        asset.asset_code,
        asset_v7.MacSelectIn(mac="AA:BB:CC:DD:EE:31", reason="人工确认"),
        db=_DB,
        current=ADMIN,
    )

    assert result["mac"] == "AA:BB:CC:DD:EE:31"
    assert result["pool_status_error"]
    _DB.expire_all()
    saved = _DB.query(DepartmentAsset).filter(DepartmentAsset.id == asset.id).one()
    assert saved.mac == "AA:BB:CC:DD:EE:31"


def test_claim_saves_config_before_inbound_review():
    # 认领人先填归属单位、负责人姓名、类型和备注，提交后才进入入库确认
    key = _host("QT", "qt-claim-cfg", "10.0.8.8", "AA:BB:CC:DD:EE:88")
    result = asset_v7.claim_discovery(
        ClaimIn(
            discovery_key=key,
            org_node_id=_DEPT,
            asset_name="机房交换机",
            owner="张三",
            category_l1="NETWORK",
            category_l2="交换机",
            remark="机房交换机",
        ),
        db=_DB,
        current=CLAIMER,
    )
    asset = _DB.query(DepartmentAsset).filter_by(asset_code=result["asset_code"]).one()
    assert asset.lifecycle_status == "PENDING_INBOUND"
    assert asset.org_node_id == _DEPT
    assert asset.asset_name == "机房交换机"
    assert asset.category_l1 == "NETWORK"
    assert asset.category_l2 == "交换机"
    assert asset.app_ops_owner == "张三"
    assert asset.remark == "机房交换机"
    assert _DB.query(AssetLifecycleOrder).filter_by(order_no=result["order_no"]).one().status == "PENDING"


def test_claim_rejects_short_asset_name_and_falls_back_when_name_missing():
    # 总览要求资产名称 2–64 个字符。认领人填了过短名称要拦住；没填时，清洗名称不足 2 个字就改用 IP
    key = _host("QT", "qt-claim-name", "10.0.8.11", "AA:BB:CC:DD:EE:8B")
    with pytest.raises(HTTPException) as exc:
        asset_v7.claim_discovery(
            ClaimIn(discovery_key=key, org_node_id=_DEPT, asset_name="a", category_l1="VM"),
            db=_DB,
            current=CLAIMER,
        )
    assert exc.value.status_code == 422
    _DB.add(StdAssetHost(
        source_code="QT", source_id="qt-claim-short", device_id=1, host_key="qt-claim-short",
        ip="10.0.8.12", mac="AA:BB:CC:DD:EE:8C", ipv6="", asset_name="智", status="online", asset_type="server",
    ))
    _DB.commit()
    result = asset_v7.claim_discovery(ClaimIn(discovery_key="QT:qt-claim-short"), db=_DB, current=CLAIMER)
    asset = _DB.query(DepartmentAsset).filter_by(asset_code=result["asset_code"]).one()
    assert asset.asset_name == "10.0.8.12"


def test_claim_requires_owner_when_config_is_submitted():
    key = _host("QT", "qt-claim-owner", "10.0.8.13", "AA:BB:CC:DD:EE:8D")
    with pytest.raises(HTTPException) as exc:
        asset_v7.claim_discovery(
            ClaimIn(discovery_key=key, org_node_id=_DEPT, asset_name="机房交换机", category_l1="NETWORK", category_l2="交换机"),
            db=_DB,
            current=CLAIMER,
        )
    assert exc.value.status_code == 422
    assert "责任负责人" in str(exc.value.detail)


def test_claim_cannot_change_vdc_department():
    # 网段已经给出部门时，认领不能改成别的单位，否则审批后对不上部门 + IP
    _vdc("10.0.8.0/24", _DEPT)
    key = _host("QT", "qt-claim-vdc", "10.0.8.10", "AA:BB:CC:DD:EE:8A")
    with pytest.raises(HTTPException) as exc:
        asset_v7.claim_discovery(
            ClaimIn(discovery_key=key, org_node_id=_OTHER_DEPT, owner="张三", category_l1="NETWORK", category_l2="交换机"),
            db=_DB,
            current=CLAIMER,
        )
    assert exc.value.status_code == 422
    result = asset_v7.claim_discovery(
        ClaimIn(discovery_key=key, org_node_id=_DEPT, owner="张三", category_l1="NETWORK", category_l2="交换机"),
        db=_DB,
        current=CLAIMER,
    )
    asset = _DB.query(DepartmentAsset).filter_by(asset_code=result["asset_code"]).one()
    assert asset.org_node_id == _DEPT


def test_claim_preview_returns_overview_row_when_mac_will_be_filled():
    _vdc("10.0.0.0/24", _DEPT)
    asset = _ledger("10.0.0.4", None, name="总览空MAC")
    key = _host("QT", "qt-preview-fill", "10.0.0.4", "AA:BB:CC:DD:EE:04", ipv6="fe80::4")
    preview = asset_v7.preview_claim_overview(discovery_key=key, db=_DB, current=CLAIMER)
    assert preview["in_overview"] is True
    assert preview["match_kind"] == "FILL_MAC"
    assert preview["message"] == ""
    assert len(preview["overview"]) == 1
    assert preview["overview"][0]["asset_code"] == asset.asset_code
    assert preview["overview"][0]["asset_name"] == "总览空MAC"
    assert preview["overview"][0]["mac"] == ""
    assert preview["overview"][0]["ip"] == "10.0.0.4"


def test_claim_preview_says_asset_is_not_in_overview():
    key = _host("QT", "qt-preview-new", "10.0.9.9", "AA:BB:CC:DD:EE:99")
    preview = asset_v7.preview_claim_overview(discovery_key=key, db=_DB, current=CLAIMER)
    assert preview["in_overview"] is False
    assert preview["overview"] == []
    assert preview["message"] == "该资产不在资产总览里头"
    assert preview["match_kind"] == "NEW"


