# -*- coding: utf-8 -*-
"""告警运营规则引擎（XDR「运营规则」告警部分：GPT 研判结论微调 / 告警白名单）。

- 规则条件基于标准告警模型字段（AlertEvent 列），结构与告警规则同构；
- 安全GPT分析前先匹配运营规则：命中即短路，不再调用大模型；
  - whitelist：新告警自动置为「已加白」并写处置日志；
  - gpt_tune：研判结论按规则设定值输出；
- 命中数按告警发生时间统计近 30 / 90 天，结果缓存在规则行上。
"""
from __future__ import annotations

import ipaddress
import json
import logging
import re
from datetime import datetime, timedelta
from typing import Any, Iterable

logger = logging.getLogger(__name__)

KIND_GPT_TUNE = "gpt_tune"
KIND_WHITELIST = "whitelist"
KINDS = (KIND_GPT_TUNE, KIND_WHITELIST)

VERDICTS = {
    "attack_success": "真实攻击成功",
    "attack_failed": "真实攻击未成功",
    "insufficient": "数据不足",
}

VALID_OPS = {
    "eq", "ne", "in", "not_in", "gte", "lte", "gt", "lt",
    "regex", "contains", "exists", "empty", "in_cidr",
}
NO_VALUE_OPS = ("exists", "empty")
MAX_GROUP_DEPTH = 2
MAX_REGEX_LEN = 500
# 正则编译失败时 re.compile 可能抛出的异常：语法错误 / 嵌套过深 / 重复次数过大
_REGEX_ERRORS = (re.error, RecursionError, OverflowError)

# 以 JSON 数组字符串落库的字段：匹配前反序列化
_JSON_LIST_FIELDS = ("src_ip", "dst_ip", "host_ip", "risk_tag", "attck_technique")


def _now() -> datetime:
    from app.core.timezone import beijing_now

    return beijing_now()


# ===== 条件校验 =====
def _validate_regex(field: str, value: Any) -> None:
    """正则条件保存前试编译（匹配时同样按 str(value) 查找）；非法正则抛 ValueError。"""
    pattern = str(value)
    if len(pattern) > MAX_REGEX_LEN:
        raise ValueError(f"条件「{field}」的正则表达式长度不能超过 {MAX_REGEX_LEN} 个字符")
    try:
        re.compile(pattern)
    except _REGEX_ERRORS as exc:
        raise ValueError(f"条件「{field}」的正则表达式不合法：{exc}")


def _validate_tree(node: Any, fields: set[str], depth: int = 0) -> dict:
    if isinstance(node, dict) and node.get("type") == "group":
        if depth >= MAX_GROUP_DEPTH:
            raise ValueError("条件组最多嵌套两层")
        if node.get("logic") not in ("all", "any"):
            raise ValueError("条件组关系仅支持全部满足 / 任一满足")
        items = node.get("items")
        if not isinstance(items, list) or not items:
            raise ValueError("条件组内至少需要一个条件")
        return {"type": "group", "logic": node["logic"], "items": [_validate_tree(it, fields, depth + 1) for it in items]}
    if not isinstance(node, dict) or not node.get("field"):
        raise ValueError("存在未选择字段的规则条件")
    field = str(node["field"])
    if field not in fields:
        raise ValueError(f"条件字段 {field} 不在标准告警模型中")
    op = node.get("op") or "eq"
    if op not in VALID_OPS:
        raise ValueError(f"不支持的操作符：{op}")
    value = None if op in NO_VALUE_OPS else node.get("value")
    # 空列表 / 元组 / 集合 / 字典，或其中只有空白项，同样视为缺少比较值：
    # 空的「不属于集合」对任何非空取值都成立
    if op not in NO_VALUE_OPS and (
        value in (None, "")
        or (isinstance(value, (list, tuple, set, dict)) and not any(str(v).strip() for v in value))
    ):
        raise ValueError(f"条件「{field}」缺少比较值")
    if op == "regex":
        _validate_regex(field, value)
    return {"field": field, "op": op, "value": value}


def normalize_conditions(raw: Any, fields: set[str]) -> dict:
    """入参条件 → {logic, items}（非法抛 ValueError；空条件拒绝，避免规则放行全部告警）。"""
    if isinstance(raw, list):
        raw = {"logic": "all", "items": raw}
    if not isinstance(raw, dict) or not isinstance(raw.get("items"), list) or not raw["items"]:
        raise ValueError("规则条件不能为空")
    logic = raw.get("logic") or "all"
    if logic not in ("all", "any"):
        raise ValueError("条件关系仅支持全部满足 / 任一满足")
    return {"logic": logic, "items": [_validate_tree(it, fields) for it in raw["items"]]}


def validate_host_ips(values: Iterable[str]) -> list[str]:
    """生效主机列表校验：每项必须是合法 IP 或 CIDR。"""
    out: list[str] = []
    for item in values:
        text = str(item).strip()
        if not text:
            continue
        try:
            ipaddress.ip_network(text, strict=False)
        except ValueError:
            raise ValueError(f"生效主机「{text}」不是合法的 IP 或网段")
        if text not in out:
            out.append(text)
    return out


# ===== 规则序列化 =====
def _load_json(raw: Any, default: Any) -> Any:
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw) if raw else default
    except (TypeError, ValueError):
        return default


def rule_to_dict(row) -> dict:
    """ORM 行 → 引擎用 dict（脱离会话）。"""
    return {
        "id": row.id,
        "kind": row.kind,
        "name": row.name or "",
        "enabled": bool(row.enabled),
        "priority": row.priority if row.priority is not None else 100,
        "conditions": _load_json(row.conditions, {"logic": "all", "items": []}),
        "scope": row.scope or "all",
        "host_ips": _load_json(row.host_ips, []),
        "verdict": row.verdict or "",
        "duration_days": int(row.duration_days or 0),
        "expires_at": row.expires_at,
        "trigger_types": _load_json(row.trigger_types, []),
        "remark": row.remark or "",
    }


def load_rules(db, kind: str | None = None, enabled_only: bool = True) -> list[dict]:
    """按 (priority ASC, id ASC) 返回规则 dict 列表。"""
    from app.models.alert_ops_rule import AlertOpsRule

    q = db.query(AlertOpsRule)
    if kind:
        q = q.filter(AlertOpsRule.kind == kind)
    if enabled_only:
        q = q.filter(AlertOpsRule.enabled == 1)
    rules = [rule_to_dict(r) for r in q.order_by(AlertOpsRule.priority.asc(), AlertOpsRule.id.asc()).all()]
    if enabled_only:
        now = _now()
        rules = [r for r in rules if not _is_expired(r, now)]
    return rules


def _is_expired(rule: dict, now: datetime | None = None) -> bool:
    exp = rule.get("expires_at")
    return bool(exp and exp <= (now or _now()))


# ===== 匹配 =====
# 已记录过日志的非法正则取值：同一表达式只记一次（重算命中数会逐条告警匹配，避免刷屏）
_BAD_REGEX_LOGGED: set[str] = set()


def _leaf_match(actual: Any, op: str, expected: Any) -> bool:
    from app.core.log_receiver_manager.pipeline.filter_stage import _match_op

    values = actual if isinstance(actual, list) else [actual]
    values = [v for v in values if v is not None and v != ""]
    negate = op in ("ne", "not_in")
    if op == "exists":
        return bool(values)
    if op == "empty":
        return not values
    if not values:
        return False
    if op in ("eq", "ne"):
        hit = any(str(v).strip() == str(expected).strip() for v in values)
    elif op in ("in", "not_in"):
        wanted = expected if isinstance(expected, list) else [expected]
        hit = any(str(v).strip() in {str(x).strip() for x in wanted} for v in values)
    elif op == "regex":
        # 库中可能留有校验上线前保存的非法正则：按不命中处理并记录日志，避免一条规则让所有告警的分析失败
        try:
            hit = any(_match_op(v, op, expected) for v in values)
        except _REGEX_ERRORS as exc:
            if str(expected) not in _BAD_REGEX_LOGGED:
                _BAD_REGEX_LOGGED.add(str(expected))
                logger.error("运营规则正则条件不合法，该条件按不命中处理: pattern=%r error=%s", expected, exc)
            return False
    else:
        hit = any(_match_op(v, op, expected) for v in values)
    return (not hit) if negate else hit


def _eval_tree(node: dict, values: dict[str, Any]) -> bool:
    # 顶层 {logic, items} 与 {"type": "group", ...} 都是组节点
    if isinstance(node.get("items"), list):
        results = [_eval_tree(it, values) for it in node["items"]]
        logic = node.get("logic") or "all"
        return bool(results) and (all(results) if logic != "any" else any(results))
    return _leaf_match(values.get(node.get("field")), node.get("op") or "eq", node.get("value"))


def condition_fields(conditions: dict) -> set[str]:
    """条件树引用的全部字段名。"""
    out: set[str] = set()

    def walk(node):
        if isinstance(node, dict) and isinstance(node.get("items"), list):
            for it in node["items"]:
                walk(it)
        elif isinstance(node, dict) and node.get("field"):
            out.add(node["field"])

    walk(conditions)
    return out


def extract_values(row, fields: Iterable[str]) -> dict[str, Any]:
    """从 AlertEvent 行提取条件字段值（JSON 数组字符串反序列化）。"""
    out: dict[str, Any] = {}
    for field in fields:
        value = getattr(row, field, None)
        if field in _JSON_LIST_FIELDS and isinstance(value, str) and value[:1] == "[":
            value = _load_json(value, [value])
        out[field] = value
    return out


def _host_matched(rule: dict, values: dict[str, Any]) -> bool:
    if rule.get("scope") != "custom":
        return True
    nets = rule.get("host_ips") or []
    if not nets:
        return False
    # 主机字段缺失时依次回退到目的 IP、源 IP
    for field in ("host_ip", "dst_ip", "src_ip"):
        hosts = values.get(field)
        if hosts:
            return any(_leaf_match(h, "in_cidr", nets) for h in (hosts if isinstance(hosts, list) else [hosts]))
    return False


def rule_matches(rule: dict, values: dict[str, Any]) -> bool:
    if rule.get("trigger_types") and not _leaf_match(values.get("threat_class"), "in", rule["trigger_types"]):
        return False
    if not _host_matched(rule, values):
        return False
    return _eval_tree(rule.get("conditions") or {}, values)


def match_rules(rules: list[dict], values: dict[str, Any]) -> dict | None:
    """按优先级返回首条命中的规则（rules 需已按优先级排序）。"""
    for rule in rules:
        if rule_matches(rule, values):
            return rule
    return None


def match_alert(db, alert, kinds: Iterable[str] | None = None) -> dict | None:
    """对单条告警匹配启用的运营规则；未命中返回 None。"""
    kinds = tuple(kinds) if kinds else KINDS
    rules = [r for r in load_rules(db) if r["kind"] in kinds]
    if not rules:
        return None
    fields: set[str] = {"host_ip", "dst_ip", "src_ip", "threat_class"}
    for rule in rules:
        fields |= condition_fields(rule["conditions"])
    values = extract_values(alert, fields)
    for rule in rules:
        if rule_matches(rule, values):
            return rule
    return None


# ===== 命中数统计 =====
def _hit_time(row) -> datetime | None:
    return row.occur_timestamp or row.created_at


def _count_hits(db, rules: list[dict]) -> None:
    """扫描近 90 天告警，重算各规则近 30 / 90 天命中数并写回规则行。"""
    from app.models.alert_event import AlertEvent
    from app.models.alert_ops_rule import AlertOpsRule

    if not rules:
        return
    now = _now()
    day30, day90 = now - timedelta(days=30), now - timedelta(days=90)
    fields = {"host_ip", "dst_ip", "src_ip", "threat_class", "occur_timestamp", "created_at"}
    for rule in rules:
        fields |= condition_fields(rule["conditions"])
    hits_30 = {r["id"]: 0 for r in rules}
    hits_90 = {r["id"]: 0 for r in rules}
    rows = db.query(AlertEvent).filter(AlertEvent.created_at >= day90).yield_per(2000)
    for row in rows:
        ts = _hit_time(row)
        if ts is None or ts < day90:
            continue
        values = extract_values(row, fields)
        in_30 = ts >= day30
        for rule in rules:
            if rule_matches(rule, values):
                hits_90[rule["id"]] += 1
                if in_30:
                    hits_30[rule["id"]] += 1
    for rid, count in hits_90.items():
        db.query(AlertOpsRule).filter(AlertOpsRule.id == rid).update(
            {"hit_count_30d": hits_30[rid], "hit_count_90d": count}, synchronize_session=False
        )
    db.commit()


def recalc_hit_counts(db, rule_ids: list[int] | None = None) -> dict[int, dict]:
    """重算命中数（全部规则或指定规则）；返回 {rule_id: {30d, 90d}}。"""
    from app.models.alert_ops_rule import AlertOpsRule

    q = db.query(AlertOpsRule)
    if rule_ids:
        q = q.filter(AlertOpsRule.id.in_(rule_ids))
    rules = [rule_to_dict(r) for r in q.all()]
    _count_hits(db, rules)
    rows = db.query(AlertOpsRule).filter(AlertOpsRule.id.in_([r["id"] for r in rules])).all() if rules else []
    return {r.id: {"30d": r.hit_count_30d, "90d": r.hit_count_90d} for r in rows}


# ===== 命中后的处置 =====
def _first(value: Any) -> str:
    if isinstance(value, list):
        return str(value[0]) if value else ""
    return "" if value is None else str(value)


# 规则内容摘要用的字段中文名（未覆盖的字段直接显示字段名）
FIELD_LABELS = {
    "alert_name": "告警名称", "risk_level": "风险等级", "risk_level_name": "风险等级名",
    "threat_class": "威胁分类", "threat_type": "威胁类型", "threat_sub_type": "威胁子类",
    "device_type": "设备类型", "device_name": "设备名称", "src_ip": "源IP", "src_port": "源端口",
    "dst_ip": "目的IP", "dst_port": "目的端口", "host_ip": "主机IP", "protocol": "协议",
    "user_name": "用户名", "severity": "原始严重度", "confidence": "置信度", "description": "告警描述",
    "direction": "方向", "direction_name": "方向名", "attack_state": "攻击状态",
    "attack_state_name": "攻击状态名", "stage": "阶段", "stage_name": "阶段名", "deal_status": "处置状态",
    "url": "URL", "domain": "域名", "http_method": "请求方法", "http_status": "HTTP状态码",
    "file_name": "文件名", "file_path": "文件路径", "virus_name": "病毒名", "login_user": "登录用户",
    "login_type": "登录类型", "rule_id": "解析规则", "log_type": "日志类型", "risk_tag": "风险标签",
}
OP_LABELS = {
    "eq": "等于", "ne": "不等于", "in": "属于", "not_in": "不属于", "contains": "包含",
    "regex": "匹配", "in_cidr": "属于网段", "exists": "有值", "empty": "为空",
    "gt": "大于", "gte": "大于等于", "lt": "小于", "lte": "小于等于",
}


def _cond_text(conditions: dict) -> str:
    def leaf(node):
        label = FIELD_LABELS.get(node["field"], node["field"])
        if node.get("op") in NO_VALUE_OPS:
            return f"{label}{OP_LABELS[node['op']]}"
        value = node.get("value")
        shown = "、".join(str(v) for v in value) if isinstance(value, list) else str(value)
        return f"{label} {OP_LABELS.get(node['op'], node['op'])} {shown}"

    def walk(node):
        if node.get("type") == "group":
            sep = " 且 " if node.get("logic") != "any" else " 或 "
            return "(" + sep.join(walk(it) for it in node.get("items") or []) + ")"
        return leaf(node)

    return " 且 ".join(walk(it) for it in conditions.get("items") or [])


def build_rule_result(rule: dict, alert) -> dict:
    """运营规则命中 → 符合安全GPT输出契约的结果（不调用大模型）。"""
    name = rule["name"]
    cond = _cond_text(rule["conditions"])
    applied = {"kind": rule["kind"], "rule_id": rule["id"], "rule_name": name}
    ips = extract_values(alert, ("src_ip", "dst_ip", "host_ip"))
    src_ip, dst_ip, host_ip = _first(ips["src_ip"]), _first(ips["dst_ip"]), _first(ips["host_ip"])
    evidence = {
        "src": {"ip": src_ip, "port": getattr(alert, "src_port", None), "scope": "", "region": getattr(alert, "src_region_name", "") or "", "asset": "未查询（运营规则直接研判）"},
        "dst": {"ip": dst_ip, "port": getattr(alert, "dst_port", None), "scope": "", "region": getattr(alert, "dst_region_name", "") or "", "asset": "未查询（运营规则直接研判）"},
        "asset": "运营规则直接研判，未查询资产。",
        "threat_intel": "运营规则直接研判，未查询威胁情报。",
        "related_log": "运营规则直接研判，未读取关联日志。",
    }
    scope = "全部主机" if rule.get("scope") != "custom" else "自定义主机"

    if rule["kind"] == KIND_WHITELIST:
        verdict = "命中告警白名单"
        headline = f"命中告警白名单「{name}」，已自动加白，无需处置"
        narrative = (
            f"告警「{getattr(alert, 'alert_name', '') or ''}」命中告警白名单规则「{name}」，已自动加白，未调用大模型。\n"
            f"规则条件：{cond}。"
        )
        evidence["ban_status"] = f"命中告警白名单「{name}」，已自动置为已加白。"
        recommendation = "该告警已按白名单规则自动加白，无需处置；如属误加白，请将告警重新打开并复核该规则。"
        summary = f"告警命中白名单规则「{name}」，已自动加白。"
    else:
        label = VERDICTS.get(rule.get("verdict"), rule.get("verdict") or "数据不足")
        verdict = label
        headline = f"命中运营规则「{name}」，研判为「{label}」，未分析报文"
        narrative = (
            f"告警「{getattr(alert, 'alert_name', '') or ''}」命中GPT研判结论微调规则「{name}」，"
            f"研判结论按规则设定为「{label}」，未调用大模型。\n规则条件：{cond}。"
        )
        evidence["ban_status"] = "运营规则直接研判，未查询封禁与白名单状态。"
        summary = f"告警命中运营规则「{name}」，研判结论为「{label}」。"
        if rule.get("verdict") == "attack_success":
            recommendation = f"规则判定为真实攻击成功：1. 建议人工确认后处置源 IP {src_ip}；\n2. 排查目的主机 {host_ip or dst_ip} 的受损情况。"
        elif rule.get("verdict") == "attack_failed":
            recommendation = "规则判定为真实攻击未成功：1. 建议核对目的主机防护日志确认攻击已被阻断；\n2. 关注同一来源的后续告警。"
        else:
            recommendation = "规则判定为数据不足：1. 建议人工补充关联日志与资产信息后重新分析；\n2. 视需要调整该运营规则的条件。"
    return {
        "headline": headline,
        "verdict": verdict,
        "risk_level": getattr(alert, "risk_level_name", None) or "信息",
        "confidence": 1.0,
        "thinking": f"告警字段逐项匹配运营规则「{name}」的条件（{cond}），全部满足。"
                    f"按规则设定直接给出结论，未调用大模型，也未查询资产、情报与关联日志。",
        "narrative": narrative,
        "root_cause": f"未分析根因：命中运营规则「{name}」，按规则设定直接给出结论，未读取关联日志。",
        "attack_chain": [],
        "sections": [{"title": "运营规则研判", "content": f"{narrative}\n生效范围：{scope}。"}],
        "risk_basis": [
            {"factor": "判定依据", "finding": f"运营规则「{name}」：{cond}", "weight": "高"},
            {"factor": "证据完整度", "finding": "未读取关联日志，未查询资产、情报与封禁状态", "weight": "低"},
        ],
        "summary": summary,
        "recommendation": recommendation,
        "evidence": evidence,
        "mindmap": {
            "asset": {},
            "basic": {"direction": getattr(alert, "direction_name", "") or "", "verdict": verdict},
            "threat_intel": {"result": "运营规则直接研判，未查询"},
            "periodic": {"result": "运营规则直接研判，未检测"},
        },
        "rule_applied": applied,
    }


def _write_analysis(db, alert_id: int, result: dict) -> bool:
    """把规则结论写入告警的分析记录，返回是否写入；分析进行中（running）的记录跳过，避免与分析任务互相覆盖结论。"""
    from app.models.alert_agent_analysis import AlertAgentAnalysis

    # 加行锁读取最新状态：分析任务标记 running 时同样持有该行锁，确认未在分析中才写入
    row = (
        db.query(AlertAgentAnalysis)
        .filter(AlertAgentAnalysis.alert_id == alert_id)
        .with_for_update()
        .first()
    )
    if row is None:
        row = AlertAgentAnalysis(alert_id=alert_id, status="pending")
        db.add(row)
        db.flush()
    elif row.status == "running":
        return False
    now = _now()
    row.status = "success"
    row.trigger_source = "ops_rule"
    row.result = result
    row.thinking = result.get("thinking")
    row.error_msg = None
    row.finished_at = now
    if row.started_at is None:
        row.started_at = now
    row.model_name = "运营规则"
    db.flush()
    return True


def apply_whitelist(db, alert, rule: dict) -> bool:
    """白名单命中：未处置的告警置为已加白并写处置日志；返回是否变更了状态。"""
    from app.models.alert_handle_log import AlertHandleLog

    if (alert.deal_status or 0) != 0:
        return False
    now = _now()
    alert.deal_status = 30
    alert.deal_status_name = "已加白"
    alert.handled_at = now
    db.add(AlertHandleLog(
        alert_id=alert.id,
        action="status_change",
        from_status=0,
        to_status=30,
        from_assignee=alert.assignee_name or "",
        to_assignee=alert.assignee_name or "",
        operator_id=None,
        operator_name="系统",
        comment=f"命中告警白名单规则「{rule['name']}」，自动加白",
        created_at=now,
    ))
    db.flush()
    return True


def apply_retune_history(db, rule: dict, hours: int = 24) -> int:
    """「调整 24h 内历史告警结论」：对近 hours 小时内命中的告警写入规则结论；返回处理条数（分析中的告警跳过）。"""
    from app.models.alert_event import AlertEvent

    since = _now() - timedelta(hours=hours)
    fields = {"host_ip", "dst_ip", "src_ip", "threat_class"} | condition_fields(rule["conditions"])
    count = 0
    for alert in db.query(AlertEvent).filter(AlertEvent.created_at >= since).yield_per(2000):
        if rule_matches(rule, extract_values(alert, fields)) and _write_analysis(db, alert.id, build_rule_result(rule, alert)):
            count += 1
    db.commit()
    return count
