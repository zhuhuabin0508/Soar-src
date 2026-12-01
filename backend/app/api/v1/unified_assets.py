"""统一资产：列表、详情、概览（事实层/实时在 M3/M4 补齐）。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.core.unified_asset.read import (
    get_unified_asset_detail,
    list_reconcile_runs,
    list_unified_assets,
    unified_overview,
)
from app.database import get_db
from app.dependencies import require_permission
from app.models.user import User

router = APIRouter(prefix="/unified-assets", tags=["unified-assets"])


@router.get("/overview", dependencies=[Depends(require_permission("asset_discovery", "view"))])
def unified_assets_overview(db: Session = Depends(get_db)) -> dict:
    return unified_overview(db)


@router.get("/assets", dependencies=[Depends(require_permission("asset_discovery", "view"))])
def unified_assets_list(
    asset_kind: str = Query("", description="host/terminal/network/elastic_ip"),
    status: str = Query(""),
    department: str = Query(""),
    source_type: str = Query("", description="按来源类型过滤"),
    keyword: str = Query("", max_length=128),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
) -> dict:
    return list_unified_assets(
        db,
        asset_kind=asset_kind,
        status=status,
        department=department,
        source_type=source_type,
        keyword=keyword,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/assets/{asset_id}",
    dependencies=[Depends(require_permission("asset_discovery", "view"))],
)
def unified_assets_get(
    asset_id: int,
    db: Session = Depends(get_db),
) -> dict:
    data = get_unified_asset_detail(db, asset_id)
    if data is None:
        raise HTTPException(status_code=404, detail="统一资产不存在")
    return data


@router.get(
    "/reconcile/runs",
    dependencies=[Depends(require_permission("asset_discovery", "view"))],
)
def unified_assets_reconcile_runs(
    limit: int = Query(10, ge=1, le=50),
    db: Session = Depends(get_db),
) -> dict:
    """与 ``/unified-asset-sync`` 共用读层，便于前端只调 ``/unified-assets`` 前缀。"""
    return list_reconcile_runs(db, limit=limit)


def _not_implemented(feature: str) -> None:
    raise HTTPException(status_code=501, detail=f"{feature} 依赖 M3/M4，尚未实现")


@router.get(
    "/assets/{asset_id}/coverage",
    dependencies=[Depends(require_permission("asset_discovery", "view"))],
)
def unified_assets_coverage(asset_id: int) -> None:
    _ = asset_id
    _not_implemented("覆盖度查询")


@router.get(
    "/assets/{asset_id}/facts",
    dependencies=[Depends(require_permission("asset_discovery", "view"))],
)
def unified_assets_facts(asset_id: int) -> None:
    _ = asset_id
    _not_implemented("事实层")


@router.get(
    "/assets/{asset_id}/realtime",
    dependencies=[Depends(require_permission("asset_discovery", "view"))],
)
def unified_assets_realtime(asset_id: int) -> None:
    _ = asset_id
    _not_implemented("实时查询")


@router.get(
    "/assets/{asset_id}/observations",
    dependencies=[Depends(require_permission("asset_discovery", "view"))],
)
def unified_assets_observations(asset_id: int) -> None:
    _ = asset_id
    _not_implemented("观测历史")


@router.get(
    "/facts/search",
    dependencies=[Depends(require_permission("asset_discovery", "view"))],
)
def unified_assets_facts_search() -> None:
    _not_implemented("跨资产事实检索")