# -*- coding: utf-8 -*-
"""运营规则引擎单测：条件匹配 / 主机范围 / 到期 / 结果契约 / 回溯写入（纯函数为主，回溯写入用 SQLite 内存库）。"""
import json
import logging
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from sqlalchemy import Integer, create_engine
from sqlalchemy.orm import sessionmaker

from app.core import alert_ops_rules as ops
from app.core.timezone import beijing_now
from app.models.alert_agent_analysis import AlertAgentAnalysis
from app.models.alert_ops_rule import AlertOpsRule


class _ListHandler(logging.Handler):
    """收集日志正文（不依赖 pytest 的 caplog）。"""

    def __init__(self):
        super().__init__()
        self.messages = []

    def emit(self, record):
        self.messages.append(record.getMessage())


def _memory_db():
    """SQLite 内存库，建规则表与分析结果表。

    分析结果表主键是 BigInteger，SQLite 只有 INTEGER PRIMARY KEY 才会自增，
    所以建表时临时按 INTEGER 建主键，建完即还原。
    """
    engine = create_engine("sqlite:///:memory:")
    AlertOpsRule.__table__.create(engine)
    id_col = AlertAgentAnalysis.__table__.c.id
    id_type, id_col.type = id_col.type, Integer()
    try:
        AlertAgentAnalysis.__table__.create(engine)
    finally:
        id_col.type = id_type
    return sessionmaker(bind=engine)()


def _rule(**kw):
    base = {
        "id": 1, "kind": ops.KIND_GPT_TUNE, "name": "r", "enabled": True, "priority": 100,
        "conditions": {"logic": "all", "items": []}, "scope": "all", "host_ips": [],
        "verdict": "attack_success", "duration_days": 0, "expires_at": None,
        "trigger_types": [], "remark": "",
    }
    base.update(kw)
    return base


def _alert(**kw):
    data = {
        "risk_level": 1, "src_ip": '["119.147.163.9", "1.1.1.1"]', "dst_ip": '["61.144.227.33"]',
        "host_ip": '["61.144.227.33"]', "threat_class": "黑客工具", "alert_name": "A",
        "risk_level_name": "高危", "direction_name": "外到内",
    }
    data.update(kw)
    return SimpleNamespace(**data)


def test_condition_fields_collects_nested_tree():
    cond = {"logic": "any", "items": [
        {"field": "risk_level", "op": "in", "value": [3, 4]},
        {"type": "group", "logic": "all", "items": [{"field": "src_ip", "op": "in_cidr", "value": "119.0.0.0/8"}]},
    ]}
    assert ops.condition_fields(cond) == {"risk_level", "src_ip"}


def test_match_top_level_and_cidr_on_json_list_field():
    rule = _rule(conditions={"logic": "all", "items": [{"field": "src_ip", "op": "in_cidr", "value": "119.0.0.0/8"}]})
    assert ops.rule_matches(rule, ops.extract_values(_alert(), {"src_ip"}))
    assert not ops.rule_matches(rule, ops.extract_values(_alert(src_ip='["8.8.8.8"]'), {"src_ip"}))


def test_match_any_logic_and_numeric_in():
    cond = {"logic": "any", "items": [
        {"field": "risk_level", "op": "in", "value": [3, 4]},
        {"field": "alert_name", "op": "eq", "value": "A"},
    ]}
    rule = _rule(conditions=cond)
    assert ops.rule_matches(rule, ops.extract_values(_alert(), {"risk_level", "alert_name"}))
    assert not ops.rule_matches(rule, ops.extract_values(_alert(risk_level=1, alert_name="B"), {"risk_level", "alert_name"}))


def test_match_rules_respects_order_and_trigger_types():
    values = ops.extract_values(_alert(), {"risk_level", "threat_class", "host_ip"})
    low = _rule(id=1, conditions={"logic": "all", "items": [{"field": "risk_level", "op": "eq", "value": 1}]})
    first = _rule(id=2, conditions={"logic": "all", "items": [{"field": "threat_class", "op": "in", "value": ["网站攻击"]}]})
    assert ops.match_rules([low, first], values)["id"] == 1
    tuned = _rule(id=3, trigger_types=["网站攻击"], conditions={"logic": "all", "items": [{"field": "risk_level", "op": "eq", "value": 1}]})
    # 触发类型与告警威胁分类不符 → 该规则不命中，顺延到下一条
    assert ops.match_rules([tuned, low], values)["id"] == 1
    tuned["trigger_types"] = ["黑客工具"]
    assert ops.match_rules([tuned, low], values)["id"] == 3


def test_host_scope_custom_falls_back_to_dst_ip():
    cond = {"logic": "all", "items": [{"field": "risk_level", "op": "eq", "value": 1}]}
    rule = _rule(scope="custom", host_ips=["10.0.0.0/8"], conditions=cond)
    values = ops.extract_values(_alert(), {"risk_level", "host_ip", "dst_ip", "src_ip"})
    assert not ops.rule_matches(rule, values)
    rule["host_ips"] = ["61.144.0.0/16"]
    assert ops.rule_matches(rule, values)


def test_expired_whitelist_is_inactive():
    now = beijing_now()
    assert ops._is_expired(_rule(kind=ops.KIND_WHITELIST, expires_at=now - timedelta(days=1)), now)
    assert not ops._is_expired(_rule(kind=ops.KIND_WHITELIST, expires_at=now + timedelta(days=1)), now)
    assert not ops._is_expired(_rule(), now)


def test_build_rule_result_contract():
    alert = _alert()
    cond = {"logic": "all", "items": [{"field": "src_ip", "op": "in_cidr", "value": "119.0.0.0/8"}]}
    result = ops.build_rule_result(_rule(name="微调", verdict="attack_failed", conditions=cond), alert)
    assert result["verdict"] == "真实攻击未成功"
    assert result["rule_applied"] == {"kind": "gpt_tune", "rule_id": 1, "rule_name": "微调"}
    assert result["evidence"]["src"]["ip"] == "119.147.163.9"
    assert set(result) >= {"verdict", "risk_level", "thinking", "narrative", "sections", "summary", "recommendation", "evidence", "mindmap"}

    wl = ops.build_rule_result(
        _rule(kind=ops.KIND_WHITELIST, name="白名单", conditions={"logic": "all", "items": [{"field": "risk_level", "op": "eq", "value": 3}]}),
        alert,
    )
    assert wl["verdict"] == "命中告警白名单"
    assert "白名单" in wl["summary"]


def test_normalize_conditions_rejects_invalid():
    fields = {"risk_level", "src_ip"}
    ok = ops.normalize_conditions([{"field": "risk_level", "op": "in", "value": [0, 1]}], fields)
    assert ok == {"logic": "all", "items": [{"field": "risk_level", "op": "in", "value": [0, 1]}]}
    for bad in (
        {"logic": "all", "items": []},
        {"logic": "all", "items": [{"field": "nope", "op": "eq", "value": 1}]},
        {"logic": "all", "items": [{"field": "risk_level", "op": "bogus", "value": 1}]},
        {"logic": "all", "items": [{"field": "risk_level", "op": "eq", "value": None}]},
    ):
        try:
            ops.normalize_conditions(bad, fields)
        except ValueError:
            continue
        raise AssertionError(f"应拒绝: {bad}")


def test_validate_host_ips():
    assert ops.validate_host_ips(["10.0.0.1", " 10.0.0.0/8 ", "10.0.0.1"]) == ["10.0.0.1", "10.0.0.0/8"]
    try:
        ops.validate_host_ips(["abc"])
    except ValueError:
        pass
    else:
        raise AssertionError("非法主机应被拒绝")


def test_normalize_conditions_rejects_invalid_regex():
    fields = {"alert_name"}
    good = ops.normalize_conditions([{"field": "alert_name", "op": "regex", "value": "^web.*$"}], fields)
    assert good == {"logic": "all", "items": [{"field": "alert_name", "op": "regex", "value": "^web.*$"}]}
    # 语法错误 / 重复次数过大的正则
    for bad in ("[", "(", "a{2,1}", "a{4294967295}"):
        try:
            ops.normalize_conditions([{"field": "alert_name", "op": "regex", "value": bad}], fields)
        except ValueError as exc:
            assert "不合法" in str(exc)
            continue
        raise AssertionError(f"非法正则应被拒绝: {bad}")
    # 嵌套过深时解释器抛 RecursionError 而不是 re.error，同样要转成校验错误
    with patch.object(ops.re, "compile", side_effect=RecursionError("maximum recursion depth exceeded")):
        try:
            ops.normalize_conditions([{"field": "alert_name", "op": "regex", "value": "(" * ops.MAX_REGEX_LEN}], fields)
        except ValueError as exc:
            assert "不合法" in str(exc)
        else:
            raise AssertionError("编译抛 RecursionError 的正则应被拒绝")
    # 合法但超长的正则同样拒绝
    try:
        ops.normalize_conditions([{"field": "alert_name", "op": "regex", "value": "a" * (ops.MAX_REGEX_LEN + 1)}], fields)
    except ValueError as exc:
        assert "长度" in str(exc)
    else:
        raise AssertionError("超长正则应被拒绝")


def test_bad_regex_condition_is_not_matched():
    # 库中遗留的非法正则：按不命中处理，不抛 re.error
    for bad in ("[", "a{4294967295}"):
        assert ops._leaf_match("abc", "regex", bad) is False
        rule = _rule(conditions={"logic": "all", "items": [{"field": "alert_name", "op": "regex", "value": bad}]})
        assert ops.match_rules([rule], ops.extract_values(_alert(), {"alert_name"})) is None
    # 合法正则正常匹配
    assert ops._leaf_match("abc", "regex", "^a") is True
    assert ops._leaf_match("abc", "regex", "^b") is False


def test_match_alert_tolerates_stored_bad_regex():
    db = _memory_db()
    db.add(AlertOpsRule(
        kind=ops.KIND_WHITELIST, name="坏正则",
        conditions=json.dumps({"logic": "all", "items": [{"field": "alert_name", "op": "regex", "value": "["}]}),
    ))
    db.commit()
    handler = _ListHandler()
    ops._BAD_REGEX_LOGGED.clear()
    ops.logger.addHandler(handler)
    try:
        assert ops.match_alert(db, _alert()) is None
        assert ops.match_alert(db, _alert()) is None
    finally:
        ops.logger.removeHandler(handler)
    # 非法正则记过一次日志；同一表达式不重复刷屏
    assert len(handler.messages) == 1 and "正则" in handler.messages[0]


def test_normalize_conditions_rejects_empty_collection_value():
    fields = {"alert_name"}
    # 空列表 / 元组 / 集合 / 字典都算缺少比较值（空的「不属于集合」会命中所有非空取值并自动加白）
    for bad in ([], (), set(), {}):
        for op in ("not_in", "in", "eq"):
            try:
                ops.normalize_conditions([{"field": "alert_name", "op": op, "value": bad}], fields)
            except ValueError as exc:
                assert "缺少比较值" in str(exc)
                continue
            raise AssertionError(f"空集合取值应被拒绝: op={op}, value={bad!r}")
    nested = {"logic": "all", "items": [
        {"type": "group", "logic": "any", "items": [{"field": "alert_name", "op": "not_in", "value": []}]},
    ]}
    try:
        ops.normalize_conditions(nested, fields)
    except ValueError:
        pass
    else:
        raise AssertionError("嵌套条件组内的空列表取值应被拒绝")
    # 数字 0 仍是合法取值
    assert ops.normalize_conditions([{"field": "risk_level", "op": "eq", "value": 0}], {"risk_level"})["items"][0]["value"] == 0


def test_write_analysis_skips_running_row():
    db = _memory_db()
    db.add(AlertAgentAnalysis(alert_id=7, status="running", started_at=ops._now()))
    db.commit()
    assert ops._write_analysis(db, 7, {"thinking": "规则结论"}) is False
    db.commit()
    row = db.query(AlertAgentAnalysis).one()
    assert (row.status, row.result, row.trigger_source) == ("running", None, "alert_ingested")

    # 已结束的分析正常改写；记录不存在时创建
    db.add(AlertAgentAnalysis(alert_id=8, status="failed", error_msg="x"))
    db.commit()
    assert ops._write_analysis(db, 8, {"thinking": "规则结论"}) is True
    assert ops._write_analysis(db, 9, {"thinking": "规则结论"}) is True
    db.commit()
    for alert_id in (8, 9):
        row = db.query(AlertAgentAnalysis).filter(AlertAgentAnalysis.alert_id == alert_id).one()
        assert (row.status, row.result, row.trigger_source, row.error_msg) == (
            "success", {"thinking": "规则结论"}, "ops_rule", None,
        )

    # SQLite 不支持 FOR UPDATE：用查询桩确认回溯写入前加了行锁
    stub = MagicMock()
    stub.query.return_value.filter.return_value.with_for_update.return_value.first.return_value = (
        AlertAgentAnalysis(alert_id=1, status="running")
    )
    assert ops._write_analysis(stub, 1, {"thinking": "规则结论"}) is False
    stub.query.return_value.filter.return_value.with_for_update.assert_called_once_with()
    stub.flush.assert_not_called()


def test_apply_retune_history_skips_running_alert():
    from app.models.alert_event import AlertEvent

    db = _memory_db()
    AlertEvent.__table__.create(db.get_bind())
    now = beijing_now()
    running, idle, other = [
        AlertEvent(uuid=uuid, created_at=now, risk_level=risk, alert_name="A")
        for uuid, risk in (("u1", 1), ("u2", 1), ("u3", 2))
    ]
    db.add_all([running, idle, other])
    db.commit()
    db.add(AlertAgentAnalysis(alert_id=running.id, status="running", started_at=now))
    db.commit()
    rule = _rule(conditions={"logic": "all", "items": [{"field": "risk_level", "op": "eq", "value": 1}]})
    # 命中 2 条，其中 1 条分析中：只改写 1 条
    assert ops.apply_retune_history(db, rule) == 1
    assert db.query(AlertAgentAnalysis).filter(AlertAgentAnalysis.alert_id == running.id).one().status == "running"
    row = db.query(AlertAgentAnalysis).filter(AlertAgentAnalysis.alert_id == idle.id).one()
    assert (row.status, row.trigger_source) == ("success", "ops_rule")
    assert db.query(AlertAgentAnalysis).count() == 2
