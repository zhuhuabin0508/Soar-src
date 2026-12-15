"""L2 事件脊柱服务：原始事件持久化、状态机、DLQ 与恢复重放。"""
import hashlib
import json
import logging
import os
import threading
import time
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy.exc import IntegrityError

from app.core.timezone import beijing_now

logger = logging.getLogger(__name__)

STATUS_PENDING = "pending"
STATUS_PROCESSING = "processing"
STATUS_DONE = "done"
STATUS_FAILED = "failed"
MAX_ATTEMPTS = 3
PROCESSING_TIMEOUT = timedelta(minutes=10)


def _enabled() -> bool:
    return os.getenv("EVENT_SPINE_ENABLED", "1").strip().lower() not in ("0", "false", "off", "no")


def _event_id(event) -> str:
    payload = "|".join([
        str(getattr(event, "receiver_id", "") or ""),
        str(getattr(event, "source_ip", "") or ""),
        str(getattr(event, "received_at", "") or ""),
        str(getattr(event, "raw", "") or ""),
    ])
    return hashlib.sha256(payload.encode("utf-8", errors="ignore")).hexdigest()


def persist_raw_event(event) -> tuple[Optional[int], Optional[str], bool]:
    """持久化原始事件；返回 (spine_id, status, created)。

    DB 不可用时返回 (None, None, True)，调用方继续走内存队列，不阻塞接入。
    """
    if not _enabled():
        return None, None, True
    from app.database import SessionLocal
    from app.models.event_spine import EventSpine

    event_id = _event_id(event)
    db = SessionLocal()
    try:
        row = db.query(EventSpine).filter(EventSpine.event_id == event_id).first()
        if row is not None:
            return row.id, row.status, False
        row = EventSpine(
            event_id=event_id,
            receiver_id=getattr(event, "receiver_id", None),
            device_id=getattr(event, "device_id", None),
            source_type=getattr(event, "source_type", "") or "",
            source_ip=getattr(event, "source_ip", "") or "",
            transport=getattr(event, "transport", "") or "",
            received_at=getattr(event, "received_at", None) or beijing_now(),
            raw=getattr(event, "raw", "") or "",
            meta=json.dumps(getattr(event, "meta", {}) or {}, ensure_ascii=False),
            receiver=json.dumps(getattr(event, "receiver", {}) or {}, ensure_ascii=False, default=str),
            status=STATUS_PENDING,
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return row.id, row.status, True
    except IntegrityError:
        db.rollback()
        row = db.query(EventSpine).filter(EventSpine.event_id == event_id).first()
        return (row.id, row.status, False) if row else (None, None, True)
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.exception("事件脊柱持久化失败（继续走内存队列）")
        return None, None, True
    finally:
        db.close()


def _update_status(spine_id: Optional[int], status: str, error: Optional[str] = None,
                   *, attempts_inc: bool = False, processed: bool = False) -> None:
    if not spine_id:
        return
    from app.database import SessionLocal
    from app.models.event_spine import EventSpine

    db = SessionLocal()
    try:
        row = db.query(EventSpine).filter(EventSpine.id == spine_id).first()
        if row is None:
            return
        row.status = status
        if error is not None:
            row.error = str(error)[:4000]
        if attempts_inc:
            row.attempts = int(row.attempts or 0) + 1
        if processed:
            row.processed_at = beijing_now()
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.exception("事件脊柱状态更新失败 spine_id=%s status=%s", spine_id, status)
    finally:
        db.close()


def mark_processing(spine_id: Optional[int]) -> None:
    _update_status(spine_id, STATUS_PROCESSING)


def mark_done(spine_id: Optional[int]) -> None:
    _update_status(spine_id, STATUS_DONE, processed=True)


def mark_failed(spine_id: Optional[int], error: str) -> None:
    _update_status(spine_id, STATUS_FAILED, error=error, attempts_inc=True)


def mark_cancelled(spine_id: Optional[int], reason: str) -> None:
    _update_status(spine_id, STATUS_DONE, error=reason, processed=True)


def replay_one(spine_id: int) -> bool:
    from app.database import SessionLocal
    from app.models.event_spine import EventSpine

    db = SessionLocal()
    try:
        row = db.query(EventSpine).filter(EventSpine.id == spine_id).first()
        if row is None:
            return False
        row.status = STATUS_PENDING
        row.error = None
        row.attempts = 0
        db.commit()
        return True
    finally:
        db.close()


def replay_by_status(status: str = STATUS_FAILED, limit: int = 50) -> int:
    from app.database import SessionLocal
    from app.models.event_spine import EventSpine

    db = SessionLocal()
    try:
        rows = (
            db.query(EventSpine)
            .filter(EventSpine.status == status)
            .order_by(EventSpine.id.asc())
            .limit(limit)
            .all()
        )
        for row in rows:
            row.status = STATUS_PENDING
            row.error = None
            row.attempts = 0
        db.commit()
        return len(rows)
    finally:
        db.close()


def recover_candidates(limit: int = 50) -> list:
    """重置超时 processing，返回待处理的 RawEvent 列表。"""
    from app.database import SessionLocal
    from app.models.event_spine import EventSpine
    from app.core.log_receiver_manager.events import RawEvent

    db = SessionLocal()
    try:
        cutoff = beijing_now() - PROCESSING_TIMEOUT
        db.query(EventSpine).filter(
            EventSpine.status == STATUS_PROCESSING,
            EventSpine.updated_at < cutoff,
        ).update({"status": STATUS_PENDING}, synchronize_session=False)
        db.commit()
        rows = (
            db.query(EventSpine)
            .filter(
                EventSpine.status.in_([STATUS_PENDING, STATUS_FAILED]),
                EventSpine.attempts < MAX_ATTEMPTS,
            )
            .order_by(EventSpine.id.asc())
            .limit(limit)
            .all()
        )
        events = []
        for row in rows:
            try:
                events.append(RawEvent(
                    receiver_id=row.receiver_id or 0,
                    device_id=row.device_id,
                    source_type=row.source_type or "",
                    source_ip=row.source_ip or "",
                    received_at=row.received_at or beijing_now(),
                    transport=row.transport or "tcp",
                    raw=row.raw or "",
                    meta=json.loads(row.meta or "{}"),
                    receiver=json.loads(row.receiver or "{}"),
                    spine_id=row.id,
                ))
            except Exception:  # noqa: BLE001
                logger.exception("事件脊柱反序列化失败 spine_id=%s", row.id)
        return events
    finally:
        db.close()


def spine_stats() -> dict:
    from app.database import SessionLocal
    from app.models.event_spine import EventSpine
    from sqlalchemy import func

    db = SessionLocal()
    try:
        rows = db.query(EventSpine.status, func.count(EventSpine.id)).group_by(EventSpine.status).all()
        stats = {status: count for status, count in rows}
        stats["total"] = sum(stats.values())
        return stats
    finally:
        db.close()


def list_spine(status: Optional[str] = None, limit: int = 100) -> list[dict]:
    from app.database import SessionLocal
    from app.models.event_spine import EventSpine

    db = SessionLocal()
    try:
        query = db.query(EventSpine)
        if status:
            query = query.filter(EventSpine.status == status)
        rows = query.order_by(EventSpine.id.desc()).limit(limit).all()
        return [
            {
                "id": row.id,
                "event_id": row.event_id,
                "receiver_id": row.receiver_id,
                "device_id": row.device_id,
                "source_type": row.source_type,
                "source_ip": row.source_ip,
                "transport": row.transport,
                "status": row.status,
                "attempts": row.attempts,
                "error": row.error,
                "received_at": row.received_at.strftime("%Y-%m-%d %H:%M:%S") if row.received_at else None,
                "created_at": row.created_at.strftime("%Y-%m-%d %H:%M:%S") if row.created_at else None,
                "processed_at": row.processed_at.strftime("%Y-%m-%d %H:%M:%S") if row.processed_at else None,
            }
            for row in rows
        ]
    finally:
        db.close()


def retention_days() -> int:
    """已完成事件保留天数（<=0 表示不清理）。"""
    try:
        return int(os.getenv("EVENT_SPINE_RETENTION_DAYS", "7"))
    except (TypeError, ValueError):
        return 7


def cleanup_done(days: Optional[int] = None, batch: int = 1000) -> int:
    """删除超过保留期的已完成事件（按 processed_at），返回删除条数。"""
    days = retention_days() if days is None else int(days)
    if days <= 0:
        return 0
    from app.database import SessionLocal
    from app.models.event_spine import EventSpine

    db = SessionLocal()
    deleted = 0
    try:
        cutoff = beijing_now() - timedelta(days=days)
        while True:
            ids = [
                row[0]
                for row in (
                    db.query(EventSpine.id)
                    .filter(
                        EventSpine.status == STATUS_DONE,
                        EventSpine.processed_at.isnot(None),
                        EventSpine.processed_at < cutoff,
                    )
                    .order_by(EventSpine.id.asc())
                    .limit(batch)
                    .all()
                )
            ]
            if not ids:
                break
            db.query(EventSpine).filter(EventSpine.id.in_(ids)).delete(
                synchronize_session=False
            )
            db.commit()
            deleted += len(ids)
            if len(ids) < batch:
                break
        if deleted:
            logger.info("事件脊柱清理：删除 %s 条已完成事件（保留 %s 天）", deleted, days)
        return deleted
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.exception("事件脊柱清理失败（不影响恢复）")
        return deleted
    finally:
        db.close()


def start_spine_recovery(bus, interval: int = 30) -> None:
    """启动恢复线程：只应由持有监听锁的进程调用。"""
    if not _enabled():
        return

    def _loop():
        last_cleanup = 0.0
        while True:
            try:
                now = time.monotonic()
                if now - last_cleanup >= 3600:
                    cleanup_done()
                    last_cleanup = now
                events = recover_candidates(50)
                for event in events:
                    bus.publish(event, persist=False)
                if events:
                    logger.info("事件脊柱恢复：重新入队 %s 条", len(events))
            except Exception:  # noqa: BLE001
                logger.exception("事件脊柱恢复循环异常")
            time.sleep(interval)

    threading.Thread(target=_loop, name="event-spine-recovery", daemon=True).start()
