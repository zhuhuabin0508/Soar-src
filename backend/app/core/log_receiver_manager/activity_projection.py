"""L3 Event v1：把厂商字段投影为 actor / action / resource / outcome。

约定：
- 只补空字段，不覆盖解析/富化/策略已经显式写入的值；
- 投影结果写入 AlertEvent 的 Event v1 列，原始字段仍保留在 extensions/raw。
"""
import json
from typing import Any

_ACTOR_KINDS = {"human", "service_account", "workload", "api_token", "oauth_app", "ai_agent", "unknown"}


def _first(norm, keys: tuple[str, ...]) -> Any:
    for key in keys:
        value = norm.get_field(key)
        if value is not None and str(value).strip():
            return value
    return None


def _extensions(norm) -> dict:
    raw = norm.get_field("extensions")
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            value = json.loads(raw)
            return value if isinstance(value, dict) else {}
        except (ValueError, TypeError):
            return {}
    return {}


def _set_if_empty(norm, key: str, value: Any) -> None:
    if value is None or not str(value).strip():
        return
    current = norm.get_field(key)
    if current is None or not str(current).strip():
        norm.set_field(key, value)


def apply_activity_projection(norm) -> None:
    """为 NormalizedEvent 补齐 Event v1 活动投影。"""
    ext = _extensions(norm)
    _set_if_empty(norm, "event_schema_version", "1.0")

    actor_id = _first(norm, ("actor_id", "account_id", "user_name", "agent_id"))
    actor_name = _first(norm, ("actor_name", "account_name", "user_name")) or actor_id
    actor_kind = _first(norm, ("actor_kind",)) or ext.get("actor_kind")
    if not actor_kind:
        subject_type = str(_first(norm, ("subject_type",)) or "").lower()
        if subject_type in _ACTOR_KINDS:
            actor_kind = subject_type
        elif _first(norm, ("user_name", "account_name")):
            actor_kind = "human"
        elif _first(norm, ("agent_id",)):
            actor_kind = "workload"
        else:
            actor_kind = "unknown"
    _set_if_empty(norm, "actor_id", actor_id)
    _set_if_empty(norm, "actor_name", actor_name)
    _set_if_empty(norm, "actor_kind", actor_kind)

    _set_if_empty(norm, "action", _first(norm, ("action", "threat_type", "alert_name")) or "detected")

    resource_type = _first(norm, ("resource_type",))
    if not resource_type:
        if _first(norm, ("host_ip", "asset_id")):
            resource_type = "host"
        elif _first(norm, ("dst_ip",)):
            resource_type = "endpoint"
        else:
            resource_type = "unknown"
    resource_id = _first(norm, ("resource_id", "asset_id", "host_ip", "dst_ip"))
    resource_name = _first(norm, ("resource_name", "asset_name", "host_name")) or resource_id
    _set_if_empty(norm, "resource_type", resource_type)
    _set_if_empty(norm, "resource_id", resource_id)
    _set_if_empty(norm, "resource_name", resource_name)

    _set_if_empty(norm, "outcome", _first(norm, ("outcome", "attack_state_name")) or "detected")
