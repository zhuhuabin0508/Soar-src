"""InProcessBus：进程内有界队列总线（默认后端）。

两种模式：
- 单队列（``multi_queue=False``，直接实例化时的默认值，兼容旧行为）：
  一个 2000 条有界队列 + 固定 worker 池；
- 多队列（``multi_queue=True``，由 ``get_bus()`` 工厂按默认配置启用）：
  按用途拆为 syslog_high / api_control / pull_batch / audit 四类队列，
  每类队列再按 ``hash(receiver_id|source_ip)`` 分片到固定 worker，
  实现故障域隔离与同源事件顺序保证。

两类模式都保留：
- 队列满按 1s 窗口聚合丢弃警告；
- ``LOG_BUS_SINGLE_QUEUE=1`` 可回退单队列。
"""
import hashlib
import logging
import os
import queue
import threading
import time as _time
from typing import Callable, Optional

from ..events import RawEvent
from .base import RawEventBus

logger = logging.getLogger(__name__)

# 单队列默认参数（兼容旧行为）
_INGEST_WORKERS = 8
_INGEST_QUEUE_MAX = 2000
# 背压丢弃警告节流窗口（秒）
_DROP_LOG_WINDOW_S = 1.0

# 多队列默认规格：name -> (workers, total_maxsize)
_DEFAULT_QUEUE_SPECS: dict[str, tuple[int, int]] = {
    "syslog_high": (4, 2000),
    "api_control": (2, 1000),
    "pull_batch": (2, 2000),
    "audit": (1, 1000),
}
# consume() 扫描优先级（控制/审计优先）
_QUEUE_PRIORITY = ("api_control", "audit", "syslog_high", "pull_batch")

# 传输方式 → 队列分类
_PULL_TRANSPORTS = frozenset({"kafka", "jdbc", "file", "pcap", "netflow", "snmp"})
_CONTROL_TRANSPORTS = frozenset({"rest_api", "api", "http", "https"})


def classify_queue(event: RawEvent) -> str:
    """按事件 meta / transport / source_type 选择队列。"""
    meta = getattr(event, "meta", None) or {}
    override = str(meta.get("queue") or "").strip().lower()
    if override in _DEFAULT_QUEUE_SPECS:
        return override
    transport = str(
        getattr(event, "transport", "") or getattr(event, "source_type", "") or ""
    ).lower()
    if transport in _CONTROL_TRANSPORTS:
        return "api_control"
    if transport == "audit":
        return "audit"
    if transport in _PULL_TRANSPORTS:
        return "pull_batch"
    return "syslog_high"


def _parse_queue_specs() -> dict[str, tuple[int, int]]:
    """解析 ``LOG_BUS_QUEUES``（name:workers:maxsize,...），非法项回退默认。"""
    raw = (os.getenv("LOG_BUS_QUEUES") or "").strip()
    if not raw:
        return dict(_DEFAULT_QUEUE_SPECS)
    specs = dict(_DEFAULT_QUEUE_SPECS)
    for part in raw.split(","):
        bits = [b.strip() for b in part.split(":")]
        if len(bits) != 3 or not bits[0]:
            continue
        try:
            workers = max(1, int(bits[1]))
            maxsize = max(1, int(bits[2]))
        except ValueError:
            continue
        specs[bits[0]] = (workers, maxsize)
    return specs


class _Shard:
    """单个分片：有界队列 + 一个固定 worker。"""

    def __init__(self, name: str, index: int, maxsize: int) -> None:
        self.name = name
        self.index = index
        self.queue: "queue.Queue" = queue.Queue(maxsize=maxsize)
        self.thread: Optional[threading.Thread] = None
        self.accepted = 0
        self.dropped = 0

    def oldest_age(self) -> float:
        """队首事件年龄（秒）；队列为空返回 0。"""
        with self.queue.mutex:
            if not self.queue.queue:
                return 0.0
            enqueued_at = self.queue.queue[0][1]
        return max(0.0, _time.monotonic() - enqueued_at)


class InProcessBus(RawEventBus):
    """进程内总线：单队列或多队列 + 固定 worker 池。"""

    def __init__(
        self,
        maxsize: int = _INGEST_QUEUE_MAX,
        workers: int = _INGEST_WORKERS,
        *,
        multi_queue: bool = False,
    ) -> None:
        self._multi = bool(multi_queue)
        self._handler: Optional[Callable[[RawEvent], None]] = None
        self._started = False
        self._start_lock = threading.Lock()
        self._thread_local = threading.local()
        self._dropped_total = 0
        self._drop_state: dict = {"count": 0, "last_log": 0.0}

        if self._multi:
            self._specs = _parse_queue_specs()
            self._shards: dict[str, list[_Shard]] = {}
            self._queue_drop_state: dict[str, dict] = {}
            for name, (q_workers, q_maxsize) in self._specs.items():
                per_shard = max(1, q_maxsize // q_workers)
                self._shards[name] = [
                    _Shard(name, i, per_shard) for i in range(q_workers)
                ]
                self._queue_drop_state[name] = {"count": 0, "last_log": 0.0}
            self._maxsize = sum(
                s.queue.maxsize for shards in self._shards.values() for s in shards
            )
            self._workers = sum(len(v) for v in self._shards.values())
        else:
            self._queue: "queue.Queue[RawEvent]" = queue.Queue(maxsize=maxsize)
            self._workers = workers
            self._maxsize = maxsize

    # ------------------------------------------------------------------
    # 生产端
    # ------------------------------------------------------------------
    def publish(self, event: RawEvent, blocking: bool = False, timeout: float = 5.0,
                persist: bool = True) -> bool:
        """投递事件；persist=True 时先写事件脊柱（L2）。"""
        if not event or not event.raw:
            return True
        if persist:
            try:
                from app.core.event_spine import persist_raw_event
                spine_id, status, created = persist_raw_event(event)
                if spine_id:
                    event.spine_id = spine_id
                if not created and status in ("pending", "processing", "done"):
                    return True
            except Exception:  # noqa: BLE001
                logger.exception("事件脊柱写入异常（继续走内存队列）")
        if self._multi:
            return self._publish_multi(event, blocking, timeout)
        try:
            if blocking:
                self._queue.put(event, timeout=timeout)
                return True
            self._queue.put_nowait(event)
            return True
        except queue.Full:
            self._drop_warning_record("default")
            return False

    @staticmethod
    def _shard_index(event: RawEvent, count: int) -> int:
        if count <= 1:
            return 0
        key = f"{getattr(event, 'receiver_id', '')}|{getattr(event, 'source_ip', '')}"
        digest = hashlib.sha1(key.encode("utf-8", errors="ignore")).digest()
        return int.from_bytes(digest[:4], "big") % count

    def _publish_multi(self, event: RawEvent, blocking: bool, timeout: float) -> bool:
        name = classify_queue(event)
        shards = self._shards.get(name) or self._shards["syslog_high"]
        shard = shards[self._shard_index(event, len(shards))]
        try:
            if blocking:
                shard.queue.put((event, _time.monotonic()), timeout=timeout)
            else:
                shard.queue.put_nowait((event, _time.monotonic()))
            shard.accepted += 1
            return True
        except queue.Full:
            shard.dropped += 1
            self._dropped_total += 1
            self._drop_warning_record(name)
            return False

    # ------------------------------------------------------------------
    # 消费端
    # ------------------------------------------------------------------
    def consume(self) -> RawEvent:
        """取出一条事件（多队列按优先级扫描；仅供兼容/测试调用）。"""
        if not self._multi:
            return self._queue.get()
        while True:
            for name in _QUEUE_PRIORITY:
                for shard in self._shards.get(name, []):
                    try:
                        event, _ = shard.queue.get_nowait()
                        self._thread_local.last_queue = shard.queue
                        return event
                    except queue.Empty:
                        continue
            # 全部为空：阻塞在优先级最高的队列上，避免空转
            shard = self._shards[_QUEUE_PRIORITY[0]][0]
            event, _ = shard.queue.get()
            self._thread_local.last_queue = shard.queue
            return event

    def task_done(self) -> None:
        q = getattr(self._thread_local, "last_queue", None)
        if q is not None:
            q.task_done()
            return
        if not self._multi:
            self._queue.task_done()

    def set_handler(self, handler: Callable[[RawEvent], None]) -> None:
        self._handler = handler

    def start(self) -> None:
        """启动 worker 线程池（幂等）。"""
        with self._start_lock:
            if self._started:
                return
            self._started = True
            if self._multi:
                for name, shards in self._shards.items():
                    for shard in shards:
                        t = threading.Thread(
                            target=self._shard_worker_loop, args=(shard,),
                            daemon=True, name=f"log-ingest-{name}-{shard.index}",
                        )
                        shard.thread = t
                        t.start()
            else:
                self._worker_threads = []
                for i in range(self._workers):
                    wt = threading.Thread(
                        target=self._worker_loop, daemon=True, name=f"log-ingest-{i}"
                    )
                    wt.start()
                    self._worker_threads.append(wt)

    def _handle_event(self, event: RawEvent) -> None:
        try:
            if self._handler is None:
                logger.error("总线 handler 未注入，事件被丢弃（应先 set_handler 再 start）")
            else:
                self._handler(event)
        except Exception:  # noqa: BLE001
            logger.exception("入站 worker 处理异常（忽略）")

    def _shard_worker_loop(self, shard: _Shard) -> None:
        """分片 worker：同源事件固定落到同一分片，保证顺序。"""
        while True:
            try:
                event, _ = shard.queue.get()
                try:
                    self._handle_event(event)
                finally:
                    shard.queue.task_done()
            except Exception:  # noqa: BLE001
                logger.exception("入站分片 worker 异常（忽略）")

    def _worker_loop(self) -> None:
        """单队列 worker：取事件并送入流水线（异常吞掉，永不退出）。"""
        while True:
            try:
                event = self._queue.get()
                try:
                    self._handle_event(event)
                finally:
                    self._queue.task_done()
            except Exception:  # noqa: BLE001
                logger.exception("入站 worker 取队列异常（忽略）")

    def stop(self, join_timeout: float = 5.0) -> None:  # pragma: no cover
        """停止 worker 池（守护线程，仅用于测试与关停）。"""
        with self._start_lock:
            threads = []
            if self._multi:
                threads = [
                    s.thread for shards in self._shards.values() for s in shards
                    if s.thread is not None
                ]
                for shards in self._shards.values():
                    for s in shards:
                        s.thread = None
            else:
                threads = list(getattr(self, "_worker_threads", []))
                self._worker_threads = []
            self._started = False
        for t in threads:
            if t is not threading.current_thread():
                t.join(timeout=join_timeout)
        self.flush_drop_warning(trigger="shutdown")

    # ------------------------------------------------------------------
    # 运行指标与背压告警
    # ------------------------------------------------------------------
    def stats(self) -> dict:
        if not self._multi:
            return {
                "backend": "inprocess",
                "single_queue": True,
                "qsize": self._queue.qsize(),
                "maxsize": self._queue.maxsize,
                "dropped": self._dropped_total,
                "workers": len(getattr(self, "_worker_threads", [])),
                "queues": {},
            }
        queues: dict[str, dict] = {}
        total_qsize = 0
        total_oldest = 0.0
        total_accepted = 0
        for name, shards in self._shards.items():
            qsize = sum(s.queue.qsize() for s in shards)
            maxsize = sum(s.queue.maxsize for s in shards)
            dropped = sum(s.dropped for s in shards)
            accepted = sum(s.accepted for s in shards)
            oldest = max((s.oldest_age() for s in shards), default=0.0)
            total_qsize += qsize
            total_oldest = max(total_oldest, oldest)
            total_accepted += accepted
            queues[name] = {
                "qsize": qsize,
                "maxsize": maxsize,
                "workers": len(shards),
                "dropped": dropped,
                "accepted": accepted,
                "drop_ratio": round(dropped / (dropped + accepted), 4) if (dropped + accepted) else 0.0,
                "oldest_age_s": round(oldest, 1),
            }
        total_dropped = sum(q["dropped"] for q in queues.values())
        total_handled = total_accepted + total_dropped
        return {
            "backend": "inprocess",
            "single_queue": False,
            "qsize": total_qsize,
            "maxsize": self._maxsize,
            "dropped": total_dropped,
            "drop_ratio": round(total_dropped / total_handled, 4) if total_handled else 0.0,
            "oldest_age_s": round(total_oldest, 1),
            "workers": self._workers,
            "queues": queues,
        }

    def _drop_warning_flush(self, trigger: str = "threshold", queue_name: str = "default") -> None:
        state = (
            self._queue_drop_state.get(queue_name, self._drop_state)
            if self._multi else self._drop_state
        )
        count = state.get("count") or 0
        if count <= 0:
            return
        now = _time.monotonic()
        if trigger != "shutdown" and now - (state.get("last_log") or 0.0) < _DROP_LOG_WINDOW_S:
            return
        if self._multi:
            qstats = self.stats()["queues"].get(queue_name, {})
            logger.warning(
                "入站队列[%s]已满，本窗口丢弃日志 %s 条（队列 %s/%s）",
                queue_name, count, qstats.get("qsize", 0), qstats.get("maxsize", 0),
            )
        else:
            logger.warning(
                "入站队列已满，本窗口丢弃日志 %s 条（队列 %s/%s）",
                count, self._queue.qsize(), self._queue.maxsize,
            )
        state["count"] = 0
        state["last_log"] = now

    def _drop_warning_record(self, queue_name: str = "default") -> None:
        if self._multi:
            state = self._queue_drop_state.setdefault(queue_name, {"count": 0, "last_log": 0.0})
        else:
            state = self._drop_state
            self._dropped_total += 1
        state["count"] = (state.get("count") or 0) + 1
        now = _time.monotonic()
        if now - (state.get("last_log") or 0.0) >= _DROP_LOG_WINDOW_S:
            self._drop_warning_flush(queue_name=queue_name)

    def flush_drop_warning(self, trigger: str = "threshold") -> None:
        """对外暴露的丢弃警告窗口输出（健康检查周期补报尾数）。"""
        if self._multi:
            for name in self._shards:
                self._drop_warning_flush(trigger, queue_name=name)
        else:
            self._drop_warning_flush(trigger)
