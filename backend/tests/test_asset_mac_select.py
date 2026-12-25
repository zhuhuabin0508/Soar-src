"""台账 MAC 的人工选定（台账不再自动补 MAC）。

覆盖：候选按 IP 查清洗主机表、主机和终端都算候选；人工选定必须来自候选并记下依据来源；
选定的 IP+MAC 不能和同一部门下另一条记录重复。
"""
import sys
from pathlib import Path

import pytest
from sqlalchemy import Integer, JSON, create_engine, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.asset_mac import MacConflict, mac_candidates, select_ledger_mac
from app.database import Base
from app.models.department_asset import DepartmentAsset
from app.models.std_asset import StdAssetHost, StdAssetSurface

_TABLES = [StdAssetHost.__table__, StdAssetSurface.__table__, DepartmentAsset.__table__]
_DB = None


@pytest.fixture(autouse=True)
def db():
    global _DB
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    swapped = []
    for table in (StdAssetHost.__table__, StdAssetSurface.__table__):
        for column in table.columns:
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
        # SQLite 不认 postgresql_where，部分唯一索引会被建成不带条件的普通唯一索引；这里只测人工选定
        for name in ("ux_asset_org_ip_mac", "ux_asset_org_ip_nomac"):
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


def _asset(ip, category_l1="NETWORK", mac=None, org_node_id=1):
    _SEQ[0] += 1
    asset = DepartmentAsset(
        asset_code=f"ZA-MAC-{_SEQ[0]:06d}", asset_name=f"资产-{ip}", ip=ip, mac=mac,
        org_node_id=org_node_id,
        category_l1=category_l1, lifecycle_status="IN_USE", review_status="APPROVED",
        inbound_mode="BATCH_IMPORT", version=1,
    )
    _DB.add(asset)
    _DB.commit()
    return asset


# ---------- 候选 ----------

def test_candidates_compare_mac_after_normalization(db):
    _host("10.0.0.1", "aa-bb-cc-dd-ee-01", source="JT")
    _host("10.0.0.1", "AABBCCDDEE01", status="online")
    assert {c["mac"] for c in mac_candidates(_DB, "10.0.0.1")} == {"AA:BB:CC:DD:EE:01"}
    assert [c["source_name"] for c in mac_candidates(_DB, "10.0.0.1")] == ["椒图", "青藤"]


def test_candidates_are_not_split_by_asset_type(db):
    # 规则只按 IP 查清洗主机表：主机记录和终端记录都算候选
    _host("10.0.0.2", "AA:BB:CC:DD:EE:01", asset_type="server")
    _host("10.0.0.2", "AA:BB:CC:DD:EE:02", asset_type="terminal")
    assert [c["mac"] for c in mac_candidates(_DB, "10.0.0.2")] == ["AA:BB:CC:DD:EE:01", "AA:BB:CC:DD:EE:02"]


def test_surface_ip_mac_is_also_a_candidate(db):
    _DB.add(StdAssetSurface(
        source_code="FY", source_id="fy-7", device_id=2, surface_kind="ip",
        ip="10.0.0.7", mac="AA:BB:CC:DD:EE:07", hostname="scan-7", state="online",
    ))
    _DB.add(StdAssetSurface(
        source_code="FY", source_id="fy-7-443", device_id=2, surface_kind="service",
        ip="10.0.0.7", mac="AA:BB:CC:DD:EE:07", port=443, protocol="tcp", state="online",
    ))
    _DB.commit()
    candidates = mac_candidates(_DB, "10.0.0.7")
    assert [(c["source_code"], c["mac"], c["asset_name"]) for c in candidates] == [
        ("FY", "AA:BB:CC:DD:EE:07", "scan-7"),
    ]


def test_multiple_macs_are_all_listed_as_candidates(db):
    _host("192.168.1.50", "AA:BB:CC:DD:EE:51")
    _host("192.168.1.50", "AA:BB:CC:DD:EE:52")
    candidates = mac_candidates(_DB, "192.168.1.50")
    assert {(c["mac"], c["status"], c["asset_name"]) for c in candidates} == {
        ("AA:BB:CC:DD:EE:51", "offline", "机器-51"), ("AA:BB:CC:DD:EE:52", "offline", "机器-52"),
    }


# ---------- 人工选定 ----------

def test_select_mac_records_source(db):
    _host("10.0.0.3", "AA:BB:CC:DD:EE:03", source_id="qt-3")
    asset = _asset("10.0.0.3")
    source = select_ledger_mac(_DB, asset, "aa-bb-cc-dd-ee-03")
    assert asset.mac == "AA:BB:CC:DD:EE:03"
    assert source == {"source_code": "QT", "source_id": "qt-3", "asset_name": "机器-03"}
    assert asset.extra_fields["mac_status"] == "SELECTED" and asset.extra_fields["mac_mode"] == "MANUAL"
    assert asset.extra_fields["mac_source"] == source


def test_select_mac_must_be_a_candidate(db):
    _host("10.0.0.4", "AA:BB:CC:DD:EE:04")
    asset = _asset("10.0.0.4")
    with pytest.raises(ValueError):
        select_ledger_mac(_DB, asset, "AA:BB:CC:DD:EE:99")
    with pytest.raises(ValueError):
        select_ledger_mac(_DB, asset, "00-00-00-00-00-00")
    assert asset.mac is None


def test_selected_ip_mac_must_not_exist_in_same_dept(db):
    _host("10.0.0.5", "AA:BB:CC:DD:EE:05")
    _asset("10.0.0.5", mac="AA:BB:CC:DD:EE:05")
    asset = _asset("10.0.0.5")
    with pytest.raises(MacConflict):
        select_ledger_mac(_DB, asset, "AA:BB:CC:DD:EE:05")
    assert asset.mac is None
    # 另一个部门下的同一 IP+MAC 不受影响
    other = _asset("10.0.0.5", org_node_id=2)
    select_ledger_mac(_DB, other, "AA:BB:CC:DD:EE:05")
    assert other.mac == "AA:BB:CC:DD:EE:05"
