"""青藤资产同步 Celery 任务：组件清单 + 资产明细模块。

- 组件：pkg / app / dbinfo / jar_pkg / webframe
- 资产明细：account / accountgroup / webapp / website（后续可扩进程/端口等）

由 API 派发，API 先按设备创建 pending 批次，再调用本任务；
任务按设备逐个执行，单设备失败不影响其它设备。

统一资产：组件数据属 M3 事实层，本任务完成后不派发 ``reconcile_unified_assets``。
"""
from __future__ import annotations

import logging

from app.core.celery_app import celery_app
from app.core.qingteng_component_sync import sync_device_components
from app.core.qingteng_module_sync import sync_device_modules
from app.database import SessionLocal
from app.models.device import Device
from app.models.govcloud_asset import GovCloudImportBatch

logger = logging.getLogger(__name__)


def _pending_batch(db, device_id: int, prefix: str = "qingteng_component"):
    """取设备最近一个待执行批次（API 派发前已创建）。"""
    return (
        db.query(GovCloudImportBatch)
        .filter(
            GovCloudImportBatch.resource_type == f"{prefix}:{device_id}",
            GovCloudImportBatch.status.in_(("pending", "running")),
        )
        .order_by(GovCloudImportBatch.id.desc())
        .first()
    )


def _mark_batch_failed(db, batch_id: int, error: str) -> None:
    """把仍在 pending/running 的批次置为失败。

    覆盖 ``sync_device_components`` 内部 try 之外的异常（如 api_url 校验失败），
    否则批次会永久停留在 running，导致后续同步一直 409。
    """
    try:
        batch = (
            db.query(GovCloudImportBatch)
            .filter(GovCloudImportBatch.id == batch_id)
            .first()
        )
        if batch is None or (batch.status or "") not in ("pending", "running"):
            return
        batch.status = "failed"
        batch.phase = "失败"
        batch.percent = 100
        batch.note = f"组件同步失败: {error}"[:2000]
        db.commit()
    except Exception as exc:  # noqa: BLE001
        logger.warning("标记组件同步批次失败时出错 batch=%s err=%s", batch_id, exc)
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass


@celery_app.task(name="sync_qingteng_components", soft_time_limit=3600, time_limit=3900)
def sync_qingteng_components(
    device_ids: list[int],
    user_id: int = 0,
    mode: str = "full",
    sources: list[str] | None = None,
) -> dict:
    """按设备同步青藤组件清单。"""
    results: list[dict] = []
    db = SessionLocal()
    try:
        devices = (
            db.query(Device)
            .filter(
                Device.id.in_(device_ids or []),
                Device.auth_type == "qingteng",
                Device.enabled.is_(True),
            )
            .order_by(Device.id)
            .all()
        )
        if not devices:
            logger.warning("青藤组件同步任务未找到可用设备: %s", device_ids)
            return {"results": []}

        for device in devices:
            batch = _pending_batch(db, device.id)
            if batch is None:
                results.append({
                    "device_id": device.id,
                    "device_name": device.name,
                    "status": "skipped",
                    "error": "没有待执行的同步批次",
                })
                continue
            try:
                results.append(
                    sync_device_components(
                        db,
                        device,
                        batch.id,
                        user_id=user_id,
                        mode=mode,
                        sources=sources,
                    )
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "青藤组件同步失败 device=%s(%d) err=%s", device.name, device.id, exc,
                )
                # sync_device_components 内部已标记失败时此调用幂等；前置校验异常由此兜底
                _mark_batch_failed(db, batch.id, str(exc))
                results.append({
                    "device_id": device.id,
                    "device_name": device.name,
                    "status": "failed",
                    "error": str(exc),
                })
    finally:
        db.close()

    # 青藤组件同步成功后，只重洗组件表（partial 时成功的模块也已写入原始表）
    if any(r.get("status") in ("success", "partial") for r in results):
        from app.tasks.asset_std_clean_tasks import dispatch_clean_after_sync

        dispatch_clean_after_sync(["component"], trigger="qingteng_components", user_id=user_id)

    logger.info(
        "青藤组件同步任务完成 results=%s",
        [(r.get("device_id"), r.get("status")) for r in results],
    )
    return {"results": results}


@celery_app.task(name="sync_qingteng_modules", soft_time_limit=3600, time_limit=3900)
def sync_qingteng_modules(
    device_ids: list[int],
    user_id: int = 0,
    mode: str = "full",
    modules: list[str] | None = None,
) -> dict:
    """按设备同步青藤资产明细模块（账号/用户组/Web 应用/Web 站点）。"""
    results: list[dict] = []
    db = SessionLocal()
    try:
        devices = (
            db.query(Device)
            .filter(
                Device.id.in_(device_ids or []),
                Device.auth_type == "qingteng",
                Device.enabled.is_(True),
            )
            .order_by(Device.id)
            .all()
        )
        if not devices:
            logger.warning("青藤资产同步任务未找到可用设备: %s", device_ids)
            return {"results": []}

        for device in devices:
            batch = _pending_batch(db, device.id, "qingteng_asset")
            if batch is None:
                results.append({
                    "device_id": device.id,
                    "device_name": device.name,
                    "status": "skipped",
                    "error": "没有待执行的同步批次",
                })
                continue
            try:
                results.append(
                    sync_device_modules(
                        db,
                        device,
                        batch.id,
                        user_id=user_id,
                        mode=mode,
                        modules=modules,
                    )
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "青藤资产同步失败 device=%s(%d) err=%s", device.name, device.id, exc,
                )
                _mark_batch_failed(db, batch.id, str(exc))
                results.append({
                    "device_id": device.id,
                    "device_name": device.name,
                    "status": "failed",
                    "error": str(exc),
                })
    finally:
        db.close()

    # 青藤明细同步成功后，只重洗明细表
    if any(r.get("status") in ("success", "partial") for r in results):
        from app.tasks.asset_std_clean_tasks import dispatch_clean_after_sync

        dispatch_clean_after_sync(["item"], trigger="qingteng_items", user_id=user_id)

    logger.info(
        "青藤资产同步任务完成 results=%s",
        [(r.get("device_id"), r.get("status")) for r in results],
    )
    return {"results": results}
