"""资产模块 V7 API：真资产台账核心链路。

对应《资产模块开发需求说明书 V7.0》第 9 章接口清单，前缀 ``/api/asset/v7``：

- 真资产台账：``/ledger`` 列表 / 统计卡 / 详情 / 创建 / 编辑 / 变更记录
- 信息系统主数据：``/systems``
- 发现认领：``/discovery/claim``、``/discovery/unclaim``、
  ``/discovery/marks/batch``、``/discovery/register``
- 入库确认：``/inbound/orders``
- 退库管理：``/outbound/orders``

权限映射：V7 新增的细粒度动作（``inbound_confirm`` / ``outbound_apply`` /
``outbound_approve`` / ``tag_mark`` / ``asset_system:*``）本期映射到现有权限键，
避免角色矩阵未配置新键导致 403：

- 查看（台账/系统/标签/订单）→ ``asset_list:view``
- 创建/编辑/认领/入库确认/退库/打标 → ``asset_list:edit``
- 统计卡与趋势 → ``asset_overview:view``

生命周期口径（V7 §6.2）：台账总量只统计 ``lifecycle_status='IN_USE'``；
``PENDING_INBOUND`` 不计入，``OUT_OF_USE`` 保留记录。
"""
from __future__ import annotations

import ipaddress
import re
from datetime import datetime, timedelta
from typing import Any, Iterable

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import and_, case, func, literal, or_, select, union_all
from sqlalchemy.orm import Session, aliased

from app.core.audit import log_audit
from app.core.data_access import apply_scope, get_scope_context, resolve_write_org_node
from app.core.data_scope import assert_in_scope, org_name_map, resolve_org_scope
from app.core.timezone import beijing_now, to_beijing_iso
from app.database import get_db
from app.dependencies import get_current_user, require_permission
from app.models.asset_v7 import (
    AssetDiscoveryLink,
    AssetDiscoveryMark,
    AssetFieldChange,
    AssetLifecycleOrder,
    AssetSystemRel,
    AssetTagDict,
    AssetTagRel,
    BusinessSubsystem,
    BusinessSystem,
)
from app.models.department_asset import DepartmentAsset
from app.models.org_node import OrgNode
from app.models.user import User

router = APIRouter(
    prefix="/asset/v7",
    tags=["asset-v7"],
    dependencies=[Depends(get_current_user)],
)

# 资产类别编码 → 中文（V7 §8.3 固定 9 类，SERVER_LEGACY 为历史「服务器」只读兼容）
CATEGORY_LABELS: dict[str, str] = {
    "VM": "虚拟服务器",
    "PHYSICAL": "实体服务器",
    "SECURITY": "安全设备",
    "NETWORK": "网络设备",
    "TERMINAL": "终端资产",
    "STORAGE": "存储设备",
    "PERIPHERAL": "办公外设",
    "IOT": "物联网设备",
    "UNKNOWN": "未知",
    "SERVER_LEGACY": "服务器",
}
CATEGORY_NAME_TO_CODE: dict[str, str] = {v: k for k, v in CATEGORY_LABELS.items()}
# 历史中文值直存时的兼容（「服务器」按 V7 归入实体服务器）
CATEGORY_NAME_TO_CODE["服务器"] = "PHYSICAL"

LIFECYCLE_LABELS: dict[str, str] = {
    "PENDING_INBOUND": "待入库",
    "IN_USE": "已入库",
    "OUT_OF_USE": "已退库",
}
REVIEW_LABELS: dict[str, str] = {
    "PENDING": "待审核",
    "APPROVED": "已通过",
    "REJECTED": "已退回",
}
INBOUND_MODE_LABELS: dict[str, str] = {
    "MANUAL": "手工录入",
    "SYSTEM_ENTRY": "按系统录入",
    "BATCH_IMPORT": "批量导入",
    "CLAIM": "认领入库",
}
DEPLOY_ENV_LABELS: dict[str, str] = {
    "PROD": "生产",
    "TEST": "测试",
    "DR": "灾备",
    "RANGE": "靶场",
}
REASON_TYPE_LABELS: dict[str, str] = {
    "OFFLINE": "下线",
    "RELOCATE": "迁移",
    "SCRAP": "报废",
    "OTHER": "其他",
}
RISK_LABELS: dict[str, str] = {
    "RISK_HIGH": "高",
    "RISK_MEDIUM": "中",
    "RISK_LOW": "低",
}

# 台账默认列（前端 16 列），可选列由前端列配置控制
DEFAULT_COLUMNS = (
    "asset_code", "asset_name", "ip", "org_name", "system_name", "category_l1",
    "category_l2", "deploy_env", "lifecycle", "host_protection",
    "terminal_protection", "risk", "owner", "updated_at",
)

# 统计卡分组（V7 §5.2 M-L02~M-L10）
CATEGORY_CARDS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("server", "服务器", ("VM", "PHYSICAL")),
    ("physical", "实体服务器", ("PHYSICAL",)),
    ("security", "安全设备", ("SECURITY",)),
    ("network", "网络设备", ("NETWORK",)),
    ("terminal", "端资产", ("TERMINAL",)),
    ("storage", "存储设备", ("STORAGE",)),
    ("peripheral", "办公外设", ("PERIPHERAL",)),
    ("iot", "物联网设备", ("IOT",)),
    ("unknown", "未知", ()),
)


class ApiError(HTTPException):
    """业务错误（统一携带可读中文提示）。"""


def _err(status: int, detail: str) -> ApiError:
    return ApiError(status_code=status, detail=detail)


# ============ 通用工具 ============

def _clean(value: str | None) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _category_code(value: str | None) -> str | None:
    """类别入参归一：中文名或编码都接受，返回编码。"""
    text = _clean(value)
    if not text:
        return None
    if text in CATEGORY_LABELS:
        return text
    return CATEGORY_NAME_TO_CODE.get(text, text)


def _category_name(value: str | None) -> str | None:
    text = _clean(value)
    if not text:
        return None
    return CATEGORY_LABELS.get(text, text)


def _validate_ipv4(raw: str) -> str:
    try:
        return str(ipaddress.IPv4Address(raw.strip()))
    except ValueError as exc:
        raise _err(422, f"IP 格式不合法：{raw}") from exc


def _next_asset_code(db: Session) -> str:
    """生成资产编号 ``ZA-YYYY-6位流水``（V7 §8.3）。"""
    year = datetime.now().year
    prefix = f"ZA-{year}-"
    last = (
        db.query(func.max(DepartmentAsset.asset_code))
        .filter(DepartmentAsset.asset_code.like(f"{prefix}%"))
        .scalar()
    )
    seq = 1
    if last:
        try:
            seq = int(str(last).rsplit("-", 1)[-1]) + 1
        except ValueError:
            seq = 1
    return f"{prefix}{seq:06d}"


def _next_order_no(db: Session, order_type: str) -> str:
    """生成单据号：入库 ``RK-YYYYMMDD-0001``、退库 ``TK-YYYYMMDD-0001``。"""
    prefix = "RK" if order_type == "INBOUND" else "TK"
    day = datetime.now().strftime("%Y%m%d")
    like = f"{prefix}-{day}-%"
    last = (
        db.query(func.max(AssetLifecycleOrder.order_no))
        .filter(AssetLifecycleOrder.order_no.like(like))
        .scalar()
    )
    seq = 1
    if last:
        try:
            seq = int(str(last).rsplit("-", 1)[-1]) + 1
        except ValueError:
            seq = 1
    return f"{prefix}-{day}-{seq:04d}"


def _next_system_code(db: Session) -> str:
    """生成系统编码 ``SYS-YYYY-4位流水``。"""
    year = datetime.now().year
    prefix = f"SYS-{year}-"
    last = (
        db.query(func.max(BusinessSystem.system_code))
        .filter(BusinessSystem.system_code.like(f"{prefix}%"))
        .scalar()
    )
    seq = 1
    if last:
        try:
            seq = int(str(last).rsplit("-", 1)[-1]) + 1
        except ValueError:
            seq = 1
    return f"{prefix}{seq:04d}"


def _display_status(asset: DepartmentAsset, outbound_pending: bool) -> tuple[str, str]:
    """组合展示状态（V7 §6.2 表 6-3）。"""
    if asset.lifecycle_status == "OUT_OF_USE":
        return "OUT_OF_USE", "已退库"
    if asset.lifecycle_status == "PENDING_INBOUND":
        if asset.review_status == "REJECTED":
            return "REJECTED", "已退回"
        return "PENDING_INBOUND", "待入库"
    if outbound_pending:
        return "OUTBOUND_PENDING", "退库审批中"
    return "IN_USE", "已入库"


def _write_change(
    db: Session,
    *,
    entity_type: str,
    entity_id: int,
    asset_id: int | None,
    change_type: str,
    field_name: str,
    before_value: Any,
    after_value: Any,
    current: User | None,
    reason: str | None = None,
    source: str = "UI",
) -> None:
    """写字段级变更流水（TB-13）。只插不改。"""
    def _text(value: Any) -> str | None:
        if value is None:
            return None
        if isinstance(value, (list, dict)):
            return str(value)
        return str(value)

    db.add(
        AssetFieldChange(
            entity_type=entity_type,
            entity_id=entity_id,
            asset_id=asset_id,
            change_type=change_type,
            field_name=field_name,
            before_value=_text(before_value),
            after_value=_text(after_value),
            reason=reason,
            source=source,
            operator_id=current.id if current else None,
            operator_name=current.username if current else None,
        )
    )


def _audit(db: Session, current: User, action: str, resource_type: str, resource_id: str, detail: dict) -> None:
    log_audit(
        db,
        user_id=current.id,
        username=current.username,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        detail=detail,
    )


def _pending_outbound_map(db: Session, asset_ids: Iterable[int]) -> dict[int, int]:
    """返回存在待审批退库单的资产 → 订单 id 映射。"""
    ids = [int(i) for i in asset_ids if i]
    if not ids:
        return {}
    rows = (
        db.query(AssetLifecycleOrder.asset_id, AssetLifecycleOrder.id)
        .filter(
            AssetLifecycleOrder.asset_id.in_(ids),
            AssetLifecycleOrder.order_type == "OUTBOUND",
            AssetLifecycleOrder.status == "PENDING",
        )
        .all()
    )
    return {int(asset_id): int(order_id) for asset_id, order_id in rows}


def _link_source_map(db: Session, asset_ids: Iterable[int]) -> dict[int, set[str]]:
    """返回资产 → 活跃发现链接的来源集合（用于防护状态派生）。"""
    ids = [int(i) for i in asset_ids if i]
    if not ids:
        return {}
    rows = (
        db.query(AssetDiscoveryLink.asset_id, AssetDiscoveryLink.source_code)
        .filter(
            AssetDiscoveryLink.asset_id.in_(ids),
            AssetDiscoveryLink.is_active.is_(True),
        )
        .all()
    )
    result: dict[int, set[str]] = {}
    for asset_id, source in rows:
        result.setdefault(int(asset_id), set()).add(source)
    return result


def _protection_from_sources(sources: set[str] | None) -> tuple[str, str, str, str]:
    """按来源集合派生主机/终端防护状态。

    V7 §5.3.1：有主机发现记录（QT/JT）视为已安装主机防护；有 TQ 记录视为
    已安装终端防护；无对应记录记「未知」，不推断「未安装」。
    """
    if not sources:
        return "unknown", "未知", "unknown", "未知"
    host = "installed" if sources & {"QT", "JT"} else "unknown"
    host_label = "已安装" if host == "installed" else "未知"
    terminal = "installed" if "TQ" in sources else "unknown"
    terminal_label = "已安装" if terminal == "installed" else "未知"
    return host, host_label, terminal, terminal_label


def _risk_map(db: Session, asset_ids: Iterable[int]) -> dict[int, tuple[str, str]]:
    """资产 → (风险编码, 风险中文)。"""
    ids = [int(i) for i in asset_ids if i]
    if not ids:
        return {}
    rows = (
        db.query(AssetTagRel.asset_id, AssetTagDict.tag_code, AssetTagDict.tag_name)
        .join(AssetTagDict, AssetTagDict.id == AssetTagRel.tag_id)
        .filter(AssetTagRel.asset_id.in_(ids), AssetTagRel.dimension_code == "RISK")
        .all()
    )
    return {int(asset_id): (code, name) for asset_id, code, name in rows}


def _serialize_asset(
    asset: DepartmentAsset,
    *,
    org_names: dict[int, str],
    risks: dict[int, tuple[str, str]],
    sources: dict[int, set[str]],
    pending_outbound: dict[int, int],
) -> dict:
    """台账列表行序列化（默认 16 列 + 可选列）。"""
    status_code, status_label = _display_status(asset, int(asset.id) in pending_outbound)
    host_code, host_label, terminal_code, terminal_label = _protection_from_sources(
        sources.get(int(asset.id))
    )
    risk_code, risk_name = risks.get(int(asset.id), ("", ""))
    return {
        "id": asset.id,
        "asset_code": asset.asset_code,
        "asset_name": asset.asset_name,
        "ip": asset.ip,
        "ip_external": asset.ip_external,
        "ip_internal": asset.ip_internal,
        "mac": asset.mac,
        "org_node_id": asset.org_node_id,
        "org_name": org_names.get(int(asset.org_node_id)) if asset.org_node_id else None,
        "system_id": asset.system_id,
        "system_name": asset.system_name,
        "subsystem_name": asset.subsystem_name,
        "category_l1": asset.category_l1,
        "category_l1_name": _category_name(asset.category_l1),
        "category_l2": asset.category_l2,
        "deploy_env": asset.deploy_env,
        "deploy_env_name": DEPLOY_ENV_LABELS.get(asset.deploy_env or "", None),
        "lifecycle_status": asset.lifecycle_status,
        "review_status": asset.review_status,
        "status_code": status_code,
        "status_label": status_label,
        "inbound_mode": asset.inbound_mode,
        "inbound_mode_name": INBOUND_MODE_LABELS.get(asset.inbound_mode or "", None),
        "inbound_at": to_beijing_iso(asset.inbound_at),
        "outbound_at": to_beijing_iso(asset.outbound_at),
        "host_protection": host_code,
        "host_protection_name": host_label,
        "terminal_protection": terminal_code,
        "terminal_protection_name": terminal_label,
        "risk_code": risk_code,
        "risk_name": risk_name,
        "owner": asset.app_ops_owner,
        "net_sec_owner": asset.security_owner,
        "net_sec_org_id": asset.net_sec_org_id,
        "device_vendor": asset.device_vendor,
        "device_model": asset.device_model,
        "room_id": asset.room_id,
        "cabinet": asset.cabinet,
        "u_position": asset.u_position,
        "asset_level": asset.asset_level,
        "layer_business": asset.layer_business,
        "layer_database": asset.layer_database,
        "updated_at": to_beijing_iso(asset.updated_at),
        "created_at": to_beijing_iso(asset.created_at),
        "version": asset.version,
    }


# ============ 台账查询 ============

def _ledger_query(db: Session, current: User):
    ctx = get_scope_context(db, current)
    return apply_scope(db.query(DepartmentAsset), DepartmentAsset, ctx)


def _apply_ledger_filters(
    db: Session,
    query,
    *,
    keyword: str | None,
    lifecycle_status: str | None,
    org_ids: list[int] | None,
    system_id: int | None,
    category: list[str] | None,
    category_group: str | None,
    risk: str | None,
    inbound_mode: str | None,
    deploy_env: str | None,
    host_protection: str | None,
    terminal_protection: str | None,
    mlps_level: str | None,
    is_critical_infra: str | None,
    layer_business: str | None,
    layer_database: str | None,
    updated_days: int | None,
    ip_range: str | None,
):
    """应用台账筛选（V7 §4.1.3 F-01~F-18）。"""
    status = (lifecycle_status or "IN_USE").upper()
    if status == "REJECTED":
        query = query.filter(
            DepartmentAsset.lifecycle_status == "PENDING_INBOUND",
            DepartmentAsset.review_status == "REJECTED",
        )
    elif status == "OUTBOUND_PENDING":
        pending_ids = select(AssetLifecycleOrder.asset_id).where(
            AssetLifecycleOrder.order_type == "OUTBOUND",
            AssetLifecycleOrder.status == "PENDING",
        )
        query = query.filter(
            DepartmentAsset.lifecycle_status == "IN_USE",
            DepartmentAsset.id.in_(pending_ids),
        )
    elif status != "ALL":
        query = query.filter(DepartmentAsset.lifecycle_status == status)
        if status == "PENDING_INBOUND":
            # 待入库默认不含已退回（V7 §5.2 M-L11）
            query = query.filter(DepartmentAsset.review_status == "PENDING")

    if org_ids:
        query = query.filter(DepartmentAsset.org_node_id.in_([int(i) for i in org_ids]))
    if system_id:
        query = query.filter(DepartmentAsset.system_id == int(system_id))
    if category:
        codes = [c for c in (_category_code(v) for v in category) if c]
        if codes:
            query = query.filter(DepartmentAsset.category_l1.in_(codes))
    if category_group:
        group = next((g for g in CATEGORY_CARDS if g[0] == category_group), None)
        if group:
            if group[2]:
                query = query.filter(DepartmentAsset.category_l1.in_(group[2]))
            else:
                query = query.filter(
                    or_(
                        DepartmentAsset.category_l1.is_(None),
                        DepartmentAsset.category_l1 == "UNKNOWN",
                    )
                )
    if risk:
        if risk == "NONE":
            tagged = select(AssetTagRel.asset_id).where(AssetTagRel.dimension_code == "RISK")
            query = query.filter(~DepartmentAsset.id.in_(tagged))
        else:
            tag_code = f"RISK_{risk.upper()}" if not risk.upper().startswith("RISK_") else risk.upper()
            tagged = (
                select(AssetTagRel.asset_id)
                .join(AssetTagDict, AssetTagDict.id == AssetTagRel.tag_id)
                .where(AssetTagDict.tag_code == tag_code)
            )
            query = query.filter(DepartmentAsset.id.in_(tagged))
    if inbound_mode:
        query = query.filter(DepartmentAsset.inbound_mode == inbound_mode.upper())
    if deploy_env:
        query = query.filter(DepartmentAsset.deploy_env == deploy_env.upper())
    if host_protection:
        target = host_protection.upper()
        if target == "INSTALLED":
            query = query.filter(DepartmentAsset.id.in_(_installed_asset_ids(db, "HOST")))
        elif target == "UNKNOWN":
            query = query.filter(~DepartmentAsset.id.in_(_installed_asset_ids(db, "HOST")))
    if terminal_protection:
        target = terminal_protection.upper()
        if target == "INSTALLED":
            query = query.filter(DepartmentAsset.id.in_(_installed_asset_ids(db, "TERMINAL")))
        elif target == "UNKNOWN":
            query = query.filter(~DepartmentAsset.id.in_(_installed_asset_ids(db, "TERMINAL")))
    if mlps_level:
        if mlps_level.upper() in ("NONE", "未定级"):
            # 未定级 = 未关联系统，或主系统等保级别为空
            systems = select(BusinessSystem.id).where(BusinessSystem.mlps_level.is_not(None))
            query = query.filter(
                or_(
                    DepartmentAsset.system_id.is_(None),
                    DepartmentAsset.system_id.notin_(systems),
                )
            )
        else:
            systems = select(BusinessSystem.id).where(BusinessSystem.mlps_level == mlps_level)
            query = query.filter(DepartmentAsset.system_id.in_(systems))
    if is_critical_infra:
        flag = str(is_critical_infra).lower()
        systems = select(BusinessSystem.id).where(BusinessSystem.is_critical_infra.is_(True))
        if flag in ("true", "1", "yes"):
            query = query.filter(DepartmentAsset.system_id.in_(systems))
        elif flag in ("false", "0", "no"):
            query = query.filter(
                or_(
                    DepartmentAsset.system_id.is_(None),
                    DepartmentAsset.system_id.notin_(systems),
                )
            )
    if layer_business:
        query = query.filter(
            DepartmentAsset.layer_business.is_(str(layer_business).lower() in ("true", "1", "yes"))
        )
    if layer_database:
        query = query.filter(
            DepartmentAsset.layer_database.is_(str(layer_database).lower() in ("true", "1", "yes"))
        )
    if updated_days:
        try:
            days = int(updated_days)
            query = query.filter(
                DepartmentAsset.updated_at >= beijing_now() - timedelta(days=days)
            )
        except ValueError:
            pass
    if ip_range:
        query = _filter_ip_range(db, query, ip_range)
    if keyword:
        kw = keyword.strip()
        if kw:
            like = f"%{kw}%"
            query = query.filter(
                or_(
                    DepartmentAsset.asset_code.ilike(like),
                    DepartmentAsset.asset_name.ilike(like),
                    DepartmentAsset.ip.ilike(like),
                    DepartmentAsset.ip_external.ilike(like),
                    DepartmentAsset.ip_internal.ilike(like),
                    DepartmentAsset.mac.ilike(like),
                    DepartmentAsset.system_name.ilike(like),
                    DepartmentAsset.app_ops_owner.ilike(like),
                )
            )
    return query


def _installed_asset_ids(db: Session, kind: str):
    """有对应发现链接的资产 id 子查询（主机=QT/JT，终端=TQ）。"""
    codes = ("QT", "JT") if kind == "HOST" else ("TQ",)
    return (
        select(AssetDiscoveryLink.asset_id)
        .where(
            AssetDiscoveryLink.is_active.is_(True),
            AssetDiscoveryLink.source_code.in_(codes),
        )
        .distinct()
    )


def _filter_ip_range(db: Session, query, raw: str):
    """IP 段筛选：支持单 IP、CIDR、起-止。

    台账 ``ip`` 允许逗号多值与范围，无法直接用 PG inet 转换；
    先取候选（id, ip）在应用层按数值比较，量级受台账规模约束。
    """
    text = raw.strip()
    try:
        if "-" in text and "/" not in text:
            start_raw, end_raw = (x.strip() for x in text.split("-", 1))
            lo_i = int(ipaddress.IPv4Address(start_raw))
            hi_i = int(ipaddress.IPv4Address(end_raw))
            if lo_i > hi_i:
                raise ValueError
        elif "/" in text:
            net = ipaddress.ip_network(text, strict=False)
            lo_i, hi_i = int(net.network_address), int(net.broadcast_address)
        else:
            ip = ipaddress.IPv4Address(text)
            return query.filter(DepartmentAsset.ip == str(ip))
    except ValueError as exc:
        raise _err(422, "请输入合法 IP 或网段") from exc

    candidates = (
        db.query(DepartmentAsset.id, DepartmentAsset.ip)
        .filter(DepartmentAsset.ip.is_not(None))
        .limit(50000)
        .all()
    )
    matched: list[int] = []
    for asset_id, value in candidates:
        for part in str(value).replace(";", ",").split(","):
            part = part.strip()
            if not part:
                continue
            try:
                if "-" in part and "/" not in part:
                    a, b = (x.strip() for x in part.split("-", 1))
                    s, e = int(ipaddress.IPv4Address(a)), int(ipaddress.IPv4Address(b))
                elif "/" in part:
                    n = ipaddress.ip_network(part, strict=False)
                    s, e = int(n.network_address), int(n.broadcast_address)
                else:
                    v = int(ipaddress.IPv4Address(part))
                    s, e = v, v
            except ValueError:
                continue
            if s <= hi_i and e >= lo_i:
                matched.append(int(asset_id))
                break
    if not matched:
        return query.filter(DepartmentAsset.id.in_([]))
    return query.filter(DepartmentAsset.id.in_(matched))


@router.get("/ledger", dependencies=[Depends(require_permission("asset_list", "view"))])
def list_ledger(
    keyword: str = Query("", max_length=64),
    lifecycle_status: str = Query("IN_USE"),
    org_ids: list[int] | None = Query(None),
    system_id: int | None = Query(None),
    category: list[str] | None = Query(None),
    category_group: str | None = Query(None),
    risk: str | None = Query(None),
    inbound_mode: str | None = Query(None),
    deploy_env: str | None = Query(None),
    host_protection: str | None = Query(None),
    terminal_protection: str | None = Query(None),
    mlps_level: str | None = Query(None),
    is_critical_infra: str | None = Query(None),
    layer_business: str | None = Query(None),
    layer_database: str | None = Query(None),
    updated_days: int | None = Query(None),
    ip_range: str | None = Query(None),
    sort: str = Query("updated_at"),
    order: str = Query("desc"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """真资产台账列表（V7 §4.1）。"""
    query = _ledger_query(db, current)
    query = _apply_ledger_filters(
        db,
        query,
        keyword=keyword,
        lifecycle_status=lifecycle_status,
        org_ids=org_ids,
        system_id=system_id,
        category=category,
        category_group=category_group,
        risk=risk,
        inbound_mode=inbound_mode,
        deploy_env=deploy_env,
        host_protection=host_protection,
        terminal_protection=terminal_protection,
        mlps_level=mlps_level,
        is_critical_infra=is_critical_infra,
        layer_business=layer_business,
        layer_database=layer_database,
        updated_days=updated_days,
        ip_range=ip_range,
    )
    total = query.order_by(None).count()

    sort_column = {
        "name": DepartmentAsset.asset_name,
        "ip": DepartmentAsset.ip,
        "org": DepartmentAsset.org_node_id,
        "category": DepartmentAsset.category_l1,
        "updated_at": DepartmentAsset.updated_at,
        "inbound_at": DepartmentAsset.inbound_at,
    }.get(sort, DepartmentAsset.updated_at)
    direction = sort_column.asc() if str(order).lower() == "asc" else sort_column.desc()
    rows = (
        query.order_by(direction, DepartmentAsset.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    ids = [r.id for r in rows]
    org_names = org_name_map(db, [r.org_node_id for r in rows])
    risks = _risk_map(db, ids)
    sources = _link_source_map(db, ids)
    pending = _pending_outbound_map(db, ids)
    return {
        "items": [
            _serialize_asset(
                r,
                org_names=org_names,
                risks=risks,
                sources=sources,
                pending_outbound=pending,
            )
            for r in rows
        ],
        "total": total,
        "page": page,
        "size": page_size,
    }


@router.get("/ledger/stats", dependencies=[Depends(require_permission("asset_overview", "view"))])
def ledger_stats(
    keyword: str = Query("", max_length=64),
    lifecycle_status: str = Query("IN_USE"),
    org_ids: list[int] | None = Query(None),
    system_id: int | None = Query(None),
    category: list[str] | None = Query(None),
    risk: str | None = Query(None),
    inbound_mode: str | None = Query(None),
    deploy_env: str | None = Query(None),
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """台账 10 张统计卡 + 辅助口径（V7 §5.2）。

    卡片计数永远在「未应用卡片分组过滤」的同一筛选上下文上计算。
    """
    base = _ledger_query(db, current)
    base = _apply_ledger_filters(
        db,
        base,
        keyword=keyword,
        lifecycle_status=lifecycle_status,
        org_ids=org_ids,
        system_id=system_id,
        category=category,
        category_group=None,
        risk=risk,
        inbound_mode=inbound_mode,
        deploy_env=deploy_env,
        host_protection=None,
        terminal_protection=None,
        mlps_level=None,
        is_critical_infra=None,
        layer_business=None,
        layer_database=None,
        updated_days=None,
        ip_range=None,
    )
    subq = base.with_entities(
        DepartmentAsset.id.label("id"),
        DepartmentAsset.category_l1.label("category_l1"),
    ).subquery()
    counts = dict(
        db.query(subq.c.category_l1, func.count(subq.c.id))
        .group_by(subq.c.category_l1)
        .all()
    )
    cards = [{"key": "all", "label": "全部", "count": int(sum(v for v in counts.values()))}]
    for key, label, codes in CATEGORY_CARDS:
        if key == "unknown":
            count = int(counts.get(None, 0)) + int(counts.get("UNKNOWN", 0))
        else:
            count = int(sum(int(counts.get(code, 0)) for code in codes))
        cards.append({"key": key, "label": label, "count": count})

    # 辅助口径：待入库 / 已退库 / 退库审批中（同一数据范围，不含关键词等筛选）
    scope_query = _ledger_query(db, current)
    pending_inbound = scope_query.filter(
        DepartmentAsset.lifecycle_status == "PENDING_INBOUND",
        DepartmentAsset.review_status == "PENDING",
    ).count()
    out_of_use = scope_query.filter(DepartmentAsset.lifecycle_status == "OUT_OF_USE").count()
    pending_outbound = (
        db.query(func.count(func.distinct(AssetLifecycleOrder.asset_id)))
        .join(DepartmentAsset, DepartmentAsset.id == AssetLifecycleOrder.asset_id)
        .filter(
            AssetLifecycleOrder.order_type == "OUTBOUND",
            AssetLifecycleOrder.status == "PENDING",
        )
    )
    ctx = get_scope_context(db, current)
    pending_outbound = apply_scope(pending_outbound, DepartmentAsset, ctx).scalar() or 0

    return {
        "cards": cards,
        "total": cards[0]["count"],
        "pending_inbound": int(pending_inbound),
        "out_of_use": int(out_of_use),
        "outbound_pending": int(pending_outbound),
        "as_of": to_beijing_iso(beijing_now()),
    }


@router.get(
    "/ledger/{asset_code}",
    dependencies=[Depends(require_permission("asset_list", "view"))],
)
def ledger_detail(
    asset_code: str,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """资产详情（V7 §4.2，含概览/系统/发现/标签与变更摘要）。"""
    asset = (
        db.query(DepartmentAsset)
        .filter(DepartmentAsset.asset_code == asset_code)
        .first()
    )
    if asset is None:
        raise _err(404, "资产不存在或无权查看")
    if not assert_in_scope(asset.org_node_id, resolve_org_scope(db, current)):
        raise _err(404, "资产不存在或无权查看")

    org_names = org_name_map(db, [asset.org_node_id])
    risks = _risk_map(db, [asset.id])
    sources = _link_source_map(db, [asset.id])
    pending = _pending_outbound_map(db, [asset.id])
    data = _serialize_asset(
        asset, org_names=org_names, risks=risks, sources=sources, pending_outbound=pending
    )
    # 概览补充完整字段
    data.update({
        "app_ops_dept": asset.app_ops_dept,
        "app_ops_owner": asset.app_ops_owner,
        "app_ops_owner_phone": asset.app_ops_owner_phone,
        "biz_owner": asset.biz_owner,
        "biz_owner_phone": asset.biz_owner_phone,
        "network_security_dept": asset.network_security_dept,
        "security_owner": asset.security_owner,
        "security_owner_phone": asset.security_owner_phone,
        "ops_owner": asset.ops_owner,
        "ops_owner_phone": asset.ops_owner_phone,
        "maintain_owner": asset.maintain_owner,
        "database_name": asset.database_name,
        "os_name": asset.os_name,
        "app_name": asset.app_name,
        "web_app": asset.web_app,
        "domains": asset.domains or [],
        "frontend_url": asset.frontend_url,
        "backend_url": asset.backend_url,
        "remark": asset.remark,
    })

    # Tab2 关联系统
    rels = (
        db.query(AssetSystemRel, BusinessSystem, BusinessSubsystem)
        .join(BusinessSystem, BusinessSystem.id == AssetSystemRel.system_id)
        .outerjoin(BusinessSubsystem, BusinessSubsystem.id == AssetSystemRel.subsystem_id)
        .filter(AssetSystemRel.asset_id == asset.id)
        .order_by(AssetSystemRel.is_primary.desc(), AssetSystemRel.id)
        .all()
    )
    systems = [
        {
            "rel_id": rel.id,
            "system_id": rel.system_id,
            "system_name": system.system_name,
            "system_code": system.system_code,
            "subsystem_id": rel.subsystem_id,
            "subsystem_name": sub.subsystem_name if sub else None,
            "port": rel.port,
            "deploy_env": rel.deploy_env,
            "app_ops_org_id": rel.app_ops_org_id,
            "ops_owner": rel.ops_owner,
            "is_primary": rel.is_primary,
            "relation_source": rel.relation_source,
        }
        for rel, system, sub in rels
    ]

    # Tab3 防护与发现
    links = (
        db.query(AssetDiscoveryLink)
        .filter(
            AssetDiscoveryLink.asset_id == asset.id,
            AssetDiscoveryLink.is_active.is_(True),
        )
        .all()
    )
    discoveries = [
        {
            "discovery_key": link.discovery_key,
            "source_code": link.source_code,
            "source_table": link.source_table,
            "source_record_id": link.source_record_id,
            "match_type": link.match_type,
            "matched_ip": link.matched_ip,
        }
        for link in links
    ]

    # Tab4 标签与变更
    tags = (
        db.query(AssetTagRel, AssetTagDict)
        .join(AssetTagDict, AssetTagDict.id == AssetTagRel.tag_id)
        .filter(AssetTagRel.asset_id == asset.id)
        .all()
    )
    changes = (
        db.query(AssetFieldChange)
        .filter(AssetFieldChange.asset_id == asset.id)
        .order_by(AssetFieldChange.created_at.desc(), AssetFieldChange.id.desc())
        .limit(20)
        .all()
    )
    return {
        "asset": data,
        "systems": systems,
        "discoveries": discoveries,
        "tags": [
            {
                "dimension": rel.dimension_code,
                "tag_code": tag.tag_code,
                "tag_name": tag.tag_name,
            }
            for rel, tag in tags
        ],
        "changes": [
            {
                "id": c.id,
                "change_type": c.change_type,
                "field_name": c.field_name,
                "before_value": c.before_value,
                "after_value": c.after_value,
                "reason": c.reason,
                "operator_name": c.operator_name,
                "source": c.source,
                "created_at": to_beijing_iso(c.created_at),
            }
            for c in changes
        ],
    }


@router.get(
    "/ledger/{asset_code}/changes",
    dependencies=[Depends(require_permission("asset_list", "view"))],
)
def ledger_changes(
    asset_code: str,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """资产变更记录分页（V7 API-A06）。"""
    asset = (
        db.query(DepartmentAsset)
        .filter(DepartmentAsset.asset_code == asset_code)
        .first()
    )
    if asset is None or not assert_in_scope(asset.org_node_id, resolve_org_scope(db, current)):
        raise _err(404, "资产不存在或无权查看")
    query = db.query(AssetFieldChange).filter(AssetFieldChange.asset_id == asset.id)
    total = query.count()
    rows = (
        query.order_by(AssetFieldChange.created_at.desc(), AssetFieldChange.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    return {
        "items": [
            {
                "id": r.id,
                "change_type": r.change_type,
                "field_name": r.field_name,
                "before_value": r.before_value,
                "after_value": r.after_value,
                "reason": r.reason,
                "operator_name": r.operator_name,
                "source": r.source,
                "created_at": to_beijing_iso(r.created_at),
            }
            for r in rows
        ],
        "total": total,
        "page": page,
        "size": page_size,
    }


# ============ 资产创建 / 编辑 ============

class SystemRelationIn(BaseModel):
    """单资产录入中的关联系统行（V7 §4.3.3 第 8 项）。"""

    system_id: int
    subsystem_id: int | None = None
    deploy_env: str | None = None
    port: int | None = Field(None, ge=1, le=65535)
    app_ops_org_id: int | None = None
    ops_owner: str | None = Field(None, max_length=32)
    is_primary: bool = False


class ApiEndpointIn(BaseModel):
    api_name: str | None = Field(None, max_length=64)
    api_purpose: str | None = Field(None, max_length=128)
    api_address: str | None = Field(None, max_length=256)
    port: int | None = Field(None, ge=1, le=65535)


class AssetIn(BaseModel):
    """单资产录入 / 编辑请求体（V7 §4.3.3 表 4-7）。"""

    # 基础信息（4 项必填）
    asset_name: str = Field(..., min_length=2, max_length=64)
    ip: str = Field(..., max_length=48)
    org_node_id: int
    category_l1: str = Field(..., max_length=32)
    category_l2: str | None = Field(None, max_length=64)
    ip_external: str | None = Field(None, max_length=256)
    ip_internal: str | None = Field(None, max_length=256)
    mac: str | None = Field(None, max_length=32)
    deploy_env: str | None = Field("PROD", max_length=16)
    # 关联信息系统（可多条）
    systems: list[SystemRelationIn] = Field(default_factory=list)
    # 标签（tag_code 列表）
    tags: list[str] = Field(default_factory=list)
    # 技术属性
    app_name: str | None = Field(None, max_length=64)
    web_app: str | None = Field(None, max_length=64)
    domains: list[str] = Field(default_factory=list)
    frontend_url: str | None = Field(None, max_length=256)
    backend_url: str | None = Field(None, max_length=256)
    api_endpoints: list[ApiEndpointIn] = Field(default_factory=list)
    database_name: str | None = Field(None, max_length=128)
    os_name: str | None = Field(None, max_length=128)
    # 运维责任
    ops_group: str | None = Field(None, max_length=64)
    net_sec_org_id: int | None = None
    security_owner: str | None = Field(None, max_length=32)
    security_owner_phone: str | None = Field(None, max_length=24)
    app_ops_dept: str | None = Field(None, max_length=128)
    app_ops_owner: str | None = Field(None, max_length=128)
    app_ops_owner_phone: str | None = Field(None, max_length=24)
    biz_owner: str | None = Field(None, max_length=32)
    biz_owner_phone: str | None = Field(None, max_length=24)
    ops_owner: str | None = Field(None, max_length=32)
    ops_owner_phone: str | None = Field(None, max_length=24)
    middleware_ops_dept: str | None = Field(None, max_length=128)
    db_ops_dept: str | None = Field(None, max_length=128)
    system_ops_dept: str | None = Field(None, max_length=128)
    maintain_owner: str | None = Field(None, max_length=32)
    developer_name: str | None = Field(None, max_length=128)
    developer_contact: str | None = Field(None, max_length=32)
    developer_phone: str | None = Field(None, max_length=24)
    # 硬件属性
    device_vendor: str | None = Field(None, max_length=64)
    device_model: str | None = Field(None, max_length=64)
    room_id: int | None = None
    cabinet: str | None = Field(None, max_length=32)
    u_position: str | None = Field(None, max_length=32)
    asset_level: str | None = Field(None, max_length=32)
    remark: str | None = Field(None, max_length=500)
    # 认领登记键（mode=claim）
    claim_key: str | None = Field(None, max_length=128)
    # 认领兜底信息（发现记录预填，便于写入弱关联）
    discovery_source_code: str | None = Field(None, max_length=8)
    discovery_source_table: str | None = Field(None, max_length=64)
    discovery_source_record_id: str | None = Field(None, max_length=128)
    # 编辑时必传
    version: int | None = None
    change_reason: str | None = Field(None, max_length=200)


class SystemIn(BaseModel):
    """信息系统新增/编辑请求体（V7 §4.9.3）。"""

    system_name: str = Field(..., min_length=2, max_length=64)
    system_code: str | None = Field(None, max_length=32)
    category_l1: str | None = Field(None, max_length=32)
    category_l2: str | None = Field(None, max_length=64)
    project_year: int | None = Field(None, ge=1900, le=2100)
    system_type: str | None = Field(None, max_length=16)
    mlps_level: str | None = Field(None, max_length=8)
    is_critical_infra: bool = False
    mlps_record_no: str | None = Field(None, max_length=64)
    mlps_eval_year: int | None = Field(None, ge=1900, le=2100)
    access_urls: list[str] = Field(default_factory=list)
    deploy_env: str | None = Field("PROD", max_length=16)
    net_sec_org_id: int | None = None
    net_sec_owner: str | None = Field(None, max_length=32)
    net_sec_phone: str | None = Field(None, max_length=24)
    net_sec_mobile: str | None = Field(None, max_length=24)
    net_sec_email: str | None = Field(None, max_length=64)
    biz_org_id: int | None = None
    biz_owner: str | None = Field(None, max_length=32)
    biz_owner_contact: str | None = Field(None, max_length=24)
    ops_org_id: int | None = None
    ops_org_ext: str | None = Field(None, max_length=128)
    ops_owner: str | None = Field(None, max_length=32)
    ops_owner_contact: str | None = Field(None, max_length=24)
    maintain_org_id: int | None = None
    maintain_owner: str | None = Field(None, max_length=32)
    developer_name: str | None = Field(None, max_length=128)
    developer_contact: str | None = Field(None, max_length=32)
    developer_phone: str | None = Field(None, max_length=24)
    remark: str | None = Field(None, max_length=500)
    version: int | None = None
    # 业务方维护口径补充的字段（批量导入会写入；编辑时只有请求里带了才更新）
    system_status: str | None = Field(None, max_length=16)
    deploy_location: str | None = Field(None, max_length=64)
    mlps_name: str | None = Field(None, max_length=128)
    mlps_evaluated: str | None = Field(None, max_length=16)
    maintain_groups: list[dict] | None = None


class RelationIn(BaseModel):
    """资产↔系统关联请求体。"""

    asset_code: str | None = None
    asset_id: int | None = None
    subsystem_id: int | None = None
    port: int | None = Field(None, ge=1, le=65535)
    deploy_env: str | None = None
    is_primary: bool = False


class ClaimIn(BaseModel):
    discovery_key: str = Field(..., max_length=128)
    version: int | None = None


class BatchMarkIn(BaseModel):
    keys: list[str] = Field(..., min_length=1, max_length=1000)
    risk: str | None = Field(None, pattern="^(HIGH|MEDIUM|LOW|NONE)$")
    owner_org_id: int | None = None
    reason: str = Field(..., min_length=2, max_length=200)


class OrderActionIn(BaseModel):
    version: int | None = None
    comment: str | None = Field(None, max_length=200)
    reason: str | None = Field(None, max_length=200)


class BatchApproveIn(BaseModel):
    orders: list[dict] = Field(default_factory=list)


class OutboundApplyIn(BaseModel):
    asset_code: str
    reason_type: str = Field(..., pattern="^(OFFLINE|RELOCATE|SCRAP|OTHER)$")
    reason: str = Field(..., min_length=5, max_length=200)


def _validate_asset_payload(
    db: Session,
    body: AssetIn,
    current: User,
    *,
    exclude_id: int | None = None,
    partial: bool = False,
) -> dict:
    """校验并归一单资产入参，返回落库字段。

    ``partial=True`` 用于编辑：只返回请求体中显式提供的字段（必填四项除外），
    未提供的可选字段不参与落库，避免把调用方未覆盖的字段置空。
    """
    name = (body.asset_name or "").strip()
    if not (2 <= len(name) <= 64):
        raise _err(422, "资产名称需 2–64 个字符")
    ip = _validate_ipv4(body.ip)
    code = _category_code(body.category_l1)
    if code not in CATEGORY_LABELS:
        raise _err(422, "资产类别不合法")

    # 所属单位：必须存在、启用且在数据范围内
    org_id = resolve_write_org_node(db, current, body.org_node_id, resource_label="资产")
    node = db.query(OrgNode).filter(OrgNode.id == org_id).first()
    if node is None or node.status != "active":
        raise _err(422, "所属单位已失效，请重新选择")

    # IP 在非退库台账内唯一
    dup = (
        db.query(DepartmentAsset)
        .filter(
            DepartmentAsset.ip == ip,
            DepartmentAsset.lifecycle_status != "OUT_OF_USE",
        )
    )
    if exclude_id:
        dup = dup.filter(DepartmentAsset.id != exclude_id)
    exists = dup.first()
    if exists:
        raise _err(409, f"该 IP 已在台账中存在（{exists.asset_code or exists.id}）")

    fields = {
        "asset_name": name,
        "ip": ip,
        "org_node_id": org_id,
        "category_l1": code,
        "category_l2": _clean(body.category_l2),
        "ip_external": _clean(body.ip_external),
        "ip_internal": _clean(body.ip_internal),
        "mac": _clean(body.mac).upper().replace("-", ":") if _clean(body.mac) else None,
        "deploy_env": (body.deploy_env or "PROD").upper(),
        "app_name": _clean(body.app_name),
        "web_app": _clean(body.web_app),
        "domains": [d.strip().lower() for d in (body.domains or []) if d and d.strip()],
        "frontend_url": _clean(body.frontend_url),
        "backend_url": _clean(body.backend_url),
        "database_name": _clean(body.database_name),
        "os_name": _clean(body.os_name),
        "ops_group": _clean(body.ops_group),
        "net_sec_org_id": body.net_sec_org_id or org_id,
        "security_owner": _clean(body.security_owner),
        "security_owner_phone": _clean(body.security_owner_phone),
        "app_ops_dept": _clean(body.app_ops_dept),
        "app_ops_owner": _clean(body.app_ops_owner),
        "app_ops_owner_phone": _clean(body.app_ops_owner_phone),
        "biz_owner": _clean(body.biz_owner),
        "biz_owner_phone": _clean(body.biz_owner_phone),
        "ops_owner": _clean(body.ops_owner),
        "ops_owner_phone": _clean(body.ops_owner_phone),
        "middleware_ops_dept": _clean(body.middleware_ops_dept),
        "db_ops_dept": _clean(body.db_ops_dept),
        "system_ops_dept": _clean(body.system_ops_dept),
        "maintain_owner": _clean(body.maintain_owner),
        "developer_name": _clean(body.developer_name),
        "developer_contact": _clean(body.developer_contact),
        "developer_phone": _clean(body.developer_phone),
        "device_vendor": _clean(body.device_vendor),
        "device_model": _clean(body.device_model),
        "room_id": body.room_id,
        "cabinet": _clean(body.cabinet),
        "u_position": _clean(body.u_position),
        "asset_level": _clean(body.asset_level),
        "remark": _clean(body.remark),
    }
    if partial:
        # 兼容 pydantic v2（model_fields_set）与 v1（__fields_set__）
        provided = set(getattr(body, "model_fields_set", None) or getattr(body, "__fields_set__", set()))
        always = {"asset_name", "ip", "org_node_id", "category_l1"}
        fields = {key: value for key, value in fields.items() if key in always or key in provided}
    return fields


def _sync_relations(db: Session, asset: DepartmentAsset, rows: list[SystemRelationIn], current: User) -> None:
    """重建资产↔系统关系并回写主系统与业务层（V7 §8.4 回写规则）。"""
    db.query(AssetSystemRel).filter(AssetSystemRel.asset_id == asset.id).delete()
    primary_system: BusinessSystem | None = None
    primary_rel: AssetSystemRel | None = None
    for row in rows:
        system = db.query(BusinessSystem).filter(BusinessSystem.id == row.system_id).first()
        if system is None or system.status != "ACTIVE":
            raise _err(422, f"信息系统不可用（id={row.system_id}）")
        rel = AssetSystemRel(
            asset_id=asset.id,
            system_id=row.system_id,
            subsystem_id=row.subsystem_id,
            deploy_env=row.deploy_env or asset.deploy_env,
            port=row.port,
            app_ops_org_id=row.app_ops_org_id,
            ops_owner=row.ops_owner,
            is_primary=bool(row.is_primary),
            relation_source="ENTRY",
            created_by=current.id,
        )
        db.add(rel)
        if rel.is_primary:
            if primary_rel is not None:
                raise _err(422, "每个资产至多一个主系统")
            primary_rel = rel
            primary_system = system
    if primary_system is None and rows:
        # 未指定主系统时取第一条
        first = db.query(BusinessSystem).filter(BusinessSystem.id == rows[0].system_id).first()
        if first is not None:
            rel = (
                db.query(AssetSystemRel)
                .filter(
                    AssetSystemRel.asset_id == asset.id,
                    AssetSystemRel.system_id == first.id,
                )
                .first()
            )
            if rel is not None and primary_rel is None:
                rel.is_primary = True
                primary_rel = rel
                primary_system = first
    asset.system_id = primary_system.id if primary_system else None
    asset.system_name = primary_system.system_name if primary_system else None
    # 子系统以主关联的 subsystem_id 为准回写，避免编辑保存时把既有子系统清空
    primary_sub_name = None
    if primary_rel is not None and primary_rel.subsystem_id:
        sub_row = (
            db.query(BusinessSubsystem)
            .filter(BusinessSubsystem.id == primary_rel.subsystem_id)
            .first()
        )
        primary_sub_name = sub_row.subsystem_name if sub_row else None
    asset.subsystem_id = primary_rel.subsystem_id if primary_rel is not None else None
    asset.subsystem_name = primary_sub_name
    asset.layer_business = bool(rows)


def _sync_tags(db: Session, asset: DepartmentAsset, tag_codes: list[str], current: User, reason: str | None = None) -> None:
    """重建资产标签（每维最多一个），写 TAG_CHANGE 流水。"""
    if tag_codes is None:
        return
    old = {
        rel.dimension_code: tag
        for rel, tag in db.query(AssetTagRel, AssetTagDict)
        .join(AssetTagDict, AssetTagDict.id == AssetTagRel.tag_id)
        .filter(AssetTagRel.asset_id == asset.id)
        .all()
    }
    db.query(AssetTagRel).filter(AssetTagRel.asset_id == asset.id).delete()
    db.flush()
    for code in tag_codes:
        tag = db.query(AssetTagDict).filter(AssetTagDict.tag_code == code).first()
        if tag is None or tag.status != "ACTIVE":
            continue
        if tag.dimension_code == "ASSET_SUBTYPE":
            category = (asset.category_l1 or "").upper()
            if tag.applicable_category == "TERMINAL" and category != "TERMINAL":
                raise _err(422, "终端子类标签仅适用于终端资产")
            if tag.applicable_category == "IOT" and category != "IOT":
                raise _err(422, "物联网子类标签仅适用于物联网设备")
        db.add(
            AssetTagRel(
                asset_id=asset.id,
                tag_id=tag.id,
                dimension_code=tag.dimension_code,
                created_by=current.id,
            )
        )
        previous = old.get(tag.dimension_code)
        if previous is None or previous.tag_code != tag.tag_code:
            _write_change(
                db,
                entity_type="TAG",
                entity_id=asset.id,
                asset_id=asset.id,
                change_type="TAG_CHANGE",
                field_name=tag.dimension_code,
                before_value=previous.tag_name if previous else None,
                after_value=tag.tag_name,
                current=current,
                reason=reason or "录入/编辑保存",
            )


def _sync_endpoints(db: Session, asset: DepartmentAsset, rows: list[ApiEndpointIn]) -> None:
    from app.models.asset_v7 import AssetApiEndpoint

    db.query(AssetApiEndpoint).filter(AssetApiEndpoint.asset_id == asset.id).delete()
    for row in rows:
        db.add(
            AssetApiEndpoint(
                asset_id=asset.id,
                api_name=_clean(row.api_name),
                api_purpose=_clean(row.api_purpose),
                api_address=_clean(row.api_address),
                port=row.port,
            )
        )


def _apply_claim(db: Session, asset: DepartmentAsset, body: AssetIn, current: User) -> None:
    """认领登记：回填认领记录并写 CLAIMED 弱关联（V7 §8.5）。"""
    key = _clean(body.claim_key)
    if not key:
        return
    mark = _upsert_discovery_mark(db, key)
    if mark.ledger_asset_id:
        raise _err(409, "该发现记录已登记为真资产")
    mark.claim_status = "CLAIMED"
    mark.claimed_by = mark.claimed_by or current.id
    mark.claimed_at = mark.claimed_at or beijing_now()
    mark.ledger_asset_id = asset.id
    mark.registered_by = current.id
    mark.registered_at = beijing_now()
    mark.version = (mark.version or 1) + 1
    asset.claim_id = mark.id

    existing = (
        db.query(AssetDiscoveryLink)
        .filter(
            AssetDiscoveryLink.discovery_key == key,
            AssetDiscoveryLink.is_active.is_(True),
        )
        .first()
    )
    if existing is not None:
        existing.is_active = False
        existing.unlinked_at = beijing_now()
        db.flush()
    db.add(
        AssetDiscoveryLink(
            asset_id=asset.id,
            discovery_key=key,
            source_code=mark.source_code,
            source_table=mark.source_table,
            source_record_id=mark.source_record_id,
            match_type="CLAIMED",
            matched_ip=asset.ip,
            is_active=True,
            created_by=current.id,
        )
    )


def _auto_link_by_ip(db: Session, asset: DepartmentAsset, current: User) -> int:
    """入库确认时按主 IP 自动建立弱关联（V7 §8.5 自动匹配规则）。

    发现池五张主机表按 IP 精确匹配，命中则逐条写 ``IP_MATCH`` 链接。
    返回新建链接数。
    """
    from app.models.govcloud_asset import GovCloudBareMetal, GovCloudCloudHost
    from app.models.jiaotu_host import JiaotuHostAsset
    from app.models.qingteng_host import QingtengHostAsset
    from app.models.tianqing_endpoint import TianqingEndpointAsset

    matched = 0
    candidates: list[tuple[str, str, str, str]] = []
    # (source_code, source_table, source_record_id, ip)
    qt = db.query(QingtengHostAsset.source_id).filter(
        QingtengHostAsset.display_ip == asset.ip
    ).limit(20).all()
    candidates += [("QT", "qingteng_hosts", str(r[0]), asset.ip) for r in qt]
    jt = db.query(JiaotuHostAsset.source_id).filter(
        JiaotuHostAsset.intranet_ip == asset.ip
    ).limit(20).all()
    candidates += [("JT", "jiaotu_hosts", str(r[0]), asset.ip) for r in jt]
    tq = db.query(TianqingEndpointAsset.source_id).filter(
        TianqingEndpointAsset.ip == asset.ip
    ).limit(20).all()
    candidates += [("TQ", "tianqing_endpoints", str(r[0]), asset.ip) for r in tq]
    gc = db.query(GovCloudCloudHost.source_id).filter(
        GovCloudCloudHost.ip_address == asset.ip
    ).limit(20).all()
    candidates += [("GC", "govcloud_cloud_hosts", str(r[0]), asset.ip) for r in gc]
    gm = db.query(GovCloudBareMetal.source_id).filter(
        GovCloudBareMetal.ip_address == asset.ip
    ).limit(20).all()
    candidates += [("GC", "govcloud_bare_metals", str(r[0]), asset.ip) for r in gm]

    for source_code, table, record_id, ip in candidates:
        key = f"{source_code}:{record_id}"
        exists = (
            db.query(AssetDiscoveryLink)
            .filter(
                AssetDiscoveryLink.discovery_key == key,
                AssetDiscoveryLink.is_active.is_(True),
            )
            .first()
        )
        if exists is not None:
            continue
        db.add(
            AssetDiscoveryLink(
                asset_id=asset.id,
                discovery_key=key,
                source_code=source_code,
                source_table=table,
                source_record_id=record_id,
                match_type="IP_MATCH",
                matched_ip=ip,
                is_active=True,
                created_by=current.id,
            )
        )
        matched += 1
    return matched


@router.post("/ledger", status_code=201, dependencies=[Depends(require_permission("asset_list", "edit"))])
def create_asset(
    body: AssetIn,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """单资产提交 / 认领登记（V7 API-A04、§8.10 写路径）。

    事务：校验 → 生成 asset_code → 插入资产（待入库）→ 入库单 →
    关联/标签/API 端点 → 字段流水 → 认领回填 → 审计。
    """
    fields = _validate_asset_payload(db, body, current)
    inbound_mode = "CLAIM" if _clean(body.claim_key) else "MANUAL"
    try:
        asset = DepartmentAsset(
            **fields,
            lifecycle_status="PENDING_INBOUND",
            review_status="PENDING",
            inbound_mode=inbound_mode,
            version=1,
            created_by=current.id,
            updated_by=current.id,
            layer_business=bool(body.systems),
        )
        db.add(asset)
        db.flush()
        # 资产编号（唯一索引冲突时重试一次）
        for attempt in range(3):
            code = _next_asset_code(db)
            clash = (
                db.query(DepartmentAsset)
                .filter(DepartmentAsset.asset_code == code)
                .first()
            )
            if clash is None:
                asset.asset_code = code
                break
            if attempt == 2:
                raise _err(409, "资产编号生成冲突，请重试")
        db.flush()

        _sync_relations(db, asset, body.systems, current)
        _sync_tags(db, asset, body.tags, current)
        _sync_endpoints(db, asset, body.api_endpoints)
        _apply_claim(db, asset, body, current)

        order = AssetLifecycleOrder(
            order_no=_next_order_no(db, "INBOUND"),
            order_type="INBOUND",
            asset_id=asset.id,
            status="PENDING",
            applicant_id=current.id,
            applied_at=beijing_now(),
            version=1,
        )
        db.add(order)
        _write_change(
            db,
            entity_type="ASSET",
            entity_id=asset.id,
            asset_id=asset.id,
            change_type="CREATE",
            field_name="*",
            before_value=None,
            after_value=f"资产 {asset.asset_code} 创建（{INBOUND_MODE_LABELS.get(inbound_mode)}）",
            current=current,
        )
        _audit(
            db,
            current,
            "create",
            "department_asset",
            asset.asset_code or str(asset.id),
            {"inbound_mode": inbound_mode, "ip": asset.ip},
        )
        db.commit()
        db.refresh(asset)
        return {
            "asset_code": asset.asset_code,
            "asset_id": asset.id,
            "order_no": order.order_no,
            "lifecycle_status": asset.lifecycle_status,
            "review_status": asset.review_status,
        }
    except ApiError:
        db.rollback()
        raise
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        raise _err(500, f"提交失败，已回滚：{exc}") from exc


@router.put(
    "/ledger/{asset_code}",
    dependencies=[Depends(require_permission("asset_list", "edit"))],
)
def update_asset(
    asset_code: str,
    body: AssetIn,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """编辑真资产（V7 API-A05）。乐观锁 + 字段级流水。"""
    asset = (
        db.query(DepartmentAsset)
        .filter(DepartmentAsset.asset_code == asset_code)
        .first()
    )
    if asset is None or not assert_in_scope(asset.org_node_id, resolve_org_scope(db, current)):
        raise _err(404, "资产不存在或无权查看")
    if asset.lifecycle_status == "OUT_OF_USE":
        raise _err(409, "已退库资产不可编辑")
    pending = _pending_outbound_map(db, [asset.id])
    if int(asset.id) in pending:
        raise _err(409, "退库审批中，暂不可编辑")
    if body.version is not None and int(body.version) != int(asset.version or 1):
        raise _err(409, "数据已被其他操作修改，请刷新")

    fields = _validate_asset_payload(db, body, current, exclude_id=asset.id, partial=True)
    provided = set(getattr(body, "model_fields_set", None) or getattr(body, "__fields_set__", set()))
    changed: list[tuple[str, Any, Any]] = []
    for key, value in fields.items():
        before = getattr(asset, key)
        if isinstance(before, list) and isinstance(value, list):
            if sorted(map(str, before)) == sorted(map(str, value)):
                continue
        if before != value:
            changed.append((key, before, value))
            setattr(asset, key, value)
    try:
        # 仅当请求体显式提供关联列表时才重建，避免编辑接口调用方未传时误清空既有数据
        if "systems" in provided:
            _sync_relations(db, asset, body.systems, current)
        if "tags" in provided:
            _sync_tags(db, asset, body.tags, current, reason=body.change_reason)
        if "api_endpoints" in provided:
            _sync_endpoints(db, asset, body.api_endpoints)
        for key, before, value in changed:
            _write_change(
                db,
                entity_type="ASSET",
                entity_id=asset.id,
                asset_id=asset.id,
                change_type="UPDATE",
                field_name=key,
                before_value=before,
                after_value=value,
                current=current,
                reason=body.change_reason,
            )
        asset.version = int(asset.version or 1) + 1
        asset.updated_by = current.id
        _audit(db, current, "update", "department_asset", asset_code, {"fields": [c[0] for c in changed]})
        db.commit()
        db.refresh(asset)
        return {"asset_code": asset.asset_code, "version": asset.version}
    except ApiError:
        db.rollback()
        raise
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        raise _err(500, f"保存失败，已回滚：{exc}") from exc


# ============ 信息系统 ============

def _serialize_system(system: BusinessSystem, org_names: dict[int, str], asset_count: int) -> dict:
    return {
        "id": system.id,
        "system_code": system.system_code,
        "system_name": system.system_name,
        "category_l1": system.category_l1,
        "category_l2": system.category_l2,
        "project_year": system.project_year,
        "system_type": system.system_type,
        "mlps_level": system.mlps_level,
        "is_critical_infra": system.is_critical_infra,
        "mlps_record_no": system.mlps_record_no,
        "mlps_eval_year": system.mlps_eval_year,
        "access_urls": system.access_urls or [],
        "deploy_env": system.deploy_env,
        "net_sec_org_id": system.net_sec_org_id,
        "net_sec_org_name": org_names.get(int(system.net_sec_org_id)) if system.net_sec_org_id else None,
        "net_sec_owner": system.net_sec_owner,
        "biz_owner": system.biz_owner,
        "ops_owner": system.ops_owner,
        "developer_name": system.developer_name,
        "source_type": system.source_type,
        "status": system.status,
        "asset_count": asset_count,
        "remark": system.remark,
        "system_status": system.system_status,
        "deploy_location": system.deploy_location,
        "mlps_name": system.mlps_name,
        "mlps_evaluated": system.mlps_evaluated,
        "maintain_groups": system.maintain_groups or [],
        "updated_at": to_beijing_iso(system.updated_at),
        "version": system.version,
    }


@router.get("/systems", dependencies=[Depends(require_permission("asset_list", "view"))])
def list_systems(
    keyword: str = Query("", max_length=64),
    category_l1: str | None = Query(None),
    mlps_level: str | None = Query(None),
    source_type: str | None = Query(None),
    status: str = Query("ACTIVE"),
    incomplete: bool = Query(False),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
) -> dict:
    """信息系统列表（V7 §4.9.2）。"""
    query = db.query(BusinessSystem)
    if status and status.upper() != "ALL":
        query = query.filter(BusinessSystem.status == status.upper())
    if keyword:
        like = f"%{keyword.strip()}%"
        query = query.filter(
            or_(
                BusinessSystem.system_name.ilike(like),
                BusinessSystem.system_code.ilike(like),
            )
        )
    if category_l1:
        query = query.filter(BusinessSystem.category_l1 == category_l1)
    if mlps_level:
        if mlps_level.upper() == "NONE":
            query = query.filter(BusinessSystem.mlps_level.is_(None))
        else:
            query = query.filter(BusinessSystem.mlps_level == mlps_level)
    if source_type:
        query = query.filter(BusinessSystem.source_type == source_type.upper())
    if incomplete:
        query = query.filter(
            or_(
                BusinessSystem.mlps_level.is_(None),
                BusinessSystem.net_sec_org_id.is_(None),
                BusinessSystem.category_l1.is_(None),
            )
        )
    total = query.order_by(None).count()
    rows = (
        query.order_by(BusinessSystem.updated_at.desc(), BusinessSystem.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    counts = dict(
        db.query(AssetSystemRel.system_id, func.count(AssetSystemRel.id))
        .filter(AssetSystemRel.system_id.in_([r.id for r in rows]))
        .group_by(AssetSystemRel.system_id)
        .all()
    ) if rows else {}
    org_names = org_name_map(db, [r.net_sec_org_id for r in rows])
    return {
        "items": [
            _serialize_system(r, org_names, int(counts.get(r.id, 0))) for r in rows
        ],
        "total": total,
        "page": page,
        "size": page_size,
    }


@router.get("/systems/{system_id}", dependencies=[Depends(require_permission("asset_list", "view"))])
def system_detail(
    system_id: int,
    db: Session = Depends(get_db),
) -> dict:
    """信息系统详情（含关联资产）。"""
    system = db.query(BusinessSystem).filter(BusinessSystem.id == system_id).first()
    if system is None:
        raise _err(404, "信息系统不存在")
    org_names = org_name_map(db, [system.net_sec_org_id, system.biz_org_id, system.ops_org_id])
    rels = (
        db.query(AssetSystemRel, DepartmentAsset)
        .join(DepartmentAsset, DepartmentAsset.id == AssetSystemRel.asset_id)
        .filter(AssetSystemRel.system_id == system_id)
        .all()
    )
    subs = (
        db.query(BusinessSubsystem)
        .filter(BusinessSubsystem.system_id == system_id)
        .order_by(BusinessSubsystem.id)
        .all()
    )
    return {
        "system": _serialize_system(system, org_names, len(rels)),
        "assets": [
            {
                "rel_id": rel.id,
                "asset_id": asset.id,
                "asset_code": asset.asset_code,
                "asset_name": asset.asset_name,
                "ip": asset.ip,
                "category_l1": asset.category_l1,
                "category_l1_name": _category_name(asset.category_l1),
                "deploy_env": asset.deploy_env,
                "port": rel.port,
                "is_primary": rel.is_primary,
                "relation_source": rel.relation_source,
            }
            for rel, asset in rels
        ],
        "subsystems": [
            {
                "id": s.id,
                "subsystem_code": s.subsystem_code,
                "subsystem_name": s.subsystem_name,
                "owner_name": s.owner_name,
                "status": s.status,
            }
            for s in subs
        ],
    }


@router.post("/systems", status_code=201, dependencies=[Depends(require_permission("asset_list", "edit"))])
def create_system(
    body: SystemIn,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """新增信息系统（V7 API-A09）。名称唯一、编码自动生成。"""
    name = (body.system_name or "").strip()
    if body.project_year and body.project_year > datetime.now().year:
        raise _err(422, "立项年份不得晚于当前年份")
    dup = (
        db.query(BusinessSystem)
        .filter(
            func.lower(func.btrim(BusinessSystem.system_name)) == name.lower(),
            BusinessSystem.status != "MERGED",
        )
        .first()
    )
    if dup is not None:
        raise _err(409, f"系统名称已存在（{dup.system_code or dup.id}），可编辑或申请合并")
    code = _clean(body.system_code) or _next_system_code(db)
    system = BusinessSystem(
        system_code=code,
        system_name=name,
        category_l1=_clean(body.category_l1),
        category_l2=_clean(body.category_l2),
        project_year=body.project_year,
        system_type=_clean(body.system_type),
        mlps_level=_clean(body.mlps_level),
        is_critical_infra=bool(body.is_critical_infra),
        mlps_record_no=_clean(body.mlps_record_no),
        mlps_eval_year=body.mlps_eval_year,
        access_urls=[u.strip().lower() for u in (body.access_urls or []) if u.strip()],
        deploy_env=(body.deploy_env or "PROD").upper(),
        net_sec_org_id=body.net_sec_org_id,
        net_sec_owner=_clean(body.net_sec_owner),
        net_sec_phone=_clean(body.net_sec_phone),
        net_sec_mobile=_clean(body.net_sec_mobile),
        net_sec_email=_clean(body.net_sec_email),
        biz_org_id=body.biz_org_id,
        biz_owner=_clean(body.biz_owner),
        biz_owner_contact=_clean(body.biz_owner_contact),
        ops_org_id=body.ops_org_id,
        ops_org_ext=_clean(body.ops_org_ext),
        ops_owner=_clean(body.ops_owner),
        ops_owner_contact=_clean(body.ops_owner_contact),
        maintain_org_id=body.maintain_org_id,
        maintain_owner=_clean(body.maintain_owner),
        developer_name=_clean(body.developer_name),
        developer_contact=_clean(body.developer_contact),
        developer_phone=_clean(body.developer_phone),
        system_status=_clean(body.system_status),
        deploy_location=_clean(body.deploy_location),
        mlps_name=_clean(body.mlps_name),
        mlps_evaluated=_clean(body.mlps_evaluated),
        maintain_groups=body.maintain_groups or None,
        source_type="MANUAL",
        status="ACTIVE",
        remark=_clean(body.remark),
        version=1,
        created_by=current.id,
        updated_by=current.id,
    )
    try:
        db.add(system)
        db.flush()
        _write_change(
            db,
            entity_type="SYSTEM",
            entity_id=system.id,
            asset_id=None,
            change_type="CREATE",
            field_name="*",
            before_value=None,
            after_value=f"系统 {system.system_name} 创建",
            current=current,
        )
        _audit(db, current, "create", "business_system", str(system.id), {"name": name})
        db.commit()
        db.refresh(system)
        return {"id": system.id, "system_code": system.system_code}
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        raise _err(500, f"保存失败：{exc}") from exc


@router.put("/systems/{system_id}", dependencies=[Depends(require_permission("asset_list", "edit"))])
def update_system(
    system_id: int,
    body: SystemIn,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """编辑信息系统（V7 API-A09）。"""
    system = db.query(BusinessSystem).filter(BusinessSystem.id == system_id).first()
    if system is None:
        raise _err(404, "信息系统不存在")
    if body.version is not None and int(body.version) != int(system.version or 1):
        raise _err(409, "数据已被其他操作修改，请刷新")
    name = (body.system_name or "").strip()
    dup = (
        db.query(BusinessSystem)
        .filter(
            func.lower(func.btrim(BusinessSystem.system_name)) == name.lower(),
            BusinessSystem.id != system_id,
            BusinessSystem.status != "MERGED",
        )
        .first()
    )
    if dup is not None:
        raise _err(409, "系统名称已被其他系统使用")
    updates = {
        "system_name": name,
        "category_l1": _clean(body.category_l1),
        "category_l2": _clean(body.category_l2),
        "project_year": body.project_year,
        "system_type": _clean(body.system_type),
        "mlps_level": _clean(body.mlps_level),
        "is_critical_infra": bool(body.is_critical_infra),
        "mlps_record_no": _clean(body.mlps_record_no),
        "mlps_eval_year": body.mlps_eval_year,
        "deploy_env": (body.deploy_env or "PROD").upper(),
        "net_sec_org_id": body.net_sec_org_id,
        "net_sec_owner": _clean(body.net_sec_owner),
        "net_sec_phone": _clean(body.net_sec_phone),
        "net_sec_mobile": _clean(body.net_sec_mobile),
        "net_sec_email": _clean(body.net_sec_email),
        "biz_org_id": body.biz_org_id,
        "biz_owner": _clean(body.biz_owner),
        "biz_owner_contact": _clean(body.biz_owner_contact),
        "ops_org_id": body.ops_org_id,
        "ops_org_ext": _clean(body.ops_org_ext),
        "ops_owner": _clean(body.ops_owner),
        "ops_owner_contact": _clean(body.ops_owner_contact),
        "maintain_org_id": body.maintain_org_id,
        "maintain_owner": _clean(body.maintain_owner),
        "developer_name": _clean(body.developer_name),
        "developer_contact": _clean(body.developer_contact),
        "developer_phone": _clean(body.developer_phone),
        "remark": _clean(body.remark),
    }
    # 这些字段前端表单暂未提供：请求里带了才更新，避免把导入的值清空
    for key in ("system_status", "deploy_location", "mlps_name", "mlps_evaluated"):
        if getattr(body, key) is not None:
            updates[key] = _clean(getattr(body, key))
    if body.maintain_groups:
        updates["maintain_groups"] = body.maintain_groups
    try:
        for key, value in updates.items():
            before = getattr(system, key)
            if before != value:
                setattr(system, key, value)
                _write_change(
                    db,
                    entity_type="SYSTEM",
                    entity_id=system.id,
                    asset_id=None,
                    change_type="UPDATE",
                    field_name=key,
                    before_value=before,
                    after_value=value,
                    current=current,
                )
        system.version = int(system.version or 1) + 1
        system.updated_by = current.id
        _audit(db, current, "update", "business_system", str(system.id), {})
        db.commit()
        return {"id": system.id, "version": system.version}
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        raise _err(500, f"保存失败：{exc}") from exc


@router.post(
    "/systems/{system_id}/relations",
    status_code=201,
    dependencies=[Depends(require_permission("asset_list", "edit"))],
)
def add_system_relation(
    system_id: int,
    body: RelationIn,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """关联资产到信息系统（V7 API-A11）。"""
    system = db.query(BusinessSystem).filter(BusinessSystem.id == system_id).first()
    if system is None or system.status != "ACTIVE":
        raise _err(404, "信息系统不存在或已停用")
    asset = None
    if body.asset_code:
        asset = (
            db.query(DepartmentAsset)
            .filter(DepartmentAsset.asset_code == body.asset_code)
            .first()
        )
    elif body.asset_id:
        asset = db.query(DepartmentAsset).filter(DepartmentAsset.id == body.asset_id).first()
    if asset is None:
        raise _err(404, "资产不存在")
    if asset.lifecycle_status != "IN_USE":
        raise _err(409, "只能关联已入库资产")
    if not assert_in_scope(asset.org_node_id, resolve_org_scope(db, current)):
        raise _err(404, "资产不存在")
    exists = (
        db.query(AssetSystemRel)
        .filter(
            AssetSystemRel.asset_id == asset.id,
            AssetSystemRel.system_id == system_id,
        )
        .first()
    )
    if exists is not None:
        raise _err(409, "该资产已关联此系统")
    if body.is_primary:
        db.query(AssetSystemRel).filter(
            AssetSystemRel.asset_id == asset.id, AssetSystemRel.is_primary.is_(True)
        ).update({"is_primary": False})
    rel = AssetSystemRel(
        asset_id=asset.id,
        system_id=system_id,
        subsystem_id=body.subsystem_id,
        deploy_env=body.deploy_env or asset.deploy_env,
        port=body.port,
        is_primary=bool(body.is_primary),
        relation_source="MANUAL",
        created_by=current.id,
    )
    db.add(rel)
    if body.is_primary:
        asset.system_id = system.id
        asset.system_name = system.system_name
    asset.layer_business = True
    _write_change(
        db,
        entity_type="RELATION",
        entity_id=asset.id,
        asset_id=asset.id,
        change_type="RELATION",
        field_name="system_id",
        before_value=None,
        after_value=system.system_name,
        current=current,
    )
    _audit(db, current, "create", "asset_system_rel", str(rel.id), {"system_id": system_id})
    db.commit()
    return {"rel_id": rel.id}


@router.delete(
    "/relations/{rel_id}",
    dependencies=[Depends(require_permission("asset_list", "edit"))],
)
def delete_system_relation(
    rel_id: int,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """移除资产与系统的关联（V7 API-A11）。"""
    rel = db.query(AssetSystemRel).filter(AssetSystemRel.id == rel_id).first()
    if rel is None:
        raise _err(404, "关联不存在")
    asset = db.query(DepartmentAsset).filter(DepartmentAsset.id == rel.asset_id).first()
    if asset is None:
        raise _err(404, "资产不存在")
    # 数据权限：关联所属资产必须在调用人范围内，避免越权改他人资产的系统归属
    if not assert_in_scope(asset.org_node_id, resolve_org_scope(db, current)):
        raise _err(404, "资产不存在或无权操作")
    system = db.query(BusinessSystem).filter(BusinessSystem.id == rel.system_id).first()
    db.delete(rel)
    db.flush()
    remaining = (
        db.query(AssetSystemRel)
        .filter(AssetSystemRel.asset_id == asset.id)
        .order_by(AssetSystemRel.is_primary.desc(), AssetSystemRel.id)
        .first()
    )
    if remaining is not None:
        remaining.is_primary = True
        next_system = (
            db.query(BusinessSystem).filter(BusinessSystem.id == remaining.system_id).first()
        )
        asset.system_id = next_system.id if next_system else None
        asset.system_name = next_system.system_name if next_system else None
    else:
        asset.system_id = None
        asset.system_name = None
    asset.layer_business = remaining is not None
    _write_change(
        db,
        entity_type="RELATION",
        entity_id=asset.id,
        asset_id=asset.id,
        change_type="RELATION",
        field_name="system_id",
        before_value=system.system_name if system else None,
        after_value=asset.system_name,
        current=current,
    )
    db.commit()
    return {"ok": True, "asset_code": asset.asset_code, "system_id": asset.system_id}


# ============ 发现池与认领标记 ============

DISCOVERY_SOURCE_LABELS: dict[str, str] = {
    "QT": "青藤万相",
    "JT": "椒图云锁",
    "TQ": "奇安信天擎",
    "GC": "综合运管",
    "FY": "内网测绘",
}
DISCOVERY_ASSET_TYPE_LABELS: dict[str, str] = {
    "host": "主机",
    "terminal": "终端",
    "ip": "IP 资产",
}
DISCOVERY_CLAIM_LABELS: dict[str, str] = {
    "UNCLAIMED": "待认领",
    "CLAIMED": "已认领",
    "REGISTERED": "已入库",
    "OUT_OF_USE": "已退库",
}
DISCOVERY_CLAIM_FILTERS: dict[str, str] = {
    "unclaimed": "UNCLAIMED",
    "claimed": "CLAIMED",
    "registered": "REGISTERED",
    "out_of_use": "OUT_OF_USE",
    "all": "",
}
# 兼容来源编码（QT 等）与 asset_center 的完整来源名（qingteng 等）
DISCOVERY_SOURCE_ALIASES: dict[str, str] = {
    "QT": "QT", "QINGTENG": "QT",
    "JT": "JT", "JIAOTU": "JT",
    "TQ": "TQ", "TIANQING": "TQ",
    "GC": "GC", "CLOUD_HOST": "GC", "BARE_METAL": "GC",
    "FY": "FY", "INTRANET_MAPPING": "FY",
}
_DISCOVERY_KEY_RE = re.compile(r"^([A-Za-z_]+):(.+)$")


def _resolve_discovery_record(db: Session, discovery_key: str) -> dict | None:
    """解析发现键 ``{来源编码}:{来源记录ID}`` 并核验来源记录存在。"""
    text = (discovery_key or "").strip()
    matched = _DISCOVERY_KEY_RE.match(text)
    if not matched:
        return None
    prefix = matched.group(1).upper()
    record_id = matched.group(2).strip()
    code = DISCOVERY_SOURCE_ALIASES.get(prefix)
    if code is None or not record_id:
        return None
    from app.models.foeye3_host import Foeye3HostAsset
    from app.models.govcloud_asset import GovCloudBareMetal, GovCloudCloudHost
    from app.models.jiaotu_host import JiaotuHostAsset
    from app.models.qingteng_host import QingtengHostAsset
    from app.models.tianqing_endpoint import TianqingEndpointAsset

    record = None
    table = ""
    if code == "QT":
        record = db.query(QingtengHostAsset).filter(QingtengHostAsset.source_id == record_id).first()
        table = "qingteng_hosts"
    elif code == "JT":
        record = db.query(JiaotuHostAsset).filter(JiaotuHostAsset.source_id == record_id).first()
        table = "jiaotu_hosts"
    elif code == "TQ":
        record = (
            db.query(TianqingEndpointAsset)
            .filter(TianqingEndpointAsset.source_id == record_id)
            .first()
        )
        table = "tianqing_endpoints"
    elif code == "FY":
        record = db.query(Foeye3HostAsset).filter(Foeye3HostAsset.source_id == record_id).first()
        table = "foeye3_hosts"
    else:  # GC：云主机 / 裸金属（与 _auto_link_by_ip 的键空间保持一致）
        if prefix == "BARE_METAL":
            record = (
                db.query(GovCloudBareMetal)
                .filter(GovCloudBareMetal.source_id == record_id)
                .first()
            )
            table = "govcloud_bare_metals"
        if record is None:
            record = (
                db.query(GovCloudCloudHost)
                .filter(GovCloudCloudHost.source_id == record_id)
                .first()
            )
            table = "govcloud_cloud_hosts"
        if record is None:
            record = (
                db.query(GovCloudBareMetal)
                .filter(GovCloudBareMetal.source_id == record_id)
                .first()
            )
            table = "govcloud_bare_metals"
    if record is None:
        return None
    return {"source_code": code, "source_table": table, "source_record_id": record_id}


def _upsert_discovery_mark(db: Session, discovery_key: str) -> AssetDiscoveryMark:
    """按发现键取或建认领标记行（V7 §6.1 / API-A15：认领即 upsert）。"""
    key = (discovery_key or "").strip()
    mark = (
        db.query(AssetDiscoveryMark)
        .filter(AssetDiscoveryMark.discovery_key == key)
        .first()
    )
    if mark is not None:
        return mark
    resolved = _resolve_discovery_record(db, key)
    if resolved is None:
        raise _err(404, "发现记录不存在，请刷新待认领清单")
    mark = AssetDiscoveryMark(
        discovery_key=key,
        source_code=resolved["source_code"],
        source_table=resolved["source_table"],
        source_record_id=resolved["source_record_id"],
        version=1,
    )
    db.add(mark)
    db.flush()
    return mark


def _discovery_pool_subquery():
    """发现池统一视图：5 张主机表 + foeye3_hosts（不合并 IP，V7 §4.5）。"""
    from app.models.foeye3_host import Foeye3HostAsset
    from app.models.govcloud_asset import GovCloudBareMetal, GovCloudCloudHost
    from app.models.jiaotu_host import JiaotuHostAsset
    from app.models.qingteng_host import QingtengHostAsset
    from app.models.tianqing_endpoint import TianqingEndpointAsset

    def _bool_online(column):
        return case((column.is_(True), "online"), (column.is_(False), "offline"), else_="unknown")

    parts = [
        select(
            literal("QT").label("source_code"),
            literal("qingteng_hosts").label("source_table"),
            QingtengHostAsset.source_id.label("source_id"),
            QingtengHostAsset.hostname.label("host_name"),
            QingtengHostAsset.display_ip.label("ip"),
            QingtengHostAsset.platform.label("os_name"),
            case(
                (QingtengHostAsset.agent_status == 0, "online"),
                (QingtengHostAsset.agent_status.in_([1, 2]), "offline"),
                else_="unknown",
            ).label("online_status"),
            literal("host").label("asset_type"),
            QingtengHostAsset.updated_at.label("last_seen_at"),
        ).select_from(QingtengHostAsset),
        select(
            literal("JT").label("source_code"),
            literal("jiaotu_hosts").label("source_table"),
            JiaotuHostAsset.source_id.label("source_id"),
            JiaotuHostAsset.machine_name.label("host_name"),
            JiaotuHostAsset.intranet_ip.label("ip"),
            JiaotuHostAsset.os_name.label("os_name"),
            _bool_online(JiaotuHostAsset.online_status).label("online_status"),
            literal("host").label("asset_type"),
            JiaotuHostAsset.updated_at.label("last_seen_at"),
        ).select_from(JiaotuHostAsset),
        select(
            literal("TQ").label("source_code"),
            literal("tianqing_endpoints").label("source_table"),
            TianqingEndpointAsset.source_id.label("source_id"),
            TianqingEndpointAsset.computer_name.label("host_name"),
            TianqingEndpointAsset.ip.label("ip"),
            TianqingEndpointAsset.os_name.label("os_name"),
            _bool_online(TianqingEndpointAsset.online_status).label("online_status"),
            literal("terminal").label("asset_type"),
            TianqingEndpointAsset.updated_at.label("last_seen_at"),
        ).select_from(TianqingEndpointAsset),
        select(
            literal("GC").label("source_code"),
            literal("govcloud_cloud_hosts").label("source_table"),
            GovCloudCloudHost.source_id.label("source_id"),
            GovCloudCloudHost.instance_name.label("host_name"),
            GovCloudCloudHost.ip_address.label("ip"),
            GovCloudCloudHost.operating_system.label("os_name"),
            literal("unknown").label("online_status"),
            literal("host").label("asset_type"),
            GovCloudCloudHost.updated_at.label("last_seen_at"),
        ).select_from(GovCloudCloudHost),
        select(
            literal("GC").label("source_code"),
            literal("govcloud_bare_metals").label("source_table"),
            GovCloudBareMetal.source_id.label("source_id"),
            GovCloudBareMetal.instance_name.label("host_name"),
            GovCloudBareMetal.ip_address.label("ip"),
            GovCloudBareMetal.operating_system.label("os_name"),
            literal("unknown").label("online_status"),
            literal("host").label("asset_type"),
            GovCloudBareMetal.updated_at.label("last_seen_at"),
        ).select_from(GovCloudBareMetal),
        select(
            literal("FY").label("source_code"),
            literal("foeye3_hosts").label("source_table"),
            Foeye3HostAsset.source_id.label("source_id"),
            Foeye3HostAsset.hostname.label("host_name"),
            Foeye3HostAsset.ip.label("ip"),
            literal("").label("os_name"),
            case(
                (Foeye3HostAsset.state == 1, "online"),
                (Foeye3HostAsset.state == 0, "offline"),
                else_="unknown",
            ).label("online_status"),
            literal("ip").label("asset_type"),
            Foeye3HostAsset.updated_at.label("last_seen_at"),
        ).select_from(Foeye3HostAsset),
    ]
    return union_all(*parts).subquery("discovery_pool")


@router.get("/discovery/pool", dependencies=[Depends(require_permission("asset_list", "view"))])
def list_discovery_pool(
    keyword: str = Query("", max_length=64),
    source: str | None = Query(None),
    claim_status: str = Query("unclaimed"),
    risk: str | None = Query(None),
    asset_type: str | None = Query(None),
    online_status: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """待认领清单（V7 API-A13）：发现池记录 + 认领/入库状态派生。"""
    pool = _discovery_pool_subquery()
    key_expr = func.concat(pool.c.source_code, ":", pool.c.source_id)
    mark_alias = aliased(AssetDiscoveryMark)
    asset_alias = aliased(DepartmentAsset)
    ledger_lifecycle = asset_alias.lifecycle_status
    status_expr = case(
        (
            and_(
                mark_alias.ledger_asset_id.is_not(None),
                or_(ledger_lifecycle.is_(None), ledger_lifecycle != "OUT_OF_USE"),
            ),
            "REGISTERED",
        ),
        (
            and_(mark_alias.ledger_asset_id.is_not(None), ledger_lifecycle == "OUT_OF_USE"),
            "OUT_OF_USE",
        ),
        (mark_alias.claim_status == "CLAIMED", "CLAIMED"),
        else_="UNCLAIMED",
    )
    joined = pool.outerjoin(
        mark_alias, mark_alias.discovery_key == key_expr
    ).outerjoin(asset_alias, asset_alias.id == mark_alias.ledger_asset_id)
    stmt = select(
        pool.c.source_code,
        pool.c.source_table,
        pool.c.source_id,
        pool.c.host_name,
        pool.c.ip,
        pool.c.os_name,
        pool.c.online_status,
        pool.c.asset_type,
        pool.c.last_seen_at,
        mark_alias.risk_level.label("risk_level"),
        mark_alias.owner_org_id.label("owner_org_id"),
        mark_alias.ledger_asset_id.label("ledger_asset_id"),
        asset_alias.asset_code.label("ledger_asset_code"),
        ledger_lifecycle.label("ledger_lifecycle_status"),
        status_expr.label("pool_status"),
    ).select_from(joined)

    status_filter = DISCOVERY_CLAIM_FILTERS.get((claim_status or "unclaimed").lower())
    if status_filter:
        stmt = stmt.where(status_expr == status_filter)
    if source:
        code = DISCOVERY_SOURCE_ALIASES.get(str(source).upper())
        if code:
            stmt = stmt.where(pool.c.source_code == code)
    if asset_type:
        stmt = stmt.where(pool.c.asset_type == str(asset_type).lower())
    if online_status:
        stmt = stmt.where(pool.c.online_status == str(online_status).lower())
    if risk:
        risk_code = str(risk).upper()
        if risk_code == "NONE":
            stmt = stmt.where(mark_alias.risk_level.is_(None))
        elif risk_code in ("HIGH", "MEDIUM", "LOW"):
            stmt = stmt.where(mark_alias.risk_level == risk_code)
    if keyword and keyword.strip():
        like = f"%{keyword.strip()}%"
        stmt = stmt.where(
            or_(pool.c.ip.ilike(like), pool.c.host_name.ilike(like), key_expr.ilike(like))
        )

    total = int(db.execute(select(func.count()).select_from(stmt.subquery())).scalar() or 0)
    rows = db.execute(
        stmt.order_by(pool.c.last_seen_at.desc(), pool.c.source_code, pool.c.source_id)
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).mappings().all()
    org_names = org_name_map(db, [r["owner_org_id"] for r in rows if r["owner_org_id"]])
    items = []
    for r in rows:
        pool_status = r["pool_status"] or "UNCLAIMED"
        items.append({
            "discovery_key": f"{r['source_code']}:{r['source_id']}",
            "source_code": r["source_code"],
            "source_label": DISCOVERY_SOURCE_LABELS.get(r["source_code"], r["source_code"]),
            "source_table": r["source_table"],
            "source_id": r["source_id"],
            "host_name": r["host_name"] or "",
            "ip": r["ip"] or "",
            "os_name": r["os_name"] or "",
            "asset_type": r["asset_type"],
            "asset_type_label": DISCOVERY_ASSET_TYPE_LABELS.get(r["asset_type"], "未知"),
            "online_status": r["online_status"] or "unknown",
            "online_status_label": {
                "online": "在线", "offline": "离线", "unknown": "未知",
            }.get(r["online_status"] or "unknown", "未知"),
            "risk_level": r["risk_level"],
            "owner_org_id": r["owner_org_id"],
            "owner_org_name": (
                org_names.get(int(r["owner_org_id"])) if r["owner_org_id"] else None
            ),
            "pool_status": pool_status,
            "claim_status_label": DISCOVERY_CLAIM_LABELS.get(pool_status, pool_status),
            "ledger_asset_id": r["ledger_asset_id"],
            "ledger_asset_code": r["ledger_asset_code"],
            "ledger_lifecycle_status": r["ledger_lifecycle_status"],
            "last_seen_at": to_beijing_iso(r["last_seen_at"]) if r["last_seen_at"] else None,
        })
    return {"items": items, "total": total, "page": page, "size": page_size}


# ============ 发现认领 ============

@router.post("/discovery/claim", dependencies=[Depends(require_permission("asset_list", "edit"))])
def claim_discovery(
    body: ClaimIn,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """认领一条发现记录（V7 §6.1）。标记行不存在时按发现键 upsert 创建。"""
    mark = (
        db.query(AssetDiscoveryMark)
        .filter(AssetDiscoveryMark.discovery_key == body.discovery_key)
        .first()
    )
    before_status = mark.claim_status if mark is not None else None
    if mark is None:
        mark = _upsert_discovery_mark(db, body.discovery_key)
        before_status = mark.claim_status
    if mark.ledger_asset_id:
        raise _err(409, "该发现记录已登记为真资产")
    if mark.claim_status == "CLAIMED":
        raise _err(409, "该发现记录已被认领，请刷新")
    if body.version is not None and int(body.version) != int(mark.version or 1):
        raise _err(409, "数据已被其他操作修改，请刷新")
    mark.claim_status = "CLAIMED"
    mark.claimed_by = current.id
    mark.claimed_at = beijing_now()
    mark.version = int(mark.version or 1) + 1
    _write_change(
        db,
        entity_type="CLAIM",
        entity_id=mark.id,
        asset_id=None,
        change_type="STATUS",
        field_name="claim_status",
        before_value=before_status,
        after_value="CLAIMED",
        current=current,
    )
    _audit(db, current, "update", "asset_discovery_mark", mark.discovery_key, {"claim": "CLAIMED"})
    db.commit()
    return {
        "discovery_key": mark.discovery_key,
        "claim_status": mark.claim_status,
        "version": mark.version,
    }


@router.post("/discovery/unclaim", dependencies=[Depends(require_permission("asset_list", "edit"))])
def unclaim_discovery(
    body: ClaimIn,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """取消认领（V7 §6.1）。已登记资产的认领不可取消。"""
    mark = (
        db.query(AssetDiscoveryMark)
        .filter(AssetDiscoveryMark.discovery_key == body.discovery_key)
        .first()
    )
    if mark is None:
        raise _err(404, "发现记录不存在")
    if mark.ledger_asset_id:
        raise _err(409, "该发现记录已登记为真资产，不可取消认领")
    if mark.claim_status != "CLAIMED":
        raise _err(409, "该发现记录未认领")
    mark.claim_status = "CANCELLED"
    mark.cancelled_by = current.id
    mark.cancelled_at = beijing_now()
    mark.version = int(mark.version or 1) + 1
    _audit(db, current, "update", "asset_discovery_mark", mark.discovery_key, {"claim": "CANCELLED"})
    db.commit()
    return {"discovery_key": mark.discovery_key, "claim_status": mark.claim_status}


@router.post(
    "/discovery/marks/batch",
    dependencies=[Depends(require_permission("asset_list", "edit"))],
)
def batch_mark_discovery(
    body: BatchMarkIn,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """批量标记发现记录（风险 / 归属单位），逐条独立事务（V7 API-A14）。"""
    risk_map = {"HIGH": "HIGH", "MEDIUM": "MEDIUM", "LOW": "LOW", "NONE": None}
    if body.risk is not None and body.risk not in risk_map:
        raise _err(422, "风险取值不合法")
    success, failed, skipped = 0, [], 0
    for key in body.keys:
        try:
            mark = (
                db.query(AssetDiscoveryMark)
                .filter(AssetDiscoveryMark.discovery_key == key)
                .first()
            )
            if mark is None:
                # 发现池记录允许直接批量标记：按发现键 upsert 标记行（V7 API-A14）
                resolved = _resolve_discovery_record(db, key)
                if resolved is None:
                    failed.append({"key": key, "reason": "发现记录不存在"})
                    db.rollback()
                    continue
                mark = AssetDiscoveryMark(
                    discovery_key=key,
                    source_code=resolved["source_code"],
                    source_table=resolved["source_table"],
                    source_record_id=resolved["source_record_id"],
                    version=1,
                )
                db.add(mark)
                db.flush()
            changed = False
            if body.risk is not None:
                new_risk = risk_map[body.risk]
                if mark.risk_level != new_risk:
                    _write_change(
                        db,
                        entity_type="CLAIM",
                        entity_id=mark.id,
                        asset_id=None,
                        change_type="UPDATE",
                        field_name="risk_level",
                        before_value=mark.risk_level,
                        after_value=new_risk,
                        current=current,
                        reason=body.reason,
                    )
                    mark.risk_level = new_risk
                    changed = True
            if body.owner_org_id is not None and mark.owner_org_id != body.owner_org_id:
                _write_change(
                    db,
                    entity_type="CLAIM",
                    entity_id=mark.id,
                    asset_id=None,
                    change_type="UPDATE",
                    field_name="owner_org_id",
                    before_value=mark.owner_org_id,
                    after_value=body.owner_org_id,
                    current=current,
                    reason=body.reason,
                )
                mark.owner_org_id = body.owner_org_id
                changed = True
            if changed:
                mark.version = int(mark.version or 1) + 1
                db.commit()
                success += 1
            else:
                skipped += 1
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            failed.append({"key": key, "reason": str(exc)})
    _audit(
        db,
        current,
        "update",
        "asset_discovery_mark",
        "batch",
        {"success": success, "failed": len(failed), "skipped": skipped, "reason": body.reason},
    )
    db.commit()
    return {"success": success, "skipped": skipped, "failed": failed}


# ============ 入库确认 ============

ORDER_TAB_STATUS = {
    "pending": ("PENDING",),
    "approved": ("APPROVED",),
    "rejected": ("REJECTED",),
    "cancelled": ("CANCELLED",),
    "all": ("PENDING", "APPROVED", "REJECTED", "CANCELLED"),
}


def _order_base_query(db: Session, current: User, order_type: str, tab: str):
    statuses = ORDER_TAB_STATUS.get(tab, ORDER_TAB_STATUS["pending"])
    ctx = get_scope_context(db, current)
    query = (
        db.query(AssetLifecycleOrder, DepartmentAsset)
        .join(DepartmentAsset, DepartmentAsset.id == AssetLifecycleOrder.asset_id)
        .filter(
            AssetLifecycleOrder.order_type == order_type,
            AssetLifecycleOrder.status.in_(statuses),
        )
    )
    query = apply_scope(query, DepartmentAsset, ctx)
    return query


def _serialize_order(order: AssetLifecycleOrder, asset: DepartmentAsset, org_names: dict[int, str], applicant: str | None) -> dict:
    return {
        "order_no": order.order_no,
        "order_type": order.order_type,
        "status": order.status,
        "status_label": {
            "PENDING": "待审批" if order.order_type == "OUTBOUND" else "待确认",
            "APPROVED": "已通过",
            "REJECTED": "已驳回" if order.order_type == "OUTBOUND" else "已退回",
            "CANCELLED": "已撤回",
        }.get(order.status, order.status),
        "asset_id": asset.id,
        "asset_code": asset.asset_code,
        "asset_name": asset.asset_name,
        "ip": asset.ip,
        "category_l1": asset.category_l1,
        "category_l1_name": _category_name(asset.category_l1),
        "org_node_id": asset.org_node_id,
        "org_name": org_names.get(int(asset.org_node_id)) if asset.org_node_id else None,
        "inbound_mode": asset.inbound_mode,
        "inbound_mode_name": INBOUND_MODE_LABELS.get(asset.inbound_mode or "", None),
        "reason_type": order.reason_type,
        "reason_type_name": REASON_TYPE_LABELS.get(order.reason_type or "", None),
        "reason": order.reason,
        "applicant_id": order.applicant_id,
        "applicant_name": applicant,
        "applied_at": to_beijing_iso(order.applied_at),
        "reviewer_id": order.reviewer_id,
        "reviewed_at": to_beijing_iso(order.reviewed_at),
        "review_comment": order.review_comment,
        "version": order.version,
    }


def _user_name(db: Session, user_id: int | None) -> str | None:
    if not user_id:
        return None
    user = db.query(User).filter(User.id == user_id).first()
    return user.username if user else None


@router.get("/inbound/orders", dependencies=[Depends(require_permission("asset_list", "view"))])
def list_inbound_orders(
    tab: str = Query("pending"),
    keyword: str = Query("", max_length=64),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """入库确认列表（V7 §4.6）。"""
    query = _order_base_query(db, current, "INBOUND", tab)
    if keyword:
        like = f"%{keyword.strip()}%"
        query = query.filter(
            or_(
                AssetLifecycleOrder.order_no.ilike(like),
                DepartmentAsset.asset_code.ilike(like),
                DepartmentAsset.asset_name.ilike(like),
                DepartmentAsset.ip.ilike(like),
            )
        )
    total = query.order_by(None).count()
    rows = (
        query.order_by(AssetLifecycleOrder.applied_at.asc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    org_names = org_name_map(db, [a.org_node_id for _, a in rows])
    return {
        "items": [
            _serialize_order(o, a, org_names, _user_name(db, o.applicant_id))
            for o, a in rows
        ],
        "total": total,
        "page": page,
        "size": page_size,
    }


def _get_order(db: Session, order_no: str, order_type: str) -> AssetLifecycleOrder:
    order = (
        db.query(AssetLifecycleOrder)
        .filter(
            AssetLifecycleOrder.order_no == order_no,
            AssetLifecycleOrder.order_type == order_type,
        )
        .with_for_update()
        .first()
    )
    if order is None:
        raise _err(404, "单据不存在")
    return order


@router.post(
    "/inbound/orders/{order_no}/approve",
    dependencies=[Depends(require_permission("asset_list", "edit"))],
)
def approve_inbound(
    order_no: str,
    body: OrderActionIn,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """确认入库（V7 §6.3）：订单 APPROVED、资产 IN_USE、自动匹配发现链接。"""
    order = _get_order(db, order_no, "INBOUND")
    if order.status != "PENDING":
        raise _err(409, "该入库单已被处理，请刷新列表")
    if body.version is not None and int(body.version) != int(order.version or 1):
        raise _err(409, "数据已被其他操作修改，请刷新")
    if int(order.applicant_id) == int(current.id):
        raise _err(409, "提交人不能确认本人提交的入库，请联系其他运维人员")
    asset = db.query(DepartmentAsset).filter(DepartmentAsset.id == order.asset_id).first()
    if asset is None:
        raise _err(404, "资产不存在")
    try:
        order.status = "APPROVED"
        order.reviewer_id = current.id
        order.reviewed_at = beijing_now()
        order.review_comment = _clean(body.comment)
        order.version = int(order.version or 1) + 1
        asset.lifecycle_status = "IN_USE"
        asset.review_status = "APPROVED"
        asset.inbound_at = beijing_now()
        asset.version = int(asset.version or 1) + 1
        _write_change(
            db,
            entity_type="ASSET",
            entity_id=asset.id,
            asset_id=asset.id,
            change_type="STATUS",
            field_name="lifecycle_status",
            before_value="PENDING_INBOUND",
            after_value="IN_USE",
            current=current,
        )
        linked = _auto_link_by_ip(db, asset, current)
        _audit(db, current, "update", "asset_lifecycle_order", order_no, {"action": "approve"})
        db.commit()
        return {"order_no": order_no, "asset_code": asset.asset_code, "linked": linked}
    except ApiError:
        db.rollback()
        raise
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        raise _err(500, f"确认入库失败：{exc}") from exc


@router.post(
    "/inbound/orders/{order_no}/reject",
    dependencies=[Depends(require_permission("asset_list", "edit"))],
)
def reject_inbound(
    order_no: str,
    body: OrderActionIn,
    db: Session = Depends(get_db),
    current: User = Depends(require_permission("asset_list", "edit")),
) -> dict:
    """退回修改（V7 §4.6.3）：原因必填 5–200 字。"""
    reason = _clean(body.reason) or _clean(body.comment)
    if not reason or len(reason) < 5:
        raise _err(422, "请填写退回原因（至少 5 个字）")
    order = _get_order(db, order_no, "INBOUND")
    if order.status != "PENDING":
        raise _err(409, "该入库单已被处理，请刷新列表")
    if body.version is not None and int(body.version) != int(order.version or 1):
        raise _err(409, "数据已被其他操作修改，请刷新")
    asset = db.query(DepartmentAsset).filter(DepartmentAsset.id == order.asset_id).first()
    if asset is None:
        raise _err(404, "资产不存在")
    order.status = "REJECTED"
    order.reviewer_id = current.id
    order.reviewed_at = beijing_now()
    order.review_comment = reason
    order.version = int(order.version or 1) + 1
    asset.review_status = "REJECTED"
    asset.version = int(asset.version or 1) + 1
    _write_change(
        db,
        entity_type="ASSET",
        entity_id=asset.id,
        asset_id=asset.id,
        change_type="STATUS",
        field_name="review_status",
        before_value="PENDING",
        after_value="REJECTED",
        current=current,
        reason=reason,
    )
    _audit(db, current, "update", "asset_lifecycle_order", order_no, {"action": "reject"})
    db.commit()
    return {"order_no": order_no, "status": order.status}


@router.post(
    "/inbound/orders/batch-approve",
    dependencies=[Depends(require_permission("asset_list", "edit"))],
)
def batch_approve_inbound(
    body: BatchApproveIn,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """批量确认入库：逐条独立事务，返回成功/失败清单（V7 §4.6.3 步骤 5）。"""
    success: list[str] = []
    failed: list[dict] = []
    for item in body.orders:
        order_no = str(item.get("order_no") or "")
        version = item.get("version")
        if not order_no:
            continue
        try:
            result = approve_inbound(
                order_no,
                OrderActionIn(version=version),
                db=db,
                current=current,
            )
            success.append(str(result.get("order_no")))
        except HTTPException as exc:
            db.rollback()
            failed.append({"order_no": order_no, "reason": exc.detail})
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            failed.append({"order_no": order_no, "reason": str(exc)})
    return {"success": success, "failed": failed}


# ============ 退库管理 ============

@router.get("/outbound/orders", dependencies=[Depends(require_permission("asset_list", "view"))])
def list_outbound_orders(
    tab: str = Query("pending"),
    keyword: str = Query("", max_length=64),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """退库管理列表（V7 §4.7）。"""
    query = _order_base_query(db, current, "OUTBOUND", tab)
    if keyword:
        like = f"%{keyword.strip()}%"
        query = query.filter(
            or_(
                AssetLifecycleOrder.order_no.ilike(like),
                DepartmentAsset.asset_code.ilike(like),
                DepartmentAsset.asset_name.ilike(like),
                DepartmentAsset.ip.ilike(like),
            )
        )
    total = query.order_by(None).count()
    rows = (
        query.order_by(AssetLifecycleOrder.applied_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    org_names = org_name_map(db, [a.org_node_id for _, a in rows])
    return {
        "items": [
            _serialize_order(o, a, org_names, _user_name(db, o.applicant_id))
            for o, a in rows
        ],
        "total": total,
        "page": page,
        "size": page_size,
    }


@router.post(
    "/outbound/orders",
    status_code=201,
    dependencies=[Depends(require_permission("asset_list", "edit"))],
)
def apply_outbound(
    body: OutboundApplyIn,
    db: Session = Depends(get_db),
    current: User = Depends(require_permission("asset_list", "edit")),
) -> dict:
    """申请退库（V7 §6.4）。资产保持 IN_USE，派生「退库审批中」。"""
    asset = (
        db.query(DepartmentAsset)
        .filter(DepartmentAsset.asset_code == body.asset_code)
        .first()
    )
    if asset is None or not assert_in_scope(asset.org_node_id, resolve_org_scope(db, current)):
        raise _err(404, "资产不存在或无权查看")
    if asset.lifecycle_status != "IN_USE":
        raise _err(409, "仅已入库资产可以发起退库")
    reason = _clean(body.reason)
    if not reason or len(reason) < 5:
        raise _err(422, "请填写退库原因（至少 5 个字）")
    pending = _pending_outbound_map(db, [asset.id])
    if int(asset.id) in pending:
        raise _err(409, "该资产已有待审批的退库申请，请勿重复提交")
    order = AssetLifecycleOrder(
        order_no=_next_order_no(db, "OUTBOUND"),
        order_type="OUTBOUND",
        asset_id=asset.id,
        status="PENDING",
        reason_type=body.reason_type,
        reason=reason,
        applicant_id=current.id,
        applied_at=beijing_now(),
        version=1,
    )
    db.add(order)
    _write_change(
        db,
        entity_type="ASSET",
        entity_id=asset.id,
        asset_id=asset.id,
        change_type="STATUS",
        field_name="outbound_apply",
        before_value=None,
        after_value=f"{REASON_TYPE_LABELS.get(body.reason_type)}：{reason}",
        current=current,
    )
    _audit(db, current, "create", "asset_lifecycle_order", order.order_no, {"asset": body.asset_code})
    db.commit()
    return {"order_no": order.order_no, "status": order.status}


@router.post(
    "/outbound/orders/{order_no}/approve",
    dependencies=[Depends(require_permission("asset_list", "edit"))],
)
def approve_outbound(
    order_no: str,
    body: OrderActionIn,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """退库审批通过（V7 §6.4）：资产 OUT_OF_USE、活跃发现链接置失效。"""
    order = _get_order(db, order_no, "OUTBOUND")
    if order.status != "PENDING":
        raise _err(409, "该退库单已被处理，请刷新列表")
    if body.version is not None and int(body.version) != int(order.version or 1):
        raise _err(409, "数据已被其他操作修改，请刷新")
    if int(order.applicant_id) == int(current.id):
        raise _err(409, "申请人不能审批本人提交的退库申请")
    asset = db.query(DepartmentAsset).filter(DepartmentAsset.id == order.asset_id).first()
    if asset is None:
        raise _err(404, "资产不存在")
    order.status = "APPROVED"
    order.reviewer_id = current.id
    order.reviewed_at = beijing_now()
    order.review_comment = _clean(body.comment)
    order.version = int(order.version or 1) + 1
    asset.lifecycle_status = "OUT_OF_USE"
    asset.outbound_at = beijing_now()
    asset.version = int(asset.version or 1) + 1
    db.query(AssetDiscoveryLink).filter(
        AssetDiscoveryLink.asset_id == asset.id,
        AssetDiscoveryLink.is_active.is_(True),
    ).update({"is_active": False, "unlinked_at": beijing_now()})
    _write_change(
        db,
        entity_type="ASSET",
        entity_id=asset.id,
        asset_id=asset.id,
        change_type="STATUS",
        field_name="lifecycle_status",
        before_value="IN_USE",
        after_value="OUT_OF_USE",
        current=current,
    )
    _audit(db, current, "update", "asset_lifecycle_order", order_no, {"action": "approve"})
    db.commit()
    return {"order_no": order_no, "status": order.status}


@router.post(
    "/outbound/orders/{order_no}/reject",
    dependencies=[Depends(require_permission("asset_list", "edit"))],
)
def reject_outbound(
    order_no: str,
    body: OrderActionIn,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """退库审批驳回（V7 §6.4）：资产保持 IN_USE。"""
    reason = _clean(body.reason) or _clean(body.comment)
    if not reason or len(reason) < 5:
        raise _err(422, "请填写驳回原因（至少 5 个字）")
    order = _get_order(db, order_no, "OUTBOUND")
    if order.status != "PENDING":
        raise _err(409, "该退库单已被处理，请刷新列表")
    if body.version is not None and int(body.version) != int(order.version or 1):
        raise _err(409, "数据已被其他操作修改，请刷新")
    order.status = "REJECTED"
    order.reviewer_id = current.id
    order.reviewed_at = beijing_now()
    order.review_comment = reason
    order.version = int(order.version or 1) + 1
    _write_change(
        db,
        entity_type="ASSET",
        entity_id=order.asset_id,
        asset_id=order.asset_id,
        change_type="STATUS",
        field_name="outbound_reject",
        before_value="PENDING",
        after_value="REJECTED",
        current=current,
        reason=reason,
    )
    _audit(db, current, "update", "asset_lifecycle_order", order_no, {"action": "reject"})
    db.commit()
    return {"order_no": order_no, "status": order.status}


@router.post(
    "/outbound/orders/{order_no}/cancel",
    dependencies=[Depends(require_permission("asset_list", "edit"))],
)
def cancel_outbound(
    order_no: str,
    body: OrderActionIn,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """申请人撤回退库申请（V7 §4.7.4 步骤 6）。"""
    order = _get_order(db, order_no, "OUTBOUND")
    if order.status != "PENDING":
        raise _err(409, "该退库单已被处理，请刷新列表")
    if int(order.applicant_id) != int(current.id):
        raise _err(403, "仅申请人可撤回")
    order.status = "CANCELLED"
    order.cancelled_by = current.id
    order.cancelled_at = beijing_now()
    order.version = int(order.version or 1) + 1
    _audit(db, current, "update", "asset_lifecycle_order", order_no, {"action": "cancel"})
    db.commit()
    return {"order_no": order_no, "status": order.status}
