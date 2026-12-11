# -*- coding: utf-8 -*-
"""安全GPT分析结果人工纠正流程单测：澄清闭环 / 规则分类入库 / 后续分析调用 / 调用效果统计。

纯逻辑 + SQLite 内存库，模型调用以脚本化回复替代（unittest 风格，可直接 python -m unittest 运行）。
"""
import asyncio
import json
import unittest
import unittest.mock
from datetime import timedelta
from types import SimpleNamespace

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core import alert_correction as correction
from app.core.timezone import beijing_now
from app.models.alert_correction import (
    AlertCorrectionSession,
    AlertCorrectionTurn,
    AlertExperienceRule,
    AlertExperienceRuleHit,
    LIBRARY_KNOWLEDGE,
    LIBRARY_OPS_RULE,
)
from app.models.alert_event import AlertEvent
from app.models.knowledge_base import KnowledgeBase, KnowledgeDocument, KnowledgeSegment

CORRECTION = {
    "error_description": "该请求来自资产责任人本人的例行巡检，GPT 误判为攻击成功",
    "correct_verdict": "正常业务巡检，非攻击",
    "risk_level": "低危",
    "disposal": "无需处置，核对巡检账号后关闭告警",
    "error_fields": ["verdict"],
}


def _alert(**kw):
    data = {
        "id": 7, "uuid": "alert-7", "alert_name": "敏感目录扫描", "threat_class": "信息泄露", "threat_type": "目录扫描",
        "threat_sub_type": "", "description": "访问 /backup 目录列表", "src_ip": '["10.1.2.3"]',
        "dst_ip": '["10.0.0.8"]', "host_ip": '["10.0.0.8"]', "protocol": "HTTP",
        "risk_level_name": "高危", "device_type": "xdr", "risk_tag": '["扫描"]',
    }
    data.update(kw)
    return SimpleNamespace(**data)


def _rule(**overrides):
    rule = {
        "name": "责任人巡检验证", "verdict": "正常业务巡检，非攻击", "risk_level": "低危",
        "statement": "内网来源对备份目录的只读访问且账号为资产责任人时，判定为正常业务巡检",
        "reasoning": "请求为 GET 且响应未返回敏感数据",
        "conditions": {"logic": "all", "items": []},
        "keywords": ["敏感目录扫描", "/backup"],
        "disposal": "无需处置，核对巡检账号后关闭告警",
        "scope_note": "仅适用于内网来源",
    }
    rule.update(overrides)
    return {"status": "rule", "rule": rule}


def _clarify(*questions):
    return {
        "status": "clarify", "understanding": "专家认为是正常巡检",
        "questions": [{"question": q, "dimension": "判定条件", "reason": "需要补充"} for q in questions],
    }


class _ScriptedLLM:
    """按顺序返回脚本化回复，并记录每轮送入模型的内容。"""

    def __init__(self, replies):
        self.replies = list(replies)
        self.inputs = []

    async def __call__(self, db, system_prompt, user_input):
        self.inputs.append(json.loads(user_input))
        reply = self.replies.pop(0)
        if isinstance(reply, correction.LLMReply):
            return reply
        if isinstance(reply, Exception):
            raise reply
        return correction.LLMReply(text=json.dumps(reply, ensure_ascii=False), model_name="test-model")


class AlertCorrectionFlowTest(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite:///:memory:", poolclass=StaticPool)
        for model in (AlertCorrectionSession, AlertCorrectionTurn, AlertExperienceRule, AlertExperienceRuleHit,
                      KnowledgeBase, KnowledgeDocument, KnowledgeSegment):
            model.__table__.create(engine)
        AlertEvent.__table__.create(engine)
        alert = AlertEvent(**vars(_alert()))
        self.db = sessionmaker(bind=engine)()
        self.db.add(alert)
        self.db.flush()
        self.alert_id = alert.id
        self.session = AlertCorrectionSession(
            alert_id=self.alert_id, correction=dict(CORRECTION),
            original_result={"verdict": "高危越权访问成功", "risk_level": "高危", "headline": "目录被扫描"},
            created_by="expert",
        )
        self.db.add(self.session)
        self.db.commit()

    def _turn(self, expert_input):
        return asyncio.run(correction.run_turn(self.db, self.session.id, self.alert_id, expert_input))

    def _use(self, *replies):
        llm = _ScriptedLLM(replies)
        self._patch = unittest.mock.patch.object(correction, "_call_llm", llm)
        self._patch.start()
        self.addCleanup(self._patch.stop)
        return llm

    def _sessions(self):
        return correction.list_sessions(self.db, self.alert_id)

    def _turns(self):
        return self.db.query(AlertCorrectionTurn).order_by(AlertCorrectionTurn.round.asc()).all()

    def test_ambiguous_input_clarifies_then_generates_rule(self):
        llm = self._use(_clarify("巡检使用的是哪个账号？", "请求是否为只读？"), _rule())

        session = self._turn(dict(CORRECTION))
        self.assertEqual(session.status, "clarifying")
        questions = self._turns()[0].gpt_output["questions"]
        self.assertEqual(len(questions), 2)
        self.assertEqual(questions[0]["question"], "巡检使用的是哪个账号？")
        # 首轮送入模型的内容包含纠正输入与被纠正的 GPT 结论
        self.assertEqual(llm.inputs[0]["correction"]["correct_verdict"], CORRECTION["correct_verdict"])
        self.assertEqual(llm.inputs[0]["gpt_result"]["verdict"], "高危越权访问成功")
        self.assertEqual(llm.inputs[0]["history"], [])
        self.assertFalse(llm.inputs[0]["force_rule"])

        session = self._turn({"answers": [{"question": "巡检使用的是哪个账号？", "answer": "资产责任人 ops01"},
                                          {"question": "请求是否为只读？", "answer": "GET 且未修改数据"}]})
        self.assertEqual(session.status, "completed")
        self.assertEqual(session.round_count, 2)
        # 第二轮携带此前的澄清问答记录
        self.assertEqual(llm.inputs[1]["history"][0]["questions"][0]["question"], "巡检使用的是哪个账号？")
        self.assertEqual(llm.inputs[1]["history"][0]["answers"][1]["answer"], "GET 且未修改数据")
        data = self._sessions()[0]
        self.assertEqual([t["status"] for t in data["turns"]], ["clarify", "rule"])
        self.assertIsNotNone(data["rule"])

    def test_field_condition_rule_goes_to_ops_rule_library(self):
        self._use(_rule(conditions={"logic": "all", "items": [
            {"field": "alert_name", "op": "contains", "value": "敏感目录扫描"},
            {"field": "src_ip", "op": "in_cidr", "value": "10.0.0.0/8"},
        ]}))
        session = self._turn(dict(CORRECTION))
        self.assertEqual(session.status, "completed")
        rule = self.db.query(AlertExperienceRule).one()
        self.assertEqual(rule.library, LIBRARY_OPS_RULE)
        self.assertEqual(json.loads(rule.conditions)["items"][0]["field"], "alert_name")
        self.assertEqual(rule.storage["ops_rule_library"], correction.OPS_RULE_LIBRARY_LABEL)
        self.assertEqual(rule.created_by, "expert")
        self.assertEqual(self.db.query(KnowledgeDocument).count(), 0)

    def test_unexpressible_rule_goes_to_knowledge_base(self):
        self._use(_rule())
        session = self._turn(dict(CORRECTION))
        self.assertEqual(session.status, "completed")
        rule = self.db.query(AlertExperienceRule).one()
        self.assertEqual(rule.library, LIBRARY_KNOWLEDGE)
        self.assertIn("知识库", rule.library_reason)
        kb = self.db.query(KnowledgeBase).one()
        self.assertEqual(kb.name, correction.EXPERIENCE_KB_NAME)
        doc = self.db.query(KnowledgeDocument).one()
        self.assertEqual(doc.status, "available")
        self.assertIn("【经验规则】责任人巡检验证", doc.content)
        self.assertIn("【处置参考】无需处置", doc.content)
        self.assertGreaterEqual(self.db.query(KnowledgeSegment).count(), 1)
        self.assertEqual(rule.storage["knowledge_base"], {"kb_id": kb.id, "kb_name": kb.name, "doc_id": doc.id})

    def test_condition_missing_source_alert_falls_back_to_knowledge(self):
        self._use(_rule(conditions={"logic": "all", "items": [
            {"field": "alert_name", "op": "eq", "value": "完全不相关的告警"},
        ]}))
        self._turn(dict(CORRECTION))
        rule = self.db.query(AlertExperienceRule).one()
        self.assertEqual(rule.library, LIBRARY_KNOWLEDGE)

    def test_invalid_condition_falls_back_to_knowledge(self):
        self._use(_rule(conditions={"logic": "all", "items": [{"field": "not_a_column", "op": "eq", "value": "x"}]}))
        self._turn(dict(CORRECTION))
        self.assertEqual(self.db.query(AlertExperienceRule).one().library, LIBRARY_KNOWLEDGE)

    def test_missing_rule_content_turns_into_clarification(self):
        self._use(_rule(statement=""))
        session = self._turn(dict(CORRECTION))
        self.assertEqual(session.status, "clarifying")
        self.assertIn("请补充经验规则的规则内容", self._turns()[0].gpt_output["questions"][0]["question"])
        self.assertEqual(self.db.query(AlertExperienceRule).count(), 0)

    def test_max_rounds_forces_rule_and_fails_if_still_unclear(self):
        self._use(_clarify("请补充判定依据"), _clarify("仍需补充"))
        with unittest.mock.patch.object(correction, "MAX_ROUNDS", 2):
            self._turn(dict(CORRECTION))
            session = self._turn({"answers": [{"question": "请补充判定依据", "answer": "还是说不清"}]})
        self.assertEqual(session.status, "failed")
        self.assertIn("上限", session.error_msg)
        self.assertTrue(self._sessions()[0]["turns"][-1]["gpt_output"]["questions"])
        self.assertEqual(self.db.query(AlertExperienceRule).count(), 0)

    def test_registered_turn_is_processed_once_and_stale_turn_recovers(self):
        llm = self._use(_rule(), _clarify("不应被再次调用"))
        # 任务重复投递：同一轮次只处理一次
        turn = correction.start_turn(self.db, self.session.id, self.alert_id, dict(CORRECTION))
        self.db.commit()
        self.assertEqual(self.db.get(AlertCorrectionSession, self.session.id).status, "processing")
        with unittest.mock.patch.object(correction, "MAX_ROUNDS", 1):
            asyncio.run(correction.run_turn(self.db, self.session.id, self.alert_id, round_no=turn.round))
            session = asyncio.run(correction.run_turn(self.db, self.session.id, self.alert_id, round_no=turn.round))
        self.assertEqual(session.status, "completed")
        self.assertEqual(len(llm.inputs), 1)
        self.assertEqual(self.db.query(AlertCorrectionTurn).count(), 1)

        # 处理中超时的轮次被回收：会话回到等待补充状态，可重试
        self.db.get(AlertCorrectionSession, self.session.id).status = "clarifying"
        stale = correction.start_turn(self.db, self.session.id, self.alert_id, {"answers": [{"question": "q", "answer": "a"}]})
        stale_session = self.db.query(AlertCorrectionSession).one()
        stale_session.updated_at = beijing_now() - timedelta(minutes=correction.STALE_MINUTES + 1)
        self.db.commit()
        data = correction.list_sessions(self.db, self.alert_id)[0]
        self.assertEqual(data["status"], "clarifying")
        self.assertIn("超时", data["error_msg"])
        self.assertEqual(data["turns"][-1]["status"], "error")

    def test_llm_failure_keeps_expert_input_for_retry(self):
        self._use(correction.CorrectionError("安全GPT响应失败，请稍后重试"), _rule())
        with self.assertRaises(correction.CorrectionError):
            self._turn(dict(CORRECTION))
        session = self.db.query(AlertCorrectionSession).one()
        self.assertEqual(session.status, "clarifying")
        self.assertEqual(session.round_count, 0)
        turn = self.db.query(AlertCorrectionTurn).one()
        self.assertEqual(turn.status, "error")
        self.assertEqual(turn.expert_input["correct_verdict"], CORRECTION["correct_verdict"])
        # 重试成功后正常生成规则
        self.assertEqual(self._turn({"answers": [], "retry": True}).status, "completed")

    def test_unparsable_reply_is_recorded(self):
        self._use(correction.LLMReply(text="模型没有返回 JSON"))
        with self.assertRaises(correction.CorrectionError):
            self._turn(dict(CORRECTION))
        turn = self.db.query(AlertCorrectionTurn).one()
        self.assertEqual(turn.status, "error")
        self.assertEqual(turn.gpt_output["raw"], "模型没有返回 JSON")


class RuleUsageTest(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite:///:memory:", poolclass=StaticPool)
        for model in (AlertCorrectionSession, AlertCorrectionTurn, AlertExperienceRule, AlertExperienceRuleHit):
            model.__table__.create(engine)
        self.db = sessionmaker(bind=engine)()
        self.ops_rule = self._add("责任人巡检验证", LIBRARY_OPS_RULE, "正常业务巡检，非攻击",
                                  conditions={"logic": "all", "items": [
                                      {"field": "alert_name", "op": "contains", "value": "敏感目录扫描"},
                                      {"field": "src_ip", "op": "in_cidr", "value": "10.0.0.0/8"}]},
                                  keywords=[])
        self.kb_rule = self._add("备份目录访问研判", LIBRARY_KNOWLEDGE, "信息收集未成功",
                                 conditions={}, keywords=["/backup", "目录扫描"])
        self._add("已停用规则", LIBRARY_OPS_RULE, "不参与匹配",
                  conditions={"logic": "all", "items": [{"field": "alert_name", "op": "contains", "value": "敏感目录扫描"}]},
                  keywords=[], enabled=0)

    def _add(self, name, library, verdict, conditions, keywords, enabled=1):
        row = AlertExperienceRule(
            alert_id=1, alert_name="来源告警", name=name, library=library, verdict=verdict, risk_level="低危",
            statement="规则内容", conditions=json.dumps(conditions, ensure_ascii=False),
            keywords=json.dumps(keywords, ensure_ascii=False), created_by="expert", enabled=enabled,
            created_at=beijing_now() - timedelta(days=1),
        )
        self.db.add(row)
        self.db.commit()
        return row

    def test_matching_returns_field_rules_first_then_keyword_rules(self):
        matched = correction.match_for_alert(self.db, _alert())
        self.assertEqual([item["name"] for item in matched], ["责任人巡检验证", "备份目录访问研判"])
        self.assertEqual(matched[0]["library_label"], "运营规则库")
        self.assertEqual(matched[0]["conditions_text"], "告警名称 包含 敏感目录扫描 且 源IP 属于网段 10.0.0.0/8")
        # 上下文会整体 JSON 序列化后送入模型：匹配结果不能含时间等不可序列化对象
        self.assertEqual(json.loads(json.dumps(matched))[0]["name"], "责任人巡检验证")
        self.assertNotIn("created_at", matched[0])

    def test_keyword_only_match_and_miss(self):
        # 字段条件不命中（外网来源）时，仅关键词规则命中
        matched = correction.match_for_alert(self.db, _alert(src_ip='["203.0.113.10"]'))
        self.assertEqual([item["name"] for item in matched], ["备份目录访问研判"])
        self.assertEqual(correction.match_for_alert(self.db, _alert(alert_name="暴力破解", description="登录失败",
                                                                   threat_type="", risk_tag="")), [])

    def test_hits_and_effect_stats(self):
        correction.record_hits(self.db, correction.match_for_alert(self.db, _alert()), 8, "敏感目录扫描", "run-1", "正常业务巡检，非攻击")
        correction.record_hits(self.db, correction.match_for_alert(self.db, _alert()), 9, "敏感目录扫描", "run-2", "高危目录遍历")
        self.db.commit()
        self.db.refresh(self.ops_rule)
        self.assertEqual((self.ops_rule.hit_count, self.ops_rule.adopted_count), (2, 1))
        self.db.refresh(self.kb_rule)
        self.assertEqual((self.kb_rule.hit_count, self.kb_rule.adopted_count), (2, 0))
        hits = self.db.query(AlertExperienceRuleHit).order_by(AlertExperienceRuleHit.id).all()
        self.assertEqual(sorted((h.alert_id, h.adopted) for h in hits), [(8, 0), (8, 1), (9, 0), (9, 0)])
        stats = correction.rule_stats(self.db)
        self.assertEqual(stats["total"], 3)
        self.assertEqual((stats["ops_rule_total"], stats["knowledge_total"], stats["enabled_total"]), (2, 1, 2))
        self.assertEqual((stats["hit_total"], stats["adopted_total"]), (4, 1))
        self.assertEqual(stats["adoption_rate"], 0.25)
        self.assertEqual(sum(day["rules"] for day in stats["trend"]), 3)
        self.assertEqual(sum(day["hits"] for day in stats["trend"]), 4)
        self.assertEqual(len(stats["trend"]), 14)

    def test_verdict_adopted_normalizes_text(self):
        adopted = correction.verdict_adopted
        self.assertTrue(adopted("正常业务巡检，非攻击", "正常业务巡检 非攻击"))
        self.assertTrue(adopted("误报", "判定为误报"))
        # 真实模型输出：结论措辞不同但语义一致，仍应判定为采纳
        self.assertTrue(adopted("误报（公开站点地图文件）", "误报：公开站点地图被正常访问"))
        name = "sitemap.xml公开站点地图访问误报判定规则"
        self.assertTrue(adopted("误报（公开站点地图文件）", "告警为误报", f"综合参考经验规则「{name}」", name))
        self.assertFalse(adopted("误报（公开站点地图文件）", "真实泄露事件", "经验规则不适用于本告警", name))
        self.assertFalse(adopted("误报", "真实攻击成功"))
        self.assertFalse(adopted("误报", "非误报"))
        self.assertFalse(adopted("攻击成功", "攻击失败"))


class AnalysisIntegrationTest(unittest.TestCase):
    """告警综合分析任务对经验规则的注入与调用记录。"""

    def setUp(self):
        from app.tasks import alert_analysis_tasks as tasks

        self.tasks = tasks
        engine = create_engine("sqlite:///:memory:", poolclass=StaticPool)
        for model in (AlertCorrectionSession, AlertCorrectionTurn, AlertExperienceRule, AlertExperienceRuleHit):
            model.__table__.create(engine)
        self.db = sessionmaker(bind=engine)()

    def test_context_carries_experience_rules_only_when_matched(self):
        rule = {"id": 1, "name": "责任人巡检验证", "verdict": "正常业务巡检", "statement": "满足条件时判定为巡检"}
        context = self.tasks._build_alert_context({"alert_name": "敏感目录扫描"}, [], "timeout", experience_rules=[rule])
        self.assertEqual(context["experience_rules"], [rule])
        self.assertNotIn("experience_rules", self.tasks._build_alert_context({"alert_name": "x"}, [], "timeout"))

    def test_hit_recording_failure_does_not_break_analysis(self):
        self.assertIsNone(self.tasks._record_experience_rule_hits([], 1, "告警", "run", "误报"))
        rule = AlertExperienceRule(alert_id=1, alert_name="来源告警", name="规则", verdict="误报", statement="内容",
                                   conditions="{}", keywords="[]", created_by="expert")
        self.db.add(rule)
        self.db.commit()
        applied = [{"id": rule.id, "name": rule.name}]
        with unittest.mock.patch.object(self.tasks, "SessionLocal", sessionmaker(bind=self.db.get_bind())):
            self.tasks._record_experience_rule_hits(applied, 2, "新告警", "run-1", "误报")
            # 写入异常只记日志，不向分析任务抛出
            with unittest.mock.patch("app.core.alert_correction.record_hits", side_effect=RuntimeError("boom")):
                with self.assertLogs(self.tasks.logger, level="WARNING"):
                    self.tasks._record_experience_rule_hits(applied, 3, "新告警", "run-2", "误报")
        self.db.expire_all()
        hit = self.db.query(AlertExperienceRuleHit).filter_by(alert_id=2).one()
        self.assertEqual((hit.adopted, hit.run_id), (1, "run-1"))


class HelperTest(unittest.TestCase):
    def test_extract_json(self):
        self.assertEqual(correction.extract_json('{"status": "rule"}'), {"status": "rule"})
        self.assertEqual(correction.extract_json('```json\n{"status": "clarify"}\n```'), {"status": "clarify"})
        self.assertEqual(correction.extract_json('结果如下：{"status": "rule"} 请确认'), {"status": "rule"})
        self.assertIsNone(correction.extract_json("无内容"))

    def test_normalize_rule_trims_keywords(self):
        rule, missing = correction.normalize_rule({**_rule()["rule"], "keywords": [" a ", "a", "", 3]})
        self.assertEqual(missing, [])
        self.assertEqual(rule["keywords"], ["a", "3"])
        rule, missing = correction.normalize_rule({"verdict": "误报"})
        self.assertEqual(missing, ["规则内容"])

    def test_prompt_explains_when_to_clarify(self):
        prompt = correction.build_system_prompt()
        for keyword in ("表述模糊", "关键判定维度缺失", "标准化可复用规则", "force_rule", "condition_fields"):
            self.assertIn(keyword, prompt)


if __name__ == "__main__":
    unittest.main()
