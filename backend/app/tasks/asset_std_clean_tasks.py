"""四张公共表清洗 Celery 任务。

由两种入口派发，API 或同步任务先创建 pending 批次，再调用本任务：

- 手工触发：``POST /asset/v7/std/clean``，默认四张表全洗；
- 同步成功后自动触发：各同步任务调用 ``dispatch_clean_after_sync``，
  只清洗该同步写入的原始表对应的公共表。

任务只读原始表，把结果写入 std_asset_host / component / item / surface，
过程记在批次上：

- ``status``：pending → running → success / failed；指定的表都成功才是 success；
- ``phase``：当前清洗到哪张表；
- ``stats``：要洗的表、任务 ID、开始/结束时间、每张表的写入行数和跳过行数、失败原因；
- ``note``：失败原因原文。

同一时间只有一个清洗任务在写公共表：别的清洗还在跑时，本任务排队等待。

清洗失败不重试：原因写在批次上，由人工排查后重新触发。
"""
from __future__ import annotations

import logging
import threading
import time
from contextlib import contextmanager
from datetime import timedelta

from celery.exceptions import MaxRetriesExceededError, Retry
from sqlalchemy import text

from app.core.asset_mac import refresh_ledger_mac_safely
from app.core.asset_pool_status import sync_pool_inbound_status_safely
from app.core.asset_std_clean import (
    STD_TABLE_LABELS,
    STD_TABLE_ORDER,
    StdCleanError,
    clean_std_assets,
)
from app.core.celery_app import celery_app
from app.core.timezone import beijing_now, to_beijing_iso
from app.database import SessionLocal
from app.models.govcloud_asset import GovCloudImportBatch

logger = logging.getLogger(__name__)

# 清洗批次在 govcloud_import_batches 里的资源类型
STD_CLEAN_RESOURCE_TYPE = "asset_std_clean"
# 超过这个时间仍未完成的批次视为失效（worker 被硬杀等），允许重新派发；
# 任务自身的软超时是 1 小时，所以正常运行的批次不会被误判
STALE_AFTER = timedelta(hours=2)


def expire_stale_clean_batches(db) -> None:
    """把超时仍是 pending/running 的清洗批次标记为失败。"""
    stale = (
        db.query(GovCloudImportBatch)
        .filter(
            GovCloudImportBatch.resource_type == STD_CLEAN_RESOURCE_TYPE,
            GovCloudImportBatch.status.in_(("pending", "running")),
            GovCloudImportBatch.created_at < beijing_now() - STALE_AFTER,
        )
        .all()
    )
    for batch in stale:
        batch.status = "failed"
        batch.phase = "超时"
        batch.percent = 100
        batch.note = "清洗任务超过 2 小时未完成，已标记失败"
    if stale:
        db.commit()


def get_active_clean_batch(db, *, expire: bool = True):
    """返回正在排队的清洗批次；没有返回 None。

    ``expire=True`` 时先把超时批次置为失败（会提交当前事务）。
    在派发锁里调用时必须传 ``expire=False``：提交会把事务级咨询锁放掉。
    """
    if expire:
        expire_stale_clean_batches(db)
    return (
        db.query(GovCloudImportBatch)
        .filter(
            GovCloudImportBatch.resource_type == STD_CLEAN_RESOURCE_TYPE,
            GovCloudImportBatch.status.in_(("pending", "running")),
        )
        .order_by(GovCloudImportBatch.id.desc())
        .first()
    )


# 派发锁的咨询锁编号（项目内固定，不要与其他模块重复）
DISPATCH_LOCK_KEY = 2026122103
# 非 PostgreSQL 数据库（单元测试用的 SQLite）没有咨询锁，用进程内互斥锁代替
_dispatch_fallback_lock = threading.Lock()


@contextmanager
def clean_dispatch_lock(db):
    """清洗派发锁：同一时间只允许一个请求执行「检查进行中批次 → 新建批次并提交」。

    PostgreSQL 用事务级咨询锁，随事务提交或回滚自动释放，多个后端进程之间同样互斥；
    两个请求同时到达时，后到的请求要等先到的提交完批次，再查到已有批次并返回 409。
    """
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": DISPATCH_LOCK_KEY})
        try:
            yield
        except BaseException:
            # 抛 409 等异常时当前事务没有提交，回滚以释放咨询锁
            db.rollback()
            raise
    else:
        with _dispatch_fallback_lock:
            yield


def claim_clean_batch(db, batch_id: int) -> bool:
    """把批次从 pending 原子地改成 running，抢到返回 True。

    同一批次被重复投递时，只有一个任务能改成功，另一个直接跳过，
    避免两份清洗同时清空、写入同一张公共表。
    """
    claimed = (
        db.query(GovCloudImportBatch)
        .filter(
            GovCloudImportBatch.id == batch_id,
            GovCloudImportBatch.status == "pending",
        )
        .update({"status": "running"}, synchronize_session=False)
    )
    db.commit()
    return claimed == 1


class CleanAlreadyRunning(Exception):
    """已有清洗批次在排队或运行，本次没有新建批次。"""

    def __init__(self, active: GovCloudImportBatch):
        super().__init__(f"批次 {active.id} 正在清洗")
        self.active = active


def create_clean_batch(
    db,
    tables: list[str] | None,
    *,
    trigger: str,
    user_id: int = 0,
    reject_if_active: bool = True,
) -> GovCloudImportBatch:
    """新建一条待执行的清洗批次。

    ``tables`` 是这次要洗的公共表，空表示四张表全洗；``trigger`` 记录触发来源
    （手工触发或哪个同步任务）。新建在派发锁里完成。

    ``reject_if_active=True`` 时已有排队/运行中的批次则不新建，抛出
    ``CleanAlreadyRunning``（手工触发用）；为 False 时照样新建，新批次会排在
    已有批次之后执行（同步任务自动触发用，保证同步过的表一定会被洗到）。
    """
    tables = list(dict.fromkeys(tables or list(STD_TABLE_ORDER)))
    unknown = [name for name in tables if name not in STD_TABLE_ORDER]
    if unknown:
        raise ValueError(f"未知的公共表: {unknown}")
    # 先处理超时批次：这一步会提交事务，必须放在派发锁之前
    expire_stale_clean_batches(db)
    with clean_dispatch_lock(db):
        active = get_active_clean_batch(db, expire=False)
        if active is not None and reject_if_active:
            raise CleanAlreadyRunning(active)
        batch = GovCloudImportBatch(
            resource_type=STD_CLEAN_RESOURCE_TYPE,
            filename=("四张公共表清洗" if trigger == TRIGGER_MANUAL else f"同步后清洗:{trigger}")[:300],
            import_mode="full",
            status="pending",
            phase="排队中" if active is None else "等待其他清洗任务",
            percent=0,
            created_by=user_id,
            created_at=beijing_now(),
            stats={"requested_tables": tables, "trigger": trigger},
        )
        db.add(batch)
        db.commit()
        return batch


# 触发来源：手工触发
TRIGGER_MANUAL = "manual"


def dispatch_clean_after_sync(tables: list[str], *, trigger: str, user_id: int = 0) -> dict:
    """同步成功后派发对应公共表的清洗。

    供各同步任务在成功后调用。这里只新建批次并派发后台任务，不在同步任务里执行清洗。
    任何异常只记日志并返回 failed，不向上抛，清洗失败不能把同步结果改成失败。
    """
    db = SessionLocal()
    try:
        try:
            batch = create_clean_batch(db, tables, trigger=trigger, user_id=user_id, reject_if_active=False)
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            logger.warning("同步后创建清洗批次失败 trigger=%s tables=%s err=%s", trigger, tables, exc)
            return {"status": "failed", "error": str(exc), "tables": tables, "trigger": trigger}
        batch_id = batch.id
        try:
            task = clean_std_assets_task.delay(batch_id, user_id)
            task_id = str(getattr(task, "id", "") or "")
            batch.stats = {**(batch.stats or {}), "task_id": task_id}
            db.commit()
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            _mark_batch_failed(
                db, batch_id, f"清洗任务派发失败（Redis/Celery 未就绪）: {exc}",
            )
            logger.warning("同步后派发清洗任务失败 trigger=%s batch=%s err=%s", trigger, batch_id, exc)
            return {"status": "failed", "batch_id": batch_id, "error": str(exc), "tables": tables, "trigger": trigger}
        logger.info("同步后已派发清洗 trigger=%s tables=%s batch=%s", trigger, tables, batch_id)
        return {"status": "dispatched", "batch_id": batch_id, "task_id": task_id, "tables": tables, "trigger": trigger}
    finally:
        db.close()


# 同步触发清洗时，如果另一个清洗任务正在跑，本任务每隔多久重新检查一次、最多等多久
WAIT_RETRY_SECONDS = 15
WAIT_MAX_RETRIES = 480  # 15 秒 × 480 = 2 小时


def _claim_when_no_other_running(db, batch_id: int) -> str:
    """确认没有别的清洗在跑，再原子抢占本批次。

    返回 ``claimed``（抢到执行权）、``busy``（别的清洗正在跑，需稍后重试）或
    ``gone``（批次已不在排队中，比如等待期间被标记为失效）。

    检查和抢占都在派发锁里完成：多个清洗任务同时醒来时，只有一个能抢到执行权，
    其余的稍后重试。始终保证同一时间只有一个清洗任务在写公共表。
    """
    expire_stale_clean_batches(db)
    with clean_dispatch_lock(db):
        other_running = (
            db.query(GovCloudImportBatch)
            .filter(
                GovCloudImportBatch.resource_type == STD_CLEAN_RESOURCE_TYPE,
                GovCloudImportBatch.status == "running",
                GovCloudImportBatch.id != batch_id,
            )
            .first()
        )
        if other_running is not None:
            batch = db.query(GovCloudImportBatch).filter(GovCloudImportBatch.id == batch_id).first()
            if batch is not None and batch.status == "pending":
                batch.phase = f"等待清洗批次 {other_running.id} 完成"
                db.commit()
            return "busy"
        return "claimed" if claim_clean_batch(db, batch_id) else "gone"


def get_latest_clean_batch(db):
    """返回最近一个清洗批次；没有返回 None。"""
    return (
        db.query(GovCloudImportBatch)
        .filter(GovCloudImportBatch.resource_type == STD_CLEAN_RESOURCE_TYPE)
        .order_by(GovCloudImportBatch.id.desc())
        .first()
    )


def _save_batch(db, batch: GovCloudImportBatch) -> None:
    """单独提交批次进度；进度更新不放在公共表的清洗事务里。"""
    db.commit()


# max_retries=None：排队等待不受 Celery 默认 3 次重试的限制（约 45 秒就会判失败），
# 能等多久由 WAIT_MAX_RETRIES 控制
@celery_app.task(bind=True, name="clean_std_assets", max_retries=None, soft_time_limit=3600, time_limit=3900)
def clean_std_assets_task(self, batch_id: int, user_id: int = 0) -> dict:
    """按批次 ID 执行一次清洗；要洗哪些表取自批次的 ``requested_tables``。"""
    db = SessionLocal()
    try:
        # 另一个清洗任务还在跑时稍后重试，不并行执行；等太久则按失败处理
        outcome = _claim_when_no_other_running(db, batch_id)
        while outcome == "busy":
            if self.request.retries >= WAIT_MAX_RETRIES:
                _mark_batch_failed(db, batch_id, "等待其他清洗任务结束超时（超过 2 小时）")
                return {"batch_id": batch_id, "status": "failed", "error": "等待其他清洗任务结束超时"}
            raise self.retry(countdown=WAIT_RETRY_SECONDS)
        if outcome == "gone":
            logger.warning("清洗批次已不在排队中，跳过 batch=%s", batch_id)
            return {"batch_id": batch_id, "status": "skipped"}
        batch = db.query(GovCloudImportBatch).filter(GovCloudImportBatch.id == batch_id).first()
        # 要洗的表在建批次时确定，任务重试期间保持不变
        tables = list((batch.stats or {}).get("requested_tables") or STD_TABLE_ORDER)

        started_at = beijing_now()
        batch.phase = "开始清洗"
        batch.percent = 0
        batch.stats = {
            **(batch.stats or {}),
            "started_at": to_beijing_iso(started_at),
            "tables": {},
            "skipped": 0,
        }
        _save_batch(db, batch)

        def _on_table_start(name: str) -> None:
            batch.phase = f"清洗{STD_TABLE_LABELS[name]}"
            batch.percent = int(100 * tables.index(name) / len(tables))
            batch.stats = {**(batch.stats or {}), "current_table": name}
            _save_batch(db, batch)

        clock = time.perf_counter()
        try:
            result = clean_std_assets(db, tables=tables, on_table_start=_on_table_start)
        except StdCleanError as exc:
            # 失败的表已回滚，保持清洗前的内容；已完成表的结果留在批次上
            duration_ms = int((time.perf_counter() - clock) * 1000)
            batch.status = "failed"
            batch.phase = "清洗失败"
            batch.percent = 100
            batch.note = f"{STD_TABLE_LABELS[exc.table]}清洗失败: {exc.reason}"[:2000]
            batch.stats = {
                **(batch.stats or {}),
                "current_table": None,
                "failed_table": exc.table,
                "tables": exc.completed,
                "skipped": sum(t["skipped"] for t in exc.completed.values()),
                "finished_at": to_beijing_iso(beijing_now()),
                "duration_ms": duration_ms,
            }
            _save_batch(db, batch)
            logger.warning("四张公共表清洗失败 batch=%s table=%s err=%s", batch_id, exc.table, exc.reason)
            return {"batch_id": batch_id, "status": "failed", "table": exc.table, "error": exc.reason}

        duration_ms = int((time.perf_counter() - clock) * 1000)
        batch.status = "success"
        batch.phase = "清洗完成"
        batch.percent = 100
        batch.note = ""
        batch.stats = {
            **(batch.stats or {}),
            "current_table": None,
            "tables": result["tables"],
            "skipped": result["skipped"],
            "finished_at": to_beijing_iso(beijing_now()),
            "duration_ms": duration_ms,
        }
        _save_batch(db, batch)
        logger.info("四张公共表清洗完成 batch=%s tables=%s skipped=%s",
                    batch_id, result["tables"], result["skipped"])
        # 清洗结果变了：先做后续同步的 MAC 更新（跟随选定来源 / 单 MAC 更新 / 待重选），
        # 再按批回写认领池的已入库状态；两步都在保存点里执行，失败不影响清洗结果
        mac_refresh, mac_refresh_error = refresh_ledger_mac_safely(db)
        pool_status, pool_error = sync_pool_inbound_status_safely(db)
        batch.stats = {**(batch.stats or {}), "mac_refresh": mac_refresh,
                       "mac_refresh_error": mac_refresh_error,
                       "pool_status": pool_status, "pool_status_error": pool_error}
        _save_batch(db, batch)
        return {
            "batch_id": batch_id, "status": "success", **result,
            "mac_refresh": mac_refresh, "mac_refresh_error": mac_refresh_error,
            "pool_status": pool_status, "pool_status_error": pool_error,
        }
    except Retry:
        # 等待其他清洗任务的重试信号，原样抛回给 Celery
        raise
    except MaxRetriesExceededError:
        # 任务未设置重试上限，正常不会走到这里；万一部署配置另设了上限，也按等待超时记录原因
        db.rollback()
        _mark_batch_failed(db, batch_id, "等待其他清洗任务结束超时（重试次数达到上限）")
        return {"batch_id": batch_id, "status": "failed", "error": "等待其他清洗任务结束超时"}
    except Exception as exc:  # noqa: BLE001
        # 进度写入等清洗之外的异常：同样把批次置为失败，避免永久停在 running
        logger.exception("四张公共表清洗任务异常 batch=%s", batch_id)
        _mark_batch_failed(db, batch_id, exc)
        return {"batch_id": batch_id, "status": "failed", "error": str(exc)}
    finally:
        db.close()


def _mark_batch_failed(db, batch_id: int, error: object) -> None:
    """清洗流程之外的异常兜底：把仍在 pending/running 的批次置为失败。

    ``error`` 可以是异常，也可以是已经写好的失败原因文字。
    """
    reason = f"{type(error).__name__}: {error}" if isinstance(error, BaseException) else str(error)
    try:
        db.rollback()
        batch = db.query(GovCloudImportBatch).filter(GovCloudImportBatch.id == batch_id).first()
        if batch is None or (batch.status or "") not in ("pending", "running"):
            return
        batch.status = "failed"
        batch.phase = "清洗失败"
        batch.percent = 100
        batch.note = reason[:2000]
        db.commit()
    except Exception as inner:  # noqa: BLE001
        logger.warning("标记清洗批次失败时出错 batch=%s err=%s", batch_id, inner)
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
