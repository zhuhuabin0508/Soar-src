"""导入后按 IP 补 MAC 的测试（只查清洗主机表）。

覆盖：非终端单 MAC 补上、终端单 MAC 补上、多 MAC 且离线不自动选定、
在线记录里只有一个 MAC 时用在线的、导入时人填的 MAC 不被覆盖、
人工选定与「终端 IP+MAC 已存在」拒绝、候选按终端 / 非终端区分。
"""
import sys
from pathlib import Path

import pytest
from sqlalchemy import Integer, JSON, create_engine, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.asset_mac import MacConflict, backfill_ledger_mac, decide_mac, mac_candidates, select_ledger_mac
from app.database import Base
from app.models.department_asset import DepartmentAsset
from app.models.std_asset import StdAssetHost

_TABLES = [StdAssetHost.__table__, DepartmentAsset.__table__]
_DB = None


@pytest.fixture(autouse=True)
def db():
    global _DB
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    swapped = []
    for column in StdAssetHost.__table__.columns:
        if isinstance(column.type, JSONB):
            swapped.append((column, column.type))
            column.type = JSON()
        elif column.name == "id":
            # SQLite 的自增主键只认 INTEGER，公共表的 BIGSERIAL 主键按 INTEGER 建表
            swapped.append((column, column.type))
            column.type = Integer()
    for column in DepartmentAsset.__table__.columns:
        if isinstance(column.type, (JSONB, ARRAY)):
            swapped.append((column, column.type))
            column.type = JSON()
    Base.metadata.create_all(engine, tables=_TABLES)
    with engine.begin() as conn:
        # SQLite 不认 postgresql_where，三条部分唯一索引会被建成不带条件的普通唯一索引；这里只测补 MAC 规则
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


def _host(ip, mac, status="offline", asset_type="server", source="QT", source_id=None):
    _DB.add(StdAssetHost(
        source_code=source, source_id=source_id or f"{source}:{ip}:{mac}", device_id=1,
        host_key=f"{ip}-{mac}", asset_name=f"机器-{mac[-2:]}", ip=ip, mac=mac, status=status,
        asset_type=asset_type,
    ))
    _DB.commit()


_SEQ = [0]


def _asset(ip, category_l1="NETWORK", mac=None):
    _SEQ[0] += 1
    asset = DepartmentAsset(
        asset_code=f"ZA-MAC-{_SEQ[0]:06d}", asset_name=f"资产-{ip}", ip=ip, mac=mac,
        category_l1=category_l1, lifecycle_status="IN_USE", review_status="APPROVED",
        inbound_mode="BATCH_IMPORT", version=1,
    )
    _DB.add(asset)
    _DB.commit()
    return asset


# ---------- 规则本身 ----------

def test_decide_mac_follows_rules():
    one = [{"mac": "AA:BB:CC:DD:EE:01", "status": "offline"}]
    assert decide_mac([]) == ("none", None)
    assert decide_mac(one) == ("single", "AA:BB:CC:DD:EE:01")
    # 多个 MAC，在线记录里只有一个 → 用在线的
    multi_online = [
        {"mac": "AA:BB:CC:DD:EE:01", "status": "offline"},
        {"mac": "AA:BB:CC:DD:EE:02", "status": "offline"},
        {"mac": "AA:BB:CC:DD:EE:03", "status": "online"},
    ]
    assert decide_mac(multi_online) == ("single", "AA:BB:CC:DD:EE:03")
    # 在线仍有多个，或全部离线且 MAC 不同 → 不自动挑
    assert decide_mac(multi_online + [{"mac": "AA:BB:CC:DD:EE:04", "status": "online"}]) == ("ambiguous", None)
    assert decide_mac(multi_online[:2]) == ("ambiguous", None)


def test_candidates_compare_mac_after_normalization(db):
    _host("10.0.0.1", "aa-bb-cc-dd-ee-01", source="JT")
    _host("10.0.0.1", "AABBCCDDEE01", status="online")
    assert decide_mac(mac_candidates(_DB, "10.0.0.1")) == ("single", "AA:BB:CC:DD:EE:01")
    assert [c["source_name"] for c in mac_candidates(_DB, "10.0.0.1")] == ["椒图", "青藤"]


def test_candidates_are_not_split_by_asset_type(db):
    # 规则只按 IP 查清洗主机表：主机记录和终端记录都算候选
    _host("10.0.0.2", "AA:BB:CC:DD:EE:01", asset_type="server")
    _host("10.0.0.2", "AA:BB:CC:DD:EE:02", asset_type="terminal")
    assert [c["mac"] for c in mac_candidates(_DB, "10.0.0.2")] == ["AA:BB:CC:DD:EE:01", "AA:BB:CC:DD:EE:02"]


# ---------- 补 MAC（按文档四条验收） ----------

def test_non_terminal_single_mac_is_filled(db):
    _host("10.0.0.3", "AA:BB:CC:DD:EE:03")
    asset = _asset("10.0.0.3")
    stats = backfill_ledger_mac(_DB, [asset])
    assert stats == {"auto_filled": 1, "pending_select": 0, "no_candidate": 0}
    assert asset.mac == "AA:BB:CC:DD:EE:03"
    assert asset.extra_fields["mac_status"] == "AUTO_FILLED"
    assert asset.extra_fields["mac_source"]["source_id"] == "QT:10.0.0.3:AA:BB:CC:DD:EE:03"


def test_terminal_single_mac_is_filled_into_pending_record(db):
    _host("10.0.0.4", "AA:BB:CC:DD:EE:04", asset_type="terminal")
    asset = _asset("10.0.0.4", "TERMINAL")
    asset.extra_fields = {"mac_pending": True}
    _DB.commit()
    backfill_ledger_mac(_DB, [asset])
    assert asset.mac == "AA:BB:CC:DD:EE:04"
    assert "mac_pending" not in asset.extra_fields


def test_multiple_offline_macs_are_not_picked(db):
    _host("192.168.1.50", "AA:BB:CC:DD:EE:51")
    _host("192.168.1.50", "AA:BB:CC:DD:EE:52")
    asset = _asset("192.168.1.50")
    stats = backfill_ledger_mac(_DB, [asset])
    assert stats["pending_select"] == 1 and asset.mac is None
    assert asset.extra_fields["mac_status"] == "PENDING_SELECT"
    assert asset.extra_fields["mac_candidate_count"] == 2
    candidates = mac_candidates(_DB, "192.168.1.50")
    assert {(c["mac"], c["status"], c["asset_name"]) for c in candidates} == {
        ("AA:BB:CC:DD:EE:51", "offline", "机器-51"), ("AA:BB:CC:DD:EE:52", "offline", "机器-52"),
    }


def test_online_single_mac_is_used(db):
    _host("10.0.0.5", "AA:BB:CC:DD:EE:05")
    _host("10.0.0.5", "AA:BB:CC:DD:EE:06", status="online")
    asset = _asset("10.0.0.5")
    backfill_ledger_mac(_DB, [asset])
    assert asset.mac == "AA:BB:CC:DD:EE:06"


def test_imported_mac_is_never_overwritten(db):
    _host("10.0.0.6", "AA:BB:CC:DD:EE:61")
    asset = _asset("10.0.0.6", mac="AA:BB:CC:DD:EE:99")
    assert backfill_ledger_mac(_DB, [asset])["auto_filled"] == 0
    assert asset.mac == "AA:BB:CC:DD:EE:99"


# ---------- 人工选定 ----------

def test_select_mac_records_source(db):
    _host("10.0.0.7", "AA:BB:CC:DD:EE:71")
    _host("10.0.0.7", "AA:BB:CC:DD:EE:72")
    asset = _asset("10.0.0.7")
    source = select_ledger_mac(_DB, asset, "aa-bb-cc-dd-ee-72")
    assert asset.mac == "AA:BB:CC:DD:EE:72" and asset.extra_fields["mac_status"] == "SELECTED"
    assert source == {"source_code": "QT", "source_id": "QT:10.0.0.7:AA:BB:CC:DD:EE:72",
                      "asset_name": "机器-72"}


def test_select_mac_must_be_a_candidate(db):
    asset = _asset("10.0.0.8")
    _host("10.0.0.8", "AA:BB:CC:DD:EE:81")
    with pytest.raises(ValueError):
        select_ledger_mac(_DB, asset, "AA:BB:CC:DD:EE:82")
    with pytest.raises(ValueError):
        select_ledger_mac(_DB, asset, "not-a-mac")


def test_terminal_selected_ip_mac_must_not_exist(db):
    _host("10.0.0.9", "AA:BB:CC:DD:EE:91", asset_type="terminal")
    _host("10.0.0.9", "AA:BB:CC:DD:EE:92", asset_type="terminal")
    _asset("10.0.0.9", "TERMINAL", mac="AA:BB:CC:DD:EE:91")
    pending = _asset("10.0.0.9", "TERMINAL")
    with pytest.raises(MacConflict):
        select_ledger_mac(_DB, pending, "AA:BB:CC:DD:EE:91")
    assert pending.mac is None
    assert select_ledger_mac(_DB, pending, "AA:BB:CC:DD:EE:92")["source_id"]


def test_backfill_skips_assets_that_already_have_mac(db):
    _host("10.0.0.10", "AA:BB:CC:DD:EE:01")
    asset = _asset("10.0.0.10", mac="11:22:33:44:55:66")
    assert backfill_ledger_mac(_DB, [asset]) == {"auto_filled": 0, "pending_select": 0, "no_candidate": 0}
    assert asset.mac == "11:22:33:44:55:66"


def test_no_candidate_leaves_mac_empty(db):
    asset = _asset("10.0.0.11")
    assert backfill_ledger_mac(_DB, [asset])["no_candidate"] == 1
    assert asset.mac is None and "mac_status" not in (asset.extra_fields or {})
