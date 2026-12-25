"""台账唯一键与导入判重测试。

唯一键（只约束未退库记录，不再按终端 / 非终端拆分）：
- 同一所属部门 + 同一 IP + 同一 MAC（MAC 有值）唯一
- 同一所属部门 + 同一 IP，MAC 为空时最多一条
导入判重只看所属部门 + 内网 IP，不看 MAC；文件内部重复同样按部门 + IP。

覆盖：应用层冲突判断、提示文案、MAC 归一、索引定义、导入的库内重复检查与确认写入、
文件内去重键、IPv6 字段的校验。
"""
import sys
from pathlib import Path

import pytest
from sqlalchemy import JSON, create_engine, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api.v1 import asset_v7, asset_v7_import
from app.api.v1.asset_v7 import (
    find_ledger_conflict,
    find_ledger_duplicate_by_dept_ip,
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

# 两张部分唯一索引的名称
PARTIAL_UNIQUE_INDEXES = ("ux_asset_org_ip_mac", "ux_asset_org_ip_nomac")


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
    # SQLite 不认 postgresql_where，部分唯一索引会被建成不带条件的普通唯一索引；
    # 数据库层约束在真实 PostgreSQL 上验证，这里只测应用层规则
    with engine.begin() as conn:
        for name in PARTIAL_UNIQUE_INDEXES:
            conn.execute(text(f"DROP INDEX {name}"))
    session = sessionmaker(bind=engine, autoflush=False, autocommit=False)()
    session.add(OrgNode(id=1, name="运维部", status="active"))
    session.add(OrgNode(id=2, name="教育局", status="active"))
    session.commit()
    yield session
    session.close()
    engine.dispose()


def _asset(db, ip, org_node_id=1, mac=None, category_l1="VM", lifecycle_status="IN_USE", asset_code=None):
    row = DepartmentAsset(
        asset_code=asset_code or f"ZA-TEST-{len(db.query(DepartmentAsset).all()) + 1:06d}",
        asset_name=f"asset-{ip}",
        ip=ip,
        org_node_id=org_node_id,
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

def test_same_dept_same_ip_same_mac_rejected(db):
    row = _asset(db, "10.0.0.1", mac="AA:BB:CC:DD:EE:01")
    hit = find_ledger_conflict(db, ip="10.0.0.1", org_node_id=1, mac="aa-bb-cc-dd-ee-01")
    assert hit is not None and hit.id == row.id


def test_same_dept_same_ip_different_mac_allowed(db):
    _asset(db, "10.0.0.2", mac="AA:BB:CC:DD:EE:02")
    assert find_ledger_conflict(db, ip="10.0.0.2", org_node_id=1, mac="AA:BB:CC:DD:EE:03") is None


def test_same_dept_same_ip_two_empty_mac_rejected(db):
    _asset(db, "10.0.0.4", mac=None)
    assert find_ledger_conflict(db, ip="10.0.0.4", org_node_id=1, mac=None) is not None
    assert find_ledger_conflict(db, ip="10.0.0.4", org_node_id=1, mac="") is not None
    # 已有一条 MAC 为空的记录，还可以再写一条带 MAC 的
    assert find_ledger_conflict(db, ip="10.0.0.4", org_node_id=1, mac="AA:BB:CC:DD:EE:04") is None


def test_empty_mac_row_does_not_block_mac_row_and_vice_versa(db):
    _asset(db, "10.0.0.5", mac="AA:BB:CC:DD:EE:05")
    # 已有一条带 MAC 的记录，还可以再写一条 MAC 为空的
    assert find_ledger_conflict(db, ip="10.0.0.5", org_node_id=1, mac=None) is None


def test_different_dept_same_ip_allowed(db):
    _asset(db, "10.0.0.6", mac="AA:BB:CC:DD:EE:06")
    _asset(db, "10.0.0.7", mac=None)
    assert find_ledger_conflict(db, ip="10.0.0.6", org_node_id=2, mac="AA:BB:CC:DD:EE:06") is None
    assert find_ledger_conflict(db, ip="10.0.0.6", org_node_id=2, mac=None) is None
    assert find_ledger_conflict(db, ip="10.0.0.7", org_node_id=2, mac=None) is None


def test_terminal_and_non_terminal_follow_same_rule(db):
    # 不再按终端 / 非终端拆两套规则：同部门同 IP 同 MAC，类别不同也算重复
    _asset(db, "10.0.0.8", mac="AA:BB:CC:DD:EE:08", category_l1="TERMINAL")
    assert find_ledger_conflict(db, ip="10.0.0.8", org_node_id=1, mac="AA:BB:CC:DD:EE:08") is not None
    assert find_ledger_conflict(db, ip="10.0.0.8", org_node_id=1, mac="AA:BB:CC:DD:EE:09") is None
    # 同部门同 IP 两条 MAC 为空的记录，一条终端一条主机也不允许
    _asset(db, "10.0.0.9", mac=None, category_l1="终端设备")
    assert find_ledger_conflict(db, ip="10.0.0.9", org_node_id=1, mac=None) is not None
    assert find_ledger_conflict(db, ip="10.0.0.9", org_node_id=1, mac="AA:BB:CC:DD:EE:09") is None


def test_out_of_use_records_ignored(db):
    _asset(db, "10.0.1.1", mac=None, lifecycle_status="OUT_OF_USE")
    assert find_ledger_conflict(db, ip="10.0.1.1", org_node_id=1, mac=None) is None
    _asset(db, "10.0.1.2", mac="AA:BB:CC:DD:EE:12", lifecycle_status="OUT_OF_USE")
    assert find_ledger_conflict(db, ip="10.0.1.2", org_node_id=1, mac="AA:BB:CC:DD:EE:12") is None


def test_exclude_id_skips_the_edited_record(db):
    row = _asset(db, "10.0.1.3", mac="AA:BB:CC:DD:EE:13")
    assert find_ledger_conflict(db, ip="10.0.1.3", org_node_id=1, mac="AA:BB:CC:DD:EE:13",
                                exclude_id=row.id) is None


def test_empty_dept_is_compared_as_zero(db):
    _asset(db, "10.0.1.4", org_node_id=None, mac=None)
    assert find_ledger_conflict(db, ip="10.0.1.4", org_node_id=None, mac=None) is not None
    assert find_ledger_conflict(db, ip="10.0.1.4", org_node_id=1, mac=None) is None


def test_mac_normalized_before_compare(db):
    _asset(db, "10.0.1.5", mac="AA:BB:CC:DD:EE:15")
    assert find_ledger_conflict(db, ip="10.0.1.5", org_node_id=1, mac="aabbccddee15") is not None
    assert normalize_ledger_mac("aabbccddee11") == "AA:BB:CC:DD:EE:11"
    assert normalize_ledger_mac("00:00:00:00:00:00") is None
    assert normalize_ledger_mac("") is None


def test_conflict_message_follows_rule(db):
    with_mac = _asset(db, "10.0.1.6", mac="AA:BB:CC:DD:EE:16", asset_code="ZA-A-1")
    no_mac = _asset(db, "10.0.1.7", mac=None, asset_code="ZA-B-1")
    assert ledger_conflict_message(with_mac, mac="AA:BB:CC:DD:EE:16") == "该所属部门下此 IP + MAC 已在台账中存在（ZA-A-1）"
    assert ledger_conflict_message(no_mac, mac=None) == "该所属部门下此 IP 已有一条 MAC 为空的记录（ZA-B-1）"


# ---------- 索引定义 ----------

def _index(name):
    for index in DepartmentAsset.__table__.indexes:
        if index.name == name:
            return index
    raise AssertionError(f"缺少索引 {name}")


def test_old_unique_indexes_removed():
    names = {i.name for i in DepartmentAsset.__table__.indexes}
    assert not names & {"ux_asset_ip_active", "ux_asset_ip_nonterminal",
                        "ux_asset_terminal_ip_mac", "ux_asset_terminal_ip_nomac"}


@pytest.mark.parametrize("name, columns, where", [
    ("ux_asset_org_ip_mac", ["ip", "mac"],
     "lifecycle_status <> 'OUT_OF_USE' AND mac IS NOT NULL AND btrim(mac) <> ''"),
    ("ux_asset_org_ip_nomac", ["ip"],
     "lifecycle_status <> 'OUT_OF_USE' AND (mac IS NULL OR btrim(mac) = '')"),
])
def test_partial_unique_index_definitions(name, columns, where):
    index = _index(name)
    assert index.unique is True
    # 部门列是表达式 COALESCE(org_node_id, 0)，其余是普通列
    assert [c.name for c in index.columns] == columns
    assert str(index.expressions[0]) == "COALESCE(org_node_id, 0)"
    assert " ".join(str(index.dialect_options["postgresql"]["where"]).split()) == where


def test_std_host_has_ip_mac_index():
    index = next((i for i in StdAssetHost.__table__.indexes if i.name == "ix_std_host_ip_mac"), None)
    assert index is not None
    assert [c.name for c in index.columns] == ["ip", "mac"]


def test_ledger_has_ipv6_column():
    column = DepartmentAsset.__table__.columns["ipv6"]
    assert column.nullable is False and column.default.arg == ""


# ---------- IPv6 校验 ----------

@pytest.mark.parametrize("raw, expected", [
    (None, ""), ("", ""), ("fe80::1", "fe80::1"), ("FE80::0001", "fe80::1"),
    ("fe80::1,2001:db8::2", "fe80::1,2001:db8::2"), (" fe80::1 ， fe80::1 ", "fe80::1"),
])
def test_ipv6_kept_as_written(raw, expected):
    assert asset_v7._validate_ipv6(raw) == expected


@pytest.mark.parametrize("raw", ["not-an-address", "fe80::1,10.0.0.1", "fe80::1/64"])
def test_invalid_ipv6_rejected(raw):
    with pytest.raises(asset_v7.ApiError) as exc:
        asset_v7._validate_ipv6(raw)
    assert exc.value.status_code == 422


# ---------- 导入：库内重复检查、确认写入、同文件去重键 ----------

def _term_row(ip, mac="", org_node_id=1):
    return {
        "asset_name": f"terminal-{ip}",
        "ip": ip,
        "category_l1": "TERMINAL",
        "category_l2": "信创",
        "org_node_id": org_node_id,
        "deploy_env": "PROD",
        "mac": mac,
    }


def _device_row(ip, org_node_id=1):
    return {
        "asset_name": f"device-{ip}",
        "ip": ip,
        "category_l1": "NETWORK",
        "category_l2": "交换机",
        "org_node_id": org_node_id,
        "deploy_env": "PROD",
    }


def test_import_duplicate_is_dept_plus_ip_regardless_of_mac(db):
    # 同一部门同一 IP：台账里的 MAC 与导入行不同，也算重复
    _asset(db, "10.0.2.1", mac="AA:BB:CC:DD:EE:21")
    assert asset_v7_import._check_db_duplicate(db, "TPL-03", "IP资产信息", _term_row("10.0.2.1", "AABBCCDDEE22")) \
        == "E-ASSET-IP-DUP"
    # 同一部门同一 IP：台账里 MAC 为空，导入行带 MAC，同样算重复
    _asset(db, "10.0.2.2", mac=None)
    assert asset_v7_import._check_db_duplicate(db, "TPL-03", "IP资产信息", _term_row("10.0.2.2", "AABBCCDDEE22")) \
        == "E-ASSET-IP-DUP"
    # 已退库记录不算
    _asset(db, "10.0.2.3", mac=None, lifecycle_status="OUT_OF_USE")
    assert asset_v7_import._check_db_duplicate(db, "TPL-03", "IP资产信息", _term_row("10.0.2.3")) is None


def test_import_same_ip_in_other_dept_is_not_duplicate(db):
    _asset(db, "10.0.2.4", mac=None)
    assert asset_v7_import._check_db_duplicate(db, "TPL-03", "IP资产信息", _term_row("10.0.2.4", org_node_id=2)) is None
    assert asset_v7_import._check_db_duplicate(db, "TPL-04", "IP资产信息", _device_row("10.0.2.4", org_node_id=2)) is None
    assert find_ledger_duplicate_by_dept_ip(db, ip="10.0.2.4", org_node_id=2) is None
    assert find_ledger_duplicate_by_dept_ip(db, ip="10.0.2.4", org_node_id=1) is not None


def test_dup_message_says_dept_and_ip():
    message = asset_v7_import._dup_message("E-ASSET-IP-DUP", _term_row("1.1.1.1", "AA"))
    assert "所属部门和内网 IP 重复" in message and "1.1.1.1" in message
    assert asset_v7_import._dup_message("E-ASSET-IP-DUP", _device_row("1.1.1.1")) \
        == "所属部门和内网 IP 重复：该部门下 IP 1.1.1.1 在台账中已存在（非退库记录）"


@pytest.mark.parametrize("code, expected", [
    ("E-ASSET-IP-DUP", "所属部门和内网 IP 在台账中已存在（非退库记录）"),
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
    existing = _asset(db, "10.0.5.2")
    existing.serial_no = "SN-STEP1-001"
    db.commit()
    row = _device_row("10.0.5.1")
    row["serial_no"] = "SN-STEP1-001"
    code = asset_v7_import._check_db_duplicate(db, "TPL-04", "IP资产信息", row)
    assert code == "E-DEV-SN-DUP"
    assert asset_v7_import._dup_message(code, row) == "序列号已存在"


def test_confirm_asset_import_rejects_dept_ip_duplicates(db):
    _asset(db, "10.0.3.1", mac="AA:BB:CC:DD:EE:31")
    _asset(db, "10.0.3.2", mac=None)
    for row in (
        _device_row("10.0.3.1"),
        _term_row("10.0.3.1", "AA:BB:CC:DD:EE:32"),
        _term_row("10.0.3.2", "AA:BB:CC:DD:EE:32"),
        _term_row("10.0.3.2"),
    ):
        with pytest.raises(RowError) as exc:
            asset_v7_import._confirm_asset_import(db, row, None, None)
        assert exc.value.code == "E-ASSET-IP-DUP"
        assert "所属部门和内网 IP 重复" in exc.value.message


def test_terminal_file_key_is_dept_plus_ip(db):
    base = {"资产一级分类": "终端资产", "资产二级分类": "信创", "资产名称": "终端A", "内网IP": "10.0.4.1",
            "所属单位/部门": "运维部", "终端分组": "运营中心"}
    keys = set()
    for mac in ("AA:BB:CC:DD:EE:41", "AA:BB:CC:DD:EE:42", None):
        row = dict(base) if mac is None else {**base, "MAC地址": mac}
        _, key = asset_v7_import._validate_row(db, "TPL-03", "IP资产信息", row, set(), set())
        keys.add(key)
    # 同一部门同一 IP，MAC 不同也是同一个键
    assert keys == {"1|10.0.4.1"}

    _, other_dept = asset_v7_import._validate_row(
        db, "TPL-03", "IP资产信息", {**base, "所属单位/部门": "教育局"}, set(), set())
    assert other_dept == "2|10.0.4.1"


def test_file_rows_with_same_dept_and_ip_fail(db):
    base = {"资产一级分类": "终端资产", "资产二级分类": "信创", "资产名称": "终端A", "内网IP": "10.0.4.2",
            "所属单位/部门": "运维部", "终端分组": "运营中心"}
    rows = [
        {"row_no": 5, "values": dict(base)},
        {"row_no": 6, "values": {**base, "MAC地址": "AA:BB:CC:DD:EE:42"}},
        {"row_no": 7, "values": {**base, "所属单位/部门": "教育局"}},
    ]
    template = {"code": "TPL-03", "sheets": ["IP资产信息"]}
    results = asset_v7_import._build_rows(
        db, "TPL-03", template, {"IP资产信息": rows},
    )
    by_row = {r["row_no"]: r for r in results}
    # 第 5 行有效；第 6 行与第 5 行是同部门同 IP，判为重复；第 7 行是另一个部门，可以导入
    assert by_row[5]["status"] == "VALID"
    assert by_row[6]["status"] == "ERROR" and by_row[6]["error_code"] == "E-VAL-DUP"
    assert "所属部门和内网 IP" in by_row[6]["error_message"]
    assert by_row[7]["status"] == "VALID"
