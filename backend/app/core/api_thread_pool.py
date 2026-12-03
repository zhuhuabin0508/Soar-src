"""可配置线程池：核心/最大线程、有界队列、提交与任务超时。

设计目标：
- ``core_threads``：常驻工作线程数；
- ``max_threads``：队列积压时最多扩容到的线程数；
- ``queue_capacity``：待执行任务上限，满队列时提交失败，形成背压；
- ``submit_timeout``：队列满时等待空位的最长时间；
- ``task_timeout``：调用方通过 ``result()`` 等待任务结果的最长时间。

注意：Python 线程无法被强制终止，``task_timeout`` 只控制调用方等待时间；
超时后任务可能仍在后台执行，调用方应避免继续提交相同任务造成重复。
"""
from __future__ import annotations

import os
import queue
import threading
import time
from concurrent.futures import Future
from dataclasses import dataclass
from typing import Any, Callable, TypeVar

T = TypeVar("T")


class PoolClosedError(RuntimeError):
    """线程池已关闭，不能再提交任务。"""


class PoolQueueFullError(RuntimeError):
    """任务队列已满，提交被拒绝。"""


@dataclass(frozen=True)
class ThreadPoolConfig:
    """线程池配置。"""

    name: str = "api-pool"
    core_threads: int = 4
    max_threads: int = 8
    queue_capacity: int = 200
    task_timeout: float = 60.0
    submit_timeout: float = 5.0
    idle_timeout: float = 30.0

    def __post_init__(self) -> None:
        if self.core_threads < 1:
            raise ValueError("core_threads 必须大于 0")
        if self.max_threads < self.core_threads:
            raise ValueError("max_threads 不能小于 core_threads")
        if self.queue_capacity < 1:
            raise ValueError("queue_capacity 必须大于 0")
        if self.task_timeout <= 0:
            raise ValueError("task_timeout 必须大于 0")
        if self.submit_timeout < 0:
            raise ValueError("submit_timeout 不能为负数")
        if self.idle_timeout <= 0:
            raise ValueError("idle_timeout 必须大于 0")

    @classmethod
    def from_env(
        cls,
        prefix: str,
        *,
        name: str | None = None,
        core_threads: int = 4,
        max_threads: int = 8,
        queue_capacity: int = 200,
        task_timeout: float = 60.0,
        submit_timeout: float = 5.0,
        idle_timeout: float = 30.0,
    ) -> "ThreadPoolConfig":
        """从 ``{prefix}_CORE_THREADS`` 等环境变量覆盖默认配置。"""

        def env_int(key: str, default: int) -> int:
            try:
                return int(os.getenv(f"{prefix}_{key}", str(default)))
            except (TypeError, ValueError):
                return default

        def env_float(key: str, default: float) -> float:
            try:
                return float(os.getenv(f"{prefix}_{key}", str(default)))
            except (TypeError, ValueError):
                return default

        core = env_int("CORE_THREADS", core_threads)
        max_t = env_int("MAX_THREADS", max_threads)
        if max_t < core:
            max_t = core
        return cls(
            name=name or prefix.lower(),
            core_threads=max(1, core),
            max_threads=max(1, max_t),
            queue_capacity=max(1, env_int("QUEUE_CAPACITY", queue_capacity)),
            task_timeout=max(0.1, env_float("TASK_TIMEOUT", task_timeout)),
            submit_timeout=max(0.0, env_float("SUBMIT_TIMEOUT", submit_timeout)),
            idle_timeout=max(0.1, env_float("IDLE_TIMEOUT", idle_timeout)),
        )


@dataclass
class ThreadPoolStats:
    """线程池运行统计。"""

    submitted: int = 0
    completed: int = 0
    failed: int = 0
    rejected: int = 0
    timed_out: int = 0
    active: int = 0
    queued: int = 0
    workers: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            "submitted": self.submitted,
            "completed": self.completed,
            "failed": self.failed,
            "rejected": self.rejected,
            "timed_out": self.timed_out,
            "active": self.active,
            "queued": self.queued,
            "workers": self.workers,
        }


@dataclass
class _WorkItem:
    future: Future
    fn: Callable[..., Any]
    args: tuple[Any, ...]
    kwargs: dict[str, Any]


class ManagedThreadPool:
    """带背压和超时策略的线程池。"""

    def __init__(self, config: ThreadPoolConfig):
        self.config = config
        self._queue: queue.Queue[_WorkItem] = queue.Queue(maxsize=config.queue_capacity)
        self._lock = threading.Lock()
        self._shutdown_event = threading.Event()
        self._workers: list[threading.Thread] = []
        self._closed = False
        self._active = 0
        self._pending = 0
        self._submitted = 0
        self._completed = 0
        self._failed = 0
        self._rejected = 0
        self._timed_out = 0
        self._worker_seq = 0

    def __enter__(self) -> "ManagedThreadPool":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.shutdown(wait=True)

    def submit(
        self,
        fn: Callable[..., T],
        /,
        *args: Any,
        **kwargs: Any,
    ) -> Future:
        """提交任务；队列满时在 ``submit_timeout`` 内等待，超时抛异常。"""
        with self._lock:
            if self._closed:
                raise PoolClosedError(f"线程池 {self.config.name} 已关闭")
            future: Future = Future()
            item = _WorkItem(future=future, fn=fn, args=args, kwargs=kwargs)
            try:
                self._queue.put(item, timeout=self.config.submit_timeout)
            except queue.Full:
                self._rejected += 1
                error = PoolQueueFullError(
                    f"线程池 {self.config.name} 队列已满 "
                    f"({self.config.queue_capacity})"
                )
                future.set_exception(error)
                raise error
            self._submitted += 1
            self._pending += 1
            self._ensure_workers_locked()
        return future

    def result(self, future: Future, *, timeout: float | None = None) -> Any:
        """等待任务结果；超时会记录统计并抛出 ``TimeoutError``。"""
        wait = self.config.task_timeout if timeout is None else timeout
        try:
            return future.result(timeout=wait)
        except TimeoutError:
            with self._lock:
                self._timed_out += 1
            raise

    def stats(self) -> ThreadPoolStats:
        with self._lock:
            return ThreadPoolStats(
                submitted=self._submitted,
                completed=self._completed,
                failed=self._failed,
                rejected=self._rejected,
                timed_out=self._timed_out,
                active=self._active,
                queued=self._queue.qsize(),
                workers=len(self._workers),
            )

    def shutdown(self, *, wait: bool = True, timeout: float | None = None) -> None:
        """关闭线程池；未开始的任务会被取消。"""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._shutdown_event.set()
            while True:
                try:
                    item = self._queue.get_nowait()
                except queue.Empty:
                    break
                else:
                    item.future.cancel()
                    self._pending = max(0, self._pending - 1)
                    self._queue.task_done()
            workers = list(self._workers)

        if not wait:
            return
        deadline = None if timeout is None else time.monotonic() + timeout
        for worker in workers:
            remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
            worker.join(timeout=remaining)

    def _ensure_workers_locked(self) -> None:
        if self._closed:
            return
        target = max(
            self.config.core_threads,
            min(self.config.max_threads, self._pending),
        )
        while len(self._workers) < target:
            self._spawn_worker_locked(core=len(self._workers) < self.config.core_threads)

    def _spawn_worker_locked(self, *, core: bool) -> None:
        self._worker_seq += 1
        worker = threading.Thread(
            target=self._worker,
            args=(core,),
            name=f"{self.config.name}-{self._worker_seq}",
            daemon=True,
        )
        self._workers.append(worker)
        worker.start()

    def _worker(self, core: bool) -> None:
        last_work = time.monotonic()
        while True:
            try:
                item = self._queue.get(timeout=min(0.5, self.config.idle_timeout))
            except queue.Empty:
                if self._shutdown_event.is_set() and self._queue.empty():
                    self._remove_worker()
                    return
                if (
                    not core
                    and len(self._workers) > self.config.core_threads
                    and time.monotonic() - last_work >= self.config.idle_timeout
                ):
                    self._remove_worker()
                    return
                continue

            last_work = time.monotonic()
            with self._lock:
                self._active += 1
            try:
                if item.future.set_running_or_notify_cancel():
                    try:
                        value = item.fn(*item.args, **item.kwargs)
                    except BaseException as exc:  # noqa: BLE001
                        with self._lock:
                            self._failed += 1
                        item.future.set_exception(exc)
                    else:
                        item.future.set_result(value)
            finally:
                with self._lock:
                    self._active -= 1
                    self._pending = max(0, self._pending - 1)
                    self._completed += 1
                self._queue.task_done()
                with self._lock:
                    self._ensure_workers_locked()

    def _remove_worker(self) -> None:
        with self._lock:
            current = threading.current_thread()
            if current in self._workers:
                self._workers.remove(current)
