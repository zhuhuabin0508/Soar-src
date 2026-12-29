"""三份业务模板（信息系统列表、终端资产、设备资产）的识别与行校验测试。

覆盖：桌面原件能识别列名且不误读参考页；下载的模板能按「前 4 行跳过」回读；
必填、等保三列、终端二级分类、部门重名、分类对不上、所属云不校验枚举、
立项年份 CLXT、部署环境范围、子系统名称按系统是否填写子系统判断；
非终端 IP 重复、终端 IP+MAC 重复。
"""
import asyncio
import io
import shutil
import sys
from pathlib import Path

import pytest
from sqlalchemy import JSON, create_engine, event, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api.v1 import asset_v7_import as imp
from app.api.v1.asset_v7_import import RowError, TEMPLATES
from app.database import Base
from app.models.asset_v7 import (
    AssetCategory,
    AssetImportDeptBinding,
    BusinessSubsystem,
    BusinessSystem,
    BusinessSystemAlias,
    ServerRoom,
)
from app.models.department_asset import DepartmentAsset
from app.models.org_node import OrgNode

DESKTOP = Path(r"C:\Users\hanXinYue\Desktop\信息脱敏")
ORIGINALS = {"TPL-01": "信息系统列表 (1).xlsx", "TPL-03": "终端资产模板.xlsx", "TPL-04": "设备资产模板.xlsx"}

_TABLES = [
    OrgNode.__table__, AssetImportDeptBinding.__table__, BusinessSystem.__table__,
    BusinessSystemAlias.__table__, BusinessSubsystem.__table__, ServerRoom.__table__,
    DepartmentAsset.__table__, AssetCategory.__table__,
]


_DB = None


@pytest.fixture(autouse=True)
def _db_session():
    global _DB
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)

    @event.listens_for(engine, "connect")
    def _register_btrim(dbapi_connection, _record):
        # 已有的系统匹配函数用了 PostgreSQL 的 btrim，SQLite 里补一个同名的
        dbapi_connection.create_function("btrim", 1, lambda value: value.strip() if isinstance(value, str) else value)
    # SQLite 渲染不了 PostgreSQL 的 ARRAY / JSONB，测试期间按普通 JSON 处理，结束时恢复
    swapped = [(column, column.type) for table in _TABLES for column in table.columns
               if isinstance(column.type, (ARRAY, JSONB))]
    for column, _ in swapped:
        column.type = JSON()
    Base.metadata.create_all(engine, tables=_TABLES)
    with engine.begin() as conn:
        # SQLite 不认 postgresql_where，部分唯一索引会被建成不带条件的普通唯一索引；这里只测导入规则
        for name in ("ux_asset_org_ip_mac", "ux_asset_org_ip_nomac"):
            conn.execute(text(f"DROP INDEX {name}"))
    session = sessionmaker(bind=engine, autoflush=False, autocommit=False)()
    session.add(OrgNode(name="运维部", status="active"))
    session.add(BusinessSystem(system_code="ERP-1", system_name="ERP系统", status="ACTIVE", version=1,
                               deploy_env="PROD"))
    session.commit()
    _DB = session
    try:
        yield session
    finally:
        _DB = None
        session.close()
        engine.dispose()
        for column, original_type in swapped:
            column.type = original_type


SYSTEM_ROW = {
    "系统名称": "ERP系统", "立项年份": "CLXT", "系统分类": "公众平台类", "系统二级分类": "其他",
    "部署环境": "生产、测试", "部署位置": "政务网", "系统状态": "生产", "系统类型": "统建",
    "等保级别": "等保三级", "等保名称": "ERP等保系统", "是否关基": "是", "等保备案编号": "44000-00-00",
    "等保测评情况": "已测评", "访问地址/域名": "http://a.com.cn\nhttp://b.com.cn", "所属单位/部门": "运维部",
    "业务负责人": "张三", "运维单位/部门": "运维部", "运维负责人": "李四",
    "网络资产安全责任单位/部门": "运维部", "安全责任人": "王五", "备注": "",
}
SUBSYSTEM_ROW = {
    "系统名称": "ERP系统", "子系统名称": "ERP门户", "系统二级分类": "其他", "部署环境": "测试",
    "子系统状态": "生产在用", "访问地址/域名": "http://erp.com.cn", "所属单位/部门": "运维部",
    "业务负责人": "张三", "运维单位/部门": "运维部", "运维负责人": "李四",
    "网络资产安全责任单位/部门": "运维部", "安全责任人": "王五", "备注": "",
}
LINK_ROW = {
    "系统名称": "ERP系统", "子系统名称": "", "部署环境": "生产", "资产名称": "ERP系统服务器1",
    "内网IP": "10.0.0.10", "资产一级分类": "虚拟服务器", "资产二级分类": "应用服务器",
    "互联网出口IP": "1.2.3.5", "EIP": "", "机柜": "A01", "U位": "12U", "MAC地址": "",
    "标签": "", "域名": "", "系统运维单位/部门": "", "系统运维单位运维负责人": "",
    "网络资产安全责任单位/部门": "运维部", "安全责任人": "王五", "设备厂商": "中枢",
    "设备型号": "1011.5.13", "所属机房": "", "备注": "", "所属云": "云下",
}
TERMINAL_ROW = {
    "资产一级分类": "终端资产", "资产二级分类": "信创", "资产名称": "华为台式电脑10.0.0.8",
    "内网IP": "10.0.0.8", "所属单位/部门": "运维部", "MAC地址": "", "终端分组": "运营中心",
    "终端使用人": "李响",
}
DEVICE_ROW = {
    "资产一级分类": "安全设备", "资产二级分类": "防火墙", "资产名称": "边界防火墙",
    "内网IP": "10.0.0.9", "互联网出口IP": "1.2.3.4", "EIP": "", "机柜": "", "U位": "",
    "MAC地址": "", "应用运维单位/部门": "运维部", "应用运维单位运维负责人": "李响",
    "网络资产安全责任单位/部门": "运维部", "安全责任人": "王五", "设备厂商": "北信源",
    "设备型号": "1011.5.13", "所属机房": "", "备注": "",
}


def _row(code, sheet, values, **extra):
    """直接校验一行，返回归一后的数据；失败时抛出 RowError。"""
    normalized, _key = imp._validate_row(_DB, code, sheet, dict(values), set(), set(), **extra)
    return normalized


def _error(code, sheet, values, **extra):
    with pytest.raises(RowError) as exc:
        _row(code, sheet, values, **extra)
    return exc.value


def _build(code, parsed):
    return imp._build_rows(_DB, code, TEMPLATES[code], parsed)


def _by_ip(rows):
    return {row["normalized"]["ip"]: row for row in rows if row.get("normalized") and "ip" in row["normalized"]}


# ---------- 三份桌面原件 ----------

@pytest.mark.skipif(not DESKTOP.is_dir(), reason="本机没有桌面模板原件")
@pytest.mark.parametrize("code", ["TPL-01", "TPL-03", "TPL-04"])
def test_desktop_original_columns_are_recognized(code, tmp_path):
    # 不改桌面原件：复制到临时文件再读
    copy = tmp_path / ORIGINALS[code]
    shutil.copyfile(DESKTOP / ORIGINALS[code], copy)
    before = (DESKTOP / ORIGINALS[code]).stat().st_mtime_ns
    parsed, detection = imp._parse_upload(copy.name, copy.read_bytes(), TEMPLATES[code])
    assert (DESKTOP / ORIGINALS[code]).stat().st_mtime_ns == before
    for sheet, columns in TEMPLATES[code]["sheets"].items():
        mapped = set(detection[sheet]["mapped"].values())
        assert mapped == set(columns), f"{sheet} 识别到的列不对"
        # 序号是行号，不导入；参考页（现有部门 / 现有机房 / 资产分类）不会被当成业务表
        assert "序号" not in detection[sheet]["mapped"]
        assert parsed[sheet] == []
        assert detection[sheet]["header_row"] == 1
    # 参考页（现有部门 / 现有机房 / 资产分类）不会被当成业务表
    assert all(detection[s]["source_sheet"] not in ("现有部门", "现有机房", "资产分类") for s in detection)


def test_list_templates_exposes_three_business_templates_and_keeps_old_ones():
    items = {item["template_code"]: item for item in imp.list_templates()["items"]}
    assert set(items) == {"TPL-01", "TPL-03", "TPL-04", "TPL-05", "TPL-06", "TPL-07", "TPL-08"}
    assert items["TPL-01"]["template_name"] == "信息系统列表"
    assert items["TPL-03"]["template_name"] == "终端资产模板"
    assert items["TPL-04"]["template_name"] == "设备资产模板"
    assert items["TPL-01"]["sheets"] == ["信息系统信息", "子系统信息", "关联IP资产信息"]
    assert items["TPL-03"]["sheets"] == ["IP资产信息"] and items["TPL-04"]["sheets"] == ["IP资产信息"]
    assert "内网IP" in items["TPL-03"]["columns"]["IP资产信息"]
    assert "互联网出口IP" not in items["TPL-03"]["columns"]["IP资产信息"]
    assert "互联网出口IP" in items["TPL-04"]["columns"]["IP资产信息"]
    assert "所属云" in items["TPL-01"]["row_required"]["关联IP资产信息"]
    # 旧模板不再冒充三份业务模板
    assert "可直接上传" not in items["TPL-08"]["hint"]
    assert all(item["template_version"] == "v2.0" for item in items.values())


@pytest.mark.parametrize("code", ["TPL-01", "TPL-03", "TPL-04"])
def test_downloaded_template_reads_back_and_skips_first_four_rows(code):
    response = imp.download_template(code, _DB)
    disposition = response.headers.get("content-disposition") or ""
    from urllib.parse import unquote
    assert unquote(disposition).endswith(f"{TEMPLATES[code]['name']}.xlsx")
    assert f"{code}_" not in unquote(disposition)

    async def collect():
        return b"".join([chunk async for chunk in response.body_iterator])

    raw = asyncio.run(collect())
    parsed, detection = imp._parse_upload("download.xlsx", raw, TEMPLATES[code])
    for sheet, columns in TEMPLATES[code]["sheets"].items():
        assert set(detection[sheet]["mapped"].values()) == set(columns)
        assert parsed[sheet] == []


@pytest.mark.parametrize("code", ["TPL-01", "TPL-03", "TPL-04"])
def test_downloaded_template_has_original_like_style(code):
    from openpyxl import load_workbook

    response = imp.download_template(code, _DB)

    async def collect():
        return b"".join([chunk async for chunk in response.body_iterator])

    raw = asyncio.run(collect())
    wb = load_workbook(io.BytesIO(raw))
    try:
        sheet_name = next(iter(TEMPLATES[code]["sheets"]))
        ws = wb[sheet_name]
        assert ws.freeze_panes == "A5"
        assert ws["A1"].value == "序号"
        assert ws["A1"].font.name == "微软雅黑" and ws["A1"].font.bold
        assert ws["A2"].value == "格式要求" and ws["A2"].alignment.wrap_text
        assert ws["A3"].value == "示例"
        assert ws["A4"].value == "提示说明"
        assert ws.row_dimensions[2].height >= 70
        assert "说明" in wb.sheetnames
        assert "现有部门" in wb.sheetnames
        if code in ("TPL-01", "TPL-04"):
            assert "资产分类" in wb.sheetnames
            assert "现有机房" in wb.sheetnames
        # 空白填写行不能带序号，否则会被当成正式数据
        assert ws["A5"].value in (None, "")
    finally:
        wb.close()


def _download_workbook(code):
    from openpyxl import load_workbook

    response = imp.download_template(code, _DB)

    async def collect():
        return b"".join([chunk async for chunk in response.body_iterator])

    return load_workbook(io.BytesIO(asyncio.run(collect())))


def _dept_dropdown_columns(ws):
    found = []
    for dv in ws.data_validations.dataValidation:
        if dv.formula1 == "_dept_names":
            found.append(str(dv.sqref))
    return found


@pytest.mark.parametrize("code, sheet, columns", [
    ("TPL-01", "信息系统信息", ["P", "R", "T"]),
    ("TPL-01", "子系统信息", ["H", "J", "L"]),
    ("TPL-01", "关联IP资产信息", ["P", "R"]),
    ("TPL-03", "IP资产信息", ["F"]),
    ("TPL-04", "IP资产信息", ["K", "M"]),
])
def test_department_columns_use_latest_org_dropdown(code, sheet, columns):
    parent = OrgNode(name="总部", status="active", sort_order=1)
    _DB.add(parent)
    _DB.flush()
    _DB.add(OrgNode(name="信息中心", parent_id=parent.id, status="active", sort_order=1))
    _DB.add(OrgNode(name="已停用部门", status="disabled"))
    _DB.commit()

    wb = _download_workbook(code)
    try:
        ws = wb[sheet]
        ranges = " ".join(_dept_dropdown_columns(ws))
        for letter in columns:
            assert f"{letter}5:{letter}504" in ranges
        # 部门名单写在隐藏列表里，下载时带上当前启用部门的路径，停用部门不进下拉
        dept_names = []
        for col in wb["_lists"].iter_cols(min_row=1, max_col=wb["_lists"].max_column, max_row=wb["_lists"].max_row):
            values = [cell.value for cell in col if cell.value]
            if "运维部" in values:
                dept_names = values
                break
        assert "运维部" in dept_names
        assert "总部" in dept_names
        assert "总部 / 信息中心" in dept_names
        assert "已停用部门" not in dept_names
        ref = wb["现有部门"]
        assert [cell.value for cell in ref[1]] == ["序号", "部门名称", "部门编码", "组织路径"]
        ref_names = [ref.cell(row=row, column=2).value for row in range(2, ref.max_row + 1)]
        assert "信息中心" in ref_names
        assert "已停用部门" not in ref_names
        path_by_name = {
            ref.cell(row=row, column=2).value: ref.cell(row=row, column=4).value
            for row in range(2, ref.max_row + 1)
        }
        assert path_by_name["信息中心"] == "总部 / 信息中心"
        assert "_dept_names" in wb.defined_names
    finally:
        wb.close()


# ---------- 信息系统列表 ----------

def test_system_row_passes_with_clxt_and_multi_env():
    out = _row("TPL-01", "信息系统信息", SYSTEM_ROW)
    assert out["project_year_text"] == "CLXT" and "project_year" not in out
    assert out["deploy_envs"] == ["PROD", "TEST"] and out["deploy_env"] == "PROD"
    assert out["access_urls"] == ["http://a.com.cn", "http://b.com.cn"]
    assert out["biz_owner"] == "张三" and out["net_sec_owner"] == "王五"
    assert out["category_l1"] == "PUBLIC" and out["system_type"] == "CENTRAL"
    assert out["mlps_level"] == "3" and out["mlps_name"] == "ERP等保系统"
    assert out["mlps_record_no"] == "44000-00-00" and out["mlps_evaluated"] == "已测评"


@pytest.mark.parametrize("year, expected", [("2024", 2024), ("CLXT", None), ("clxt", None)])
def test_project_year_accepts_four_digit_year_or_clxt(year, expected):
    out = _row("TPL-01", "信息系统信息", {**SYSTEM_ROW, "立项年份": year})
    assert out.get("project_year") == expected


@pytest.mark.parametrize("year", ["", "abc", "24", "2024年立项"])
def test_project_year_rejects_other_values(year):
    assert _error("TPL-01", "信息系统信息", {**SYSTEM_ROW, "立项年份": year}).code in ("E-VAL-001", "E-VAL-005")


@pytest.mark.parametrize("column", ["系统名称", "系统分类", "部署环境", "系统状态", "系统类型", "访问地址/域名",
                                    "业务负责人", "运维负责人", "安全责任人", "系统二级分类"])
def test_system_row_missing_required_is_rejected(column):
    error = _error("TPL-01", "信息系统信息", {**SYSTEM_ROW, column: ""})
    assert error.code == "E-VAL-001" and column in error.message


@pytest.mark.parametrize("column", ["等保名称", "等保备案编号", "等保测评情况"])
def test_system_row_requires_three_mlps_columns(column):
    # 桌面模板第 2 行这三列写的是非必填，导入时按必填处理
    error = _error("TPL-01", "信息系统信息", {**SYSTEM_ROW, column: ""})
    assert error.code == "E-VAL-001" and column in error.message


@pytest.mark.parametrize("column, value", [("系统分类", "其他类"), ("部署环境", "生产、正式"), ("系统状态", "上线"),
                                           ("系统类型", "代建"), ("等保级别", "等保四级"), ("部署位置", "火星")])
def test_system_row_rejects_values_outside_options(column, value):
    assert _error("TPL-01", "信息系统信息", {**SYSTEM_ROW, column: value}).code == "E-VAL-003"


def test_optional_columns_may_be_empty():
    out = _row("TPL-01", "信息系统信息", {**SYSTEM_ROW, "部署位置": "", "是否关基": ""})
    assert "deploy_location" not in out and "is_critical_infra" not in out


def test_system_name_duplicated_in_file_is_rejected():
    rows = _build("TPL-01", {"信息系统信息": [
        {"row_no": 5, "values": SYSTEM_ROW},
        {"row_no": 6, "values": {**SYSTEM_ROW, "系统状态": "测试"}},
        {"row_no": 7, "values": dict(SYSTEM_ROW)},
    ]})
    assert [row["status"] for row in rows] == ["VALID", "ERROR", "DUPLICATE"]
    assert rows[1]["error_message"].startswith("与第 5 行是同一条数据，但内容不一致")


def test_subsystem_env_must_be_within_system_envs():
    # 同一文件里系统填的是「生产、测试」
    rows = _build("TPL-01", {
        "信息系统信息": [{"row_no": 5, "values": SYSTEM_ROW}],
        "子系统信息": [{"row_no": 5, "values": {**SUBSYSTEM_ROW, "部署环境": "灾备"}}],
    })
    assert rows[1]["status"] == "ERROR" and "部署环境" in rows[1]["error_message"]
    ok = _build("TPL-01", {
        "信息系统信息": [{"row_no": 5, "values": SYSTEM_ROW}],
        "子系统信息": [{"row_no": 5, "values": SUBSYSTEM_ROW}],
    })
    assert ok[1]["status"] == "VALID"


# ---------- 关联IP资产信息 ----------

def test_link_row_passes_and_cloud_is_not_validated():
    out = _row("TPL-01", "关联IP资产信息", {**LINK_ROW, "所属云": "随便写的一个云"})
    assert out["cloud"] == "随便写的一个云"
    assert out["category_l1"] == "VM" and out["category_l2"] == "应用服务器"
    assert out["ip_external"] == "1.2.3.5" and out["system_name"] == "ERP系统"


def test_link_row_requires_external_ip_and_cloud():
    for column in ("互联网出口IP", "所属云"):
        error = _error("TPL-01", "关联IP资产信息", {**LINK_ROW, column: ""})
        assert error.code == "E-VAL-001" and column in error.message


@pytest.mark.parametrize("l1, l2", [("虚拟服务器", "防火墙"), ("安全设备", "信创"), ("不存在的分类", "其他")])
def test_link_row_category_must_match(l1, l2):
    error = _error("TPL-01", "关联IP资产信息", {**LINK_ROW, "资产一级分类": l1, "资产二级分类": l2})
    assert error.code == "E-VAL-003"


def test_link_row_category_accepts_full_width_parentheses():
    out = _row("TPL-01", "关联IP资产信息",
               {**LINK_ROW, "资产一级分类": "安全设备", "资产二级分类": "上网行为管理(AC)"})
    assert out["category_l2"] == "上网行为管理（AC）"


def test_link_row_subsystem_required_only_when_system_has_subsystems():
    # 平台里该系统没有子系统：可以空
    assert "subsystem_name" not in _row("TPL-01", "关联IP资产信息", LINK_ROW)
    # 同一文件里给该系统填了子系统：关联 IP 表这一列必填，且必须是已有的子系统名称
    rows = _build("TPL-01", {
        "信息系统信息": [{"row_no": 5, "values": SYSTEM_ROW}],
        "子系统信息": [{"row_no": 5, "values": SUBSYSTEM_ROW}],
        "关联IP资产信息": [
            {"row_no": 5, "values": LINK_ROW},
            {"row_no": 6, "values": {**LINK_ROW, "子系统名称": "不存在的子系统"}},
            {"row_no": 7, "values": {**LINK_ROW, "内网IP": "10.0.0.11", "子系统名称": "ERP门户", "部署环境": "灾备"}},
        ],
    })
    assert rows[2]["status"] == "ERROR" and "子系统名称" in rows[2]["error_message"]
    assert rows[3]["status"] == "ERROR" and rows[3]["error_code"] == "E-SUB-404"
    # 子系统填的是「测试」，部署环境不能选「灾备」
    assert rows[4]["status"] == "ERROR" and "部署环境" in rows[4]["error_message"]


def test_link_row_domain_only_allowed_for_web_tag():
    error = _error("TPL-01", "关联IP资产信息", {**LINK_ROW, "域名": "http://a.com.cn"})
    assert error.code == "E-VAL-002"
    out = _row("TPL-01", "关联IP资产信息", {**LINK_ROW, "域名": "http://a.com.cn", "标签": "Web应用"})
    assert out["domains"] == ["http://a.com.cn"] and out["extra_fields"]["tags"] == ["Web应用"]
    assert _error("TPL-01", "关联IP资产信息", {**LINK_ROW, "标签": "其他"}).code == "E-VAL-003"


def test_link_row_room_must_exist_in_room_settings():
    assert _error("TPL-01", "关联IP资产信息", {**LINK_ROW, "所属机房": "不存在的机房"}).code == "E-ROOM-404"
    _DB.add(ServerRoom(room_code="R-1", room_name="方大城"))
    _DB.commit()
    assert _row("TPL-01", "关联IP资产信息", {**LINK_ROW, "所属机房": "方大城"})["room_id"]


def test_link_row_requires_known_system():
    assert _error("TPL-01", "关联IP资产信息", {**LINK_ROW, "系统名称": "没有的系统"}).code == "E-SYS-404"


# ---------- 终端资产 ----------

def test_terminal_row_passes_without_mac():
    out = _row("TPL-03", "IP资产信息", TERMINAL_ROW)
    assert out["category_l1"] == "TERMINAL" and out["category_l2"] == "信创"
    assert "mac" not in out and out["terminal_group"] == "运营中心" and out["terminal_user"] == "李响"


def test_terminal_second_category_rejects_other():
    error = _error("TPL-03", "IP资产信息", {**TERMINAL_ROW, "资产二级分类": "其他"})
    assert error.code == "E-VAL-003" and "信创、非信创" in error.message


def test_terminal_first_category_must_be_terminal():
    assert _error("TPL-03", "IP资产信息", {**TERMINAL_ROW, "资产一级分类": "安全设备"}).code == "E-VAL-003"


@pytest.mark.parametrize("column", ["资产一级分类", "资产二级分类", "资产名称", "内网IP", "所属单位/部门", "终端分组"])
def test_terminal_row_missing_required_is_rejected(column):
    assert _error("TPL-03", "IP资产信息", {**TERMINAL_ROW, column: ""}).code == "E-VAL-001"


def test_terminal_same_ip_different_mac_in_one_file_fails():
    # 文件内部重复按所属部门 + IP 判断：同一 IP 的第二行即使 MAC 不同也判重复
    rows = _build("TPL-03", {"IP资产信息": [
        {"row_no": 5, "values": {**TERMINAL_ROW, "MAC地址": "AA:BB:CC:DD:EE:01"}},
        {"row_no": 6, "values": {**TERMINAL_ROW, "MAC地址": "AA:BB:CC:DD:EE:02"}},
        {"row_no": 7, "values": {**TERMINAL_ROW, "MAC地址": "AA:BB:CC:DD:EE:01"}},
    ]})
    assert [row["status"] for row in rows] == ["VALID", "ERROR", "DUPLICATE"]
    assert rows[1]["error_code"] == "E-VAL-DUP" and "所属部门和内网 IP" in rows[1]["error_message"]


@pytest.mark.parametrize("code, sheet, row", [
    ("TPL-01", "关联IP资产信息", LINK_ROW), ("TPL-03", "IP资产信息", TERMINAL_ROW),
    ("TPL-04", "IP资产信息", DEVICE_ROW),
])
@pytest.mark.parametrize("mac", [
    "00-00-00-00-00-00", "FF:FF:FF:FF:FF:FF", "01:00:5E:00:00:01", "33:33:00:00:00:01",
    "not-a-mac", "62:85:20:52:41:53,62:85:20:52:41:53",
])
def test_invalid_mac_fails_the_row(code, sheet, row, mac):
    """导入对 MAC 的判断与台账一致：全零、广播、组播、写不成单个地址的都拒收，不再当作没填。"""
    error = _error(code, sheet, {**row, "MAC地址": mac})
    assert error.code == "E-VAL-002" and "MAC地址" in error.message


@pytest.mark.parametrize("code, sheet, row", [
    ("TPL-01", "关联IP资产信息", LINK_ROW), ("TPL-03", "IP资产信息", TERMINAL_ROW),
    ("TPL-04", "IP资产信息", DEVICE_ROW),
])
def test_valid_mac_is_normalized_and_kept(code, sheet, row):
    out = _row(code, sheet, {**row, "MAC地址": "5a-fb-36-29-18-e1"})
    assert out["mac"] == "5A:FB:36:29:18:E1"


# ---------- 设备资产 ----------

def test_device_row_passes():
    out = _row("TPL-04", "IP资产信息", DEVICE_ROW)
    assert out["category_l1"] == "SECURITY" and out["category_l2"] == "防火墙"
    assert out["org_node_id"] == out["app_ops_org_id"] == out["net_sec_org_id"]
    assert out["app_ops_owner"] == "李响" and out["security_owner"] == "王五"
    assert out["ip_external"] == "1.2.3.4"


@pytest.mark.parametrize("column", ["资产一级分类", "资产二级分类", "资产名称", "内网IP", "互联网出口IP",
                                    "应用运维单位/部门", "应用运维单位运维负责人",
                                    "网络资产安全责任单位/部门", "安全责任人"])
def test_device_row_missing_required_is_rejected(column):
    assert _error("TPL-04", "IP资产信息", {**DEVICE_ROW, column: ""}).code == "E-VAL-001"


def test_device_category_limited_to_five_device_categories():
    error = _error("TPL-04", "IP资产信息", {**DEVICE_ROW, "资产一级分类": "虚拟服务器", "资产二级分类": "应用服务器"})
    assert error.code == "E-VAL-003" and "安全设备" in error.message


@pytest.mark.parametrize("l2", ["交换机", "其他", "视频监控", "打印机"])
def test_device_accepts_each_family(l2):
    l1 = {"交换机": "网络设备", "其他": "办公外设", "视频监控": "物联网设备", "打印机": "办公外设"}[l2]
    out = _row("TPL-04", "IP资产信息", {**DEVICE_ROW, "资产一级分类": l1, "资产二级分类": l2})
    assert out["category_l2"] == l2


# ---------- 部门匹配与库内重复 ----------

@pytest.mark.parametrize("code, sheet, row", [
    ("TPL-01", "信息系统信息", SYSTEM_ROW), ("TPL-01", "关联IP资产信息", LINK_ROW),
    ("TPL-03", "IP资产信息", TERMINAL_ROW), ("TPL-04", "IP资产信息", DEVICE_ROW),
])
def test_unknown_department_fails_the_row(code, sheet, row):
    dept_col = "所属单位/部门" if "所属单位/部门" in row else "应用运维单位/部门"
    row = {**row, dept_col: "找不到的部门"}
    if "网络资产安全责任单位/部门" in row:
        row["网络资产安全责任单位/部门"] = "找不到的部门"
    assert _error(code, sheet, row).code == "E-ORG-404"


def test_ambiguous_department_fails_the_row():
    _DB.add(OrgNode(name="信息中心", status="active"))
    _DB.add(OrgNode(name="信息中心", status="active"))
    _DB.commit()
    _DB.expire_all()
    _DB.info.pop("_import_org_index", None)
    for code, sheet, row in (("TPL-01", "信息系统信息", SYSTEM_ROW), ("TPL-04", "IP资产信息", DEVICE_ROW)):
        error = _error(code, sheet, {**row, "运维单位/部门": "信息中心", "应用运维单位/部门": "信息中心"})
        assert error.code == "E-ORG-AMB"


def test_department_matches_code_path_and_dropdown_label():
    parent = OrgNode(name="总部", code="10", status="active")
    _DB.add(parent)
    _DB.flush()
    child = OrgNode(name="信息中心", code="11", parent_id=parent.id, status="active")
    other = OrgNode(name="信息中心", code="12", status="active")
    _DB.add_all([child, other])
    _DB.commit()
    _DB.info.pop("_import_org_index", None)

    by_code = _row("TPL-04", "IP资产信息", {**DEVICE_ROW, "应用运维单位/部门": "11"})
    by_path = _row("TPL-04", "IP资产信息", {**DEVICE_ROW, "应用运维单位/部门": "总部 / 信息中心"})
    by_label = _row("TPL-04", "IP资产信息", {**DEVICE_ROW, "应用运维单位/部门": "总部 / 信息中心 [11]"})
    assert by_code["org_node_id"] == child.id
    assert by_path["org_node_id"] == child.id
    assert by_label["org_node_id"] == child.id
    assert _error("TPL-04", "IP资产信息", {**DEVICE_ROW, "应用运维单位/部门": "信息中心"}).code == "E-ORG-AMB"


def test_department_dropdown_includes_path_and_code():
    parent = OrgNode(name="总部", code="10", status="active", sort_order=1)
    _DB.add(parent)
    _DB.flush()
    _DB.add(OrgNode(name="信息中心", code="11", parent_id=parent.id, status="active", sort_order=1))
    _DB.commit()

    wb = _download_workbook("TPL-04")
    try:
        labels = []
        for col in wb["_lists"].iter_cols(min_row=1, max_col=wb["_lists"].max_column, max_row=wb["_lists"].max_row):
            values = [cell.value for cell in col if cell.value]
            if "总部 [10]" in values:
                labels = values
                break
        assert "总部 [10]" in labels
        assert "总部 / 信息中心 [11]" in labels
    finally:
        wb.close()


def test_non_terminal_ip_duplicate_in_ledger_is_reported():
    # 导入判重只看所属部门 + 内网 IP，不看 MAC
    _DB.add(DepartmentAsset(asset_code="ZA-T-1", asset_name="已有设备", ip="10.0.0.9", org_node_id=_ops_dept_id(),
                            category_l1="NETWORK", lifecycle_status="IN_USE", review_status="APPROVED", version=1))
    _DB.commit()
    rows = _build("TPL-04", {"IP资产信息": [{"row_no": 5, "values": DEVICE_ROW}]})
    assert rows[0]["status"] == "DUPLICATE" and rows[0]["error_code"] == "E-ASSET-IP-DUP"
    assert "所属部门和内网 IP 重复" in rows[0]["error_message"] and "10.0.0.9" in rows[0]["error_message"]


def test_terminal_same_dept_ip_is_duplicate_whatever_the_mac():
    # 同一部门同一 IP：MAC 相同或不同、台账里有 MAC 或没有 MAC，都算重复
    _DB.add(DepartmentAsset(asset_code="ZA-T-2", asset_name="已有终端", ip="10.0.0.8", mac="AA:BB:CC:DD:EE:08",
                            org_node_id=_ops_dept_id(),
                            category_l1="TERMINAL", lifecycle_status="IN_USE", review_status="APPROVED", version=1))
    _DB.commit()
    same = _build("TPL-03", {"IP资产信息": [{"row_no": 5, "values": {**TERMINAL_ROW, "MAC地址": "AA-BB-CC-DD-EE-08"}}]})
    other = _build("TPL-03", {"IP资产信息": [{"row_no": 5, "values": {**TERMINAL_ROW, "MAC地址": "AA:BB:CC:DD:EE:99"}}]})
    no_mac = _build("TPL-03", {"IP资产信息": [{"row_no": 5, "values": dict(TERMINAL_ROW)}]})
    assert [row["status"] for row in same + other + no_mac] == ["DUPLICATE"] * 3


def test_same_ip_in_another_dept_can_be_imported():
    _DB.add(OrgNode(name="教育局", status="active"))
    _DB.commit()
    _DB.expire_all()
    _DB.add(DepartmentAsset(asset_code="ZA-T-3", asset_name="运维部的设备", ip="10.0.0.9", org_node_id=_ops_dept_id(),
                            category_l1="NETWORK", lifecycle_status="IN_USE", review_status="APPROVED", version=1))
    _DB.commit()
    rows = _build("TPL-04", {"IP资产信息": [
        {"row_no": 5, "values": {**DEVICE_ROW, "应用运维单位/部门": "教育局"}},
    ]})
    assert rows[0]["status"] == "VALID", rows[0]["error_message"]


def _ops_dept_id():
    return _DB.query(OrgNode).filter(OrgNode.name == "运维部").first().id


def test_tpl01_terminal_other_is_not_offered_and_is_rejected():
    wb = _download_workbook("TPL-01")
    try:
        rows = list(wb["资产分类"].iter_rows(min_row=2, values_only=True))
    finally:
        wb.close()
    terminal_l2 = [row[2] for row in rows if row and row[1] == "终端资产"]
    assert terminal_l2 == ["信创", "非信创"]
    error = _error("TPL-01", "关联IP资产信息", {**LINK_ROW, "资产一级分类": "终端资产", "资产二级分类": "其他"})
    assert error.code == "E-VAL-003" and "信创、非信创" in error.message


def test_tpl08_rejects_unknown_or_disabled_second_category():
    error = _error("TPL-08", "Sheet1", {
        "资产名称": "旧版导入设备", "IP": "10.0.0.18", "所属单位": "运维部",
        "资产一级分类": "网络设备", "资产二级分类": "不存在的细分",
    })
    assert error.code == "E-VAL-003" and "资产二级分类" in error.message


def test_renamed_category_is_accepted_by_import_and_download():
    from app.core.asset_categories import ensure_categories

    ensure_categories(_DB)
    parent = _DB.query(AssetCategory).filter(AssetCategory.code == "VM").one()
    parent.name = "云主机"
    _DB.commit()
    wb = _download_workbook("TPL-01")
    try:
        names = [row[1] for row in wb["资产分类"].iter_rows(min_row=2, values_only=True) if row and row[1]]
    finally:
        wb.close()
    assert "云主机" in names and "虚拟服务器" not in names
    out = _row("TPL-01", "关联IP资产信息", {**LINK_ROW, "资产一级分类": "云主机"})
    assert out["category_l1"] == "VM" and out["category_l2"] == "应用服务器"
