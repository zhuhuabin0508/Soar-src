"""认领池「已入库 / 未入库」状态回写的测试。

覆盖文档第 6 步的 4 组对照：非终端按 IP、终端按 IP+MAC、终端待补全记录走补 MAC、
不同来源报到同一身份算一条已入库；以及回写的触发时机（导入确认、人工选定 MAC、清洗完成）。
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
from app.core import asset_pool_status
from app.core.asset_mac import select_ledger_mac
from app.core.asset_pool_status import sync_pool_inbound_status
from app.database import Base
from app.models.asset_v7 import (
    AssetDiscoveryMark,
    AssetImportBatch,
    AssetImportDeptBinding,
    AssetImportRow,
    AssetSourceSyncState,
)
from app.models.audit_log import AuditLog
from app.models.department_asset import DepartmentAsset
from app.models.govcloud_asset import GovCloudImportBatch
from app.models.org_node import OrgNode
from app.models.std_asset import StdAssetHost, StdAssetSurface
from app.models.user import User
from app.tasks import asset_std_clean_tasks

_TABLES = [
    StdAssetHost.__table__, StdAssetSurface.__table__, DepartmentAsset.__table__,
    AssetDiscoveryMark.__table__, AssetSourceSyncState.__table__, GovCloudImportBatch.__table__,
    OrgNode.__table__, AssetImportBatch.__table__, AssetImportRow.__table__, AuditLog.__table__,
    AssetImportDeptBinding.__table__,
]
_DB = None


@pytest.fixture(autouse=True)
def db():
    global _DB
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)

    @event.listens_for(engine, "connect")
    def _register_pg_functions(dbapi_connection, _record):
        dbapi_connection.create_function("concat", -1, lambda *parts: "".join(str(p) for p in parts if p is not None))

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
    yield session
    _DB = None
    session.close()
    engine.dispose()
    for column, original_type in swapped:
        column.type = original_type


_SEQ = [0]


def _ledger(ip, category_l1="NETWORK", mac=None, lifecycle="IN_USE"):
    _SEQ[0] += 1
    asset = DepartmentAsset(
        asset_code=f"ZA-POOL-{_SEQ[0]:06d}", asset_name=f"台账-{ip}", ip=ip, mac=mac,
        category_l1=category_l1, lifecycle_status=lifecycle, review_status="APPROVED", version=1,
    )
    _DB.add(asset)
    _DB.commit()
    return asset


def _host(source, source_id, ip, mac, asset_type="server"):
    return StdAssetHost(source_code=source, source_id=source_id, device_id=1, host_key=source_id, ip=ip, mac=mac,
                        status="online", asset_type=asset_type)


def _surface(source_id, ip, mac):
    return StdAssetSurface(source_code="FY", source_id=source_id, device_id=2, surface_kind="ip", ip=ip,
                           mac=mac or "", extra={"mac": mac}, state="online")


def _status(source_code, source_id):
    """按接口读取一条认领池记录的状态（只读回写结果，不触发回写）。"""
    admin = User(username="admin", password_hash="x", role="admin", is_active=True, data_scope_all=True)
    result = asset_v7.list_discovery_pool(
        keyword="", source=source_code, claim_status="all", risk=None, asset_type=None, online_status=None,
        page=1, page_size=100, db=_DB, current=admin,
    )
    return next(item for item in result["items"] if item["discovery_key"] == f"{source_code}:{source_id}")


def test_non_terminal_matches_ledger_by_ip_and_all_sources_show_registered(db):
    asset = _ledger("10.0.0.1")
    db.add_all([_host("QT", "qt-1", "10.0.0.1", "AA:BB:CC:DD:EE:01"), _surface("fy-1", "10.0.0.1", "AA:BB:CC:DD:EE:09")])
    _DB.commit()
    # 回写前：未入库
    assert _status("QT", "qt-1")["pool_status"] == "UNCLAIMED"
    stats = sync_pool_inbound_status(db)
    _DB.commit()
    # 同一个 IP 的主机记录和测绘记录都对应到这一条台账记录
    assert stats["linked"] == 2 and stats["new_links"] == 2
    for code, sid in (("QT", "qt-1"), ("FY", "fy-1")):
        item = _status(code, sid)
        assert item["pool_status"] == "REGISTERED" and item["ledger_asset_code"] == asset.asset_code
    assert _DB.query(DepartmentAsset).count() == 1
    # 再次回写不重复写
    assert sync_pool_inbound_status(db)["new_links"] == 0


def test_terminal_matches_by_ip_and_mac_only(db):
    asset = _ledger("10.0.0.2", "TERMINAL", mac="AA:BB:CC:DD:EE:01")
    db.add_all([
        _host("TQ", "tq-same", "10.0.0.2", "aa-bb-cc-dd-ee-01", asset_type="terminal"),
        _host("TQ", "tq-other", "10.0.0.2", "AA:BB:CC:DD:EE:02", asset_type="terminal"),
        # 同一 IP 的主机记录不按终端规则匹配
        _host("QT", "qt-server", "10.0.0.2", "AA:BB:CC:DD:EE:01"),
    ])
    _DB.commit()
    sync_pool_inbound_status(db)
    _DB.commit()
    same = _status("TQ", "tq-same")
    assert same["pool_status"] == "REGISTERED" and same["ledger_asset_code"] == asset.asset_code
    assert _status("TQ", "tq-other")["pool_status"] == "UNCLAIMED"
    assert _status("QT", "qt-server")["pool_status"] == "UNCLAIMED"


def test_terminal_pending_record_absorbs_pool_rows_until_mac_completed(db):
    pending = _ledger("10.0.0.3", "TERMINAL", mac=None)
    pending.extra_fields = {"mac_pending": True}
    db.add_all([
        _host("TQ", "tq-a", "10.0.0.3", "AA:BB:CC:DD:EE:03", asset_type="terminal"),
        _host("TQ", "tq-b", "10.0.0.3", "AA:BB:CC:DD:EE:04", asset_type="terminal"),
    ])
    _DB.commit()
    sync_pool_inbound_status(db)
    _DB.commit()
    # 不另开一条认领：两条来源记录都对应到那条待补全记录，状态是「待补全MAC」
    assert _DB.query(DepartmentAsset).count() == 1
    for sid in ("tq-a", "tq-b"):
        item = _status("TQ", sid)
        assert item["pool_status"] == "MAC_PENDING" and item["ledger_asset_code"] == pending.asset_code
    # 人工选定 MAC 后回写：选定 MAC 的那条变为已入库，另一条仍是待补全
    select_ledger_mac(db, pending, "AA:BB:CC:DD:EE:03")
    sync_pool_inbound_status(db)
    _DB.commit()
    assert _status("TQ", "tq-a")["pool_status"] == "REGISTERED"
    assert _status("TQ", "tq-b")["pool_status"] == "UNCLAIMED"
    assert _status("TQ", "tq-b")["ledger_asset_code"] is None


def test_links_are_cleared_when_ledger_no_longer_matches(db):
    asset = _ledger("10.0.0.4")
    retired = _ledger("10.0.0.5", lifecycle="OUT_OF_USE")
    db.add_all([_host("QT", "qt-4", "10.0.0.4", "AA:BB:CC:DD:EE:01"),
                _host("QT", "qt-5", "10.0.0.5", "AA:BB:CC:DD:EE:01")])
    # 台账记录退库前已经建立的对应关系
    _DB.add(AssetDiscoveryMark(discovery_key="QT:qt-5", source_code="QT", source_table="std_asset_host",
                              source_record_id="qt-5", ledger_asset_id=retired.id, version=1))
    _DB.commit()
    sync_pool_inbound_status(db)
    _DB.commit()
    assert _status("QT", "qt-4")["pool_status"] == "REGISTERED"
    assert _status("QT", "qt-5")["pool_status"] == "OUT_OF_USE"
    # 台账记录改了 IP：对应关系解除，回到未入库
    asset.ip = "10.0.0.99"
    _DB.commit()
    stats = sync_pool_inbound_status(db)
    _DB.commit()
    assert stats["cleared_links"] == 1
    assert _status("QT", "qt-4")["pool_status"] == "UNCLAIMED"
    # 已退库的台账记录保留对应关系
    assert _status("QT", "qt-5")["pool_status"] == "OUT_OF_USE"
    assert retired.asset_code


def test_mac_pending_filter(db):
    _ledger("10.0.0.6", "TERMINAL", mac=None)
    _DB.add(_host("TQ", "tq-6", "10.0.0.6", "AA:BB:CC:DD:EE:06", asset_type="terminal"))
    _DB.commit()
    sync_pool_inbound_status(db)
    _DB.commit()
    admin = User(username="admin", password_hash="x", role="admin", is_active=True, data_scope_all=True)
    result = asset_v7.list_discovery_pool(
        keyword="", source=None, claim_status="mac_pending", risk=None, asset_type=None, online_status=None,
        page=1, page_size=20, db=_DB, current=admin,
    )
    assert [item["discovery_key"] for item in result["items"]] == ["TQ:tq-6"]
    assert result["items"][0]["claim_status_label"] == "待补全MAC"


def test_import_confirm_triggers_pool_status_writeback(monkeypatch):
    """导入确认后不需要打开页面，认领池状态已经回写。"""
    from types import SimpleNamespace

    from app.api.v1 import asset_v7_import as imp
    from app.models.asset_v7 import AssetImportBatch, AssetImportRow

    _DB.add(_host("QT", "qt-9", "10.0.0.9", "AA:BB:CC:DD:EE:91"))
    values = {
        "资产一级分类": "安全设备", "资产二级分类": "防火墙", "资产名称": "边界防火墙", "内网IP": "10.0.0.9",
        "互联网出口IP": "1.2.3.4", "应用运维单位/部门": "运维部", "应用运维单位运维负责人": "样例",
        "网络资产安全责任单位/部门": "运维部", "安全责任人": "样例",
    }
    # 部门绑定到节点 1，避开组织树匹配
    from app.models.org_node import OrgNode

    _DB.add(OrgNode(name="运维部", status="active"))
    _DB.commit()
    batch = AssetImportBatch(batch_no="IMP-POOL-0001", template_code="TPL-04", template_version=imp.TEMPLATE_VERSION,
                             file_name="pool.xlsx", file_size=1, file_hash="pool", operator_id=1,
                             started_at=imp.beijing_now(), status="VALIDATED")
    _DB.add(batch)
    _DB.flush()
    row = imp._build_rows(_DB, "TPL-04", imp.TEMPLATES["TPL-04"], {"IP资产信息": [{"row_no": 5, "values": values}]})[0]
    assert row["status"] == "VALID", row["error_message"]
    _DB.add(AssetImportRow(batch_id=batch.id, sheet_name="IP资产信息", row_no=5, raw_data=row["raw"],
                         normalized_data=row["normalized"], validation_status="VALID", row_key=row["row_key"]))
    _DB.commit()
    before = {m.discovery_key for m in _DB.query(AssetDiscoveryMark)}
    assert "QT:qt-9" not in before

    result = imp.confirm_import("IMP-POOL-0001", _DB, SimpleNamespace(id=1, username="tester"))

    assert result["pool_status"]["linked"] == 1
    assert _status("QT", "qt-9")["pool_status"] == "REGISTERED"


def test_clean_task_triggers_pool_status_writeback(monkeypatch):
    """清洗完成后自动回写：不需要打开页面，也不需要再跑同步。"""
    batch = GovCloudImportBatch(resource_type=asset_std_clean_tasks.STD_CLEAN_RESOURCE_TYPE, status="pending",
                                phase="排队中", percent=0, created_at=asset_std_clean_tasks.beijing_now())
    _DB.add(batch)
    _DB.commit()
    batch_id = batch.id
    _ledger("10.0.0.7")
    _DB.add(_host("QT", "qt-7", "10.0.0.7", "AA:BB:CC:DD:EE:01"))
    _DB.commit()
    # 清洗本身在这里不做事情（只验证触发时机），认领池数据保持上面种下的记录
    monkeypatch.setattr(asset_std_clean_tasks, "SessionLocal", sessionmaker(bind=_DB.get_bind()))
    monkeypatch.setattr(asset_std_clean_tasks, "clean_std_assets",
                        lambda *_args, **_kwargs: {"tables": {name: {"inserted": 0, "updated": 0, "skipped": 0}
                                                             for name in ("host", "component", "item", "surface")},
                                                  "skipped": 0})

    result = asset_std_clean_tasks.clean_std_assets_task(batch_id, 1)

    assert result["status"] == "success"
    assert result["pool_status"] == {"pool_rows": 1, "linked": 1, "new_links": 1, "cleared_links": 0}
    assert _status("QT", "qt-7")["pool_status"] == "REGISTERED"
    saved = _DB.query(GovCloudImportBatch).filter_by(id=batch_id).one()
    assert saved.stats["pool_status"]["linked"] == 1 and saved.stats["pool_status_error"] == ""


def test_clean_task_keeps_clean_result_when_pool_writeback_fails(monkeypatch):
    batch = GovCloudImportBatch(resource_type=asset_std_clean_tasks.STD_CLEAN_RESOURCE_TYPE, status="pending",
                                phase="排队中", percent=0, created_at=asset_std_clean_tasks.beijing_now())
    _DB.add(batch)
    _DB.commit()
    batch_id = batch.id
    monkeypatch.setattr(asset_std_clean_tasks, "SessionLocal", sessionmaker(bind=_DB.get_bind()))
    monkeypatch.setattr(asset_std_clean_tasks, "clean_std_assets", lambda *_a, **_k: {"tables": {}, "skipped": 0})

    def _boom(_db):
        raise RuntimeError("回写失败")

    # 模拟回写本身出错：带保存点的调用应吞掉错误，清洗结果保持不变
    monkeypatch.setattr(asset_pool_status, "sync_pool_inbound_status", _boom)

    result = asset_std_clean_tasks.clean_std_assets_task(batch_id, 1)

    assert result["status"] == "success" and "回写失败" in result["pool_status_error"]
    # 任务用的是另一个数据库会话；这里先丢掉本会话里的旧对象再读
    _DB.expire_all()
    saved = _DB.query(GovCloudImportBatch).filter_by(id=batch_id).one()
    assert saved.status == "success" and saved.stats["tables"] == {}
