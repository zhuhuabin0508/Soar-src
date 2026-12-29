"""资产模块 V7 API：标签、趋势、机房、API 资产、网段。

对应《资产模块开发需求说明书 V7.0》第 9 章接口清单：

- 分类标签：``/tags``（字典）、``/tags/batch``（批量打标）、``/tags/changes``
- 趋势看板：``/metrics/trend``
- 机房：``/rooms``（D1 数据待导入，先建表与页面空态）
- API 资产：``/apis``（D2 数据待导入）
- 网段：``/segments``（VDC 安全域 / 部门业务域）
- 台账反查：``/linkage/ledger?ip=``（关联分析与暴露面下钻）

权限沿用 ``asset_list:*`` 与 ``asset_overview:view``，见 ``asset_v7.py`` 说明。
"""
from __future__ import annotations

import ipaddress
import uuid
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.core.audit import log_audit
from app.core.data_access import apply_scope, get_scope_context
from app.core.data_scope import assert_in_scope, org_name_map, resolve_org_scope
from app.core.timezone import beijing_now, to_beijing_iso
from app.database import get_db
from app.dependencies import get_current_user, require_permission
from app.models.asset import Asset
from app.core.asset_categories import category_tree, ensure_categories
from app.models.asset_v7 import (
    ApiAsset,
    AssetCategory,
    AssetDiscoveryLink,
    AssetFieldChange,
    AssetLifecycleOrder,
    AssetSourceSyncState,
    AssetSystemRel,
    AssetTagDict,
    AssetTagRel,
    BusinessSystem,
    NetworkSegment,
    NetworkSegmentSystem,
    ServerRoom,
)
from app.models.department_asset import DepartmentAsset
from app.models.org_node import OrgNode
from app.models.user import User

router = APIRouter(
    prefix="/asset/v7",
    tags=["asset-v7-meta"],
    dependencies=[Depends(get_current_user)],
)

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
SEGMENT_TYPE_LABELS: dict[str, str] = {
    "VDC_SAFETY": "安全域（VDC）",
    "DEPT_BUSINESS": "业务域（部门）",
    "OFFICE": "办公网",
    "PROD": "生产网",
    "DMZ": "DMZ",
    "PUBLIC": "公网",
}
INBOUND_MODE_LABELS: dict[str, str] = {
    "MANUAL": "手工录入",
    "SYSTEM_ENTRY": "按系统录入",
    "BATCH_IMPORT": "批量导入",
    "CLAIM": "认领入库",
}


def _err(status: int, detail: str) -> HTTPException:
    return HTTPException(status_code=status, detail=detail)


def _clean(value: str | None) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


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


# ============ 分类标签 ============

class TagIn(BaseModel):
    dimension_code: str = Field(..., pattern="^(RISK|ASSET_SUBTYPE)$")
    tag_code: str = Field(..., min_length=2, max_length=32)
    tag_name: str = Field(..., min_length=1, max_length=32)
    applicable_category: str | None = Field(None, max_length=32)
    sort_no: int = 0
    status: str = Field("ACTIVE", pattern="^(ACTIVE|DISABLED)$")


class BatchTagIn(BaseModel):
    asset_codes: list[str] = Field(default_factory=list, max_length=1000)
    risk: str | None = Field(None, pattern="^(HIGH|MEDIUM|LOW|NONE)$")
    subtype: str | None = Field(None, max_length=32)
    reason: str = Field(..., min_length=2, max_length=200)


@router.get("/tags", dependencies=[Depends(require_permission("asset_list", "view"))])
def list_tags(
    dimension: str | None = Query(None),
    db: Session = Depends(get_db),
) -> dict:
    """标签字典（V7 §4.8.2 Tab1）。"""
    query = db.query(AssetTagDict)
    if dimension:
        query = query.filter(AssetTagDict.dimension_code == dimension.upper())
    rows = query.order_by(
        AssetTagDict.dimension_code, AssetTagDict.sort_no, AssetTagDict.id
    ).all()
    return {
        "items": [
            {
                "id": r.id,
                "dimension_code": r.dimension_code,
                "tag_code": r.tag_code,
                "tag_name": r.tag_name,
                "applicable_category": r.applicable_category,
                "sort_no": r.sort_no,
                "is_system": r.is_system,
                "status": r.status,
            }
            for r in rows
        ]
    }


@router.post("/tags", status_code=201, dependencies=[Depends(require_permission("asset_list", "edit"))])
def create_tag(
    body: TagIn,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """新增标签（系统内置标签不可新增重复编码）。"""
    dup = (
        db.query(AssetTagDict)
        .filter(
            AssetTagDict.dimension_code == body.dimension_code,
            AssetTagDict.tag_code == body.tag_code,
        )
        .first()
    )
    if dup is not None:
        raise _err(409, "标签编码已存在")
    tag = AssetTagDict(
        dimension_code=body.dimension_code,
        tag_code=body.tag_code,
        tag_name=body.tag_name,
        applicable_category=_clean(body.applicable_category),
        sort_no=body.sort_no,
        is_system=False,
        status=body.status,
    )
    db.add(tag)
    _audit(db, current, "create", "asset_tag_dict", body.tag_code, {})
    db.commit()
    return {"id": tag.id}


@router.put("/tags/{tag_id}", dependencies=[Depends(require_permission("asset_list", "edit"))])
def update_tag(
    tag_id: int,
    body: TagIn,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """编辑标签（系统内置不可停用，V7 §4.8.2）。"""
    tag = db.query(AssetTagDict).filter(AssetTagDict.id == tag_id).first()
    if tag is None:
        raise _err(404, "标签不存在")
    if tag.is_system and body.status == "DISABLED":
        raise _err(409, "系统内置标签不可停用")
    tag.tag_name = body.tag_name
    tag.applicable_category = _clean(body.applicable_category)
    tag.sort_no = body.sort_no
    tag.status = body.status
    _audit(db, current, "update", "asset_tag_dict", tag.tag_code, {})
    db.commit()
    return {"id": tag.id}


@router.post("/tags/batch", dependencies=[Depends(require_permission("asset_list", "edit"))])
def batch_tag_assets(
    body: BatchTagIn,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """批量打标（V7 §4.8.2 Tab2）。变更原因必填，逐条独立事务。"""
    if not body.asset_codes:
        raise _err(422, "请选择要打标的资产范围")
    if body.risk is None and body.subtype is None:
        raise _err(422, "请至少选择一项要修改的标签")
    risk_code = None
    if body.risk and body.risk != "NONE":
        risk_code = f"RISK_{body.risk}"
    subtype = (
        db.query(AssetTagDict)
        .filter(
            AssetTagDict.tag_code == body.subtype,
            AssetTagDict.dimension_code == "ASSET_SUBTYPE",
            AssetTagDict.status == "ACTIVE",
        )
        .first()
        if body.subtype
        else None
    )
    if body.subtype and subtype is None:
        raise _err(422, "子类标签不存在或已停用")

    success, skipped, failed = 0, 0, []
    for code in body.asset_codes:
        try:
            asset = (
                db.query(DepartmentAsset)
                .filter(DepartmentAsset.asset_code == code)
                .first()
            )
            if asset is None:
                failed.append({"asset_code": code, "reason": "资产不存在"})
                db.rollback()
                continue
            if not assert_in_scope(asset.org_node_id, resolve_org_scope(db, current)):
                failed.append({"asset_code": code, "reason": "无权限"})
                db.rollback()
                continue
            changed = []
            if body.risk is not None:
                changed.extend(_apply_tag_dimension(db, asset, "RISK", risk_code, current, body.reason))
            if body.subtype is not None:
                category = (asset.category_l1 or "").upper()
                if subtype.applicable_category == "TERMINAL" and category != "TERMINAL":
                    failed.append({"asset_code": code, "reason": "资产类别与终端子类不匹配"})
                    db.rollback()
                    continue
                if subtype.applicable_category == "IOT" and category != "IOT":
                    failed.append({"asset_code": code, "reason": "资产类别与物联网子类不匹配"})
                    db.rollback()
                    continue
                changed.extend(
                    _apply_tag_dimension(
                        db, asset, "ASSET_SUBTYPE", subtype.tag_code, current, body.reason
                    )
                )
            if changed:
                db.commit()
                success += 1
            else:
                db.rollback()
                skipped += 1
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            failed.append({"asset_code": code, "reason": str(exc)})
    _audit(
        db,
        current,
        "update",
        "asset_tag_rel",
        "batch",
        {"success": success, "skipped": skipped, "failed": len(failed), "reason": body.reason},
    )
    db.commit()
    return {"success": success, "skipped": skipped, "failed": failed}


def _apply_tag_dimension(
    db: Session,
    asset: DepartmentAsset,
    dimension: str,
    tag_code: str | None,
    current: User,
    reason: str,
) -> list[str]:
    """更新单个维度的标签，返回实际变更的维度。"""
    current_rel = (
        db.query(AssetTagRel)
        .filter(AssetTagRel.asset_id == asset.id, AssetTagRel.dimension_code == dimension)
        .first()
    )
    current_tag = (
        db.query(AssetTagDict).filter(AssetTagDict.id == current_rel.tag_id).first()
        if current_rel
        else None
    )
    if tag_code is None:
        if current_rel is None:
            return []
        db.delete(current_rel)
        _write_change(db, asset, dimension, current_tag.tag_name if current_tag else None, None, current, reason)
        return [dimension]
    tag = db.query(AssetTagDict).filter(AssetTagDict.tag_code == tag_code).first()
    if tag is None:
        raise _err(422, "标签不存在")
    if current_tag and current_tag.tag_code == tag_code:
        return []
    if current_rel is None:
        db.add(
            AssetTagRel(
                asset_id=asset.id,
                tag_id=tag.id,
                dimension_code=dimension,
                created_by=current.id,
            )
        )
    else:
        current_rel.tag_id = tag.id
    _write_change(
        db,
        asset,
        dimension,
        current_tag.tag_name if current_tag else None,
        tag.tag_name,
        current,
        reason,
    )
    return [dimension]


def _write_change(
    db: Session,
    asset: DepartmentAsset,
    field_name: str,
    before_value: str | None,
    after_value: str | None,
    current: User,
    reason: str,
) -> None:
    db.add(
        AssetFieldChange(
            entity_type="TAG",
            entity_id=asset.id,
            asset_id=asset.id,
            change_type="TAG_CHANGE",
            field_name=field_name,
            before_value=before_value,
            after_value=after_value,
            reason=reason,
            source="UI",
            operator_id=current.id,
            operator_name=current.username,
        )
    )


@router.get("/tags/changes", dependencies=[Depends(require_permission("asset_list", "view"))])
def tag_changes(
    days: int = Query(30, ge=1, le=365),
    dimension: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """标签变更记录（V7 §4.8.2 Tab3，来源 asset_field_changes）。"""
    ctx = get_scope_context(db, current)
    query = (
        db.query(AssetFieldChange, DepartmentAsset)
        .join(DepartmentAsset, DepartmentAsset.id == AssetFieldChange.asset_id)
        .filter(
            AssetFieldChange.change_type == "TAG_CHANGE",
            AssetFieldChange.created_at >= beijing_now() - timedelta(days=days),
        )
    )
    if dimension:
        query = query.filter(AssetFieldChange.field_name == dimension.upper())
    query = apply_scope(query, DepartmentAsset, ctx)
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
                "id": c.id,
                "asset_code": a.asset_code,
                "asset_name": a.asset_name,
                "dimension": c.field_name,
                "before_value": c.before_value,
                "after_value": c.after_value,
                "reason": c.reason,
                "operator_name": c.operator_name,
                "source": c.source,
                "created_at": to_beijing_iso(c.created_at),
            }
            for c, a in rows
        ],
        "total": total,
        "page": page,
        "size": page_size,
    }


# ============ 趋势看板 ============

@router.get("/metrics/trend", dependencies=[Depends(require_permission("asset_overview", "view"))])
def metrics_trend(
    months: int = Query(12, ge=1, le=36),
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """资产趋势（V7 §5.4）：月度入退库、期末总量、类别分布、单位 Top10。

    口径：入库/退库以订单 ``reviewed_at`` 落在区间为准；期末总量按
    ``inbound_at < end AND (outbound_at IS NULL OR outbound_at >= end)``。
    """
    ctx = get_scope_context(db, current)
    now = beijing_now()
    # 近 N 个自然月（含本月）
    month_starts: list[datetime] = []
    year, month = now.year, now.month
    for _ in range(months):
        month_starts.append(datetime(year, month, 1))
        month -= 1
        if month == 0:
            month = 12
            year -= 1
    month_starts.reverse()

    series = []
    for index, start in enumerate(month_starts):
        if start.month == 12:
            end = datetime(start.year + 1, 1, 1)
        else:
            end = datetime(start.year, start.month + 1, 1)
        inbound = (
            apply_scope(
                db.query(func.count(AssetLifecycleOrder.id))
                .join(DepartmentAsset, DepartmentAsset.id == AssetLifecycleOrder.asset_id)
                .filter(
                    AssetLifecycleOrder.order_type == "INBOUND",
                    AssetLifecycleOrder.status == "APPROVED",
                    AssetLifecycleOrder.reviewed_at >= start,
                    AssetLifecycleOrder.reviewed_at < end,
                ),
                DepartmentAsset,
                ctx,
            ).scalar()
            or 0
        )
        outbound = (
            apply_scope(
                db.query(func.count(AssetLifecycleOrder.id))
                .join(DepartmentAsset, DepartmentAsset.id == AssetLifecycleOrder.asset_id)
                .filter(
                    AssetLifecycleOrder.order_type == "OUTBOUND",
                    AssetLifecycleOrder.status == "APPROVED",
                    AssetLifecycleOrder.reviewed_at >= start,
                    AssetLifecycleOrder.reviewed_at < end,
                ),
                DepartmentAsset,
                ctx,
            ).scalar()
            or 0
        )
        period_end = (
            apply_scope(
                db.query(func.count(DepartmentAsset.id)).filter(
                    DepartmentAsset.inbound_at.is_not(None),
                    DepartmentAsset.inbound_at < end,
                    or_(
                        DepartmentAsset.outbound_at.is_(None),
                        DepartmentAsset.outbound_at >= end,
                    ),
                ),
                DepartmentAsset,
                ctx,
            ).scalar()
            or 0
        )
        series.append(
            {
                "month": f"{start.year}-{start.month:02d}",
                "inbound": int(inbound),
                "outbound": int(outbound),
                "net": int(inbound) - int(outbound),
                "period_end": int(period_end),
                "is_current": index == len(month_starts) - 1,
            }
        )

    in_use_query = apply_scope(
        db.query(DepartmentAsset).filter(DepartmentAsset.lifecycle_status == "IN_USE"),
        DepartmentAsset,
        ctx,
    )
    total_in_use = in_use_query.count()
    pending_inbound = apply_scope(
        db.query(DepartmentAsset).filter(
            DepartmentAsset.lifecycle_status == "PENDING_INBOUND",
            DepartmentAsset.review_status == "PENDING",
        ),
        DepartmentAsset,
        ctx,
    ).count()

    # 类别分布
    category_rows = (
        apply_scope(
            db.query(DepartmentAsset.category_l1, func.count(DepartmentAsset.id)).filter(
                DepartmentAsset.lifecycle_status == "IN_USE"
            ),
            DepartmentAsset,
            ctx,
        )
        .group_by(DepartmentAsset.category_l1)
        .all()
    )
    categories = [
        {
            "code": code or "UNKNOWN",
            "name": CATEGORY_LABELS.get(code or "UNKNOWN", "未知"),
            "count": int(count),
        }
        for code, count in category_rows
    ]

    # 所属单位 Top10
    org_rows = (
        apply_scope(
            db.query(DepartmentAsset.org_node_id, func.count(DepartmentAsset.id)).filter(
                DepartmentAsset.lifecycle_status == "IN_USE"
            ),
            DepartmentAsset,
            ctx,
        )
        .group_by(DepartmentAsset.org_node_id)
        .order_by(func.count(DepartmentAsset.id).desc())
        .limit(10)
        .all()
    )
    org_names = org_name_map(db, [row[0] for row in org_rows])
    orgs = [
        {
            "org_node_id": org_id,
            "org_name": org_names.get(int(org_id), "未归属") if org_id else "未归属",
            "count": int(count),
        }
        for org_id, count in org_rows
    ]

    # 入库方式构成
    mode_rows = (
        apply_scope(
            db.query(DepartmentAsset.inbound_mode, func.count(DepartmentAsset.id)).filter(
                DepartmentAsset.lifecycle_status == "IN_USE"
            ),
            DepartmentAsset,
            ctx,
        )
        .group_by(DepartmentAsset.inbound_mode)
        .all()
    )
    inbound_modes = [
        {
            "code": mode or "UNKNOWN",
            "name": INBOUND_MODE_LABELS.get(mode or "", "未知"),
            "count": int(count),
        }
        for mode, count in mode_rows
    ]

    # 数据完整率（V7 M-T08）：扣除缺所属单位/缺类别/缺关联系统的 IN_USE 资产去重数
    missing_org = in_use_query.filter(DepartmentAsset.org_node_id.is_(None)).count()
    missing_category = in_use_query.filter(DepartmentAsset.category_l1.is_(None)).count()
    missing_system = in_use_query.filter(DepartmentAsset.system_id.is_(None)).count()
    missing_any = in_use_query.filter(
        or_(
            DepartmentAsset.org_node_id.is_(None),
            DepartmentAsset.category_l1.is_(None),
            DepartmentAsset.system_id.is_(None),
        )
    ).count()
    complete = total_in_use - max(int(missing_any), 0)
    completeness = round((complete / total_in_use) * 100, 2) if total_in_use else None

    # 来源同步状态
    sync_rows = db.query(AssetSourceSyncState).all()
    return {
        "kpi": {
            "total_in_use": int(total_in_use),
            "pending_inbound": int(pending_inbound),
            "current_month_inbound": series[-1]["inbound"] if series else 0,
            "current_month_outbound": series[-1]["outbound"] if series else 0,
            "current_month_net": series[-1]["net"] if series else 0,
            "completeness": completeness,
        },
        "series": series,
        "categories": categories,
        "orgs": orgs,
        "inbound_modes": inbound_modes,
        "quality": {
            "missing_org": int(missing_org),
            "missing_category": int(missing_category),
            "missing_system": int(missing_system),
        },
        "sync_states": [
            {
                "source_code": s.source_code,
                "source_name": s.source_name,
                "last_status": s.last_status,
                "last_success_at": to_beijing_iso(s.last_success_at),
                "affected_entity": s.affected_entity,
                "message": s.message,
            }
            for s in sync_rows
        ],
        "as_of": to_beijing_iso(now),
    }


# ============ 机房 ============

class RoomIn(BaseModel):
    room_name: str = Field(..., min_length=1, max_length=64)
    location: str | None = Field(None, max_length=200)
    status: str | None = Field(None, pattern="^(ACTIVE|DISABLED)$")
    remark: str | None = Field(None, max_length=500)
    version: int | None = None


def _room_status_label(status: str | None) -> str:
    """ACTIVE 在用、DISABLED 停用；历史值（启用 / 运营中等）一律按在用显示。"""
    return "停用" if status == "DISABLED" else "在用"


def _user_names(db: Session, user_ids: list[int]) -> dict[int, str]:
    ids = sorted({int(uid) for uid in user_ids if uid})
    if not ids:
        return {}
    rows = db.query(User.id, User.username).filter(User.id.in_(ids)).all()
    return {int(uid): username for uid, username in rows}


def _next_room_code(db: Session) -> str:
    """页面不填机房编码时自动生成，保证唯一。"""
    while True:
        code = f"ROOM-{uuid.uuid4().hex[:6].upper()}"
        if db.query(ServerRoom.id).filter(ServerRoom.room_code == code).first() is None:
            return code


def _room_bound_count(db: Session, room: ServerRoom) -> int:
    """该机房绑定的资产数：``room_id`` 指到该机房，或扩展字段里存过该机房名称的都算。

    入库、流转中、退库的资产都算绑定，不区分生命周期状态；只判断有没有绑定。
    """
    by_room_id = int(
        db.query(func.count(DepartmentAsset.id))
        .filter(DepartmentAsset.room_id == room.id)
        .scalar()
        or 0
    )
    if by_room_id:
        return by_room_id
    name = (room.room_name or "").strip()
    if not name:
        return 0
    # extra_fields 里的 room_name 是历史导入对不上机房时留下的名称，也算绑定
    for _row_id, extra in (
        db.query(DepartmentAsset.id, DepartmentAsset.extra_fields)
        .filter(DepartmentAsset.extra_fields.isnot(None))
        .yield_per(500)
    ):
        if isinstance(extra, dict) and str(extra.get("room_name") or "").strip() == name:
            return 1
    return 0


@router.get("/rooms", dependencies=[Depends(require_permission("asset_list", "view"))])
def list_rooms(
    keyword: str = Query("", max_length=64),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
) -> dict:
    """机房列表：在用和停用都返回，供机房信息管理页维护。"""
    query = db.query(ServerRoom)
    if keyword:
        like = f"%{keyword.strip()}%"
        query = query.filter(
            or_(ServerRoom.room_name.ilike(like), ServerRoom.location.ilike(like))
        )
    total = query.order_by(None).count()
    rows = (
        query.order_by(ServerRoom.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    creators = _user_names(db, [int(r.created_by) for r in rows if r.created_by])
    return {
        "items": [
            {
                "id": r.id,
                "room_code": r.room_code,
                "room_name": r.room_name,
                "location": r.location,
                "status": r.status,
                "status_label": _room_status_label(r.status),
                "remark": r.remark,
                "source": r.source,
                "created_by": r.created_by,
                "created_by_name": creators.get(int(r.created_by)) if r.created_by else None,
                "created_at": to_beijing_iso(r.created_at),
                "version": r.version,
            }
            for r in rows
        ],
        "total": total,
        "page": page,
        "size": page_size,
    }


@router.post("/rooms", status_code=201, dependencies=[Depends(require_permission("asset_list", "edit"))])
def create_room(
    body: RoomIn,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    name = (body.room_name or "").strip()
    if not name:
        raise _err(422, "机房名称不能为空")
    dup = db.query(ServerRoom).filter(ServerRoom.room_name == name).first()
    if dup is not None:
        raise _err(409, "机房名称已存在")
    room = ServerRoom(
        room_code=_next_room_code(db),
        room_name=name,
        location=_clean(body.location),
        status=body.status or "ACTIVE",
        remark=_clean(body.remark),
        source="MANUAL",
        version=1,
        created_by=current.id,
        updated_by=current.id,
    )
    db.add(room)
    _audit(db, current, "create", "server_room", room.room_code, {"room_name": name})
    db.commit()
    return {"id": room.id}


@router.put("/rooms/{room_id}", dependencies=[Depends(require_permission("asset_list", "edit"))])
def update_room(
    room_id: int,
    body: RoomIn,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    room = db.query(ServerRoom).filter(ServerRoom.id == room_id).first()
    if room is None:
        raise _err(404, "机房不存在")
    if body.version is not None and int(body.version) != int(room.version or 1):
        raise _err(409, "数据已被其他操作修改，请刷新")
    name = (body.room_name or "").strip()
    if not name:
        raise _err(422, "机房名称不能为空")
    dup = (
        db.query(ServerRoom)
        .filter(ServerRoom.room_name == name, ServerRoom.id != room_id)
        .first()
    )
    if dup is not None:
        raise _err(409, "机房名称已存在")
    room.room_name = name
    room.location = _clean(body.location)
    if body.status is not None:
        room.status = body.status
    room.remark = _clean(body.remark)
    room.version = int(room.version or 1) + 1
    room.updated_by = current.id
    _audit(db, current, "update", "server_room", room.room_code, {"room_name": name, "status": room.status})
    db.commit()
    return {"id": room.id, "version": room.version}


@router.delete("/rooms/{room_id}", dependencies=[Depends(require_permission("asset_list", "edit"))])
def delete_room(
    room_id: int,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """删除机房：还有资产绑定（room_id 或扩展字段里的机房名称）时不能删。"""
    room = db.query(ServerRoom).filter(ServerRoom.id == room_id).first()
    if room is None:
        raise _err(404, "机房不存在")
    if _room_bound_count(db, room) > 0:
        raise _err(409, "该机房仍有资产绑定，不能删除")
    _audit(db, current, "delete", "server_room", room.room_code, {"room_name": room.room_name})
    db.delete(room)
    db.commit()
    return {"id": room_id}


# ============ API 资产 ============

class ApiAssetIn(BaseModel):
    api_name: str = Field(..., min_length=1, max_length=128)
    description: str | None = Field(None, max_length=500)
    system_id: int | None = None
    api_url: str = Field(..., min_length=1, max_length=512)
    http_method: str = Field(..., pattern="^(GET|POST|PUT|DELETE|PATCH|OTHER)$")
    transport_protocol: str | None = Field(None, max_length=8)
    exposure_scope: str | None = Field(None, max_length=16)
    auth_method: str | None = Field(None, max_length=16)
    unauth_risk: str | None = Field(None, pattern="^(HIGH|MEDIUM|LOW|UNKNOWN)$")
    sensitive_data: bool | None = None
    waf_gateway: bool | None = None
    rate_limited: bool | None = None
    owner_name: str | None = Field(None, max_length=32)
    owner_phone: str | None = Field(None, max_length=24)
    remark: str | None = Field(None, max_length=500)
    version: int | None = None


@router.get("/apis", dependencies=[Depends(require_permission("asset_list", "view"))])
def list_api_assets(
    keyword: str = Query("", max_length=64),
    system_id: int | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
) -> dict:
    """API 资产列表（D2 未导入时为空态）。"""
    query = db.query(ApiAsset).filter(ApiAsset.status == "ACTIVE")
    if keyword:
        like = f"%{keyword.strip()}%"
        query = query.filter(
            or_(ApiAsset.api_name.ilike(like), ApiAsset.api_url.ilike(like))
        )
    if system_id:
        query = query.filter(ApiAsset.system_id == system_id)
    total = query.order_by(None).count()
    rows = (
        query.order_by(ApiAsset.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    return {
        "items": [
            {
                "id": r.id,
                "api_code": r.api_code,
                "api_name": r.api_name,
                "system_id": r.system_id,
                "api_url": r.api_url,
                "http_method": r.http_method,
                "exposure_scope": r.exposure_scope,
                "unauth_risk": r.unauth_risk,
                "sensitive_data": r.sensitive_data,
                "owner_name": r.owner_name,
                "version": r.version,
            }
            for r in rows
        ],
        "total": total,
        "page": page,
        "size": page_size,
    }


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


@router.post("/apis", status_code=201, dependencies=[Depends(require_permission("asset_list", "edit"))])
def create_api_asset(
    body: ApiAssetIn,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    dup = (
        db.query(ApiAsset)
        .filter(
            ApiAsset.system_id == body.system_id,
            ApiAsset.api_url == body.api_url,
            ApiAsset.http_method == body.http_method,
        )
        .first()
    )
    if dup is not None:
        raise _err(409, "同一系统下相同 URL 与方法的 API 已存在")
    api = ApiAsset(
        api_code=_next_api_code(db),
        api_name=body.api_name,
        description=_clean(body.description),
        system_id=body.system_id,
        api_url=body.api_url,
        http_method=body.http_method,
        transport_protocol=_clean(body.transport_protocol),
        exposure_scope=_clean(body.exposure_scope),
        auth_method=_clean(body.auth_method),
        unauth_risk=_clean(body.unauth_risk),
        sensitive_data=body.sensitive_data,
        waf_gateway=body.waf_gateway,
        rate_limited=body.rate_limited,
        owner_name=_clean(body.owner_name),
        owner_phone=_clean(body.owner_phone),
        remark=_clean(body.remark),
        source="MANUAL",
        version=1,
        created_by=current.id,
        updated_by=current.id,
    )
    db.add(api)
    _audit(db, current, "create", "api_asset", api.api_code, {})
    db.commit()
    return {"id": api.id, "api_code": api.api_code}


# ============ 网段 ============

class SegmentIn(BaseModel):
    segment_name: str = Field(..., min_length=1, max_length=64)
    segment_type: str = Field(..., max_length=20)
    cidr: str = Field(..., max_length=64)
    org_node_id: int | None = None
    vlan: str | None = Field(None, max_length=16)
    gateway: str | None = Field(None, max_length=64)
    system_ids: list[int] | None = None
    remark: str | None = Field(None, max_length=500)
    version: int | None = None


def _normalize_cidr(raw: str) -> str:
    try:
        return str(ipaddress.ip_network(raw.strip(), strict=False))
    except ValueError as exc:
        raise _err(422, f"CIDR 不合法：{raw}") from exc


@router.get("/segments", dependencies=[Depends(require_permission("asset_list", "view"))])
def list_segments(
    segment_type: str | None = Query(None),
    keyword: str = Query("", max_length=128),
    bind_status: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
) -> dict:
    """网段列表。VDC 安全域一行一条 CIDR，并带上绑定部门和原始单位。"""
    query = db.query(NetworkSegment).filter(NetworkSegment.status == "ACTIVE")
    summary_query = db.query(NetworkSegment).filter(NetworkSegment.status == "ACTIVE")
    if segment_type:
        type_code = segment_type.upper()
        query = query.filter(NetworkSegment.segment_type == type_code)
        summary_query = summary_query.filter(NetworkSegment.segment_type == type_code)
    if bind_status:
        status_key = bind_status.strip().lower()
        if status_key not in {"bound", "unbound"}:
            raise _err(422, "绑定状态不合法")
        if status_key == "bound":
            query = query.filter(NetworkSegment.org_node_id.isnot(None))
        else:
            query = query.filter(NetworkSegment.org_node_id.is_(None))
    if keyword:
        like = f"%{keyword.strip()}%"
        vdc_cidrs = [
            cidr for cidr, extra in _vdc_extra_by_cidr(db).items()
            if keyword.strip().lower() in " ".join(extra.values()).lower() or keyword.strip().lower() in cidr.lower()
        ]
        org_ids = [
            node_id for node_id, in db.query(OrgNode.id).filter(OrgNode.name.ilike(like)).all()
        ]
        filters = [NetworkSegment.segment_name.ilike(like), NetworkSegment.cidr.ilike(like)]
        if vdc_cidrs:
            filters.append(NetworkSegment.cidr.in_(vdc_cidrs))
        if org_ids:
            filters.append(NetworkSegment.org_node_id.in_(org_ids))
        query = query.filter(or_(*filters))
    total = query.order_by(None).count()
    rows = (
        query.order_by(NetworkSegment.org_node_id.is_(None).desc(), NetworkSegment.cidr, NetworkSegment.id)
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    org_names = org_name_map(db, [r.org_node_id for r in rows])
    vdc_extra = _vdc_extra_by_cidr(db, [r.cidr for r in rows])
    system_map: dict[int, list[str]] = {}
    if rows:
        rels = (
            db.query(NetworkSegmentSystem.segment_id, BusinessSystem.system_name)
            .join(BusinessSystem, BusinessSystem.id == NetworkSegmentSystem.system_id)
            .filter(NetworkSegmentSystem.segment_id.in_([r.id for r in rows]))
            .all()
        )
        for segment_id, name in rels:
            system_map.setdefault(int(segment_id), []).append(name)
    summary_total = summary_query.order_by(None).count()
    summary_bound = summary_query.filter(NetworkSegment.org_node_id.isnot(None)).order_by(None).count()
    return {
        "items": [
            {
                "id": r.id,
                "segment_code": r.segment_code,
                "segment_name": r.segment_name,
                "segment_type": r.segment_type,
                "segment_type_name": SEGMENT_TYPE_LABELS.get(r.segment_type, r.segment_type),
                "cidr": r.cidr,
                "org_node_id": r.org_node_id,
                "org_name": org_names.get(int(r.org_node_id)) if r.org_node_id else None,
                "bind_status": "bound" if r.org_node_id else "unbound",
                "bind_status_name": "已绑定" if r.org_node_id else "未绑定",
                "level1_unit": (vdc_extra.get(r.cidr) or {}).get("level1_unit") or "",
                "level2_unit": (vdc_extra.get(r.cidr) or {}).get("level2_unit") or "",
                "level3_unit": (vdc_extra.get(r.cidr) or {}).get("level3_unit") or "",
                "business_system": (vdc_extra.get(r.cidr) or {}).get("business_system") or "",
                "vlan": r.vlan,
                "gateway": r.gateway,
                "systems": system_map.get(int(r.id), []),
                "source": r.source,
                "remark": r.remark,
                "version": r.version,
            }
            for r in rows
        ],
        "total": total,
        "page": page,
        "size": page_size,
        "summary": {
            "total": summary_total,
            "bound": summary_bound,
            "unbound": summary_total - summary_bound,
        },
    }


@router.post("/segments", status_code=201, dependencies=[Depends(require_permission("asset_list", "edit"))])
def create_segment(
    body: SegmentIn,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """新增网段（V7 §8.7 重叠规则：同类型不重叠）。"""
    segment_type = body.segment_type.upper()
    if segment_type not in SEGMENT_TYPE_LABELS:
        raise _err(422, "网段类型不合法")
    cidr = _normalize_cidr(body.cidr)
    _ensure_org_node(db, body.org_node_id)
    _ensure_no_overlap(db, segment_type, cidr)
    segment = NetworkSegment(
        segment_name=body.segment_name,
        segment_type=segment_type,
        cidr=cidr,
        org_node_id=body.org_node_id,
        vlan=_clean(body.vlan),
        gateway=_clean(body.gateway),
        status="ACTIVE",
        source="MANUAL",
        remark=_clean(body.remark),
        version=1,
        created_by=current.id,
        updated_by=current.id,
    )
    db.add(segment)
    db.flush()
    _sync_segment_systems(db, segment.id, body.system_ids or [], current)
    _audit(db, current, "create", "network_segment", str(segment.id), {"cidr": cidr})
    db.commit()
    return {"id": segment.id}


@router.put("/segments/{segment_id}", dependencies=[Depends(require_permission("asset_list", "edit"))])
def update_segment(
    segment_id: int,
    body: SegmentIn,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    segment = db.query(NetworkSegment).filter(NetworkSegment.id == segment_id).first()
    if segment is None:
        raise _err(404, "网段不存在")
    if body.version is not None and int(body.version) != int(segment.version or 1):
        raise _err(409, "数据已被其他操作修改，请刷新")
    cidr = _normalize_cidr(body.cidr)
    segment_type = body.segment_type.upper()
    if segment_type not in SEGMENT_TYPE_LABELS:
        raise _err(422, "网段类型不合法")
    _ensure_org_node(db, body.org_node_id)
    _ensure_no_overlap(db, segment_type, cidr, exclude_id=segment_id)
    fields_set = body.model_fields_set
    segment.segment_name = body.segment_name
    segment.segment_type = segment_type
    segment.cidr = cidr
    segment.org_node_id = body.org_node_id
    # 页面维护绑定部门时不会带回 vlan / 网关 / 关联系统；未提交的字段保持原值
    if "vlan" in fields_set:
        segment.vlan = _clean(body.vlan)
    if "gateway" in fields_set:
        segment.gateway = _clean(body.gateway)
    if "remark" in fields_set:
        segment.remark = _clean(body.remark)
    segment.version = int(segment.version or 1) + 1
    segment.updated_by = current.id
    if "system_ids" in fields_set and body.system_ids is not None:
        _sync_segment_systems(db, segment.id, body.system_ids, current)
    _audit(db, current, "update", "network_segment", str(segment.id), {"cidr": cidr})
    db.commit()
    return {"id": segment.id, "version": segment.version}


@router.delete(
    "/segments/{segment_id}",
    dependencies=[Depends(require_permission("asset_list", "edit"))],
)
def delete_segment(
    segment_id: int,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """软删除网段（status=DELETED）。"""
    segment = db.query(NetworkSegment).filter(NetworkSegment.id == segment_id).first()
    if segment is None:
        raise _err(404, "网段不存在")
    segment.status = "DELETED"
    segment.version = int(segment.version or 1) + 1
    _audit(db, current, "delete", "network_segment", str(segment.id), {})
    db.commit()
    return {"ok": True}


def _join_unique(values: list[str]) -> str:
    seen: list[str] = []
    for value in values:
        text = str(value or "").strip()
        if text and text not in seen:
            seen.append(text)
    return " / ".join(seen)


def _vdc_extra_by_cidr(db: Session, cidrs: list[str] | None = None) -> dict[str, dict[str, str]]:
    """按 CIDR 汇总 VDC 原始行里的单位和业务系统，供网段列表对照。"""
    query = db.query(Asset.identifier, Asset.extra_fields).filter(Asset.type_code == "vdc")
    if cidrs is not None:
        if not cidrs:
            return {}
        query = query.filter(Asset.identifier.in_(cidrs))
    grouped: dict[str, dict[str, list[str]]] = {}
    for identifier, extra in query.all():
        cidr = str(identifier or "").strip()
        if not cidr:
            continue
        data = extra if isinstance(extra, dict) else {}
        bucket = grouped.setdefault(cidr, {
            "level1_unit": [], "level2_unit": [], "level3_unit": [], "business_system": [],
        })
        for key in bucket:
            bucket[key].append(str(data.get(key) or ""))
    return {
        cidr: {key: _join_unique(values) for key, values in fields.items()}
        for cidr, fields in grouped.items()
    }


def _ensure_org_node(db: Session, org_node_id: int | None) -> None:
    if org_node_id is None:
        return
    node = db.query(OrgNode).filter(OrgNode.id == org_node_id, OrgNode.status == "active").first()
    if node is None:
        raise _err(422, "所属部门不存在或已停用")


def _ensure_no_overlap(db: Session, segment_type: str, cidr: str, exclude_id: int | None = None) -> None:
    """同类型活跃网段不得重叠（V7 §8.7）。"""
    net = ipaddress.ip_network(cidr, strict=False)
    query = db.query(NetworkSegment).filter(
        NetworkSegment.segment_type == segment_type,
        NetworkSegment.status == "ACTIVE",
    )
    if exclude_id:
        query = query.filter(NetworkSegment.id != exclude_id)
    for row in query.all():
        try:
            other = ipaddress.ip_network(row.cidr, strict=False)
        except ValueError:
            continue
        if net.overlaps(other):
            raise _err(409, f"与已有网段 {row.cidr} 重叠")


def _sync_segment_systems(db: Session, segment_id: int, system_ids: list[int], current: User) -> None:
    db.query(NetworkSegmentSystem).filter(
        NetworkSegmentSystem.segment_id == segment_id
    ).delete()
    for system_id in system_ids:
        db.add(
            NetworkSegmentSystem(
                segment_id=segment_id, system_id=system_id, created_by=current.id
            )
        )


# ============ 组织节点选项（录入表单用） ============

@router.get("/org-options", dependencies=[Depends(require_permission("asset_list", "view"))])
def org_options(
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """数据范围内的活跃组织节点（V7 录入表单所属单位下拉）。"""
    from app.models.org_node import OrgNode

    scope = resolve_org_scope(db, current)
    query = db.query(OrgNode).filter(OrgNode.status == "active")
    if not scope.all:
        if not scope.node_ids:
            return {"items": []}
        query = query.filter(OrgNode.id.in_(scope.node_ids))
    nodes = query.order_by(OrgNode.sort_order, OrgNode.id).all()
    return {
        "items": [
            {"id": node.id, "parent_id": node.parent_id, "name": node.name, "code": node.code}
            for node in nodes
        ]
    }


# ============ 台账反查 ============
@router.get("/linkage/ledger", dependencies=[Depends(require_permission("asset_list", "view"))])
def linkage_ledger(
    ip: str = Query(..., max_length=48),
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """按 IP 反查真资产台账（关联分析 / 暴露面下钻，V7 API-A38）。"""
    try:
        normalized = str(ipaddress.IPv4Address(ip.strip()))
    except ValueError as exc:
        raise _err(422, "IP 格式不合法") from exc
    ctx = get_scope_context(db, current)
    query = apply_scope(
        db.query(DepartmentAsset).filter(
            or_(
                DepartmentAsset.ip == normalized,
                DepartmentAsset.ip.like(f"{normalized},%"),
                DepartmentAsset.ip.like(f"%,{normalized}"),
                DepartmentAsset.ip.like(f"%,{normalized},%"),
            )
        ),
        DepartmentAsset,
        ctx,
    )
    asset = query.first()
    if asset is None:
        return {"matched": False, "asset": None}
    return {
        "matched": True,
        "asset": {
            "asset_code": asset.asset_code,
            "asset_name": asset.asset_name,
            "ip": asset.ip,
            "lifecycle_status": asset.lifecycle_status,
            "system_name": asset.system_name,
            "org_node_id": asset.org_node_id,
        },
    }


class CategoryChildIn(BaseModel):
    parent_id: int
    name: str = Field(..., min_length=1, max_length=64)


class CategoryUpdateIn(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=64)
    status: str | None = Field(None, pattern="^(ACTIVE|DISABLED)$")


def _category_name(value: str) -> str:
    name = " ".join((value or "").split())
    if not name:
        raise HTTPException(status_code=422, detail="分类名称不能为空")
    return name


@router.get("/categories", dependencies=[Depends(require_permission("asset_list", "view"))])
def list_categories(
    include_disabled: bool = Query(False),
    db: Session = Depends(get_db),
) -> dict:
    """认领、录入、导入共用的资产类型和细分类型。"""
    ensure_categories(db)
    db.commit()
    return {"items": category_tree(db, active_only=not include_disabled)}


@router.post("/categories", dependencies=[Depends(require_permission("asset_list", "edit"))])
def create_category_child(
    body: CategoryChildIn,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    ensure_categories(db)
    parent = db.query(AssetCategory).filter(
        AssetCategory.id == body.parent_id, AssetCategory.parent_id.is_(None),
    ).first()
    if parent is None:
        raise HTTPException(status_code=404, detail="资产类型不存在")
    name = _category_name(body.name)
    exists = db.query(AssetCategory).filter(
        AssetCategory.parent_id == parent.id, AssetCategory.name == name,
    ).first()
    if exists is not None:
        raise HTTPException(status_code=409, detail="该资产类型下已有同名细分类型")
    max_sort = db.query(func.max(AssetCategory.sort_no)).filter(AssetCategory.parent_id == parent.id).scalar() or 0
    row = AssetCategory(parent_id=parent.id, code=None, name=name, sort_no=max_sort + 1, status="ACTIVE")
    db.add(row)
    db.flush()
    _audit(db, current, "create", "asset_category", name, {"parent": parent.name})
    db.commit()
    return {"id": row.id, "name": row.name, "status": row.status}


@router.put("/categories/{category_id}", dependencies=[Depends(require_permission("asset_list", "edit"))])
def update_category(
    category_id: int,
    body: CategoryUpdateIn,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    row = db.query(AssetCategory).filter(AssetCategory.id == category_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="分类不存在")
    if body.name is not None:
        name = _category_name(body.name)
        query = db.query(AssetCategory).filter(AssetCategory.id != row.id, AssetCategory.name == name)
        if row.parent_id is None:
            query = query.filter(AssetCategory.parent_id.is_(None))
        else:
            query = query.filter(AssetCategory.parent_id == row.parent_id)
        if query.first() is not None:
            raise HTTPException(status_code=409, detail="同级已有同名分类")
        row.name = name
    if body.status is not None:
        if row.parent_id is None and body.status == "DISABLED":
            raise HTTPException(status_code=422, detail="资产类型不能停用，可停用其下的细分类型")
        row.status = body.status
    _audit(db, current, "update", "asset_category", row.name, {})
    db.commit()
    return {"id": row.id, "name": row.name, "status": row.status}
