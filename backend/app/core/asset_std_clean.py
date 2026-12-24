"""从原始来源表清洗写入四张公共表。

一行一个来源，不按 IP 合并。测绘 IP 只进 std_asset_surface。
"""
from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from sqlalchemy import insert
from sqlalchemy.orm import Session

from app.core.asset_cleaners import clean_ipv6, hostname_placeholder, os_family as raw_os_family
from app.core.timezone import beijing_now
from app.models.foeye3_host import Foeye3HostAsset
from app.models.foeye3_service import Foeye3ServiceAsset
from app.models.jiaotu_asset_item import JiaotuAssetItem
from app.models.jiaotu_host import JiaotuHostAsset
from app.models.qingteng_asset_item import QingtengAssetItem
from app.models.qingteng_component import QingtengComponentAsset
from app.models.qingteng_host import QingtengHostAsset
from app.models.std_asset import StdAssetComponent, StdAssetHost, StdAssetItem, StdAssetSurface
from app.models.tianqing_endpoint import TianqingEndpointAsset
from app.models.tianqing_software import TianqingSoftwareAsset

BATCH_SIZE = 1000
VERSION_PLACEHOLDERS = {
    "", "unknown", "未知", "n/a", "na", "none", "null", "-", "--", "/",
    "0", "0.0", "未采集", "其他", "other",
}
QT_COMPONENT_KIND = {
    "pkg": "package",
    "app": "app",
    "dbinfo": "database",
    "jar_pkg": "jar",
    "webframe": "web_framework",
}
JT_COMPONENT_KIND = {
    "install_package": "package",
    "database": "database",
    "web_server": "web_server",
    "web_frame": "web_framework",
}
JT_COMPONENT_MODULES = tuple(JT_COMPONENT_KIND)
QT_ITEM_KIND = {
    "account": "account",
    "accountgroup": "account_group",
    "webapp": "web_app",
    "website": "web_site",
}
JT_ITEM_KIND = {
    "account": "account",
    "process": "process",
    "port": "port",
    "network_connection": "network_connection",
    "start_service": "start_service",
}
JT_ITEM_MODULES = tuple(JT_ITEM_KIND)
OS_FAMILY_KNOWN = {
    "银河麒麟", "统信UOS", "openEuler", "CentOS", "Ubuntu", "Debian",
    "RedHat", "SUSE", "Windows", "macOS",
}
# 全零 / 广播 MAC 不代表真实网卡，清洗时视为无 MAC
INVALID_MACS = {"00:00:00:00:00:00", "ff:ff:ff:ff:ff:ff"}
# 系统族名称里含其他发行版子串、但并非该发行版的，按「未知」处理
OS_FAMILY_FALSE_MATCHES = ("tencentos",)
SP_VERSION_RE = re.compile(
    r"(?:^|[^\d])(?:[vV])?(\d+(?:\.\d+)*)\s*(?:\(?\s*[Ss][Pp]\s*(\d+)\s*\)?)?"
)
EPOCH_RE = re.compile(r"^\d+:(.+)$")
BEIJING = timezone(timedelta(hours=8))


def _text(value: Any, limit: int | None = None) -> str:
    text = "" if value is None else str(value).replace("\x00", "").strip()
    if limit is not None:
        return text[:limit]
    return text


def _int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _port(value: Any) -> int | None:
    port = _int(value)
    if port is None or port < 1 or port > 65535:
        return None
    return port


def name_norm(value: Any) -> str:
    return unicodedata.normalize("NFKC", _text(value)).lower()[:512]


def version_norm(value: Any) -> str:
    text = unicodedata.normalize("NFKC", _text(value)).lower()
    match = EPOCH_RE.match(text)
    if match:
        text = match.group(1)
    if text in VERSION_PLACEHOLDERS:
        return ""
    return text[:255]


def std_os_family(raw: Any) -> str:
    """公共层系统族：只落规范枚举标签，空值、占位值、无法识别一律落「未知」。"""
    low = _text(raw).lower()
    # 规则库按子串匹配，"TencentOS" 含 "centos" 会被误判为 CentOS，先排除
    if any(key in low for key in OS_FAMILY_FALSE_MATCHES):
        return "未知"
    family = raw_os_family(raw)
    if family in OS_FAMILY_KNOWN:
        return family
    return "未知"


def std_os_version(raw: Any) -> str:
    text = _text(raw)
    if not text:
        return ""
    match = SP_VERSION_RE.search(text)
    if not match:
        return ""
    version = match.group(1)
    parts = version.split(".")
    if len(parts) >= 3:
        version = ".".join(parts[:2])
    if match.group(2):
        return f"{version} SP{match.group(2)}"[:64]
    return version[:64]


def _mac_from_nics(cards: Any, display_ip: Any) -> str:
    """从青藤 network_cards 取主机 MAC：只取 ipv4 等于主机 display_ip 的那块网卡。

    主机身份 IP 用的是 display_ip，MAC 必须来自同一块网卡，IP 和 MAC 才对得上。
    对不上任何网卡时返回空串，不回退到其他网卡，不编造：
    - 原始数据第 0 块固定是 lo 回环网卡（MAC 全零），不能直接取第 0 块；
    - 列表里还混有 tunl0、kube-ipvs0、lo:0、bond0 之外的物理口等，取其他网卡
      会把别的网卡的 MAC 写到这台主机上。
    """
    if not isinstance(cards, list):
        return ""
    ip = _text(display_ip)
    if not ip:
        return ""
    for card in cards:
        if not isinstance(card, dict):
            continue
        mac = _text(card.get("mac"), 64)
        if _text(card.get("ipv4")) == ip and mac and mac not in INVALID_MACS:
            return mac
    return ""


def _ipv6_from_nics(cards: Any, display_ip: Any) -> str:
    """从青藤 network_cards 取主机 IPv6：只取 ipv4 等于主机 display_ip 的那块网卡。

    和 MAC 用同一块网卡，IPv4、IPv6、MAC 才对得上。对不上任何网卡时返回空串，
    不回退到其他网卡，不编造。
    """
    if not isinstance(cards, list):
        return ""
    ip = _text(display_ip)
    if not ip:
        return ""
    for card in cards:
        if not isinstance(card, dict):
            continue
        if _text(card.get("ipv4")) == ip:
            return clean_ipv6(card.get("ipv6"))
    return ""


def _qt_status(agent_status: Any) -> str:
    mapping = {0: "online", 1: "offline", 2: "disabled"}
    try:
        return mapping.get(int(agent_status), "unknown")
    except (TypeError, ValueError):
        return "unknown"


def _bool_status(value: Any) -> str:
    if value is True:
        return "online"
    if value is False:
        return "offline"
    return "unknown"


def _fy_state(value: Any) -> str:
    if value == 1:
        return "online"
    if value == 0:
        return "offline"
    return "unknown"


def _jiaotu_memory_mb(value: Any) -> int | None:
    raw = _int(value)
    if raw is None or raw <= 0:
        return None
    return raw // 1024


def _installed_at(value: Any) -> str:
    text = _text(value, 32)
    if not text:
        return ""
    if text.isdigit():
        try:
            ts = int(text)
            if ts > 10_000_000_000:
                ts = ts / 1000
            return datetime.fromtimestamp(ts, BEIJING).strftime("%Y-%m-%d %H:%M:%S")
        except (OverflowError, OSError, ValueError):
            return text
    return text.replace("T", " ")[:19]


def _payload(value: Any) -> dict:
    return dict(value) if isinstance(value, dict) else {}


def map_qingteng_host(row: QingtengHostAsset) -> dict:
    ip = _text(row.display_ip, 64)
    extra = {
        "internal_ip": _text(row.internal_ip),
        "manufacturer": _text(row.manufacturer),
        "product_name": _text(row.product_name),
        "serial_number": _text(row.serial_number),
        "os_type": _text(row.os_type),
    }
    extra.update(_payload(row.extra))
    return {
        "source_code": "QT",
        "source_id": _text(row.source_id, 160),
        "device_id": int(row.qingteng_device_id or 0),
        "device_name": _text(row.qingteng_device_name, 255),
        "host_key": _text(row.agent_id, 128),
        "asset_name": hostname_placeholder(row.hostname, ip)[:512],
        "ip": ip,
        "ipv6": _ipv6_from_nics(row.network_cards, row.display_ip),
        "ip_external": _text(row.external_ip, 64),
        "mac": _mac_from_nics(row.network_cards, row.display_ip),
        "os_family": std_os_family(row.platform),
        "os_version": std_os_version(row.platform),
        "os_raw": _text(row.platform),
        "biz_group": _text(row.biz_group, 255),
        "owner": _text(row.charge_name, 128),
        "status": _qt_status(row.agent_status),
        "asset_type": "server",
        "cpu_core": row.cpu_core,
        "cpu_model": _text(row.cpu_brand, 255),
        "memory_mb": row.memory_size,
        "agent_version": _text(row.agent_version, 64),
        "extra": extra,
        "batch_id": row.batch_id,
        "updated_at": beijing_now(),
    }


def map_jiaotu_host(row: JiaotuHostAsset) -> dict:
    ip = _text(row.intranet_ip, 64)
    extra = {
        "manufacturer": _text(row.manufacturer),
        "serial": _text(row.serial),
        "os_type": _text(row.os_type),
        "adv_version": _text(row.adv_version),
    }
    extra.update(_payload(row.extra))
    ipv6 = clean_ipv6(extra.pop("ipv6", ""))
    os_raw = _text(row.os_name)
    return {
        "source_code": "JT",
        "source_id": _text(row.source_id, 160),
        "device_id": int(row.jiaotu_device_id or 0),
        "device_name": _text(row.jiaotu_device_name, 255),
        "host_key": _text(row.machine_uuid, 128),
        "asset_name": hostname_placeholder(row.machine_name, ip)[:512],
        "ip": ip,
        "ipv6": ipv6,
        "ip_external": _text(row.extranet_ip, 64),
        "mac": _text(row.mac, 64),
        "os_family": std_os_family(os_raw),
        "os_version": std_os_version(os_raw),
        "os_raw": os_raw,
        "biz_group": "",
        "owner": "",
        "status": _bool_status(row.online_status),
        "asset_type": "server",
        "cpu_core": None,
        "cpu_model": _text(row.cpu, 255),
        "memory_mb": _jiaotu_memory_mb(row.memory_size),
        "agent_version": _text(row.agent_version, 64),
        "extra": extra,
        "batch_id": row.batch_id,
        "updated_at": beijing_now(),
    }


def map_tianqing_host(row: TianqingEndpointAsset) -> dict:
    ip = _text(row.ip, 64)
    os_raw = _text(row.os_name)
    extra = {
        "login_account": _text(row.login_account),
        "group_name": _text(row.group_name),
        "computer_working_group": _text(row.computer_working_group),
        "report_ip": _text(row.report_ip),
        "os_type": _text(row.os_type),
        "os_version_raw": _text(row.os_version),
    }
    extra.update(_payload(row.extra))
    # 天擎 os_name 是「银河麒麟桌面操作系统v10 (sp1)」这类完整发行版名，能稳定提取
    # 「10 SP1」；os_version 列混有 V10SP1-2303、22H2（发行版号）等写法，仅作回退
    version = std_os_version(os_raw) or std_os_version(row.os_version)
    return {
        "source_code": "TQ",
        "source_id": _text(row.source_id, 160),
        "device_id": int(row.tianqing_device_id or 0),
        "device_name": _text(row.tianqing_device_name, 255),
        "host_key": _text(row.client_id, 128),
        "asset_name": hostname_placeholder(row.computer_name, ip)[:512],
        "ip": ip,
        "ipv6": clean_ipv6(getattr(row, "report_ipv6", "")),
        "ip_external": "",
        "mac": _text(row.mac, 64),
        "os_family": std_os_family(os_raw),
        "os_version": version,
        "os_raw": os_raw,
        "biz_group": "",
        "owner": "",
        "status": _bool_status(row.online_status),
        "asset_type": "terminal",
        "cpu_core": None,
        "cpu_model": "",
        "memory_mb": None,
        "agent_version": _text(row.main_program_version, 64),
        "extra": extra,
        "batch_id": row.batch_id,
        "updated_at": beijing_now(),
    }


def map_qingteng_component(row: QingtengComponentAsset) -> dict | None:
    name = _text(row.name, 512)
    if not name:
        return None
    # 规范 1.3(3)：主机上下文字段（含 bizGroup）已提为独立列，不重复进 extra
    extra = _payload(row.extra)
    extra["source_type"] = _text(row.source_type)
    extra["os_type"] = _text(row.os_type)
    return {
        "source_code": "QT",
        "source_id": _text(row.source_id, 160),
        "device_id": int(row.qingteng_device_id or 0),
        "device_name": _text(row.qingteng_device_name, 255),
        "host_key": _text(row.agent_id, 128),
        "host_ip": _text(row.display_ip, 64),
        "hostname": _text(row.hostname, 255),
        "component_kind": QT_COMPONENT_KIND.get(_text(row.source_type), _text(row.source_type, 32) or "package"),
        "name": name,
        "name_norm": name_norm(name),
        "version": _text(row.version, 255),
        "version_norm": version_norm(row.version),
        "component_type": _text(row.component_type, 64),
        "vendor": _text(row.publisher, 255),
        "install_path": _text(row.path, 1024),
        "port": _port(row.port),
        "install_user": _text(row.uname, 128),
        "installed_at": _installed_at(row.install_time),
        "extra": extra,
        "batch_id": row.batch_id,
        "updated_at": beijing_now(),
    }


def map_jiaotu_component(row: JiaotuAssetItem) -> dict | None:
    kind = JT_COMPONENT_KIND.get(_text(row.module))
    name = _text(row.name, 512)
    if not kind or not name:
        return None
    extra = _payload(row.payload)
    extra["module"] = _text(row.module)
    extra["os_type"] = _text(row.os_type)
    path = _text(row.path, 1024)
    if _text(row.module) == "database":
        bind_ip = _text(extra.get("bindIp"))
        if path and bind_ip and path == bind_ip:
            path = ""
        if path.count(".") == 3 and path.replace(".", "").isdigit():
            extra.setdefault("bindIp", path)
            path = ""
    return {
        "source_code": "JT",
        "source_id": _text(row.source_id, 160),
        "device_id": int(row.jiaotu_device_id or 0),
        "device_name": _text(row.jiaotu_device_name, 255),
        "host_key": _text(row.machine_uuid, 128),
        "host_ip": _text(row.intranet_ip, 64),
        "hostname": _text(row.machine_name, 255),
        "component_kind": kind,
        "name": name,
        "name_norm": name_norm(name),
        "version": _text(row.version, 255),
        "version_norm": version_norm(row.version),
        # 规范 1.2.3：component_type 仅青藤取 type/protoType，椒图落空，
        # webServerType / installPackageType 仍保留在 extra
        "component_type": "",
        "vendor": _text(row.publisher, 255),
        "install_path": path,
        "port": _port(row.port),
        "install_user": _text(row.start_user, 128),
        "installed_at": _installed_at(row.install_time),
        "extra": extra,
        "batch_id": row.batch_id,
        "updated_at": beijing_now(),
    }


def map_tianqing_component(row: TianqingSoftwareAsset) -> dict | None:
    name = _text(row.soft_name, 512)
    if not name:
        return None
    extra = _payload(row.extra)
    extra.update({
        "soft_id": _text(row.soft_id),
        "install_source": _text(row.install_source),
        "license": _text(row.license),
        "newest_ver": _text(row.newest_ver),
        "size": _text(row.size),
        "is_update": row.is_update,
        "group_name": _text(row.group_name),
        "os_type": _text(row.os_type),
    })
    return {
        "source_code": "TQ",
        "source_id": _text(row.source_id, 160),
        "device_id": int(row.tianqing_device_id or 0),
        "device_name": _text(row.tianqing_device_name, 255),
        "host_key": _text(row.client_id, 128),
        "host_ip": _text(row.ip, 64),
        "hostname": _text(row.computer_name, 255),
        "component_kind": "software",
        "name": name,
        "name_norm": name_norm(name),
        "version": _text(row.version, 255),
        "version_norm": version_norm(row.version),
        "component_type": "",
        "vendor": _text(row.corp, 255),
        "install_path": "",
        "port": None,
        "install_user": "",
        "installed_at": _installed_at(row.install_time),
        "extra": extra,
        "batch_id": row.batch_id,
        "updated_at": beijing_now(),
    }


def map_qingteng_item(row: QingtengAssetItem) -> dict | None:
    kind = QT_ITEM_KIND.get(_text(row.module))
    payload = _payload(row.payload)
    name = _text(row.name, 512)
    if kind == "web_site" and not name:
        proto = _text(payload.get("proto") or "http")
        port = _port(row.port)
        name = f"{proto}:{port}" if port else proto
    if not kind or not name:
        return None
    path = _text(row.path, 1024)
    if kind == "web_app" and not path:
        path = _text(payload.get("rootPath") or payload.get("webRoot"), 1024)
    if kind == "web_site" and not path:
        path = _text(payload.get("path") or payload.get("rootPath"), 1024)
    protocol = ""
    if kind == "web_site":
        protocol = _text(payload.get("proto"), 32).lower()
        if not protocol and ":" in name:
            protocol = name.split(":", 1)[0].lower()
    status = ""
    if kind == "web_site":
        status = _text(row.status, 128)
    payload = dict(payload)
    payload["module"] = _text(row.module)
    if kind == "account":
        payload["status_raw"] = _text(row.status)
    return {
        "source_code": "QT",
        "source_id": _text(row.source_id, 160),
        "device_id": int(row.qingteng_device_id or 0),
        "device_name": _text(row.qingteng_device_name, 255),
        "host_key": _text(row.agent_id, 128),
        "host_ip": _text(row.display_ip, 64),
        "hostname": _text(row.hostname, 255),
        "item_kind": kind,
        "name": name,
        "name_norm": name_norm(name),
        "version": _text(row.version, 255),
        "version_norm": version_norm(row.version),
        "port": _port(row.port),
        "protocol": protocol,
        "path": path,
        "vendor": "",
        "run_user": "",
        "status": status,
        "installed_at": "",
        "payload": payload,
        "batch_id": row.batch_id,
        "updated_at": beijing_now(),
    }


def _jiaotu_account_status(row: JiaotuAssetItem, payload: dict) -> str:
    current = _text(row.status, 128)
    if current in {"管理员", "普通用户"}:
        return current
    raw = payload.get("isAdmin", current)
    text = _text(raw).lower()
    if text in {"1", "true", "yes", "管理员"}:
        return "管理员"
    if text:
        return "普通用户"
    return current


def map_jiaotu_item(row: JiaotuAssetItem) -> dict | None:
    kind = JT_ITEM_KIND.get(_text(row.module))
    payload = _payload(row.payload)
    name = _text(row.name, 512)
    path = _text(row.path, 1024)
    if kind == "network_connection" and not path:
        src = f"{_text(payload.get('ip'))}:{_text(payload.get('port') or row.port)}"
        dst = f"{_text(payload.get('dstIp'))}:{_text(payload.get('dstPort'))}"
        path = f"{src}->{dst}"[:1024]
    if kind in {"port", "network_connection"} and not name:
        name = _text(payload.get("processName"), 512) or _text(row.port)
    if not kind or not name:
        return None
    status = _text(row.status, 128)
    if kind == "account":
        status = _jiaotu_account_status(row, payload)
    payload = dict(payload)
    payload["module"] = _text(row.module)
    return {
        "source_code": "JT",
        "source_id": _text(row.source_id, 160),
        "device_id": int(row.jiaotu_device_id or 0),
        "device_name": _text(row.jiaotu_device_name, 255),
        "host_key": _text(row.machine_uuid, 128),
        "host_ip": _text(row.intranet_ip, 64),
        "hostname": _text(row.machine_name, 255),
        "item_kind": kind,
        "name": name,
        "name_norm": name_norm(name),
        "version": _text(row.version, 255),
        "version_norm": version_norm(row.version),
        "port": _port(row.port),
        "protocol": _text(row.protocol, 32).lower(),
        "path": path,
        "vendor": _text(row.publisher, 255),
        "run_user": _text(row.start_user, 128),
        "status": status,
        "installed_at": _installed_at(row.install_time),
        "payload": payload,
        "batch_id": row.batch_id,
        "updated_at": beijing_now(),
    }


def map_foeye_host(row: Foeye3HostAsset) -> dict | None:
    """测绘 IP 行；IP 为空无法定位资产，返回 None 由调用方计入 skipped。"""
    ip = _text(row.ip, 64)
    if not ip:
        return None
    extra = _payload(row.extra)
    ipv6 = clean_ipv6(extra.pop("ipv6", "") or getattr(row, "ipv6", ""))
    mac = _text(row.mac, 64)
    extra.update({
        "mac": mac,
        "city": _text(row.city),
        "province": _text(row.province),
        "port_size": row.port_size,
        "website_title": _text(row.website_title),
    })
    return {
        "source_code": "FY",
        "source_id": _text(row.source_id, 200),
        "device_id": int(row.foeye3_device_id or 0),
        "device_name": _text(row.foeye3_device_name, 255),
        "surface_kind": "ip",
        "ip": ip,
        "ipv6": ipv6,
        "mac": mac,
        "port": None,
        "protocol": "",
        "domain": "",
        "hostname": _text(row.hostname, 255),
        "title": _text(row.website_title)[:1024],
        "server": "",
        "product": None,
        "asset_name": _text(row.name, 255),
        "company": _text(row.company, 255),
        "business_app": _text(row.business_app, 255),
        "owner": _text(row.username, 128),
        "computer_room": _text(row.computer_room, 255),
        "state": _fy_state(row.state),
        "asset_level": _text(row.asset_level, 128),
        "is_honeypot": row.is_honeypot,
        "is_fraud": row.is_fraud,
        "is_xc": row.is_xc,
        "discover_way": _text(row.add_way, 64),
        "last_seen_at": "",
        "extra": extra,
        "batch_id": row.batch_id,
        "updated_at": beijing_now(),
    }


def map_foeye_service(row: Foeye3ServiceAsset, ip_state: dict[tuple[int, str], str]) -> dict | None:
    ip = _text(row.ip, 64)
    if not ip:
        return None
    extra = _payload(row.extra)
    ipv6 = clean_ipv6(extra.pop("ipv6", "") or getattr(row, "ipv6", ""))
    extra.update({
        "subdomain": _text(row.subdomain),
        "banner": _text(row.banner)[:4096],
        "jump_link": _text(row.jump_link),
    })
    state = ip_state.get((int(row.foeye3_device_id or 0), ip), "unknown")
    return {
        "source_code": "FY",
        "source_id": _text(row.source_id, 200),
        "device_id": int(row.foeye3_device_id or 0),
        "device_name": _text(row.foeye3_device_name, 255),
        "surface_kind": "service",
        "ip": ip,
        "ipv6": ipv6,
        "mac": "",
        "port": _port(row.port),
        "protocol": _text(row.protocol, 64).lower(),
        "domain": _text(row.domain, 255).lower(),
        "hostname": _text(row.host, 255),
        "title": _text(row.title)[:1024],
        "server": _text(row.server)[:4096],
        "product": row.product,
        "asset_name": "",
        "company": "",
        "business_app": "",
        "owner": "",
        "computer_room": "",
        "state": state,
        "asset_level": "",
        "is_honeypot": row.is_honeypot,
        "is_fraud": row.is_fraud,
        "is_xc": row.is_xc,
        "discover_way": "",
        "last_seen_at": _installed_at(row.lastchecktime),
        "extra": extra,
        "batch_id": row.batch_id,
        "updated_at": beijing_now(),
    }


HOST_UPDATE = [
    "device_id", "device_name", "host_key", "asset_name", "ip", "ipv6", "ip_external", "mac",
    "os_family", "os_version", "os_raw", "biz_group", "owner", "status", "asset_type",
    "cpu_core", "cpu_model", "memory_mb", "agent_version", "extra", "batch_id", "updated_at",
]
COMPONENT_UPDATE = [
    "device_id", "device_name", "host_key", "host_ip", "hostname", "component_kind",
    "name", "name_norm", "version", "version_norm", "component_type", "vendor",
    "install_path", "port", "install_user", "installed_at", "extra", "batch_id", "updated_at",
]
ITEM_UPDATE = [
    "device_id", "device_name", "host_key", "host_ip", "hostname", "item_kind",
    "name", "name_norm", "version", "version_norm", "port", "protocol", "path",
    "vendor", "run_user", "status", "installed_at", "payload", "batch_id", "updated_at",
]
SURFACE_UPDATE = [
    "device_id", "device_name", "surface_kind", "ip", "ipv6", "mac", "port", "protocol", "domain",
    "hostname", "title", "server", "product", "asset_name", "company", "business_app",
    "owner", "computer_room", "state", "asset_level", "is_honeypot", "is_fraud",
    "is_xc", "discover_way", "last_seen_at", "extra", "batch_id", "updated_at",
]


# ---------------------------------------------------------------------------
# 全量清洗：原始表 → 四张公共表
# ---------------------------------------------------------------------------

# 公共表名 → 模型
STD_MODELS: dict = {
    "host": StdAssetHost,
    "component": StdAssetComponent,
    "item": StdAssetItem,
    "surface": StdAssetSurface,
}
# 清洗顺序
STD_TABLE_ORDER = ("host", "component", "item", "surface")
STD_TABLE_LABELS = {"host": "主机表", "component": "组件表", "item": "明细表", "surface": "测绘表"}

# 公共表名 → [(原始模型, 附加过滤, 映射函数)]。
# 椒图一张原始表拆成组件类、明细类两路，分别进组件表、明细表。
CLEAN_SPECS: dict = {
    "host": [
        (QingtengHostAsset, None, map_qingteng_host),
        (JiaotuHostAsset, None, map_jiaotu_host),
        (TianqingEndpointAsset, None, map_tianqing_host),
    ],
    "component": [
        (QingtengComponentAsset, None, map_qingteng_component),
        (JiaotuAssetItem, JiaotuAssetItem.module.in_(JT_COMPONENT_MODULES), map_jiaotu_component),
        (TianqingSoftwareAsset, None, map_tianqing_component),
    ],
    "item": [
        (QingtengAssetItem, None, map_qingteng_item),
        (JiaotuAssetItem, JiaotuAssetItem.module.in_(JT_ITEM_MODULES), map_jiaotu_item),
    ],
    # 测绘端口的行状态继承同 IP 的 IP 行，映射函数在清洗时按 ip_state 现场构造
    "surface": [(Foeye3HostAsset, None, map_foeye_host)],
}


class StdCleanError(Exception):
    """某张公共表清洗失败。

    ``table`` 是失败的公共表，``reason`` 是失败原因，``completed`` 是失败前
    已经洗完的表及其行数。
    """

    def __init__(self, table: str, reason: str, completed: dict):
        super().__init__(f"{STD_TABLE_LABELS[table]}清洗失败: {reason}")
        self.table = table
        self.reason = reason
        self.completed = completed


def _insert_batch(db: Session, model, rows: list[dict]) -> int:
    """批量插入一批行；不提交，由整张表的清洗统一提交。"""
    if not rows:
        return 0
    db.execute(insert(model), rows)
    return len(rows)


def _iter_model(db: Session, model, extra_filter=None) -> Iterable:
    """按主键分批读原始表，只读不写。"""
    last_id = 0
    while True:
        query = db.query(model).filter(model.id > last_id)
        if extra_filter is not None:
            query = query.filter(extra_filter)
        rows = query.order_by(model.id).limit(BATCH_SIZE).all()
        if not rows:
            break
        for row in rows:
            yield row
        last_id = rows[-1].id


def _surface_mappers() -> list[tuple[type, object | None, Any]]:
    """测绘表的两路映射：先写 IP 行并记下 (设备, IP) → 状态，端口行据此继承状态。"""
    ip_state: dict[tuple[int, str], str] = {}
    ip_ipv6: dict[tuple[int, str], str] = {}
    ip_mac: dict[tuple[int, str], str] = {}

    def map_host(row: Foeye3HostAsset) -> dict | None:
        mapped = map_foeye_host(row)
        if mapped is not None:
            key = (mapped["device_id"], mapped["ip"])
            ip_state[key] = mapped["state"]
            ip_ipv6[key] = mapped.get("ipv6") or ""
            ip_mac[key] = mapped.get("mac") or ""
        return mapped

    # IP 行写完后再取端口行，此时 ip_state / ip_ipv6 / ip_mac 已齐全
    def map_service(row: Foeye3ServiceAsset) -> dict | None:
        mapped = map_foeye_service(row, ip_state)
        if mapped is not None:
            key = (mapped["device_id"], mapped["ip"])
            if not mapped.get("ipv6"):
                mapped["ipv6"] = ip_ipv6.get(key, "")
            if not mapped.get("mac"):
                mapped["mac"] = ip_mac.get(key, "")
        return mapped

    return [
        (Foeye3HostAsset, None, map_host),
        (Foeye3ServiceAsset, None, map_service),
    ]


def _clean_table(db: Session, name: str) -> dict:
    """清洗一张公共表。

    清空和写入在同一个事务里：整张表写完才提交；中途出错由调用方回滚，
    这张表保持清洗前的完整内容，不会留下半张表。
    """
    model = STD_MODELS[name]
    spec = CLEAN_SPECS[name]
    if name == "surface":
        spec = _surface_mappers()
    table_stats = {"written": 0, "skipped": 0}
    db.query(model).delete(synchronize_session=False)
    buf: list[dict] = []
    for raw_model, condition, mapper in spec:
        for row in _iter_model(db, raw_model, condition):
            mapped = mapper(row)
            # 名称为空、测绘 IP 为空等无法定位的行跳过，计入 skipped
            if mapped is None:
                table_stats["skipped"] += 1
                continue
            buf.append(mapped)
            if len(buf) >= BATCH_SIZE:
                table_stats["written"] += _insert_batch(db, model, buf)
                buf = []
    table_stats["written"] += _insert_batch(db, model, buf)
    db.commit()
    return table_stats


def clean_std_assets(
    db: Session,
    *,
    tables: list[str] | tuple[str, ...] | None = None,
    on_table_start=None,
) -> dict:
    """从当前原始表全量重建公共表。

    - 只读原始表，不调平台 API，不改原始表；
    - ``tables`` 指定要洗的公共表（host / component / item / surface），
      不传表示四张表全洗；始终按固定顺序逐张清洗；
    - 逐张表重洗：每张表清空后分批写入，整张表成功才提交；
    - 任何一张表失败即停止，抛出 ``StdCleanError``，已完成表的结果随异常带出；
      指定的表都成功才算完成。

    ``on_table_start(name)`` 在开始清洗某张表前调用，供后台任务更新进度。
    """
    unknown = [name for name in (tables or STD_TABLE_ORDER) if name not in STD_MODELS]
    if unknown:
        raise ValueError(f"未知的公共表: {unknown}")
    selected = [name for name in STD_TABLE_ORDER if name in set(tables or STD_TABLE_ORDER)]
    completed: dict = {}
    for name in selected:
        if on_table_start is not None:
            on_table_start(name)
        try:
            completed[name] = _clean_table(db, name)
        except Exception as exc:
            db.rollback()
            raise StdCleanError(name, f"{type(exc).__name__}: {exc}", completed) from exc
    return {
        "tables": completed,
        "skipped": sum(table["skipped"] for table in completed.values()),
    }


