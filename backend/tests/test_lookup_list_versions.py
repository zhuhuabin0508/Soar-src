"""L4 名单版本快照与回滚单测（SQLite 内存库，不依赖 PG）。"""
import json
import os
import sys

sys.path.insert(0, "/app" if os.path.isdir("/app") else os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.lookup_list_versions import ensure_baseline, rollback, snapshot
from app.models.lookup_list import LookupList, LookupListVersion


def _db():
    engine = create_engine("sqlite:///:memory:")
    LookupList.__table__.create(engine)
    LookupListVersion.__table__.create(engine)
    return sessionmaker(bind=engine)()


def _row(values, version=1, name="bad_ips"):
    return LookupList(
        name=name,
        list_type="ip",
        description="d",
        values=json.dumps(values),
        version=version,
        enabled=1,
    )


def test_snapshot_and_update_history():
    db = _db()
    row = _row(["1.1.1.1"])
    db.add(row)
    db.flush()
    snapshot(db, row, created_by="tester", remark="创建")
    assert db.query(LookupListVersion).count() == 1

    row.values = json.dumps(["1.1.1.1", "2.2.2.2"])
    row.version = 2
    db.flush()
    snapshot(db, row, created_by="tester", remark="更新")
    assert db.query(LookupListVersion).count() == 2
    # 同版本重复快照不重复写入
    assert snapshot(db, row, created_by="tester") is None


def test_rollback_restores_values_and_creates_new_version():
    db = _db()
    row = _row(["1.1.1.1"])
    db.add(row)
    db.flush()
    snapshot(db, row, created_by="tester")
    row.values = json.dumps(["9.9.9.9"])
    row.version = 2
    db.flush()
    snapshot(db, row, created_by="tester")

    target = rollback(db, row, 1, created_by="tester", remark="回滚至 v1")
    assert target is not None
    assert json.loads(row.values) == ["1.1.1.1"]
    assert row.version == 3
    versions = db.query(LookupListVersion).order_by(LookupListVersion.version_no).all()
    assert [v.version_no for v in versions] == [1, 2, 3]


def test_baseline_for_legacy_row():
    db = _db()
    row = _row(["3.3.3.3"], version=5)
    db.add(row)
    db.flush()
    ensure_baseline(db, row, created_by="system")
    ensure_baseline(db, row, created_by="system")
    versions = db.query(LookupListVersion).all()
    assert len(versions) == 1
    assert versions[0].version_no == 5


def test_rollback_missing_version_returns_none():
    db = _db()
    row = _row(["1.1.1.1"])
    db.add(row)
    db.flush()
    snapshot(db, row, created_by="tester")
    assert rollback(db, row, 99, created_by="tester") is None


def test_rollback_keeps_current_name():
    db = _db()
    row = _row(["1.1.1.1"])
    db.add(row)
    db.flush()
    snapshot(db, row, created_by="tester")
    row.name = "renamed_ips"
    row.version = 2
    db.flush()
    snapshot(db, row, created_by="tester")
    rollback(db, row, 1, created_by="tester")
    assert row.name == "renamed_ips"
