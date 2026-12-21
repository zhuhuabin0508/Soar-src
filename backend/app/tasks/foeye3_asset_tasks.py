"""内网资产测绘（Foeye3）同步 Celery 任务。

由 API 派发，API 先按设备创建两个 pending 批次
（``intranet_mapping_host`` / ``intranet_mapping_service``），再调用本任务；
任务按设备逐个执行，单设备失败不影响其它设备。
"""
from __future__ import annotations

import logging

from app.core.celery_app import celery_app
from app.core.foeye3_asset_sync import sync_device_assets
from app.database import SessionLocal
from app.models.device import Device
from app.models.govcloud_asset import GovCloudImportBatch

logger = logging.getLogger(__name__)


def _pending_batch(db, device_id: int, base: str):
    return (
        db.query(GovCloudImportBatch)
        .filter(
            GovCloudImportBatch.resource_type == f"{base}:{device_id}",
            GovCloudImportBatch.status.in_(("pending", "running")),
        )
        .order_by(GovCloudImportBatch.id.desc())
        .first()
    )


def _mark_batch_failed(db, batch_id: int, error: str) -> None:
    try:
        batch = db.query(GovCloudImportBatch).filter(GovCloudImportBatch.id == batch_id).first()
        if batch is None or (batch.status or "") not in ("pending", "running"):
            return
        batch.status = "failed"
        batch.phase = "失败"
        batch.percent = 100
        batch.note = f"测绘资产同步失败: {error}"[:2000]
        db.commit()
    except Exception as exc:  # noqa: BLE001
        logger.warning("标记测绘同步批次失败时出错 batch=%s err=%s", batch_id, exc)
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass


@celery_app.task(name="sync_foeye3_assets", soft_time_limit=7200, time_limit=7800)
def sync_foeye3_assets(
    device_ids: list[int],
    user_id: int = 0,
    mode: str = "full",
    limit: int = 0,
) -> dict:
    """按设备同步测绘平台的 IP 资产与端口服务。"""
    results: list[dict] = []
    db = SessionLocal()
    try:
        devices = (
            db.query(Device)
            .filter(
                Device.id.in_(device_ids or []),
                Device.auth_type == "foeye3",
                Device.enabled.is_(True),
            )
            .order_by(Device.id)
            .all()
        )
        if not devices:
            logger.warning("测绘资产同步任务未找到可用设备: %s", device_ids)
            return {"results": []}

        for device in devices:
            host_batch = _pending_batch(db, device.id, "intranet_mapping_host")
            service_batch = _pending_batch(db, device.id, "intranet_mapping_service")
            if host_batch is None or service_batch is None:
                results.append({
                    "device_id": device.id,
                    "device_name": device.name,
                    "status": "skipped",
                    "error": "没有待执行的同步批次",
                })
                continue
            try:
                results.append(
                    sync_device_assets(
                        db,
                        device,
                        host_batch.id,
                        service_batch.id,
                        user_id=user_id,
                        mode=mode,
                        limit=limit,
                    )
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "测绘资产同步失败 device=%s(%d) err=%s", device.name, device.id, exc,
                )
                db.rollback()
                _mark_batch_failed(db, host_batch.id, str(exc))
                _mark_batch_failed(db, service_batch.id, str(exc))
                results.append({
                    "device_id": device.id,
                    "device_name": device.name,
                    "status": "failed",
                    "error": str(exc),
                })
    finally:
        db.close()

    # 测绘一次同步同时写 IP 和端口，成功后只重洗测绘表
    if any(r.get("status") in ("success", "partial") for r in results):
        from app.tasks.asset_std_clean_tasks import dispatch_clean_after_sync

        dispatch_clean_after_sync(["surface"], trigger="foeye3_assets", user_id=user_id)

    logger.info(
        "测绘资产同步任务完成 results=%s",
        [(r.get("device_id"), r.get("status")) for r in results],
    )
    return {"results": results}
