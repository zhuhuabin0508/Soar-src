"""资产数据清洗规则库（可注册、可配置引用）。

设计目的：把原先散落在各接口里的清洗逻辑收敛成一套**有名字的规则**。
字段映射配置里只写规则名（如 ``ip_norm``），新增来源时不需要改代码。

规则分两类：
- 兼容规则：与 ``asset_center.py`` 现有实现语义完全一致，用于平滑迁移；
- 标准规则：输出统一标准字段（如 ``os_family`` 输出「银河麒麟」）。
"""
from __future__ import annotations

import ipaddress
import json
import re
from typing import Any, Callable

# ============ 基础正则 / 常量 ============

IP_SPLIT_RE = re.compile(r"[,;\s]+")
MAC_CLEAN_RE = re.compile(r"[^0-9A-Fa-f]")
VERSION_V_RE = re.compile(r"[Vv](\d+(?:\.\d+)*)")
VERSION_NUM_RE = re.compile(r"(\d+(?:\.\d+)+)")

# 兼容 asset_center.py 的历史枚举（麒麟 / Linux 这类粗粒度）
OS_RULES_LEGACY: tuple[tuple[str, str], ...] = (
    ("麒麟", "麒麟"), ("kylin", "麒麟"),
    ("统信", "统信"), ("uniontech", "统信"), ("uos", "统信"),
    ("windows", "Windows"),
    ("darwin", "macOS"), ("mac os", "macOS"), ("macos", "macOS"),
    ("欧拉", "Linux"), ("euler", "Linux"), ("alinux", "Linux"),
    ("tencentos", "Linux"), ("rocky", "Linux"), ("oracle linux", "Linux"),
    ("amazon linux", "Linux"), ("linux", "Linux"), ("centos", "Linux"),
    ("ubuntu", "Linux"), ("debian", "Linux"), ("redhat", "Linux"),
    ("red hat", "Linux"), ("suse", "Linux"),
)
OS_PLACEHOLDERS = {"other", "unknown", "未知", "其他", "-", "--", "/"}

# 标准口径的操作系统族（用于统一资产模型）
OS_FAMILY_RULES: tuple[tuple[str, str], ...] = (
    ("neokylin", "银河麒麟"), ("kylin", "银河麒麟"), ("麒麟", "银河麒麟"),
    ("uniontech", "统信UOS"), ("uos", "统信UOS"), ("统信", "统信UOS"),
    ("openeuler", "openEuler"), ("euler", "openEuler"), ("欧拉", "openEuler"),
    ("centos", "CentOS"), ("ubuntu", "Ubuntu"), ("debian", "Debian"),
    ("redhat", "RedHat"), ("red hat", "RedHat"), ("suse", "SUSE"),
    ("windows", "Windows"), ("macos", "macOS"), ("mac os", "macOS"),
)

ONLINE_MAP_COMMON = {
    "online": "在线", "offline": "离线", "unknown": "未知",
    "在线": "在线", "离线": "离线", "未知": "未知",
}
QINGTENG_STATUS_MAP = {"0": "在线", "1": "离线", "2": "停用"}
BOOL_STATUS_MAP = {
    "true": "在线", "false": "离线", "t": "在线", "f": "离线",
    "1": "在线", "0": "离线", "yes": "在线", "no": "离线",
}


# ============ 规则实现 ============

def clean_ip(raw: Any) -> str:
    """IP 归一：拆分多值，返回第一个合法 IP 或网段（与既有实现一致）。"""
    value = str(raw or "").strip()
    if not value:
        return ""
    for token in IP_SPLIT_RE.split(value):
        token = token.strip()
        if not token:
            continue
        try:
            return str(ipaddress.ip_address(token))
        except ValueError:
            try:
                return str(ipaddress.ip_network(token, strict=False))
            except ValueError:
                continue
    return value


def clean_ipv6(raw: Any, max_length: int = 512) -> str:
    """保留真实 IPv6。去掉前缀长度，多个地址用逗号连接；非法片段丢掉，不编造。"""
    value = str(raw or "").strip()
    if not value:
        return ""
    kept: list[str] = []
    seen: set[str] = set()
    for token in IP_SPLIT_RE.split(value):
        token = token.strip().strip("[]")
        if not token:
            continue
        if "/" in token:
            token = token.split("/", 1)[0].strip()
        if not token:
            continue
        try:
            addr = ipaddress.IPv6Address(token)
        except ValueError:
            continue
        text = str(addr)
        if text in seen:
            continue
        seen.add(text)
        kept.append(text)
    return ",".join(kept)[:max_length]


def clean_mac(raw: Any) -> str:
    """MAC 归一：AA:BB:CC:DD:EE:FF；拒绝零 MAC、广播、组播（与既有实现一致）。"""
    value = str(raw or "").strip()
    if not value:
        return ""
    hexs = MAC_CLEAN_RE.sub("", value).upper()
    if len(hexs) != 12:
        return value
    if hexs in {"000000000000", "FFFFFFFFFFFF"}:
        return ""
    if int(hexs[0:2], 16) & 1:
        return ""
    return ":".join(hexs[i:i + 2] for i in range(0, 12, 2))


def mac_from_nic_list(raw: Any) -> str:
    """从青藤 networkCards（JSON 数组）里取第一块有效网卡 MAC。"""
    if not raw:
        return ""
    try:
        cards = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return ""
    if not isinstance(cards, list):
        return ""
    for card in cards:
        if not isinstance(card, dict):
            continue
        name = str(card.get("name") or "").strip().lower()
        mac = str(card.get("mac") or "").strip()
        if name == "lo" or not mac:
            continue
        cleaned = clean_mac(mac)
        if cleaned:
            return cleaned
    return ""


def os_legacy(raw: Any) -> str:
    """兼容口径：麒麟 / 统信 / Windows / Linux（与既有实现一致）。"""
    value = str(raw or "").strip()
    if not value:
        return ""
    low = value.lower()
    if low in OS_PLACEHOLDERS:
        return "其他"
    for key, label in OS_RULES_LEGACY:
        if key in low:
            return label
    if low in {"win", "win32", "win64"} or low.startswith("win "):
        return "Windows"
    return value


def os_family(raw: Any) -> str:
    """标准口径：银河麒麟 / 统信UOS / openEuler / CentOS / Ubuntu ..."""
    value = str(raw or "").strip()
    if not value:
        return "未采集"
    low = value.lower()
    if low in OS_PLACEHOLDERS:
        return "其他"
    for key, label in OS_FAMILY_RULES:
        if key in low:
            return label
    if low in {"win", "win32", "win64"} or low.startswith("win "):
        return "Windows"
    return value


def os_version(raw: Any) -> str:
    """从系统字符串里提取版本：优先 V 前缀，其次 x.y.z，再次 sp/juniper 特征。"""
    value = str(raw or "").strip()
    if not value:
        return ""
    low = value.lower()
    match = VERSION_V_RE.search(value)
    if match:
        return match.group(1)
    match = VERSION_NUM_RE.search(value)
    if match:
        return match.group(1)
    if "sp1" in low:
        return "SP1"
    if "juniper" in low:
        return "V10"
    return ""


def memory_gb(raw: Any) -> str:
    """内存 MB → GB，保留 1 位小数；空值返回空串。"""
    try:
        mb = int(float(str(raw).strip()))
    except (TypeError, ValueError):
        return ""
    if mb <= 0:
        return ""
    return f"{mb / 1024:.1f}"


def hostname_placeholder(hostname: Any, ip: Any = None) -> str:
    """主机名占位处理：localhost / # 开头 / 空 → 回退为 IP。"""
    name = str(hostname or "").strip()
    if not name or name.startswith("#") or "localhost" in name.lower():
        return str(ip or "").strip()
    return name


def enum_map(value: Any, mapping: dict[str, str] | None = None) -> str:
    """枚举映射：按字符串查表，查不到原样返回（保留 False/0 等假值）。"""
    if value is None:
        return ""
    text = str(value).strip()
    if not text:
        return ""
    mapping = mapping or {}
    return mapping.get(text) or mapping.get(text.lower()) or text


# ============ 规则注册表 ============

Rule = Callable[..., Any]

RULES: dict[str, Rule] = {
    # 兼容规则
    "ip_norm": clean_ip,
    "mac_norm": clean_mac,
    "os_legacy": os_legacy,
    # 标准规则
    "mac_from_nic_list": mac_from_nic_list,
    "os_family": os_family,
    "os_version": os_version,
    "memory_gb": memory_gb,
    # 枚举映射（带内置字典）
    "qt_status": lambda v: enum_map(v, QINGTENG_STATUS_MAP),
    "bool_status": lambda v: enum_map(v, BOOL_STATUS_MAP),
}

# 需要额外参数（如 IP 回退）的规则单独登记
CONTEXT_RULES: dict[str, Callable[..., Any]] = {
    "hostname_placeholder": hostname_placeholder,
}

ENUM_DICTS: dict[str, dict[str, str]] = {
    "ONLINE": ONLINE_MAP_COMMON,
    "QT_STATUS": QINGTENG_STATUS_MAP,
    "BOOL_STATUS": BOOL_STATUS_MAP,
}


def register_rule(name: str, func: Rule) -> None:
    """注册新清洗规则（新来源遇到新写法时调用一次即可）。"""
    RULES[name] = func


def register_enum(name: str, mapping: dict[str, str]) -> None:
    """注册枚举字典，规则里用 ``enum:<名字>`` 引用。"""
    ENUM_DICTS[name] = mapping


def apply_rule(value: Any, spec: str, context: dict | None = None) -> Any:
    """执行单条规则。``spec`` 支持 ``enum:XXX`` 与 ``rule_name`` 两种写法。"""
    spec = (spec or "").strip()
    if not spec:
        return value
    if spec.startswith("enum:"):
        return enum_map(value, ENUM_DICTS.get(spec.split(":", 1)[1].upper(), {}))
    func = RULES.get(spec) or CONTEXT_RULES.get(spec)
    if func is None:
        raise KeyError(f"未注册的清洗规则：{spec}")
    if spec in CONTEXT_RULES:
        return func(value, (context or {}).get("ip"))
    return func(value)


def apply_rules(value: Any, specs: list[str] | tuple[str, ...], context: dict | None = None) -> Any:
    """按顺序执行多条规则。"""
    result = value
    for spec in specs or ():
        result = apply_rule(result, spec, context)
    return result


def list_rules() -> list[str]:
    """返回全部可用规则名（含 enum: 前缀说明）。"""
    return sorted([*RULES, *CONTEXT_RULES, "enum:<字典名>"])
