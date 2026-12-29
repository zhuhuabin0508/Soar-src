"""安全防护的部门路径、搜索和导出公式防护。"""
import sys
from pathlib import Path

import pytest
from sqlalchemy import JSON, create_engine, event
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api.v1.asset_center import _protection_rows
from app.core.csv_export import csv_formula_safe
from app.database import Base
from app.models.department_asset import DepartmentAsset
from app.models.org_node import OrgNode
from app.models.std_asset import StdAssetHost

_TABLES = [OrgNode.__table__, DepartmentAsset.__table__, StdAssetHost.__table__]
_DB = None


@pytest.fixture(autouse=True)
def _db_session():
    global _DB
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)

    @event.listens_for(engine, "connect")
    def _register_btrim(dbapi_connection, _record):
        dbapi_connection.create_function("btrim", 1, lambda value: value.strip() if isinstance(value, str) else value)

    swapped = [(column, column.type) for table in _TABLES for column in table.columns
               if isinstance(column.type, (ARRAY, JSONB))]
    for column, _ in swapped:
        column.type = JSON()
    Base.metadata.create_all(engine, tables=_TABLES)
    session = sessionmaker(bind=engine, autoflush=False, autocommit=False)()
    root = OrgNode(name="深圳市", status="active")
    session.add(root)
    session.flush()
    child = OrgNode(name="运维部", parent_id=root.id, status="active")
    session.add(child)
    session.flush()
    session.add(DepartmentAsset(
        asset_code="ZA-P-1", asset_name="=1+1", ip="10.0.0.21", org_node_id=child.id,
        category_l1="VM", lifecycle_status="IN_USE", review_status="APPROVED", version=1,
    ))
    session.commit()
    _DB = session
    try:
        yield session
    finally:
        _DB = None
        session.close()
        for column, original in swapped:
            column.type = original
        engine.dispose()


def test_protection_department_shows_path_and_matches_path_search():
    rows = _protection_rows(
        _DB, categories=("VM",), cleaned_type="server", keyword="", department="", installed="",
    )
    assert rows[0]["department"] == "深圳市 / 运维部"
    by_path = _protection_rows(
        _DB, categories=("VM",), cleaned_type="server", keyword="", department="深圳市 / 运维部", installed="",
    )
    by_name = _protection_rows(
        _DB, categories=("VM",), cleaned_type="server", keyword="", department="运维部", installed="",
    )
    assert len(by_path) == 1 and len(by_name) == 1


def test_protection_export_escapes_formula_name():
    rows = _protection_rows(
        _DB, categories=("VM",), cleaned_type="server", keyword="", department="", installed="",
    )
    assert csv_formula_safe(rows[0]["name"]) == "'=1+1"
