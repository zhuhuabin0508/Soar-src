"""导入确认后直接写入已入库台账的测试。

覆盖：三类资产写成已入库、不生成入库单、按导入值保存字段、终端无 MAC 写成待补全记录、
同一文件重导不写出第二条、单行失败不影响其余行、系统与子系统仍写入系统表。
"""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import JSON, Integer, create_engine, event
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api.v1 import asset_v7_import as imp
from app.api.v1.asset_v7_import import RowError, TEMPLATES
from app.core import asset_mac
from app.database import Base
from app.models.asset_v7 import (
    AssetImportBatch,
    AssetImportDeptBinding,
    AssetImportRow,
    AssetLifecycleOrder,
    AssetSystemRel,
    AssetTagDict,
    AssetTagRel,
    BusinessSubsystem,
    BusinessSystem,
    BusinessSystemAlias,
    ServerRoom,
)
from app.models.audit_log import AuditLog
from app.models.department_asset import DepartmentAsset
from app.models.org_node import OrgNode
from app.models.std_asset import StdAssetHost
from tests.test_asset_import_templates_v2 import DEVICE_ROW, LINK_ROW, SUBSYSTEM_ROW, SYSTEM_ROW, TERMINAL_ROW

_TABLES = [
    OrgNode.__table__, AssetImportDeptBinding.__table__, BusinessSystem.__table__,
    BusinessSystemAlias.__table__, BusinessSubsystem.__table__, ServerRoom.__table__,
    DepartmentAsset.__table__, AssetSystemRel.__table__, AssetTagDict.__table__, AssetTagRel.__table__,
    AssetLifecycleOrder.__table__, AssetImportBatch.__table__, AssetImportRow.__table__,
    AuditLog.__table__, StdAssetHost.__table__,
]
_USER = SimpleNamespace(id=1, username="tester")


def _session():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)

    @event.listens_for(engine, "connect")
    def _register_btrim(dbapi_connection, _record):
        dbapi_connection.create_function("btrim", 1, lambda value: value.strip() if isinstance(value, str) else value)

    swapped = []
    for table in _TABLES:
        for column in table.columns:
            if isinstance(column.type, (ARRAY, JSONB)):
                swapped.append((column, column.type))
                column.type = JSON()
            elif table.name == "std_asset_host" and column.name == "id":
                # SQLite 的自增主键只认 INTEGER，公共表的 BIGSERIAL 主键按 INTEGER 建表
                swapped.append((column, column.type))
                column.type = Integer()
    # 列类型在测试结束前保持为 JSON，建表后的写入也要按 JSON 处理；结束时由 _restore_types 恢复
    Base.metadata.create_all(engine, tables=_TABLES)
    session = sessionmaker(bind=engine, autoflush=False, autocommit=False)()

    def _restore_types():
        for column, original_type in swapped:
            column.type = original_type

    session.add(OrgNode(name="运维部", status="active"))
    session.add(BusinessSystem(system_code="ERP-1", system_name="ERP系统", status="ACTIVE", version=1,
                               deploy_env="PROD"))
    session.commit()
    return session, engine, _restore_types


_DB = None


@pytest.fixture(autouse=True)
def db():
    global _DB
    session, engine, restore = _session()
    _DB = session
    try:
        yield session
    finally:
        _DB = None
        session.close()
        engine.dispose()
        restore()


def _import(code, sheets, batch_no="IMP-TEST-0001"):
    """按真实流程走一遍：逐行校验 → 只对有效行执行确认写入（每行一个保存点）。"""
    batch = SimpleNamespace(batch_no=batch_no, template_code=code)
    rows = imp._build_rows(_DB, code, TEMPLATES[code], sheets)
    written, failed = [], []
    for row in rows:
        if row["status"] != "VALID":
            continue
        try:
            with _DB.begin_nested():
                written.append(imp._confirm_writers[code](_DB, row["normalized"], batch, _USER))
        except RowError as exc:
            failed.append(exc.code)
    _DB.commit()
    return rows, written, failed


def _ledger(ip):
    return _DB.query(DepartmentAsset).filter(DepartmentAsset.ip == ip).all()


def _one_sheet(sheet, values, row_no=5):
    return {sheet: [{"row_no": row_no, "values": dict(values)}]}


def test_link_ip_asset_is_written_as_in_use(db):
    _DB.add(ServerRoom(room_code="R-1", room_name="方大城"))
    _DB.commit()
    rows, written, failed = _import("TPL-01", _one_sheet("关联IP资产信息", {**LINK_ROW, "所属机房": "方大城"}))
    assert [row["status"] for row in rows] == ["VALID"] and not failed
    assert written == [("department_assets", _ledger("10.0.0.10")[0].id)]
    asset = _ledger("10.0.0.10")[0]
    assert asset.lifecycle_status == "IN_USE" and asset.review_status == "APPROVED"
    assert asset.inbound_mode == "BATCH_IMPORT" and asset.inbound_at is not None
    assert asset.batch_no == "IMP-TEST-0001" and asset.asset_code
    # 按导入值保存
    assert asset.asset_name == "ERP系统服务器1" and asset.ip_external == "1.2.3.5"
    assert asset.device_vendor == "中枢" and asset.device_model == "1011.5.13"
    assert asset.cabinet == "A01" and asset.u_position == "12U"
    assert asset.cloud == "云下" and asset.room_id
    assert asset.category_l1 == "VM" and asset.category_l2 == "应用服务器"
    assert asset.org_node_id == _DB.query(OrgNode).filter(OrgNode.name == "运维部").one().id
    # 没有生成待审批入库单
    assert _DB.query(AssetLifecycleOrder).count() == 0


def test_terminal_without_mac_becomes_pending_completion_record(db):
    _import("TPL-03", _one_sheet("IP资产信息", TERMINAL_ROW))
    asset = _ledger("10.0.0.8")[0]
    assert asset.mac is None and asset.extra_fields["mac_pending"] is True
    assert asset.lifecycle_status == "IN_USE"
    assert asset.terminal_group == "运营中心" and asset.extra_fields["terminal_user"] == "李响"
    assert asset.asset_name == "华为台式电脑10.0.0.8"
    assert _DB.query(AssetLifecycleOrder).count() == 0


def test_terminal_with_mac_is_stored_with_mac(db):
    _import("TPL-03", _one_sheet("IP资产信息", {**TERMINAL_ROW, "MAC地址": "aa-bb-cc-dd-ee-08"}))
    asset = _ledger("10.0.0.8")[0]
    assert asset.mac == "AA:BB:CC:DD:EE:08" and "mac_pending" not in asset.extra_fields


def test_device_is_written_as_in_use(db):
    _import("TPL-04", _one_sheet("IP资产信息", DEVICE_ROW))
    asset = _ledger("10.0.0.9")[0]
    assert asset.lifecycle_status == "IN_USE" and asset.review_status == "APPROVED"
    assert asset.inbound_mode == "BATCH_IMPORT" and asset.inbound_at is not None
    assert asset.asset_name == "边界防火墙" and asset.ip_external == "1.2.3.4"
    assert asset.device_vendor == "北信源" and asset.device_model == "1011.5.13"
    assert asset.category_l1 == "SECURITY" and asset.category_l2 == "防火墙"
    assert _DB.query(AssetLifecycleOrder).count() == 0


def test_reimporting_same_file_does_not_write_a_second_row(db):
    _import("TPL-04", _one_sheet("IP资产信息", DEVICE_ROW), "IMP-TEST-0001")
    rows, written, failed = _import("TPL-04", _one_sheet("IP资产信息", DEVICE_ROW), "IMP-TEST-0002")
    assert rows[0]["status"] == "DUPLICATE" and rows[0]["error_code"] == "E-ASSET-IP-DUP"
    assert written == [] and not failed
    assert len(_ledger("10.0.0.9")) == 1
    assert _ledger("10.0.0.9")[0].batch_no == "IMP-TEST-0001"


def test_reimporting_terminal_without_mac_keeps_single_pending_row(db):
    _import("TPL-03", _one_sheet("IP资产信息", TERMINAL_ROW))
    rows, written, _ = _import("TPL-03", _one_sheet("IP资产信息", TERMINAL_ROW), "IMP-TEST-0002")
    assert rows[0]["status"] == "DUPLICATE" and written == []
    assert len(_ledger("10.0.0.8")) == 1


def test_one_failing_row_does_not_block_others(db):
    _import("TPL-04", _one_sheet("IP资产信息", DEVICE_ROW))
    rows, written, failed = _import("TPL-04", {"IP资产信息": [
        {"row_no": 5, "values": dict(DEVICE_ROW)},
        {"row_no": 6, "values": {**DEVICE_ROW, "内网IP": "10.0.0.11", "资产名称": "第二台防火墙"}},
    ]}, "IMP-TEST-0002")
    assert rows[0]["status"] == "DUPLICATE"
    assert written and not failed
    assert sorted(a.ip for a in _DB.query(DepartmentAsset).all()) == ["10.0.0.11", "10.0.0.9"]


def test_system_and_subsystem_rows_still_write_system_tables(db):
    sheets = {
        "信息系统信息": [{"row_no": 5, "values": {**SYSTEM_ROW, "系统名称": "新导入系统"}}],
        "子系统信息": [{"row_no": 5, "values": {**SUBSYSTEM_ROW, "系统名称": "新导入系统"}}],
        "关联IP资产信息": [{"row_no": 5, "values": {
            **LINK_ROW, "系统名称": "新导入系统", "子系统名称": "ERP门户", "部署环境": "测试",
        }}],
    }
    rows, written, failed = _import("TPL-01", sheets)
    assert [row["status"] for row in rows] == ["VALID"] * 3 and not failed
    assert [target for target, _ in written] == ["business_systems", "business_subsystems", "department_assets"]
    system = _DB.query(BusinessSystem).filter(BusinessSystem.system_name == "新导入系统").one()
    assert system.category_l1 == "PUBLIC" and system.mlps_level == "3" and system.deploy_env == "PROD"
    sub = _DB.query(BusinessSubsystem).filter(BusinessSubsystem.system_id == system.id).one()
    assert sub.subsystem_name == "ERP门户" and sub.owner_name == "李四"
    asset = _ledger("10.0.0.10")[0]
    assert asset.system_id == system.id and asset.subsystem_id == sub.id
    assert asset.lifecycle_status == "IN_USE"
    rel = _DB.query(AssetSystemRel).filter(AssetSystemRel.asset_id == asset.id).one()
    assert rel.system_id == system.id and rel.subsystem_id == sub.id and rel.deploy_env == "TEST"
    assert _DB.query(AssetLifecycleOrder).count() == 0


def _host(ip, mac, status="offline"):
    _DB.add(StdAssetHost(source_code="QT", source_id=f"QT:{ip}:{mac}", device_id=1, host_key=f"{ip}-{mac}",
                         asset_name=f"机器-{mac[-2:]}", ip=ip, mac=mac, status=status, asset_type="server"))
    _DB.commit()


def test_confirm_import_fills_single_mac_and_marks_ambiguous():
    """走真实的确认导入入口：单 MAC 自动补上，多 MAC 标成待选定，结果里带出统计。"""
    _host("10.0.0.9", "AA:BB:CC:DD:EE:91")
    _host("10.0.0.12", "AA:BB:CC:DD:EE:01")
    _host("10.0.0.12", "AA:BB:CC:DD:EE:02")
    sheets = {"IP资产信息": [
        {"row_no": 5, "values": dict(DEVICE_ROW)},
        {"row_no": 6, "values": {**DEVICE_ROW, "内网IP": "10.0.0.12", "资产名称": "第二台防火墙"}},
    ]}
    batch = AssetImportBatch(batch_no="IMP-MAC-0001", template_code="TPL-04", template_version=imp.TEMPLATE_VERSION,
                             file_name="mac.xlsx", file_size=1, file_hash="mac", operator_id=_USER.id,
                             started_at=imp.beijing_now(), status="VALIDATED")
    _DB.add(batch)
    _DB.flush()
    for row in imp._build_rows(_DB, "TPL-04", TEMPLATES["TPL-04"], sheets):
        assert row["status"] == "VALID", row["error_message"]
        _DB.add(AssetImportRow(batch_id=batch.id, sheet_name="IP资产信息", row_no=row["row_no"],
                               raw_data=row["raw"], normalized_data=row["normalized"],
                               validation_status="VALID", row_key=row["row_key"]))
    _DB.commit()

    result = imp.confirm_import("IMP-MAC-0001", _DB, _USER)

    assert result["status"] == "COMPLETED"
    assert result["mac_backfill"] == {"auto_filled": 1, "pending_select": 1, "no_candidate": 0}
    filled = _ledger("10.0.0.9")[0]
    assert filled.mac == "AA:BB:CC:DD:EE:91" and filled.extra_fields["mac_status"] == "AUTO_FILLED"
    pending = _ledger("10.0.0.12")[0]
    assert pending.mac is None and pending.extra_fields["mac_status"] == "PENDING_SELECT"
    assert pending.extra_fields["mac_candidate_count"] == 2


def test_confirm_import_survives_mac_backfill_failure(monkeypatch):
    """补 MAC 出错只回滚这一步：已经写入的资产照常导入，批次正常结束，失败原因随结果带回。"""
    batch = AssetImportBatch(batch_no="IMP-MAC-0002", template_code="TPL-04", template_version=imp.TEMPLATE_VERSION,
                             file_name="mac.xlsx", file_size=1, file_hash="mac2", operator_id=_USER.id,
                             started_at=imp.beijing_now(), status="VALIDATED")
    _DB.add(batch)
    _DB.flush()
    for row in imp._build_rows(_DB, "TPL-04", TEMPLATES["TPL-04"], {"IP资产信息": [{"row_no": 5, "values": dict(DEVICE_ROW)}]}):
        _DB.add(AssetImportRow(batch_id=batch.id, sheet_name="IP资产信息", row_no=row["row_no"],
                               raw_data=row["raw"], normalized_data=row["normalized"],
                               validation_status="VALID", row_key=row["row_key"]))
    _DB.commit()

    def _boom(*_args, **_kwargs):
        raise RuntimeError("清洗主机表读取失败")

    monkeypatch.setattr(asset_mac, "backfill_ledger_mac", _boom)

    result = imp.confirm_import("IMP-MAC-0002", _DB, _USER)

    assert result["status"] == "COMPLETED" and result["imported_rows"] == 1
    assert result["mac_backfill"] == {} and "清洗主机表读取失败" in result["mac_backfill_error"]
    written = _ledger("10.0.0.9")
    assert len(written) == 1 and written[0].lifecycle_status == "IN_USE"
    _DB.expire_all()
    assert _DB.query(AssetImportBatch).filter(AssetImportBatch.batch_no == "IMP-MAC-0002").one().status == "COMPLETED"
