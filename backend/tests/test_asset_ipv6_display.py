"""总览 IPv6 展示测试。

匹配仍只用 IPv4。这里只核对：台账有 MAC 时按 IPv4+MAC 取 IPv6；MAC 空着且这个 IP 只有一种 IPv6 才取；
没有 IPv6 就留空，不编造。
"""
import sys
from pathlib import Path

import pytest
from sqlalchemy import JSON, Integer, create_engine, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.asset_ipv6_display import ledger_ipv6_map
from app.database import Base
from app.models.department_asset import DepartmentAsset
from app.models.std_asset import StdAssetHost, StdAssetSurface

_TABLES = [StdAssetHost.__table__, StdAssetSurface.__table__, DepartmentAsset.__table__]


@pytest.fixture()
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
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
            conn.execute(text(f"DROP INDEX IF EXISTS {name}"))
    session = sessionmaker(bind=engine, autoflush=False, autocommit=False)()
    yield session
    session.close()
    engine.dispose()
    for column, original_type in swapped:
        column.type = original_type


def _ledger(db, ip, category_l1="NETWORK", mac=None):
    asset = DepartmentAsset(
        asset_code=f"ZA-IPV6-{db.query(DepartmentAsset).count() + 1:06d}",
        asset_name=f"asset-{ip}",
        ip=ip,
        mac=mac,
        category_l1=category_l1,
        lifecycle_status="IN_USE",
        review_status="APPROVED",
        version=1,
    )
    db.add(asset)
    db.commit()
    return asset


def _host(db, source_id, ip, mac, ipv6, asset_type="server"):
    db.add(StdAssetHost(
        source_code="QT", source_id=source_id, device_id=1, host_key=source_id,
        ip=ip, ipv6=ipv6, mac=mac, status="online", asset_type=asset_type, os_raw="CentOS 7",
    ))
    db.commit()


def test_non_terminal_shows_ipv6_by_ipv4(db):
    asset = _ledger(db, "10.0.0.1", "NETWORK", "AA:BB:CC:DD:EE:01")
    _host(db, "qt-1", "10.0.0.1", "AA:BB:CC:DD:EE:01", "fe80::1")
    assert ledger_ipv6_map(db, [asset])[asset.id] == "fe80::1"


def test_ledger_with_mac_does_not_take_other_mac_ipv6(db):
    asset = _ledger(db, "10.0.0.2", "TERMINAL", "AA:BB:CC:DD:EE:02")
    _host(db, "tq-a", "10.0.0.2", "AA:BB:CC:DD:EE:02", "fe80::2", asset_type="terminal")
    _host(db, "tq-b", "10.0.0.2", "AA:BB:CC:DD:EE:99", "fe80::99", asset_type="terminal")
    assert ledger_ipv6_map(db, [asset])[asset.id] == "fe80::2"


def test_non_terminal_with_mac_does_not_take_other_mac_ipv6(db):
    asset = _ledger(db, "10.0.0.5", "NETWORK", "AA:BB:CC:DD:EE:05")
    _host(db, "qt-5a", "10.0.0.5", "AA:BB:CC:DD:EE:05", "fe80::5")
    _host(db, "qt-5b", "10.0.0.5", "AA:BB:CC:DD:EE:55", "fe80::55")
    assert ledger_ipv6_map(db, [asset])[asset.id] == "fe80::5"


def test_empty_mac_leaves_ipv6_empty_when_ip_has_multiple_values(db):
    asset = _ledger(db, "10.0.0.6", "VM")
    _host(db, "qt-6a", "10.0.0.6", "AA:BB:CC:DD:EE:06", "fe80::6")
    _host(db, "qt-6b", "10.0.0.6", "AA:BB:CC:DD:EE:66", "fe80::66")
    assert ledger_ipv6_map(db, [asset])[asset.id] == ""


def test_missing_ipv6_stays_empty(db):
    asset = _ledger(db, "10.0.0.3", "VM", "AA:BB:CC:DD:EE:03")
    _host(db, "qt-3", "10.0.0.3", "AA:BB:CC:DD:EE:03", "")
    assert ledger_ipv6_map(db, [asset])[asset.id] == ""


def test_surface_ipv6_is_shown_when_host_has_none(db):
    asset = _ledger(db, "10.0.0.4", "SECURITY")
    db.add(StdAssetSurface(
        source_code="FY", source_id="fy-4", device_id=2, surface_kind="ip",
        ip="10.0.0.4", ipv6="2001:db8::4", mac="AA:BB:CC:DD:EE:04", state="online",
    ))
    db.commit()
    assert ledger_ipv6_map(db, [asset])[asset.id] == "2001:db8::4"
