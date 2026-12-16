"""资产模块 V7 API：批量导入中心（PG-A04）。

对应《资产模块开发需求说明书 V7.0》第 7 章与第 9 章 API-A29~A31：

- ``GET  /asset/v7/imports/templates``                        模板元数据列表
- ``GET  /asset/v7/imports/templates/{template_code}/download`` 下载模板 xlsx
- ``POST /asset/v7/imports``                                  上传文件并校验（生成批次 + 行）
- ``GET  /asset/v7/imports``                                  批次列表
- ``GET  /asset/v7/imports/{batch_no}``                       批次详情与行（分页/筛选）
- ``POST /asset/v7/imports/{batch_no}/confirm``               确认写入业务表
- ``GET  /asset/v7/imports/{batch_no}/errors``                下载错误行 CSV

覆盖 7 个模板（TPL-01 ~ TPL-07）。确认写入按「逐行保存点」处理：单行失败只回滚
该行，其余行照常提交，结果逐行回传（V7 §8.10）。

权限沿用 ``asset_list:edit``（与 V7 其他写接口一致，见 asset_v7.py 说明）。
"""
from __future__ import annotations

import csv
import hashlib
import io
import ipaddress
import re
from datetime import date, datetime

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import StreamingResponse
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.api.v1.asset_v7 import (
    _next_asset_code,
    _next_order_no,
    _next_system_code,
)
from app.core.audit import log_audit
from app.core.timezone import beijing_now, to_beijing_iso
from app.database import get_db
from app.dependencies import get_current_user, require_permission
from app.models.asset_v7 import (
    ApiAsset,
    AssetImportBatch,
    AssetImportRow,
    AssetTagDict,
    AssetTagRel,
    AssetLifecycleOrder,
    AssetSystemRel,
    BusinessSubsystem,
    BusinessSystem,
    BusinessSystemAlias,
    NetworkSegment,
    NetworkSegmentSystem,
    ServerRoom,
)
from app.models.department_asset import DepartmentAsset
from app.models.org_node import OrgNode
from app.models.user import User

router = APIRouter(
    prefix="/asset/v7",
    tags=["asset-v7-import"],
    dependencies=[Depends(get_current_user)],
)

TEMPLATE_VERSION = "v1.0"
MAX_FILE_BYTES = 10 * 1024 * 1024

# ============ 模板定义（V7 第 7 章） ============

TPL01_COLUMNS = [
    "系统名称", "系统编码", "系统分类", "系统二级分类", "子系统", "访问地址/域名",
    "等保级别", "等保备案编号", "测评年份", "是否关基", "网络安全责任单位",
    "网络安全责任单位编码", "网络安全责任人", "责任人手机号", "责任人座机",
    "责任人邮箱", "所属单位/部门（业务归属）", "业务负责人", "业务负责人联系方式",
    "运维单位", "运维负责人", "运维负责人联系方式", "资产信息维护单位",
    "资产信息维护人", "开发商单位", "开发商联系人", "开发商联系电话", "部署环境",
    "立项年份", "系统类型", "备注",
]

TPL02_SHEET1_COLUMNS = [
    "系统名称", "系统编码", "系统分类", "系统二级分类", "等保级别", "等保备案编号",
    "是否关基", "网络安全责任单位", "网络安全责任人", "责任人手机号", "部署环境",
    "立项年份", "备注",
]
TPL02_SHEET2_COLUMNS = ["系统名称", "子系统名称", "子系统编码", "负责人", "联系电话", "说明"]
TPL02_SHEET3_COLUMNS = ["系统名称", "子系统名称", "IP", "端口", "部署环境", "是否主系统", "说明"]

TPL03_COLUMNS = [
    "资产名称", "IP", "MAC地址", "所属单位", "终端子类", "操作系统", "使用人",
    "责任人", "风险标签", "设备厂商", "设备型号", "所属机房", "机柜", "U位",
    "部署环境", "备注",
]

TPL04_COLUMNS = [
    "资产名称", "IP", "设备类型", "设备厂商", "设备型号", "序列号", "MAC地址",
    "所属单位", "所属机房", "机柜", "U位", "部署环境", "安全责任单位",
    "安全责任人", "风险标签", "备注",
]

TPL05_COLUMNS = ["网段名称", "CIDR", "所属单位", "部门", "关联业务系统", "VLAN", "网关", "状态", "备注"]

TPL06_COLUMNS = ["机房编码", "机房名称", "地理位置", "机房类型", "状态", "备注", "添加人", "添加时间"]

TPL07_COLUMNS = [
    "API名称", "描述", "业务系统", "URL", "请求方式", "传输协议", "开放范围", "调用对象",
    "调用方数量", "日均调用", "认证方式", "鉴权粒度", "未授权风险", "敏感数据", "敏感级别",
    "脱敏", "WAF网关", "限流", "调用日志", "日志时长", "审计告警", "安全测试", "上线时间",
    "责任人", "电话", "备注",
]

TEMPLATES: dict[str, dict] = {
    "TPL-01": {
        "name": "信息系统主数据导入",
        "page": "PG-A09 / PG-A04",
        "target": "business_systems、business_subsystems",
        "max_rows": 5000,
        "sheets": {"Sheet1": TPL01_COLUMNS},
        "example": [
            "深圳市统一身份认证平台", "SYS-2026-9001", "公众平台类", "公共支撑",
            "统一认证;统一门户", "https://pass.sz.gov.cn", "三级", "44030010001", "2025",
            "是", "深圳市政务服务和数据管理局", "100001", "张三", "13800138000",
            "0755-12345678", "zhangsan@sz.gov.cn", "深圳市政务服务和数据管理局", "李四",
            "13900139000", "深圳市政务云服务商", "王五", "13700137000", "深圳市信息中心",
            "赵六", "某某科技公司", "孙七", "13600136000", "生产", "2024", "统建", "示例行",
        ],
        "required": ["系统名称", "系统分类", "网络安全责任单位"],
    },
    "TPL-02": {
        "name": "信息系统相关批量导入",
        "page": "PG-A04",
        "target": "business_systems、business_subsystems、asset_system_rel",
        "max_rows": 5000,
        "sheets": {
            "信息系统信息": TPL02_SHEET1_COLUMNS,
            "子系统信息": TPL02_SHEET2_COLUMNS,
            "关联IP资产信息": TPL02_SHEET3_COLUMNS,
        },
        "example": {
            "信息系统信息": ["深圳市统一身份认证平台", "SYS-2026-9001", "公众平台类", "公共支撑", "三级", "44030010001", "是", "深圳市政务服务和数据管理局", "张三", "13800138000", "生产", "2024", "示例行"],
            "子系统信息": ["深圳市统一身份认证平台", "统一门户", "SUB-001", "李四", "13900139000", "示例行"],
            "关联IP资产信息": ["深圳市统一身份认证平台", "统一门户", "10.134.86.10", "443", "生产", "是", "示例行"],
        },
        "required": ["系统名称", "系统分类", "网络安全责任单位"],
    },
    "TPL-03": {
        "name": "终端资产导入",
        "page": "PG-A04",
        "target": "department_assets、asset_tag_rel、入库单",
        "max_rows": 10000,
        "sheets": {"Sheet1": TPL03_COLUMNS},
        "example": [
            "办公室台式机-示例", "10.134.88.10", "00:11:22:33:44:55", "深圳市政务服务和数据管理局",
            "台式机", "Windows 11", "张三", "李四", "中", "联想", "ThinkCentre M760", "深业上城机房",
            "A01", "12U", "生产", "示例行",
        ],
        "required": ["资产名称", "IP", "所属单位", "终端子类"],
    },
    "TPL-04": {
        "name": "网络设备导入",
        "page": "PG-A04",
        "target": "department_assets、asset_tag_rel、入库单",
        "max_rows": 10000,
        "sheets": {"Sheet1": TPL04_COLUMNS},
        "example": [
            "核心交换机-示例", "10.134.1.1", "交换机", "华为", "S5735-L48T4X", "SN20260001",
            "00:11:22:33:44:66", "深圳市政务服务和数据管理局", "深业上城机房", "A02", "03U",
            "生产", "深圳市政务服务和数据管理局", "王五", "高", "示例行",
        ],
        "required": ["资产名称", "IP", "设备类型", "所属单位"],
    },
    "TPL-05": {
        "name": "部门业务网段导入",
        "page": "PG-A12 / PG-A04",
        "target": "network_segments、network_segment_systems",
        "max_rows": 2000,
        "sheets": {"Sheet1": TPL05_COLUMNS},
        "example": [
            "市政务服务和数据管理局业务网段", "10.134.200.0/24", "深圳市政务服务和数据管理局",
            "大数据资源管理中心", "深圳市统一身份认证平台", "200", "10.134.200.1", "启用", "示例行",
        ],
        "required": ["网段名称", "CIDR", "所属单位"],
    },
    "TPL-06": {
        "name": "机房台账导入",
        "page": "PG-A10 / PG-A04",
        "target": "server_rooms",
        "max_rows": 1000,
        "sheets": {"Sheet1": TPL06_COLUMNS},
        "example": [
            "ROOM-001", "深业上城机房", "深圳市福田区深业上城", "核心机房", "启用",
            "示例行", "张三", "2024-01-01 10:00:00",
        ],
        "required": ["机房编码", "机房名称"],
    },
    "TPL-07": {
        "name": "API 资产自查表导入",
        "page": "PG-A11 / PG-A04",
        "target": "api_assets",
        "max_rows": 5000,
        "sheets": {"Sheet1": TPL07_COLUMNS + ["扩展列1（原表第27列）", "扩展列2（原表第28列）"]},
        "extra_columns_allowed": 2,
        "example": [
            "统一身份认证-登录接口", "统一身份认证登录", "深圳市统一身份认证平台",
            "https://pass.sz.gov.cn/api/login", "POST", "HTTPS", "内网", "各业务系统",
            "12", "50000", "OAuth2", "接口级", "中", "是", "高", "是", "是", "是",
            "是", "180天", "是", "已测", "2024-06-01", "张三", "13800138000", "示例行",
        ],
        "required": ["API名称", "业务系统", "URL", "请求方式"],
    },
}

# ============ 枚举映射 ============

SYSTEM_CATEGORY_MAP = {
    "公众平台类": "PUBLIC",
    "办公系统类": "OFFICE",
    "基础设施及网络安全类": "INFRA",
    "生产系统类": "PROD",
    "经营管理类": "BIZ",
    "PUBLIC": "PUBLIC",
    "OFFICE": "OFFICE",
    "INFRA": "INFRA",
    "PROD": "PROD",
    "BIZ": "BIZ",
}
MLPS_MAP = {"一级": "1", "二级": "2", "三级": "3", "四级": "4", "1": "1", "2": "2", "3": "3", "4": "4"}
DEPLOY_ENV_MAP = {
    "生产": "PROD", "测试": "TEST", "灾备": "DR", "靶场": "RANGE",
    "PROD": "PROD", "TEST": "TEST", "DR": "DR", "RANGE": "RANGE",
}
SYSTEM_TYPE_MAP = {"统建": "CENTRAL", "自建": "SELF", "CENTRAL": "CENTRAL", "SELF": "SELF"}
TERMINAL_SUBTYPE_MAP = {
    "台式机": "TERM_DESKTOP",
    "笔记本": "TERM_LAPTOP",
    "一体机": "TERM_AIO",
    "终端盒子": "TERM_BOX",
}
TERMINAL_SUBTYPE_TAGS = {
    "TERM_DESKTOP": "终端资产-台式机",
    "TERM_LAPTOP": "终端资产-笔记本",
    "TERM_AIO": "终端资产-一体机",
    "TERM_BOX": "终端资产-终端盒子",
}
RISK_MAP = {"高": "RISK_HIGH", "中": "RISK_MEDIUM", "低": "RISK_LOW"}
DEVICE_TYPE_ENUM = ["路由器", "交换机", "防火墙", "负载均衡", "其他"]
ROOM_TYPE_MAP = {"核心机房": "CORE", "灾备机房": "DR", "接入机房": "ACCESS", "其他": "OTHER"}
STATUS_MAP = {"启用": "ACTIVE", "停用": "DISABLED", "ACTIVE": "ACTIVE", "DISABLED": "DISABLED"}
API_METHOD_ENUM = ["GET", "POST", "PUT", "DELETE", "PATCH", "OTHER"]
API_SCOPE_MAP = {"互联网": "INTERNET", "政务外网": "EGOV", "内网": "INTRANET", "其他": "OTHER", "INTERNET": "INTERNET", "EGOV": "EGOV", "INTRANET": "INTRANET", "OTHER": "OTHER"}
API_AUTH_MAP = {"无": "NONE", "TOKEN": "TOKEN", "Token": "TOKEN", "OAUTH2": "OAUTH2", "OAuth2": "OAUTH2", "AK-SK": "AKSK", "AKSK": "AKSK", "其他": "OTHER", "NONE": "NONE", "OTHER": "OTHER"}
API_GRANULARITY_MAP = {"无": "NONE", "接口级": "API", "字段级": "FIELD", "行级": "ROW", "其他": "OTHER", "NONE": "NONE", "API": "API", "FIELD": "FIELD", "ROW": "ROW", "OTHER": "OTHER"}
API_RISK_MAP = {"高": "HIGH", "中": "MEDIUM", "低": "LOW", "未知": "UNKNOWN"}
DESENSITIZED_MAP = {"已脱敏": "YES", "未脱敏": "NO", "不适用": "NA"}
SECURITY_TESTED_MAP = {"已测": "DONE", "未测": "NOT_DONE", "不适用": "NA"}

_MOBILE_RE = re.compile(r"^1[3-9]\d{9}$")
_LANDLINE_RE = re.compile(r"^[0-9+\-\s]{7,24}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_MAC_RE = re.compile(r"^([0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}$")
_SYS_CODE_RE = re.compile(r"^[A-Z0-9-]{2,32}$")
_ROOM_CODE_RE = re.compile(r"^[A-Z0-9-]{2,32}$")
_DOMAIN_RE = re.compile(r"^(https?://)?[A-Za-z0-9.-]+(\.[A-Za-z]{2,})(:\d{1,5})?(/.*)?$")


class RowError(Exception):
    """行级校验错误（携带 V7 错误码）。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _err(status: int, detail: str) -> HTTPException:
    return HTTPException(status_code=status, detail=detail)


def _audit(db: Session, current: User, action: str, resource_id: str, detail: dict) -> None:
    log_audit(
        db,
        user_id=current.id,
        username=current.username,
        action=action,
        resource_type="asset_import",
        resource_id=resource_id,
        detail=detail,
    )


# ============ 通用解析工具 ============

def _cell_str(value) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _decode_text(raw: bytes) -> str:
    for enc in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _parse_upload(filename: str, raw: bytes, template: dict) -> dict[str, list[dict]]:
    """解析上传文件 → {sheet_name: [{row_no, values}]}。

    CSV 视为单 sheet；XLSX/XLS 按模板声明的 sheet 读取（缺失则按实际表名）。
    """
    name = (filename or "").lower()
    declared = list(template["sheets"].keys())
    result: dict[str, list[dict]] = {}

    if name.endswith(".csv") or name.endswith(".txt"):
        if len(declared) > 1:
            raise _err(400, "该模板包含多个工作表，请使用 Excel（.xlsx）文件上传")
        reader = csv.reader(io.StringIO(_decode_text(raw)))
        rows = list(reader)
        if not rows:
            raise _err(400, "文件为空")
        headers = [h.strip() for h in rows[0]]
        sheet = declared[0]
        result[sheet] = _rows_from_matrix(sheet, headers, rows[1:], template)
        return result

    if name.endswith(".xlsx"):
        from openpyxl import load_workbook

        wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
        try:
            for sheet_name in declared:
                if sheet_name not in wb.sheetnames:
                    raise _err(400, f"缺少工作表「{sheet_name}」（E-TPL-002）")
                ws = wb[sheet_name]
                matrix = [list(row) for row in ws.iter_rows(values_only=True)]
                if not matrix:
                    result[sheet_name] = []
                    continue
                headers = [_cell_str(h) for h in matrix[0]]
                result[sheet_name] = _rows_from_matrix(sheet_name, headers, matrix[1:], template)
            return result
        finally:
            wb.close()

    if name.endswith(".xls"):
        import xlrd

        book = xlrd.open_workbook(file_contents=raw)
        try:
            sheet_name = declared[0]
            if sheet_name not in book.sheet_names():
                raise _err(400, f"缺少工作表「{sheet_name}」（E-TPL-002）")
            sheet = book.sheet_by_name(sheet_name)
            if sheet.nrows == 0:
                return {sheet_name: []}
            headers = [_cell_str(sheet.cell_value(0, c)) for c in range(sheet.ncols)]
            matrix = [
                [sheet.cell_value(r, c) for c in range(sheet.ncols)]
                for r in range(1, sheet.nrows)
            ]
            return {sheet_name: _rows_from_matrix(sheet_name, headers, matrix, template)}
        finally:
            book.release_resources()

    raise _err(400, "仅支持 CSV / Excel 文件（E-FILE-001）")


def _rows_from_matrix(sheet_name: str, headers: list[str], matrix: list[list], template: dict) -> list[dict]:
    """校验表头并转换为行字典列表（跳过全空行）。"""
    expected = template["sheets"][sheet_name]
    headers = [h.strip() for h in headers]
    # 去掉尾部空表头
    while headers and headers[-1] == "":
        headers.pop()
    extra_allowed = int(template.get("extra_columns_allowed") or 0)
    if extra_allowed:
        if len(headers) < len(expected) - extra_allowed:
            raise _err(400, f"工作表「{sheet_name}」表头列数不足（E-TPL-002）")
        if headers[: len(expected) - extra_allowed] != expected[: len(expected) - extra_allowed]:
            missing = [c for c in expected if c not in headers]
            detail = f"缺失列：{','.join(missing)}" if missing else "列顺序与模板不一致"
            raise _err(400, f"工作表「{sheet_name}」表头不符（E-TPL-002）：{detail}")
        if len(headers) > len(expected):
            raise _err(400, f"工作表「{sheet_name}」列数超过模板上限（E-TPL-002）")
    else:
        if headers != expected:
            missing = [c for c in expected if c not in headers]
            extra = [c for c in headers if c and c not in expected]
            if missing:
                detail = f"缺失列：{','.join(missing)}"
            elif extra:
                detail = f"多出列：{','.join(extra)}"
            else:
                detail = "列顺序与模板不一致"
            raise _err(400, f"工作表「{sheet_name}」表头不符（E-TPL-002）：{detail}")

    rows: list[dict] = []
    for index, values in enumerate(matrix, start=2):
        if not any(_cell_str(v) for v in values):
            continue
        row = {}
        for i, header in enumerate(headers):
            if not header:
                continue
            row[header] = _cell_str(values[i]) if i < len(values) else ""
        rows.append({"row_no": index, "values": row})
    return rows


# ============ 字段校验小工具 ============

def _req(values: dict, col: str):
    value = str(values.get(col, "") or "").strip()
    if not value:
        raise RowError("E-VAL-001", f"{col}不能为空")
    return value


def _check_len(value: str, col: str, limit: int):
    if value and len(value) > limit:
        raise RowError("E-VAL-002", f"{col}超过 {limit} 字")


def _parse_bool(value: str, col: str) -> bool | None:
    text = (value or "").strip()
    if not text or text == "未知":
        return None
    if text in ("是", "Y", "y", "true", "True", "1", "有"):
        return True
    if text in ("否", "N", "n", "false", "False", "0", "无"):
        return False
    raise RowError("E-VAL-004", f"{col}只能填 是/否（当前：{text}）")


def _parse_mobile(value: str, col: str) -> str | None:
    text = re.sub(r"[\s\-]", "", value or "")
    if not text:
        return None
    if not _MOBILE_RE.match(text):
        raise RowError("E-VAL-007", f"{col}格式非法：{value}")
    return text


def _parse_landline(value: str, col: str) -> str | None:
    text = (value or "").strip()
    if not text:
        return None
    if not _LANDLINE_RE.match(text):
        raise RowError("E-VAL-008", f"{col}格式非法：{value}")
    return text


def _parse_contact(value: str, col: str) -> str | None:
    text = (value or "").strip()
    if not text:
        return None
    digits = re.sub(r"[\s\-]", "", text)
    if _MOBILE_RE.match(digits) or _LANDLINE_RE.match(text):
        return text
    raise RowError("E-VAL-007", f"{col}格式非法：{value}")


def _parse_email(value: str, col: str) -> str | None:
    text = (value or "").strip()
    if not text:
        return None
    if not _EMAIL_RE.match(text) or len(text) > 64:
        raise RowError("E-VAL-009", f"{col}格式非法：{value}")
    return text


def _parse_int(value: str, col: str, lo: int, hi: int) -> int | None:
    text = (value or "").strip().replace(",", "")
    if not text:
        return None
    try:
        number = int(float(text))
    except ValueError as exc:
        raise RowError("E-VAL-005", f"{col}必须为整数：{value}") from exc
    if number < lo or number > hi:
        raise RowError("E-VAL-005", f"{col}超出范围 {lo}–{hi}：{value}")
    return number


def _parse_year(value: str, col: str, lo: int) -> int | None:
    number = _parse_int(value, col, lo, 2100)
    if number is not None and number > datetime.now().year:
        raise RowError("E-VAL-005", f"{col}不得晚于当前年份：{value}")
    return number


def _parse_ipv4(value: str, col: str) -> str:
    text = (value or "").strip()
    if not text:
        raise RowError("E-VAL-001", f"{col}不能为空")
    try:
        return str(ipaddress.IPv4Address(text))
    except ValueError as exc:
        raise RowError("E-VAL-002", f"{col}不是合法 IPv4：{text}") from exc


def _parse_mac(value: str) -> str | None:
    text = (value or "").strip()
    if not text:
        return None
    if not _MAC_RE.match(text):
        raise RowError("E-VAL-011", f"MAC地址格式非法：{text}")
    return text.upper().replace("-", ":")


def _map_enum(value: str, col: str, mapping: dict, optional: bool = True) -> str | None:
    text = (value or "").strip()
    if not text:
        if optional:
            return None
        raise RowError("E-VAL-001", f"{col}不能为空")
    if text not in mapping:
        raise RowError("E-VAL-003", f"{col}不在枚举内：{text}（可选：{'/'.join(list(mapping)[:6])}）")
    return mapping[text]


def _match_org(db: Session, name: str = "", code: str = "") -> int | None:
    """按编码优先、名称兜底匹配组织节点（V7 §7.2 列 11/12）。"""
    code_text = (code or "").strip()
    name_text = (name or "").strip()
    if code_text:
        node = (
            db.query(OrgNode)
            .filter(func.lower(OrgNode.code) == code_text.lower())
            .first()
        )
        if node is not None:
            if node.status != "active":
                raise RowError("E-ORG-403", f"组织单位已停用：{code_text}")
            return node.id
        if not name_text:
            raise RowError("E-ORG-404", f"组织单位编码不存在：{code_text}")
    if not name_text:
        return None
    nodes = (
        db.query(OrgNode)
        .filter(OrgNode.name == name_text)
        .all()
    )
    if not nodes:
        raise RowError("E-ORG-404", f"组织单位不存在：{name_text}")
    active = [n for n in nodes if n.status == "active"]
    if not active:
        raise RowError("E-ORG-403", f"组织单位已停用：{name_text}")
    if len(active) > 1:
        raise RowError("E-ORG-AMB", f"组织单位名称存在多个同名节点：{name_text}")
    return active[0].id


def _match_system(db: Session, name: str = "", code: str = "") -> BusinessSystem | None:
    """按编码 / 规范化名称 / 别名匹配有效系统。"""
    code_text = (code or "").strip()
    name_text = (name or "").strip()
    if code_text:
        system = (
            db.query(BusinessSystem)
            .filter(BusinessSystem.system_code == code_text)
            .first()
        )
        if system is not None:
            return system
    if not name_text:
        return None
    lowered = name_text.lower()
    system = (
        db.query(BusinessSystem)
        .filter(
            func.lower(func.btrim(BusinessSystem.system_name)) == lowered,
            BusinessSystem.status != "MERGED",
        )
        .first()
    )
    if system is not None:
        return system
    alias = (
        db.query(BusinessSystemAlias)
        .filter(BusinessSystemAlias.normalized_alias == lowered)
        .first()
    )
    if alias is not None:
        return db.query(BusinessSystem).filter(BusinessSystem.id == alias.system_id).first()
    return None


def _next_batch_no(db: Session) -> str:
    day = datetime.now().strftime("%Y%m%d")
    prefix = f"IMP-{day}-"
    last = (
        db.query(func.max(AssetImportBatch.batch_no))
        .filter(AssetImportBatch.batch_no.like(f"{prefix}%"))
        .scalar()
    )
    seq = 1
    if last:
        try:
            seq = int(str(last).rsplit("-", 1)[-1]) + 1
        except ValueError:
            seq = 1
    return f"{prefix}{seq:04d}"


# ============ 各模板行校验 ============

def _validate_common_fields(db: Session, values: dict) -> dict:
    """TPL-01 与 TPL-02 Sheet1 共用的系统字段校验。"""
    out: dict = {}
    name = _req(values, "系统名称")
    if len(name) < 2 or len(name) > 64:
        raise RowError("E-VAL-002", "系统名称需 2–64 字")
    out["system_name"] = name
    code = (values.get("系统编码") or "").strip()
    if code:
        if not _SYS_CODE_RE.match(code):
            raise RowError("E-VAL-002", f"系统编码格式非法：{code}")
        out["system_code"] = code
    out["category_l1"] = _map_enum(values.get("系统分类"), "系统分类", SYSTEM_CATEGORY_MAP, optional=False)
    category_l2 = (values.get("系统二级分类") or "").strip()
    if category_l2:
        _check_len(category_l2, "系统二级分类", 64)
        out["category_l2"] = category_l2
    mlps = _map_enum(values.get("等保级别"), "等保级别", MLPS_MAP)
    if mlps:
        out["mlps_level"] = mlps
    record_no = (values.get("等保备案编号") or "").strip().upper()
    if record_no:
        _check_len(record_no, "等保备案编号", 32)
        out["mlps_record_no"] = record_no
    is_critical = _parse_bool(values.get("是否关基", ""), "是否关基")
    if is_critical is not None:
        out["is_critical_infra"] = is_critical
    deploy_env = _map_enum(values.get("部署环境"), "部署环境", DEPLOY_ENV_MAP)
    if deploy_env:
        out["deploy_env"] = deploy_env
    year = _parse_year(values.get("立项年份"), "立项年份", 1990)
    if year:
        out["project_year"] = year
    remark = (values.get("备注") or "").strip()
    if remark:
        _check_len(remark, "备注", 500)
        out["remark"] = remark
    if "系统类型" in values:
        sys_type = _map_enum(values.get("系统类型"), "系统类型", SYSTEM_TYPE_MAP)
        if sys_type:
            out["system_type"] = sys_type
    if "测评年份" in values:
        eval_year = _parse_year(values.get("测评年份"), "测评年份", 2000)
        if eval_year:
            out["mlps_eval_year"] = eval_year
    if "网络安全责任人" in values:
        owner = (values.get("网络安全责任人") or "").strip()
        mobile_raw = (values.get("责任人手机号") or "").strip() if "责任人手机号" in values else ""
        mobile = _parse_mobile(mobile_raw, "责任人手机号")
        if owner and not mobile:
            raise RowError("E-VAL-010", "填写了网络安全责任人但未填责任人手机号")
        if owner:
            out["net_sec_owner"] = owner[:32]
        if mobile:
            out["net_sec_mobile"] = mobile
        if "责任人座机" in values:
            phone = _parse_landline(values.get("责任人座机", ""), "责任人座机")
            if phone:
                out["net_sec_phone"] = phone
        if "责任人邮箱" in values:
            email = _parse_email(values.get("责任人邮箱", ""), "责任人邮箱")
            if email:
                out["net_sec_email"] = email
    return out


def _validate_tpl01(db: Session, values: dict) -> dict:
    out = _validate_common_fields(db, values)
    # 网络安全责任单位（必填，名称或编码）
    org_name = (values.get("网络安全责任单位") or "").strip()
    org_code = (values.get("网络安全责任单位编码") or "").strip()
    if not org_name and not org_code:
        raise RowError("E-VAL-001", "网络安全责任单位或编码至少填一个")
    out["net_sec_org_id"] = _match_org(db, name=org_name, code=org_code)
    # 子系统
    subsystems = [s.strip() for s in (values.get("子系统") or "").split(";") if s.strip()]
    for sub in subsystems:
        if len(sub) > 64:
            raise RowError("E-VAL-002", f"子系统名称超过 64 字：{sub}")
    if subsystems:
        out["subsystems"] = list(dict.fromkeys(subsystems))
    # 访问地址/域名
    urls = [u.strip().lower() for u in (values.get("访问地址/域名") or "").split(";") if u.strip()]
    if urls:
        if len(urls) > 20:
            raise RowError("E-VAL-009", "访问地址/域名最多 20 项")
        for item in urls:
            if not _DOMAIN_RE.match(item):
                raise RowError("E-VAL-006", f"访问地址/域名格式非法：{item}")
        out["access_urls"] = list(dict.fromkeys(urls))
    # 业务归属单位
    biz_org = (values.get("所属单位/部门（业务归属）") or "").strip()
    if biz_org:
        out["biz_org_id"] = _match_org(db, name=biz_org)
    for key, col, limit in (
        ("biz_owner", "业务负责人", 32),
        ("developer_name", "开发商单位", 128),
        ("developer_contact", "开发商联系人", 32),
        ("maintain_owner", "资产信息维护人", 32),
        ("ops_owner", "运维负责人", 32),
        ("net_sec_owner", "网络安全责任人", 32),
    ):
        raw = (values.get(col) or "").strip()
        if raw:
            if raw == out.get("net_sec_owner") and key == "net_sec_owner":
                continue
            _check_len(raw, col, limit)
            out[key] = raw[:limit]
    if "业务负责人联系方式" in values:
        contact = _parse_contact(values.get("业务负责人联系方式", ""), "业务负责人联系方式")
        if contact:
            out["biz_owner_contact"] = contact
    if "运维负责人联系方式" in values:
        contact = _parse_contact(values.get("运维负责人联系方式", ""), "运维负责人联系方式")
        if contact:
            out["ops_owner_contact"] = contact
    if "开发商联系电话" in values:
        phone = _parse_contact(values.get("开发商联系电话", ""), "开发商联系电话")
        if phone:
            out["developer_phone"] = phone
    # 运维单位：内部匹配不到则记外部名称
    ops_org = (values.get("运维单位") or "").strip()
    if ops_org:
        try:
            out["ops_org_id"] = _match_org(db, name=ops_org)
            out["ops_org_ext"] = None
        except RowError as exc:
            if exc.code == "E-ORG-404":
                out["ops_org_ext"] = ops_org[:128]
                out["ops_org_id"] = None
            else:
                raise
    # 资产信息维护单位仅限内部
    maintain = (values.get("资产信息维护单位") or "").strip()
    if maintain:
        out["maintain_org_id"] = _match_org(db, name=maintain)
    return out


def _validate_tpl02_sheet1(db: Session, values: dict) -> dict:
    out = _validate_common_fields(db, values)
    org_name = (values.get("网络安全责任单位") or "").strip()
    if not org_name:
        raise RowError("E-VAL-001", "网络安全责任单位不能为空")
    out["net_sec_org_id"] = _match_org(db, name=org_name)
    return out


def _validate_tpl02_sheet2(db: Session, values: dict) -> dict:
    system_name = _req(values, "系统名称")
    sub_name = _req(values, "子系统名称")
    if len(sub_name) < 2 or len(sub_name) > 64:
        raise RowError("E-VAL-002", "子系统名称需 2–64 字")
    out = {"system_name": system_name, "subsystem_name": sub_name}
    code = (values.get("子系统编码") or "").strip()
    if code:
        _check_len(code, "子系统编码", 32)
        out["subsystem_code"] = code
    owner = (values.get("负责人") or "").strip()
    if owner:
        out["owner_name"] = owner[:32]
    phone = _parse_contact(values.get("联系电话", ""), "联系电话")
    if phone:
        out["owner_phone"] = phone
    remark = (values.get("说明") or "").strip()
    if remark:
        _check_len(remark, "说明", 200)
        out["remark"] = remark
    return out


def _validate_tpl02_sheet3(db: Session, values: dict) -> dict:
    system_name = _req(values, "系统名称")
    ip_raw = (values.get("IP") or "").strip()
    if not ip_raw:
        raise RowError("E-VAL-001", "IP不能为空")
    ip = _parse_ipv4(ip_raw, "IP")
    out = {"system_name": system_name, "ip": ip}
    sub_name = (values.get("子系统名称") or "").strip()
    if sub_name:
        out["subsystem_name"] = sub_name
    port = _parse_int(values.get("端口"), "端口", 1, 65535)
    if port:
        out["port"] = port
    env = _map_enum(values.get("部署环境"), "部署环境", DEPLOY_ENV_MAP)
    if env:
        out["deploy_env"] = env
    primary = _parse_bool(values.get("是否主系统", ""), "是否主系统")
    out["is_primary"] = bool(primary)
    remark = (values.get("说明") or "").strip()
    if remark:
        _check_len(remark, "说明", 200)
        out["remark"] = remark
    return out


def _validate_tpl03(db: Session, values: dict) -> dict:
    out: dict = {}
    name = _req(values, "资产名称")
    if len(name) < 2 or len(name) > 64:
        raise RowError("E-VAL-002", "资产名称需 2–64 字")
    out["asset_name"] = name
    out["ip"] = _parse_ipv4(values.get("IP", ""), "IP")
    mac = _parse_mac(values.get("MAC地址", ""))
    if mac:
        out["mac"] = mac
    org_name = _req(values, "所属单位")
    out["org_node_id"] = _match_org(db, name=org_name)
    subtype = (values.get("终端子类") or "").strip()
    if not subtype:
        raise RowError("E-VAL-001", "终端子类不能为空")
    if subtype not in TERMINAL_SUBTYPE_MAP:
        raise RowError("E-VAL-003", f"终端子类不在枚举内：{subtype}")
    out["category_l1"] = "TERMINAL"
    out["category_l2"] = subtype
    out["subtype_tag"] = TERMINAL_SUBTYPE_MAP[subtype]
    os_name = (values.get("操作系统") or "").strip()
    if os_name:
        _check_len(os_name, "操作系统", 128)
        out["os_name"] = os_name
    terminal_user = (values.get("使用人") or "").strip()
    if terminal_user:
        out["terminal_user"] = terminal_user[:32]
    owner = (values.get("责任人") or "").strip()
    if owner:
        out["app_ops_owner"] = owner[:32]
    risk = (values.get("风险标签") or "").strip()
    if risk:
        if risk not in RISK_MAP:
            raise RowError("E-VAL-003", f"风险标签不在枚举内：{risk}")
        out["risk_tag"] = RISK_MAP[risk]
    for key, col, limit in (
        ("device_vendor", "设备厂商", 64),
        ("device_model", "设备型号", 64),
        ("cabinet", "机柜", 32),
        ("u_position", "U位", 32),
    ):
        raw = (values.get(col) or "").strip()
        if raw:
            _check_len(raw, col, limit)
            out[key] = raw
    room_name = (values.get("所属机房") or "").strip()
    if room_name:
        room = (
            db.query(ServerRoom)
            .filter(ServerRoom.room_name == room_name, ServerRoom.status == "ACTIVE")
            .first()
        )
        if room is None:
            raise RowError("E-ROOM-404", f"机房不存在或已停用：{room_name}")
        out["room_id"] = room.id
    env = _map_enum(values.get("部署环境"), "部署环境", DEPLOY_ENV_MAP)
    out["deploy_env"] = env or "PROD"
    remark = (values.get("备注") or "").strip()
    if remark:
        _check_len(remark, "备注", 500)
        out["remark"] = remark
    return out


def _validate_tpl04(db: Session, values: dict) -> dict:
    out: dict = {}
    name = _req(values, "资产名称")
    if len(name) < 2 or len(name) > 64:
        raise RowError("E-VAL-002", "资产名称需 2–64 字")
    out["asset_name"] = name
    out["ip"] = _parse_ipv4(values.get("IP", ""), "IP")
    device_type = (values.get("设备类型") or "").strip()
    if not device_type:
        raise RowError("E-VAL-001", "设备类型不能为空")
    if device_type not in DEVICE_TYPE_ENUM:
        raise RowError("E-VAL-003", f"设备类型不在枚举内：{device_type}")
    out["category_l1"] = "NETWORK"
    out["category_l2"] = device_type
    mac = _parse_mac(values.get("MAC地址", ""))
    if mac:
        out["mac"] = mac
    org_name = _req(values, "所属单位")
    out["org_node_id"] = _match_org(db, name=org_name)
    for key, col, limit in (
        ("device_vendor", "设备厂商", 64),
        ("device_model", "设备型号", 64),
        ("serial_no", "序列号", 64),
        ("cabinet", "机柜", 32),
        ("u_position", "U位", 32),
    ):
        raw = (values.get(col) or "").strip()
        if raw:
            _check_len(raw, col, limit)
            out[key] = raw
    room_name = (values.get("所属机房") or "").strip()
    if room_name:
        room = (
            db.query(ServerRoom)
            .filter(ServerRoom.room_name == room_name, ServerRoom.status == "ACTIVE")
            .first()
        )
        if room is None:
            raise RowError("E-ROOM-404", f"机房不存在或已停用：{room_name}")
        out["room_id"] = room.id
    env = _map_enum(values.get("部署环境"), "部署环境", DEPLOY_ENV_MAP)
    out["deploy_env"] = env or "PROD"
    net_org = (values.get("安全责任单位") or "").strip()
    if net_org:
        out["net_sec_org_id"] = _match_org(db, name=net_org)
    else:
        out["net_sec_org_id"] = out["org_node_id"]
    owner = (values.get("安全责任人") or "").strip()
    if owner:
        out["security_owner"] = owner[:32]
    risk = (values.get("风险标签") or "").strip()
    if risk:
        if risk not in RISK_MAP:
            raise RowError("E-VAL-003", f"风险标签不在枚举内：{risk}")
        out["risk_tag"] = RISK_MAP[risk]
    remark = (values.get("备注") or "").strip()
    if remark:
        _check_len(remark, "备注", 500)
        out["remark"] = remark
    return out


def _validate_tpl05(db: Session, values: dict) -> dict:
    out: dict = {}
    name = _req(values, "网段名称")
    if len(name) < 2 or len(name) > 64:
        raise RowError("E-VAL-002", "网段名称需 2–64 字")
    out["segment_name"] = name
    cidr_raw = _req(values, "CIDR")
    try:
        net = ipaddress.ip_network(cidr_raw, strict=False)
    except ValueError as exc:
        raise RowError("E-SEG-CIDR", f"CIDR 非法：{cidr_raw}") from exc
    if str(net) != cidr_raw:
        out["normalized_cidr"] = str(net)
    out["cidr"] = str(net)
    org_name = _req(values, "所属单位")
    out["org_node_id"] = _match_org(db, name=org_name)
    dept = (values.get("部门") or "").strip()
    if dept:
        out["dept_node_id"] = _match_org(db, name=dept)
    systems = [s.strip() for s in (values.get("关联业务系统") or "").split(";") if s.strip()]
    if systems:
        out["systems"] = list(dict.fromkeys(systems))
    vlan = _parse_int(values.get("VLAN"), "VLAN", 1, 4094)
    if vlan:
        out["vlan"] = str(vlan)
    gateway = (values.get("网关") or "").strip()
    if gateway:
        try:
            gw = ipaddress.IPv4Address(gateway)
        except ValueError as exc:
            raise RowError("E-VAL-012", f"网关不是合法 IPv4：{gateway}") from exc
        if gw not in net or gw == net.network_address or gw == net.broadcast_address:
            raise RowError("E-VAL-012", f"网关 {gateway} 不在网段 {net} 内")
        out["gateway"] = str(gw)
    out["status"] = _map_enum(values.get("状态"), "状态", STATUS_MAP) or "ACTIVE"
    remark = (values.get("备注") or "").strip()
    if remark:
        _check_len(remark, "备注", 500)
        out["remark"] = remark
    return out


def _validate_tpl06(db: Session, values: dict) -> dict:
    out: dict = {}
    code = _req(values, "机房编码").upper()
    if not _ROOM_CODE_RE.match(code):
        raise RowError("E-VAL-002", f"机房编码只能包含大写字母、数字、短横线：{code}")
    out["room_code"] = code
    name = _req(values, "机房名称")
    if len(name) < 2 or len(name) > 64:
        raise RowError("E-VAL-002", "机房名称需 2–64 字")
    out["room_name"] = name
    location = (values.get("地理位置") or "").strip()
    if location:
        _check_len(location, "地理位置", 200)
        out["location"] = location
    out["room_type"] = _map_enum(values.get("机房类型"), "机房类型", ROOM_TYPE_MAP)
    out["status"] = _map_enum(values.get("状态"), "状态", STATUS_MAP) or "ACTIVE"
    remark = (values.get("备注") or "").strip()
    if remark:
        _check_len(remark, "备注", 500)
        out["remark"] = remark
    return out


def _validate_tpl07(db: Session, values: dict, extra_columns: list[str]) -> dict:
    out: dict = {}
    api_name = _req(values, "API名称")
    if len(api_name) < 2 or len(api_name) > 128:
        raise RowError("E-VAL-002", "API名称需 2–128 字")
    out["api_name"] = api_name
    desc = (values.get("描述") or "").strip()
    if desc:
        _check_len(desc, "描述", 500)
        out["description"] = desc
    system_name = _req(values, "业务系统")
    system = _match_system(db, name=system_name)
    if system is None:
        raise RowError("E-SYS-404", f"业务系统不存在：{system_name}")
    out["system_id"] = system.id
    url = _req(values, "URL")
    if not re.match(r"^https?://\S+$", url, re.IGNORECASE) or len(url) > 512:
        raise RowError("E-VAL-013", f"URL 必须为 http/https 绝对地址：{url}")
    out["api_url"] = url
    method = _req(values, "请求方式").upper()
    if method not in API_METHOD_ENUM:
        raise RowError("E-VAL-003", f"请求方式不在枚举内：{method}")
    out["http_method"] = method
    protocol = (values.get("传输协议") or "").strip().upper()
    if not protocol:
        protocol = "HTTPS" if url.lower().startswith("https://") else "HTTP"
    if protocol not in ("HTTPS", "HTTP", "OTHER"):
        raise RowError("E-VAL-003", f"传输协议不在枚举内：{protocol}")
    out["transport_protocol"] = protocol
    scope = _map_enum(values.get("开放范围"), "开放范围", API_SCOPE_MAP)
    if scope:
        out["exposure_scope"] = scope
    targets = (values.get("调用对象") or "").strip()
    if targets:
        _check_len(targets, "调用对象", 200)
        out["call_targets"] = targets
    caller_count = _parse_int(values.get("调用方数量"), "调用方数量", 0, 10**9)
    if caller_count is not None:
        out["caller_count"] = caller_count
    daily_calls = _parse_int(values.get("日均调用"), "日均调用", 0, 10**12)
    if daily_calls is not None:
        out["daily_calls"] = daily_calls
    auth = _map_enum(values.get("认证方式"), "认证方式", API_AUTH_MAP)
    if auth:
        out["auth_method"] = auth
    granularity = _map_enum(values.get("鉴权粒度"), "鉴权粒度", API_GRANULARITY_MAP)
    if granularity:
        out["authz_granularity"] = granularity
    risk = _map_enum(values.get("未授权风险"), "未授权风险", API_RISK_MAP)
    if risk:
        out["unauth_risk"] = risk
    sensitive = _parse_bool(values.get("敏感数据", ""), "敏感数据")
    if sensitive is not None:
        out["sensitive_data"] = sensitive
    level = (values.get("敏感级别") or "").strip()
    if level:
        _check_len(level, "敏感级别", 16)
        out["sensitive_level"] = level
    desens = _map_enum(values.get("脱敏"), "脱敏", DESENSITIZED_MAP)
    if desens:
        out["desensitized"] = desens
    waf = _parse_bool(values.get("WAF网关", ""), "WAF网关")
    if waf is not None:
        out["waf_gateway"] = waf
    limited = _parse_bool(values.get("限流", ""), "限流")
    if limited is not None:
        out["rate_limited"] = limited
    log_flag_raw = (values.get("调用日志") or "").strip()
    if log_flag_raw:
        if log_flag_raw in ("有", "是", "Y", "true"):
            out["call_log_enabled"] = True
        elif log_flag_raw in ("无", "否", "N", "false"):
            out["call_log_enabled"] = False
        elif log_flag_raw in ("未知", ""):
            out["call_log_enabled"] = None
        else:
            raise RowError("E-VAL-003", f"调用日志只能填 有/无/未知：{log_flag_raw}")
    retention = (values.get("日志时长") or "").strip()
    if retention:
        _check_len(retention, "日志时长", 32)
        out["log_retention"] = retention
    audit_alert = _parse_bool(values.get("审计告警", ""), "审计告警")
    if audit_alert is not None:
        out["audit_alert"] = audit_alert
    tested = _map_enum(values.get("安全测试"), "安全测试", SECURITY_TESTED_MAP)
    if tested:
        out["security_tested"] = tested
    online_raw = (values.get("上线时间") or "").strip()
    if online_raw:
        normalized_date = online_raw.replace("/", "-")
        try:
            parsed = datetime.strptime(normalized_date, "%Y-%m-%d").date()
        except ValueError as exc:
            raise RowError("E-VAL-014", f"上线时间格式非法（需 YYYY-MM-DD）：{online_raw}") from exc
        if parsed > date.today():
            raise RowError("E-VAL-014", f"上线时间不得晚于当前日期：{online_raw}")
        out["online_date"] = parsed.isoformat()
    owner = (values.get("责任人") or "").strip()
    if owner:
        out["owner_name"] = owner[:32]
    phone = _parse_contact(values.get("电话", ""), "电话")
    if phone:
        out["owner_phone"] = phone
    remark = (values.get("备注") or "").strip()
    if remark:
        _check_len(remark, "备注", 500)
        out["remark"] = remark
    extras: dict = {}
    for col in extra_columns:
        raw = (values.get(col) or "").strip()
        if raw:
            extras[col] = raw
    if extras:
        out["extra_fields"] = extras
    return out


# ============ 文件级校验 + 行校验入口 ============

def _build_rows(db: Session, template_code: str, template: dict, parsed: dict[str, list[dict]]) -> list[dict]:
    """逐行校验，返回行结果列表（含 VALID/ERROR/DUPLICATE/SKIPPED）。"""
    results: list[dict] = []
    seen_keys: set[str] = set()
    # TPL-02 跨 sheet 校验用：同文件内已出现的系统与子系统
    file_systems: set[str] = set()
    file_subsystems: set[tuple[str, str]] = set()

    def add_result(sheet: str, row_no: int, values: dict, normalized: dict | None,
                   status: str, code: str | None = None, message: str | None = None,
                   row_key: str | None = None):
        results.append({
            "sheet_name": sheet,
            "row_no": row_no,
            "raw": values,
            "normalized": normalized,
            "status": status,
            "error_code": code,
            "error_message": message,
            "row_key": row_key,
        })

    for sheet_name, rows in parsed.items():
        for item in rows:
            row_no = item["row_no"]
            values = item["values"]
            try:
                if template_code == "TPL-01":
                    normalized = _validate_tpl01(db, values)
                    key = normalized.get("system_code") or normalized["system_name"].lower()
                elif template_code == "TPL-02":
                    if sheet_name == "信息系统信息":
                        normalized = _validate_tpl02_sheet1(db, values)
                        key = normalized.get("system_code") or normalized["system_name"].lower()
                        file_systems.add(normalized["system_name"].lower())
                    elif sheet_name == "子系统信息":
                        normalized = _validate_tpl02_sheet2(db, values)
                        key = f"{normalized['system_name'].lower()}|{normalized['subsystem_name'].lower()}"
                        sys_lower = normalized["system_name"].lower()
                        system = _match_system(db, name=normalized["system_name"])
                        if system is None and sys_lower not in file_systems:
                            raise RowError("E-SYS-404", f"系统不存在：{normalized['system_name']}")
                        file_subsystems.add((sys_lower, normalized["subsystem_name"].lower()))
                    else:
                        normalized = _validate_tpl02_sheet3(db, values)
                        key = f"{normalized['system_name'].lower()}|{normalized['ip']}"
                        sys_lower = normalized["system_name"].lower()
                        system = _match_system(db, name=normalized["system_name"])
                        if system is None and sys_lower not in file_systems:
                            raise RowError("E-SYS-404", f"系统不存在：{normalized['system_name']}")
                        sub_name = normalized.get("subsystem_name")
                        if sub_name:
                            sub_lower = sub_name.lower()
                            sub_ok = (sys_lower, sub_lower) in file_subsystems
                            if not sub_ok and system is not None:
                                sub_ok = (
                                    db.query(BusinessSubsystem.id)
                                    .filter(
                                        BusinessSubsystem.system_id == system.id,
                                        BusinessSubsystem.subsystem_name == sub_name,
                                    )
                                    .first()
                                    is not None
                                )
                            if not sub_ok:
                                raise RowError("E-SUB-404", f"子系统不存在：{sub_name}")
                        asset = (
                            db.query(DepartmentAsset)
                            .filter(DepartmentAsset.ip == normalized["ip"])
                            .first()
                        )
                        if asset is None:
                            raise RowError("E-ASSET-404", f"IP 未入台账：{normalized['ip']}")
                        if asset.lifecycle_status == "OUT_OF_USE":
                            raise RowError("E-ASSET-405", f"资产已退库：{normalized['ip']}")
                        if asset.lifecycle_status != "IN_USE":
                            raise RowError("E-ASSET-404", f"资产未入库：{normalized['ip']}")
                elif template_code == "TPL-03":
                    normalized = _validate_tpl03(db, values)
                    key = normalized["ip"]
                elif template_code == "TPL-04":
                    normalized = _validate_tpl04(db, values)
                    key = normalized["ip"]
                elif template_code == "TPL-05":
                    normalized = _validate_tpl05(db, values)
                    key = f"{normalized['cidr']}"
                elif template_code == "TPL-06":
                    normalized = _validate_tpl06(db, values)
                    key = normalized["room_code"]
                else:  # TPL-07
                    extra_cols = [c for c in values.keys() if c not in TPL07_COLUMNS]
                    normalized = _validate_tpl07(db, values, extra_cols)
                    key = f"{normalized['system_id']}|{normalized['api_url']}|{normalized['http_method']}"
            except RowError as exc:
                add_result(sheet_name, row_no, values, None, "ERROR", exc.code, exc.message)
                continue
            except Exception as exc:  # noqa: BLE001
                add_result(sheet_name, row_no, values, None, "ERROR", "E-VAL-000", f"校验异常：{exc}")
                continue

            # 同文件重复
            dedup_key = f"{sheet_name}|{key}"
            if dedup_key in seen_keys:
                add_result(sheet_name, row_no, values, normalized, "ERROR", "E-VAL-DUP",
                           "同文件内重复（相同唯一键）", row_key=key)
                continue
            seen_keys.add(dedup_key)

            # 库内重复检查（按模板）
            dup_code = _check_db_duplicate(db, template_code, sheet_name, normalized)
            if dup_code:
                add_result(sheet_name, row_no, values, normalized, "DUPLICATE", dup_code,
                           _dup_message(dup_code), row_key=key)
                continue
            add_result(sheet_name, row_no, values, normalized, "VALID", row_key=key)
    return results


def _check_db_duplicate(db: Session, template_code: str, sheet_name: str, normalized: dict) -> str | None:
    if template_code in ("TPL-03", "TPL-04"):
        ip = normalized["ip"]
        exists = (
            db.query(DepartmentAsset.id)
            .filter(DepartmentAsset.ip == ip, DepartmentAsset.lifecycle_status != "OUT_OF_USE")
            .first()
        )
        if exists:
            return "E-ASSET-IP-DUP"
        if template_code == "TPL-04" and normalized.get("serial_no"):
            serial = (
                db.query(DepartmentAsset.id)
                .filter(DepartmentAsset.serial_no == normalized["serial_no"])
                .first()
            )
            if serial:
                return "E-DEV-SN-DUP"
    if template_code == "TPL-05":
        existing = (
            db.query(NetworkSegment.id)
            .filter(
                NetworkSegment.segment_type == "DEPT_BUSINESS",
                NetworkSegment.cidr == normalized["cidr"],
                NetworkSegment.status != "DELETED",
            )
            .first()
        )
        if existing:
            return "E-SEG-OVERLAP"
    if template_code == "TPL-06":
        existing = (
            db.query(ServerRoom.id)
            .filter(ServerRoom.room_code == normalized["room_code"])
            .first()
        )
        if existing:
            return "E-ROOM-DUP"
    if template_code == "TPL-07":
        existing = (
            db.query(ApiAsset.id)
            .filter(
                ApiAsset.system_id == normalized["system_id"],
                ApiAsset.api_url == normalized["api_url"],
                ApiAsset.http_method == normalized["http_method"],
            )
            .first()
        )
        if existing:
            return "E-API-DUP"
    if template_code == "TPL-01" and normalized.get("mlps_record_no"):
        dup = (
            db.query(BusinessSystem.id)
            .filter(
                BusinessSystem.mlps_record_no == normalized["mlps_record_no"],
                BusinessSystem.status != "MERGED",
            )
            .first()
        )
        if dup:
            return "E-SYS-MLPS-DUP"
    return None


def _dup_message(code: str) -> str:
    return {
        "E-ASSET-IP-DUP": "该 IP 在台账中已存在（非退库记录）",
        "E-DEV-SN-DUP": "序列号已存在",
        "E-SEG-OVERLAP": "同类型网段已存在相同或重叠 CIDR",
        "E-ROOM-DUP": "机房编码已存在",
        "E-API-DUP": "同系统同 URL 同方法的 API 已存在",
        "E-SYS-MLPS-DUP": "等保备案编号已存在",
    }.get(code, "重复数据")


# ============ 路由：模板元数据与下载 ============

@router.get("/imports/templates", dependencies=[Depends(require_permission("asset_list", "view"))])
def list_templates() -> dict:
    """模板元数据列表（前端导入中心选择模板用）。"""
    return {
        "items": [
            {
                "template_code": code,
                "template_name": spec["name"],
                "template_version": TEMPLATE_VERSION,
                "page": spec["page"],
                "target": spec["target"],
                "max_rows": spec["max_rows"],
                "sheets": list(spec["sheets"].keys()),
                "columns": spec["sheets"],
                "required": spec["required"],
            }
            for code, spec in TEMPLATES.items()
        ]
    }


@router.get(
    "/imports/templates/{template_code}/download",
    dependencies=[Depends(require_permission("asset_list", "view"))],
)
def download_template(template_code: str):
    """下载模板 xlsx（含示例行、说明 sheet、隐藏 _meta）。"""
    code = template_code.upper()
    spec = TEMPLATES.get(code)
    if spec is None:
        raise _err(404, "模板不存在")
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = Workbook()
    wb.remove(wb.active)
    header_font = Font(bold=True)
    header_fill = PatternFill("solid", fgColor="E8F5E9")

    for sheet_name, columns in spec["sheets"].items():
        ws = wb.create_sheet(sheet_name)
        ws.append(columns)
        for index, cell in enumerate(ws[1], start=1):
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = Alignment(horizontal="center")
            ws.column_dimensions[ws.cell(row=1, column=index).column_letter].width = max(14, len(columns[index - 1]) * 2.2)
        example = spec["example"][sheet_name] if isinstance(spec["example"], dict) else spec["example"]
        if example:
            ws.append(example)

    info = wb.create_sheet("说明")
    info.append(["模板编码", code])
    info.append(["模板名称", spec["name"]])
    info.append(["模板版本", TEMPLATE_VERSION])
    info.append(["单次行数上限", spec["max_rows"]])
    info.append(["必填列", "、".join(spec["required"])])
    info.append(["说明", "表头行请勿修改；示例行仅供参考，导入前请删除。空白单元格在更新模式下表示不修改。"])
    info.column_dimensions["A"].width = 16
    info.column_dimensions["B"].width = 80

    meta = wb.create_sheet("_meta")
    meta.append(["template_code", code])
    meta.append(["template_version", TEMPLATE_VERSION])
    meta.append(["generated_at", beijing_now().isoformat()])
    meta.sheet_state = "hidden"

    buffer = io.BytesIO()
    wb.save(buffer)
    buffer.seek(0)
    filename = f"{code}_{spec['name']}_{TEMPLATE_VERSION}.xlsx"
    from urllib.parse import quote

    headers = {
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"
    }
    return StreamingResponse(
        buffer,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers=headers,
    )


# ============ 路由：上传校验 ============

@router.post("/imports", status_code=201, dependencies=[Depends(require_permission("asset_list", "edit"))])
async def upload_import(
    file: UploadFile = File(...),
    template_code: str = Query(..., description="TPL-01 ~ TPL-07"),
    duplicate_strategy: str = Query("ERROR", pattern="^(ERROR|SKIP)$"),
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """上传文件并校验（V7 API-A29 上传校验）。"""
    code = template_code.upper()
    spec = TEMPLATES.get(code)
    if spec is None:
        raise _err(404, "模板不存在")
    if getattr(file, "size", None) is not None and file.size > MAX_FILE_BYTES:
        raise _err(413, "文件超过 10MB 上限（E-FILE-002）")
    raw = await file.read()
    if len(raw) > MAX_FILE_BYTES:
        raise _err(413, "文件超过 10MB 上限（E-FILE-002）")
    if not raw:
        raise _err(400, "文件为空")

    # xlsx 的 _meta 版本校验：存在则必须匹配当前版本
    name = (file.filename or "").lower()
    if name.endswith(".xlsx"):
        from openpyxl import load_workbook

        try:
            wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
            try:
                if "_meta" in wb.sheetnames:
                    meta_rows = list(wb["_meta"].iter_rows(values_only=True))
                    meta_map = {str(r[0]): str(r[1]) for r in meta_rows if len(r) >= 2}
                    if meta_map.get("template_code") and meta_map["template_code"].upper() != code:
                        raise _err(400, "文件模板编码与所选模板不一致（E-TPL-001）")
                    if meta_map.get("template_version") and meta_map["template_version"] != TEMPLATE_VERSION:
                        raise _err(400, f"模板版本不匹配（文件 {meta_map['template_version']}，当前 {TEMPLATE_VERSION}），请下载最新模板（E-TPL-001）")
            finally:
                wb.close()
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001
            raise _err(400, f"文件无法解析：{exc}") from exc

    parsed = _parse_upload(file.filename or "", raw, spec)
    total_rows = sum(len(rows) for rows in parsed.values())
    if total_rows == 0:
        raise _err(400, "文件没有数据行")
    if total_rows > spec["max_rows"]:
        raise _err(400, f"单次最多导入 {spec['max_rows']} 行（当前 {total_rows} 行），请拆分后导入（E-FILE-002）")

    row_results = _build_rows(db, code, spec, parsed)
    valid = sum(1 for r in row_results if r["status"] == "VALID")
    errors = sum(1 for r in row_results if r["status"] == "ERROR")
    duplicates = sum(1 for r in row_results if r["status"] == "DUPLICATE")
    skipped = 0
    if duplicate_strategy == "SKIP":
        # 跳过策略：重复行转为 SKIPPED，不计入错误
        for item in row_results:
            if item["status"] == "DUPLICATE":
                item["status"] = "SKIPPED"
        skipped = duplicates
        duplicates = 0
    else:
        # 报错策略：重复行计为错误
        for item in row_results:
            if item["status"] == "DUPLICATE":
                item["status"] = "ERROR"
        errors += duplicates
        duplicates = 0

    error_counts: dict[str, int] = {}
    for item in row_results:
        if item["status"] in ("ERROR", "DUPLICATE"):
            key = item["error_code"] or "E-VAL-000"
            error_counts[key] = error_counts.get(key, 0) + 1

    batch_no = _next_batch_no(db)
    batch = AssetImportBatch(
        batch_no=batch_no,
        template_code=code,
        template_version=TEMPLATE_VERSION,
        file_name=file.filename or "upload",
        file_size=len(raw),
        file_hash=hashlib.sha256(raw).hexdigest(),
        total_rows=len(row_results),
        valid_rows=valid,
        error_rows=errors,
        imported_rows=0,
        skipped_rows=skipped,
        status="VALIDATED",
        duplicate_strategy=duplicate_strategy,
        error_summary=error_counts or None,
        operator_id=current.id,
        started_at=beijing_now(),
        finished_at=beijing_now(),
    )
    db.add(batch)
    db.flush()
    for item in row_results:
        db.add(
            AssetImportRow(
                batch_id=batch.id,
                sheet_name=item["sheet_name"],
                row_no=item["row_no"],
                row_key=item["row_key"],
                raw_data=item["raw"],
                normalized_data=item["normalized"],
                validation_status=item["status"],
                error_code=item["error_code"],
                error_message=item["error_message"],
            )
        )
    _audit(db, current, "import", batch_no, {"template": code, "total": len(row_results), "valid": valid, "error": errors})
    db.commit()
    return _serialize_batch(batch)


# ============ 路由：批次查询与确认 ============

def _serialize_batch(batch: AssetImportBatch) -> dict:
    return {
        "batch_no": batch.batch_no,
        "template_code": batch.template_code,
        "template_name": TEMPLATES.get(batch.template_code, {}).get("name", ""),
        "template_version": batch.template_version,
        "file_name": batch.file_name,
        "file_size": batch.file_size,
        "total_rows": batch.total_rows,
        "valid_rows": batch.valid_rows,
        "error_rows": batch.error_rows,
        "imported_rows": batch.imported_rows,
        "skipped_rows": batch.skipped_rows,
        "status": batch.status,
        "duplicate_strategy": batch.duplicate_strategy,
        "error_summary": batch.error_summary or {},
        "started_at": to_beijing_iso(batch.started_at),
        "finished_at": to_beijing_iso(batch.finished_at),
        "created_at": to_beijing_iso(batch.created_at),
    }


@router.get("/imports", dependencies=[Depends(require_permission("asset_list", "view"))])
def list_batches(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
) -> dict:
    query = db.query(AssetImportBatch)
    total = query.count()
    rows = (
        query.order_by(AssetImportBatch.created_at.desc(), AssetImportBatch.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    return {
        "items": [_serialize_batch(b) for b in rows],
        "total": total,
        "page": page,
        "size": page_size,
    }


@router.get("/imports/{batch_no}", dependencies=[Depends(require_permission("asset_list", "view"))])
def batch_detail(
    batch_no: str,
    status: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
) -> dict:
    batch = db.query(AssetImportBatch).filter(AssetImportBatch.batch_no == batch_no).first()
    if batch is None:
        raise _err(404, "导入批次不存在")
    query = db.query(AssetImportRow).filter(AssetImportRow.batch_id == batch.id)
    if status:
        query = query.filter(AssetImportRow.validation_status == status.upper())
    total = query.count()
    rows = (
        query.order_by(AssetImportRow.sheet_name, AssetImportRow.row_no)
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    return {
        "batch": _serialize_batch(batch),
        "rows": [
            {
                "id": r.id,
                "sheet_name": r.sheet_name,
                "row_no": r.row_no,
                "row_key": r.row_key,
                "raw_data": r.raw_data,
                "validation_status": r.validation_status,
                "error_code": r.error_code,
                "error_message": r.error_message,
                "target_table": r.target_table,
                "target_id": r.target_id,
            }
            for r in rows
        ],
        "total": total,
        "page": page,
        "size": page_size,
    }


@router.get(
    "/imports/{batch_no}/errors",
    dependencies=[Depends(require_permission("asset_list", "view"))],
)
def download_errors(
    batch_no: str,
    db: Session = Depends(get_db),
) -> StreamingResponse:
    """下载错误行 CSV（含原始列 + 错误码 + 错误原因）。"""
    batch = db.query(AssetImportBatch).filter(AssetImportBatch.batch_no == batch_no).first()
    if batch is None:
        raise _err(404, "导入批次不存在")
    rows = (
        db.query(AssetImportRow)
        .filter(
            AssetImportRow.batch_id == batch.id,
            AssetImportRow.validation_status.in_(["ERROR", "DUPLICATE"]),
        )
        .order_by(AssetImportRow.sheet_name, AssetImportRow.row_no)
        .all()
    )
    columns = TEMPLATES.get(batch.template_code, {}).get("sheets", {})
    first_sheet = next(iter(columns), None)
    headers = columns.get(first_sheet, []) if first_sheet else []
    buffer = io.StringIO()
    buffer.write("\ufeff")
    writer = csv.writer(buffer)
    writer.writerow(["工作表", "行号", "错误码", "错误原因", *headers])
    for r in rows:
        raw = r.raw_data or {}
        writer.writerow([
            r.sheet_name,
            r.row_no,
            r.error_code or "",
            r.error_message or "",
            *[raw.get(h, "") for h in headers],
        ])
    buffer.seek(0)
    return StreamingResponse(
        iter([buffer.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename=import_errors_{batch_no}.csv"},
    )


@router.post(
    "/imports/{batch_no}/confirm",
    dependencies=[Depends(require_permission("asset_list", "edit"))],
)
def confirm_import(
    batch_no: str,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """确认写入（V7 API-A29）：逐行保存点，部分成功，结果逐行回传。"""
    batch = db.query(AssetImportBatch).filter(AssetImportBatch.batch_no == batch_no).first()
    if batch is None:
        raise _err(404, "导入批次不存在")
    if batch.status not in ("VALIDATED", "COMPLETED_WITH_ERRORS"):
        raise _err(409, f"当前批次状态不允许确认导入：{batch.status}")
    if batch.status == "COMPLETED_WITH_ERRORS" and batch.imported_rows > 0:
        raise _err(409, "该批次已导入过，请勿重复提交")
    if batch.status == "COMPLETED":
        raise _err(409, "该批次已导入完成，请勿重复提交")
    rows = (
        db.query(AssetImportRow)
        .filter(
            AssetImportRow.batch_id == batch.id,
            AssetImportRow.validation_status == "VALID",
        )
        .all()
    )
    if not rows:
        raise _err(400, "没有可导入的有效行")
    # TPL-02 需按 Sheet1 → Sheet2 → Sheet3 顺序处理（V7 §7.3）
    sheet_order = {"信息系统信息": 0, "子系统信息": 1, "关联IP资产信息": 2}
    rows.sort(key=lambda r: (sheet_order.get(r.sheet_name, 0), r.row_no))

    batch.status = "IMPORTING"
    db.commit()

    imported, failed = 0, 0
    writer_fn = _confirm_writers[batch.template_code]
    for row in rows:
        normalized = row.normalized_data or {}
        try:
            with db.begin_nested():
                target_table, target_id = writer_fn(db, normalized, batch, current)
            row.target_table = target_table
            row.target_id = target_id
            imported += 1
        except RowError as exc:
            row.validation_status = "ERROR"
            row.error_code = exc.code
            row.error_message = exc.message
            failed += 1
        except Exception as exc:  # noqa: BLE001
            row.validation_status = "ERROR"
            row.error_code = "E-WRITE-001"
            row.error_message = f"写入失败：{exc}"[:500]
            failed += 1
    batch.imported_rows = imported
    batch.error_rows = batch.error_rows + failed
    batch.status = "COMPLETED" if failed == 0 else "COMPLETED_WITH_ERRORS"
    batch.finished_at = beijing_now()
    _audit(db, current, "import_confirm", batch_no, {"imported": imported, "failed": failed})
    db.commit()
    db.refresh(batch)
    return _serialize_batch(batch)


# ============ 确认写入器（逐模板） ============

def _write_system_fields(db: Session, system: BusinessSystem, normalized: dict) -> None:
    """按非空字段更新系统（空值不覆盖），并同步子系统与访问地址。"""
    updatable = (
        "category_l1", "category_l2", "project_year", "system_type", "mlps_level",
        "is_critical_infra", "mlps_record_no", "mlps_eval_year", "deploy_env",
        "net_sec_org_id", "net_sec_owner", "net_sec_phone", "net_sec_mobile",
        "net_sec_email", "biz_org_id", "biz_owner", "biz_owner_contact",
        "ops_org_id", "ops_org_ext", "ops_owner", "ops_owner_contact",
        "maintain_org_id", "maintain_owner", "developer_name", "developer_contact",
        "developer_phone", "remark",
    )
    changed = False
    for key in updatable:
        if key in normalized and normalized[key] is not None:
            if getattr(system, key) != normalized[key]:
                setattr(system, key, normalized[key])
                changed = True
    if normalized.get("access_urls") is not None:
        if list(system.access_urls or []) != normalized["access_urls"]:
            system.access_urls = normalized["access_urls"]
            changed = True
    if changed:
        system.version = int(system.version or 1) + 1
    for sub_name in normalized.get("subsystems") or []:
        exists = (
            db.query(BusinessSubsystem.id)
            .filter(
                BusinessSubsystem.system_id == system.id,
                BusinessSubsystem.subsystem_name == sub_name,
            )
            .first()
        )
        if exists is None:
            db.add(BusinessSubsystem(system_id=system.id, subsystem_name=sub_name))


def _confirm_tpl01(db: Session, normalized: dict, batch: AssetImportBatch, current: User):
    system = _match_system(db, name=normalized["system_name"], code=normalized.get("system_code", ""))
    if system is None:
        code = normalized.get("system_code") or _next_system_code(db)
        system = BusinessSystem(
            system_code=code,
            system_name=normalized["system_name"],
            source_type="IMPORT",
            status="ACTIVE",
            version=1,
            created_by=current.id,
            updated_by=current.id,
        )
        db.add(system)
        db.flush()
    _write_system_fields(db, system, normalized)
    db.flush()
    return "business_systems", system.id


def _confirm_tpl02(db: Session, normalized: dict, batch: AssetImportBatch, current: User):
    # 通过 row 所在 sheet 判断目标，normalized 内含特征字段
    if "subsystem_name" in normalized and "ip" not in normalized:
        system = _match_system(db, name=normalized["system_name"])
        if system is None:
            raise RowError("E-SYS-404", f"系统不存在：{normalized['system_name']}")
        sub = (
            db.query(BusinessSubsystem)
            .filter(
                BusinessSubsystem.system_id == system.id,
                BusinessSubsystem.subsystem_name == normalized["subsystem_name"],
            )
            .first()
        )
        if sub is None:
            sub = BusinessSubsystem(system_id=system.id, subsystem_name=normalized["subsystem_name"])
            db.add(sub)
        if normalized.get("subsystem_code"):
            duplicate = (
                db.query(BusinessSubsystem.id)
                .filter(
                    BusinessSubsystem.system_id == system.id,
                    BusinessSubsystem.subsystem_code == normalized["subsystem_code"],
                    BusinessSubsystem.id != sub.id if sub.id else True,
                )
                .first()
            )
            if duplicate:
                raise RowError("E-SUB-DUP", f"子系统编码已存在：{normalized['subsystem_code']}")
            sub.subsystem_code = normalized["subsystem_code"]
        for key in ("owner_name", "owner_phone", "remark"):
            if normalized.get(key):
                setattr(sub, key, normalized[key])
        db.flush()
        return "business_subsystems", sub.id

    if "ip" in normalized:
        system = _match_system(db, name=normalized["system_name"])
        if system is None:
            raise RowError("E-SYS-404", f"系统不存在：{normalized['system_name']}")
        asset = (
            db.query(DepartmentAsset)
            .filter(DepartmentAsset.ip == normalized["ip"])
            .first()
        )
        if asset is None:
            raise RowError("E-ASSET-404", f"IP 未入台账：{normalized['ip']}")
        if asset.lifecycle_status == "OUT_OF_USE":
            raise RowError("E-ASSET-405", f"资产已退库：{normalized['ip']}")
        if asset.lifecycle_status != "IN_USE":
            raise RowError("E-ASSET-404", f"资产未入库：{normalized['ip']}")
        subsystem_id = None
        if normalized.get("subsystem_name"):
            sub = (
                db.query(BusinessSubsystem)
                .filter(
                    BusinessSubsystem.system_id == system.id,
                    BusinessSubsystem.subsystem_name == normalized["subsystem_name"],
                )
                .first()
            )
            if sub is None:
                raise RowError("E-SUB-404", f"子系统不存在：{normalized['subsystem_name']}")
            subsystem_id = sub.id
        rel = (
            db.query(AssetSystemRel)
            .filter(
                AssetSystemRel.asset_id == asset.id,
                AssetSystemRel.system_id == system.id,
                AssetSystemRel.subsystem_id == subsystem_id,
            )
            .first()
        )
        if rel is None:
            rel = AssetSystemRel(
                asset_id=asset.id,
                system_id=system.id,
                subsystem_id=subsystem_id,
                relation_source="IMPORT",
                created_by=current.id,
            )
            db.add(rel)
        if normalized.get("port"):
            rel.port = normalized["port"]
        if normalized.get("deploy_env"):
            rel.deploy_env = normalized["deploy_env"]
        if normalized.get("remark"):
            rel.remark = normalized["remark"]
        if normalized.get("is_primary"):
            db.query(AssetSystemRel).filter(
                AssetSystemRel.asset_id == asset.id,
                AssetSystemRel.is_primary.is_(True),
                AssetSystemRel.id != rel.id if rel.id else True,
            ).update({"is_primary": False})
            rel.is_primary = True
            asset.system_id = system.id
            asset.system_name = system.system_name
        asset.layer_business = True
        db.flush()
        return "asset_system_rel", rel.id

    # Sheet1：系统建档
    system = _match_system(db, name=normalized["system_name"], code=normalized.get("system_code", ""))
    if system is None:
        code = normalized.get("system_code") or _next_system_code(db)
        system = BusinessSystem(
            system_code=code,
            system_name=normalized["system_name"],
            source_type="IMPORT",
            status="ACTIVE",
            version=1,
            created_by=current.id,
            updated_by=current.id,
        )
        db.add(system)
        db.flush()
    _write_system_fields(db, system, normalized)
    db.flush()
    return "business_systems", system.id


def _confirm_asset_import(db: Session, normalized: dict, batch: AssetImportBatch, current: User):
    """TPL-03 / TPL-04 共用：创建待入库资产 + 入库单 + 标签。"""
    # 入库前再次校验 IP（保存点内，捕获并发写入）
    exists = (
        db.query(DepartmentAsset.id)
        .filter(DepartmentAsset.ip == normalized["ip"], DepartmentAsset.lifecycle_status != "OUT_OF_USE")
        .first()
    )
    if exists:
        raise RowError("E-ASSET-IP-DUP", f"该 IP 已存在于台账：{normalized['ip']}")
    code = None
    for _ in range(5):
        candidate = _next_asset_code(db)
        if db.query(DepartmentAsset.id).filter(DepartmentAsset.asset_code == candidate).first() is None:
            code = candidate
            break
    if code is None:
        raise RowError("E-WRITE-001", "资产编号生成失败")
    extra = {"import_source": batch.template_code}
    if normalized.get("terminal_user"):
        extra["terminal_user"] = normalized["terminal_user"]
    asset = DepartmentAsset(
        asset_code=code,
        asset_name=normalized["asset_name"],
        ip=normalized["ip"],
        ip_external=None,
        ip_internal=None,
        mac=normalized.get("mac"),
        category_l1=normalized["category_l1"],
        category_l2=normalized.get("category_l2"),
        deploy_env=normalized.get("deploy_env") or "PROD",
        lifecycle_status="PENDING_INBOUND",
        review_status="PENDING",
        inbound_mode="BATCH_IMPORT",
        batch_no=batch.batch_no,
        org_node_id=normalized["org_node_id"],
        net_sec_org_id=normalized.get("net_sec_org_id"),
        security_owner=normalized.get("security_owner"),
        app_ops_owner=normalized.get("app_ops_owner"),
        device_vendor=normalized.get("device_vendor"),
        device_model=normalized.get("device_model"),
        serial_no=normalized.get("serial_no"),
        room_id=normalized.get("room_id"),
        cabinet=normalized.get("cabinet"),
        u_position=normalized.get("u_position"),
        os_name=normalized.get("os_name"),
        remark=normalized.get("remark"),
        extra_fields=extra,
        layer_business=False,
        version=1,
        created_by=current.id,
        updated_by=current.id,
    )
    db.add(asset)
    db.flush()
    order = AssetLifecycleOrder(
        order_no=_next_order_no(db, "INBOUND"),
        order_type="INBOUND",
        asset_id=asset.id,
        batch_no=batch.batch_no,
        status="PENDING",
        applicant_id=current.id,
        applied_at=beijing_now(),
        version=1,
    )
    db.add(order)
    # 标签：风险 + 终端子类
    tag_codes = []
    if normalized.get("risk_tag"):
        tag_codes.append(normalized["risk_tag"])
    if normalized.get("subtype_tag"):
        tag_codes.append(normalized["subtype_tag"])
    for tag_code in tag_codes:
        tag = db.query(AssetTagDict).filter(AssetTagDict.tag_code == tag_code).first()
        if tag is not None:
            db.add(
                AssetTagRel(
                    asset_id=asset.id,
                    tag_id=tag.id,
                    dimension_code=tag.dimension_code,
                    created_by=current.id,
                )
            )
    db.flush()
    return "department_assets", asset.id


def _confirm_tpl05(db: Session, normalized: dict, batch: AssetImportBatch, current: User):
    cidr = normalized["cidr"]
    net = ipaddress.ip_network(cidr, strict=False)
    existing = (
        db.query(NetworkSegment)
        .filter(
            NetworkSegment.segment_type == "DEPT_BUSINESS",
            NetworkSegment.status != "DELETED",
        )
        .all()
    )
    target = None
    cross_conflict = False
    vdc = (
        db.query(NetworkSegment.cidr)
        .filter(NetworkSegment.segment_type == "VDC_SAFETY", NetworkSegment.status == "ACTIVE")
        .all()
    )
    for (vdc_cidr,) in vdc:
        try:
            if net.overlaps(ipaddress.ip_network(vdc_cidr, strict=False)):
                cross_conflict = True
                break
        except ValueError:
            continue
    for seg in existing:
        try:
            other = ipaddress.ip_network(seg.cidr, strict=False)
        except ValueError:
            continue
        if seg.cidr == cidr:
            target = seg
            break
        if net.overlaps(other):
            raise RowError("E-SEG-OVERLAP", f"与已有业务网段 {seg.cidr} 重叠")
    if target is None:
        target = NetworkSegment(
            segment_name=normalized["segment_name"],
            segment_type="DEPT_BUSINESS",
            cidr=cidr,
            org_node_id=normalized["org_node_id"],
            dept_node_id=normalized.get("dept_node_id"),
            vlan=normalized.get("vlan"),
            gateway=normalized.get("gateway"),
            cross_conflict=cross_conflict,
            status=normalized.get("status") or "ACTIVE",
            source="IMPORT",
            remark=normalized.get("remark"),
            version=1,
            created_by=current.id,
            updated_by=current.id,
        )
        db.add(target)
    else:
        target.segment_name = normalized["segment_name"]
        target.org_node_id = normalized["org_node_id"]
        target.dept_node_id = normalized.get("dept_node_id")
        target.vlan = normalized.get("vlan")
        target.gateway = normalized.get("gateway")
        target.status = normalized.get("status") or "ACTIVE"
        target.remark = normalized.get("remark")
        target.version = int(target.version or 1) + 1
        target.updated_by = current.id
    db.flush()
    systems = normalized.get("systems") or []
    if systems:
        db.query(NetworkSegmentSystem).filter(
            NetworkSegmentSystem.segment_id == target.id
        ).delete()
        for sys_name in systems:
            sys_obj = _match_system(db, name=sys_name)
            if sys_obj is None:
                raise RowError("E-SYS-404", f"关联业务系统不存在：{sys_name}")
            db.add(NetworkSegmentSystem(segment_id=target.id, system_id=sys_obj.id, created_by=current.id))
    db.flush()
    return "network_segments", target.id


def _confirm_tpl06(db: Session, normalized: dict, batch: AssetImportBatch, current: User):
    room = db.query(ServerRoom).filter(ServerRoom.room_code == normalized["room_code"]).first()
    if room is None:
        other = (
            db.query(ServerRoom)
            .filter(ServerRoom.room_name == normalized["room_name"])
            .first()
        )
        if other is not None:
            raise RowError("E-ROOM-NAME-DUP", f"机房名称已被其他机房使用：{normalized['room_name']}")
        room = ServerRoom(
            room_code=normalized["room_code"],
            room_name=normalized["room_name"],
            location=normalized.get("location"),
            room_type=normalized.get("room_type"),
            status=normalized.get("status") or "ACTIVE",
            remark=normalized.get("remark"),
            source="IMPORT",
            batch_no=batch.batch_no,
            version=1,
            created_by=current.id,
            updated_by=current.id,
        )
        db.add(room)
    else:
        other = (
            db.query(ServerRoom)
            .filter(ServerRoom.room_name == normalized["room_name"], ServerRoom.id != room.id)
            .first()
        )
        if other is not None:
            raise RowError("E-ROOM-NAME-DUP", f"机房名称已被其他机房使用：{normalized['room_name']}")
        room.room_name = normalized["room_name"]
        room.location = normalized.get("location")
        room.room_type = normalized.get("room_type")
        room.status = normalized.get("status") or "ACTIVE"
        room.remark = normalized.get("remark")
        room.version = int(room.version or 1) + 1
        room.updated_by = current.id
    db.flush()
    return "server_rooms", room.id


def _confirm_tpl07(db: Session, normalized: dict, batch: AssetImportBatch, current: User):
    api = (
        db.query(ApiAsset)
        .filter(
            ApiAsset.system_id == normalized["system_id"],
            ApiAsset.api_url == normalized["api_url"],
            ApiAsset.http_method == normalized["http_method"],
        )
        .first()
    )
    fields = (
        "api_name", "description", "transport_protocol", "exposure_scope", "call_targets",
        "caller_count", "daily_calls", "auth_method", "authz_granularity", "unauth_risk",
        "sensitive_data", "sensitive_level", "desensitized", "waf_gateway", "rate_limited",
        "call_log_enabled", "log_retention", "audit_alert", "security_tested",
        "owner_name", "owner_phone", "remark",
    )
    if api is None:
        code = _next_api_code(db)
        api = ApiAsset(
            api_code=code,
            api_name=normalized["api_name"],
            system_id=normalized["system_id"],
            api_url=normalized["api_url"],
            http_method=normalized["http_method"],
            source="IMPORT",
            status="ACTIVE",
            batch_no=batch.batch_no,
            extra_fields=normalized.get("extra_fields") or {},
            version=1,
            created_by=current.id,
            updated_by=current.id,
        )
        for key in fields:
            if key in normalized and normalized[key] is not None:
                setattr(api, key, normalized[key])
        if normalized.get("online_date"):
            api.online_date = _parse_iso_date(normalized["online_date"])
        db.add(api)
    else:
        for key in fields:
            if key in normalized and normalized[key] is not None:
                setattr(api, key, normalized[key])
        if normalized.get("online_date"):
            api.online_date = _parse_iso_date(normalized["online_date"])
        if normalized.get("extra_fields"):
            merged = dict(api.extra_fields or {})
            merged.update(normalized["extra_fields"])
            api.extra_fields = merged
        api.version = int(api.version or 1) + 1
        api.updated_by = current.id
    db.flush()
    return "api_assets", api.id


def _parse_iso_date(text: str):
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        return None


def _next_api_code(db: Session) -> str:
    year = datetime.now().year
    prefix = f"API-{year}-"
    last = (
        db.query(func.max(ApiAsset.api_code))
        .filter(ApiAsset.api_code.like(f"{prefix}%"))
        .scalar()
    )
    seq = 1
    if last:
        try:
            seq = int(str(last).rsplit("-", 1)[-1]) + 1
        except ValueError:
            seq = 1
    return f"{prefix}{seq:05d}"


_confirm_writers = {
    "TPL-01": _confirm_tpl01,
    "TPL-02": _confirm_tpl02,
    "TPL-03": _confirm_asset_import,
    "TPL-04": _confirm_asset_import,
    "TPL-05": _confirm_tpl05,
    "TPL-06": _confirm_tpl06,
    "TPL-07": _confirm_tpl07,
}
