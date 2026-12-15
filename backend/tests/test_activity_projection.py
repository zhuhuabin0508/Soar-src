"""L3 Activity Projection 单测。"""
import os
import sys

sys.path.insert(0, "/app" if os.path.isdir("/app") else os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core.log_receiver_manager.activity_projection import apply_activity_projection
from app.core.log_receiver_manager.events import NormalizedEvent


class _FakeResult:
    def __init__(self, fields):
        self.fields = fields
        self.status = "success"
        self.strategy_id = 1
        self.strategy_name = "test"
        self.rule_id = "R1"
        self.log_type = "alarm"
        self.parse_ms = 1


def _norm(**fields):
    return NormalizedEvent.from_parse_result(_FakeResult(fields))


def test_projection_from_common_fields():
    norm = _norm(
        uuid="e-1",
        user_name="alice",
        threat_type="暴力破解",
        host_ip="10.0.0.8",
        asset_id="asset-1",
        attack_state_name="已失陷",
    )
    apply_activity_projection(norm)
    assert norm.get_field("event_schema_version") == "1.0"
    assert norm.get_field("actor_id") == "alice"
    assert norm.get_field("actor_kind") == "human"
    assert norm.get_field("action") == "暴力破解"
    assert norm.get_field("resource_type") == "host"
    assert norm.get_field("resource_id") == "asset-1"
    assert norm.get_field("outcome") == "已失陷"
    fields = norm.to_alert_fields()
    assert fields["event_schema_version"] == "1.0"
    assert fields["actor_name"] == "alice"
    assert fields["action"] == "暴力破解"
    assert fields["resource_type"] == "host"
    assert fields["outcome"] == "已失陷"


def test_projection_does_not_override_explicit_values():
    norm = _norm(
        uuid="e-2",
        user_name="alice",
        actor_kind="service_account",
        action="登录",
        resource_type="database",
        resource_name="prod-db",
        outcome="blocked",
    )
    apply_activity_projection(norm)
    assert norm.get_field("actor_kind") == "service_account"
    assert norm.get_field("action") == "登录"
    assert norm.get_field("resource_type") == "database"
    assert norm.get_field("resource_name") == "prod-db"
    assert norm.get_field("outcome") == "blocked"


def test_projection_from_extensions_actor_kind():
    norm = _norm(uuid="e-3", extensions='{"actor_kind": "api_token"}')
    apply_activity_projection(norm)
    assert norm.get_field("actor_kind") == "api_token"
