"""未入库记录走认领和现有审批，通过后写入台账的测试。

覆盖：认领后出现在入库审批里（状态是已认领，不是已入库）；审批通过后已入库并回写认领池；
非终端按 IP、终端按 IP+MAC 不能审批出第二条未退库记录；提交人不能审批自己提交的入库；
审批通过后按导入补 MAC 的同一套规则补 MAC，多 MAC 冲突不自动挑；资产名称以人工值为准；
自动关联改用与认领池相同的匹配规则。
"""
import sys
from pathlib import Path

import pytest
from sqlalchemy import JSON, Integer, create_engine, event, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api.v1 import asset_v7
from app.api.v1.asset_v7 import ClaimIn, AssetIn, OrderActionIn, normalize_ledger_mac
from app.core.asset_mac import select_ledger_mac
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
)
from app.models.audit_log import AuditLog
from app.models.department_asset import DepartmentAsset
from app.models.org_node import OrgNode, UserOrgGrant
from app.models.role import Role
from app.models.std_asset import StdAssetHost, StdAssetSurface
from app.models.user import User
from fastapi import HTTPException

_TABLES = [
    User.__table__, Role.__table__, UserOrgGrant.__table__,
    StdAssetHost.__table__, StdAssetSurface.__table__, DepartmentAsset.__table__,
    AssetDiscoveryMark.__table__, AssetDiscoveryLink.__table__, AssetLifecycleOrder.__table__,
    AssetFieldChange.__table__, AssetSystemRel.__table__, AssetTagDict.__table__, AssetTagRel.__table__,
    AssetSourceSyncState.__table__, OrgNode.__table__, AuditLog.__table__, AssetApiEndpoint.__table__,
]
_DB = None


@pytest.fixture(autouse=True)
def db():
    global _DB
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)

    @event.listens_for(engine, "connect")
    def _register_pg_functions(dbapi_connection, _record):
        dbapi_connection.create_function("concat", -1, lambda *parts: "".join(str(p) for p in parts if p is not None))
        dbapi_connection.create_function("btrim", 1, lambda value: value.strip() if isinstance(value, str) else value)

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
        for name in ("ux_asset_ip_nonterminal", "ux_asset_terminal_ip_mac", "ux_asset_terminal_ip_nomac"):
            conn.execute(text(f"DROP INDEX {name}"))
    session = sessionmaker(bind=engine, autoflush=False, autocommit=False)()
    session.add(OrgNode(name="运维部", status="active"))
    session.commit()
    _DB = session
    yield session
    _DB = None
    session.close()
    engine.dispose()
    for column, original_type in swapped:
        column.type = original_type


# 提交人和审批人是两个不同的账号，都有数据范围内的写权限
APPLICANT = User(id=1, username="applicant", password_hash="x", role="admin", is_active=True, data_scope_all=True)
APPROVER = User(id=2, username="approver", password_hash="x", role="admin", is_active=True, data_scope_all=True)


def _host(source, source_id, ip, mac, asset_type="server"):
    _DB.add(StdAssetHost(source_code=source, source_id=source_id, device_id=1, host_key=source_id, ip=ip, mac=mac,
                         status="online", asset_type=asset_type))
    _DB.commit()
    return f"{source}:{source_id}"


def _pool_status(key):
    result = asset_v7.list_discovery_pool(
        keyword="", source=None, claim_status="all", risk=None, asset_type=None, online_status=None,
        page=1, page_size=100, db=_DB, current=APPROVER,
    )
    return next(item for item in result["items"] if item["discovery_key"] == key)


def _claim(key):
    asset_v7.claim_discovery(ClaimIn(discovery_key=key), db=_DB, current=APPLICANT)


def _register(key, ip, category, mac=None, name="人工登记的资产名称"):
    """登记资产：生成待入库资产和入库审批单。返回 (资产, 入库单号)。"""
    body = AssetIn(asset_name=name, ip=ip, org_node_id=_DB.query(OrgNode).first().id, category_l1=category,
                   mac=mac, claim_key=key)
    asset_v7.create_asset(body, db=_DB, current=APPLICANT)
    asset = _DB.query(DepartmentAsset).filter(
        DepartmentAsset.ip == ip, DepartmentAsset.mac == normalize_ledger_mac(mac)
    ).one()
    order = _DB.query(AssetLifecycleOrder).filter(AssetLifecycleOrder.asset_id == asset.id).one()
    return asset, order.order_no


def _approve(order_no, user=APPROVER):
    return asset_v7.approve_inbound(order_no, OrderActionIn(), db=_DB, current=user)


# ---------- 非终端 ----------

def test_non_terminal_claim_then_approval_fills_ledger_and_pool(db):
    key = _host("QT", "qt-1", "10.0.0.1", "AA:BB:CC:DD:EE:01")
    assert _pool_status(key)["pool_status"] == "UNCLAIMED"

    _claim(key)
    assert _pool_status(key)["pool_status"] == "CLAIMED"
    asset, order_no = _register(key, "10.0.0.1", "NETWORK")
    # 认领后出现在入库审批里；此时还没入库，认领池不显示已入库
    assert asset.lifecycle_status == "PENDING_INBOUND" and asset.inbound_mode == "CLAIM"
    assert _DB.query(AssetLifecycleOrder).filter_by(order_no=order_no).one().status == "PENDING"
    assert _pool_status(key)["pool_status"] == "CLAIMED"

    result = _approve(order_no)

    assert _DB.query(DepartmentAsset).filter_by(id=asset.id).one().lifecycle_status == "IN_USE"
    item = _pool_status(key)
    assert item["pool_status"] == "REGISTERED" and item["ledger_asset_code"] == asset.asset_code
    assert result["asset_code"] == asset.asset_code
    # 认领登记和自动关联都记下了发现键与台账的对应关系
    assert _DB.query(AssetDiscoveryMark).filter_by(discovery_key=key).one().ledger_asset_id == asset.id
    assert _DB.query(AssetDiscoveryLink).filter_by(discovery_key=key, is_active=True).count() >= 1


def test_non_terminal_second_asset_with_same_ip_cannot_be_registered(db):
    key = _host("QT", "qt-1", "10.0.0.1", "AA:BB:CC:DD:EE:01")
    _, order_no = _register(key, "10.0.0.1", "NETWORK")
    _approve(order_no)
    other = _host("JT", "jt-1", "10.0.0.1", "AA:BB:CC:DD:EE:02")
    _claim(other)
    with pytest.raises(HTTPException) as exc:
        _register(other, "10.0.0.1", "SECURITY")
    assert exc.value.status_code == 409
    assert _DB.query(DepartmentAsset).count() == 1


def test_submitter_cannot_approve_own_inbound(db):
    key = _host("QT", "qt-1", "10.0.0.1", "AA:BB:CC:DD:EE:01")
    _, order_no = _register(key, "10.0.0.1", "NETWORK")
    with pytest.raises(HTTPException) as exc:
        _approve(order_no, user=APPLICANT)
    assert exc.value.status_code == 409
    assert _DB.query(DepartmentAsset).one().lifecycle_status == "PENDING_INBOUND"


def test_rejected_claim_can_be_resubmitted_and_approved(db):
    """退回后发现记录不再卡住：同一张入库单重开为待确认，确认后显示已入库。"""
    key = _host("QT", "qt-again", "10.0.0.5", "AA:BB:CC:DD:EE:05")
    _claim(key)
    asset, order_no = _register(key, "10.0.0.5", "NETWORK")
    asset_v7.reject_inbound(order_no, OrderActionIn(reason="归属单位填错了"), db=_DB, current=APPROVER)
    assert asset.review_status == "REJECTED"
    rejected_row = _pool_status(key)
    assert rejected_row["pool_status"] == "CLAIMED" and rejected_row["claim_status_label"] == "已退回"
    assert rejected_row["ledger_review_status"] == "REJECTED" and rejected_row["ledger_asset_code"] == asset.asset_code

    # 已退回的旧单不能再批
    with pytest.raises(HTTPException) as exc:
        _approve(order_no)
    assert exc.value.status_code == 409

    # 别人不能替提交人重新提交
    with pytest.raises(HTTPException) as exc:
        asset_v7.resubmit_inbound(order_no, OrderActionIn(), db=_DB, current=APPROVER)
    assert exc.value.status_code == 403

    result = asset_v7.resubmit_inbound(order_no, OrderActionIn(), db=_DB, current=APPLICANT)

    _DB.expire_all()
    assert result["order_no"] == order_no and result["resubmit_count"] == 1
    # 每条资产只有一张入库单：重开的是原单，不另开新单；提交人仍是原来那位
    reopened = _DB.query(AssetLifecycleOrder).filter(AssetLifecycleOrder.asset_id == asset.id).one()
    assert reopened.order_no == order_no and reopened.status == "PENDING"
    assert reopened.applicant_id == APPLICANT.id and reopened.review_comment is None
    assert _DB.query(DepartmentAsset).filter(DepartmentAsset.id == asset.id).one().review_status == "PENDING"
    assert _pool_status(key)["pool_status"] == "CLAIMED"

    # 重开后的单不能再当作已退回的单提交一次
    with pytest.raises(HTTPException) as exc:
        asset_v7.resubmit_inbound(order_no, OrderActionIn(), db=_DB, current=APPLICANT)
    assert exc.value.status_code == 409

    # 重开后提交人没变：提交人仍然不能确认本人提交的入库
    with pytest.raises(HTTPException) as exc:
        _approve(order_no, user=APPLICANT)
    assert exc.value.status_code == 409

    _approve(order_no)
    assert _pool_status(key)["pool_status"] == "REGISTERED"


def test_pending_order_cannot_be_resubmitted(db):
    key = _host("QT", "qt-pending", "10.0.0.6", "AA:BB:CC:DD:EE:06")
    _, order_no = _register(key, "10.0.0.6", "NETWORK")
    with pytest.raises(HTTPException) as exc:
        asset_v7.resubmit_inbound(order_no, OrderActionIn(), db=_DB, current=APPLICANT)
    assert exc.value.status_code == 409


# ---------- 终端 ----------

def test_terminal_matches_by_ip_and_mac(db):
    key = _host("TQ", "tq-1", "10.0.0.2", "AA:BB:CC:DD:EE:01", asset_type="terminal")
    same_ip_other_mac = _host("TQ", "tq-2", "10.0.0.2", "AA:BB:CC:DD:EE:02", asset_type="terminal")
    server_same_ip = _host("QT", "qt-2", "10.0.0.2", "AA:BB:CC:DD:EE:01")
    _claim(key)
    asset, order_no = _register(key, "10.0.0.2", "TERMINAL", mac="aa-bb-cc-dd-ee-01", name="终端-人工命名")
    _approve(order_no)

    assert _pool_status(key)["pool_status"] == "REGISTERED"
    assert _pool_status(same_ip_other_mac)["pool_status"] == "UNCLAIMED"
    assert _pool_status(server_same_ip)["pool_status"] == "UNCLAIMED"
    # 资产名称是人工登记的值
    assert _DB.query(DepartmentAsset).filter_by(id=asset.id).one().asset_name == "终端-人工命名"
    # 自动关联只关联同一 IP+MAC 的终端记录
    linked = {link.discovery_key for link in _DB.query(AssetDiscoveryLink).filter_by(asset_id=asset.id, is_active=True)}
    assert key in linked and same_ip_other_mac not in linked and server_same_ip not in linked
    # 同一终端 IP+MAC 不能再登记第二条
    dup = _host("TQ", "tq-3", "10.0.0.2", "AA:BB:CC:DD:EE:01", asset_type="terminal")
    _claim(dup)
    with pytest.raises(HTTPException) as exc:
        _register(dup, "10.0.0.2", "TERMINAL", mac="AA:BB:CC:DD:EE:01")
    assert exc.value.status_code == 409
    assert _DB.query(DepartmentAsset).count() == 1
    # 同一 IP 不同 MAC 可以再登记
    other = _host("TQ", "tq-4", "10.0.0.2", "AA:BB:CC:DD:EE:03", asset_type="terminal")
    _claim(other)
    _register(other, "10.0.0.2", "TERMINAL", mac="AA:BB:CC:DD:EE:03")
    assert _DB.query(DepartmentAsset).count() == 2


def test_terminal_registered_without_mac_becomes_pending_until_selected(db):
    key = _host("TQ", "tq-1", "10.0.0.3", "AA:BB:CC:DD:EE:31", asset_type="terminal")
    _host("TQ", "tq-2", "10.0.0.3", "AA:BB:CC:DD:EE:32", asset_type="terminal")
    _claim(key)
    _, order_no = _register(key, "10.0.0.3", "TERMINAL")
    _approve(order_no)
    # 这个 IP 有两个 MAC，不能自动挑：记录对应到待补全记录，选定后才算已入库
    assert _pool_status(key)["pool_status"] == "MAC_PENDING"
    assert _pool_status("TQ:tq-2")["pool_status"] == "MAC_PENDING"
    asset = _DB.query(DepartmentAsset).one()
    select_ledger_mac(_DB, asset, "AA:BB:CC:DD:EE:31")
    sync_pool_inbound_status(_DB)
    _DB.commit()
    assert _pool_status(key)["pool_status"] == "REGISTERED"
    assert _pool_status("TQ:tq-2")["pool_status"] == "UNCLAIMED"


# ---------- 审批通过后补 MAC ----------

def test_approval_fills_mac_when_ip_has_single_mac(db):
    key = _host("QT", "qt-1", "10.0.0.4", "AA:BB:CC:DD:EE:41")
    _claim(key)
    asset, order_no = _register(key, "10.0.0.4", "NETWORK")
    assert asset.mac is None
    result = _approve(order_no)
    assert result["mac"] == "AA:BB:CC:DD:EE:41" and result["mac_backfill"]["auto_filled"] == 1
    assert _DB.query(DepartmentAsset).filter_by(id=asset.id).one().mac == "AA:BB:CC:DD:EE:41"


def test_approval_does_not_pick_mac_when_conflicting(db):
    _host("QT", "qt-a", "10.0.0.5", "AA:BB:CC:DD:EE:51")
    _host("QT", "qt-b", "10.0.0.5", "AA:BB:CC:DD:EE:52")
    _claim("QT:qt-a")
    _, order_no = _register("QT:qt-a", "10.0.0.5", "NETWORK")
    result = _approve(order_no)
    assert result["mac"] is None and result["mac_backfill"]["pending_select"] == 1
    assert _DB.query(DepartmentAsset).one().extra_fields["mac_status"] == "PENDING_SELECT"


# ---------- 认领与回写 ----------

def test_claim_requires_record_in_cleaned_tables(db):
    with pytest.raises(HTTPException) as exc:
        _claim("QT:not-exist")
    assert exc.value.status_code == 404
    with pytest.raises(HTTPException) as exc:
        _claim("GC:cloud-host-1")
    assert exc.value.status_code == 404


def test_sync_keeps_link_to_pending_asset_and_does_not_auto_match_it(db):
    key = _host("QT", "qt-1", "10.0.0.6", "AA:BB:CC:DD:EE:61")
    other = _host("JT", "jt-1", "10.0.0.6", "AA:BB:CC:DD:EE:62")
    _claim(key)
    _register(key, "10.0.0.6", "NETWORK")
    sync_pool_inbound_status(_DB)
    _DB.commit()
    # 认领登记建立的对应对应到审批中的记录，保留；其他来源的记录不会因为台账里有待审批记录而显示已入库
    assert _pool_status(key)["pool_status"] == "CLAIMED"
    assert _pool_status(other)["pool_status"] == "UNCLAIMED"
