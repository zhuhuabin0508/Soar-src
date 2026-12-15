"""R2 EventPolicy 纯逻辑单测。"""
import os
import sys

sys.path.insert(0, "/app" if os.path.isdir("/app") else os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core.log_receiver_manager.events import NormalizedEvent
from app.core.log_receiver_manager.pipeline.event_policy_stage import (
    apply_event_policy,
    match_event_policy,
)


class _FakeResult:
    def __init__(self, fields):
        self.fields = fields
        self.status = "success"
        self.strategy_id = 1
        self.strategy_name = "test"
        self.rule_id = "R1"
        self.log_type = "alarm"
        self.parse_ms = 1


def _norm(**kw):
    fields = {"uuid": "e-1", "device_type": "sangfor_xdr", "risk_level": 3}
    fields.update(kw)
    return NormalizedEvent.from_parse_result(_FakeResult(fields))


def _policy(**kw):
    base = {
        "id": 1,
        "name": "policy",
        "priority": 100,
        "scope": "global",
        "scope_value": "",
        "conditions": [],
        "action": "tag",
        "action_config": {"tags": ["测试"]},
        "reason": "test",
    }
    base.update(kw)
    return base


def test_global_tag_policy():
    norm = _norm()
    policy = match_event_policy(norm, [_policy()])
    assert policy is not None
    assert apply_event_policy(norm, policy) == "apply"
    assert "测试" in str(norm.get_field("risk_tag"))


def test_device_type_scope_mismatch():
    norm = _norm(device_type="other")
    policy = match_event_policy(norm, [_policy(scope="device_type", scope_value="sangfor_xdr")])
    assert policy is None


def test_priority_action():
    norm = _norm(risk_level=3)
    policy = _policy(action="priority", action_config={"risk_level": 1})
    assert apply_event_policy(norm, policy) == "apply"
    assert norm.get_field("risk_level") == 1
    assert norm.get_field("risk_level_name") == "高危"


def test_drop_action():
    norm = _norm()
    policy = _policy(action="drop", action_config={}, reason="noise")
    assert apply_event_policy(norm, policy) == "drop"


def test_first_priority_wins():
    norm = _norm()
    p1 = _policy(id=1, name="low", priority=200, action_config={"tags": ["low"]})
    p2 = _policy(id=2, name="high", priority=10, action_config={"tags": ["high"]})
    matched = match_event_policy(norm, [p2, p1])
    assert matched["name"] == "high"


def test_condition_match():
    norm = _norm(src_ip="1.1.1.1")
    policy = _policy(conditions=[{"field": "src_ip", "op": "eq", "value": "1.1.1.1"}])
    assert match_event_policy(norm, [policy]) is not None
    policy2 = _policy(conditions=[{"field": "src_ip", "op": "eq", "value": "2.2.2.2"}])
    assert match_event_policy(norm, [policy2]) is None


def test_empty_visual_group_matches_all():
    norm = _norm()
    policy = _policy(conditions={"logic": "all", "items": []})
    assert match_event_policy(norm, [policy]) is not None


def test_nested_visual_group_matches():
    norm = _norm(src_ip="10.1.2.3", risk_level=1)
    policy = _policy(conditions={"logic": "all", "items": [
        {"field": "device_type", "op": "eq", "value": "sangfor_xdr"},
        {"type": "group", "logic": "any", "items": [
            {"field": "risk_level", "op": "lte", "value": "1"},
            {"field": "src_ip", "op": "in_cidr", "value": ["192.168.0.0/16"]},
        ]},
    ]})
    assert match_event_policy(norm, [policy]) is not None
