"""第 8 步：MAC 待选定，以及缺 MAC 后来补上的测试。

覆盖文档第 8 步三条验收：
1. 多 MAC 记录能列出候选，选定后总览 MAC 变成所选值（并记下依据的来源编号）。
2. 人为选定后再次同步，只要原来源还在，MAC 跟着这条来源更新；来源没了或又冲突标待重选。
3. 先缺 MAC、后有 MAC 的清洗记录，会进入认领池。

外加：IP 后来只剩一个 MAC 按新值更新、导入人填的 MAC 不动、终端选定 IP+MAC 已存在拒绝。
"""
import sys
from pathlib import Path

import pytest
from sqlalchemy import JSON, Integer, create_engine, event, select, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api.v1 import asset_v7
from app.core.asset_mac import (
    MacConflict,
    backfill_ledger_mac,
    mac_candidates,
    refresh_ledger_mac,
    select_ledger_mac,
)
from app.database import Base
from app.models.department_asset import DepartmentAsset
from app.models.std_asset import StdAssetHost, StdAssetSurface

_TABLES = [StdAssetHost.__table__, StdAssetSurface.__table__, DepartmentAsset.__table__]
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
    _DB = session
    try:
        yield session
    finally:
        _DB = None
        session.close()
        engine.dispose()
        for column, original_type in swapped:
            column.type = original_type


_SEQ = [0]


def _host(ip, mac, source="QT", source_id=None, status="offline", asset_type="server"):
    _DB.add(StdAssetHost(
        source_code=source, source_id=source_id or f"{source}-{_SEQ[0]}", device_id=1,
        host_key=f"{ip}-{mac}", asset_name=f"机器-{source_id or _SEQ[0]}", ip=ip, mac=mac,
        status=status, asset_type=asset_type,
    ))
    _DB.commit()


def _asset(ip, category_l1="NETWORK", mac=None):
    _SEQ[0] += 1
    asset = DepartmentAsset(
        asset_code=f"ZA-SYNC-{_SEQ[0]:06d}", asset_name=f"资产-{ip}", ip=ip, mac=mac,
        category_l1=category_l1, lifecycle_status="IN_USE", review_status="APPROVED",
        inbound_mode="BATCH_IMPORT", version=1,
    )
    _DB.add(asset)
    _DB.commit()
    return asset


def _pool_keys():
    """认领池里当前的发现键集合（实时读清洗表）。"""
    pool = asset_v7._discovery_pool_subquery()
    rows = _DB.execute(select(pool.c.source_code, pool.c.source_id)).all()
    return {f"{code}:{sid}" for code, sid in rows}


# ---------- 验收 1：多 MAC 列候选，选定后总览 MAC 变成所选值 ----------

def test_multi_mac_lists_candidates_and_selection_writes_mac_and_source(db):
    _host("10.10.0.1", "AA:BB:CC:DD:EE:01", source="QT", source_id="qt-a")
    _host("10.10.0.1", "AA:BB:CC:DD:EE:02", source="JT", source_id="jt-a")
    asset = _asset("10.10.0.1")
    candidates = mac_candidates(_DB, "10.10.0.1")
    assert [c["mac"] for c in candidates] == ["AA:BB:CC:DD:EE:01", "AA:BB:CC:DD:EE:02"]

    source = select_ledger_mac(_DB, asset, "AA:BB:CC:DD:EE:02")

    assert asset.mac == "AA:BB:CC:DD:EE:02"
    assert asset.extra_fields["mac_status"] == "SELECTED"
    assert source["source_id"] == "jt-a"
    assert asset.extra_fields["mac_source"]["source_id"] == "jt-a"


def test_terminal_select_existing_ip_mac_is_rejected(db):
    _host("10.10.0.2", "AA:BB:CC:DD:EE:11", source="TQ", source_id="tq-a", asset_type="terminal")
    _asset("10.10.0.2", category_l1="TERMINAL", mac="AA:BB:CC:DD:EE:11")
    pending = _asset("10.10.0.2", category_l1="TERMINAL")
    with pytest.raises(MacConflict):
        select_ledger_mac(_DB, pending, "AA:BB:CC:DD:EE:11")
    assert pending.mac is None


# ---------- 验收 2：选定后再次同步，原来源还在 MAC 跟着来源 ----------

def test_selected_mac_follows_source_when_source_still_there(db):
    _host("10.10.0.3", "AA:BB:CC:DD:EE:21", source="QT", source_id="qt-b")
    _host("10.10.0.3", "AA:BB:CC:DD:EE:22", source="JT", source_id="jt-b")
    asset = _asset("10.10.0.3")
    select_ledger_mac(_DB, asset, "AA:BB:CC:DD:EE:21")

    # 同步后当初那条来源的 MAC 变了：总览 MAC 跟着这条来源更新
    row = _DB.query(StdAssetHost).filter_by(source_code="QT", source_id="qt-b").one()
    row.mac = "AA:BB:CC:DD:EE:29"
    _DB.commit()
    stats = refresh_ledger_mac(_DB)

    _DB.refresh(asset)
    assert asset.mac == "AA:BB:CC:DD:EE:29"
    assert asset.extra_fields["mac_status"] == "SELECTED"
    assert asset.extra_fields["mac_source"]["source_id"] == "qt-b"
    assert stats["followed"] == 1


def test_selected_mac_goes_reselect_when_source_gone(db):
    _host("10.10.0.4", "AA:BB:CC:DD:EE:31", source="QT", source_id="qt-c")
    _host("10.10.0.4", "AA:BB:CC:DD:EE:32", source="JT", source_id="jt-c")
    asset = _asset("10.10.0.4")
    select_ledger_mac(_DB, asset, "AA:BB:CC:DD:EE:31")

    # 当初那条来源没了：标待重选，不自动改成另一个 MAC
    _DB.query(StdAssetHost).filter_by(source_code="QT", source_id="qt-c").delete()
    _DB.commit()
    stats = refresh_ledger_mac(_DB)

    _DB.refresh(asset)
    assert asset.mac == "AA:BB:CC:DD:EE:31"
    assert asset.extra_fields["mac_status"] == "RESELECT"
    assert stats["reselect"] == 1


def test_selected_mac_goes_reselect_when_follow_would_conflict(db):
    _host("10.10.0.5", "AA:BB:CC:DD:EE:41", source="TQ", source_id="tq-d", asset_type="terminal")
    _host("10.10.0.5", "AA:BB:CC:DD:EE:42", source="TQ", source_id="tq-e", asset_type="terminal")
    asset = _asset("10.10.0.5", category_l1="TERMINAL")
    select_ledger_mac(_DB, asset, "AA:BB:CC:DD:EE:41")
    # 另一条终端已经占了来源要改成的 IP+MAC
    _asset("10.10.0.5", category_l1="TERMINAL", mac="AA:BB:CC:DD:EE:49")

    row = _DB.query(StdAssetHost).filter_by(source_code="TQ", source_id="tq-d").one()
    row.mac = "AA:BB:CC:DD:EE:49"
    _DB.commit()
    stats = refresh_ledger_mac(_DB)

    _DB.refresh(asset)
    assert asset.mac == "AA:BB:CC:DD:EE:41"
    assert asset.extra_fields["mac_status"] == "RESELECT"
    assert stats["reselect"] == 1


def test_reselect_recovers_when_source_comes_back(db):
    _host("10.10.0.6", "AA:BB:CC:DD:EE:51", source="QT", source_id="qt-f")
    _host("10.10.0.6", "AA:BB:CC:DD:EE:52", source="JT", source_id="jt-f")
    asset = _asset("10.10.0.6")
    select_ledger_mac(_DB, asset, "AA:BB:CC:DD:EE:51")
    _DB.query(StdAssetHost).filter_by(source_code="QT", source_id="qt-f").delete()
    _DB.commit()
    refresh_ledger_mac(_DB)
    _DB.refresh(asset)
    assert asset.extra_fields["mac_status"] == "RESELECT"

    # 同步把当初那条来源带回来：恢复选定状态，MAC 跟着来源
    _host("10.10.0.6", "AA:BB:CC:DD:EE:59", source="QT", source_id="qt-f")
    stats = refresh_ledger_mac(_DB)

    _DB.refresh(asset)
    assert asset.mac == "AA:BB:CC:DD:EE:59"
    assert asset.extra_fields["mac_status"] == "SELECTED"
    assert "mac_reselect_reason" not in asset.extra_fields
    assert stats["followed"] == 1


# ---------- IP 后来只剩一个 MAC：按新的更新；导入人填的不动 ----------

def test_auto_mac_updates_when_ip_becomes_single(db):
    _host("10.10.0.7", "AA:BB:CC:DD:EE:61", source="QT", source_id="qt-g")
    _host("10.10.0.7", "AA:BB:CC:DD:EE:62", source="JT", source_id="jt-g")
    asset = _asset("10.10.0.7")
    stats = refresh_ledger_mac(_DB)
    _DB.refresh(asset)
    # 多 MAC 冲突：不自动挑，标待选定
    assert asset.mac is None
    assert asset.extra_fields["mac_status"] == "PENDING_SELECT"
    assert stats["pending_select"] == 1

    # IP 后来只剩一个 MAC：按新的 MAC 更新总览
    _DB.query(StdAssetHost).filter_by(source_code="JT", source_id="jt-g").delete()
    _DB.commit()
    stats = refresh_ledger_mac(_DB)

    _DB.refresh(asset)
    assert asset.mac == "AA:BB:CC:DD:EE:61"
    assert asset.extra_fields["mac_status"] == "AUTO_FILLED"
    assert stats["auto_updated"] == 1


def test_auto_mac_becomes_reselect_when_conflict_returns(db):
    _host("10.10.0.8", "AA:BB:CC:DD:EE:71", source="QT", source_id="qt-h")
    asset = _asset("10.10.0.8")
    refresh_ledger_mac(_DB)
    _DB.refresh(asset)
    assert asset.mac == "AA:BB:CC:DD:EE:71"

    # 又冲突了：已有值不自动改成另一个 MAC，标待重选
    _host("10.10.0.8", "AA:BB:CC:DD:EE:72", source="JT", source_id="jt-h")
    stats = refresh_ledger_mac(_DB)

    _DB.refresh(asset)
    assert asset.mac == "AA:BB:CC:DD:EE:71"
    assert asset.extra_fields["mac_status"] == "RESELECT"
    assert stats["reselect"] == 1


def test_import_mac_is_never_touched_by_sync(db):
    _host("10.10.0.9", "AA:BB:CC:DD:EE:81", source="QT", source_id="qt-i")
    # 导入时人已经填的 MAC（没有 mac_mode 标记）
    asset = _asset("10.10.0.9", mac="AA:BB:CC:DD:EE:81")
    refresh_ledger_mac(_DB)
    _DB.refresh(asset)
    assert asset.mac == "AA:BB:CC:DD:EE:81"
    assert "mac_status" not in (asset.extra_fields or {})

    # 清洗里换了一个 MAC，导入值仍然不动
    row = _DB.query(StdAssetHost).filter_by(source_code="QT", source_id="qt-i").one()
    row.mac = "AA:BB:CC:DD:EE:89"
    _DB.commit()
    refresh_ledger_mac(_DB)
    _DB.refresh(asset)
    assert asset.mac == "AA:BB:CC:DD:EE:81"


# ---------- 验收 3：缺 MAC 不进认领池，补上 MAC 后进入认领池 ----------

def test_host_without_mac_enters_pool_after_mac_added(db):
    key = "QT:qt-j"
    _host("10.10.0.10", "", source="QT", source_id="qt-j")
    assert key not in _pool_keys()

    # 后来补上了 MAC：这条进入认领池
    row = _DB.query(StdAssetHost).filter_by(source_code="QT", source_id="qt-j").one()
    row.mac = "AA:BB:CC:DD:EE:91"
    _DB.commit()
    assert key in _pool_keys()


def test_surface_without_mac_enters_pool_after_mac_added(db):
    key = "FY:fy-k"
    _DB.add(StdAssetSurface(
        source_code="FY", source_id="fy-k", device_id=1, surface_kind="ip",
        ip="10.10.0.11", mac="", extra={"mac": ""},
    ))
    _DB.commit()
    assert key not in _pool_keys()

    row = _DB.query(StdAssetSurface).filter_by(source_code="FY", source_id="fy-k").one()
    row.mac = "AA:BB:CC:DD:EE:92"
    row.extra = {"mac": "AA:BB:CC:DD:EE:92"}
    _DB.commit()
    assert key in _pool_keys()


def test_missing_mac_record_mac_filled_from_single_after_sync(db):
    # 终端待补全记录（MAC 为空）+ 清洗里后来只剩一个 MAC → 同步时补进这条待补全记录
    _host("10.10.0.12", "AA:BB:CC:DD:EE:A1", source="TQ", source_id="tq-l", asset_type="terminal")
    _host("10.10.0.12", "AA:BB:CC:DD:EE:A2", source="TQ", source_id="tq-m", asset_type="terminal")
    pending = _asset("10.10.0.12", category_l1="TERMINAL")
    pending.extra_fields = {"mac_pending": True}
    _DB.commit()
    stats = refresh_ledger_mac(_DB)
    _DB.refresh(pending)
    assert pending.mac is None
    assert pending.extra_fields["mac_status"] == "PENDING_SELECT"

    _DB.query(StdAssetHost).filter_by(source_code="TQ", source_id="tq-m").delete()
    _DB.commit()
    refresh_ledger_mac(_DB)
    _DB.refresh(pending)
    assert pending.mac == "AA:BB:CC:DD:EE:A1"


# ---------- 终端自动补上的 MAC 不跟着同步改，人工选定后才改 ----------

def test_terminal_auto_filled_mac_is_not_changed_by_sync(db):
    _host("10.10.0.13", "AA:BB:CC:DD:EE:B1", source="TQ", source_id="tq-n", asset_type="terminal")
    asset = _asset("10.10.0.13", category_l1="TERMINAL")
    backfill_ledger_mac(_DB, [asset])
    assert asset.mac == "AA:BB:CC:DD:EE:B1" and asset.extra_fields["mac_status"] == "AUTO_FILLED"

    # 这个 IP 在清洗里只剩另一个 MAC：终端不自动改
    row = _DB.query(StdAssetHost).filter_by(source_code="TQ", source_id="tq-n").one()
    row.mac = "AA:BB:CC:DD:EE:B2"
    _DB.commit()
    stats = refresh_ledger_mac(_DB)

    _DB.refresh(asset)
    assert asset.mac == "AA:BB:CC:DD:EE:B1"
    assert asset.extra_fields["mac_status"] == "AUTO_FILLED"
    assert stats["auto_updated"] == 0 and stats["kept"] == 1

    # 人工选定后才换成所选的 MAC
    select_ledger_mac(_DB, asset, "AA:BB:CC:DD:EE:B2")
    assert asset.mac == "AA:BB:CC:DD:EE:B2" and asset.extra_fields["mac_status"] == "SELECTED"


def test_terminal_auto_filled_mac_is_not_marked_reselect_when_conflict_returns(db):
    _host("10.10.0.14", "AA:BB:CC:DD:EE:B3", source="TQ", source_id="tq-o", asset_type="terminal")
    asset = _asset("10.10.0.14", category_l1="TERMINAL")
    backfill_ledger_mac(_DB, [asset])

    # 这个 IP 又出现多个 MAC：终端已有值保持不变，也不标待重选
    _host("10.10.0.14", "AA:BB:CC:DD:EE:B4", source="TQ", source_id="tq-p", asset_type="terminal")
    stats = refresh_ledger_mac(_DB)

    _DB.refresh(asset)
    assert asset.mac == "AA:BB:CC:DD:EE:B3"
    assert asset.extra_fields["mac_status"] == "AUTO_FILLED"
    assert stats["reselect"] == 0


def test_terminal_without_mac_still_gets_single_mac_from_sync(db):
    """终端还没有 MAC 时，这个 IP 后来只剩一个 MAC，仍然补上。"""
    _host("10.10.0.15", "AA:BB:CC:DD:EE:B5", source="TQ", source_id="tq-q", asset_type="terminal")
    asset = _asset("10.10.0.15", category_l1="TERMINAL")
    stats = refresh_ledger_mac(_DB)
    _DB.refresh(asset)
    assert asset.mac == "AA:BB:CC:DD:EE:B5"
    assert asset.extra_fields["mac_status"] == "AUTO_FILLED" and stats["auto_updated"] == 1
