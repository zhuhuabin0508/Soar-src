"""待认领池和总览比较结果的回写。

覆盖：比较结果按批回写到认领标记表，页面按回写结果筛选（待认领 / 待补全MAC / 已入库 / 已退库）；
认领审批中、已退库的对应关系保留；清洗表记录没了比较结果不再更新；
以及回写的触发时机（导入确认、清洗完成）。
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
from app.core.asset_pool_status import (
    FLOW_LABELS,
    flow_status,
    sync_pool_inbound_status,
    sync_pool_inbound_status_for_ips,
)
from app.database import Base
from app.models.asset_v7 import (
    AssetCategory,
    AssetDiscoveryMark,
    AssetFieldChange,
    AssetImportBatch,
    AssetImportDeptBinding,
    AssetImportRow,
    AssetLifecycleOrder,
    AssetSourceSyncState,
    NetworkSegment,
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
    AssetImportDeptBinding.__table__, AssetLifecycleOrder.__table__, NetworkSegment.__table__,
    AssetFieldChange.__table__, AssetCategory.__table__,
]
_DB = None


@pytest.fixture(autouse=True)
def db():
    global _DB
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)

    @event.listens_for(engine, "connect")
    def _register_pg_functions(dbapi_connection, _record):
        dbapi_connection.create_function("concat", -1, lambda *parts: "".join(str(p) for p in parts if p is not None))
        dbapi_connection.create_function(
            "split_part", 3,
            lambda value, delimiter, index: (
                str(value).split(delimiter)[int(index) - 1]
                if value is not None and 0 <= int(index) - 1 < len(str(value).split(delimiter))
                else ""
            ),
        )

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
            conn.execute(text(f"DROP INDEX {name}"))
    session = sessionmaker(bind=engine, autoflush=False, autocommit=False)()
    session.add(OrgNode(id=1, name="运维部", status="active"))
    session.commit()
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
        asset_code=f"ZA-POOL-{_SEQ[0]:06d}", asset_name=f"台账-{ip}", ip=ip, mac=mac, org_node_id=1,
        category_l1=category_l1, lifecycle_status=lifecycle, review_status="APPROVED", version=1,
    )
    _DB.add(asset)
    _DB.commit()
    return asset


def _host(source, source_id, ip, mac, asset_type="server"):
    _DB.add(StdAssetHost(source_code=source, source_id=source_id, device_id=1, host_key=source_id, ip=ip, mac=mac,
                         status="online", asset_type=asset_type))
    _DB.commit()
    return f"{source}:{source_id}"


def _surface(source_id, ip, mac):
    _DB.add(StdAssetSurface(source_code="FY", source_id=source_id, device_id=2, surface_kind="ip", ip=ip,
                            mac=mac, state="online"))
    _DB.commit()
    return f"FY:{source_id}"


def _status(claim_status="all", source=None):
    """按接口读取待认领清单（只读回写结果，不触发回写）。"""
    admin = User(username="admin", password_hash="x", role="admin", is_active=True, data_scope_all=True)
    return asset_v7.list_discovery_pool(
        keyword="", source=source, claim_status=claim_status, risk=None, asset_type=None, online_status=None,
        page=1, page_size=100, db=_DB, current=admin,
    )["items"]


def _sync(key):
    sync_pool_inbound_status(_DB)
    _DB.commit()
    return _DB.query(AssetDiscoveryMark).filter_by(discovery_key=key).one()


# ---------- 回写结果和页面筛选 ----------

def test_writeback_stores_match_kind_and_filters_follow_it():
    # 补充 MAC、已经齐了、新增 各一条
    fill = _host("QT", "qt-1", "10.0.0.1", "AA:BB:CC:DD:EE:01")
    _ledger("10.0.0.1", mac=None)
    done = _host("QT", "qt-2", "10.0.0.2", "AA:BB:CC:DD:EE:02")
    _ledger("10.0.0.2", mac="AA:BB:CC:DD:EE:02")
    new = _host("QT", "qt-3", "10.0.0.3", "AA:BB:CC:DD:EE:03")

    stats = sync_pool_inbound_status(_DB)
    _DB.commit()
    assert stats["pool_rows"] == 3 and stats["linked"] == 2
    assert stats["by_kind"] == {"FILL_MAC": 1, "DONE": 1, "NEW": 1}

    keys = lambda status: {item["discovery_key"] for item in _status(status)}  # noqa: E731
    # 默认的「待认领」列表包含所有还没有认领的记录：新增 + 需要补 MAC 的那条
    assert keys("unclaimed") == {new, fill}
    assert keys("claimed") == set()
    assert keys("registered") == {done}
    assert keys("all") == {fill, done, new}
    item = next(i for i in _status("all") if i["discovery_key"] == done)
    assert item["pool_status"] == "IN_STORAGE" and item["need_claim"] is False


def test_rerun_is_idempotent():
    key = _host("QT", "qt-4", "10.0.0.4", "AA:BB:CC:DD:EE:04")
    _ledger("10.0.0.4", mac="AA:BB:CC:DD:EE:04")
    sync_pool_inbound_status(_DB)
    _DB.commit()
    first = _sync(key).version
    second = sync_pool_inbound_status(_DB)
    _DB.commit()
    assert second["new_links"] == 0 and second["cleared_links"] == 0
    assert _sync(key).version == first


def test_link_to_pending_claimed_asset_is_kept():
    # 认领后进入审批的记录：保留它和审批中那条记录的对应关系，页面显示已认领
    key = _host("QT", "qt-5", "10.0.0.5", "AA:BB:CC:DD:EE:05")
    sync_pool_inbound_status(_DB)
    pending = DepartmentAsset(asset_code="ZA-POOL-PENDING", asset_name="审批中的记录", ip="10.0.0.5",
                              org_node_id=1, mac="AA:BB:CC:DD:EE:05", category_l1="VM",
                              lifecycle_status="PENDING_INBOUND", review_status="PENDING", version=1)
    _DB.add(pending)
    _DB.flush()
    mark = _sync(key)
    mark.claim_status = "CLAIMED"
    mark.ledger_asset_id = pending.id
    _DB.commit()

    sync_pool_inbound_status(_DB)
    _DB.commit()
    mark = _sync(key)
    assert mark.ledger_asset_id == pending.id and mark.match_kind == "NEW"
    assert _status()[0]["pool_status"] == "IN_FLOW"


def test_link_to_out_of_use_ledger_is_kept():
    key = _host("QT", "qt-6", "10.0.0.6", "AA:BB:CC:DD:EE:06")
    asset = _ledger("10.0.0.6", mac="AA:BB:CC:DD:EE:06")
    sync_pool_inbound_status(_DB)
    _DB.commit()
    asset = _DB.query(DepartmentAsset).filter_by(id=asset.id).one()
    asset.lifecycle_status = "OUT_OF_USE"
    _DB.commit()

    sync_pool_inbound_status(_DB)
    _DB.commit()
    assert _sync(key).ledger_asset_id == asset.id
    assert {i["discovery_key"] for i in _status("out_of_use")} == {key}


def test_link_is_cleared_when_ledger_no_longer_matches():
    key = _host("QT", "qt-7", "10.0.0.7", "AA:BB:CC:DD:EE:07")
    asset = _ledger("10.0.0.7", mac="AA:BB:CC:DD:EE:07")
    sync_pool_inbound_status(_DB)
    _DB.commit()
    assert _sync(key).ledger_asset_id == asset.id

    asset = _DB.query(DepartmentAsset).filter_by(id=asset.id).one()
    asset.mac = "AA:BB:CC:DD:EE:99"
    _DB.commit()
    stats = sync_pool_inbound_status(_DB)
    _DB.commit()
    mark = _sync(key)
    assert mark.ledger_asset_id is None and mark.match_kind == "OTHER"
    assert stats["cleared_links"] == 1


def test_mark_for_record_removed_from_pool_is_left_untouched():
    key = _host("QT", "qt-8", "10.0.0.8", "AA:BB:CC:DD:EE:08")
    _ledger("10.0.0.8", mac="AA:BB:CC:DD:EE:08")
    sync_pool_inbound_status(_DB)
    _DB.commit()
    _DB.query(StdAssetHost).filter_by(source_id="qt-8").delete()
    _DB.commit()

    stats = sync_pool_inbound_status(_DB)
    _DB.commit()
    assert stats["pool_rows"] == 0
    assert _sync(key).match_kind == "DONE"


def test_surface_rows_are_compared_too():
    key = _surface("fy-9", "10.0.0.9", "AA:BB:CC:DD:EE:09")
    sync_pool_inbound_status(_DB)
    _DB.commit()
    assert _sync(key).match_kind == "NEW"
    assert _DB.query(AssetDiscoveryMark).filter_by(discovery_key=key).one().source_table == "std_asset_surface"


# ---------- 触发时机 ----------

def test_import_confirm_triggers_writeback_and_does_not_fill_mac():
    """导入确认后：比较结果已经回写；导入记录的 MAC 保持空着，等认领审批通过后再补。"""
    from types import SimpleNamespace

    from app.api.v1 import asset_v7_import as imp

    _host("QT", "qt-10", "10.0.0.10", "AA:BB:CC:DD:EE:10")
    values = {
        "资产一级分类": "安全设备", "资产二级分类": "防火墙", "资产名称": "边界防火墙", "内网IP": "10.0.0.10",
        "互联网出口IP": "1.2.3.4", "应用运维单位/部门": "运维部", "应用运维单位运维负责人": "样例",
        "网络资产安全责任单位/部门": "运维部", "安全责任人": "样例",
    }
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

    result = imp.confirm_import("IMP-POOL-0001", _DB, SimpleNamespace(id=1, username="tester"))

    assert result["pool_status"]["by_kind"] == {"FILL_MAC": 1}
    assert _DB.query(DepartmentAsset).one().mac is None
    assert "mac_backfill" not in result
    assert _status("unclaimed")[0]["discovery_key"] == "QT:qt-10"


def test_clean_task_triggers_writeback(monkeypatch):
    """清洗完成后自动回写：不需要打开页面，也不需要再跑同步。"""
    batch = GovCloudImportBatch(resource_type=asset_std_clean_tasks.STD_CLEAN_RESOURCE_TYPE, status="pending",
                                phase="排队中", percent=0, created_at=asset_std_clean_tasks.beijing_now())
    _DB.add(batch)
    _DB.commit()
    batch_id = batch.id
    _ledger("10.0.0.11")
    _host("QT", "qt-11", "10.0.0.11", "AA:BB:CC:DD:EE:11")
    # 清洗本身在这里不做事情（只验证触发时机），待认领池数据保持上面种下的记录
    monkeypatch.setattr(asset_std_clean_tasks, "SessionLocal", sessionmaker(bind=_DB.get_bind()))
    monkeypatch.setattr(asset_std_clean_tasks, "clean_std_assets",
                        lambda *_args, **_kwargs: {"tables": {name: {"inserted": 0, "updated": 0, "skipped": 0}
                                                             for name in ("host", "component", "item", "surface")},
                                                  "skipped": 0})

    result = asset_std_clean_tasks.clean_std_assets_task(batch_id, 1)

    assert result["status"] == "success"
    assert result["pool_status"] == {
        "pool_rows": 1, "linked": 1, "new_links": 1, "cleared_links": 0, "by_kind": {"FILL_MAC": 1},
    }
    assert "mac_refresh" not in result
    # 清洗完成后也不会自动补 MAC
    assert _DB.query(DepartmentAsset).one().mac is None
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
# ---------- 四个流转状态 ----------

@pytest.mark.parametrize("claim_status, lifecycle, kind, expected", [
    (None, None, "NEW", "PENDING_CLAIM"),
    (None, None, "FILL_MAC", "PENDING_CLAIM"),
    (None, None, "MULTI_MAC", "PENDING_CLAIM"),
    (None, None, "FILL_IPV6", "PENDING_CLAIM"),
    (None, None, "OTHER", "PENDING_CLAIM"),
    (None, None, "DONE", "IN_STORAGE"),
    ("CLAIMED", "PENDING_INBOUND", "NEW", "IN_FLOW"),
    ("CLAIMED", "PENDING_INBOUND", "DONE", "IN_FLOW"),
    ("CLAIMED", "IN_USE", "NEW", "IN_STORAGE"),
    ("CLAIMED", "IN_USE", "DONE", "IN_STORAGE"),
    (None, "OUT_OF_USE", "DONE", "OUT_OF_USE"),
    ("CLAIMED", "OUT_OF_USE", "DONE", "OUT_OF_USE"),
])
def test_flow_status_mapping(claim_status, lifecycle, kind, expected):
    assert flow_status(claim_status, lifecycle, kind) == expected
    assert set(FLOW_LABELS) == {"PENDING_CLAIM", "IN_FLOW", "IN_STORAGE", "OUT_OF_USE"}
    assert list(FLOW_LABELS.values()) == ["待认领", "流转中", "入库", "退库"]


def test_ledger_lifecycle_labels_use_the_four_names():
    from app.api.v1.asset_v7 import _display_status
    asset = _ledger("10.0.0.13", mac=None)
    assert _display_status(asset, False) == ("IN_USE", "入库")
    asset.lifecycle_status, asset.review_status = "PENDING_INBOUND", "PENDING"
    assert _display_status(asset, False)[1] == "流转中"
    asset.review_status = "REJECTED"
    assert _display_status(asset, False)[1] == "流转中"
    assert _display_status(asset, True)[1] == "流转中"
    asset.lifecycle_status = "OUT_OF_USE"
    assert _display_status(asset, False) == ("OUT_OF_USE", "退库")


# ---------- 按 IP 增量回写 ----------

def _mark(key):
    return _DB.query(AssetDiscoveryMark).filter_by(discovery_key=key).one()


def test_incremental_only_updates_target_ip():
    key_a = _host("QT", "inc-a", "10.0.0.21", "AA:BB:CC:DD:EE:21")
    key_b = _host("QT", "inc-b", "10.0.0.22", "AA:BB:CC:DD:EE:22")
    _ledger("10.0.0.21", mac="AA:BB:CC:DD:EE:21")
    _ledger("10.0.0.22", mac="AA:BB:CC:DD:EE:22")
    sync_pool_inbound_status(_DB)
    _DB.commit()
    assert _mark(key_a).match_kind == "DONE" and _mark(key_b).match_kind == "DONE"
    version_b = _mark(key_b).version

    # 只动 10.0.0.21：删掉台账行后按 IP 增量回写
    _DB.query(DepartmentAsset).filter(DepartmentAsset.ip == "10.0.0.21").delete()
    _DB.commit()
    stats = sync_pool_inbound_status_for_ips(_DB, ["10.0.0.21"])
    _DB.commit()

    assert stats["pool_rows"] == 1
    assert _mark(key_a).match_kind == "NEW"
    # 另一个 IP 的标记不被重写
    assert _mark(key_b).match_kind == "DONE"
    assert _mark(key_b).version == version_b


def test_incremental_multi_mac_matches_full_sync():
    _host("QT", "mac-1", "10.0.0.23", "AA:BB:CC:DD:EE:31")
    _host("JT", "mac-2", "10.0.0.23", "AA:BB:CC:DD:EE:32")
    _ledger("10.0.0.23")

    sync_pool_inbound_status_for_ips(_DB, ["10.0.0.23"])
    _DB.commit()
    incremental = {m.discovery_key: m.match_kind for m in _DB.query(AssetDiscoveryMark).all()}

    _DB.query(AssetDiscoveryMark).delete()
    _DB.commit()
    sync_pool_inbound_status(_DB)
    _DB.commit()
    full = {m.discovery_key: m.match_kind for m in _DB.query(AssetDiscoveryMark).all()}

    assert incremental == full
    assert set(full.values()) == {"MULTI_MAC"}
