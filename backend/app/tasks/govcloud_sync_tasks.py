"""青藤/天擎主机清单异步同步任务。

原先 ``/qingteng/sync``、``/tianqing/sync`` 在请求线程内逐台设备同步，设备多、
网络慢时会长时间占用连接。本任务把整批设备同步移到 Celery Worker，接口只负责
校验设备并立即返回 task_id。
"""
from __future__ import annotations

import logging

from app.core.celery_app import celery_app
from app.core.qingteng_asset_sync import get_qingteng_devices, sync_device_hosts
from app.core.tianqing_asset_sync import get_tianqing_devices, sync_device_endpoints
from app.database import SessionLocal

logger = logging.getLogger(__name__)


def _filter_devices(devices, device_ids):
    if not device_ids:
        return devices
    wanted = set(int(x) for x in device_ids)
    return [d for d in devices if d.id in wanted]


@celery_app.task(
    bind=True,
    name="sync_qingteng_hosts",
    max_retries=2,
    soft_time_limit=3600,
    time_limit=3900,
)
def sync_qingteng_hosts_task(
    self,
    device_ids: list[int] | None = None,
    user_id: int = 0,
    mode: str = "full",
) -> dict:
    db = SessionLocal()
    results: list[dict] = []
    try:
        devices = _filter_devices(get_qingteng_devices(db), device_ids)
        for dev in devices:
            try:
                res = sync_device_hosts(db, dev, user_id=user_id, mode=mode)
                results.append({"success": True, **res})
            except Exception as exc:  # noqa: BLE001
                db.rollback()
                logger.warning(
                    "青藤异步同步失败 device=%s(%d) err=%s", dev.name, dev.id, exc,
                )
                results.append({
                    "success": False,
                    "device_id": dev.id,
                    "device_name": dev.name,
                    "import_mode": mode,
                    "error": str(exc),
                })

        ok_ids = [r["device_id"] for r in results if r.get("success") and r.get("device_id")]
        if ok_ids:
            try:
                from app.core.unified_asset.constants import SOURCE_TYPE_QINGTENG_HOST
                from app.core.unified_asset.dispatch import dispatch_reconcile_after_sync

                dispatch_reconcile_after_sync(
                    source_types=[SOURCE_TYPE_QINGTENG_HOST],
                    device_ids=ok_ids,
                    full_snapshot=mode == "full" and len(ok_ids) == len(devices),
                    trigger="after_sync",
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("青藤异步同步后派发归集失败: %s", exc)
            # 青藤主机同步成功后，只重洗主机表
            from app.tasks.asset_std_clean_tasks import dispatch_clean_after_sync

            dispatch_clean_after_sync(["host"], trigger="qingteng_hosts", user_id=user_id)

        return {
            "success": len(ok_ids) == len(results),
            "mode": mode,
            "device_count": len(devices),
            "ok_count": len(ok_ids),
            "results": results,
        }
    except Exception as exc:  # noqa: BLE001
        logger.warning("青藤异步同步整批异常，准备重试: %s", exc)
        raise self.retry(exc=exc, countdown=30)
    finally:
        db.close()


@celery_app.task(
    bind=True,
    name="sync_tianqing_endpoints",
    max_retries=2,
    soft_time_limit=3600,
    time_limit=3900,
)
def sync_tianqing_endpoints_task(
    self,
    device_ids: list[int] | None = None,
    user_id: int = 0,
    mode: str = "full",
) -> dict:
    db = SessionLocal()
    results: list[dict] = []
    try:
        devices = _filter_devices(get_tianqing_devices(db), device_ids)
        for dev in devices:
            try:
                res = sync_device_endpoints(db, dev, user_id=user_id, mode=mode)
                results.append({"success": True, **res})
            except Exception as exc:  # noqa: BLE001
                db.rollback()
                logger.warning(
                    "天擎异步同步失败 device=%s(%d) err=%s", dev.name, dev.id, exc,
                )
                results.append({
                    "success": False,
                    "device_id": dev.id,
                    "device_name": dev.name,
                    "import_mode": mode,
                    "error": str(exc),
                })

        ok_ids = [r["device_id"] for r in results if r.get("success") and r.get("device_id")]
        if ok_ids:
            try:
                from app.core.unified_asset.constants import SOURCE_TYPE_TIANQING_ENDPOINT
                from app.core.unified_asset.dispatch import dispatch_reconcile_after_sync

                dispatch_reconcile_after_sync(
                    source_types=[SOURCE_TYPE_TIANQING_ENDPOINT],
                    device_ids=ok_ids,
                    full_snapshot=mode == "full" and len(ok_ids) == len(devices),
                    trigger="after_sync",
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("天擎异步同步后派发归集失败: %s", exc)
            # 天擎终端同步成功后，只重洗主机表
            from app.tasks.asset_std_clean_tasks import dispatch_clean_after_sync

            dispatch_clean_after_sync(["host"], trigger="tianqing_endpoints", user_id=user_id)

        return {
            "success": len(ok_ids) == len(results),
            "mode": mode,
            "device_count": len(devices),
            "ok_count": len(ok_ids),
            "results": results,
        }
    except Exception as exc:  # noqa: BLE001
        logger.warning("天擎异步同步整批异常，准备重试: %s", exc)
        raise self.retry(exc=exc, countdown=30)
    finally:
        db.close()
