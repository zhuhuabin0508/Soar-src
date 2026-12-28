"""非法 IPv4 不能打挂 VDC 反查和认领池。

覆盖：lookup_vdc_dept 对 999.999.999.999 按未命中返回；这种 IP 即使有 MAC 也不进认领池；
合法 IPv4 的反查和入池结果不变；认领写入失败时不再一律提示「可能已有认领在审批中」。
"""
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import JSON, Integer, create_engine, event, func, select, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api.v1 import asset_v7
from app.core.vdc_segment_dept import lookup_vdc_dept
from app.database import Base
from app.models.asset_v7 import AssetDiscoveryMark, NetworkSegment
from app.models.department_asset import DepartmentAsset
from app.models.org_node import OrgNode
from app.models.std_asset import StdAssetHost, StdAssetSurface

_TABLES = [
    StdAssetHost.__table__, StdAssetSurface.__table__, NetworkSegment.__table__,
    OrgNode.__table__, DepartmentAsset.__table__, AssetDiscoveryMark.__table__,
]


def _split_part(value, delimiter, index):
    if value is None:
        return ""
    parts = str(value).split(delimiter)
    position = int(index) - 1
    return parts[position] if 0 <= position < len(parts) else ""


@pytest.fixture()
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)

    @event.listens_for(engine, "connect")
    def _register_pg_functions(dbapi_connection, _record):
        dbapi_connection.create_function("concat", -1, lambda *parts: "".join(str(p) for p in parts if p is not None))
        dbapi_connection.create_function("btrim", 1, lambda value: value.strip() if isinstance(value, str) else value)
        dbapi_connection.create_function("split_part", 3, _split_part)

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
    session = sessionmaker(bind=engine, autoflush=False, autocommit=False)()
    yield session
    session.close()
    engine.dispose()
    for column, original in swapped:
        column.type = original


def _host(source_id, ip, mac):
    return StdAssetHost(
        source_code="QT", source_id=source_id, device_id=1, host_key=source_id,
        ip=ip, mac=mac, ipv6="", asset_name=f"host-{source_id}", status="online", asset_type="server",
    )


def test_lookup_invalid_ip_returns_miss(db):
    result = lookup_vdc_dept(db, "999.999.999.999")
    assert result["matched"] is False
    assert result["org_node_id"] is None
    assert result["dept_status"] == "miss"


def test_invalid_ip_not_in_discovery_pool(db):
    db.add(_host("bad", "999.999.999.999", "AA:BB:CC:DD:EE:FF"))
    db.add(_host("good", "10.1.1.1", "AA:BB:CC:DD:EE:01"))
    db.commit()
    pool = asset_v7._discovery_pool_subquery()
    rows = db.execute(select(pool.c.ip)).all()
    assert [row[0] for row in rows] == ["10.1.1.1"]


def test_valid_ip_lookup_and_pool(db):
    db.add(OrgNode(id=1, name="运维部", status="active"))
    db.add(NetworkSegment(
        segment_name="VDC-10.0.0.0/24", segment_type="VDC_SAFETY", cidr="10.0.0.0/24",
        org_node_id=1, status="ACTIVE", source="VDC_MIGRATION", version=1,
    ))
    db.add(_host("good", "10.0.0.5", "AA:BB:CC:DD:EE:02"))
    db.commit()

    result = lookup_vdc_dept(db, "10.0.0.5")
    assert result["matched"] is True
    assert result["org_node_id"] == 1
    assert result["dept_status"] == "ok"

    pool = asset_v7._discovery_pool_subquery()
    count = db.execute(select(func.count()).select_from(pool)).scalar()
    assert count == 1


def test_claim_failure_message_not_only_duplicate_hint(db, monkeypatch):
    db.add(AssetDiscoveryMark(
        discovery_key="QT:claim-fail", source_code="QT", source_table="std_asset_host",
        source_record_id="claim-fail", claim_status="UNCLAIMED", version=1,
    ))
    db.commit()

    monkeypatch.setattr(
        asset_v7, "_claim_pool_record",
        lambda session, key: {"ip": "10.0.0.9", "mac": "AA:BB:CC:DD:EE:03", "ipv6": "", "host_name": "h"},
    )

    def _boom(*args, **kwargs):
        raise RuntimeError("模拟写入失败")

    monkeypatch.setattr(asset_v7, "_open_claim_order", _boom)

    user = type("U", (), {"id": 1, "username": "tester", "is_active": True})()
    with pytest.raises(HTTPException) as exc:
        asset_v7.claim_discovery(asset_v7.ClaimIn(discovery_key="QT:claim-fail"), db=db, current=user)
    assert exc.value.status_code == 409
    assert "可能已有认领在审批中" not in str(exc.value.detail)
