"""A2 事件身份与去重指纹单测。"""
import os
import sys

sys.path.insert(0, "/app" if os.path.isdir("/app") else os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from datetime import datetime

from app.core.event_identity import (
    compute_dedup_fingerprint,
    event_time_bucket,
    extract_xdr_alert_id,
    prepare_event_fields,
)


def _fields(**kw):
    base = {
        "uuid": "u-1",
        "alert_name": "暴力破解",
        "alert_rule_id": 10,
        "device_type": "sangfor_xdr",
        "src_ip": "1.1.1.1",
        "dst_ip": "2.2.2.2",
        "host_ip": "2.2.2.2",
        "user_name": "alice",
        "occur_timestamp": datetime(2026, 11, 25, 10, 3, 12),
    }
    base.update(kw)
    return base


def test_same_content_different_uuid_same_fingerprint():
    a = _fields(uuid="u-1")
    b = _fields(uuid="u-2")
    assert compute_dedup_fingerprint(a) == compute_dedup_fingerprint(b)


def test_changed_content_different_fingerprint():
    a = _fields(src_ip="1.1.1.1")
    b = _fields(src_ip="3.3.3.3")
    assert compute_dedup_fingerprint(a) != compute_dedup_fingerprint(b)


def test_time_bucket_floor():
    fields = _fields(occur_timestamp=datetime(2026, 11, 25, 10, 7, 59))
    assert event_time_bucket(fields) == "2026-11-25 10:05:00"


def test_extract_xdr_alert_id_from_extensions():
    fields = _fields(extensions='{"xdr_alert_id": "XDR-123"}')
    assert extract_xdr_alert_id(fields) == "XDR-123"


def test_prepare_event_fields_sets_identity_and_version():
    fields = prepare_event_fields(_fields(uuid="u-9", extensions='{"alert_id": "A-9"}'))
    assert fields["xdr_alert_id"] == "A-9"  # extensions 的 XDR ID 优先于 uuid 兜底
    assert len(fields["dedup_fingerprint"]) == 64
    assert fields["event_version"] == 1


def test_same_xdr_id_changed_content_fingerprint_changes():
    a = prepare_event_fields(_fields(uuid="XDR-1", src_ip="1.1.1.1"))
    b = prepare_event_fields(_fields(uuid="XDR-1", src_ip="3.3.3.3"))
    assert a["xdr_alert_id"] == b["xdr_alert_id"] == "XDR-1"
    assert a["dedup_fingerprint"] != b["dedup_fingerprint"]


def test_prepare_upload_time_fallback_from_timestamp():
    ts = datetime(2024, 1, 22, 10, 45, 22)
    fields = prepare_event_fields(_fields(upload_timestamp=ts, upload_time=None))
    assert fields["upload_time"] == ts
    assert fields["upload_time_raw"] == "2024-01-22 10:45:22"
    # 已有 upload_time 时不被覆盖
    explicit = datetime(2024, 1, 23, 0, 0, 0)
    fields2 = prepare_event_fields(_fields(upload_timestamp=ts, upload_time=explicit))
    assert fields2["upload_time"] == explicit
