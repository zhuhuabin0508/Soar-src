"""可配置线程池：并发上限、队列背压、异常与超时测试。"""
import os
import sys
import threading
import time

sys.path.insert(0, "/app" if os.path.isdir("/app") else os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

from app.core.api_thread_pool import (  # noqa: E402
    ManagedThreadPool,
    PoolClosedError,
    PoolQueueFullError,
    ThreadPoolConfig,
)


def test_config_validation():
    with pytest.raises(ValueError):
        ThreadPoolConfig(core_threads=0)
    with pytest.raises(ValueError):
        ThreadPoolConfig(core_threads=3, max_threads=2)


def test_config_from_env(monkeypatch):
    monkeypatch.setenv("TEST_POOL_CORE_THREADS", "2")
    monkeypatch.setenv("TEST_POOL_MAX_THREADS", "1")
    monkeypatch.setenv("TEST_POOL_QUEUE_CAPACITY", "7")
    cfg = ThreadPoolConfig.from_env(
        "TEST_POOL", core_threads=4, max_threads=8, queue_capacity=100,
    )
    assert cfg.core_threads == 2
    assert cfg.max_threads == 2
    assert cfg.queue_capacity == 7


def test_pool_runs_tasks_concurrently_up_to_max():
    cfg = ThreadPoolConfig(
        name="concurrency-test",
        core_threads=1,
        max_threads=3,
        queue_capacity=10,
        task_timeout=2,
        submit_timeout=1,
        idle_timeout=0.2,
    )
    barrier = threading.Barrier(3)

    def work(index):
        barrier.wait(timeout=2)
        return index

    with ManagedThreadPool(cfg) as pool:
        futures = [pool.submit(work, i) for i in range(3)]
        results = [pool.result(future, timeout=2) for future in futures]
    assert results == [0, 1, 2]
    assert pool.stats().submitted == 3
    assert pool.stats().completed == 3


def test_pool_rejects_when_queue_full():
    cfg = ThreadPoolConfig(
        name="queue-test",
        core_threads=1,
        max_threads=1,
        queue_capacity=1,
        task_timeout=2,
        submit_timeout=0.05,
        idle_timeout=0.2,
    )
    started = threading.Event()
    release = threading.Event()

    def blocking():
        started.set()
        release.wait(timeout=2)
        return "first"

    with ManagedThreadPool(cfg) as pool:
        first = pool.submit(blocking)
        assert started.wait(timeout=1)
        second = pool.submit(lambda: "second")
        with pytest.raises(PoolQueueFullError):
            pool.submit(lambda: "third")
        release.set()
        assert pool.result(first, timeout=1) == "first"
        assert pool.result(second, timeout=1) == "second"
        assert pool.stats().rejected == 1


def test_pool_exception_and_timeout():
    cfg = ThreadPoolConfig(
        name="exception-test",
        core_threads=1,
        max_threads=1,
        queue_capacity=2,
        task_timeout=1,
        submit_timeout=0.5,
        idle_timeout=0.2,
    )

    def boom():
        raise ValueError("boom")

    def slow():
        time.sleep(0.2)
        return "slow"

    with ManagedThreadPool(cfg) as pool:
        failed = pool.submit(boom)
        with pytest.raises(ValueError):
            pool.result(failed)
        assert pool.stats().failed == 1

        slow_future = pool.submit(slow)
        with pytest.raises(TimeoutError):
            pool.result(slow_future, timeout=0.01)
        assert pool.stats().timed_out == 1
        assert pool.result(slow_future, timeout=1) == "slow"


def test_pool_shutdown_rejects_new_tasks():
    pool = ManagedThreadPool(ThreadPoolConfig(core_threads=1, max_threads=1))
    pool.shutdown(wait=True, timeout=1)
    with pytest.raises(PoolClosedError):
        pool.submit(lambda: None)
