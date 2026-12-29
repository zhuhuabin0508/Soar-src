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

import csv
import io
import ipaddress
import re
from datetime import datetime, timedelta
from typing import Any, Iterable

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import Integer, String, and_, case, cast, func, literal, or_, select, union_all
from sqlalchemy.orm import Session, aliased

from app.core.asset_cleaners import clean_mac
from app.core.csv_export import csv_formula_safe
from app.core.vdc_segment_dept import lookup_vdc_dept
from app.core.asset_mac import MacConflict, mac_candidates, select_ledger_mac
from app.core.asset_pool_status import (
    FLOW_IN_FLOW,
    FLOW_IN_STORAGE,
    FLOW_LABELS,
    FLOW_OUT_OF_USE,
    FLOW_PENDING_CLAIM,
    KIND_DONE,
    KIND_FILL_IPV6,
    MATCH_KIND_LABELS,
    NEED_CLAIM_KINDS,
    classify_pool_record,
    ledger_hits,
    sync_pool_inbound_status_safely,
)

from app.core.audit import log_audit
from app.core.data_access import apply_scope, get_scope_context, resolve_write_org_node
from app.core.asset_protection import cleaned_ip_set, matched_asset_ids, protection_pair
from app.core.data_scope import assert_in_scope, org_name_map, resolve_org_scope
from app.core.timezone import beijing_now, to_beijing_iso
from app.database import get_db
from app.dependencies import get_current_user, require_permission
from app.models.asset_v7 import (
    AssetDiscoveryLink,
    AssetDiscoveryMark,
    AssetEntryDraft,
    AssetFieldChange,
    AssetLifecycleOrder,
    AssetSourceSyncState,
    AssetSystemRel,
    AssetTagDict,
    AssetTagRel,
    BusinessSubsystem,
    BusinessSystem,
    BusinessSystemAlias,
    NetworkSegment,
    ServerRoom,
)
from app.models.department_asset import DepartmentAsset
from app.models.org_node import OrgNode
from app.models.std_asset import StdAssetHost, StdAssetSurface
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

# 总览里的生命周期只有三种叫法：入库 / 流转中 / 退库（待认领只出现在还没写入总览的发现记录上）
LIFECYCLE_LABELS: dict[str, str] = {
    "PENDING_INBOUND": "流转中",
    "IN_USE": "入库",
    "OUT_OF_USE": "退库",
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

# 台账导出：单次上限与列定义（同步导出，超出上限要求缩小筛选）
EXPORT_MAX_ROWS = 10000
EXPORT_COLUMNS: tuple[tuple[str, str], ...] = (
    ("asset_code", "资产编号"),
    ("asset_name", "资产名称"),
    ("ip", "IP"),
    ("ipv6", "IPv6"),
    ("ip_external", "外网IP"),
    ("ip_internal", "云内IP"),
    ("mac", "MAC地址"),
    ("org_name", "归属单位"),
    ("system_name", "关联系统"),
    ("subsystem_name", "子系统"),
    ("category_name", "资产分类"),
    ("category_l2", "二级分类"),
    ("deploy_env_name", "部署环境"),
    ("status_label", "状态"),
    ("inbound_mode_name", "入库方式"),
    ("inbound_at", "入库时间"),
    ("owner", "负责人"),
    ("net_sec_owner", "安全责任人"),
    ("device_vendor", "设备厂商"),
    ("device_model", "设备型号"),
    ("room_name", "所属机房"),
    ("cabinet", "机柜"),
    ("u_position", "U位"),
    ("os_name", "操作系统"),
    ("remark", "备注"),
    ("updated_at", "更新时间"),
)

# 录入草稿：有效期 30 天
DRAFT_TTL_DAYS = 30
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
    ("vm", "虚拟服务器", ("VM",)),
    ("physical", "实体服务器", ("PHYSICAL",)),
    ("security", "安全设备", ("SECURITY",)),
    ("network", "网络设备", ("NETWORK",)),
    ("terminal", "终端资产", ("TERMINAL",)),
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


def _live_category_labels(db: Session | None) -> dict[str, str]:
    """一级编码 → 分类标签当前名称。表不可用时退回内置名称。"""
    labels = dict(CATEGORY_LABELS)
    if db is None:
        return labels
    try:
        from app.core.asset_categories import category_label_map
        labels.update({code: name for code, name in category_label_map(db).items() if code and name})
    except Exception:
        db.rollback()
    return labels


def _category_code(value: str | None, labels: dict[str, str] | None = None) -> str | None:
    """类别入参归一：编码、当前中文名或改名前的旧中文名都接受，返回编码。"""
    text = _clean(value)
    if not text:
        return None
    if text in CATEGORY_LABELS:
        return text
    source = labels or CATEGORY_LABELS
    for code, name in source.items():
        if name == text:
            return code
    return CATEGORY_NAME_TO_CODE.get(text, text)


def _category_name(value: str | None, labels: dict[str, str] | None = None) -> str | None:
    text = _clean(value)
    if not text:
        return None
    source = labels or CATEGORY_LABELS
    return source.get(text, CATEGORY_LABELS.get(text, text))


def _validate_ipv4(raw: str) -> str:
    try:
        return str(ipaddress.IPv4Address(raw.strip()))
    except ValueError as exc:
        raise _err(422, f"IP 格式不合法：{raw}") from exc


def _validate_ipv6(raw: str | None) -> str:
    """IPv6 只保存、只展示：多个地址用逗号分隔，格式不合法直接拒绝，不做任何换算。"""
    if raw is None:
        return ""
    kept: list[str] = []
    for token in str(raw).replace("，", ",").split(","):
        token = token.strip().strip("[]")
        if not token:
            continue
        try:
            token = str(ipaddress.IPv6Address(token))
        except ValueError as exc:
            raise _err(422, f"IPv6 格式不合法：{token}") from exc
        if token not in kept:
            kept.append(token)
    value = ",".join(kept)
    if len(value) > 512:
        raise _err(422, "IPv6 超过 512 个字符")
    return value


def normalize_ledger_mac(raw: str | None) -> str | None:
    """台账 MAC 统一成大写冒号格式；空值、全零、广播、组播 MAC 返回 None。"""
    return clean_mac(raw) or None


# 终端类别：新写入一律存编码 TERMINAL；历史记录的中文类别「终端资产」「终端设备」同样按终端处理。
# 只用于认领池匹配、自动关联等按终端区分的地方；台账唯一键不再按是否终端拆分。
TERMINAL_CATEGORY_VALUES = ("TERMINAL", "终端资产", "终端设备")


def is_terminal_category(value: str | None) -> bool:
    return (value or "").strip() in TERMINAL_CATEGORY_VALUES


def _dept_ip_query(
    db: Session, *, ip: str, org_node_id: int | None, exclude_id: int | None = None,
):
    """同一所属部门 + 同一 IP 的未退库记录。

    与数据库部分唯一索引同口径：部门为空按 0 比较。
    """
    query = db.query(DepartmentAsset).filter(
        func.coalesce(DepartmentAsset.org_node_id, 0) == (org_node_id or 0),
        DepartmentAsset.ip == ip,
        DepartmentAsset.lifecycle_status != "OUT_OF_USE",
    )
    if exclude_id:
        query = query.filter(DepartmentAsset.id != exclude_id)
    return query


def find_ledger_duplicate_by_dept_ip(
    db: Session, *, ip: str, org_node_id: int | None,
) -> DepartmentAsset | None:
    """导入判重：同一所属部门 + 同一内网 IP 的未退库记录，不看 MAC。"""
    return _dept_ip_query(db, ip=ip, org_node_id=org_node_id).first()


def find_ledger_conflict(
    db: Session,
    *,
    ip: str,
    org_node_id: int | None,
    mac: str | None = None,
    exclude_id: int | None = None,
) -> DepartmentAsset | None:
    """按台账唯一键规则返回冲突的未退库记录，没有则返回 None。

    与数据库部分唯一索引保持同一套规则（所属部门 + IP，不分终端与非终端）：
    - MAC 有值：同一部门同一 IP 同一 MAC 只能有一条。
    - MAC 为空：同一部门同一 IP 只能有一条 MAC 为空的记录。
    """
    query = _dept_ip_query(db, ip=ip, org_node_id=org_node_id, exclude_id=exclude_id)
    mac_norm = normalize_ledger_mac(mac)
    if mac_norm:
        return query.filter(DepartmentAsset.mac == mac_norm).first()
    return query.filter(or_(DepartmentAsset.mac.is_(None), func.trim(DepartmentAsset.mac) == "")).first()


def ledger_conflict_message(conflict: DepartmentAsset, *, mac: str | None) -> str:
    """按唯一键规则给出冲突提示，``mac`` 传的是本次要写入的 MAC。"""
    label = conflict.asset_code or conflict.id
    if normalize_ledger_mac(mac):
        return f"该所属部门下此 IP + MAC 已在台账中存在（{label}）"
    return f"该所属部门下此 IP 已有一条 MAC 为空的记录（{label}）"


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
        return "OUT_OF_USE", "退库"
    if asset.lifecycle_status == "PENDING_INBOUND":
        # 待入库、退回后还没重新提交走完：都算流转中
        if asset.review_status == "REJECTED":
            return "REJECTED", "流转中"
        return "PENDING_INBOUND", "流转中"
    if outbound_pending:
        return "OUTBOUND_PENDING", "流转中"
    return "IN_USE", "入库"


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


def _protection_sets(db: Session) -> tuple[set[str], set[str]]:
    """清洗表里的主机 IP、终端 IP，供总览按 IP 判断防护状态。"""
    return cleaned_ip_set(db, "server"), cleaned_ip_set(db, "terminal")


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
    host_ips: set[str],
    terminal_ips: set[str],
    pending_outbound: dict[int, int],
    room_names: dict[int, str] | None = None,
    category_labels: dict[str, str] | None = None,
) -> dict:
    """台账列表行序列化（默认 16 列 + 可选列）。"""
    status_code, status_label = _display_status(asset, int(asset.id) in pending_outbound)
    host_code, host_label, terminal_code, terminal_label = protection_pair(
        asset.ip, host_ips, terminal_ips
    )
    risk_code, risk_name = risks.get(int(asset.id), ("", ""))
    return {
        "id": asset.id,
        "asset_code": asset.asset_code,
        "asset_name": asset.asset_name,
        "ip": asset.ip,
        # IPv6 以台账字段为准（启动迁移回填一次，之后可在编辑页维护）
        "ipv6": asset.ipv6 or "",
        "ip_external": asset.ip_external,
        "ip_internal": asset.ip_internal,
        "mac": asset.mac,
        # MAC 补全状态：AUTO_FILLED 按规则补上 / SELECTED 人工选定 / PENDING_SELECT 多个候选待选定
        "mac_status": (asset.extra_fields or {}).get("mac_status"),
        "mac_candidate_count": (asset.extra_fields or {}).get("mac_candidate_count"),
        "mac_source": (asset.extra_fields or {}).get("mac_source"),
        "org_node_id": asset.org_node_id,
        "org_name": org_names.get(int(asset.org_node_id)) if asset.org_node_id else None,
        "system_id": asset.system_id,
        "system_name": asset.system_name,
        "subsystem_name": asset.subsystem_name,
        "category_l1": asset.category_l1,
        "category_l1_name": _category_name(asset.category_l1, category_labels),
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
        # 机房名称按 room_id 取；没有绑定机房时为空
        "room_name": (room_names or {}).get(int(asset.room_id)) if asset.room_id else None,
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


def _room_name_map(db: Session, room_ids: list[int | None]) -> dict[int, str]:
    ids = sorted({int(rid) for rid in room_ids if rid})
    if not ids:
        return {}
    return {
        int(room.id): room.room_name
        for room in db.query(ServerRoom).filter(ServerRoom.id.in_(ids)).all()
    }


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
        # 旧筛选键 server 原先把虚拟服务器和实体服务器合在一起，现按虚拟服务器处理
        group_key = "vm" if category_group == "server" else category_group
        group = next((g for g in CATEGORY_CARDS if g[0] == group_key), None)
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
        elif target in ("UNINSTALLED", "UNKNOWN"):
            query = query.filter(~DepartmentAsset.id.in_(_installed_asset_ids(db, "HOST")))
    if terminal_protection:
        target = terminal_protection.upper()
        if target == "INSTALLED":
            query = query.filter(DepartmentAsset.id.in_(_installed_asset_ids(db, "TERMINAL")))
        elif target in ("UNINSTALLED", "UNKNOWN"):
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


def _installed_asset_ids(db: Session, kind: str) -> list[int]:
    """总览 IP 能在清洗表对上的资产。主机对 server，终端对 terminal。"""
    return matched_asset_ids(db, "server" if kind == "HOST" else "terminal")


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
    host_ips, terminal_ips = _protection_sets(db)
    pending = _pending_outbound_map(db, ids)
    room_names = _room_name_map(db, [r.room_id for r in rows])
    category_labels = _live_category_labels(db)
    return {
        "items": [
            _serialize_asset(
                r,
                org_names=org_names,
                risks=risks,
                host_ips=host_ips,
                terminal_ips=terminal_ips,
                pending_outbound=pending,
                room_names=room_names,
                category_labels=category_labels,
            )
            for r in rows
        ],
        "total": total,
        "page": page,
        "size": page_size,
    }


@router.get(
    "/segments/dept-by-ip",
    dependencies=[Depends(require_permission("asset_list", "view"))],
)
def lookup_segment_dept_by_ip(
    ip: str = Query(..., min_length=1, max_length=64),
    db: Session = Depends(get_db),
) -> dict:
    """按 IPv4 反查 VDC 安全域网段和部门（只读，用来核对绑定结果）。

    ``matched`` 为 False 表示没有网段包含这个 IP；``dept_status`` 取值：
    ``ok`` 取到唯一部门、``empty`` 命中网段但网段没有部门、``multi_dept`` 最长掩码的多条网段部门不同。
    """
    try:
        ipaddress.IPv4Address(ip.strip())
    except ValueError as exc:
        raise _err(422, f"IPv4 格式不合法：{ip}") from exc
    return lookup_vdc_dept(db, ip)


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
    category_labels = _live_category_labels(db)
    for key, label, codes in CATEGORY_CARDS:
        if key == "unknown":
            count = int(counts.get(None, 0)) + int(counts.get("UNKNOWN", 0))
            label = category_labels.get("UNKNOWN", label)
        else:
            count = int(sum(int(counts.get(code, 0)) for code in codes))
            if len(codes) == 1:
                label = category_labels.get(codes[0], label)
        cards.append({"key": key, "label": label, "count": count})

    # 辅助口径：待入库 / 已退库 / 退库审批中（同一数据范围，不含关键词等筛选）
    scope_query = _ledger_query(db, current)
    pending_inbound = scope_query.filter(
        DepartmentAsset.lifecycle_status == "PENDING_INBOUND",
        DepartmentAsset.review_status == "PENDING",
    ).count()
    rejected = scope_query.filter(
        DepartmentAsset.lifecycle_status == "PENDING_INBOUND",
        DepartmentAsset.review_status == "REJECTED",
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
        "rejected": int(rejected),
        "in_flow": int(pending_inbound) + int(rejected) + int(pending_outbound),
        "out_of_use": int(out_of_use),
        "outbound_pending": int(pending_outbound),
        "as_of": to_beijing_iso(beijing_now()),
    }


@router.get(
    "/ledger/export",
    dependencies=[Depends(require_permission("asset_list", "export"))],
)
def export_ledger(
    keyword: str = Query("", max_length=64),
    lifecycle_status: str = Query("IN_USE"),
    org_ids: list[int] | None = Query(None),
    system_id: int | None = Query(None),
    category: list[str] | None = Query(None),
    category_group: str | None = Query(None),
    risk: str | None = Query(None),
    deploy_env: str | None = Query(None),
    mlps_level: str | None = Query(None),
    layer_business: str | None = Query(None),
    layer_database: str | None = Query(None),
    ip_range: str | None = Query(None),
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> StreamingResponse:
    """台账导出 CSV（V7 API-A37 的同步版本，单次最多 10000 行）。"""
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
        inbound_mode=None,
        deploy_env=deploy_env,
        host_protection=None,
        terminal_protection=None,
        mlps_level=mlps_level,
        is_critical_infra=None,
        layer_business=layer_business,
        layer_database=layer_database,
        updated_days=None,
        ip_range=ip_range,
    )
    rows = (
        query.order_by(DepartmentAsset.updated_at.desc(), DepartmentAsset.id.desc())
        .limit(EXPORT_MAX_ROWS + 1)
        .all()
    )
    if len(rows) > EXPORT_MAX_ROWS:
        raise _err(400, f"导出行数超过 {EXPORT_MAX_ROWS} 行，请缩小筛选范围后重试")

    org_names = org_name_map(db, [int(r.org_node_id) for r in rows if r.org_node_id])
    category_labels = _live_category_labels(db)
    room_ids = [int(r.room_id) for r in rows if r.room_id]
    room_names: dict[int, str] = {}
    if room_ids:
        room_names = {
            int(room.id): room.room_name
            for room in db.query(ServerRoom).filter(ServerRoom.id.in_(room_ids)).all()
        }

    buffer = io.StringIO()
    buffer.write("\ufeff")
    writer = csv.writer(buffer)
    writer.writerow([label for _, label in EXPORT_COLUMNS])
    for asset in rows:
        status_code, status_label = _display_status(asset, False)
        values = {
            "asset_code": asset.asset_code or "",
            "asset_name": asset.asset_name or "",
            "ip": asset.ip or "",
            "ipv6": asset.ipv6 or "",
            "ip_external": asset.ip_external or "",
            "ip_internal": asset.ip_internal or "",
            "mac": asset.mac or "",
            "org_name": org_names.get(int(asset.org_node_id), "") if asset.org_node_id else "",
            "system_name": asset.system_name or "",
            "subsystem_name": asset.subsystem_name or "",
            "category_name": _category_name(asset.category_l1, category_labels) or "",
            "category_l2": asset.category_l2 or "",
            "deploy_env_name": DEPLOY_ENV_LABELS.get(asset.deploy_env or "", "") or "",
            "status_label": status_label,
            "inbound_mode_name": INBOUND_MODE_LABELS.get(asset.inbound_mode or "", "") or "",
            "inbound_at": to_beijing_iso(asset.inbound_at) or "",
            "owner": asset.app_ops_owner or "",
            "net_sec_owner": asset.security_owner or "",
            "device_vendor": asset.device_vendor or "",
            "device_model": asset.device_model or "",
            "room_name": room_names.get(int(asset.room_id), "") if asset.room_id else "",
            "cabinet": asset.cabinet or "",
            "u_position": asset.u_position or "",
            "os_name": asset.os_name or "",
            "remark": asset.remark or "",
            "updated_at": to_beijing_iso(asset.updated_at) or "",
        }
        writer.writerow([csv_formula_safe(values.get(key, "")) for key, _ in EXPORT_COLUMNS])
    buffer.seek(0)
    filename = f"asset_ledger_{beijing_now().strftime('%Y%m%d_%H%M%S')}.csv"
    return StreamingResponse(
        iter([buffer.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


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
    host_ips, terminal_ips = _protection_sets(db)
    pending = _pending_outbound_map(db, [asset.id])
    data = _serialize_asset(
        asset,
        org_names=org_names,
        risks=risks,
        host_ips=host_ips,
        terminal_ips=terminal_ips,
        pending_outbound=pending,
        room_names=_room_name_map(db, [asset.room_id]),
        category_labels=_live_category_labels(db),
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
    ipv6: str | None = Field(None, max_length=512)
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
    # 认领配置：页面提交时带上；测试和旧调用可以不传，仍按 VDC 部门和来源类型开单
    org_node_id: int | None = None
    asset_name: str | None = Field(None, max_length=64)
    owner: str | None = Field(None, max_length=128)
    category_l1: str | None = Field(None, max_length=32)
    category_l2: str | None = Field(None, max_length=64)
    remark: str | None = Field(None, max_length=500)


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
    existing: DepartmentAsset | None = None,
) -> dict:
    """校验并归一单资产入参，返回落库字段。

    ``partial=True`` 用于编辑：只返回请求体中显式提供的字段（必填四项除外），
    未提供的可选字段不参与落库，避免把调用方未覆盖的字段置空。
    ``existing`` 是被编辑的资产，用于按编辑后的 IP / 类别 / MAC 判断唯一键冲突。
    """
    name = (body.asset_name or "").strip()
    if not (2 <= len(name) <= 64):
        raise _err(422, "资产名称需 2–64 个字符")
    ip = _validate_ipv4(body.ip)
    code = _category_code(body.category_l1, _live_category_labels(db))
    if code not in CATEGORY_LABELS:
        raise _err(422, "资产类别不合法")
    try:
        from app.core.asset_categories import assert_category_pair
        assert_category_pair(db, code, _clean(body.category_l2))
    except ValueError as exc:
        raise _err(422, str(exc)) from exc

    # 所属单位：必须存在、启用且在数据范围内
    org_id = resolve_write_org_node(db, current, body.org_node_id, resource_label="资产")
    node = db.query(OrgNode).filter(OrgNode.id == org_id).first()
    if node is None or node.status != "active":
        raise _err(422, "所属单位已失效，请重新选择")

    # 唯一键：所属部门 + IP（MAC 有值按 IP+MAC，MAC 为空时同一部门同一 IP 只留一条）
    mac = normalize_ledger_mac(body.mac)
    if partial and "mac" not in _provided_fields(body) and existing is not None:
        mac = existing.mac
    conflict = find_ledger_conflict(
        db, ip=ip, org_node_id=org_id, mac=mac, exclude_id=exclude_id,
    )
    if conflict:
        raise _err(409, ledger_conflict_message(conflict, mac=mac))

    fields = {
        "asset_name": name,
        "ip": ip,
        "ipv6": _validate_ipv6(body.ipv6),
        "org_node_id": org_id,
        "category_l1": code,
        "category_l2": _clean(body.category_l2),
        "ip_external": _clean(body.ip_external),
        "ip_internal": _clean(body.ip_internal),
        "mac": mac,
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
        fields = {key: value for key, value in fields.items()
                  if key in {"asset_name", "ip", "org_node_id", "category_l1"} or key in _provided_fields(body)}
    return fields


def _provided_fields(body) -> set:
    """请求体里显式提供的字段（兼容 pydantic v2 的 model_fields_set 与 v1 的 __fields_set__）。"""
    return set(getattr(body, "model_fields_set", None) or getattr(body, "__fields_set__", set()))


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
    record = _claim_pool_record(db, key)
    if record is None:
        raise _err(404, "这条发现记录已不在待认领池里，请刷新")
    if (record["ip"] or "") != (asset.ip or ""):
        raise _err(422, "登记的 IP 必须和待认领记录一致")
    classified = classify_pool_record(db, ip=record["ip"], mac=record["mac"], ipv6=record["ipv6"])
    if classified["kind"] == KIND_DONE:
        raise _err(409, "这条记录已经和总览对齐，不需要认领")
    mark = _upsert_discovery_mark(db, key)
    if mark.ledger_asset_id and mark.claim_status == "CLAIMED":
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
    """入库确认后建立弱关联。主机、终端、测绘 IP 用同一套规则：同一 IP 且同一真实 MAC。

    台账 MAC 还空着时不按 IP 把其他 MAC 的发现记录挂过来。命中的清洗记录逐条写
    ``IP_MATCH`` 链接，返回新建链接数。
    """
    mac = clean_mac(asset.mac or "")
    if not mac:
        return 0
    pool = _discovery_pool_subquery()
    # 清洗表里各来源的 MAC 写法不一，比较前统一成不带分隔符的大写形式
    pool_mac_digits = func.upper(func.replace(func.replace(func.coalesce(pool.c.mac, ""), "-", ""), ":", ""))
    stmt = select(pool.c.source_code, pool.c.source_table, pool.c.source_id).where(
        pool.c.ip == asset.ip,
        pool_mac_digits == mac.replace(":", ""),
    )
    # 同一个 IP 下可能有成千上万条来源记录，单个资产最多关联这么多条
    candidates = db.execute(stmt.order_by(pool.c.source_code, pool.c.source_id).limit(AUTO_LINK_LIMIT)).all()

    matched = 0
    for source_code, source_table, record_id in candidates:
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
                source_table=source_table,
                source_record_id=record_id,
                match_type="IP_MATCH",
                matched_ip=asset.ip,
                is_active=True,
                created_by=current.id,
            )
        )
        matched += 1
    return matched


def _get_scoped_asset(db: Session, asset_code: str, current: User) -> DepartmentAsset:
    asset = (
        db.query(DepartmentAsset)
        .filter(DepartmentAsset.asset_code == asset_code)
        .first()
    )
    if asset is None or not assert_in_scope(asset.org_node_id, resolve_org_scope(db, current)):
        raise _err(404, "资产不存在或无权查看")
    return asset


@router.get(
    "/ledger/{asset_code}/mac-candidates",
    dependencies=[Depends(require_permission("asset_list", "view"))],
)
def ledger_mac_candidates(
    asset_code: str,
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """资产 MAC 候选（只查清洗主机表，分页返回；来源、机器名称、MAC、在线状态、来源编号）。"""
    asset = _get_scoped_asset(db, asset_code, current)
    candidates = mac_candidates(db, asset.ip)
    start = (page - 1) * page_size
    return {
        "asset_code": asset.asset_code,
        "ip": asset.ip,
        "mac": asset.mac,
        "mac_status": (asset.extra_fields or {}).get("mac_status"),
        "total": len(candidates),
        "page": page,
        "page_size": page_size,
        "items": candidates[start:start + page_size],
    }


class MacSelectIn(BaseModel):
    mac: str = Field(..., max_length=32)
    reason: str | None = Field(None, max_length=200)


@router.post(
    "/ledger/{asset_code}/mac/select",
    status_code=200,
    dependencies=[Depends(require_permission("asset_list", "edit"))],
)
def ledger_select_mac(
    asset_code: str,
    body: MacSelectIn,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """人工选定 MAC：候选必须来自清洗主机表里同一 IP 的记录；终端的 IP+MAC 不能与台账里已有的重复。"""
    asset = _get_scoped_asset(db, asset_code, current)
    if asset.lifecycle_status == "OUT_OF_USE":
        raise _err(409, "已退库资产不可修改 MAC")
    before = asset.mac
    try:
        source = select_ledger_mac(db, asset, body.mac)
    except MacConflict as exc:
        raise _err(409, str(exc)) from exc
    except ValueError as exc:
        raise _err(422, str(exc)) from exc
    _write_change(
        db,
        entity_type="ASSET",
        entity_id=asset.id,
        asset_id=asset.id,
        change_type="UPDATE",
        field_name="mac",
        before_value=before,
        after_value=asset.mac,
        current=current,
        reason=body.reason or "人工选定 MAC",
    )
    asset.version = int(asset.version or 1) + 1
    asset.updated_by = current.id
    _audit(db, current, "mac_select", "department_asset", asset_code, {"mac": asset.mac, "source": source})
    # 台账的 MAC 变了：只回写这个 IP 的比较结果；回写失败只记警告，不影响 MAC 保存
    pool_status, pool_status_error = sync_pool_inbound_status_safely(db, [asset.ip] if asset.ip else None)
    db.commit()
    db.refresh(asset)
    return {
        "asset_code": asset.asset_code, "ip": asset.ip, "mac": asset.mac,
        "mac_source": source, "pool_status": pool_status, "pool_status_error": pool_status_error,
    }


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

    fields = _validate_asset_payload(db, body, current, exclude_id=asset.id, partial=True, existing=asset)
    provided = _provided_fields(body)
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
                "category_l1_name": _category_name(asset.category_l1, _live_category_labels(db)),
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
DISCOVERY_CLAIM_LABELS: dict[str, str] = dict(FLOW_LABELS)
# 筛选参数沿用原来的取值；默认的「待认领」包含所有还需要认领的记录
DISCOVERY_CLAIM_FILTERS: dict[str, str] = {
    "unclaimed": FLOW_PENDING_CLAIM,
    "claimed": FLOW_IN_FLOW,
    "registered": FLOW_IN_STORAGE,
    "out_of_use": FLOW_OUT_OF_USE,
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
# 入库确认后，一条资产最多自动关联的清洗来源记录数（同一个 IP 下可能有成千上万条）
AUTO_LINK_LIMIT = 100


def _resolve_discovery_record(db: Session, discovery_key: str) -> dict | None:
    """解析发现键 ``{来源编码}:{来源编号}``，到清洗表里核验来源记录存在。

    主机、终端在清洗主机表，测绘在测绘表；清洗表里的一行可以再回到原始表。
    """
    text = (discovery_key or "").strip()
    matched = _DISCOVERY_KEY_RE.match(text)
    if not matched:
        return None
    prefix = matched.group(1).upper()
    record_id = matched.group(2).strip()
    code = DISCOVERY_SOURCE_ALIASES.get(prefix)
    if code is None or not record_id:
        return None
    if code in ("QT", "JT", "TQ"):
        exists = (
            db.query(StdAssetHost.id)
            .filter(StdAssetHost.source_code == code, StdAssetHost.source_id == record_id)
            .first()
        )
        table = "std_asset_host"
    elif code == "FY":
        exists = (
            db.query(StdAssetSurface.id)
            .filter(StdAssetSurface.source_code == code, StdAssetSurface.source_id == record_id)
            .first()
        )
        table = "std_asset_surface"
    else:
        # 综合运管、政务云不进认领池，不能再按这些来源认领
        return None
    if exists is None:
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


def _mac_digits_sql(column):
    """MAC 去掉分隔符、转成大写，只剩十六进制字符（与 ``clean_mac`` 比较前的归一一致）。"""
    expr = func.coalesce(column, "")
    for sep in (":", "-", ".", " "):
        expr = func.replace(expr, sep, "")
    return func.upper(expr)


def _valid_mac_sql(column):
    """「有真实 MAC」的 SQL 判断，与台账补 MAC 的规则（``asset_cleaners.clean_mac``）一致：
    去掉分隔符后共 12 位、不是全零或广播地址、不是组播地址（首字节为奇数）。
    写不成单个地址的（例如多个 MAC 拼在一起）同样不算。"""
    digits = _mac_digits_sql(column)
    return and_(
        func.length(digits) == 12,
        digits.notin_(("000000000000", "FFFFFFFFFFFF")),
        func.substr(digits, 2, 1).notin_(tuple("13579BDF")),
    )


def _single_ipv4_sql(column):
    """IP 是单个合法 IPv4：只含数字和点、恰好 3 个点、没有空段，且每段在 0-255。"""
    value = func.coalesce(column, "")
    stripped = func.replace(func.replace(func.replace(func.replace(func.replace(func.replace(
        func.replace(func.replace(func.replace(func.replace(value, "0", ""), "1", ""), "2", ""), "3", ""),
        "4", ""), "5", ""), "6", ""), "7", ""), "8", ""), "9", "")
    shape = and_(
        func.length(stripped) == 3,
        value.notlike("%..%"),
        value.notlike(".%"),
        value.notlike("%."),
    )
    # 段值范围只在形状已满足时判断（CASE 保证不会对非数字段做 cast）
    octets = and_(*[
        cast(func.nullif(func.split_part(value, ".", index), ""), Integer).between(0, 255)
        for index in range(1, 5)
    ])
    return and_(shape, case((shape, octets), else_=False))


def _discovery_pool_subquery():
    """认领池视图：清洗后有 IP 和真实 MAC 的主机、终端、测绘 IP 行。

    MAC 是全零 / 广播 / 组播这类无效地址的，按没有 MAC 处理；测绘 IP 不是单个 IPv4 的也不进。
    判断「有真实 MAC」用 ``_valid_mac_sql``，与台账补 MAC 是同一套规则。

    - 主机、终端来自清洗主机表 ``std_asset_host``；测绘来自 ``std_asset_surface`` 的 IP 行，MAC 取 ``mac`` 列。
    - 一行一个来源，不按 IP 合并；发现键仍是 ``来源编码:来源编号``，可以回到清洗表，再回到原始表。
    - 缺 MAC 的记录、测绘端口行、组件表、明细表、综合运管、政务云都不进认领池。
    """
    host = select(
        StdAssetHost.source_code.label("source_code"),
        literal("std_asset_host").label("source_table"),
        StdAssetHost.source_id.label("source_id"),
        StdAssetHost.asset_name.label("host_name"),
        StdAssetHost.ip.label("ip"),
        StdAssetHost.ipv6.label("ipv6"),
        StdAssetHost.os_raw.label("os_name"),
        StdAssetHost.status.label("online_status"),
        StdAssetHost.asset_type.label("asset_type"),
        StdAssetHost.updated_at.label("last_seen_at"),
        StdAssetHost.mac.label("mac"),
    ).where(StdAssetHost.ip != "", _single_ipv4_sql(StdAssetHost.ip), _valid_mac_sql(StdAssetHost.mac))
    surface = select(
        StdAssetSurface.source_code.label("source_code"),
        literal("std_asset_surface").label("source_table"),
        StdAssetSurface.source_id.label("source_id"),
        StdAssetSurface.hostname.label("host_name"),
        StdAssetSurface.ip.label("ip"),
        StdAssetSurface.ipv6.label("ipv6"),
        literal("").label("os_name"),
        StdAssetSurface.state.label("online_status"),
        literal("ip").label("asset_type"),
        StdAssetSurface.updated_at.label("last_seen_at"),
        StdAssetSurface.mac.label("mac"),
    ).where(
        StdAssetSurface.surface_kind == "ip",
        _single_ipv4_sql(StdAssetSurface.ip),
        _valid_mac_sql(StdAssetSurface.mac),
    )
    return union_all(host, surface).subquery("discovery_pool")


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
    """待认领清单（V7 API-A13）：发现池记录 + 流转状态（待认领 / 流转中 / 入库 / 退库）。"""
    pool = _discovery_pool_subquery()
    key_expr = func.concat(pool.c.source_code, ":", pool.c.source_id)
    mark_alias = aliased(AssetDiscoveryMark)
    asset_alias = aliased(DepartmentAsset)
    ledger_lifecycle = asset_alias.lifecycle_status
    status_expr = case(
        # 已退库的原记录：保留对应关系，显示退库
        (
            ledger_lifecycle == "OUT_OF_USE",
            FLOW_OUT_OF_USE,
        ),
        # 已认领，并且对应的总览记录已入库：认领审批通过并已写入或补全总览
        (and_(mark_alias.claim_status == "CLAIMED", ledger_lifecycle == "IN_USE"), FLOW_IN_STORAGE),
        # 已认领、还在审批中或被退回后未重新提交走完：流转中
        (mark_alias.claim_status == "CLAIMED", FLOW_IN_FLOW),
        # 已命中总览，MAC、IPv6 都无需再补：入库
        (mark_alias.match_kind == KIND_DONE, FLOW_IN_STORAGE),
        else_=FLOW_PENDING_CLAIM,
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
        pool.c.ipv6,
        pool.c.os_name,
        pool.c.online_status,
        pool.c.asset_type,
        pool.c.last_seen_at,
        pool.c.mac,
        mark_alias.risk_level.label("risk_level"),
        mark_alias.owner_org_id.label("owner_org_id"),
        mark_alias.ledger_asset_id.label("ledger_asset_id"),
        mark_alias.match_kind.label("match_kind"),
        mark_alias.match_org_node_id.label("match_org_node_id"),
        asset_alias.asset_code.label("ledger_asset_code"),
        ledger_lifecycle.label("ledger_lifecycle_status"),
        asset_alias.review_status.label("ledger_review_status"),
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
    org_names = org_name_map(
        db,
        [r["owner_org_id"] for r in rows if r["owner_org_id"]]
        + [r["match_org_node_id"] for r in rows if r["match_org_node_id"]],
    )
    items = []
    for r in rows:
        pool_status = r["pool_status"] or FLOW_PENDING_CLAIM
        # 对应的资产被审批退回：仍是「流转中」，页面上保留「修改」入口
        rejected = r["ledger_asset_id"] is not None and r["ledger_review_status"] == "REJECTED"
        items.append({
            "discovery_key": f"{r['source_code']}:{r['source_id']}",
            "source_code": r["source_code"],
            "source_label": DISCOVERY_SOURCE_LABELS.get(r["source_code"], r["source_code"]),
            "source_table": r["source_table"],
            "source_id": r["source_id"],
            "host_name": r["host_name"] or "",
            "ip": r["ip"] or "",
            "ipv6": r["ipv6"] or "",
            "os_name": r["os_name"] or "",
            # 清洗表里各来源的 MAC 写法不一（大小写、分隔符），显示时统一成大写冒号格式
            "mac": clean_mac(r["mac"] or "") or r["mac"] or "",
            "asset_type": r["asset_type"],
            "asset_type_label": DISCOVERY_ASSET_TYPE_LABELS.get(r["asset_type"], "未知"),
            "online_status": r["online_status"] or "unknown",
            "online_status_label": {
                "online": "在线", "offline": "离线", "unknown": "未知",
            }.get(r["online_status"] or "unknown", "未知"),
            "risk_level": r["risk_level"],
            "owner_org_id": r["owner_org_id"],
            # 归属单位：VDC 网段反查出的部门；VDC 给不出时留空，不猜
            "vdc_org_node_id": r["match_org_node_id"],
            "vdc_org_name": org_names.get(int(r["match_org_node_id"])) if r["match_org_node_id"] else None,
            # 和总览的比较结果：是否还需要认领
            "match_kind": r["match_kind"],
            "match_kind_label": MATCH_KIND_LABELS.get(r["match_kind"], "") if r["match_kind"] else "",
            "need_claim": r["match_kind"] in NEED_CLAIM_KINDS if r["match_kind"] else True,
            "owner_org_name": (
                org_names.get(int(r["owner_org_id"])) if r["owner_org_id"] else None
            ),
            "pool_status": pool_status,
            "claim_status_label": DISCOVERY_CLAIM_LABELS.get(pool_status, pool_status),
            "ledger_asset_id": r["ledger_asset_id"],
            "ledger_asset_code": r["ledger_asset_code"],
            "ledger_lifecycle_status": r["ledger_lifecycle_status"],
            "ledger_review_status": r["ledger_review_status"],
            "last_seen_at": to_beijing_iso(r["last_seen_at"]) if r["last_seen_at"] else None,
        })
    return {"items": items, "total": total, "page": page, "size": page_size}


def _overview_rows_for_claim(db: Session, ip: str, dept_id: int | None) -> list[DepartmentAsset]:
    """认领时按当前匹配键现查总览已入库记录。

    有部门：部门 + IP。没有部门：只比 IP。这里把命中的行都返回，供认领页展示；
    只比 IP 且命中多条时，认领定性仍按未命中处理，不在这里改匹配规则。
    """
    query = db.query(DepartmentAsset).filter(
        DepartmentAsset.ip == ip,
        DepartmentAsset.lifecycle_status == "IN_USE",
    )
    if dept_id is not None:
        query = query.filter(func.coalesce(DepartmentAsset.org_node_id, 0) == dept_id)
    return query.order_by(DepartmentAsset.id).all()


def _serialize_claim_overview(asset: DepartmentAsset, org_names: dict[int, str]) -> dict:
    return {
        "id": asset.id,
        "asset_code": asset.asset_code,
        "asset_name": asset.asset_name or "",
        "ip": asset.ip or "",
        "mac": asset.mac or "",
        "ipv6": asset.ipv6 or "",
        "org_node_id": asset.org_node_id,
        "org_name": org_names.get(int(asset.org_node_id)) if asset.org_node_id else None,
        "lifecycle_status": asset.lifecycle_status,
        "status_label": "入库",
    }


@router.get("/discovery/claim-preview", dependencies=[Depends(require_permission("asset_list", "view"))])
def preview_claim_overview(
    discovery_key: str = Query(..., min_length=1, max_length=128),
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """打开认领配置时现查资产总览：命中则返回总览记录，未命中则标明不在总览。"""
    record = _claim_pool_record(db, discovery_key)
    if record is None:
        raise _err(404, "这条发现记录已不在待认领池里，请刷新")
    classified = classify_pool_record(db, ip=record["ip"], mac=record["mac"], ipv6=record["ipv6"])
    hits = _overview_rows_for_claim(db, record["ip"], classified["dept_id"])
    org_names = org_name_map(db, [row.org_node_id for row in hits if row.org_node_id])
    overview = [_serialize_claim_overview(row, org_names) for row in hits]
    return {
        "discovery_key": discovery_key,
        "ip": record["ip"],
        "mac": clean_mac(record["mac"] or "") or record["mac"] or "",
        "ipv6": record["ipv6"] or "",
        "match_kind": classified["kind"],
        "match_kind_label": MATCH_KIND_LABELS.get(classified["kind"], ""),
        "in_overview": bool(overview),
        "overview": overview,
        "message": "" if overview else "该资产不在资产总览里头",
    }


# ============ 发现认领 ============

def _claim_pool_record(db: Session, discovery_key: str) -> dict | None:
    """待认领池里这条发现记录的当前内容（IP、MAC、IPv6 等）；清洗表里已经没有时返回 None。"""
    resolved = _resolve_discovery_record(db, discovery_key or "")
    if resolved is None:
        return None
    if resolved["source_table"] == "std_asset_surface":
        row = db.query(StdAssetSurface).filter(
            StdAssetSurface.source_code == resolved["source_code"],
            StdAssetSurface.source_id == resolved["source_record_id"],
        ).first()
        if row is None:
            return None
        return {"ip": row.ip, "mac": row.mac or "", "ipv6": row.ipv6 or "",
                "host_name": row.hostname or "", "asset_type": "ip"}
    row = db.query(StdAssetHost).filter(
        StdAssetHost.source_code == resolved["source_code"],
        StdAssetHost.source_id == resolved["source_record_id"],
    ).first()
    if row is None:
        return None
    return {"ip": row.ip, "mac": row.mac or "", "ipv6": row.ipv6 or "",
            "host_name": row.asset_name or "", "asset_type": row.asset_type or ""}


def _open_claim_order(
    db: Session, mark: AssetDiscoveryMark, record: dict, current: User,
    body: ClaimIn | None = None,
) -> tuple[DepartmentAsset, AssetLifecycleOrder]:
    """认领后开一张入库单：建一条待审批的占位记录，审批通过后才写入或补全总览。

    占位记录不算总览数据（待入库状态）。总览里已有同一匹配键、MAC 相同的记录时
    （补 IPv6 的情况），占位记录的 MAC 留空，避免和那条记录撞唯一键。
    认领人填写的归属单位、类型、负责人和备注写进这条占位记录。
    """
    ip = record["ip"]
    mac = clean_mac(record["mac"])
    result = classify_pool_record(db, ip=ip, mac=record["mac"], ipv6=record["ipv6"])
    if result["kind"] == KIND_DONE:
        raise _err(409, "这条记录已经和总览对齐，不需要认领")
    vdc_dept_id = result["dept_id"]
    placeholder_mac = "" if result["kind"] == "FILL_IPV6" else mac
    scope = resolve_org_scope(db, current)
    if vdc_dept_id is not None and not assert_in_scope(vdc_dept_id, scope):
        raise _err(403, "该记录归属的部门不在你的数据范围内，不能认领")

    chosen_org = body.org_node_id if body is not None else None
    dept_id = vdc_dept_id
    if vdc_dept_id is not None:
        # 网段已经给出部门时，匹配键就是这个部门 + IP，认领不能改成别的单位
        if chosen_org is not None and int(chosen_org) != int(vdc_dept_id):
            raise _err(422, "该 IP 的归属单位已由网段确定，请按网段单位认领")
    elif chosen_org is not None:
        dept_id = resolve_write_org_node(db, current, chosen_org, resource_label="资产")
        node = db.query(OrgNode).filter(OrgNode.id == dept_id).first()
        if node is None or node.status != "active":
            raise _err(422, "所属单位已失效，请重新选择")

    # 资产名称：认领人填写优先；没填时用清洗名称，名称不足 2 个字就改用 IP
    discovered_name = (record["host_name"] or "").strip()
    asset_name = discovered_name if 2 <= len(discovered_name) <= 64 else ip
    if body is not None and body.asset_name is not None:
        asset_name = body.asset_name.strip()
        if not (2 <= len(asset_name) <= 64):
            raise _err(422, "资产名称需 2–64 个字符")

    category_l1 = "TERMINAL" if record["asset_type"] == "terminal" else "UNKNOWN"
    category_l2 = None
    owner_name = None
    remark = f"认领待审批：来源记录 {mark.discovery_key}"
    if body is not None and body.category_l1:
        code = _category_code(body.category_l1, _live_category_labels(db))
        if code not in CATEGORY_LABELS or code == "SERVER_LEGACY":
            raise _err(422, "资产类别不合法")
        category_l1 = code
    if body is not None and body.category_l2:
        category_l2 = _clean(body.category_l2)
        try:
            from app.core.asset_categories import assert_category_pair
            assert_category_pair(db, category_l1, category_l2)
        except ValueError as exc:
            raise _err(422, str(exc)) from exc
    if body is not None and body.category_l1:
        owner_name = (body.owner or "").strip()[:128]
        if not owner_name:
            raise _err(422, "请填写责任负责人")
    elif body is not None and body.owner:
        owner_name = body.owner.strip()[:128] or None
    if body is not None and body.remark:
        remark = body.remark.strip()[:500] or remark

    # 同一匹配键下已经有相同的 IP+MAC 记录在审批中：不重复开单
    pending = (
        db.query(DepartmentAsset)
        .filter(
            DepartmentAsset.ip == ip,
            DepartmentAsset.lifecycle_status == "PENDING_INBOUND",
            func.coalesce(DepartmentAsset.org_node_id, 0) == (dept_id or 0),
            func.coalesce(func.trim(DepartmentAsset.mac), "") == placeholder_mac,
        )
        .first()
    )
    if pending is not None:
        raise _err(409, "这条记录已有认领在入库确认中（{}），请等待审批结果".format(pending.asset_code or pending.id))

    code = None
    for _ in range(5):
        candidate = _next_asset_code(db)
        if db.query(DepartmentAsset.id).filter(DepartmentAsset.asset_code == candidate).first() is None:
            code = candidate
            break
    if code is None:
        raise _err(409, "资产编号生成冲突，请重试")
    asset = DepartmentAsset(
        asset_code=code,
        asset_name=asset_name,
        ip=ip,
        mac=placeholder_mac or None,
        # 认领人选定的归属单位优先；没选时用 VDC 反查部门，给不出就空着
        org_node_id=dept_id,
        category_l1=category_l1,
        category_l2=category_l2,
        app_ops_owner=owner_name,
        deploy_env="PROD",
        lifecycle_status="PENDING_INBOUND",
        review_status="PENDING",
        inbound_mode="CLAIM",
        claim_id=mark.id,
        remark=remark,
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
        status="PENDING",
        applicant_id=current.id,
        applied_at=beijing_now(),
        version=1,
    )
    db.add(order)
    db.flush()
    return asset, order


@router.post("/discovery/claim", dependencies=[Depends(require_permission("asset_list", "edit"))])
def claim_discovery(
    body: ClaimIn,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """认领一条发现记录：写入认领配置后开一张入库单，进入入库确认。

    审批通过之前不写总览、不补 MAC、不补 IPv6。标记行不存在时按发现键 upsert 创建。
    """
    mark = (
        db.query(AssetDiscoveryMark)
        .filter(AssetDiscoveryMark.discovery_key == body.discovery_key)
        .first()
    )
    before_status = mark.claim_status if mark is not None else None
    if mark is None:
        mark = _upsert_discovery_mark(db, body.discovery_key)
        before_status = mark.claim_status
    if mark.ledger_asset_id and mark.claim_status == "CLAIMED":
        # 已认领、在审批中的记录不重复开单；未认领的记录即使对上了总览里的原行，也要认领后才能补全
        raise _err(409, "该发现记录已登记为真资产")
    if mark.claim_status == "CLAIMED":
        raise _err(409, "该发现记录已被认领，请刷新")
    if body.version is not None and int(body.version) != int(mark.version or 1):
        raise _err(409, "数据已被其他操作修改，请刷新")
    record = _claim_pool_record(db, mark.discovery_key)
    if record is None:
        raise _err(404, "这条发现记录已不在待认领池里，请刷新")
    try:
        asset, order = _open_claim_order(db, mark, record, current, body)
        mark.claim_status = "CLAIMED"
        mark.claimed_by = current.id
        mark.claimed_at = beijing_now()
        mark.ledger_asset_id = asset.id
        mark.registered_by = current.id
        mark.registered_at = beijing_now()
        mark.version = int(mark.version or 1) + 1
        _write_change(
            db,
            entity_type="CLAIM",
            entity_id=mark.id,
            asset_id=asset.id,
            change_type="STATUS",
            field_name="claim_status",
            before_value=before_status,
            after_value="CLAIMED",
            current=current,
        )
        _audit(db, current, "update", "asset_discovery_mark", mark.discovery_key,
               {"claim": "CLAIMED", "order_no": order.order_no})
        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except ValueError as exc:
        db.rollback()
        raise _err(422, f"认领失败：发现记录的 IP 无法解析（{exc}）") from exc
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        raise _err(409, "认领失败，请刷新后重试") from exc
    return {
        "discovery_key": mark.discovery_key,
        "claim_status": mark.claim_status,
        "version": mark.version,
        "order_no": order.order_no,
        "asset_code": asset.asset_code,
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


def _serialize_order(
    order: AssetLifecycleOrder,
    asset: DepartmentAsset,
    org_names: dict[int, str],
    applicant: str | None,
    category_labels: dict[str, str] | None = None,
) -> dict:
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
        "category_l1_name": _category_name(asset.category_l1, category_labels),
        "category_l2": asset.category_l2 or "",
        "owner": asset.app_ops_owner or "",
        "remark": asset.remark or "",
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
    category_labels = _live_category_labels(db)
    return {
        "items": [
            _serialize_order(o, a, org_names, _user_name(db, o.applicant_id), category_labels)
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


def _require_order_asset_in_scope(
    db: Session, order: AssetLifecycleOrder, current: User,
) -> DepartmentAsset:
    """单据对应资产必须在调用人的组织范围内，否则按不存在处理，不暴露单据是否存在。

    与单据列表 ``_order_base_query`` 的 apply_scope 保持同一口径；审批、退回、
    重新提交、撤回等写操作都要在判断单据状态和提交人之前先过这一层。
    提示语与 ``_get_order`` 的「单据不存在」保持一致，不暴露单据是否存在及其状态。
    """
    asset = db.query(DepartmentAsset).filter(DepartmentAsset.id == order.asset_id).first()
    if asset is None or not assert_in_scope(asset.org_node_id, resolve_org_scope(db, current)):
        raise _err(404, "单据不存在")
    return asset


def _apply_claim_approval(
    db: Session, order: AssetLifecycleOrder, asset: DepartmentAsset, current: User,
) -> dict:
    """认领的入库单审批通过后，把这条待认领记录写入或补全总览。

    匹配键仍按 VDC 规则。判断顺序：
    1. 总览已有同匹配键、MAC 为空的记录：原行保留，把本条 MAC 补进原行，有 IPv6 且原行为空也补上。
    2. 否则总览已有同匹配键、MAC 与本条相同的记录：只补原行空着的 IPv6。
    3. 否则：审批中的这条记录成为总览里新的一行，写入 IP、MAC、IPv6；匹配用到了部门就写入该部门。

    1、2 两种情况合并进原行：审批中的占位记录和它的入库单一并删除，
    原行的其他人工字段不动。返回 ``{"target": 总览记录, "merged": 是否合并进原行}``。
    """
    mark = db.query(AssetDiscoveryMark).filter(AssetDiscoveryMark.id == asset.claim_id).first()
    if mark is None:
        return {"target": asset, "merged": False, "claim": False}
    record = _claim_pool_record(db, mark.discovery_key)
    if record is None:
        # 清洗表里这条来源记录已经没了：没有可写入的 MAC，按普通入库处理
        return {"target": asset, "merged": False, "claim": False}
    ip = record["ip"]
    mac = clean_mac(record["mac"])
    ipv6 = record["ipv6"] or ""
    dept_id = lookup_vdc_dept(db, ip)["org_node_id"]
    # 锁住命中的总览记录：两条不同 MAC 同时审批时，后到的等到先到的提交后再读
    hits = [hit for hit in ledger_hits(db, ip, dept_id, lock=True) if hit.id != asset.id]
    empty_hits = [hit for hit in hits if not clean_mac(hit.mac or "")]
    same_hits = [hit for hit in hits if clean_mac(hit.mac or "") == mac]
    target = empty_hits[0] if empty_hits else (same_hits[0] if same_hits else None)
    reason = f"认领审批通过（来源记录 {mark.discovery_key}）"

    if target is None:
        # 新写一行
        changes = []
        if asset.mac != mac:
            changes.append(("mac", asset.mac, mac))
            asset.mac = mac
        if ipv6 and not (asset.ipv6 or ""):
            changes.append(("ipv6", asset.ipv6, ipv6))
            asset.ipv6 = ipv6
        # 网段给出部门时写回该部门，保证之后仍按部门 + IP 对上；网段给不出时保留认领人选的单位
        if dept_id is not None and asset.org_node_id != dept_id:
            changes.append(("org_node_id", asset.org_node_id, dept_id))
            asset.org_node_id = dept_id
        for field, before, after in changes:
            _write_change(
                db, entity_type="ASSET", entity_id=asset.id, asset_id=asset.id,
                change_type="UPDATE", field_name=field, before_value=before,
                after_value=after, current=current, reason=reason,
            )
        return {"target": asset, "merged": False, "claim": True}

    # 合并进原行：认领时补上的类型、负责人，原行为空时带过去；先删占位记录再改原行，避免唯一键冲突
    claim_category = asset.category_l1
    claim_subtype = asset.category_l2
    claim_owner = asset.app_ops_owner
    db.query(AssetSystemRel).filter(AssetSystemRel.asset_id == asset.id).delete()
    db.query(AssetTagRel).filter(AssetTagRel.asset_id == asset.id).delete()
    from app.models.asset_v7 import AssetApiEndpoint

    db.query(AssetApiEndpoint).filter(AssetApiEndpoint.asset_id == asset.id).delete()
    db.query(AssetDiscoveryLink).filter(AssetDiscoveryLink.asset_id == asset.id).update(
        {AssetDiscoveryLink.asset_id: target.id}, synchronize_session=False
    )
    mark.ledger_asset_id = target.id
    db.flush()
    db.delete(order)
    db.delete(asset)
    db.flush()

    changes = []
    if not clean_mac(target.mac or "") and mac:
        changes.append(("mac", target.mac, mac))
        target.mac = mac
    if ipv6 and not (target.ipv6 or ""):
        changes.append(("ipv6", target.ipv6, ipv6))
        target.ipv6 = ipv6
    if claim_category and claim_category != "UNKNOWN" and (not target.category_l1 or target.category_l1 == "UNKNOWN"):
        changes.append(("category_l1", target.category_l1, claim_category))
        target.category_l1 = claim_category
    if claim_subtype and not (target.category_l2 or ""):
        changes.append(("category_l2", target.category_l2, claim_subtype))
        target.category_l2 = claim_subtype
    if claim_owner and not (target.app_ops_owner or ""):
        changes.append(("app_ops_owner", target.app_ops_owner, claim_owner))
        target.app_ops_owner = claim_owner
    for field, before, after in changes:
        _write_change(
            db, entity_type="ASSET", entity_id=target.id, asset_id=target.id,
            change_type="UPDATE", field_name=field, before_value=before,
            after_value=after, current=current, reason=reason,
        )
    target.version = int(target.version or 1) + 1
    target.updated_by = current.id
    mark.registered_at = mark.registered_at or beijing_now()
    return {"target": target, "merged": True, "claim": True}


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
    """确认入库（V7 §6.3）：入库单 APPROVED，资产 IN_USE。

    认领来的入库单：审批通过后才把这条待认领记录写入或补全总览。
    这里不再自动补 MAC：MAC、IPv6 只来自认领的那条记录；手工录入、导入的记录 MAC 空着就保持空着。
    """
    order = _get_order(db, order_no, "INBOUND")
    asset = _require_order_asset_in_scope(db, order, current)
    if order.status != "PENDING":
        raise _err(409, "该入库单已被处理，请刷新列表")
    if body.version is not None and int(body.version) != int(order.version or 1):
        raise _err(409, "数据已被其他操作修改，请刷新")
    if int(order.applicant_id) == int(current.id):
        raise _err(409, "提交人不能确认本人提交的入库，请联系其他运维人员")
    try:
        claim_result = _apply_claim_approval(db, order, asset, current)
        target = claim_result["target"]
        merged = claim_result["merged"]
        linked = 0
        if not merged:
            order.status = "APPROVED"
            order.reviewer_id = current.id
            order.reviewed_at = beijing_now()
            order.review_comment = _clean(body.comment)
            order.version = int(order.version or 1) + 1
            asset.lifecycle_status = "IN_USE"
            asset.review_status = "APPROVED"
            asset.inbound_at = beijing_now()
            asset.version = int(asset.version or 1) + 1
            # 资产名称以人工登记的值为准，这里不改名称
            db.flush()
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
        else:
            # 合并进原行的入库单已经连同占位记录一起删除，审批结论记在审计日志里
            _write_change(
                db,
                entity_type="ASSET",
                entity_id=target.id,
                asset_id=target.id,
                change_type="STATUS",
                field_name="inbound_order",
                before_value=order.order_no,
                after_value="认领合并进原行",
                current=current,
            )
        # 总览有变化：只回写涉及的这个 IP；回写失败只记警告，不影响已经完成的审批
        pool_status, pool_status_error = sync_pool_inbound_status_safely(
            db, [target.ip] if target.ip else None,
        )
        _audit(db, current, "update", "asset_lifecycle_order", order_no,
               {"action": "approve", "merged_into": target.asset_code if merged else None})
        db.commit()
        return {
            "order_no": order_no, "asset_code": target.asset_code, "linked": linked,
            "merged": merged, "mac": target.mac,
            "pool_status": pool_status, "pool_status_error": pool_status_error,
        }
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
    asset = _require_order_asset_in_scope(db, order, current)
    if order.status != "PENDING":
        raise _err(409, "该入库单已被处理，请刷新列表")
    if body.version is not None and int(body.version) != int(order.version or 1):
        raise _err(409, "数据已被其他操作修改，请刷新")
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
    "/inbound/orders/{order_no}/resubmit",
    dependencies=[Depends(require_permission("asset_list", "edit"))],
)
def resubmit_inbound(
    order_no: str,
    body: OrderActionIn,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """退回后重新提交：重开同一张入库单（每条资产只有一张入库单）。

    只有原提交人可以重新提交。提交人先在台账里改好这条资产，再从这里重新提交。
    重开后提交人不变，仍按这张单的提交人判断，提交人不能确认本人提交的入库。
    认领登记的对应关系保持不变，这条发现记录在认领池里仍是「已认领」，
    重开的单确认入库后显示「已入库」。
    """
    order = _get_order(db, order_no, "INBOUND")
    asset = _require_order_asset_in_scope(db, order, current)
    if order.status != "REJECTED":
        raise _err(409, "只有已退回的入库单可以重新提交")
    if int(order.applicant_id) != int(current.id):
        raise _err(403, "只有原提交人可以重新提交这张入库单")
    if body.version is not None and int(body.version) != int(order.version or 1):
        raise _err(409, "数据已被其他操作修改，请刷新")
    if asset.lifecycle_status != "PENDING_INBOUND" or asset.review_status != "REJECTED":
        raise _err(409, "这条资产已经重新提交或不在待入库状态，请刷新")
    now = beijing_now()
    # applicant_id 不改：重开后提交人仍是原来那位
    order.status = "PENDING"
    order.applied_at = now
    order.resubmitted_at = now
    order.resubmit_count = int(order.resubmit_count or 0) + 1
    # 上一次的审批结论清掉；退回原因留在字段流水和审计日志里
    order.reviewer_id = None
    order.reviewed_at = None
    order.review_comment = None
    order.version = int(order.version or 1) + 1
    asset.review_status = "PENDING"
    asset.version = int(asset.version or 1) + 1
    _write_change(
        db,
        entity_type="ASSET",
        entity_id=asset.id,
        asset_id=asset.id,
        change_type="STATUS",
        field_name="review_status",
        before_value="REJECTED",
        after_value="PENDING",
        current=current,
        reason=_clean(body.comment) or None,
    )
    _audit(db, current, "update", "asset_lifecycle_order", order_no, {"action": "resubmit"})
    db.commit()
    return {
        "order_no": order_no, "asset_code": asset.asset_code, "status": "PENDING",
        "resubmit_count": order.resubmit_count,
    }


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
    category_labels = _live_category_labels(db)
    return {
        "items": [
            _serialize_order(o, a, org_names, _user_name(db, o.applicant_id), category_labels)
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
    asset = _require_order_asset_in_scope(db, order, current)
    if order.status != "PENDING":
        raise _err(409, "该退库单已被处理，请刷新列表")
    if body.version is not None and int(body.version) != int(order.version or 1):
        raise _err(409, "数据已被其他操作修改，请刷新")
    if int(order.applicant_id) == int(current.id):
        raise _err(409, "申请人不能审批本人提交的退库申请")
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
    _require_order_asset_in_scope(db, order, current)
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
    _require_order_asset_in_scope(db, order, current)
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


# ============ 发现来源同步状态（V7 API-A33 的数据侧接口） ============

@router.get("/discovery/sources", dependencies=[Depends(require_permission("asset_list", "view"))])
def list_discovery_sources(db: Session = Depends(get_db)) -> dict:
    """发现来源的记录数与同步健康状态。

    记录数取认领池视图实时统计（只有进了认领池的来源）；同步状态取 ``asset_source_sync_state``，
    没有状态行时返回 ``UNKNOWN``，前端据此标注「数据可能不全」。
    """
    pool = _discovery_pool_subquery()
    count_rows = db.execute(
        select(pool.c.source_code, func.count()).group_by(pool.c.source_code)
    ).all()
    counts = {str(code): int(total) for code, total in count_rows}
    states = {str(item.source_code): item for item in db.query(AssetSourceSyncState).all()}

    items = []
    # 综合运管、政务云等不进认领池的来源不再列出
    for code in sorted(counts):
        state = states.get(code)
        items.append({
            "source_code": code,
            "source_label": DISCOVERY_SOURCE_LABELS.get(code, code),
            "record_count": counts.get(code, 0),
            "last_run_at": to_beijing_iso(state.last_run_at) if state else None,
            "last_success_at": to_beijing_iso(state.last_success_at) if state else None,
            "last_status": state.last_status if state else "UNKNOWN",
            "completeness": float(state.completeness) if state and state.completeness is not None else None,
            "affected_entity": state.affected_entity if state else None,
        })
    return {"items": items, "total": len(items)}


# ============ 录入草稿（V7 API-A08） ============

class DraftIn(BaseModel):
    """草稿内容：表单类型 + 当前步骤 + 任意表单快照。"""

    form_type: str = Field("SINGLE", pattern="^(SINGLE|SYSTEM)$")
    current_step: int = Field(1, ge=1, le=20)
    payload: dict = Field(default_factory=dict)


def _draft_expires_at(now: datetime | None = None) -> datetime:
    """草稿过期时间：默认 30 天。"""
    return (now or beijing_now()) + timedelta(days=DRAFT_TTL_DAYS)


def _serialize_draft(draft: AssetEntryDraft) -> dict:
    return {
        "id": draft.id,
        "draft_key": draft.draft_key,
        "form_type": draft.form_type,
        "current_step": draft.current_step,
        "payload": draft.payload or {},
        "status": draft.status,
        "expires_at": to_beijing_iso(draft.expires_at),
        "updated_at": to_beijing_iso(draft.updated_at),
        "version": draft.version,
    }


@router.get("/drafts", dependencies=[Depends(require_permission("asset_list", "view"))])
def list_drafts(
    form_type: str | None = Query(None),
    include_expired: bool = Query(False),
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """当前用户的录入草稿（默认不含已过期）。"""
    query = db.query(AssetEntryDraft).filter(
        AssetEntryDraft.owner_id == current.id,
        AssetEntryDraft.status == "ACTIVE",
    )
    if form_type:
        query = query.filter(AssetEntryDraft.form_type == form_type.upper())
    rows = query.order_by(AssetEntryDraft.updated_at.desc()).limit(100).all()
    now = beijing_now()
    if not include_expired:
        rows = [row for row in rows if row.expires_at is None or row.expires_at > now]
    return {"items": [_serialize_draft(row) for row in rows], "total": len(rows)}


@router.put("/drafts/{draft_key}", dependencies=[Depends(require_permission("asset_list", "edit"))])
def save_draft(
    draft_key: str,
    body: DraftIn,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """保存草稿（同一用户 + 表单类型 + 草稿键唯一，存在则覆盖）。"""
    key = (draft_key or "").strip()
    if not key:
        raise _err(422, "草稿键不能为空")
    draft = (
        db.query(AssetEntryDraft)
        .filter(
            AssetEntryDraft.owner_id == current.id,
            AssetEntryDraft.form_type == body.form_type,
            AssetEntryDraft.draft_key == key,
        )
        .first()
    )
    if draft is None:
        draft = AssetEntryDraft(
            owner_id=current.id,
            form_type=body.form_type,
            draft_key=key,
            current_step=body.current_step,
            payload=body.payload,
            status="ACTIVE",
            expires_at=_draft_expires_at(),
            version=1,
        )
        db.add(draft)
    else:
        draft.current_step = body.current_step
        draft.payload = body.payload
        draft.status = "ACTIVE"
        draft.expires_at = _draft_expires_at()
        draft.version = int(draft.version or 1) + 1
    db.commit()
    db.refresh(draft)
    return _serialize_draft(draft)


@router.delete("/drafts/{draft_key}", dependencies=[Depends(require_permission("asset_list", "edit"))])
def delete_draft(
    draft_key: str,
    form_type: str = Query("SINGLE", pattern="^(SINGLE|SYSTEM)$"),
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """删除草稿（提交或放弃时调用）。"""
    deleted = (
        db.query(AssetEntryDraft)
        .filter(
            AssetEntryDraft.owner_id == current.id,
            AssetEntryDraft.form_type == form_type,
            AssetEntryDraft.draft_key == draft_key.strip(),
        )
        .delete(synchronize_session=False)
    )
    db.commit()
    return {"deleted": bool(deleted)}


# ============ 信息系统别名与合并（V7 API-A12） ============

class AliasIn(BaseModel):
    alias_name: str = Field(..., min_length=1, max_length=128)


class MergeIn(BaseModel):
    target_system_id: int
    reason: str | None = Field(None, max_length=200)


def _normalize_alias(name: str) -> str:
    """别名归一：去空白、统一大小写，作为唯一键。"""
    return re.sub(r"\s+", "", name or "").strip().lower()


def _merge_blockers(source: BusinessSystem | None, target: BusinessSystem | None) -> list[str]:
    """合并前置校验，返回阻断原因（空列表表示可合并）。"""
    if source is None or target is None:
        return ["系统不存在"]
    if int(source.id) == int(target.id):
        return ["不能合并到自身"]
    if source.status == "MERGED":
        return ["源系统已合并"]
    if target.status != "ACTIVE":
        return ["目标系统不是有效状态"]
    return []


@router.get(
    "/systems/{system_id}/aliases",
    dependencies=[Depends(require_permission("asset_list", "view"))],
)
def list_system_aliases(system_id: int, db: Session = Depends(get_db)) -> dict:
    """系统的别名列表。"""
    system = db.query(BusinessSystem).filter(BusinessSystem.id == system_id).first()
    if system is None:
        raise _err(404, "信息系统不存在")
    rows = (
        db.query(BusinessSystemAlias)
        .filter(BusinessSystemAlias.system_id == system_id)
        .order_by(BusinessSystemAlias.id)
        .all()
    )
    return {
        "items": [
            {"id": row.id, "alias_name": row.alias_name, "normalized_alias": row.normalized_alias,
             "source": row.source, "created_at": to_beijing_iso(row.created_at)}
            for row in rows
        ],
        "total": len(rows),
    }


@router.post(
    "/systems/{system_id}/aliases",
    status_code=201,
    dependencies=[Depends(require_permission("asset_list", "edit"))],
)
def create_system_alias(
    system_id: int,
    body: AliasIn,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """新增系统别名（导入匹配时按别名识别）。"""
    system = db.query(BusinessSystem).filter(BusinessSystem.id == system_id).first()
    if system is None:
        raise _err(404, "信息系统不存在")
    name = body.alias_name.strip()
    normalized = _normalize_alias(name)
    if not normalized:
        raise _err(422, "别名不能为空")
    if normalized == _normalize_alias(system.system_name):
        raise _err(409, "别名不能与系统名称相同")
    duplicate = (
        db.query(BusinessSystemAlias)
        .filter(BusinessSystemAlias.normalized_alias == normalized)
        .first()
    )
    if duplicate is not None:
        raise _err(409, f"该别名已被系统 #{duplicate.system_id} 使用")
    alias = BusinessSystemAlias(
        system_id=system_id,
        alias_name=name,
        normalized_alias=normalized,
        source="MANUAL",
    )
    db.add(alias)
    _audit(db, current, "create", "business_system_alias", name, {"system_id": system_id})
    db.commit()
    db.refresh(alias)
    return {"id": alias.id, "alias_name": alias.alias_name}


@router.delete("/aliases/{alias_id}", dependencies=[Depends(require_permission("asset_list", "edit"))])
def delete_system_alias(
    alias_id: int,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """删除系统别名。"""
    alias = db.query(BusinessSystemAlias).filter(BusinessSystemAlias.id == alias_id).first()
    if alias is None:
        raise _err(404, "别名不存在")
    db.delete(alias)
    _audit(db, current, "delete", "business_system_alias", str(alias_id), {})
    db.commit()
    return {"deleted": True}


@router.post(
    "/systems/{system_id}/merge",
    dependencies=[Depends(require_permission("asset_list", "edit"))],
)
def merge_system(
    system_id: int,
    body: MergeIn,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """把源系统合并到目标系统：资产关联、子系统、别名整体迁移，源系统标记 MERGED。"""
    source = db.query(BusinessSystem).filter(BusinessSystem.id == system_id).first()
    target = db.query(BusinessSystem).filter(BusinessSystem.id == body.target_system_id).first()
    blockers = _merge_blockers(source, target)
    if blockers:
        raise _err(409, "；".join(blockers))
    assert source is not None and target is not None

    # 1) 资产↔系统关联迁移：目标已有同资产关联时删除重复，主系统标记保留到目标
    target_rels = {
        int(rel.asset_id): rel
        for rel in db.query(AssetSystemRel).filter(AssetSystemRel.system_id == target.id).all()
    }
    moved = 0
    for rel in db.query(AssetSystemRel).filter(AssetSystemRel.system_id == source.id).all():
        existing = target_rels.get(int(rel.asset_id))
        if existing is not None:
            if rel.is_primary and not existing.is_primary:
                existing.is_primary = True
            db.delete(rel)
            continue
        rel.system_id = target.id
        moved += 1

    # 2) 子系统迁移：同名子系统合并到目标
    target_subs = {
        sub.subsystem_name: sub
        for sub in db.query(BusinessSubsystem).filter(BusinessSubsystem.system_id == target.id).all()
    }
    for sub in db.query(BusinessSubsystem).filter(BusinessSubsystem.system_id == source.id).all():
        if sub.subsystem_name in target_subs:
            db.delete(sub)
        else:
            sub.system_id = target.id

    # 3) 台账主系统回写（子系统清空，避免指向已删除的子系统）
    db.query(DepartmentAsset).filter(DepartmentAsset.system_id == source.id).update(
        {
            "system_id": target.id,
            "system_name": target.system_name,
            "subsystem_id": None,
            "subsystem_name": None,
        },
        synchronize_session=False,
    )

    # 4) 别名迁移
    db.query(BusinessSystemAlias).filter(BusinessSystemAlias.system_id == source.id).update(
        {"system_id": target.id}, synchronize_session=False
    )

    # 5) 源系统标记合并
    source.status = "MERGED"
    source.merged_into_id = target.id
    source.version = int(source.version or 1) + 1
    source.updated_by = current.id
    _write_change(
        db,
        entity_type="SYSTEM",
        entity_id=source.id,
        asset_id=None,
        change_type="STATUS",
        field_name="merge",
        before_value="ACTIVE",
        after_value=f"MERGED->{target.id}",
        current=current,
        reason=body.reason,
    )
    _audit(
        db, current, "update", "business_system", str(source.id),
        {"action": "merge", "target": target.id, "moved_relations": moved},
    )
    db.commit()
    return {
        "source_system_id": source.id,
        "target_system_id": target.id,
        "moved_relations": moved,
        "status": source.status,
    }
