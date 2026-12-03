"""各发现来源 → :class:`SourceRecord` 适配与迭代。"""
from __future__ import annotations

import ipaddress
import json
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Iterator

from sqlalchemy.orm import Session

from app.core.govcloud_schema import excel_attr
from app.core.unified_asset.constants import SOURCE_ITER_ORDER
from app.models.govcloud_asset import (
    GovCloudBareMetal,
    GovCloudCloudHost,
    GovCloudElasticIP,
    GovCloudNetwork,
)
from app.models.jiaotu_host import JiaotuHostAsset
from app.models.qingteng_host import QingtengHostAsset
from app.models.tianqing_endpoint import TianqingEndpointAsset

_MAC_RE = re.compile(
    r"(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}|(?:[0-9A-Fa-f]{4}\.){2}[0-9A-Fa-f]{4}"
)


@dataclass
class SourceRecord:
    source_type: str
    source_id: str
    device_id: int
    device_name: str
    source_key: str
    asset_kind: str
    name: str
    ips: list[str] = field(default_factory=list)
    mac: str = ""
    os_type: str = ""
    os_name: str = ""
    os_version: str = ""
    arch: str = ""
    status: str = "unknown"
    last_online_time: str = ""
    department: str = ""
    owner: str = ""
    business_group: str = ""
    location: str = ""
    agent_version: str = ""
    raw: dict = field(default_factory=dict)


def is_usable_host_ip(value: str) -> bool:
    """主机类匹配用：排除回环/组播/广播/0.0.0.0。"""
    if not value or "/" in value:
        return False
    try:
        addr = ipaddress.ip_address(value)
    except ValueError:
        return False
    if addr.is_loopback or addr.is_multicast or addr.is_link_local or addr.is_reserved:
        return False
    if str(addr) in ("0.0.0.0", "255.255.255.255"):
        return False
    return True


def normalize_cidr(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).strip()
    if not text:
        return ""
    try:
        return str(ipaddress.ip_network(text, strict=False))
    except ValueError:
        return ""


def normalize_ip(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).strip()
    if not text:
        return ""
    if "/" in text and not text.startswith("/"):
        text = text.split("/", 1)[0]
    if text.startswith("[") and "]" in text:
        inner = text[1 : text.index("]")]
        if ":" in inner:
            try:
                return str(ipaddress.ip_address(inner))
            except ValueError:
                return ""
    if text.count(":") == 1 and text.replace(":", "").replace(".", "").isdigit():
        text = text.split(":", 1)[0]
    try:
        ip = str(ipaddress.ip_address(text))
    except ValueError:
        return ""
    return ip if is_usable_host_ip(ip) else ""


def normalize_hostname(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).strip().lower()
    text = text.rstrip(".")
    if not text:
        return ""
    short = text.split(".", 1)[0] if "." in text else text
    return short or text


_UNUSABLE_MACS = frozenset(
    {
        "00:00:00:00:00:00",
        "FF:FF:FF:FF:FF:FF",
        "EE:EE:EE:EE:EE:EE",
    }
)


def normalize_mac(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).strip().upper()
    if not text:
        return ""
    m = _MAC_RE.search(text.replace("-", ":"))
    if not m:
        return ""
    raw = m.group(0).upper().replace("-", ":").replace(".", "")
    if "." in m.group(0):
        parts = m.group(0).upper().split(".")
        if len(parts) == 3:
            hexs = "".join(parts)
            raw = ":".join(hexs[i : i + 2] for i in range(0, 12, 2))
    if raw in _UNUSABLE_MACS or raw.startswith("01:00:5E"):
        return ""
    return raw


def _coerce_list(value: Any) -> list:
    if isinstance(value, list):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return []
        return parsed if isinstance(parsed, list) else []
    return []


def extract_mac_from_raw(raw: dict, source_type: str) -> str:
    if source_type in ("tianqing_endpoint", "jiaotu_host"):
        return normalize_mac(raw.get("mac"))
    if source_type == "qingteng_host":
        for card in _coerce_list(raw.get("network_cards")):
            if not isinstance(card, dict):
                continue
            mac = normalize_mac(card.get("mac"))
            if mac:
                return mac
    return ""


def _dedupe_ips(*values: Any) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for val in values:
        if isinstance(val, list):
            for item in val:
                ip = normalize_ip(item)
                if ip and ip not in seen:
                    seen.add(ip)
                    out.append(ip)
            continue
        s = unicodedata.normalize("NFKC", str(val or "")).strip()
        if "/" in s:
            ip = normalize_cidr(s)
        else:
            ip = normalize_ip(s)
        if ip and ip not in seen:
            seen.add(ip)
            out.append(ip)
    return out


def extract_ips_from_raw(raw: dict, source_type: str) -> list[str]:
    if source_type == "cloud_host":
        return _dedupe_ips(raw.get("ip_address"), raw.get("floatip_address"))
    if source_type == "bare_metal":
        return _dedupe_ips(raw.get("ip_address"), raw.get("floatip_address"))
    if source_type == "e_government_network":
        ips = _dedupe_ips(raw.get("ip_address"))
        cidr = normalize_cidr(raw.get("cidr"))
        if cidr and cidr not in ips:
            ips.append(cidr)
        return ips
    if source_type == "elastic_ip":
        return _dedupe_ips(raw.get("ip_address"), raw.get("floatip_address"))
    if source_type == "qingteng_host":
        return _dedupe_ips(
            raw.get("connection_ip"),
            raw.get("display_ip"),
            raw.get("internal_ip"),
            raw.get("external_ip"),
            raw.get("proxy_ip"),
        )
    if source_type == "tianqing_endpoint":
        return _dedupe_ips(raw.get("ip"), raw.get("report_ip"))
    if source_type == "jiaotu_host":
        return _dedupe_ips(raw.get("intranet_ip"), raw.get("extranet_ip"))
    return []


def _pick_department(raw: dict) -> str:
    for key in ("user_department", "applicant_department"):
        val = str(raw.get(key) or "").strip()
        if val:
            return val
    return ""


def _pick_name(*parts: Any) -> str:
    for p in parts:
        text = str(p or "").strip()
        if text:
            return text
    return ""


def _gov_row_to_dict(model, row) -> dict:
    data = {"source_id": row.source_id}
    for fname in getattr(model, "excel_fields", ()) or ():
        attr = excel_attr(fname)
        data[fname if fname != "_id" else "cmdb_id"] = getattr(row, attr, "") or ""
    extra = dict(row.extra_excel or {})
    data.update(extra)
    return data


def _from_govcloud(
    source_type: str,
    asset_kind: str,
    row,
    raw: dict,
) -> SourceRecord:
    if source_type in ("cloud_host", "bare_metal"):
        name = _pick_name(raw.get("instance_name"), raw.get("inst_name"))
    elif source_type == "e_government_network":
        name = _pick_name(raw.get("instance_name"), raw.get("inst_name"), raw.get("name"))
    else:
        name = _pick_name(raw.get("instance_name"), raw.get("inst_name"))
    ips = extract_ips_from_raw(raw, source_type)
    return SourceRecord(
        source_type=source_type,
        source_id=row.source_id,
        device_id=0,
        device_name="",
        source_key=row.source_id,
        asset_kind=asset_kind,
        name=name,
        ips=ips,
        mac="",
        os_name=str(raw.get("operating_system") or "").strip(),
        status="unknown",
        department=_pick_department(raw),
        raw=raw,
    )


def _from_qingteng(row: QingtengHostAsset) -> SourceRecord:
    raw = row.to_dict()
    label = (row.agent_status_label or "").strip()
    if "在线" in label:
        status = "online"
    elif "离线" in label or "停用" in label:
        status = "offline"
    else:
        status = "unknown"
    ips = extract_ips_from_raw(raw, "qingteng_host")
    return SourceRecord(
        source_type="qingteng_host",
        source_id=row.source_id,
        device_id=int(row.qingteng_device_id or 0),
        device_name=row.qingteng_device_name or "",
        source_key=row.agent_id or "",
        asset_kind="host",
        name=(row.hostname or "").strip(),
        ips=ips,
        mac=extract_mac_from_raw({"network_cards": row.network_cards}, "qingteng_host"),
        os_type=(row.os_type or "").strip(),
        os_name=(row.platform or "").strip(),
        status=status,
        last_online_time=row.last_online_time or "",
        owner=(row.charge_name or "").strip(),
        business_group=(row.biz_group or "").strip(),
        location=(row.host_location or "").strip(),
        agent_version=row.agent_version or "",
        raw=raw,
    )


def _from_tianqing(row: TianqingEndpointAsset) -> SourceRecord:
    raw = row.to_dict()
    if row.online_status is True:
        status = "online"
    elif row.online_status is False:
        status = "offline"
    else:
        status = "unknown"
    ips = extract_ips_from_raw(raw, "tianqing_endpoint")
    return SourceRecord(
        source_type="tianqing_endpoint",
        source_id=row.source_id,
        device_id=int(row.tianqing_device_id or 0),
        device_name=row.tianqing_device_name or "",
        source_key=row.client_id or "",
        asset_kind="terminal",
        name=(row.computer_name or "").strip(),
        ips=ips,
        mac=extract_mac_from_raw(raw, "tianqing_endpoint"),
        os_type=(row.os_type or "").strip(),
        os_name=(row.os_name or "").strip(),
        os_version=(row.os_version or "").strip(),
        arch=(row.arch or "").strip(),
        status=status,
        last_online_time=row.last_online_time or "",
        business_group=(row.group_name or "").strip(),
        agent_version=row.main_program_version or "",
        raw=raw,
    )


def _from_jiaotu(row: JiaotuHostAsset) -> SourceRecord:
    raw = row.to_dict()
    if row.online_status is True:
        status = "online"
    elif row.online_status is False:
        status = "offline"
    else:
        status = "unknown"
    ips = extract_ips_from_raw(raw, "jiaotu_host")
    return SourceRecord(
        source_type="jiaotu_host",
        source_id=row.source_id,
        device_id=int(row.jiaotu_device_id or 0),
        device_name=row.jiaotu_device_name or "",
        source_key=row.machine_uuid or "",
        asset_kind="host",
        name=(row.machine_name or "").strip(),
        ips=ips,
        mac=extract_mac_from_raw(raw, "jiaotu_host"),
        os_type=(row.os_type or "").strip(),
        os_name=(row.os_name or "").strip(),
        status=status,
        agent_version=row.agent_version or "",
        raw=raw,
    )


def _iter_model(
    db: Session,
    model,
    *,
    source_type: str,
    asset_kind: str,
    device_id: int | None,
    device_col: str | None,
    batch_size: int,
) -> Iterator[SourceRecord]:
    q = db.query(model).yield_per(batch_size)
    if device_id is not None and device_col:
        q = q.filter(getattr(model, device_col) == device_id)
    for row in q:
        if source_type in ("cloud_host", "bare_metal", "e_government_network", "elastic_ip"):
            raw = _gov_row_to_dict(model, row)
            yield _from_govcloud(source_type, asset_kind, row, raw)
        elif source_type == "qingteng_host":
            yield _from_qingteng(row)
        elif source_type == "tianqing_endpoint":
            yield _from_tianqing(row)
        elif source_type == "jiaotu_host":
            yield _from_jiaotu(row)


_SOURCE_MODELS: dict[str, tuple[type, str, str | None]] = {
    "cloud_host": (GovCloudCloudHost, "host", None),
    "bare_metal": (GovCloudBareMetal, "host", None),
    "e_government_network": (GovCloudNetwork, "network", None),
    "elastic_ip": (GovCloudElasticIP, "elastic_ip", None),
    "qingteng_host": (QingtengHostAsset, "host", "qingteng_device_id"),
    "tianqing_endpoint": (TianqingEndpointAsset, "terminal", "tianqing_device_id"),
    "jiaotu_host": (JiaotuHostAsset, "host", "jiaotu_device_id"),
}


def iter_source_records(
    db: Session,
    *,
    source_types: list[str] | None = None,
    device_ids: list[int] | None = None,
    batch_size: int = 1000,
) -> Iterator[SourceRecord]:
    """按来源类型迭代 SourceRecord（可多 device 过滤）。"""
    types = list(source_types or SOURCE_ITER_ORDER)
    device_filter = list(device_ids or [])
    for st in types:
        spec = _SOURCE_MODELS.get(st)
        if not spec:
            continue
        model, kind, device_col = spec
        if device_filter and device_col:
            for did in device_filter:
                yield from _iter_model(
                    db,
                    model,
                    source_type=st,
                    asset_kind=kind,
                    device_id=did,
                    device_col=device_col,
                    batch_size=batch_size,
                )
        else:
            yield from _iter_model(
                db,
                model,
                source_type=st,
                asset_kind=kind,
                device_id=None,
                device_col=device_col,
                batch_size=batch_size,
            )


def record_is_processable(rec: SourceRecord) -> bool:
    """无 IP/名称且无 source_key 时跳过。"""
    if (rec.source_key or "").strip():
        return True
    if (rec.name or "").strip():
        return True
    return bool(rec.ips)