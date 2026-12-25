"""资产来源注册与字段映射（草稿，未接入接口）。

``STANDARD_FIELDS`` 是 2026-12-18 上午的单表 ``std_asset`` 草案，含政务云。
当前建表口径是四张公共表，见 ``docs/资产发现API对接数据规范-20261218.md``。
接口目前只从 ``asset_cleaners`` 取 IP / MAC / 操作系统的兼容规则。
"""
from __future__ import annotations

from typing import Any, Iterable

from app.core.asset_cleaners import apply_rules

# ============ 标准资产字段 ============

STANDARD_FIELDS: tuple[str, ...] = (
    "source",            # 来源编码
    "source_id",         # 来源内唯一键
    "asset_name",        # 资产名
    "ip",                # 主 IP
    "ip_external",       # 外网 IP
    "mac",               # MAC
    "os_family",         # 操作系统族
    "os_version",        # 操作系统版本
    "biz_group",         # 业务组
    "owner",             # 负责人
    "status",            # 在线状态：在线/离线/停用/未知
    "asset_type",        # 资产类型：服务器/终端/IP/组件/端口...
    "cpu_core",          # CPU 核数
    "cpu_model",         # CPU 型号
    "memory_gb",         # 内存（GB）
    "agent_version",     # Agent 版本
    "extra",             # 未映射的原始字段
)

# 对象类型（一个来源可以提供多种）
OBJECT_TYPES: tuple[str, ...] = (
    "host",        # 主机/服务器
    "terminal",    # 终端
    "component",   # 软件组件
    "port",        # 服务端点
    "account",     # 主机账号
    "site",        # Web 站点
    "database",    # 数据库实例
)


# ============ 来源注册表 ============

# code -> {label, objects: {object_type: mapping_spec}}
SOURCES: dict[str, dict[str, Any]] = {}

SOURCE_LABELS: dict[str, str] = {
    "QT": "青藤万相",
    "JT": "椒图云锁",
    "TQ": "奇安信天擎",
    "GC": "政务云",
    "FY": "内网资产测绘",
}

# ============ 三个已有来源的映射配置 ============

QINGTENG_HOST_MAPPING: dict[str, Any] = {
    "key": "agentId",
    "fields": {
        "source_id": {"from": "agentId"},
        "asset_name": {"from": "hostname", "fallback": "displayIp", "clean": ["hostname_placeholder"]},
        "ip": {"from": "displayIp", "clean": ["ip_norm"]},
        "ip_external": {"from": "externalIp", "clean": ["ip_norm"]},
        "mac": {"from": "networkCards", "clean": ["mac_from_nic_list"]},
        "os_family": {"from": "platform", "clean": ["os_family"]},
        "os_version": {"from": "platform", "clean": ["os_version"]},
        "biz_group": {"from": "bizGroup"},
        "owner": {"from": "chargeName"},
        "status": {"from": "agentStatus", "clean": ["qt_status"]},
        "asset_type": {"const": "服务器"},
        "cpu_core": {"from": "cpu"},
        "cpu_model": {"from": "cpuBrand"},
        "memory_gb": {"from": "memorySize", "clean": ["memory_gb"]},
        "agent_version": {"from": "agentVersion"},
    },
    # 未在映射里出现的原始字段进 extra
    "extra_prefix": "raw_",
}

JIAOTU_HOST_MAPPING: dict[str, Any] = {
    "key": "uuid",
    "fields": {
        "source_id": {"from": "uuid"},
        "asset_name": {"from": "machineName", "fallback": "intranetIp", "clean": ["hostname_placeholder"]},
        "ip": {"from": "intranetIp", "clean": ["ip_norm"]},
        "ip_external": {"from": "extranetIp", "clean": ["ip_norm"]},
        "mac": {"from": "mac", "clean": ["mac_norm"]},
        "os_family": {"from": "osName", "clean": ["os_family"]},
        "os_version": {"from": "osName", "clean": ["os_version"]},
        "status": {"from": "onlineStatus", "clean": ["bool_status"]},
        "asset_type": {"const": "服务器"},
        "agent_version": {"from": "softwareVersion"},
    },
    "extra_prefix": "raw_",
}

TIANQING_TERMINAL_MAPPING: dict[str, Any] = {
    "key": "client_id",
    "fields": {
        "source_id": {"from": "client_id"},
        "asset_name": {"from": "computer_name", "fallback": "ip", "clean": ["hostname_placeholder"]},
        "ip": {"from": "ip", "clean": ["ip_norm"]},
        "mac": {"from": "mac", "clean": ["mac_norm"]},
        "os_family": {"from": "os_name", "clean": ["os_family"]},
        "os_version": {"from": "os_version", "clean": ["os_version"]},
        "biz_group": {"from": "group_name"},
        "owner": {"from": "login_account"},
        "status": {"from": "online_status", "clean": ["bool_status"]},
        "asset_type": {"const": "终端"},
        "agent_version": {"from": "main_program_version"},
    },
    "extra_prefix": "raw_",
}


def register_source(
    code: str,
    label: str,
    objects: dict[str, dict[str, Any]],
    *,
    overwrite: bool = False,
) -> None:
    """登记一个来源。``objects`` 形如 ``{"host": MAPPING_SPEC}``。"""
    code = code.strip().upper()
    if not code:
        raise ValueError("来源编码不能为空")
    if code in SOURCES and not overwrite:
        raise ValueError(f"来源 {code} 已登记")
    SOURCES[code] = {"label": label, "objects": objects}
    SOURCE_LABELS[code] = label


def get_mapping(code: str, object_type: str) -> dict[str, Any]:
    """取某来源某对象类型的映射配置。"""
    source = SOURCES.get((code or "").strip().upper())
    if source is None:
        raise KeyError(f"未登记的来源：{code}")
    mapping = source["objects"].get(object_type)
    if mapping is None:
        raise KeyError(f"来源 {code} 不支持对象类型 {object_type}")
    return mapping


def map_record(code: str, object_type: str, row: dict[str, Any]) -> dict[str, Any]:
    """把一条原始记录映射成标准字段。

    - ``const``：固定值；
    - ``from``：取原始字段；
    - ``clean``：按顺序执行清洗规则；
    - ``fallback``：清洗后为空时改取另一个原始字段；
    - 原始记录里未消费的字段按 ``extra_prefix`` 收进 ``extra``。
    """
    mapping = get_mapping(code, object_type)
    fields = mapping.get("fields", {})
    consumed = {mapping.get("key")}
    out: dict[str, Any] = {}

    for std, spec in fields.items():
        if "const" in spec:
            out[std] = spec["const"]
            continue
        raw_field = spec.get("from")
        consumed.add(raw_field)
        context = {"ip": row.get("ip") or row.get("displayIp") or row.get("intranetIp")}
        value = apply_rules(row.get(raw_field), spec.get("clean", []), context)
        fallback = spec.get("fallback")
        if (value is None or value == "") and fallback:
            consumed.add(fallback)
            value = apply_rules(row.get(fallback), spec.get("clean", []), context)
        out[std] = value

    prefix = mapping.get("extra_prefix")
    if prefix:
        extras = {k: v for k, v in row.items() if k not in consumed and k not in fields}
        out["extra"] = {f"{prefix}{k}": v for k, v in extras.items()}
    out["source"] = (code or "").strip().upper()
    return out


def map_records(code: str, object_type: str, rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """批量映射。"""
    return [map_record(code, object_type, row) for row in rows]


# ============ 接入基类 ============

class BaseConnector:
    """来源接入基类：新来源只需实现 ``fetch``，映射走配置。"""

    source_code: str = ""
    label: str = ""
    object_types: tuple[str, ...] = ()

    def fetch(self, object_type: str, cursor: dict | None = None) -> list[dict[str, Any]]:
        raise NotImplementedError

    def map_row(self, object_type: str, row: dict[str, Any]) -> dict[str, Any]:
        return map_record(self.source_code, object_type, row)


# ============ 内置来源登记 ============

register_source(
    "QT",
    "青藤万相",
    {
        "host": QINGTENG_HOST_MAPPING,
    },
)
register_source(
    "JT",
    "椒图云锁",
    {
        "host": JIAOTU_HOST_MAPPING,
    },
)
register_source(
    "TQ",
    "奇安信天擎",
    {
        "terminal": TIANQING_TERMINAL_MAPPING,
    },
)
