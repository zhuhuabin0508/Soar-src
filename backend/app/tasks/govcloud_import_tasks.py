"""政务云 Excel 静默异步导入任务。

接口先保存上传文件并创建 pending 批次，立即返回 batch_id；本任务在 Worker
中解析文件、分块 upsert，并把 ``processed_rows`` 等检查点写入批次 ``stats``。
失败重试时从 ``processed_rows`` 续跑，避免整批回滚或重复处理。
"""
from __future__ import annotations

import logging
import os
import time
from pathlib import Path

from app.core.async_job_utils import is_retryable_exception, retry_countdown
from app.core.celery_app import celery_app
from app.database import SessionLocal
from app.models.govcloud_asset import GovCloudImportBatch

logger = logging.getLogger(__name__)

MAX_RETRIES = 3


def _cleanup_file(path: str) -> None:
    try:
        os.remove(path)
    except FileNotFoundError:
        return
    except Exception as exc:  # noqa: BLE001
        logger.warning("清理导入文件失败 path=%s err=%s", path, exc)


@celery_app.task(
    bind=True,
    name="import_govcloud_excel",
    max_retries=MAX_RETRIES,
    soft_time_limit=1800,
    time_limit=1860,
)
def import_govcloud_excel_task(
    self,
    batch_id: int,
    rtype: str,
    import_mode: str,
    file_path: str,
    filename: str = "",
    file_size: int = 0,
    user_id: int = 0,
) -> dict:
    """后台解析并导入 Excel/CSV；支持检查点续跑。"""
    from app.api.v1.govcloud import (
        _parse_csv,
        _parse_excel,
        _prepare_import_rows,
        _run_govcloud_import,
    )

    db = SessionLocal()
    started = time.perf_counter()
    try:
        batch = (
            db.query(GovCloudImportBatch)
            .filter(GovCloudImportBatch.id == batch_id)
            .first()
        )
        if batch is None:
            logger.warning("Excel 异步导入批次不存在: %s", batch_id)
            return {"status": "missing", "batch_id": batch_id}
        if (batch.status or "").lower() == "success":
            _cleanup_file(file_path)
            return {"status": "success", "batch_id": batch_id, "skipped": True}

        batch.status = "running"
        batch.phase = "解析文件"
        batch.percent = 2
        batch.note = ""
        db.commit()

        raw = Path(file_path).read_bytes()
        is_csv = (filename or "").lower().endswith(".csv")
        rows = _parse_csv(raw) if is_csv else _parse_excel(raw)
        if not rows:
            raise ValueError(
                "未解析到数据行（xlsx 需 Sheet「原始数据」；csv 需首行为表头）"
            )
        unique_rows, unique_ids, skipped, duplicate = _prepare_import_rows(rows)
        if not unique_rows:
            raise ValueError(
                f"{len(rows)} 行均无法识别唯一标识（需要 _id / instance_id / source_id 列）"
            )

        stats = dict(batch.stats or {})
        offset = int(stats.get("processed_rows", 0) or 0)
        result = _run_govcloud_import(
            db,
            batch=batch,
            rtype=rtype,
            unique_rows=unique_rows,
            unique_ids=unique_ids,
            excel_rows=len(rows),
            skipped=skipped,
            duplicate=duplicate,
            import_mode=import_mode,
            start_offset=offset,
            started=started,
        )

        # 入库成功后派发统一资产归集；失败只记录日志，不影响导入结果。
        try:
            from app.core.unified_asset.dispatch import dispatch_reconcile_after_sync

            dispatch_reconcile_after_sync(
                source_types=[rtype.split(":", 1)[0]],
                full_snapshot=import_mode == "full",
                trigger="after_import",
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("导入后派发统一资产归集失败: %s", exc)

        _cleanup_file(file_path)
        logger.info(
            "Excel 异步导入完成 batch=%s type=%s mode=%s rows=%d live=%d",
            batch_id, rtype, import_mode, len(rows), result.get("live_count"),
        )
        return result
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        batch = (
            db.query(GovCloudImportBatch)
            .filter(GovCloudImportBatch.id == batch_id)
            .first()
        )
        retryable = is_retryable_exception(exc)
        retries = int(getattr(self.request, "retries", 0) or 0)
        if retryable and retries < MAX_RETRIES:
            if batch is not None:
                batch.status = "retrying"
                batch.phase = "等待重试"
                batch.note = f"导入失败将重试: {exc}"[:2000]
                db.commit()
            logger.warning(
                "Excel 异步导入失败，准备第 %d 次重试 batch=%s err=%s",
                retries + 1, batch_id, exc,
            )
            raise self.retry(
                exc=exc,
                countdown=retry_countdown(retries),
            )
        if batch is not None:
            batch.status = "failed"
            batch.phase = "失败"
            batch.percent = 100
            batch.note = f"导入失败: {exc}"[:2000]
            db.commit()
        _cleanup_file(file_path)
        logger.exception("Excel 异步导入最终失败 batch=%s", batch_id)
        raise
    finally:
        db.close()
