"""台账唯一键规则测试（非终端按 IP，终端按 IP+MAC，终端 MAC 为空时同一 IP 只留一条）。

覆盖：应用层冲突判断、提示文案、MAC 归一、索引定义、导入的库内重复检查与确认写入、
终端同文件去重键。
"""
import sys
from pathlib import Path

import pytest
from sqlalchemy import JSON, create_engine, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api.v1 import asset_v7_import
from app.api.v1.asset_v7 import (
    TERMINAL_CATEGORY_VALUES,
    find_ledger_conflict,
    is_terminal_category,
    ledger_conflict_message,
    normalize_ledger_mac,
)
from app.api.v1.asset_v7_import import RowError
from app.core.timezone import beijing_now
from app.database import Base
from app.models.asset_v7 import AssetImportDeptBinding
from app.models.department_asset import DepartmentAsset
from app.models.org_node import OrgNode
from app.models.std_asset import StdAssetHost

# 三条部分唯一索引的名称
PARTIAL_UNIQUE_INDEXES = ("ux_asset_ip_nonterminal", "ux_asset_terminal_ip_mac", "ux_asset_terminal_ip_nomac")


@pytest.fixture()
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    # SQLite 渲染不了 PostgreSQL 的 ARRAY / JSONB，建表期间临时按普通 JSON 处理
    swapped = [(column, column.type) for column in DepartmentAsset.__table__.columns
               if isinstance(column.type, (ARRAY, JSONB))]
    for column, _ in swapped:
        column.type = JSON()
    tables = [DepartmentAsset.__table__, OrgNode.__table__, AssetImportDeptBinding.__table__]
    try:
        Base.metadata.create_all(engine, tables=tables)
    finally:
        for column, original_type in swapped:
            column.type = original_type
    # SQLite 不认 postgresql_where，三条部分唯一索引会被建成不带条件的普通唯一索引；
    # 数据库层约束在真实 PostgreSQL 上验证，这里只测应用层规则
    with engine.begin() as conn:
        for name in PARTIAL_UNIQUE_INDEXES:
            conn.execute(text(f"DROP INDEX {name}"))
    session = sessionmaker(bind=engine, autoflush=False, autocommit=False)()
    yield session
    session.close()
    engine.dispose()


def _asset(db, ip, category_l1, mac=None, lifecycle_status="IN_USE", asset_code=None):
    row = DepartmentAsset(
        asset_code=asset_code or f"ZA-TEST-{len(db.query(DepartmentAsset).all()) + 1:06d}",
        asset_name=f"asset-{ip}",
        ip=ip,
        mac=mac,
        category_l1=category_l1,
        lifecycle_status=lifecycle_status,
        review_status="APPROVED",
        inbound_at=beijing_now(),
        version=1,
    )
    db.add(row)
    db.commit()
    return row


# ---------- 应用层冲突判断 ----------

def test_non_terminal_same_ip_rejected(db):
    _asset(db, "10.0.0.1", "VM")
    assert find_ledger_conflict(db, ip="10.0.0.1", category_l1="PHYSICAL").ip == "10.0.0.1"


def test_terminal_same_ip_different_mac_allowed(db):
    _asset(db, "10.0.0.2", "TERMINAL", "AA:BB:CC:DD:EE:01")
    assert find_ledger_conflict(db, ip="10.0.0.2", category_l1="TERMINAL",
                                mac="AA:BB:CC:DD:EE:02") is None


def test_terminal_same_ip_mac_rejected(db):
    _asset(db, "10.0.0.3", "TERMINAL", "AA:BB:CC:DD:EE:03")
    hit = find_ledger_conflict(db, ip="10.0.0.3", category_l1="TERMINAL",
                               mac="aabb.ccdd.ee03")
    assert hit is not None and hit.mac == "AA:BB:CC:DD:EE:03"


def test_terminal_same_ip_two_empty_mac_rejected(db):
    _asset(db, "10.0.0.4", "TERMINAL", None)
    assert find_ledger_conflict(db, ip="10.0.0.4", category_l1="TERMINAL", mac=None) is not None
    assert find_ledger_conflict(db, ip="10.0.0.4", category_l1="TERMINAL", mac="") is not None
    assert find_ledger_conflict(db, ip="10.0.0.4", category_l1="TERMINAL",
                                mac="AA:BB:CC:DD:EE:04") is None


def test_terminal_and_non_terminal_same_ip_coexist(db):
    # 已有主机：同 IP 的终端可以再写入，主机不能再写第二条
    _asset(db, "10.0.0.5", "VM")
    assert find_ledger_conflict(db, ip="10.0.0.5", category_l1="TERMINAL",
                                mac="AA:BB:CC:DD:EE:05") is None
    assert find_ledger_conflict(db, ip="10.0.0.5", category_l1="PHYSICAL") is not None
    # 已有终端：同 IP 的主机可以再写入，终端按 IP+MAC 判断
    _asset(db, "10.0.0.5", "TERMINAL", "AA:BB:CC:DD:EE:05")
    assert find_ledger_conflict(db, ip="10.0.0.5", category_l1="PHYSICAL") is not None
    assert find_ledger_conflict(db, ip="10.0.0.6", category_l1="PHYSICAL") is None
    _asset(db, "10.0.0.6", "TERMINAL", "AA:BB:CC:DD:EE:06")
    assert find_ledger_conflict(db, ip="10.0.0.6", category_l1="PHYSICAL") is None
    assert find_ledger_conflict(db, ip="10.0.0.6", category_l1="TERMINAL",
                                mac="AA:BB:CC:DD:EE:06") is not None


def test_out_of_use_records_ignored(db):
    _asset(db, "10.0.0.6", "VM", lifecycle_status="OUT_OF_USE")
    assert find_ledger_conflict(db, ip="10.0.0.6", category_l1="VM") is None
    _asset(db, "10.0.0.7", "TERMINAL", "AA:BB:CC:DD:EE:07", lifecycle_status="OUT_OF_USE")
    assert find_ledger_conflict(db, ip="10.0.0.7", category_l1="TERMINAL",
                                mac="AA:BB:CC:DD:EE:07") is None


def test_exclude_id_skips_the_edited_record(db):
    row = _asset(db, "10.0.0.8", "VM")
    assert find_ledger_conflict(db, ip="10.0.0.8", category_l1="VM", exclude_id=row.id) is None


def test_terminal_category_match_is_exact_like_the_index(db):
    # 与索引的 IN (...) 一样精确匹配：小写 terminal 不算终端，按非终端规则处理
    _asset(db, "10.0.0.9", "TERMINAL", "AA:BB:CC:DD:EE:09")
    assert find_ledger_conflict(db, ip="10.0.0.9", category_l1="terminal",
                                mac="AA:BB:CC:DD:EE:09") is None
    assert find_ledger_conflict(db, ip="10.0.0.9", category_l1="TERMINAL",
                                mac="AA:BB:CC:DD:EE:09") is not None


def test_mac_normalized_before_compare(db):
    _asset(db, "10.0.1.1", "TERMINAL", "AA:BB:CC:DD:EE:11")
    assert find_ledger_conflict(db, ip="10.0.1.1", category_l1="TERMINAL",
                                mac="aa-bb-cc-dd-ee-11") is not None
    assert normalize_ledger_mac("aabbccddee11") == "AA:BB:CC:DD:EE:11"
    assert normalize_ledger_mac("00:00:00:00:00:00") is None
    assert normalize_ledger_mac("") is None


def test_conflict_message_follows_rule(db):
    vm = _asset(db, "10.0.1.2", "VM", asset_code="ZA-VM-1")
    term = _asset(db, "10.0.1.3", "TERMINAL", "AA:BB:CC:DD:EE:13", asset_code="ZA-T-1")
    term_empty = _asset(db, "10.0.1.4", "TERMINAL", None, asset_code="ZA-T-0")
    assert ledger_conflict_message(vm, category_l1="VM", mac=None) == "该 IP 已在台账中存在（ZA-VM-1）"
    assert ledger_conflict_message(term, category_l1="TERMINAL",
                                  mac="AA:BB:CC:DD:EE:13") == "该终端 IP+MAC 已在台账中存在（ZA-T-1）"
    assert ledger_conflict_message(term_empty, category_l1="TERMINAL",
                                  mac=None) == "该 IP 已有一条 MAC 为空的终端记录（ZA-T-0）"


# ---------- 索引定义 ----------

def _index(name):
    for index in DepartmentAsset.__table__.indexes:
        if index.name == name:
            return index
    raise AssertionError(f"缺少索引 {name}")


def test_old_ip_unique_index_removed():
    assert [i for i in DepartmentAsset.__table__.indexes if i.name == "ux_asset_ip_active"] == []


@pytest.mark.parametrize("name, columns, where", [
    ("ux_asset_ip_nonterminal", ["ip"],
     "lifecycle_status <> 'OUT_OF_USE' AND (category_l1 IS NULL OR btrim(category_l1) "
     "NOT IN ('TERMINAL', '终端资产', '终端设备'))"),
    ("ux_asset_terminal_ip_mac", ["ip", "mac"],
     "lifecycle_status <> 'OUT_OF_USE' AND btrim(category_l1) IN ('TERMINAL', '终端资产', '终端设备') "
     "AND mac IS NOT NULL AND mac <> ''"),
    ("ux_asset_terminal_ip_nomac", ["ip"],
     "lifecycle_status <> 'OUT_OF_USE' AND btrim(category_l1) IN ('TERMINAL', '终端资产', '终端设备') "
     "AND (mac IS NULL OR mac = '')"),
])
def test_partial_unique_index_definitions(name, columns, where):
    index = _index(name)
    assert index.unique is True
    assert [c.name for c in index.columns] == columns
    assert " ".join(str(index.dialect_options["postgresql"]["where"]).split()) == where


TERMINAL_SQL = "btrim(category_l1) IN ('TERMINAL', '终端资产', '终端设备')"


def test_terminal_categories_are_same_set_in_index_and_app():
    # 索引生效条件里的终端类别，必须与应用层 is_terminal_category 认的是同一组
    index_categories = {item.strip().strip("'") for item in TERMINAL_SQL.split("IN (")[1].rstrip(")").split(",")}
    assert index_categories == set(TERMINAL_CATEGORY_VALUES)
    assert set(TERMINAL_CATEGORY_VALUES) == {"TERMINAL", "终端资产", "终端设备"}


@pytest.mark.parametrize("value", ["TERMINAL", "终端资产", "终端设备", " 终端设备 "])
def test_is_terminal_category_accepts_code_and_legacy_names(value):
    assert is_terminal_category(value) is True


@pytest.mark.parametrize("value", ["VM", "业务系统", "终端", "终端设备类", "terminal", "", None])
def test_is_terminal_category_rejects_others(value):
    assert is_terminal_category(value) is False


def test_legacy_chinese_terminal_follows_terminal_rule(db):
    # 历史记录「终端设备」MAC 为空：同 IP 不能再写一条 MAC 为空的终端，但可以写主机
    legacy = _asset(db, "10.230.41.60", "终端设备", None, asset_code="ZA-LEGACY-1")
    assert find_ledger_conflict(db, ip="10.230.41.60", category_l1="TERMINAL", mac=None) is legacy
    assert find_ledger_conflict(db, ip="10.230.41.60", category_l1="终端设备", mac="") is legacy
    assert find_ledger_conflict(db, ip="10.230.41.60", category_l1="VM") is None
    assert find_ledger_conflict(db, ip="10.230.41.60", category_l1="TERMINAL",
                                mac="AA:BB:CC:DD:EE:60") is None
    assert "MAC 为空" in ledger_conflict_message(legacy, category_l1="终端设备", mac=None)


def test_legacy_chinese_terminal_with_mac_conflicts_by_ip_mac(db):
    legacy = _asset(db, "10.230.41.61", "终端资产", "AA:BB:CC:DD:EE:61", asset_code="ZA-LEGACY-2")
    assert find_ledger_conflict(db, ip="10.230.41.61", category_l1="TERMINAL",
                                mac="aabbccddee61") is legacy
    assert find_ledger_conflict(db, ip="10.230.41.61", category_l1="TERMINAL",
                                mac="AA:BB:CC:DD:EE:62") is None
    assert find_ledger_conflict(db, ip="10.230.41.61", category_l1="PHYSICAL") is None


def test_other_legacy_chinese_categories_follow_non_terminal_rule(db):
    legacy = _asset(db, "10.230.41.62", "业务系统", None, asset_code="ZA-LEGACY-3")
    assert find_ledger_conflict(db, ip="10.230.41.62", category_l1="VM") is legacy
    assert find_ledger_conflict(db, ip="10.230.41.62", category_l1="TERMINAL",
                                mac="AA:BB:CC:DD:EE:62") is None


def test_std_host_has_ip_mac_index():
    index = next((i for i in StdAssetHost.__table__.indexes if i.name == "ix_std_host_ip_mac"), None)
    assert index is not None
    assert [c.name for c in index.columns] == ["ip", "mac"]


# ---------- 导入：库内重复检查、确认写入、同文件去重键 ----------

def _term_row(ip, mac=""):
    return {
        "asset_name": f"terminal-{ip}",
        "ip": ip,
        "category_l1": "TERMINAL",
        "category_l2": "信创",
        "org_node_id": 1,
        "deploy_env": "PROD",
        "mac": mac,
    }


def _device_row(ip):
    return {
        "asset_name": f"device-{ip}",
        "ip": ip,
        "category_l1": "NETWORK",
        "category_l2": "交换机",
        "org_node_id": 1,
        "deploy_env": "PROD",
    }


def test_check_db_duplicate_follows_rule(db):
    _asset(db, "10.0.2.1", "NETWORK")
    assert asset_v7_import._check_db_duplicate(db, "TPL-04", "IP资产信息", _device_row("10.0.2.1")) \
        == "E-ASSET-IP-DUP"
    _asset(db, "10.0.2.2", "TERMINAL", "AA:BB:CC:DD:EE:22")
    same = asset_v7_import._check_db_duplicate(db, "TPL-03", "IP资产信息",
                                               _term_row("10.0.2.2", "AABBCCDDEE22"))
    other = asset_v7_import._check_db_duplicate(db, "TPL-03", "IP资产信息",
                                                 _term_row("10.0.2.2", "AA:BB:CC:DD:EE:23"))
    assert same == "E-ASSET-IP-DUP" and other is None
    _asset(db, "10.0.2.3", "TERMINAL", None)
    assert asset_v7_import._check_db_duplicate(db, "TPL-03", "IP资产信息", _term_row("10.0.2.3")) \
        == "E-ASSET-IP-DUP"


def test_dup_message_follows_rule():
    assert "IP+MAC" in asset_v7_import._dup_message("E-ASSET-IP-DUP", _term_row("1.1.1.1", "AA"))
    assert "MAC 为空" in asset_v7_import._dup_message("E-ASSET-IP-DUP", _term_row("1.1.1.1"))
    assert asset_v7_import._dup_message("E-ASSET-IP-DUP", _device_row("1.1.1.1")) \
        == "该 IP 在台账中已存在（非退库记录）"


@pytest.mark.parametrize("code, expected", [
    ("E-ASSET-IP-DUP", "该 IP 在台账中已存在（非退库记录）"),
    ("E-ASSET-MERGE", "同一个 IP 合并为一项资产"),
    ("E-VAL-DUP", "与文件中另一行重复"),
    ("E-DEV-SN-DUP", "序列号已存在"),
    ("E-SEG-OVERLAP", "同类型网段已存在相同或重叠 CIDR"),
    ("E-ROOM-DUP", "机房编码已存在"),
    ("E-API-DUP", "同系统同 URL 同方法的 API 已存在"),
    ("E-SYS-MLPS-DUP", "等保备案编号已存在"),
])
def test_non_ip_dup_messages_keep_original_text(code, expected):
    # 非 IP 的重复码没有归一数据，提示必须仍是原来的中文说明，不能报 NameError
    assert asset_v7_import._dup_message(code) == expected


def test_unknown_dup_code_falls_back_to_generic_message():
    assert asset_v7_import._dup_message("E-NOT-DEFINED") == "重复数据"


def test_check_db_serial_duplicate_message(db):
    existing = _asset(db, "10.0.5.2", "NETWORK")
    existing.serial_no = "SN-STEP1-001"
    db.commit()
    row = _device_row("10.0.5.1")
    row["serial_no"] = "SN-STEP1-001"
    code = asset_v7_import._check_db_duplicate(db, "TPL-04", "IP资产信息", row)
    assert code == "E-DEV-SN-DUP"
    assert asset_v7_import._dup_message(code, row) == "序列号已存在"


def test_confirm_asset_import_rejects_conflicts(db):
    _asset(db, "10.0.3.1", "NETWORK")
    _asset(db, "10.0.3.2", "TERMINAL", "AA:BB:CC:DD:EE:32")
    _asset(db, "10.0.3.3", "TERMINAL", None)
    for row in (_device_row("10.0.3.1"), _term_row("10.0.3.2", "AA:BB:CC:DD:EE:32"), _term_row("10.0.3.3")):
        with pytest.raises(RowError) as exc:
            asset_v7_import._confirm_asset_import(db, row, None, None)
        assert exc.value.code == "E-ASSET-IP-DUP"


def test_terminal_file_key_distinguishes_mac(db):
    db.add(OrgNode(name="运维部", status="active"))
    db.commit()
    base = {"资产一级分类": "终端资产", "资产二级分类": "信创", "资产名称": "终端A", "内网IP": "10.0.4.1",
            "所属单位/部门": "运维部", "终端分组": "运营中心"}
    _, key_a = asset_v7_import._validate_row(
        db, "TPL-03", "IP资产信息", {**base, "MAC地址": "AA:BB:CC:DD:EE:41"}, set(), set())
    _, key_b = asset_v7_import._validate_row(
        db, "TPL-03", "IP资产信息", {**base, "MAC地址": "AA:BB:CC:DD:EE:42"}, set(), set())
    _, key_empty = asset_v7_import._validate_row(
        db, "TPL-03", "IP资产信息", dict(base), set(), set())
    assert key_a == "10.0.4.1|AA:BB:CC:DD:EE:41"
    assert key_b == "10.0.4.1|AA:BB:CC:DD:EE:42"
    assert key_empty == "10.0.4.1|"
    assert len({key_a, key_b, key_empty}) == 3
