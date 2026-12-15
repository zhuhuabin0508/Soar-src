"""资产中心：跨来源统一资产视图（P0 资产主线）。

覆盖模块：
- M1 资产信息总览
- M2 待认领资产清单
- M3 资产发现中心
- M5 安全防护
- M10 资产关联分析（5 个 Tab）

P0 不合并跨源实体，``asset_id = {source}:{source_id}``。
"""
from __future__ import annotations

import csv
import io
import ipaddress
import json
from datetime import datetime
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import Text, case, cast, distinct, func, literal, or_, select, text, union_all
from sqlalchemy.orm import Session

from app.core.data_access import resolve_write_org_node
from app.core.timezone import to_beijing_iso
from app.database import SessionLocal, get_db
from app.dependencies import get_current_user, require_permission
from app.models.asset import Asset, AssetTypeTemplate
from app.models.foeye3_host import Foeye3HostAsset
from app.models.foeye3_service import Foeye3ServiceAsset
from app.models.govcloud_asset import GovCloudBareMetal, GovCloudCloudHost, GovCloudImportBatch
from app.models.jiaotu_asset_item import JiaotuAssetItem
from app.models.jiaotu_host import JiaotuHostAsset
from app.models.qingteng_component import QingtengComponentAsset
from app.models.qingteng_host import QingtengHostAsset
from app.models.tianqing_endpoint import TianqingEndpointAsset
from app.models.tianqing_software import TianqingSoftwareAsset
from app.models.user import User

router = APIRouter(
    prefix="/asset-center",
    tags=["asset-center"],
    dependencies=[Depends(get_current_user)],
)

SOURCE_LABELS = {
    "qingteng": "青藤万相",
    "jiaotu": "椒图云锁",
    "tianqing": "奇安信天擎",
    "cloud_host": "综合运管云主机",
    "bare_metal": "综合运管裸金属",
    "intranet_mapping": "内网资产测绘",
}

SOURCE_MODELS = {
    "qingteng": QingtengHostAsset,
    "jiaotu": JiaotuHostAsset,
    "tianqing": TianqingEndpointAsset,
    "cloud_host": GovCloudCloudHost,
    "bare_metal": GovCloudBareMetal,
}

STATUS_LABELS = {
    "online": "在线",
    "offline": "离线",
    "disabled": "停用",
    "unknown": "未知",
}

ASSET_TYPE_LABELS = {
    "server": "服务器",
    "terminal": "终端",
    "cloud_host": "云主机",
    "bare_metal": "裸金属",
    "ip": "测绘 IP",
}

BATCH_LABELS = {
    "cloud_host": "综合运管云主机",
    "bare_metal": "综合运管裸金属",
    "e_government_network": "综合运管网络资源",
    "elastic_ip": "综合运管弹性IP",
    "qingteng_host": "青藤主机",
    "qingteng_component": "青藤组件",
    "qingteng_asset": "青藤资产明细",
    "jiaotu_host": "椒图主机",
    "jiaotu_asset": "椒图资产明细",
    "tianqing_endpoint": "天擎终端",
    "tianqing_software": "天擎组件",
    "intranet_mapping_host": "内网资产测绘 IP",
    "intranet_mapping_service": "内网资产测绘端口",
}

# 批次 resource_type → 资产中心来源卡片
BATCH_SOURCE_MAP = {
    "qingteng_host": "qingteng",
    "jiaotu_host": "jiaotu",
    "tianqing_endpoint": "tianqing",
    "intranet_mapping_host": "intranet_mapping",
    "intranet_mapping_service": "intranet_mapping",
    "cloud_host": "cloud_host",
    "bare_metal": "bare_metal",
}

_CLAIM_TYPE_CODE = "host_asset"


def _empty(label: str):
    return cast(literal(""), Text).label(label)


def _qingteng_status():
    return case(
        (QingtengHostAsset.agent_status == 0, "online"),
        (QingtengHostAsset.agent_status.in_([1, 2]), "offline"),
        else_="unknown",
    )


def _bool_status(column):
    return case(
        (column.is_(True), "online"),
        (column.is_(False), "offline"),
        else_="unknown",
    )


def _foeye3_status():
    return case(
        (Foeye3HostAsset.state == 1, "online"),
        (Foeye3HostAsset.state == 0, "offline"),
        else_="unknown",
    )


def _unified_subquery():
    """5 张主机表的统一视图（M1/M2/M5）。"""
    parts = [
        select(
            literal("qingteng").label("source"),
            QingtengHostAsset.source_id.label("source_id"),
            QingtengHostAsset.hostname.label("name"),
            QingtengHostAsset.display_ip.label("ip"),
            QingtengHostAsset.platform.label("os"),
            _qingteng_status().label("status"),
            _empty("department"),
            QingtengHostAsset.biz_group.label("biz_group"),
            QingtengHostAsset.charge_name.label("owner"),
            cast(QingtengHostAsset.network_cards, Text).label("mac_raw"),
            literal("server").label("asset_type"),
            QingtengHostAsset.qingteng_device_name.label("device_name"),
            QingtengHostAsset.updated_at.label("updated_at"),
            QingtengHostAsset.id.label("raw_id"),
            literal("已安装（青藤）").label("host_protection"),
            literal("未安装").label("terminal_protection"),
            _empty("deploy_env"),
            literal("服务器").label("asset_category"),
            _empty("secondary_category"),
            literal("unknown").label("risk_level"),
        ).select_from(QingtengHostAsset),
        select(
            literal("jiaotu").label("source"),
            JiaotuHostAsset.source_id.label("source_id"),
            JiaotuHostAsset.machine_name.label("name"),
            JiaotuHostAsset.intranet_ip.label("ip"),
            JiaotuHostAsset.os_name.label("os"),
            _bool_status(JiaotuHostAsset.online_status).label("status"),
            _empty("department"),
            _empty("biz_group"),
            _empty("owner"),
            JiaotuHostAsset.mac.label("mac_raw"),
            literal("server").label("asset_type"),
            JiaotuHostAsset.jiaotu_device_name.label("device_name"),
            JiaotuHostAsset.updated_at.label("updated_at"),
            JiaotuHostAsset.id.label("raw_id"),
            literal("已安装（椒图）").label("host_protection"),
            literal("未安装").label("terminal_protection"),
            _empty("deploy_env"),
            literal("服务器").label("asset_category"),
            _empty("secondary_category"),
            literal("unknown").label("risk_level"),
        ).select_from(JiaotuHostAsset),
        select(
            literal("tianqing").label("source"),
            TianqingEndpointAsset.source_id.label("source_id"),
            TianqingEndpointAsset.computer_name.label("name"),
            TianqingEndpointAsset.ip.label("ip"),
            TianqingEndpointAsset.os_name.label("os"),
            _bool_status(TianqingEndpointAsset.online_status).label("status"),
            _empty("department"),
            TianqingEndpointAsset.group_name.label("biz_group"),
            _empty("owner"),
            TianqingEndpointAsset.mac.label("mac_raw"),
            literal("terminal").label("asset_type"),
            TianqingEndpointAsset.tianqing_device_name.label("device_name"),
            TianqingEndpointAsset.updated_at.label("updated_at"),
            TianqingEndpointAsset.id.label("raw_id"),
            literal("未安装").label("host_protection"),
            literal("已安装（天擎）").label("terminal_protection"),
            _empty("deploy_env"),
            literal("终端").label("asset_category"),
            _empty("secondary_category"),
            literal("unknown").label("risk_level"),
        ).select_from(TianqingEndpointAsset),
        select(
            literal("cloud_host").label("source"),
            GovCloudCloudHost.source_id.label("source_id"),
            GovCloudCloudHost.instance_name.label("name"),
            GovCloudCloudHost.ip_address.label("ip"),
            GovCloudCloudHost.operating_system.label("os"),
            literal("unknown").label("status"),
            GovCloudCloudHost.user_department.label("department"),
            _empty("biz_group"),
            _empty("owner"),
            _empty("mac_raw"),
            literal("cloud_host").label("asset_type"),
            _empty("device_name"),
            GovCloudCloudHost.updated_at.label("updated_at"),
            GovCloudCloudHost.id.label("raw_id"),
            literal("未安装").label("host_protection"),
            literal("未安装").label("terminal_protection"),
            GovCloudCloudHost.cloud_env_type.label("deploy_env"),
            literal("云主机").label("asset_category"),
            GovCloudCloudHost.computing_type.label("secondary_category"),
            literal("unknown").label("risk_level"),
        ).select_from(GovCloudCloudHost),
        select(
            literal("bare_metal").label("source"),
            GovCloudBareMetal.source_id.label("source_id"),
            GovCloudBareMetal.instance_name.label("name"),
            GovCloudBareMetal.ip_address.label("ip"),
            GovCloudBareMetal.operating_system.label("os"),
            literal("unknown").label("status"),
            GovCloudBareMetal.user_department.label("department"),
            _empty("biz_group"),
            _empty("owner"),
            _empty("mac_raw"),
            literal("bare_metal").label("asset_type"),
            _empty("device_name"),
            GovCloudBareMetal.updated_at.label("updated_at"),
            GovCloudBareMetal.id.label("raw_id"),
            literal("未安装").label("host_protection"),
            literal("未安装").label("terminal_protection"),
            GovCloudBareMetal.cloud_env_type.label("deploy_env"),
            literal("裸金属").label("asset_category"),
            GovCloudBareMetal.computing_type.label("secondary_category"),
            literal("unknown").label("risk_level"),
        ).select_from(GovCloudBareMetal),
    ]
    return union_all(*parts).subquery("asset_center_unified")


def _discovery_subquery():
    """6 类 IP 资产的发现视图（M3），组件/端口数由 Python 侧补充。"""
    parts = [
        select(
            literal("qingteng").label("source"),
            QingtengHostAsset.source_id.label("source_id"),
            QingtengHostAsset.hostname.label("name"),
            QingtengHostAsset.display_ip.label("ip"),
            QingtengHostAsset.platform.label("os"),
            _qingteng_status().label("status"),
            _empty("department"),
            QingtengHostAsset.biz_group.label("biz_group"),
            QingtengHostAsset.charge_name.label("owner"),
            cast(QingtengHostAsset.network_cards, Text).label("mac_raw"),
            literal("server").label("asset_type"),
            QingtengHostAsset.qingteng_device_name.label("device_name"),
            QingtengHostAsset.updated_at.label("updated_at"),
            QingtengHostAsset.id.label("raw_id"),
            literal("服务器").label("asset_category"),
            _empty("secondary_category"),
            QingtengHostAsset.manufacturer.label("vendor"),
            literal(0).label("component_count"),
            literal(0).label("port_count"),
        ).select_from(QingtengHostAsset),
        select(
            literal("jiaotu").label("source"),
            JiaotuHostAsset.source_id.label("source_id"),
            JiaotuHostAsset.machine_name.label("name"),
            JiaotuHostAsset.intranet_ip.label("ip"),
            JiaotuHostAsset.os_name.label("os"),
            _bool_status(JiaotuHostAsset.online_status).label("status"),
            _empty("department"),
            _empty("biz_group"),
            _empty("owner"),
            JiaotuHostAsset.mac.label("mac_raw"),
            literal("server").label("asset_type"),
            JiaotuHostAsset.jiaotu_device_name.label("device_name"),
            JiaotuHostAsset.updated_at.label("updated_at"),
            JiaotuHostAsset.id.label("raw_id"),
            literal("服务器").label("asset_category"),
            _empty("secondary_category"),
            JiaotuHostAsset.manufacturer.label("vendor"),
            literal(0).label("component_count"),
            literal(0).label("port_count"),
        ).select_from(JiaotuHostAsset),
        select(
            literal("tianqing").label("source"),
            TianqingEndpointAsset.source_id.label("source_id"),
            TianqingEndpointAsset.computer_name.label("name"),
            TianqingEndpointAsset.ip.label("ip"),
            TianqingEndpointAsset.os_name.label("os"),
            _bool_status(TianqingEndpointAsset.online_status).label("status"),
            TianqingEndpointAsset.group_name.label("department"),
            TianqingEndpointAsset.group_name.label("biz_group"),
            TianqingEndpointAsset.login_account.label("owner"),
            TianqingEndpointAsset.mac.label("mac_raw"),
            literal("terminal").label("asset_type"),
            TianqingEndpointAsset.tianqing_device_name.label("device_name"),
            TianqingEndpointAsset.updated_at.label("updated_at"),
            TianqingEndpointAsset.id.label("raw_id"),
            literal("终端").label("asset_category"),
            _empty("secondary_category"),
            _empty("vendor"),
            literal(0).label("component_count"),
            literal(0).label("port_count"),
        ).select_from(TianqingEndpointAsset),
        select(
            literal("cloud_host").label("source"),
            GovCloudCloudHost.source_id.label("source_id"),
            GovCloudCloudHost.instance_name.label("name"),
            GovCloudCloudHost.ip_address.label("ip"),
            GovCloudCloudHost.operating_system.label("os"),
            literal("unknown").label("status"),
            GovCloudCloudHost.user_department.label("department"),
            _empty("biz_group"),
            _empty("owner"),
            _empty("mac_raw"),
            literal("cloud_host").label("asset_type"),
            _empty("device_name"),
            GovCloudCloudHost.updated_at.label("updated_at"),
            GovCloudCloudHost.id.label("raw_id"),
            literal("云主机").label("asset_category"),
            GovCloudCloudHost.computing_type.label("secondary_category"),
            _empty("vendor"),
            literal(0).label("component_count"),
            literal(0).label("port_count"),
        ).select_from(GovCloudCloudHost),
        select(
            literal("bare_metal").label("source"),
            GovCloudBareMetal.source_id.label("source_id"),
            GovCloudBareMetal.instance_name.label("name"),
            GovCloudBareMetal.ip_address.label("ip"),
            GovCloudBareMetal.operating_system.label("os"),
            literal("unknown").label("status"),
            GovCloudBareMetal.user_department.label("department"),
            _empty("biz_group"),
            _empty("owner"),
            _empty("mac_raw"),
            literal("bare_metal").label("asset_type"),
            _empty("device_name"),
            GovCloudBareMetal.updated_at.label("updated_at"),
            GovCloudBareMetal.id.label("raw_id"),
            literal("裸金属").label("asset_category"),
            GovCloudBareMetal.computing_type.label("secondary_category"),
            _empty("vendor"),
            literal(0).label("component_count"),
            literal(0).label("port_count"),
        ).select_from(GovCloudBareMetal),
        select(
            literal("intranet_mapping").label("source"),
            Foeye3HostAsset.source_id.label("source_id"),
            Foeye3HostAsset.name.label("name"),
            Foeye3HostAsset.ip.label("ip"),
            _empty("os"),
            _foeye3_status().label("status"),
            Foeye3HostAsset.company.label("department"),
            Foeye3HostAsset.business_app.label("biz_group"),
            Foeye3HostAsset.username.label("owner"),
            Foeye3HostAsset.mac.label("mac_raw"),
            literal("ip").label("asset_type"),
            Foeye3HostAsset.foeye3_device_name.label("device_name"),
            Foeye3HostAsset.updated_at.label("updated_at"),
            Foeye3HostAsset.id.label("raw_id"),
            literal("测绘IP").label("asset_category"),
            Foeye3HostAsset.asset_level.label("secondary_category"),
            Foeye3HostAsset.company.label("vendor"),
            literal(0).label("component_count"),
            Foeye3HostAsset.port_size.label("port_count"),
        ).select_from(Foeye3HostAsset),
    ]
    return union_all(*parts).subquery("asset_center_discovery")


def _extract_mac(raw) -> str:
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
        if mac.lower() in {"00:00:00:00:00:00", "ff:ff:ff:ff:ff:ff"}:
            continue
        return mac
    return ""


def _serialize_row(row: dict, claimed_ips: set[str] | None = None) -> dict:
    source = row.get("source") or ""
    source_id = row.get("source_id") or ""
    ip = row.get("ip") or ""
    mac = row.get("mac_raw") or ""
    if source == "qingteng":
        mac = _extract_mac(mac)
    updated_at = row.get("updated_at")
    claimed = bool(claimed_ips and ip and ip in claimed_ips)
    return {
        "asset_id": f"{source}:{source_id}",
        "source": source,
        "source_label": SOURCE_LABELS.get(source, source),
        "source_id": source_id,
        "device_name": row.get("device_name") or "",
        "asset_type": row.get("asset_type") or "",
        "asset_type_label": ASSET_TYPE_LABELS.get(row.get("asset_type"), row.get("asset_type") or ""),
        "name": row.get("name") or "",
        "ip": ip,
        "os": row.get("os") or "",
        "status": row.get("status") or "unknown",
        "status_label": STATUS_LABELS.get(row.get("status"), "未知"),
        "department": row.get("department") or "",
        "biz_group": row.get("biz_group") or "",
        "owner": row.get("owner") or "",
        "mac": mac,
        "host_protection": row.get("host_protection") or "",
        "terminal_protection": row.get("terminal_protection") or "",
        "asset_category": row.get("asset_category") or "",
        "secondary_category": row.get("secondary_category") or "",
        "deploy_env": row.get("deploy_env") or "",
        "risk_level": row.get("risk_level") or "unknown",
        "claim_status": "claimed" if claimed else "unclaimed",
        "claim_status_label": "已认领" if claimed else "待认领",
        "raw_id": row.get("raw_id"),
        "updated_at": to_beijing_iso(updated_at) if isinstance(updated_at, datetime) else (updated_at or ""),
    }


def _serialize_discovery(row: dict, claimed: bool, component_count: int, port_count: int) -> dict:
    source = row.get("source") or ""
    source_id = row.get("source_id") or ""
    ip = row.get("ip") or ""
    mac = row.get("mac_raw") or ""
    if source == "qingteng":
        mac = _extract_mac(mac)
    updated_at = row.get("updated_at")
    return {
        "asset_id": f"{source}:{source_id}",
        "source": source,
        "source_label": SOURCE_LABELS.get(source, source),
        "source_id": source_id,
        "device_name": row.get("device_name") or "",
        "name": row.get("name") or "",
        "ip": ip,
        "department": row.get("department") or "",
        "biz_group": row.get("biz_group") or "",
        "owner": row.get("owner") or "",
        "asset_type": row.get("asset_type") or "",
        "asset_category": row.get("asset_category") or "",
        "secondary_category": row.get("secondary_category") or "",
        "component_count": component_count,
        "port_count": port_count,
        "os": row.get("os") or "",
        "mac": mac,
        "vendor": row.get("vendor") or "",
        "status": row.get("status") or "unknown",
        "status_label": STATUS_LABELS.get(row.get("status"), "未知"),
        "claim_status": "claimed" if claimed else "unclaimed",
        "claim_status_label": "已认领" if claimed else "待认领",
        "updated_at": to_beijing_iso(updated_at) if isinstance(updated_at, datetime) else (updated_at or ""),
    }


def _parse_ip(value: str):
    try:
        return ipaddress.ip_address(str(value).strip())
    except ValueError:
        return None


def _ip_covered(db: Session, ip: str) -> bool:
    addr = _parse_ip(ip)
    if addr is None:
        return False
    if addr.version == 4:
        row = db.execute(
            text("SELECT 1 FROM asset_ip_intervals WHERE ip_range @> (:ip)::bigint LIMIT 1"),
            {"ip": int(addr)},
        ).first()
    else:
        row = db.execute(
            text("SELECT 1 FROM asset_ipv6_intervals WHERE ip_range @> (:ip)::numeric LIMIT 1"),
            {"ip": int(addr)},
        ).first()
    return row is not None


def _is_claimed(db: Session, ip: str) -> bool:
    if not ip:
        return False
    if _ip_covered(db, ip):
        return True
    return (
        db.query(Asset.id)
        .filter(or_(Asset.ip == ip, Asset.identifier == ip))
        .first()
        is not None
    )


def _claimed_ips(db: Session, ips: list[str]) -> set[str]:
    values = list(dict.fromkeys(ip for ip in ips if ip))
    if not values:
        return set()

    result: set[str] = set()
    # 分批处理，避免 6 万级 IP 触发 PostgreSQL 参数上限
    for start in range(0, len(values), 1000):
        chunk = values[start:start + 1000]
        chunk_set = set(chunk)
        exact_rows = db.execute(
            select(Asset.ip, Asset.identifier).where(
                or_(Asset.ip.in_(chunk), Asset.identifier.in_(chunk))
            )
        ).all()
        exact = {
            value
            for row in exact_rows
            for value in row
            if value and value in chunk_set
        }
        result.update(exact)
        remaining = [ip for ip in chunk if ip not in exact]
        if not remaining:
            continue

        v4: list[tuple[str, int]] = []
        v6: list[tuple[str, int]] = []
        for ip in remaining:
            addr = _parse_ip(ip)
            if addr is None:
                continue
            (v4 if addr.version == 4 else v6).append((ip, int(addr)))

        for table, rows, cast_type in (
            ("asset_ip_intervals", v4, "bigint"),
            ("asset_ipv6_intervals", v6, "numeric"),
        ):
            if not rows:
                continue
            params = {}
            tuples = []
            for idx, (ip, value) in enumerate(rows):
                params[f"ip{idx}"] = ip
                params[f"v{idx}"] = value
                tuples.append(f"(:ip{idx}, CAST(:v{idx} AS {cast_type}))")
            sql = text(
                f"SELECT DISTINCT v.ip FROM (VALUES {','.join(tuples)}) AS v(ip, val) "
                f"JOIN {table} i ON i.ip_range @> v.val"
            )
            result.update(row[0] for row in db.execute(sql, params).all())
    return result


def _filter_rows_by_claim_status(db: Session, rows, claim_status: str):
    """按认领状态过滤行，使用与展示一致的精确匹配 + IP 区间口径。"""
    if claim_status not in ("claimed", "unclaimed"):
        return rows
    claimed = _claimed_ips(db, [row["ip"] for row in rows])
    return [
        row for row in rows
        if row["ip"] and ((row["ip"] in claimed) == (claim_status == "claimed"))
    ]


def _apply_filters(
    stmt,
    u,
    *,
    source: str = "",
    asset_type: str = "",
    keyword: str = "",
    status: str = "",
    department: str = "",
    host_protection: str = "",
    terminal_protection: str = "",
    deploy_env: str = "",
    asset_category: str = "",
):
    if source:
        stmt = stmt.where(u.c.source == source)
    if asset_type:
        stmt = stmt.where(u.c.asset_type == asset_type)
    if keyword:
        like = f"%{keyword.strip()}%"
        stmt = stmt.where(or_(u.c.name.ilike(like), u.c.ip.ilike(like)))
    if status:
        stmt = stmt.where(u.c.status == status)
    if department:
        stmt = stmt.where(u.c.department.ilike(f"%{department.strip()}%"))
    if host_protection == "installed":
        stmt = stmt.where(u.c.host_protection.like("已安装%"))
    elif host_protection == "uninstalled":
        stmt = stmt.where(u.c.host_protection == "未安装")
    if terminal_protection == "installed":
        stmt = stmt.where(u.c.terminal_protection.like("已安装%"))
    elif terminal_protection == "uninstalled":
        stmt = stmt.where(u.c.terminal_protection == "未安装")
    if deploy_env:
        stmt = stmt.where(u.c.deploy_env.ilike(f"%{deploy_env.strip()}%"))
    if asset_category:
        stmt = stmt.where(u.c.asset_category == asset_category)
    return stmt


def _freshness(db: Session, limit: int = 200) -> list[dict]:
    batches = (
        db.query(GovCloudImportBatch)
        .order_by(GovCloudImportBatch.id.desc())
        .limit(limit)
        .all()
    )
    seen: set[str] = set()
    result: list[dict] = []
    for batch in batches:
        base = (batch.resource_type or "").split(":", 1)[0]
        if not base or base in seen:
            continue
        seen.add(base)
        result.append({
            "resource_type": base,
            "label": BATCH_LABELS.get(base, base),
            "source": base,
            "status": batch.status or "success",
            "phase": batch.phase or "",
            "percent": batch.percent if batch.percent is not None else 100,
            "rows": batch.live_count or batch.excel_rows or 0,
            "last_sync": to_beijing_iso(batch.created_at) if batch.created_at else "",
        })
    return result


def _group_counts(db: Session, u, column, limit: int | None = None, skip_empty: bool = False):
    stmt = select(column.label("key"), func.count().label("count")).group_by(column)
    if skip_empty:
        stmt = stmt.where(column != "")
    stmt = stmt.order_by(func.count().desc())
    if limit:
        stmt = stmt.limit(limit)
    return [{"key": key, "count": count} for key, count in db.execute(stmt).all()]


# ============================================================================
# M1 资产信息总览
# ============================================================================

@router.get("/overview", dependencies=[Depends(require_permission("asset_overview", "view"))])
def asset_center_overview(db: Session = Depends(get_db)) -> dict:
    u = _unified_subquery()
    total = db.execute(select(func.count()).select_from(u)).scalar_one()
    status_rows = dict(db.execute(select(u.c.status, func.count()).group_by(u.c.status)).all())
    by_source = _group_counts(db, u, u.c.source)
    by_type = _group_counts(db, u, u.c.asset_type)
    os_expr = func.coalesce(func.nullif(u.c.os, ""), "未知")
    by_os = [
        {"key": key, "count": count}
        for key, count in db.execute(
            select(os_expr.label("key"), func.count().label("count"))
            .group_by(os_expr)
            .order_by(func.count().desc())
            .limit(10)
        ).all()
    ]
    by_department = _group_counts(db, u, u.c.department, limit=10, skip_empty=True)
    by_category = _group_counts(db, u, u.c.asset_category, skip_empty=True)
    by_protection = _group_counts(db, u, u.c.host_protection, skip_empty=True)

    departments = db.execute(
        select(func.count(distinct(u.c.department))).where(u.c.department != "")
    ).scalar_one()
    components = (
        db.query(func.count(QingtengComponentAsset.id)).scalar() or 0
    ) + (
        db.query(func.count(TianqingSoftwareAsset.id)).scalar() or 0
    ) + (
        db.query(func.count(JiaotuAssetItem.id))
        .filter(JiaotuAssetItem.module.in_(("install_package", "database", "web_server", "web_frame")))
        .scalar()
        or 0
    )
    exposure_ips = db.query(func.count(Foeye3HostAsset.id)).scalar() or 0
    exposure_services = db.query(func.count(Foeye3ServiceAsset.id)).scalar() or 0

    return {
        "kpi": {
            "total": total,
            "online": status_rows.get("online", 0),
            "offline": status_rows.get("offline", 0),
            "unknown": status_rows.get("unknown", 0),
            "departments": departments,
            "components": components,
            "exposure_ips": exposure_ips,
            "exposure_services": exposure_services,
        },
        "by_source": [
            {"source": item["key"], "label": SOURCE_LABELS.get(item["key"], item["key"]), "count": item["count"]}
            for item in by_source
        ],
        "by_type": [
            {"type": item["key"], "label": ASSET_TYPE_LABELS.get(item["key"], item["key"]), "count": item["count"]}
            for item in by_type
        ],
        "by_status": [
            {"status": key, "label": STATUS_LABELS.get(key, key), "count": count}
            for key, count in status_rows.items()
        ],
        "by_os": by_os,
        "by_department": by_department,
        "by_category": by_category,
        "by_protection": by_protection,
        "freshness": _freshness(db),
    }


@router.get("/options", dependencies=[Depends(require_permission("asset_list", "view"))])
def asset_center_options(db: Session = Depends(get_db)) -> dict:
    u = _unified_subquery()
    departments = [
        row[0]
        for row in db.execute(
            select(u.c.department).where(u.c.department != "").distinct().order_by(u.c.department).limit(300)
        ).all()
    ]
    deploy_envs = [
        row[0]
        for row in db.execute(
            select(u.c.deploy_env).where(u.c.deploy_env != "").distinct().order_by(u.c.deploy_env).limit(100)
        ).all()
    ]
    categories = [
        row[0]
        for row in db.execute(
            select(u.c.asset_category).where(u.c.asset_category != "").distinct().order_by(u.c.asset_category)
        ).all()
    ]
    return {
        "sources": [{"value": key, "label": label} for key, label in SOURCE_LABELS.items()],
        "asset_types": [{"value": key, "label": label} for key, label in ASSET_TYPE_LABELS.items()],
        "statuses": [{"value": key, "label": label} for key, label in STATUS_LABELS.items()],
        "departments": departments,
        "deploy_envs": deploy_envs,
        "asset_categories": categories,
        "host_protections": [
            {"value": "installed", "label": "已安装"},
            {"value": "uninstalled", "label": "未安装"},
        ],
        "terminal_protections": [
            {"value": "installed", "label": "已安装"},
            {"value": "uninstalled", "label": "未安装"},
        ],
        "claim_statuses": [
            {"value": "claimed", "label": "已认领"},
            {"value": "unclaimed", "label": "待认领"},
        ],
    }


# ============================================================================
# M2 待认领资产清单
# ============================================================================

@router.get("/assets", dependencies=[Depends(require_permission("asset_list", "view"))])
def list_asset_center(
    source: str = Query(""),
    asset_type: str = Query(""),
    keyword: str = Query("", max_length=128),
    status: str = Query(""),
    department: str = Query("", max_length=128),
    host_protection: str = Query(""),
    terminal_protection: str = Query(""),
    deploy_env: str = Query("", max_length=64),
    asset_category: str = Query("", max_length=64),
    claim_status: str = Query(""),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    sort_by: str = Query("updated_at"),
    order: str = Query("desc"),
    db: Session = Depends(get_db),
) -> dict:
    u = _unified_subquery()
    stmt = select(u)
    stmt = _apply_filters(
        stmt, u, source=source, asset_type=asset_type, keyword=keyword, status=status,
        department=department, host_protection=host_protection,
        terminal_protection=terminal_protection, deploy_env=deploy_env,
        asset_category=asset_category,
    )
    sort_map = {"updated_at": u.c.updated_at, "name": u.c.name, "ip": u.c.ip}
    sort_col = sort_map.get(sort_by, u.c.updated_at)
    order_expr = sort_col.desc() if order != "asc" else sort_col.asc()
    ordered = stmt.order_by(order_expr, u.c.source, u.c.source_id)
    if claim_status in ("claimed", "unclaimed"):
        all_rows = db.execute(ordered).mappings().all()
        filtered = _filter_rows_by_claim_status(db, all_rows, claim_status)
        total = len(filtered)
        start = (page - 1) * page_size
        rows = filtered[start:start + page_size]
    else:
        total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
        rows = db.execute(
            ordered.offset((page - 1) * page_size).limit(page_size)
        ).mappings().all()
    claimed = _claimed_ips(db, [row["ip"] for row in rows])
    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "items": [_serialize_row(dict(row), claimed) for row in rows],
    }


@router.get("/assets/export", dependencies=[Depends(require_permission("asset_list", "view"))])
def export_asset_center(
    source: str = Query(""),
    asset_type: str = Query(""),
    keyword: str = Query("", max_length=128),
    status: str = Query(""),
    department: str = Query("", max_length=128),
    host_protection: str = Query(""),
    terminal_protection: str = Query(""),
    deploy_env: str = Query("", max_length=64),
    asset_category: str = Query("", max_length=64),
    claim_status: str = Query(""),
):
    filename = f"asset_center_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"

    def generate():
        db = SessionLocal()
        try:
            u = _unified_subquery()
            stmt = select(u)
            stmt = _apply_filters(
                stmt, u, source=source, asset_type=asset_type, keyword=keyword, status=status,
                department=department, host_protection=host_protection,
                terminal_protection=terminal_protection, deploy_env=deploy_env,
                asset_category=asset_category,
            )
            stmt = stmt.order_by(u.c.updated_at.desc(), u.c.source, u.c.source_id)
            all_rows = db.execute(stmt).mappings().all()
            if claim_status in ("claimed", "unclaimed"):
                all_rows = _filter_rows_by_claim_status(db, all_rows, claim_status)
            buffer = io.StringIO()
            writer = csv.writer(buffer)
            buffer.write("\ufeff")
            writer.writerow([
                "资产ID", "来源", "类型", "资产名称", "IP", "操作系统", "状态",
                "所属单位", "业务组", "负责人", "MAC", "主机防护", "终端防护",
                "资产类别", "二级分类", "部署环境", "认领状态", "更新时间",
            ])
            yield buffer.getvalue()
            buffer.seek(0)
            buffer.truncate(0)
            chunk_size = 2000
            for start in range(0, len(all_rows), chunk_size):
                rows = all_rows[start:start + chunk_size]
                claimed = _claimed_ips(db, [row["ip"] for row in rows])
                for row in rows:
                    item = _serialize_row(dict(row), claimed)
                    writer.writerow([
                        item["asset_id"], item["source_label"], item["asset_type_label"],
                        item["name"], item["ip"], item["os"], item["status_label"],
                        item["department"], item["biz_group"], item["owner"], item["mac"],
                        item["host_protection"], item["terminal_protection"],
                        item["asset_category"], item["secondary_category"], item["deploy_env"],
                        item["claim_status_label"], item["updated_at"],
                    ])
                yield buffer.getvalue()
                buffer.seek(0)
                buffer.truncate(0)
        finally:
            db.close()

    return StreamingResponse(
        generate(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename={quote(filename)}"},
    )


class ClaimRequest(BaseModel):
    asset_ids: list[str] = Field(..., min_length=1, max_length=500)
    type_code: str = Field(_CLAIM_TYPE_CODE, max_length=64)


@router.post("/assets/claim", dependencies=[Depends(require_permission("asset_list", "edit"))])
def claim_asset_center(
    body: ClaimRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    template = db.query(AssetTypeTemplate).filter(AssetTypeTemplate.code == body.type_code).first()
    if template is None:
        raise HTTPException(status_code=400, detail=f"资产类型模板不存在: {body.type_code}")
    org_node_id = resolve_write_org_node(db, user, None, resource_label="资产")

    created: list[dict] = []
    skipped: list[dict] = []
    errors: list[dict] = []
    for asset_id in body.asset_ids:
        if ":" not in asset_id:
            errors.append({"asset_id": asset_id, "error": "资产 ID 格式非法"})
            continue
        source, source_id = asset_id.split(":", 1)
        model = SOURCE_MODELS.get(source)
        if model is None:
            errors.append({"asset_id": asset_id, "error": f"未知来源: {source}"})
            continue
        record = db.query(model).filter(model.source_id == source_id).first()
        if record is None:
            errors.append({"asset_id": asset_id, "error": "来源资产不存在"})
            continue
        ip = (
            getattr(record, "display_ip", "")
            or getattr(record, "intranet_ip", "")
            or getattr(record, "ip", "")
            or getattr(record, "ip_address", "")
        )
        name = (
            getattr(record, "hostname", "")
            or getattr(record, "machine_name", "")
            or getattr(record, "computer_name", "")
            or getattr(record, "instance_name", "")
            or ip
        )
        if not ip:
            errors.append({"asset_id": asset_id, "error": "来源资产缺少 IP，无法认领"})
            continue
        if _is_claimed(db, ip):
            skipped.append({"asset_id": asset_id, "reason": "台账已存在或 IP 已被台账网段覆盖"})
            continue
        asset = Asset(
            agent_id=0,
            kb_id=0,
            kb_name="",
            type_code=body.type_code,
            identifier=ip,
            identifier_type="ip",
            name=name or ip,
            asset_type="",
            department=getattr(record, "user_department", "") or "",
            org_node_id=org_node_id,
            owner=getattr(record, "charge_name", "") or "",
            ip=ip,
            criticality="medium",
            status="in_use",
            extra_fields={"claim_source": source, "claim_source_id": source_id},
            source="manual",
        )
        db.add(asset)
        db.flush()
        created.append({"asset_id": asset_id, "asset_pk": asset.id, "ip": ip})
    db.commit()
    return {"created": created, "skipped": skipped, "errors": errors}


# ============================================================================
# M3 资产发现中心
# ============================================================================

def _summarize_freshness(freshness: list[dict]) -> dict[str, dict]:
    """把 _freshness 的多条批次按来源归一，失败/部分完成优先。"""
    groups: dict[str, list[dict]] = {}
    for item in freshness:
        base = str(item["resource_type"]).split(":", 1)[0]
        source = BATCH_SOURCE_MAP.get(base)
        if source is None:
            continue
        groups.setdefault(source, []).append(item)

    result: dict[str, dict] = {}
    for source in SOURCE_LABELS:
        items = groups.get(source, [])
        statuses = [str(item.get("status") or "") for item in items]
        if any(status == "failed" for status in statuses):
            status = "failed"
        elif any(status == "partial" for status in statuses):
            status = "partial"
        elif items:
            status = "success"
        else:
            status = ""
        result[source] = {
            "status": status,
            "last_sync": items[0].get("last_sync", "") if items else "",
            "data_complete": status in ("", "success"),
        }
    return result


@router.get("/discovery/summary", dependencies=[Depends(require_permission("asset_discovery", "view"))])
def discovery_summary(db: Session = Depends(get_db)) -> dict:
    counts = {
        "qingteng": db.query(func.count(QingtengHostAsset.id)).scalar() or 0,
        "jiaotu": db.query(func.count(JiaotuHostAsset.id)).scalar() or 0,
        "tianqing": db.query(func.count(TianqingEndpointAsset.id)).scalar() or 0,
        "cloud_host": db.query(func.count(GovCloudCloudHost.id)).scalar() or 0,
        "bare_metal": db.query(func.count(GovCloudBareMetal.id)).scalar() or 0,
        "intranet_mapping": db.query(func.count(Foeye3HostAsset.id)).scalar() or 0,
    }
    freshness_summary = _summarize_freshness(_freshness(db))
    sources = []
    for source, label in SOURCE_LABELS.items():
        info = freshness_summary.get(source, {})
        sources.append({
            "source": source,
            "label": label,
            "count": counts.get(source, 0),
            "last_sync": info.get("last_sync", ""),
            "batch_status": info.get("status", ""),
            "data_complete": info.get("data_complete", True),
        })
    return {
        "sources": sources,
        "total": sum(counts.values()),
        "components": (
            db.query(func.count(QingtengComponentAsset.id)).scalar() or 0
        ) + (
            db.query(func.count(TianqingSoftwareAsset.id)).scalar() or 0
        ) + (
            db.query(func.count(JiaotuAssetItem.id))
            .filter(JiaotuAssetItem.module.in_(("install_package", "database", "web_server", "web_frame")))
            .scalar()
            or 0
        ),
        "services": db.query(func.count(Foeye3ServiceAsset.id)).scalar() or 0,
    }


def _component_counts(db: Session, ips: list[str]) -> dict[str, int]:
    values = [ip for ip in ips if ip]
    if not values:
        return {}
    result: dict[str, int] = {}
    for model, col in (
        (QingtengComponentAsset, QingtengComponentAsset.display_ip),
        (TianqingSoftwareAsset, TianqingSoftwareAsset.ip),
    ):
        rows = db.execute(
            select(col, func.count()).where(col.in_(values)).group_by(col)
        ).all()
        for ip, count in rows:
            result[ip] = result.get(ip, 0) + count
    rows = db.execute(
        select(JiaotuAssetItem.intranet_ip, func.count())
        .where(
            JiaotuAssetItem.intranet_ip.in_(values),
            JiaotuAssetItem.module.in_(("install_package", "database", "web_server", "web_frame")),
        )
        .group_by(JiaotuAssetItem.intranet_ip)
    ).all()
    for ip, count in rows:
        result[ip] = result.get(ip, 0) + count
    return result


def _port_counts(db: Session, ips: list[str]) -> dict[str, int]:
    values = [ip for ip in ips if ip]
    if not values:
        return {}
    result: dict[str, int] = {}
    rows = db.execute(
        select(JiaotuAssetItem.intranet_ip, func.count())
        .where(
            JiaotuAssetItem.intranet_ip.in_(values),
            JiaotuAssetItem.module == "port",
        )
        .group_by(JiaotuAssetItem.intranet_ip)
    ).all()
    for ip, count in rows:
        result[ip] = result.get(ip, 0) + count
    rows = db.execute(
        select(Foeye3ServiceAsset.ip, func.count())
        .where(Foeye3ServiceAsset.ip.in_(values))
        .group_by(Foeye3ServiceAsset.ip)
    ).all()
    for ip, count in rows:
        result[ip] = result.get(ip, 0) + count
    return result


@router.get("/discovery/assets", dependencies=[Depends(require_permission("asset_discovery", "view"))])
def list_discovery_assets(
    source: str = Query(""),
    keyword: str = Query("", max_length=128),
    claim_status: str = Query(""),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    db: Session = Depends(get_db),
) -> dict:
    u = _discovery_subquery()
    stmt = select(u)
    if source:
        stmt = stmt.where(u.c.source == source)
    if keyword:
        like = f"%{keyword.strip()}%"
        stmt = stmt.where(or_(u.c.name.ilike(like), u.c.ip.ilike(like), u.c.vendor.ilike(like)))

    if claim_status in ("claimed", "unclaimed"):
        # 区间匹配不适合直接放进 union 的 SQL 过滤（6 万级 IP 会触发全表相关子查询），
        # 因此先按来源/关键词取候选，再用批量区间索引在 Python 侧过滤。
        all_rows = db.execute(
            stmt.order_by(u.c.updated_at.desc(), u.c.source)
        ).mappings().all()
        filtered = _filter_rows_by_claim_status(db, all_rows, claim_status)
        total = len(filtered)
        start = (page - 1) * page_size
        rows = filtered[start:start + page_size]
    else:
        total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
        rows = db.execute(
            stmt.order_by(u.c.updated_at.desc(), u.c.source)
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).mappings().all()
    ips = [row["ip"] for row in rows]
    comp_map = _component_counts(db, ips)
    port_map = _port_counts(db, ips)
    claimed = _claimed_ips(db, ips)
    items = []
    for row in rows:
        item = dict(row)
        ip = item.get("ip") or ""
        items.append(_serialize_discovery(
            item,
            ip in claimed,
            comp_map.get(ip, 0),
            port_map.get(ip, item.get("port_count") or 0),
        ))
    return {"total": total, "page": page, "page_size": page_size, "items": items}


@router.get("/discovery/export", dependencies=[Depends(require_permission("asset_discovery", "view"))])
def export_discovery_assets(
    source: str = Query(""),
    keyword: str = Query("", max_length=128),
    claim_status: str = Query(""),
):
    filename = f"asset_discovery_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"

    def generate():
        db = SessionLocal()
        try:
            u = _discovery_subquery()
            stmt = select(u)
            if source:
                stmt = stmt.where(u.c.source == source)
            if keyword:
                like = f"%{keyword.strip()}%"
                stmt = stmt.where(or_(u.c.name.ilike(like), u.c.ip.ilike(like), u.c.vendor.ilike(like)))
            stmt = stmt.order_by(u.c.updated_at.desc(), u.c.source)
            all_rows = db.execute(stmt).mappings().all()
            if claim_status in ("claimed", "unclaimed"):
                all_rows = _filter_rows_by_claim_status(db, all_rows, claim_status)
            buffer = io.StringIO()
            writer = csv.writer(buffer)
            buffer.write("\ufeff")
            writer.writerow([
                "IP", "IP匹配单位", "资产类别", "二级分类", "组件数", "开放端口数",
                "操作系统", "MAC", "厂商", "状态", "来源", "更新时间",
            ])
            yield buffer.getvalue()
            buffer.seek(0)
            buffer.truncate(0)
            chunk_size = 2000
            for start in range(0, len(all_rows), chunk_size):
                rows = all_rows[start:start + chunk_size]
                ips = [row["ip"] for row in rows]
                comp_map = _component_counts(db, ips)
                port_map = _port_counts(db, ips)
                claimed = _claimed_ips(db, ips)
                for row in rows:
                    item = dict(row)
                    ip = item.get("ip") or ""
                    data = _serialize_discovery(
                        item, ip in claimed, comp_map.get(ip, 0),
                        port_map.get(ip, item.get("port_count") or 0),
                    )
                    writer.writerow([
                        data["ip"], data["department"] or data["biz_group"], data["asset_category"],
                        data["secondary_category"], data["component_count"], data["port_count"],
                        data["os"], data["mac"], data["vendor"], data["claim_status_label"],
                        data["source_label"], data["updated_at"],
                    ])
                yield buffer.getvalue()
                buffer.seek(0)
                buffer.truncate(0)
        finally:
            db.close()

    return StreamingResponse(
        generate(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename={quote(filename)}"},
    )


# ============================================================================
# M5 安全防护
# ============================================================================

@router.get("/protection/hosts", dependencies=[Depends(require_permission("asset_list", "view"))])
def protection_hosts(
    keyword: str = Query("", max_length=128),
    department: str = Query("", max_length=128),
    installed: str = Query(""),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    db: Session = Depends(get_db),
) -> dict:
    u = _unified_subquery()
    stmt = select(u).where(u.c.asset_type.in_(("server", "cloud_host", "bare_metal")))
    stmt = _apply_filters(stmt, u, keyword=keyword, department=department, host_protection=installed)
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    rows = db.execute(
        stmt.order_by(u.c.updated_at.desc(), u.c.source)
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).mappings().all()
    claimed = _claimed_ips(db, [row["ip"] for row in rows])
    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "items": [_serialize_row(dict(row), claimed) for row in rows],
    }


@router.get("/protection/terminals", dependencies=[Depends(require_permission("asset_list", "view"))])
def protection_terminals(
    keyword: str = Query("", max_length=128),
    department: str = Query("", max_length=128),
    installed: str = Query(""),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    db: Session = Depends(get_db),
) -> dict:
    stmt = select(TianqingEndpointAsset)
    if keyword:
        like = f"%{keyword.strip()}%"
        stmt = stmt.where(or_(
            TianqingEndpointAsset.computer_name.ilike(like),
            TianqingEndpointAsset.ip.ilike(like),
            TianqingEndpointAsset.login_account.ilike(like),
        ))
    if department:
        stmt = stmt.where(TianqingEndpointAsset.group_name.ilike(f"%{department.strip()}%"))
    if installed == "uninstalled":
        stmt = stmt.where(literal(False))
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    rows = db.execute(
        stmt.order_by(TianqingEndpointAsset.updated_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).scalars().all()
    items = []
    for record in rows:
        status = "online" if record.online_status is True else ("offline" if record.online_status is False else "unknown")
        items.append({
            "asset_id": f"tianqing:{record.source_id}",
            "source": "tianqing",
            "source_label": SOURCE_LABELS["tianqing"],
            "device_name": record.tianqing_device_name or "",
            "name": record.computer_name or "",
            "ip": record.ip or "",
            "department": record.group_name or "",
            "user": record.login_account or "",
            "mac": record.mac or "",
            "os": record.os_name or "",
            "protection": "天擎终端防护",
            "status": status,
            "status_label": STATUS_LABELS.get(status, "未知"),
            "updated_at": to_beijing_iso(record.updated_at) if record.updated_at else "",
        })
    return {"total": total, "page": page, "page_size": page_size, "items": items}


@router.get("/protection/export", dependencies=[Depends(require_permission("asset_list", "view"))])
def export_protection(
    tab: str = Query("hosts", description="hosts/terminals"),
    keyword: str = Query("", max_length=128),
    department: str = Query("", max_length=128),
    installed: str = Query(""),
):
    filename = f"asset_protection_{tab}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"

    def generate():
        db = SessionLocal()
        try:
            buffer = io.StringIO()
            writer = csv.writer(buffer)
            buffer.write("\ufeff")
            if tab == "terminals":
                writer.writerow(["单位/部门", "终端名称", "IP", "使用人", "MAC", "系统类型", "防护产品", "设备来源", "状态", "更新时间"])
                stmt = select(TianqingEndpointAsset)
                if keyword:
                    like = f"%{keyword.strip()}%"
                    stmt = stmt.where(or_(
                        TianqingEndpointAsset.computer_name.ilike(like),
                        TianqingEndpointAsset.ip.ilike(like),
                        TianqingEndpointAsset.login_account.ilike(like),
                    ))
                if department:
                    stmt = stmt.where(TianqingEndpointAsset.group_name.ilike(f"%{department.strip()}%"))
                if installed == "uninstalled":
                    stmt = stmt.where(literal(False))
                for r in db.execute(stmt.order_by(TianqingEndpointAsset.updated_at.desc())).scalars():
                    status = "online" if r.online_status is True else ("offline" if r.online_status is False else "unknown")
                    writer.writerow([
                        r.group_name or "", r.computer_name or "", r.ip or "", r.login_account or "",
                        r.mac or "", r.os_name or "", "天擎终端防护", r.tianqing_device_name or "",
                        STATUS_LABELS.get(status, "未知"),
                        to_beijing_iso(r.updated_at) if r.updated_at else "",
                    ])
            else:
                writer.writerow(["所属单位/部门", "业务系统", "IP", "资产类别", "防护产品", "设备来源", "备注", "资产名称", "状态", "更新时间"])
                u = _unified_subquery()
                stmt = select(u).where(u.c.asset_type.in_(("server", "cloud_host", "bare_metal")))
                stmt = _apply_filters(stmt, u, keyword=keyword, department=department, host_protection=installed)
                for row in db.execute(stmt.order_by(u.c.updated_at.desc(), u.c.source)).mappings():
                    data = _serialize_row(dict(row))
                    writer.writerow([
                        data["department"], data["biz_group"], data["ip"], data["asset_category"],
                        data["host_protection"], data["device_name"] or "综合运管", "",
                        data["name"], data["status_label"], data["updated_at"],
                    ])
            yield buffer.getvalue()
        finally:
            db.close()

    return StreamingResponse(
        generate(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename={quote(filename)}"},
    )


# ============================================================================
# M10 资产关联分析（5 个 Tab）
# ============================================================================

@router.get("/relations/{tab}", dependencies=[Depends(require_permission("asset_list", "view"))])
def asset_relations(
    tab: str,
    keyword: str = Query("", max_length=128),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    db: Session = Depends(get_db),
) -> dict:
    if tab == "components":
        stmt = select(QingtengComponentAsset)
        if keyword:
            like = f"%{keyword.strip()}%"
            stmt = stmt.where(or_(
                QingtengComponentAsset.name.ilike(like),
                QingtengComponentAsset.display_ip.ilike(like),
                QingtengComponentAsset.hostname.ilike(like),
            ))
        total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
        rows = db.execute(
            stmt.order_by(QingtengComponentAsset.updated_at.desc())
            .offset((page - 1) * page_size).limit(page_size)
        ).scalars().all()
        return {
            "total": total, "page": page, "page_size": page_size,
            "items": [{
                "name": r.name or "", "version": r.version or "",
                "type": r.component_type or r.source_type or "", "vendor": r.publisher or "",
                "port": r.port or "", "ip": r.display_ip or "", "hostname": r.hostname or "",
                "updated_at": to_beijing_iso(r.updated_at) if r.updated_at else "",
            } for r in rows],
        }

    if tab == "databases":
        qt = db.query(QingtengComponentAsset).filter(QingtengComponentAsset.source_type == "dbinfo")
        jt = db.query(JiaotuAssetItem).filter(JiaotuAssetItem.module == "database")
        if keyword:
            like = f"%{keyword.strip()}%"
            qt = qt.filter(QingtengComponentAsset.name.ilike(like))
            jt = jt.filter(JiaotuAssetItem.name.ilike(like))
        qt_rows = qt.order_by(QingtengComponentAsset.id.desc()).all()
        jt_rows = jt.order_by(JiaotuAssetItem.id.desc()).all()
        items = []
        for r in qt_rows:
            items.append({
                "name": r.name or "", "version": r.version or "", "vendor": r.publisher or "",
                "port": r.port or "", "ip": r.display_ip or "", "source": "青藤",
            })
        for r in jt_rows:
            items.append({
                "name": r.name or "", "version": r.version or "", "vendor": r.publisher or "",
                "port": r.port or "", "ip": r.intranet_ip or "", "source": "椒图",
            })
        items.sort(key=lambda item: (item["name"], item["ip"], str(item["port"])))
        total = len(items)
        start = (page - 1) * page_size
        return {
            "total": total,
            "page": page,
            "page_size": page_size,
            "items": items[start:start + page_size],
        }

    if tab == "os":
        u = _unified_subquery()
        os_expr = func.coalesce(func.nullif(u.c.os, ""), "未知")
        rows = db.execute(
            select(os_expr.label("os"), func.count().label("count"))
            .group_by(os_expr).order_by(func.count().desc()).limit(100)
        ).all()
        return {"total": len(rows), "page": 1, "page_size": len(rows),
                "items": [{"os": os, "count": count} for os, count in rows]}

    if tab in ("ports", "services"):
        stmt = select(Foeye3ServiceAsset)
        if keyword:
            like = f"%{keyword.strip()}%"
            stmt = stmt.where(or_(
                Foeye3ServiceAsset.ip.ilike(like),
                Foeye3ServiceAsset.domain.ilike(like),
                Foeye3ServiceAsset.product.ilike(like),
                Foeye3ServiceAsset.server.ilike(like),
            ))
        total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
        rows = db.execute(
            stmt.order_by(Foeye3ServiceAsset.updated_at.desc())
            .offset((page - 1) * page_size).limit(page_size)
        ).scalars().all()
        return {
            "total": total, "page": page, "page_size": page_size,
            "items": [{
                "ip": r.ip or "", "port": r.port or "", "protocol": r.protocol or "",
                "domain": r.domain or "", "subdomain": r.subdomain or "",
                "title": r.title or "", "server": r.server or "", "product": r.product or "",
                "updated_at": to_beijing_iso(r.updated_at) if r.updated_at else "",
            } for r in rows],
        }

    raise HTTPException(status_code=404, detail=f"未知关联分析 Tab: {tab}")


# ============================================================================
# 详情（必须放在 /assets/export、/assets/claim 之后）
# ============================================================================

@router.get("/assets/{asset_id:path}", dependencies=[Depends(require_permission("asset_list", "view"))])
def get_asset_center_detail(asset_id: str, db: Session = Depends(get_db)) -> dict:
    if ":" not in asset_id:
        raise HTTPException(status_code=404, detail="资产不存在")
    source, source_id = asset_id.split(":", 1)
    model = SOURCE_MODELS.get(source)
    if model is None:
        raise HTTPException(status_code=404, detail="资产不存在")
    record = db.query(model).filter(model.source_id == source_id).first()
    if record is None:
        raise HTTPException(status_code=404, detail="资产不存在")

    ip = (
        getattr(record, "display_ip", "")
        or getattr(record, "intranet_ip", "")
        or getattr(record, "ip", "")
        or getattr(record, "ip_address", "")
    )
    mac = getattr(record, "mac", "") or ""
    if source == "qingteng":
        mac = _extract_mac(getattr(record, "network_cards", None))
    data = record.to_dict() if hasattr(record, "to_dict") else {}
    return {
        "asset_id": asset_id,
        "source": source,
        "source_label": SOURCE_LABELS.get(source, source),
        "asset_type": {
            "qingteng": "server", "jiaotu": "server", "tianqing": "terminal",
            "cloud_host": "cloud_host", "bare_metal": "bare_metal",
        }.get(source, ""),
        "name": (
            getattr(record, "hostname", "")
            or getattr(record, "machine_name", "")
            or getattr(record, "computer_name", "")
            or getattr(record, "instance_name", "")
        ),
        "ip": ip,
        "mac": mac,
        "department": getattr(record, "user_department", "") or "",
        "owner": getattr(record, "charge_name", "") or "",
        "claim_status": "claimed" if _is_claimed(db, ip) else "unclaimed",
        "claim_status_label": "已认领" if _is_claimed(db, ip) else "待认领",
        "raw": data,
    }
