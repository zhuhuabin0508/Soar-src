"""R2 EventPolicy 阶段：归一化后、落库前执行轻量事件策略。

动作：
- drop/suppress：移除事件，不产生告警/事件；
- tag：追加 risk_tag；
- priority：调整 risk_level/risk_level_name。

命中记录写 event_policy_decisions，供 explain/审计。
"""
import json
import logging
import threading
import time

from ..registry import stage_registry
from .alert_rule_stage import RISK_LEVEL_NAMES, _eval_rule_conditions
from .base_stage import BaseStage, PipelineData

logger = logging.getLogger(__name__)

_CACHE_TTL = 15.0
_cache: list[dict] = []
_cache_ts: float = 0.0
_cache_lock = threading.Lock()
_ACTIONS = {"drop", "suppress", "tag", "priority"}


def invalidate_event_policies_cache() -> None:
    """策略 API 写入后调用，下一事件立即重新加载。"""
    global _cache, _cache_ts
    with _cache_lock:
        _cache = []
        _cache_ts = 0.0


def _parse_json(raw, default):
    try:
        value = json.loads(raw) if raw else default
        return value
    except (ValueError, TypeError):
        return default


def _policy_to_dict(row) -> dict:
    return {
        "id": row.id,
        "name": row.name or "",
        "priority": row.priority if row.priority is not None else 100,
        "scope": (row.scope or "global").lower(),
        "scope_value": row.scope_value or "",
        "conditions": _parse_json(row.conditions, []),
        "action": (row.action or "tag").lower(),
        "action_config": _parse_json(row.action_config, {}),
        "reason": row.reason or "",
    }


def load_enabled_policies() -> list[dict]:
    """加载启用中的策略（15 秒缓存，按 priority ASC, id ASC）。"""
    global _cache, _cache_ts
    with _cache_lock:
        # 用加载时间戳判断有效性：无启用策略时（_cache 为空）也要命中缓存，
        # 否则每条事件都会查一次 DB
        if _cache_ts > 0 and time.monotonic() - _cache_ts < _CACHE_TTL:
            return _cache
    from app.database import SessionLocal
    from app.models.event_policy import EventPolicy

    db = SessionLocal()
    try:
        rows = (
            db.query(EventPolicy)
            .filter(EventPolicy.enabled == 1)
            .order_by(EventPolicy.priority.asc(), EventPolicy.id.asc())
            .all()
        )
        policies = [_policy_to_dict(row) for row in rows]
    finally:
        db.close()
    with _cache_lock:
        _cache = policies
        _cache_ts = time.monotonic()
    return policies


def _scope_match(norm, policy: dict) -> bool:
    scope = str(policy.get("scope") or "global").lower()
    if scope == "global":
        return True
    value = str(policy.get("scope_value") or "")
    if not value:
        return False
    # source 与 device_type 在当前事件模型中都落在 device_type
    actual = str(norm.get_field("device_type") or "")
    return actual == value


def match_event_policy(norm, policies: list[dict]) -> dict | None:
    """按优先级返回首条命中的策略（未命中返回 None）。"""
    for policy in policies:
        if policy.get("action") not in _ACTIONS:
            continue
        if not _scope_match(norm, policy):
            continue
        conditions = policy.get("conditions")
        if not conditions or (isinstance(conditions, dict) and not conditions.get("items")):
            return policy
        matched, _ = _eval_rule_conditions(norm, {
            "conditions": conditions,
            "match": "all",
        })
        if matched:
            return policy
    return None


def _merge_tags(norm, tags: list) -> None:
    if not tags:
        return
    raw = norm.get_field("risk_tag")
    existing: list = []
    if isinstance(raw, list):
        existing = [str(t) for t in raw]
    elif isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                existing = [str(t) for t in parsed]
        except (ValueError, TypeError):
            existing = []
    merged = existing + [str(t) for t in tags if str(t) not in existing]
    norm.set_field("risk_tag", json.dumps(merged, ensure_ascii=False))


def apply_event_policy(norm, policy: dict) -> str:
    """应用策略；返回 'drop' 表示移除事件，'apply' 表示保留。"""
    action = str(policy.get("action") or "").lower()
    config = policy.get("action_config") or {}
    if action in ("drop", "suppress"):
        return "drop"
    if action == "tag":
        _merge_tags(norm, config.get("tags") or [])
    elif action == "priority":
        try:
            level = int(config.get("risk_level"))
        except (TypeError, ValueError):
            return "apply"
        norm.set_field("risk_level", level)
        norm.set_field("risk_level_name", RISK_LEVEL_NAMES.get(level, ""))
    return "apply"


@stage_registry.register
class EventPolicyStage(BaseStage):
    """事件策略执行步骤（位于 translator 与 alert_rule 之间）。"""

    name = "event_policy"

    def process(self, data: PipelineData, sink, db) -> None:
        if not data.results:
            return
        policies = load_enabled_policies()
        if not policies:
            return
        from app.models.event_policy import EventPolicyDecision

        kept_results, kept_normalized = [], []
        dropped = 0
        for result, norm in zip(data.results, data.normalized):
            policy = match_event_policy(norm, policies)
            if policy is None:
                kept_results.append(result)
                kept_normalized.append(norm)
                continue
            outcome = apply_event_policy(norm, policy)
            db.add(EventPolicyDecision(
                policy_id=policy.get("id"),
                policy_name=policy.get("name") or "",
                event_uuid=str(norm.get_field("uuid") or "")[:128],
                xdr_alert_id=str(norm.get_field("xdr_alert_id") or "")[:128],
                action=policy.get("action") or "",
                reason=policy.get("reason") or "",
                source=str(norm.get_field("device_type") or data.event.source_type or "")[:64],
            ))
            if outcome == "drop":
                dropped += 1
                continue
            kept_results.append(result)
            kept_normalized.append(norm)
        data.results = kept_results
        data.normalized = kept_normalized
        if dropped:
            logger.info(
                "EventPolicy 阶段：策略 %s 条，保留 %s 条，丢弃/抑制 %s 条（receiver=%s）",
                len(policies), len(kept_results), dropped, data.event.receiver_id,
            )
        else:
            logger.debug(
                "EventPolicy 阶段：策略 %s 条，未命中（receiver=%s）",
                len(policies), data.event.receiver_id,
            )
