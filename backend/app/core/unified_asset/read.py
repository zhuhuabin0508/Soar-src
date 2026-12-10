"""统一资产只读查询：供 API 与后续 Agent 工具复用。"""
from __future__ import annotations

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.core.timezone import to_beijing_iso
from app.core.unified_asset.constants import UNIFIED_ASSET_KIND_LABELS
from app.models.unified_asset import UnifiedAsset, UnifiedAssetLink
from app.models.unified_asset_sync import UnifiedAssetReconcileRun, UnifiedAssetSyncPolicy

_LIST_ASSET_KEYS = (
    "id",
    "asset_kind",
    "asset_kind_label",
    "name",
    "primary_ip",
    "os_type",
    "status",
    "department",
    "business_group",
    "source_count",
    "last_seen_at",
)


def _link_summary(link: UnifiedAssetLink) -> dict:
    return {
        "id": link.id,
        "source_type": link.source_type or "",
        "source_id": link.source_id or "",
        "device_id": int(link.device_id or 0),
        "device_name": link.device_name or "",
        "source_key": link.source_key or "",
        "match_method": link.match_method or "",
        "match_confidence": link.match_confidence or "",
        "is_active": bool(link.is_active),
        "last_seen_at": to_beijing_iso(link.last_seen_at),
    }


def _asset_list_item(row: UnifiedAsset) -> dict:
    full = row.to_dict()
    return {k: full[k] for k in _LIST_ASSET_KEYS if k in full}


def links_for_assets(db: Session, asset_ids: list[int], *, slim: bool = False) -> dict[int, list[dict]]:
    if not asset_ids:
        return {}
    rows = (
        db.query(UnifiedAssetLink)
        .filter(
            UnifiedAssetLink.asset_id.in_(asset_ids),
            UnifiedAssetLink.is_active.is_(True),
        )
        .order_by(UnifiedAssetLink.asset_id, UnifiedAssetLink.source_type)
        .all()
    )
    out: dict[int, list[dict]] = {}
    for link in rows:
        item = _link_summary(link) if slim else link.to_dict()
        out.setdefault(link.asset_id, []).append(item)
    return out


def unified_overview(db: Session) -> dict:
    kind_rows = (
        db.query(UnifiedAsset.asset_kind, func.count(UnifiedAsset.id))
        .group_by(UnifiedAsset.asset_kind)
        .all()
    )
    by_kind = {k or "": int(c) for k, c in kind_rows}
    total = sum(by_kind.values())
    online = (
        db.query(func.count(UnifiedAsset.id))
        .filter(UnifiedAsset.status == "online")
        .scalar()
        or 0
    )
    offline = (
        db.query(func.count(UnifiedAsset.id))
        .filter(UnifiedAsset.status == "offline")
        .scalar()
        or 0
    )
    multi_source = (
        db.query(func.count(UnifiedAsset.id))
        .filter(UnifiedAsset.source_count > 1)
        .scalar()
        or 0
    )
    last_run = (
        db.query(UnifiedAssetReconcileRun)
        .filter(UnifiedAssetReconcileRun.status.in_(("success", "partial")))
        .order_by(UnifiedAssetReconcileRun.id.desc())
        .first()
    )
    return {
        "total": total,
        "by_kind": {
            k: {"count": v, "label": UNIFIED_ASSET_KIND_LABELS.get(k, k)}
            for k, v in by_kind.items()
        },
        "online": int(online),
        "offline": int(offline),
        "unknown": max(0, total - int(online) - int(offline)),
        "multi_source_assets": int(multi_source),
        "last_reconcile": last_run.to_dict() if last_run else None,
    }


def list_unified_assets(
    db: Session,
    *,
    asset_kind: str = "",
    status: str = "",
    department: str = "",
    source_type: str = "",
    keyword: str = "",
    page: int = 1,
    page_size: int = 20,
) -> dict:
    q = db.query(UnifiedAsset)
    if asset_kind:
        q = q.filter(UnifiedAsset.asset_kind == asset_kind.strip())
    if status:
        q = q.filter(UnifiedAsset.status == status.strip())
    if department:
        q = q.filter(UnifiedAsset.department == department.strip())
    kw = (keyword or "").strip()[:128]
    if kw:
        like = f"%{kw}%"
        q = q.filter(
            or_(
                UnifiedAsset.name.ilike(like),
                UnifiedAsset.primary_ip.ilike(like),
                UnifiedAsset.department.ilike(like),
                UnifiedAsset.business_group.ilike(like),
            )
        )
    if source_type:
        st = source_type.strip()
        q = q.filter(
            UnifiedAsset.id.in_(
                db.query(UnifiedAssetLink.asset_id).filter(
                    UnifiedAssetLink.source_type == st,
                    UnifiedAssetLink.is_active.is_(True),
                )
            )
        )
    total = q.count()
    rows = (
        q.order_by(UnifiedAsset.last_seen_at.desc(), UnifiedAsset.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    asset_ids = [r.id for r in rows]
    link_map = links_for_assets(db, asset_ids, slim=True)
    items = []
    for row in rows:
        data = _asset_list_item(row)
        data["sources"] = link_map.get(row.id, [])
        items.append(data)
    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
    }


def get_unified_asset_detail(db: Session, asset_id: int) -> dict | None:
    row = db.query(UnifiedAsset).filter(UnifiedAsset.id == asset_id).first()
    if row is None:
        return None
    data = row.to_dict()
    links = (
        db.query(UnifiedAssetLink)
        .filter(UnifiedAssetLink.asset_id == asset_id)
        .order_by(UnifiedAssetLink.is_active.desc(), UnifiedAssetLink.source_type)
        .all()
    )
    data["sources"] = [x.to_dict() for x in links]
    data["facts_available"] = False
    return data


def list_reconcile_runs(db: Session, *, limit: int = 20) -> dict:
    rows = (
        db.query(UnifiedAssetReconcileRun)
        .order_by(UnifiedAssetReconcileRun.id.desc())
        .limit(limit)
        .all()
    )
    return {"items": [r.to_dict() for r in rows], "count": len(rows)}


def get_reconcile_run(db: Session, run_id: int) -> dict | None:
    row = db.query(UnifiedAssetReconcileRun).filter(UnifiedAssetReconcileRun.id == run_id).first()
    return row.to_dict() if row else None


def list_sync_policies(db: Session, *, device_id: int | None = None) -> dict:
    q = db.query(UnifiedAssetSyncPolicy).order_by(
        UnifiedAssetSyncPolicy.device_id,
        UnifiedAssetSyncPolicy.scope,
    )
    if device_id is not None:
        q = q.filter(UnifiedAssetSyncPolicy.device_id == device_id)
    rows = q.all()
    return {"items": [r.to_dict() for r in rows], "count": len(rows)}