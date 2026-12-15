"""L1 采集总线多队列与背压指标单测。"""
import os
import sys
from datetime import datetime

sys.path.insert(0, "/app" if os.path.isdir("/app") else os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core.log_receiver_manager.bus.inprocess_bus import InProcessBus, classify_queue
from app.core.log_receiver_manager.events import RawEvent


def _mk(transport="udp", source_ip="1.2.3.4", raw="x", meta=None, receiver_id=1):
    return RawEvent(
        receiver_id=receiver_id, device_id=None, source_type=transport,
        source_ip=source_ip, transport=transport, received_at=datetime.now(),
        raw=raw, meta=meta or {},
    )


def test_classify_queue():
    assert classify_queue(_mk("udp")) == "syslog_high"
    assert classify_queue(_mk("syslog")) == "syslog_high"
    assert classify_queue(_mk("rest_api")) == "api_control"
    assert classify_queue(_mk("kafka")) == "pull_batch"
    assert classify_queue(_mk("file")) == "pull_batch"
    assert classify_queue(_mk("udp", meta={"queue": "audit"})) == "audit"


def test_multi_queue_routes_and_stats():
    bus = InProcessBus(multi_queue=True)
    assert bus.publish(_mk("udp", raw="a"), persist=False)
    assert bus.publish(_mk("rest_api", raw="b"), persist=False)
    assert bus.publish(_mk("kafka", raw="c"), persist=False)
    stats = bus.stats()
    assert stats["single_queue"] is False
    assert stats["qsize"] == 3
    assert stats["queues"]["syslog_high"]["qsize"] == 1
    assert stats["queues"]["api_control"]["qsize"] == 1
    assert stats["queues"]["pull_batch"]["qsize"] == 1
    assert stats["queues"]["audit"]["qsize"] == 0
    # 聚合字段保持旧接口可用
    assert {"qsize", "maxsize", "dropped", "workers"} <= set(stats)


def test_multi_queue_drop_metrics(monkeypatch):
    monkeypatch.setenv("LOG_BUS_QUEUES", "syslog_high:1:2")
    bus = InProcessBus(multi_queue=True)
    assert bus.publish(_mk(raw="a"), persist=False)
    assert bus.publish(_mk(raw="b"), persist=False)
    assert bus.publish(_mk(raw="c"), persist=False) is False
    stats = bus.stats()
    q = stats["queues"]["syslog_high"]
    assert q["qsize"] == 2
    assert q["dropped"] == 1
    assert q["drop_ratio"] == round(1 / 3, 4)
    assert stats["dropped"] == 1
    assert q["oldest_age_s"] >= 0


def test_same_source_same_shard():
    bus = InProcessBus(multi_queue=True)
    shard_a = bus._shards["syslog_high"][bus._shard_index(_mk(source_ip="9.9.9.9"), 4)]
    assert bus.publish(_mk(source_ip="9.9.9.9", raw="a"), persist=False)
    assert bus.publish(_mk(source_ip="9.9.9.9", raw="b"), persist=False)
    assert shard_a.queue.qsize() == 2


def test_single_queue_fallback(monkeypatch):
    monkeypatch.setenv("LOG_BUS_SINGLE_QUEUE", "1")
    from app.core.log_receiver_manager.bus import reset_bus, get_bus

    reset_bus()
    bus = get_bus()
    assert isinstance(bus, InProcessBus)
    assert bus.stats()["single_queue"] is True
    assert bus.publish(_mk(raw="a"), persist=False)
    assert bus.consume() is not None
    bus.task_done()
    reset_bus()
