"""R5 归一化回放门禁单测。"""
import json
import os
import sys

sys.path.insert(0, "/app" if os.path.isdir("/app") else os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core.normalization_gate import CORE_FIELDS, coverage_of, replay_samples

STRATEGY = {
    "id": 1,
    "strategy_name": "demo",
    "device_type": "demo_xdr",
    "version": "1.0",
    "config": {
        "device_type": "demo_xdr",
        "rules": [{
            "rule_id": "r1",
            "log_type": "alarm",
            "match": {"type": "all", "conditions": [
                {"field": "type", "op": "eq", "value": "alarm"},
            ]},
            "extract": {
                "type": "fields",
                "fields": [
                    {"source": "id", "target": "uuid"},
                    {"source": "name", "target": "alert_name"},
                    {"source": "level", "target": "risk_level"},
                    {"source": "time", "target": "occur_timestamp"},
                ],
            },
        }],
    },
}

RAW = json.dumps({
    "id": "xdr-1",
    "name": "暴力破解",
    "level": 1,
    "time": "2026-11-25 10:00:00",
    "src": "1.2.3.4",
    "type": "alarm",
})


def test_coverage_of_core_fields():
    fields = {name: "x" for name in CORE_FIELDS}
    assert coverage_of(fields) == (1.0, [])
    assert coverage_of({}) == (0.0, list(CORE_FIELDS))
    missing = CORE_FIELDS[0]
    fields.pop(missing)
    coverage, absent = coverage_of(fields)
    assert coverage == round((len(CORE_FIELDS) - 1) / len(CORE_FIELDS), 4)
    assert absent == [missing]


def test_replay_passes_with_full_sample():
    verdict = replay_samples(STRATEGY, [{"id": 1, "name": "s1", "raw": RAW, "expected_fields": "[]"}])
    assert verdict["sample_count"] == 1
    assert verdict["failed_count"] == 0
    assert verdict["coverage"] == 1.0
    assert verdict["passed"] is True
    assert verdict["details"][0]["rule_id"] == "r1"
    assert len(verdict["details"][0]["sample_hash"]) == 64


def test_replay_fails_on_invalid_sample():
    bad = json.dumps({"id": "x", "name": "y", "type": "other"})
    verdict = replay_samples(STRATEGY, [{"id": 2, "name": "bad", "raw": bad, "expected_fields": "[]"}])
    assert verdict["failed_count"] == 1
    assert verdict["passed"] is False
    assert "解析失败" in verdict["reason"]


def test_replay_fails_on_missing_expected_field():
    verdict = replay_samples(STRATEGY, [{
        "id": 3, "name": "s3", "raw": RAW,
        "expected_fields": json.dumps(["src_ip"]),
    }])
    assert verdict["failed_count"] == 0
    assert verdict["passed"] is False
    assert "期望字段" in verdict["reason"]


def test_replay_skips_without_samples():
    verdict = replay_samples(STRATEGY, [])
    assert verdict["skipped"] is True
    assert verdict["passed"] is False
    assert verdict["coverage"] == 0.0
