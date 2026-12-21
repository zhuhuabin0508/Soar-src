"""椒图云锁资产同步 Celery 任务：主机清单 + 资产明细。

由 API 派发，API 先按设备创建两个 pending 批次（jiaotu_host / jiaotu_asset），
再调用本任务；任务按设备逐个执行，单设备失败不影响其它设备。
逐主机拉取详情耗时较长，任务时限放宽到 3 小时。
"""
from __future__ import annotations

import logging

from app.core.celery_app import celery_app
from app.core.jiaotu_asset_sync import (
    DETAIL_CHUNK_SIZE,
    finalize_device_asset_batch,
    sync_device_assets,
    sync_device_detail_chunk,
    sync_device_host_list,
)
from app.database import SessionLocal
from app.models.device import Device
from app.models.govcloud_asset import GovCloudImportBatch

logger = logging.getLogger(__name__)


def _pending_batch(db, device_id: int, base: str):
    """取设备最近一个待执行批次（API 派发前已创建）。"""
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
    """把仍在 pending/running 的批次置为失败（兜底任务内部 try 之外的异常）。"""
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
        batch.note = f"椒图资产同步失败: {error}"[:2000]
        db.commit()
    except Exception as exc:  # noqa: BLE001
        logger.warning("标记椒图同步批次失败时出错 batch=%s err=%s", batch_id, exc)
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass


@celery_app.task(name="sync_jiaotu_assets", soft_time_limit=10800, time_limit=11400)
def sync_jiaotu_assets(
    device_ids: list[int],
    user_id: int = 0,
    mode: str = "full",
    limit: int = 0,
) -> dict:
    """按设备同步椒图主机清单与资产明细。"""
    results: list[dict] = []
    db = SessionLocal()
    try:
        devices = (
            db.query(Device)
            .filter(
                Device.id.in_(device_ids or []),
                Device.auth_type == "jiaotu",
                Device.enabled.is_(True),
            )
            .order_by(Device.id)
            .all()
        )
        if not devices:
            logger.warning("椒图资产同步任务未找到可用设备: %s", device_ids)
            return {"results": []}

        for device in devices:
            host_batch = _pending_batch(db, device.id, "jiaotu_host")
            asset_batch = _pending_batch(db, device.id, "jiaotu_asset")
            if host_batch is None or asset_batch is None:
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
                        asset_batch.id,
                        user_id=user_id,
                        mode=mode,
                        limit=limit,
                    )
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "椒图资产同步失败 device=%s(%d) err=%s", device.name, device.id, exc,
                )
                _mark_batch_failed(db, host_batch.id, str(exc))
                _mark_batch_failed(db, asset_batch.id, str(exc))
                results.append({
                    "device_id": device.id,
                    "device_name": device.name,
                    "status": "failed",
                    "error": str(exc),
                })
    finally:
        db.close()

    logger.info(
        "椒图资产同步任务完成 results=%s",
        [(r.get("device_id"), r.get("asset_status") or r.get("status")) for r in results],
    )
    ok_ids = [
        int(r["device_id"])
        for r in results
        if r.get("device_id") is not None
        and str(r.get("asset_status") or "").lower() == "success"
    ]
    if ok_ids:
        from app.core.unified_asset.constants import SOURCE_TYPE_JIAOTU_HOST
        from app.core.unified_asset.dispatch import dispatch_reconcile_after_sync

        dispatch_reconcile_after_sync(
            source_types=[SOURCE_TYPE_JIAOTU_HOST],
            device_ids=ok_ids,
            full_snapshot=mode == "full",
            trigger="after_sync",
        )
    # 椒图一次同步同时写主机和明细，成功后主机表、组件表、明细表都要重洗
    if ok_ids:
        from app.tasks.asset_std_clean_tasks import dispatch_clean_after_sync

        dispatch_clean_after_sync(
            ["host", "component", "item"], trigger="jiaotu_assets", user_id=user_id,
        )
    return {"results": results}


@celery_app.task(name="sync_jiaotu_assets_chunked", soft_time_limit=1800, time_limit=2100)
def sync_jiaotu_assets_chunked(
    device_ids: list[int],
    user_id: int = 0,
    mode: str = "full",
    chunk_size: int = 0,
) -> dict:
    """分批同步入口：先同步主机清单，再派发第一批详情任务。

    后续详情批次由 ``sync_jiaotu_detail_chunk`` 自动续跑，批次 ID 保持不变。
    """
    size = int(chunk_size or DETAIL_CHUNK_SIZE)
    size = max(1, min(size, 1000))
    results: list[dict] = []
    db = SessionLocal()
    try:
        devices = (
            db.query(Device)
            .filter(
                Device.id.in_(device_ids or []),
                Device.auth_type == "jiaotu",
                Device.enabled.is_(True),
            )
            .order_by(Device.id)
            .all()
        )
        if not devices:
            logger.warning("椒图分批同步未找到可用设备: %s", device_ids)
            return {"results": []}

        for device in devices:
            host_batch = _pending_batch(db, device.id, "jiaotu_host")
            asset_batch = _pending_batch(db, device.id, "jiaotu_asset")
            if host_batch is None or asset_batch is None:
                results.append({
                    "device_id": device.id,
                    "device_name": device.name,
                    "status": "skipped",
                    "error": "没有待执行的同步批次",
                })
                continue
            try:
                host_result = sync_device_host_list(
                    db, device, host_batch.id, mode=mode,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "椒图主机清单同步失败 device=%s(%d) err=%s",
                    device.name, device.id, exc,
                )
                db.rollback()
                _mark_batch_failed(db, host_batch.id, str(exc))
                _mark_batch_failed(db, asset_batch.id, str(exc))
                results.append({
                    "device_id": device.id,
                    "device_name": device.name,
                    "status": "failed",
                    "error": str(exc),
                })
                continue

            sync_jiaotu_detail_chunk.apply_async(
                args=(
                    device.id, host_batch.id, asset_batch.id,
                    0, size, user_id, mode,
                ),
                countdown=1,
            )
            results.append({
                "device_id": device.id,
                "device_name": device.name,
                "status": "dispatched",
                "host_batch_id": host_batch.id,
                "asset_batch_id": asset_batch.id,
                "total_hosts": host_result.get("api_total", 0),
                "chunk_size": size,
            })
    finally:
        db.close()

    logger.info("椒图分批同步入口完成 results=%s", results)
    return {"results": results}


@celery_app.task(name="sync_jiaotu_detail_chunk", soft_time_limit=1800, time_limit=2100)
def sync_jiaotu_detail_chunk(
    device_id: int,
    host_batch_id: int,
    asset_batch_id: int,
    offset: int,
    chunk_size: int,
    user_id: int = 0,
    mode: str = "full",
) -> dict:
    """处理一批主机详情；未完成时自动派发下一批，全部完成后收尾。"""
    size = int(chunk_size or DETAIL_CHUNK_SIZE)
    db = SessionLocal()
    try:
        device = (
            db.query(Device)
            .filter(Device.id == device_id, Device.auth_type == "jiaotu")
            .first()
        )
        if device is None:
            _mark_batch_failed(db, asset_batch_id, "设备不存在或不是椒图设备")
            return {"status": "failed", "error": "device not found"}

        result = sync_device_detail_chunk(
            db, device, host_batch_id, asset_batch_id,
            offset=offset, chunk_size=size, mode=mode,
        )
        if not result.get("done"):
            sync_jiaotu_detail_chunk.apply_async(
                args=(
                    device_id, host_batch_id, asset_batch_id,
                    result["next_offset"], size, user_id, mode,
                ),
                countdown=3,
            )
            logger.info(
                "椒图详情分批进度 device=%s(%d) %s/%s",
                device.name, device.id,
                result.get("next_offset"), result.get("total_hosts"),
            )
            return {
                "status": "chunk_done",
                "device_id": device.id,
                "offset": offset,
                "next_offset": result.get("next_offset"),
                "total_hosts": result.get("total_hosts"),
            }

        final = finalize_device_asset_batch(
            db, device, host_batch_id, asset_batch_id,
            mode=mode, user_id=user_id,
        )
        logger.info(
            "椒图详情分批同步完成 device=%s(%d) status=%s rows=%s",
            device.name, device.id, final.get("asset_status"), final.get("asset_rows"),
        )
        if str(final.get("asset_status") or "").lower() == "success":
            from app.core.unified_asset.constants import SOURCE_TYPE_JIAOTU_HOST
            from app.core.unified_asset.dispatch import dispatch_reconcile_after_sync

            dispatch_reconcile_after_sync(
                source_types=[SOURCE_TYPE_JIAOTU_HOST],
                device_ids=[device_id],
                full_snapshot=mode == "full",
                trigger="after_sync",
            )
        # 椒图一次同步同时写主机和明细，成功后主机表、组件表、明细表都要重洗
        if str(final.get("asset_status") or "").lower() == "success":
            from app.tasks.asset_std_clean_tasks import dispatch_clean_after_sync

            dispatch_clean_after_sync(
                ["host", "component", "item"], trigger="jiaotu_assets", user_id=user_id,
            )
        return final
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        _mark_batch_failed(
            db, asset_batch_id, f"详情分批同步失败(offset={offset}): {exc}",
        )
        raise
    finally:
        db.close()
