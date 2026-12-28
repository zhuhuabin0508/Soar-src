"""CSV 导出公式注入防护测试。

覆盖：公共函数对危险前缀与普通文本的处理；台账导出对资产名称、备注等单元格加前导单引号。
"""
import asyncio
import os
import sys

sys.path.insert(
    0,
    "/app" if os.path.isdir("/app") else os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
)

import pytest
from sqlalchemy import JSON, BigInteger, Integer, create_engine
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import sessionmaker

from app.api.v1 import asset_v7
from app.core.csv_export import csv_cell_value, csv_formula_safe
from app.database import Base
from app.models.asset_v7 import ServerRoom
from app.models.department_asset import DepartmentAsset
from app.models.org_node import OrgNode
from app.models.user import User

_TABLES = [DepartmentAsset.__table__, OrgNode.__table__, ServerRoom.__table__]


@pytest.fixture()
def db():
    engine = create_engine("sqlite://")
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
        session = sessionmaker(bind=engine)()
        try:
            yield session
        finally:
            session.close()
    finally:
        for column, original in swapped:
            column.type = original


def _user() -> User:
    return User(username="tester", password_hash="x", role="admin", is_active=True, data_scope_all=True)


def _export_csv(db, monkeypatch) -> str:
    monkeypatch.setattr(asset_v7, "_ledger_query", lambda session, current: session.query(DepartmentAsset))
    monkeypatch.setattr(
        asset_v7,
        "_apply_ledger_filters",
        lambda session, query, **kwargs: query,
    )
    response = asset_v7.export_ledger(
        keyword="",
        lifecycle_status="IN_USE",
        org_ids=None,
        system_id=None,
        category=None,
        category_group=None,
        risk=None,
        deploy_env=None,
        mlps_level=None,
        layer_business=None,
        layer_database=None,
        ip_range=None,
        db=db,
        current=_user(),
    )

    async def _collect():
        chunks = []
        async for chunk in response.body_iterator:
            chunks.append(chunk if isinstance(chunk, bytes) else str(chunk).encode("utf-8"))
        return b"".join(chunks).decode("utf-8-sig")

    return asyncio.run(_collect())


@pytest.mark.parametrize("value", ["=1+1", "+1+1", "-1+1", "@SUM(1)", "\tcmd", "\rcmd"])
def test_formula_safe_prefixes(value):
    assert csv_formula_safe(value) == "'" + value


@pytest.mark.parametrize("value", ["普通资产", "10.0.0.1", "", None, True, False, 3.5])
def test_formula_safe_normal_values(value):
    result = csv_formula_safe(value)
    assert not result.startswith("'")
    assert result == csv_cell_value(value)


def test_export_ledger_escapes_dangerous_cells(db, monkeypatch):
    db.add(
        DepartmentAsset(
            asset_code="ZA-2026-000001",
            asset_name="=1+1",
            ip="10.0.0.1",
            ipv6="",
            mac="AA:BB:CC:DD:EE:FF",
            lifecycle_status="IN_USE",
            review_status="APPROVED",
            remark="@SUM(1)",
            version=1,
        )
    )
    db.commit()

    content = _export_csv(db, monkeypatch)
    lines = content.splitlines()
    assert len(lines) >= 2
    header, row = lines[0], lines[1]
    assert "资产名称" in header and "备注" in header
    # 危险前缀的单元格带单引号，普通单元格不加
    assert "'=1+1" in row
    assert "'@SUM(1)" in row
    assert "'10.0.0.1" not in row


def test_export_ledger_keeps_normal_text(db, monkeypatch):
    db.add(
        DepartmentAsset(
            asset_code="ZA-2026-000002",
            asset_name="正常资产",
            ip="10.0.0.2",
            ipv6="",
            lifecycle_status="IN_USE",
            review_status="APPROVED",
            version=1,
        )
    )
    db.commit()

    content = _export_csv(db, monkeypatch)
    row = content.splitlines()[1]
    assert "正常资产" in row
    assert "'正常资产" not in row
