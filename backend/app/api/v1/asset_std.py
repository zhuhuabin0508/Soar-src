"""统一清洗公共表查询与重跑。

清洗结果从 std_asset_host / component / item / surface 直接读取。
原始层来源表不在这里改，只在 summary 里做行数对账。
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.core.asset_std_clean import (
    JT_COMPONENT_MODULES,
    JT_ITEM_MODULES,
    STD_MODELS,
)
from app.core.audit import get_client_ip, log_audit
from app.database import get_db
from app.dependencies import get_current_user, require_any_permission, require_permission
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
from app.models.user import User
from app.tasks.asset_std_clean_tasks import (
    TRIGGER_MANUAL,
    CleanAlreadyRunning,
    clean_std_assets_task,
    create_clean_batch,
    get_active_clean_batch,
    get_latest_clean_batch,
)

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/asset/v7/std",
    tags=["asset-std"],
    dependencies=[Depends(get_current_user)],
)


# 对账口径：每张公共表应对上的原始表（原始表显示名, 模型, 附加过滤）。
# 椒图一张原始表拆成组件类、明细类两路，分别对组件表、明细表。
RAW_MODELS: dict[str, list[tuple[str, type, object | None]]] = {
    "host": [
        ("qingteng_hosts", QingtengHostAsset, None),
        ("jiaotu_hosts", JiaotuHostAsset, None),
        ("tianqing_endpoints", TianqingEndpointAsset, None),
    ],
    "component": [
        ("qingteng_components", QingtengComponentAsset, None),
        ("tianqing_software", TianqingSoftwareAsset, None),
        ("jiaotu_asset_items.component", JiaotuAssetItem, JiaotuAssetItem.module.in_(JT_COMPONENT_MODULES)),
    ],
    "item": [
        ("qingteng_asset_items", QingtengAssetItem, None),
        ("jiaotu_asset_items.item", JiaotuAssetItem, JiaotuAssetItem.module.in_(JT_ITEM_MODULES)),
    ],
    "surface": [
        ("foeye3_hosts", Foeye3HostAsset, None),
        ("foeye3_services", Foeye3ServiceAsset, None),
    ],
}

# 公共表按来源拆分所用的列
STD_SOURCE_COLUMN = {
    "host": StdAssetHost.source_code,
    "component": StdAssetComponent.source_code,
    "item": StdAssetItem.source_code,
    "surface": StdAssetSurface.source_code,
}

# 公共表的分类列（主机按来源，组件按组件类型，明细按明细类型，测绘按行类型）
STD_KIND_COLUMN = {
    "host": StdAssetHost.source_code,
    "component": StdAssetComponent.component_kind,
    "item": StdAssetItem.item_kind,
    "surface": StdAssetSurface.surface_kind,
}


def _page(query, page: int, page_size: int):
    total = query.count()
    rows = query.offset((page - 1) * page_size).limit(page_size).all()
    return {"total": total, "page": page, "page_size": page_size, "items": [row.to_dict() for row in rows]}


def _enters_flow(item: dict) -> bool:
    """流转只收清洗后同时有单个 IPv4 和真实 MAC 的主机/终端、测绘 IP 行。"""
    import ipaddress

    from app.core.asset_cleaners import clean_mac

    if "surface_kind" in item and item.get("surface_kind") != "ip":
        return False
    try:
        ipaddress.IPv4Address(str(item.get("ip") or "").strip())
    except ValueError:
        return False
    mac = clean_mac(item.get("mac") or "")
    return bool(mac) and len(mac) == 17


def _attach_flow_status(db: Session, items: list[dict]) -> None:
    """给主机/终端、测绘 IP 行补上流转状态（待认领 / 流转中 / 入库 / 退库）。

    只读认领标记表里回写的比较结果，不现算。不进入流转的行留空：
    测绘端口行、缺 IPv4、缺真实 MAC 的行。即使标记表里还有旧记录，这些行也不展示流转状态。
    """
    from app.core.asset_pool_status import FLOW_LABELS, flow_status
    from app.models.asset_v7 import AssetDiscoveryMark
    from app.models.department_asset import DepartmentAsset

    eligible = [item for item in items if _enters_flow(item)]
    keys = {f"{item['source_code']}:{item['source_id']}" for item in eligible}
    marks = {
        mark.discovery_key: mark
        for mark in db.query(AssetDiscoveryMark).filter(AssetDiscoveryMark.discovery_key.in_(keys))
    } if keys else {}
    ledger_ids = {mark.ledger_asset_id for mark in marks.values() if mark.ledger_asset_id}
    lifecycles = dict(db.query(DepartmentAsset.id, DepartmentAsset.lifecycle_status).filter(
        DepartmentAsset.id.in_(ledger_ids)
    )) if ledger_ids else {}
    for item in items:
        code = ""
        if _enters_flow(item):
            mark = marks.get(f"{item['source_code']}:{item['source_id']}")
            if mark is not None:
                code = flow_status(mark.claim_status, lifecycles.get(mark.ledger_asset_id), mark.match_kind)
        item["flow_status"] = code
        item["flow_status_label"] = FLOW_LABELS.get(code, "")


@router.post("/clean", status_code=202, dependencies=[Depends(require_permission("asset_list", "edit"))])
def start_clean(
    request: Request = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """派发一次全量清洗（后台任务，进度用 ``/clean/status`` 查）。

    - 同一时间只允许一个清洗任务：已有排队/运行中的批次时返回 409；
    - 「检查进行中批次 → 新建批次并提交」在派发锁里执行，两个请求同时到达时
      只有一个能新建批次并派发，另一个返回 409；
    - 派发失败（Redis/Celery 未就绪）返回 503，并把批次置为失败。
    """
    # 新建批次在派发锁里完成（加锁、检查进行中批次、提交），手工触发时已有批次则不新建
    try:
        batch = create_clean_batch(
            db, None, trigger=TRIGGER_MANUAL, user_id=user.id, reject_if_active=True,
        )
    except CleanAlreadyRunning as exc:
        active = exc.active
        raise HTTPException(
            status_code=409,
            detail=f"正在清洗，请等待完成后再试（批次 {active.id}，当前：{active.phase or '排队中'}）",
        )

    task_id = ""
    try:
        task = clean_std_assets_task.delay(batch.id, user.id)
        task_id = str(getattr(task, "id", "") or "")
        batch.stats = {**(batch.stats or {}), "task_id": task_id}
        db.commit()
    except Exception as exc:  # noqa: BLE001
        logger.warning("清洗任务派发失败: %s", exc)
        batch.status = "failed"
        batch.phase = "派发失败"
        batch.percent = 100
        batch.note = f"异步任务派发失败（Redis/Celery 未就绪）: {exc}"[:2000]
        db.commit()
        raise HTTPException(status_code=503, detail="清洗任务派发失败，请确认后台任务服务（Celery worker）已启动")

    try:
        log_audit(
            db,
            user_id=user.id,
            username=user.username,
            action="clean",
            resource_type="asset_std",
            detail=f"asset std clean batch={batch.id} task={task_id}",
            ip_address=get_client_ip(request) if request else None,
            result="success",
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("清洗审计写入失败（忽略）: %s", exc)

    return {"batch_id": batch.id, "task_id": task_id, "status": batch.status}


@router.get("/clean/status", dependencies=[Depends(require_permission("asset_list", "view"))])
def clean_status(db: Session = Depends(get_db)):
    """清洗状态：是否在跑、当前做到哪张表、每张表行数、失败原因。

    ``tables`` 是最近一次清洗里各表的写入行数和跳过行数；清洗中途失败时
    只包含失败前已完成的表。
    """
    active = get_active_clean_batch(db)
    batch = active if active is not None else get_latest_clean_batch(db)
    if batch is None:
        return {
            "batch_id": None, "running": False, "status": "never", "current_table": None,
            "tables": {}, "skipped": 0, "error": "",
        }
    stats = batch.stats or {}
    return {
        "batch_id": batch.id,
        "running": active is not None,
        "status": batch.status,
        "current_table": stats.get("current_table") if active is not None else None,
        "tables": stats.get("tables") or {},
        "skipped": stats.get("skipped", 0),
        "error": (batch.note or "") if batch.status == "failed" else "",
        "started_at": stats.get("started_at"),
        "finished_at": stats.get("finished_at"),
        "duration_ms": stats.get("duration_ms"),
    }


def _count(db: Session, model, condition=None) -> int:
    query = db.query(func.count()).select_from(model)
    if condition is not None:
        query = query.filter(condition)
    return query.scalar() or 0


@router.get("/summary", dependencies=[Depends(require_any_permission(("asset_list", "view"), ("asset_discovery", "view")))])
def std_summary(
    counts_only: bool = Query(False),
    db: Session = Depends(get_db),
):
    """四张公共表行数与对应原始表行数对账。

    diff = 原始表合计 − 公共表行数；为 0 表示对上，大于 0 表示有跳过行或公共表尚未清洗。
    counts_only 只返回公共表行数，给发现中心页签用，避免打开页面时扫描原始大表。
    """
    if counts_only:
        return {
            "tables": {
                name: {"std": _count(db, model)}
                for name, model in STD_MODELS.items()
            }
        }
    tables = {}
    for name, model in STD_MODELS.items():
        raw_by_table = {
            label: _count(db, raw_model, condition)
            for label, raw_model, condition in RAW_MODELS[name]
        }
        std = _count(db, model)
        raw = sum(raw_by_table.values())
        tables[name] = {
            "std": std,
            "raw": raw,
            "diff": raw - std,
            "raw_by_table": raw_by_table,
            # 主机按 QT / JT / TQ 拆分，其余按各自的类型列拆分
            "by_source": {
                code: count
                for code, count in db.query(STD_SOURCE_COLUMN[name], func.count(model.id))
                .group_by(STD_SOURCE_COLUMN[name])
            },
            "by_kind": {
                kind: count
                for kind, count in db.query(STD_KIND_COLUMN[name], func.count(model.id))
                .group_by(STD_KIND_COLUMN[name])
            },
        }
    return {"tables": tables}


@router.get("/by-source", dependencies=[Depends(require_any_permission(("asset_list", "view"), ("asset_discovery", "view")))])
def get_by_source(
    source_code: str = Query(..., min_length=1, max_length=8),
    source_id: str = Query(..., min_length=1, max_length=200),
    db: Session = Depends(get_db),
):
    """按 (source_code, source_id) 回查一条公共表记录，依次查四张表。

    返回 table（所在公共表名）与 record；四张表都没有返回 404。
    """
    code = source_code.upper()
    for name, model in STD_MODELS.items():
        row = db.query(model).filter(model.source_code == code, model.source_id == source_id).first()
        if row is not None:
            return {"table": name, "record": row.to_dict()}
    raise HTTPException(status_code=404, detail=f"公共表里没有 source_code={code} source_id={source_id} 的记录")


@router.get("/hosts", dependencies=[Depends(require_any_permission(("asset_list", "view"), ("asset_discovery", "view")))])
def list_hosts(
    source_code: str | None = None,
    asset_type: str | None = None,
    ip: str | None = None,
    q: str | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    db: Session = Depends(get_db),
):
    query = db.query(StdAssetHost)
    if source_code:
        query = query.filter(StdAssetHost.source_code == source_code.upper())
    if asset_type:
        query = query.filter(StdAssetHost.asset_type == asset_type)
    if ip:
        query = query.filter(StdAssetHost.ip == ip)
    if q:
        like = f"%{q}%"
        query = query.filter(or_(StdAssetHost.asset_name.ilike(like), StdAssetHost.ip.ilike(like), StdAssetHost.mac.ilike(like)))
    result = _page(query.order_by(StdAssetHost.id), page, page_size)
    # 主机/终端行展示流转状态（不进入流转的行留空）
    _attach_flow_status(db, result["items"])
    return result


@router.get("/components", dependencies=[Depends(require_any_permission(("asset_list", "view"), ("asset_discovery", "view")))])
def list_components(
    source_code: str | None = None,
    component_kind: str | None = None,
    host_ip: str | None = None,
    q: str | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    db: Session = Depends(get_db),
):
    query = db.query(StdAssetComponent)
    if source_code:
        query = query.filter(StdAssetComponent.source_code == source_code.upper())
    if component_kind:
        query = query.filter(StdAssetComponent.component_kind == component_kind)
    if host_ip:
        query = query.filter(StdAssetComponent.host_ip == host_ip)
    if q:
        like = f"%{q}%"
        query = query.filter(or_(StdAssetComponent.name.ilike(like), StdAssetComponent.host_ip.ilike(like)))
    return _page(query.order_by(StdAssetComponent.id), page, page_size)


@router.get("/items", dependencies=[Depends(require_any_permission(("asset_list", "view"), ("asset_discovery", "view")))])
def list_items(
    source_code: str | None = None,
    item_kind: str | None = None,
    host_ip: str | None = None,
    q: str | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    db: Session = Depends(get_db),
):
    query = db.query(StdAssetItem)
    if source_code:
        query = query.filter(StdAssetItem.source_code == source_code.upper())
    if item_kind:
        query = query.filter(StdAssetItem.item_kind == item_kind)
    if host_ip:
        query = query.filter(StdAssetItem.host_ip == host_ip)
    if q:
        like = f"%{q}%"
        query = query.filter(or_(StdAssetItem.name.ilike(like), StdAssetItem.host_ip.ilike(like)))
    return _page(query.order_by(StdAssetItem.id), page, page_size)


@router.get("/surfaces", dependencies=[Depends(require_any_permission(("asset_list", "view"), ("asset_discovery", "view")))])
def list_surfaces(
    surface_kind: str | None = None,
    ip: str | None = None,
    q: str | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    db: Session = Depends(get_db),
):
    query = db.query(StdAssetSurface)
    if surface_kind:
        query = query.filter(StdAssetSurface.surface_kind == surface_kind)
    if ip:
        query = query.filter(StdAssetSurface.ip == ip)
    if q:
        like = f"%{q}%"
        query = query.filter(or_(StdAssetSurface.ip.ilike(like), StdAssetSurface.asset_name.ilike(like), StdAssetSurface.domain.ilike(like)))
    result = _page(query.order_by(StdAssetSurface.id), page, page_size)
    # 测绘 IP 行展示流转状态；端口行不进入流转，留空
    _attach_flow_status(db, result["items"])
    return result
