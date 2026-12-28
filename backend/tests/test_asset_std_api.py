"""统一清洗公共表接口与清洗任务测试（内存 SQLite）。

覆盖：未登录不能查、summary 原始表与公共表对账、按 source_code + source_id 回查、
清洗派发与状态、重跑行数不变、跳过空名称、失败不留半张表。
"""
import inspect
import os
import sys
import threading
from datetime import timedelta
from importlib import import_module
from unittest import mock

from celery.canvas import Signature

sys.path.insert(
    0,
    "/app" if os.path.isdir("/app") else os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
)

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import JSON, BigInteger, Integer, create_engine, event
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.v1 import asset_std as asset_std_api
from app.api.v1.asset_std import router as std_router
from celery.exceptions import Retry
from app.core import asset_std_clean
from app.core.asset_pool_status import sync_pool_inbound_status
from app.core.timezone import beijing_now
from app.database import Base, get_db
from app.dependencies import get_current_user
from app.models.audit_log import AuditLog
from app.models.device import Device
from app.models.foeye3_host import Foeye3HostAsset
from app.models.foeye3_service import Foeye3ServiceAsset
from app.models.asset_v7 import AssetDiscoveryMark, NetworkSegment
from app.models.department_asset import DepartmentAsset
from app.models.govcloud_asset import GovCloudImportBatch
from app.models.jiaotu_asset_item import JiaotuAssetItem
from app.models.jiaotu_host import JiaotuHostAsset
from app.models.qingteng_asset_item import QingtengAssetItem
from app.models.qingteng_component import QingtengComponentAsset
from app.models.qingteng_host import QingtengHostAsset
from app.models.std_asset import StdAssetComponent, StdAssetHost, StdAssetItem, StdAssetSurface
from app.models.tianqing_endpoint import TianqingEndpointAsset
from app.models.tianqing_software import TianqingSoftwareAsset
from app.models.user import User
from app.tasks import asset_std_clean_tasks

_TABLES = [
    GovCloudImportBatch.__table__,
    AuditLog.__table__,
    Device.__table__,
    QingtengHostAsset.__table__, JiaotuHostAsset.__table__, TianqingEndpointAsset.__table__,
    QingtengComponentAsset.__table__, TianqingSoftwareAsset.__table__, JiaotuAssetItem.__table__,
    QingtengAssetItem.__table__, Foeye3HostAsset.__table__, Foeye3ServiceAsset.__table__,
    StdAssetHost.__table__, StdAssetComponent.__table__, StdAssetItem.__table__, StdAssetSurface.__table__,
    DepartmentAsset.__table__, AssetDiscoveryMark.__table__, NetworkSegment.__table__,
]

_engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
_SessionLocal = sessionmaker(bind=_engine, autoflush=False, autocommit=False)

_app = FastAPI()
_app.include_router(std_router)


@pytest.fixture(autouse=True)
def _reset_tables(tmp_path):
    global _engine, _SessionLocal
    # 每个测试用独立的 SQLite 文件库：并发测试里多个线程各用各的连接
    _engine = create_engine(
        f"sqlite:///{tmp_path / 'std_test.db'}",
        connect_args={"check_same_thread": False, "timeout": 30},
    )

    @event.listens_for(_engine, "connect")
    def _set_wal(dbapi_connection, _record):
        dbapi_connection.execute("PRAGMA journal_mode=WAL")
        dbapi_connection.create_function(
            "split_part", 3,
            lambda value, delimiter, index: (
                str(value).split(delimiter)[int(index) - 1]
                if value is not None and 0 <= int(index) - 1 < len(str(value).split(delimiter))
                else ""
            ),
        )

    _SessionLocal = sessionmaker(bind=_engine, autoflush=False, autocommit=False)
    # SQLite 渲染不了 PostgreSQL 的 JSONB，建表期间把这些列临时按普通 JSON 处理
    swapped = [(column, column.type) for table in _TABLES for column in table.columns
               if isinstance(column.type, (JSONB, BigInteger, ARRAY))]
    for column, _ in swapped:
        # SQLite 的自增主键只认 INTEGER，公共表的 BIGSERIAL 主键在测试里按 INTEGER 建表
        column.type = Integer() if isinstance(column.type, BigInteger) else JSON()
    try:
        Base.metadata.drop_all(_engine, tables=_TABLES)
        Base.metadata.create_all(_engine, tables=_TABLES)
        yield
    finally:
        for column, original_type in swapped:
            column.type = original_type


def _client(user=None) -> TestClient:
    def _override_db():
        db = _SessionLocal()
        try:
            yield db
        finally:
            db.close()

    _app.dependency_overrides[get_db] = _override_db
    # user=None 表示不覆盖登录依赖，模拟未登录
    _app.dependency_overrides.pop(get_current_user, None)
    if user is not None:
        _app.dependency_overrides[get_current_user] = lambda: user
    return TestClient(_app)


def _admin() -> User:
    return User(username="admin", password_hash="x", role="admin", is_active=True, data_scope_all=True)


def _seed(db):
    # 原始表：青藤主机 1 台；椒图明细 3 条（安装包、数据库进组件，账号进明细）；测绘 IP、端口各 1 条
    db.add(QingtengHostAsset(id=1, source_id="1:agent-a", agent_id="agent-a", hostname="h1", display_ip="10.0.0.1"))
    db.add(JiaotuAssetItem(id=1, source_id="2:pkg", module="install_package", name="nginx"))
    db.add(JiaotuAssetItem(id=2, source_id="2:db", module="database", name="mysql", port=3306))
    db.add(JiaotuAssetItem(id=3, source_id="2:acc", module="account", name="root"))
    db.add(Foeye3HostAsset(id=1, source_id="4:10.0.0.9", ip="10.0.0.9", state=1))
    db.add(Foeye3ServiceAsset(id=1, source_id="4:10.0.0.9:443:tcp", ip="10.0.0.9", port=443, protocol="tcp"))
    # 公共表：故意少洗一条椒图安装包、整张测绘表为空
    db.add(StdAssetHost(id=1, source_code="QT", source_id="1:agent-a", device_id=1, host_key="agent-a", asset_type="server"))
    db.add(StdAssetComponent(id=1, source_code="JT", source_id="2:db", device_id=2, host_key="u", component_kind="database", name="mysql", name_norm="mysql"))
    db.add(StdAssetItem(id=1, source_code="JT", source_id="2:acc", device_id=2, host_key="u", item_kind="account", name="root", name_norm="root"))
    db.commit()


def test_unauthenticated_cannot_query():
    client = _client()
    assert client.get("/asset/v7/std/summary").status_code == 401
    assert client.get("/asset/v7/std/hosts").status_code == 401
    assert client.get("/asset/v7/std/by-source", params={"source_code": "QT", "source_id": "x"}).status_code == 401


def test_summary_reconciles_raw_and_std_counts():
    db = _SessionLocal()
    _seed(db)
    db.close()
    body = _client(_admin()).get("/asset/v7/std/summary").json()
    tables = body["tables"]
    assert set(tables) == {"host", "component", "item", "surface"}

    assert tables["host"]["raw_by_table"] == {"qingteng_hosts": 1, "jiaotu_hosts": 0, "tianqing_endpoints": 0}
    assert (tables["host"]["std"], tables["host"]["raw"], tables["host"]["diff"]) == (1, 1, 0)
    assert tables["host"]["by_source"] == {"QT": 1}

    assert tables["component"]["raw_by_table"] == {
        "qingteng_components": 0, "tianqing_software": 0, "jiaotu_asset_items.component": 2}
    assert (tables["component"]["std"], tables["component"]["raw"], tables["component"]["diff"]) == (1, 2, 1)

    assert tables["item"]["raw_by_table"] == {"qingteng_asset_items": 0, "jiaotu_asset_items.item": 1}
    assert (tables["item"]["std"], tables["item"]["diff"]) == (1, 0)

    assert tables["surface"]["raw_by_table"] == {"foeye3_hosts": 1, "foeye3_services": 1}
    assert (tables["surface"]["std"], tables["surface"]["raw"], tables["surface"]["diff"]) == (0, 2, 2)


def test_by_source_returns_record_and_table():
    db = _SessionLocal()
    _seed(db)
    db.close()
    client = _client(_admin())
    body = client.get("/asset/v7/std/by-source", params={"source_code": "jt", "source_id": "2:db"}).json()
    assert body["table"] == "component"
    assert body["record"]["name"] == "mysql"
    assert body["record"]["component_kind"] == "database"

    body = client.get("/asset/v7/std/by-source", params={"source_code": "QT", "source_id": "1:agent-a"}).json()
    assert body["table"] == "host"
    assert body["record"]["host_key"] == "agent-a"

    assert client.get("/asset/v7/std/by-source", params={"source_code": "JT", "source_id": "2:pkg"}).status_code == 404
    assert client.get("/asset/v7/std/by-source", params={"source_code": "", "source_id": "x"}).status_code == 422


def test_lists_paginate_with_page_size_cap():
    db = _SessionLocal()
    _seed(db)
    db.close()
    client = _client(_admin())
    body = client.get("/asset/v7/std/components").json()
    assert (body["total"], body["page"], body["page_size"], len(body["items"])) == (1, 1, 20, 1)
    assert client.get("/asset/v7/std/components", params={"page_size": 201}).status_code == 422
    assert client.get("/asset/v7/std/components", params={"page_size": 200}).json()["page_size"] == 200
    assert client.get("/asset/v7/std/items", params={"item_kind": "account"}).json()["total"] == 1
    assert client.get("/asset/v7/std/items", params={"item_kind": "process"}).json()["total"] == 0


def test_host_lists_filter_by_source_type_and_keyword():
    db = _SessionLocal()
    _seed(db)
    db.add(StdAssetHost(id=2, source_code="TQ", source_id="3:pc-b", device_id=3, host_key="pc-b",
                        asset_type="terminal", ip="10.0.0.2", mac="AA:BB:CC:DD:EE:FF"))
    db.commit()
    db.close()
    client = _client(_admin())
    path = "/asset/v7/std/hosts"

    assert client.get(path).json()["total"] == 2
    assert client.get(path, params={"asset_type": "terminal"}).json()["total"] == 1
    assert client.get(path, params={"asset_type": "server"}).json()["total"] == 1
    assert client.get(path, params={"source_code": "tq"}).json()["total"] == 1
    # 来源、类型、关键字可以叠加
    assert client.get(path, params={"source_code": "TQ", "asset_type": "terminal", "q": "10.0.0.2"}).json()["total"] == 1
    assert client.get(path, params={"source_code": "TQ", "asset_type": "server"}).json()["total"] == 0
    # 组件、明细没有 MAC 列
    assert "mac" not in client.get("/asset/v7/std/components").json()["items"][0]


# ============================================================================
# 清洗：能跑完、能重跑、失败不留半张表
# ============================================================================

def _raw_counts(db) -> dict:
    return {
        model.__tablename__: db.query(model).count()
        for model in (QingtengHostAsset, JiaotuHostAsset, TianqingEndpointAsset, QingtengComponentAsset,
                      TianqingSoftwareAsset, JiaotuAssetItem, QingtengAssetItem, Foeye3HostAsset,
                      Foeye3ServiceAsset)
    }


def _std_counts(db) -> dict:
    return {
        "host": db.query(StdAssetHost).count(),
        "component": db.query(StdAssetComponent).count(),
        "item": db.query(StdAssetItem).count(),
        "surface": db.query(StdAssetSurface).count(),
    }


def _seed_for_clean(db):
    """原始表 5 条有效行 + 2 条应跳过的行（组件名称为空、测绘 IP 为空）。"""
    db.add(QingtengHostAsset(id=1, source_id="1:agent-a", agent_id="agent-a", hostname="h1", display_ip="10.0.0.1"))
    db.add(JiaotuAssetItem(id=1, source_id="2:pkg", module="install_package", name=""))
    db.add(JiaotuAssetItem(id=2, source_id="2:db", module="database", name="mysql", port=3306))
    db.add(JiaotuAssetItem(id=3, source_id="2:acc", module="account", name="root"))
    db.add(Foeye3HostAsset(id=1, source_id="4:", ip="", state=1))
    db.add(Foeye3HostAsset(id=2, source_id="4:10.0.0.9", ip="10.0.0.9", state=0, mac="fa:16:3e:50:00:01"))
    db.add(Foeye3ServiceAsset(id=1, source_id="4:10.0.0.9:443:tcp", ip="10.0.0.9", port=443, protocol="tcp"))
    # 上一次清洗留下的旧行，重洗后应被清掉
    db.add(StdAssetHost(id=1, source_code="QT", source_id="1:stale", device_id=1, host_key="stale", asset_type="server"))
    db.commit()


EXPECTED_CLEAN_TABLES = {
    "host": {"written": 1, "skipped": 0},
    "component": {"written": 1, "skipped": 1},
    "item": {"written": 1, "skipped": 0},
    "surface": {"written": 2, "skipped": 1},
}


def test_clean_twice_keeps_counts_skips_empty_rows_and_leaves_raw_untouched():
    db = _SessionLocal()
    _seed_for_clean(db)
    raw_before = _raw_counts(db)
    seen = []

    first = asset_std_clean.clean_std_assets(db, on_table_start=seen.append)
    counts_first = _std_counts(db)
    second = asset_std_clean.clean_std_assets(db)

    assert first["tables"] == EXPECTED_CLEAN_TABLES
    assert first["skipped"] == 2
    assert second["tables"] == EXPECTED_CLEAN_TABLES
    assert _std_counts(db) == counts_first == {"host": 1, "component": 1, "item": 1, "surface": 2}
    # 旧的残留行被清掉
    assert db.query(StdAssetHost).one().source_id == "1:agent-a"
    # 测绘端口行继承了 IP 行的状态和 MAC
    service = db.query(StdAssetSurface).filter_by(surface_kind="service").one()
    ip_row = db.query(StdAssetSurface).filter_by(surface_kind="ip").one()
    assert ip_row.mac == "fa:16:3e:50:00:01"
    assert service.state == "offline"
    assert service.mac == "fa:16:3e:50:00:01"
    # 清洗不改原始表行数
    assert _raw_counts(db) == raw_before
    # 每洗一张表前都回调一次，顺序固定
    assert seen == ["host", "component", "item", "surface"]
    db.close()


def _break_item_table(monkeypatch):
    """让明细表在第 2 行写入后出错，用来验证中途失败会整表回滚。"""
    original = asset_std_clean.map_qingteng_item

    def flaky(row):
        if row.name == "boom":
            raise RuntimeError("disk full")
        return original(row)

    monkeypatch.setattr(
        asset_std_clean, "CLEAN_SPECS",
        {**asset_std_clean.CLEAN_SPECS, "item": [(QingtengAssetItem, None, flaky)]},
    )
    # 每行一次批量插入，确保出错前已经有行写进事务
    monkeypatch.setattr(asset_std_clean, "BATCH_SIZE", 1)


def test_clean_failure_rolls_back_failed_table_and_keeps_completed_tables(monkeypatch):
    db = _SessionLocal()
    _seed_for_clean(db)
    db.add(QingtengAssetItem(id=1, source_id="1:a", module="account", agent_id="a", display_ip="10.0.0.1", name="ok"))
    db.add(QingtengAssetItem(id=2, source_id="1:b", module="account", agent_id="a", display_ip="10.0.0.1", name="boom"))
    db.add(StdAssetItem(id=1, source_code="JT", source_id="2:old", device_id=2, host_key="u", item_kind="account",
                        name="old", name_norm="old"))
    db.commit()
    _break_item_table(monkeypatch)

    with pytest.raises(asset_std_clean.StdCleanError) as exc_info:
        asset_std_clean.clean_std_assets(db)

    error = exc_info.value
    assert error.table == "item"
    assert "disk full" in error.reason
    assert error.completed["host"] == {"written": 1, "skipped": 0}
    # 失败前已提交的表保留新结果
    assert db.query(StdAssetHost).one().source_id == "1:agent-a"
    assert db.query(StdAssetComponent).count() == 1
    # 失败的明细表整表回滚：既没有半截新数据，也还是清洗前的内容
    assert [row.name for row in db.query(StdAssetItem)] == ["old"]
    # 没轮到的测绘表不受影响
    assert db.query(StdAssetSurface).count() == 0
    db.close()


def _pending_batch(db) -> GovCloudImportBatch:
    batch = GovCloudImportBatch(
        resource_type=asset_std_clean_tasks.STD_CLEAN_RESOURCE_TYPE, status="pending", phase="排队中",
        percent=0, created_at=beijing_now(),
    )
    db.add(batch)
    db.commit()
    return batch


@pytest.fixture
def task_db(monkeypatch):
    monkeypatch.setattr(asset_std_clean_tasks, "SessionLocal", _SessionLocal)


def test_task_success_then_refuses_finished_batch(task_db):
    db = _SessionLocal()
    _seed_for_clean(db)
    batch = _pending_batch(db)
    batch_id = batch.id
    db.close()

    result = asset_std_clean_tasks.clean_std_assets_task(batch_id, 1)

    assert result["status"] == "success"
    assert result["tables"] == EXPECTED_CLEAN_TABLES
    db = _SessionLocal()
    saved = db.query(GovCloudImportBatch).filter_by(id=batch_id).one()
    assert (saved.status, saved.phase, saved.percent) == ("success", "清洗完成", 100)
    assert saved.stats["tables"] == EXPECTED_CLEAN_TABLES
    assert saved.stats["skipped"] == 2
    assert saved.stats["current_table"] is None
    assert saved.stats["started_at"] and saved.stats["finished_at"] and saved.stats["duration_ms"] >= 0
    assert saved.note == ""
    db.close()
    # 同一批次不会再执行，避免同一时间跑两份
    assert asset_std_clean_tasks.clean_std_assets_task(batch_id, 1)["status"] == "skipped"


def test_task_failure_marks_batch_failed_with_reason(task_db, monkeypatch):
    db = _SessionLocal()
    _seed_for_clean(db)
    db.add(QingtengAssetItem(id=1, source_id="1:a", module="account", agent_id="a", display_ip="10.0.0.1", name="ok"))
    db.add(QingtengAssetItem(id=2, source_id="1:b", module="account", agent_id="a", display_ip="10.0.0.1", name="boom"))
    batch = _pending_batch(db)
    batch_id = batch.id
    db.close()
    _break_item_table(monkeypatch)

    result = asset_std_clean_tasks.clean_std_assets_task(batch_id, 1)

    assert result["status"] == "failed"
    db = _SessionLocal()
    saved = db.query(GovCloudImportBatch).filter_by(id=batch_id).one()
    # 失败时状态是失败，不是成功
    assert (saved.status, saved.phase, saved.percent) == ("failed", "清洗失败", 100)
    assert "明细表清洗失败" in saved.note and "disk full" in saved.note
    assert saved.stats["failed_table"] == "item"
    assert set(saved.stats["tables"]) == {"host", "component"}
    db.close()


def test_task_unexpected_error_still_marks_batch_failed(task_db, monkeypatch):
    db = _SessionLocal()
    batch = _pending_batch(db)
    batch_id = batch.id
    db.close()

    def boom(*args, **kwargs):
        raise RuntimeError("worker crashed")

    monkeypatch.setattr(asset_std_clean_tasks, "clean_std_assets", boom)
    assert asset_std_clean_tasks.clean_std_assets_task(batch_id, 1)["status"] == "failed"

    db = _SessionLocal()
    saved = db.query(GovCloudImportBatch).filter_by(id=batch_id).one()
    assert saved.status == "failed" and "worker crashed" in saved.note
    db.close()


def test_clean_endpoint_dispatches_blocks_duplicates_and_reports_status(monkeypatch, task_db):
    db = _SessionLocal()
    _seed_for_clean(db)
    db.close()
    calls = []

    def fake_delay(batch_id, user_id):
        calls.append((batch_id, user_id))
        return type("AsyncResult", (), {"id": "task-1"})()

    monkeypatch.setattr(asset_std_api.clean_std_assets_task, "delay", fake_delay)
    client = _client(_admin())

    before = client.get("/asset/v7/std/clean/status").json()
    assert before == {"batch_id": None, "running": False, "status": "never", "current_table": None,
                      "tables": {}, "skipped": 0, "error": ""}

    started = client.post("/asset/v7/std/clean")
    assert started.status_code == 202
    body = started.json()
    assert (body["batch_id"], body["task_id"], body["status"]) == (1, "task-1", "pending")
    assert len(calls) == 1 and calls[0][0] == 1
    assert client.post("/asset/v7/std/clean").status_code == 409

    running = client.get("/asset/v7/std/clean/status").json()
    assert (running["running"], running["status"], running["batch_id"]) == (True, "pending", 1)

    asset_std_clean_tasks.clean_std_assets_task(1, 1)
    done = client.get("/asset/v7/std/clean/status").json()
    assert (done["running"], done["status"], done["current_table"], done["error"]) == (False, "success", None, "")
    assert done["tables"] == EXPECTED_CLEAN_TABLES
    assert done["skipped"] == 2
    # 上次结果留着，下一次触发不受影响
    assert client.post("/asset/v7/std/clean").status_code == 202


def test_clean_endpoint_dispatch_failure_returns_503_and_marks_batch_failed(monkeypatch):
    def bad_delay(batch_id, user_id):
        raise RuntimeError("broker down")

    monkeypatch.setattr(asset_std_api.clean_std_assets_task, "delay", bad_delay)
    client = _client(_admin())

    response = client.post("/asset/v7/std/clean")
    assert response.status_code == 503
    status = client.get("/asset/v7/std/clean/status").json()
    assert (status["running"], status["status"]) == (False, "failed")
    assert "派发失败" in status["error"]


def test_stale_running_batch_is_marked_failed_and_no_longer_blocks(task_db, monkeypatch):
    # 只验证「失效批次不再占名额」，不真的派发任务
    dispatched = []
    monkeypatch.setattr(
        asset_std_api.clean_std_assets_task, "delay",
        lambda batch_id, user_id: dispatched.append(batch_id) or type("AsyncResult", (), {"id": "task-2"})(),
    )
    db = _SessionLocal()
    _seed_for_clean(db)
    stale = _pending_batch(db)
    stale.status = "running"
    stale.phase = "清洗组件表"
    stale.created_at = beijing_now() - asset_std_clean_tasks.STALE_AFTER - timedelta(minutes=1)
    db.commit()
    db.close()

    client = _client(_admin())
    status = client.get("/asset/v7/std/clean/status").json()
    assert (status["running"], status["status"]) == (False, "failed")
    assert "超过 2 小时" in status["error"]
    # 失效批次不再占用「同一时间只允许一个清洗任务」的名额
    assert client.post("/asset/v7/std/clean").status_code == 202
    assert dispatched == [2]
    # 新批次在跑时仍然拒绝重复触发
    assert client.post("/asset/v7/std/clean").status_code == 409


def test_clean_endpoint_requires_edit_permission():
    db = _SessionLocal()
    db.close()
    viewer = User(username="viewer", password_hash="x", role="viewer", is_active=True)
    assert _client(viewer).post("/asset/v7/std/clean").status_code == 403
    assert _client().post("/asset/v7/std/clean").status_code == 401


def _trigger_concurrently(monkeypatch, threads: int = 6) -> list:
    """多个线程在同一时刻调用派发接口，返回各线程的结果（状态码）。"""
    dispatched = []

    def fake_delay(batch_id, user_id):
        dispatched.append(batch_id)
        return type("AsyncResult", (), {"id": f"task-{batch_id}"})()

    monkeypatch.setattr(asset_std_api.clean_std_assets_task, "delay", fake_delay)
    start = threading.Barrier(threads)
    outcomes = []

    def worker():
        db = _SessionLocal()
        try:
            start.wait(timeout=10)
            asset_std_api.start_clean(request=None, db=db, user=_admin())
            outcomes.append(202)
        except HTTPException as exc:
            outcomes.append(exc.status_code)
        finally:
            db.close()

    workers = [threading.Thread(target=worker) for _ in range(threads)]
    for thread in workers:
        thread.start()
    for thread in workers:
        thread.join(timeout=30)
    return outcomes


def test_concurrent_triggers_create_one_batch_and_dispatch_one_task(monkeypatch):
    db = _SessionLocal()
    _seed_for_clean(db)
    db.close()

    outcomes = _trigger_concurrently(monkeypatch, threads=6)

    # 6 个同时到达的请求：只有一个新建批次并派发，其余都被告知正在清洗
    assert outcomes.count(202) == 1
    assert outcomes.count(409) == 5
    db = _SessionLocal()
    assert db.query(GovCloudImportBatch).filter_by(
        resource_type=asset_std_clean_tasks.STD_CLEAN_RESOURCE_TYPE).count() == 1
    db.close()


def test_same_batch_delivered_twice_runs_only_once(task_db, monkeypatch):
    db = _SessionLocal()
    _seed_for_clean(db)
    batch = _pending_batch(db)
    batch_id = batch.id
    db.close()
    runs = []

    def run():
        runs.append(asset_std_clean_tasks.clean_std_assets_task(batch_id, 1)["status"])

    workers = [threading.Thread(target=run) for _ in range(2)]
    for thread in workers:
        thread.start()
    for thread in workers:
        thread.join(timeout=30)

    # 同一批次被投递两次：只有一份清洗真正执行，另一份被跳过
    assert sorted(runs) == ["skipped", "success"]


def test_claim_clean_batch_is_atomic(task_db):
    db = _SessionLocal()
    batch = _pending_batch(db)
    batch_id = batch.id
    db.close()
    assert asset_std_clean_tasks.claim_clean_batch(_SessionLocal(), batch_id) is True
    assert asset_std_clean_tasks.claim_clean_batch(_SessionLocal(), batch_id) is False
    assert asset_std_clean_tasks.claim_clean_batch(_SessionLocal(), 999999) is False


# ============================================================================
# 第 5 步：只清洗指定表、排队等待、同步成功后派发
# ============================================================================

def _requested_batch(db, tables, *, status="pending") -> GovCloudImportBatch:
    batch = GovCloudImportBatch(
        resource_type=asset_std_clean_tasks.STD_CLEAN_RESOURCE_TYPE, status=status, phase="",
        percent=0, created_at=beijing_now(),
        stats={"requested_tables": tables, "trigger": "sync:test"},
    )
    db.add(batch)
    db.commit()
    return batch


def test_clean_only_requested_tables_leaves_others_untouched():
    db = _SessionLocal()
    _seed_for_clean(db)
    # 其他三张表里的旧行不应该被动到
    db.add(StdAssetComponent(id=1, source_code="QT", source_id="old-c", device_id=1, host_key="u",
                             component_kind="jar", name="old", name_norm="old"))
    db.add(StdAssetItem(id=1, source_code="QT", source_id="old-i", device_id=1, host_key="u",
                        item_kind="port", name="old", name_norm="old"))
    db.add(StdAssetSurface(id=1, source_code="FY", source_id="old-s", device_id=4, surface_kind="ip",
                           ip="10.9.9.9"))
    db.commit()
    db.close()

    result = asset_std_clean.clean_std_assets(db, tables=["host"])

    assert list(result["tables"]) == ["host"]
    assert result["tables"]["host"] == {"written": 1, "skipped": 0}
    assert [(r.source_id, r.name) for r in db.query(StdAssetComponent)] == [("old-c", "old")]
    assert [(r.source_id, r.name) for r in db.query(StdAssetItem)] == [("old-i", "old")]
    assert [r.source_id for r in db.query(StdAssetSurface)] == ["old-s"]
    # 指定表的顺序不影响清洗顺序，始终按固定顺序执行
    seen = []
    asset_std_clean.clean_std_assets(db, tables=["surface", "host"], on_table_start=seen.append)
    assert seen == ["host", "surface"]
    with pytest.raises(ValueError):
        asset_std_clean.clean_std_assets(db, tables=["no_such_table"])
    db.close()


def test_task_cleans_only_tables_requested_on_batch(task_db):
    db = _SessionLocal()
    _seed_for_clean(db)
    batch = _requested_batch(db, ["component", "item"])
    batch_id = batch.id
    db.close()

    result = asset_std_clean_tasks.clean_std_assets_task(batch_id, 1)

    assert result["status"] == "success"
    assert result["tables"] == {
        "component": {"written": 1, "skipped": 1}, "item": {"written": 1, "skipped": 0}}
    db = _SessionLocal()
    # 没在清洗范围内的主机表原样保留（_seed_for_clean 留下的旧行）
    assert [r.source_id for r in db.query(StdAssetHost)] == ["1:stale"]
    saved = db.query(GovCloudImportBatch).filter_by(id=batch_id).one()
    assert saved.status == "success" and saved.stats["requested_tables"] == ["component", "item"]
    assert saved.stats["trigger"] == "sync:test"
    db.close()


def test_task_waits_while_another_clean_is_running(task_db):
    db = _SessionLocal()
    _seed_for_clean(db)
    running = _requested_batch(db, ["host"], status="running")
    waiting = _requested_batch(db, ["host"])
    (running_id, waiting_id) = (running.id, waiting.id)
    db.close()

    # 另一个清洗在跑：不并行执行，排队等待
    with pytest.raises(Retry):
        asset_std_clean_tasks.clean_std_assets_task(waiting_id, 1)
    db = _SessionLocal()
    waiting = db.query(GovCloudImportBatch).filter_by(id=waiting_id).one()
    assert (waiting.status, waiting.phase) == ("pending", f"等待清洗批次 {running_id} 完成")
    assert db.query(StdAssetHost).filter_by(source_id="1:agent-a").count() == 0
    db.close()

    # 另一个清洗结束后，本批次开始执行并成功
    db = _SessionLocal()
    db.query(GovCloudImportBatch).filter_by(id=running_id).one().status = "success"
    db.commit()
    db.close()
    assert asset_std_clean_tasks.clean_std_assets_task(waiting_id, 1)["status"] == "success"


def test_task_gives_up_waiting_after_max_retries(task_db, monkeypatch):
    db = _SessionLocal()
    _requested_batch(db, ["host"], status="running")
    waiting = _requested_batch(db, ["host"])
    waiting_id = waiting.id
    db.close()
    monkeypatch.setattr(asset_std_clean_tasks, "WAIT_MAX_RETRIES", 0)

    result = asset_std_clean_tasks.clean_std_assets_task(waiting_id, 1)

    assert result["status"] == "failed"
    db = _SessionLocal()
    saved = db.query(GovCloudImportBatch).filter_by(id=waiting_id).one()
    assert (saved.status, saved.phase) == ("failed", "清洗失败")
    assert "等待其他清洗任务结束超时" in saved.note
    db.close()


def _waiting_batch_behind_running_clean() -> int:
    """造一个「已有清洗在跑、新批次排队」的局面，返回排队批次的 ID。"""
    db = _SessionLocal()
    _requested_batch(db, ["host"], status="running")
    waiting_id = _requested_batch(db, ["component"]).id
    db.close()
    return waiting_id


def _call_like_worker(task, args, *, retries):
    """按 worker 的方式执行任务，``retries`` 是这个任务已经重试过多少次。

    和 worker 一样：会检查任务的重试上限；重试时不是就地循环执行，而是
    重新投递（这里把重新投递替换成空记录，测试不连接任务队列）。
    """
    published = []
    task.push_request(id="worker-style", retries=retries, is_eager=False, called_directly=False)
    try:
        with mock.patch.object(Signature, "apply_async", lambda self, *a, **k: published.append(self)):
            return task.run(*args), published
    finally:
        task.pop_request()


def test_clean_task_has_no_celery_retry_limit():
    """排队等待不能被 Celery 默认的 3 次重试提前判失败：任务自身不设重试上限，等待时长由 WAIT_MAX_RETRIES 控制。"""
    assert asset_std_clean_tasks.clean_std_assets_task.max_retries is None


@pytest.mark.parametrize("retries_so_far", [3, 100, asset_std_clean_tasks.WAIT_MAX_RETRIES - 1])
def test_waiting_clean_survives_worker_retry_limit(task_db, retries_so_far):
    """按 worker 的方式带上已重试次数调用任务：超过 Celery 默认的 3 次之后仍然继续等待，不判失败。"""
    waiting_id = _waiting_batch_behind_running_clean()
    task = asset_std_clean_tasks.clean_std_assets_task

    # 重试上限不够时这里不会抛 Retry，而是返回 failed
    with pytest.raises(Retry):
        _call_like_worker(task, (waiting_id, 1), retries=retries_so_far)

    db = _SessionLocal()
    saved = db.query(GovCloudImportBatch).filter_by(id=waiting_id).one()
    # 批次仍在排队等待，没有被判失败
    assert saved.status == "pending"
    assert saved.phase.startswith("等待清洗批次")
    db.close()


def test_waiting_clean_fails_only_after_two_hour_limit(task_db):
    """已重试次数到达 2 小时上限时才按失败处理，并写明原因。"""
    waiting_id = _waiting_batch_behind_running_clean()
    task = asset_std_clean_tasks.clean_std_assets_task

    (result, published) = _call_like_worker(task, (waiting_id, 1), retries=asset_std_clean_tasks.WAIT_MAX_RETRIES)

    assert result["status"] == "failed"
    assert "超时" in result["error"]
    assert published == []
    db = _SessionLocal()
    saved = db.query(GovCloudImportBatch).filter_by(id=waiting_id).one()
    assert (saved.status, saved.phase) == ("failed", "清洗失败")
    assert "等待其他清洗任务结束超时" in saved.note
    db.close()


def test_waiting_clean_runs_after_other_clean_finishes(task_db):
    """前面几次调用都在等待并重新投递，最后一次调用时另一个清洗已结束：本次执行并成功重洗对应的表。"""
    waiting_id = _waiting_batch_behind_running_clean()
    db = _SessionLocal()
    _seed_for_clean(db)
    db.close()
    task = asset_std_clean_tasks.clean_std_assets_task
    for retries_so_far in range(4):
        with pytest.raises(Retry):
            _call_like_worker(task, (waiting_id, 1), retries=retries_so_far)

    db = _SessionLocal()
    running = db.query(GovCloudImportBatch).filter_by(status="running").one()
    running.status = "success"
    db.commit()
    db.close()
    (result, published) = _call_like_worker(task, (waiting_id, 1), retries=4)

    assert result["status"] == "success"
    assert result["tables"] == {"component": {"written": 1, "skipped": 1}}
    assert published == []
    db = _SessionLocal()
    assert db.query(StdAssetComponent).count() == 1
    db.close()


def test_task_skips_batch_expired_while_waiting(task_db):
    db = _SessionLocal()
    batch = _requested_batch(db, ["host"], status="failed")
    batch.note = "清洗任务超过 2 小时未完成，已标记失败"
    batch_id = batch.id
    db.commit()
    db.close()
    # 等待期间被标记为失效的批次不再执行，也不会把它的失败原因覆盖掉
    assert asset_std_clean_tasks.clean_std_assets_task(batch_id, 1)["status"] == "skipped"
    db = _SessionLocal()
    saved = db.query(GovCloudImportBatch).filter_by(id=batch_id).one()
    assert saved.status == "failed" and "超过 2 小时" in saved.note
    db.close()


def test_dispatch_clean_after_sync_queues_behind_running_clean(task_db, monkeypatch):
    db = _SessionLocal()
    running = _requested_batch(db, ["host"], status="running")
    running_id = running.id
    db.close()
    dispatched = []
    monkeypatch.setattr(
        asset_std_clean_tasks.clean_std_assets_task, "delay",
        lambda batch_id, user_id: dispatched.append(batch_id) or type("R", (), {"id": "t"})(),
    )

    result = asset_std_clean_tasks.dispatch_clean_after_sync(
        ["host", "component", "item"], trigger="jiaotu_assets", user_id=7)

    # 已有清洗在跑时照样新建批次，排在后面执行；不抛异常
    assert result["status"] == "dispatched"
    assert result["tables"] == ["host", "component", "item"]
    assert dispatched == [result["batch_id"]]
    db = _SessionLocal()
    queued = db.query(GovCloudImportBatch).filter_by(id=result["batch_id"]).one()
    assert (queued.status, queued.phase) == ("pending", "等待其他清洗任务")
    assert queued.filename == "同步后清洗:jiaotu_assets"
    assert (queued.created_by, queued.stats["trigger"]) == (7, "jiaotu_assets")
    assert db.query(GovCloudImportBatch).filter_by(id=running_id).one().status == "running"
    db.close()


def test_dispatch_clean_after_sync_never_raises(task_db, monkeypatch):
    def bad_delay(batch_id, user_id):
        raise RuntimeError("broker down")

    monkeypatch.setattr(asset_std_clean_tasks.clean_std_assets_task, "delay", bad_delay)
    # 派发失败：批次置为失败，返回 failed，不向上抛，同步结果不受影响
    result = asset_std_clean_tasks.dispatch_clean_after_sync(["surface"], trigger="foeye3_assets")
    assert result["status"] == "failed"
    db = _SessionLocal()
    saved = db.query(GovCloudImportBatch).filter_by(id=result["batch_id"]).one()
    assert saved.status == "failed" and "派发失败" in saved.note
    db.close()
    # 建批次失败（比如传了不存在的表）：同样只返回 failed
    result = asset_std_clean_tasks.dispatch_clean_after_sync(["no_such_table"], trigger="x")
    assert result["status"] == "failed"


def test_clean_task_failure_is_recorded_separately_from_sync(task_db, monkeypatch):
    """同步成功后派发的清洗失败：清洗批次是失败，状态接口能看到原因，手工重跑可以成功。"""
    db = _SessionLocal()
    _seed_for_clean(db)
    db.add(QingtengAssetItem(id=1, source_id="1:a", module="account", agent_id="a", display_ip="10.0.0.1", name="ok"))
    db.add(QingtengAssetItem(id=2, source_id="1:b", module="account", agent_id="a", display_ip="10.0.0.1", name="boom"))
    db.commit()
    db.close()
    dispatched = []
    monkeypatch.setattr(
        asset_std_clean_tasks.clean_std_assets_task, "delay",
        lambda batch_id, user_id: dispatched.append(batch_id) or type("R", (), {"id": "t"})(),
    )
    original_specs, original_batch_size = asset_std_clean.CLEAN_SPECS, asset_std_clean.BATCH_SIZE
    _break_item_table(monkeypatch)

    result = asset_std_clean_tasks.dispatch_clean_after_sync(
        ["item"], trigger="qingteng_items", user_id=3)
    assert result["status"] == "dispatched"
    task_result = asset_std_clean_tasks.clean_std_assets_task(result["batch_id"], 3)
    assert task_result["status"] == "failed"

    client = _client(_admin())
    status = client.get("/asset/v7/std/clean/status").json()
    assert (status["running"], status["status"]) == (False, "failed")
    assert "明细表清洗失败" in status["error"] and "disk full" in status["error"]

    # 排查并修复问题后手工重跑：重新触发即可成功
    monkeypatch.setattr(asset_std_clean, "CLEAN_SPECS", original_specs)
    monkeypatch.setattr(asset_std_clean, "BATCH_SIZE", original_batch_size)
    assert client.post("/asset/v7/std/clean").status_code == 202
    assert asset_std_clean_tasks.clean_std_assets_task(dispatched[-1], 3)["status"] == "success"
    status = client.get("/asset/v7/std/clean/status").json()
    assert (status["status"], status["error"]) == ("success", "")
    assert set(status["tables"]) == {"host", "component", "item", "surface"}


# 同步入口 → 同步成功后应重洗的公共表
SYNC_HOOKS = {
    "app.tasks.govcloud_sync_tasks": 2,
    "app.tasks.qingteng_component_tasks": 2,
    "app.tasks.tianqing_software_tasks": 1,
    "app.tasks.foeye3_asset_tasks": 1,
    "app.tasks.jiaotu_asset_tasks": 2,
    "app.api.v1.govcloud": 2,
}


@pytest.mark.parametrize("module_name,expected_calls", SYNC_HOOKS.items())
def test_every_sync_entry_point_dispatches_clean(module_name, expected_calls):
    """每个同步入口在同步成功后都调用 dispatch_clean_after_sync。"""
    source = inspect.getsource(import_module(module_name))
    assert source.count("dispatch_clean_after_sync(") == expected_calls


def test_sync_task_dispatches_clean_for_its_tables_after_success(monkeypatch):
    """以天擎软件同步为例：同步成功后派发组件表清洗；同步失败则不派发。"""
    from app.models.device import Device
    from app.tasks import tianqing_software_tasks

    monkeypatch.setattr(tianqing_software_tasks, "SessionLocal", _SessionLocal)
    dispatched = []
    monkeypatch.setattr(
        asset_std_clean_tasks, "dispatch_clean_after_sync",
        lambda tables, *, trigger, user_id=0: dispatched.append((tables, trigger)),
    )

    def run_sync(status):
        db = _SessionLocal()
        db.query(GovCloudImportBatch).delete()
        db.query(Device).delete()
        db.add(Device(id=1, name="天擎", auth_type="tianqing", enabled=True))
        db.add(GovCloudImportBatch(
            id=1, resource_type="tianqing_software:1", status="pending", phase="", percent=0,
            created_at=beijing_now(),
        ))
        db.commit()
        db.close()
        monkeypatch.setattr(
            tianqing_software_tasks, "sync_device_software",
            lambda *args, **kwargs: {"device_id": 1, "status": status},
        )
        return tianqing_software_tasks.sync_tianqing_software([1], 5)

    assert run_sync("success") == {"results": [{"device_id": 1, "status": "success"}]}
    assert dispatched == [(["component"], "tianqing_software")]

    # 部分成功的同步也写了原始表，同样要重洗
    run_sync("partial")
    assert dispatched[-1] == (["component"], "tianqing_software")

    # 同步失败：不派发清洗
    before = len(dispatched)
    run_sync("failed")
    assert len(dispatched) == before


def test_flow_status_is_only_on_host_and_surface_ip_rows():
    # 主机行：清洗后有 IPv4 和真实 MAC 的才进入流转；缺 MAC 的行流转状态留空
    db = _SessionLocal()
    _seed(db)
    db.add(StdAssetHost(id=2, source_code="QT", source_id="1:agent-b", device_id=1, host_key="agent-b", ip="10.0.0.2", asset_type="server"))
    db.add(StdAssetHost(id=3, source_code="QT", source_id="1:agent-c", device_id=1, host_key="agent-c", ip="10.0.0.3",
                         mac="FA:16:3E:24:C3:E3", asset_type="server"))
    db.add(StdAssetSurface(id=1, source_code="FY", source_id="4:10.0.0.9", device_id=4, surface_kind="ip", ip="10.0.0.9", mac="FA:16:3E:24:C3:E3"))
    db.add(StdAssetSurface(id=2, source_code="FY", source_id="4:10.0.0.9:443:tcp", device_id=4, surface_kind="service", ip="10.0.0.9", mac="FA:16:3E:24:C3:E3"))
    db.commit()
    sync_pool_inbound_status(db)
    db.commit()
    db.close()
    client = _client(_admin())

    hosts = {r["source_id"]: r for r in client.get("/asset/v7/std/hosts").json()["items"]}
    assert hosts["1:agent-a"]["flow_status"] == ""
    assert hosts["1:agent-c"]["flow_status"] == "PENDING_CLAIM" and hosts["1:agent-c"]["flow_status_label"] == "待认领"
    assert hosts["1:agent-b"]["flow_status"] == "" and hosts["1:agent-b"]["flow_status_label"] == ""

    surfaces = {r["surface_kind"]: r for r in client.get("/asset/v7/std/surfaces").json()["items"]}
    assert surfaces["ip"]["flow_status"] == "PENDING_CLAIM"
    # 测绘端口行不进入流转，留空
    assert surfaces["service"]["flow_status"] == ""

    # 组件、明细没有流转状态
    for path in ("/asset/v7/std/components", "/asset/v7/std/items"):
        assert all("flow_status" not in r for r in client.get(path).json()["items"])


def test_stale_marks_do_not_show_flow_on_rows_outside_the_pool():
    # 标记表里即使留着旧记录，缺 MAC 的主机行和测绘端口行也不展示流转状态
    db = _SessionLocal()
    _seed(db)
    db.add(StdAssetHost(id=2, source_code="QT", source_id="1:agent-b", device_id=1, host_key="agent-b", ip="10.0.0.2", asset_type="server"))
    db.add(StdAssetSurface(id=2, source_code="FY", source_id="4:10.0.0.9:443:tcp", device_id=4, surface_kind="service", ip="10.0.0.9", mac="FA:16:3E:24:C3:E3"))
    db.add(AssetDiscoveryMark(discovery_key="QT:1:agent-b", source_code="QT", source_table="std_asset_host", source_record_id="1:agent-b", match_kind="NEW", version=1))
    db.add(AssetDiscoveryMark(discovery_key="FY:4:10.0.0.9:443:tcp", source_code="FY", source_table="std_asset_surface", source_record_id="4:10.0.0.9:443:tcp", match_kind="NEW", version=1))
    db.commit()
    db.close()
    client = _client(_admin())

    hosts = {r["source_id"]: r for r in client.get("/asset/v7/std/hosts").json()["items"]}
    assert hosts["1:agent-b"]["flow_status"] == "" and hosts["1:agent-b"]["flow_status_label"] == ""
    surfaces = {r["surface_kind"]: r for r in client.get("/asset/v7/std/surfaces").json()["items"]}
    assert surfaces["service"]["flow_status"] == "" and surfaces["service"]["flow_status_label"] == ""
