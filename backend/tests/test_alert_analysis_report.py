# -*- coding: utf-8 -*-
"""安全GPT分析研判链路改造：契约适配 / 上下文构建 / 运营规则结果 / 提示词（纯函数为主，超时回收 / 手动触发 / 关联告警匹配用 SQLite 内存库）。"""
import contextlib
import json
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.core import alert_ops_rules as ops
from app.core.alert_analyst import prompt as analyst_prompt
from app.core.timezone import beijing_now
from app.models.alert_agent_analysis import AlertAgentAnalysis
from app.models.alert_event import AlertEvent
from app.models.event_analysis import EventAnalysisRun
from app.platform.agent_runtime import adapt_alert_comprehensive
from app.workflow.agent_client import AgentCallError


def _payload(**overrides) -> dict:
    data = {
        "headline": "外网主机成功修改了管理账号",
        "verdict": "高危越权访问成功",
        "risk_level": "高危",
        "confidence": 0.8,
        "thinking": "思考过程",
        "narrative": "我研判这是一次高危越权访问。",
        "root_cause": "接口未校验调用者权限（报文证实）。",
        "attack_chain": [
            {"step": "行为识别", "action": "调用用户管理接口", "evidence": "POST /api/user/putSave"},
            {"step": "结果验证", "action": "修改生效", "evidence": "响应 HTTP 200"},
        ],
        "sections": [{"title": "行为还原", "content": "请求调用了用户管理接口：POST /api/user/putSave。"}],
        "risk_basis": [{"factor": "攻击结果", "finding": "修改已生效", "weight": "高"}],
        "summary": "攻击已成功。",
        "recommendation": "【立即处置】\n1. 重置账号密码。",
        "evidence": {
            "src": {"ip": "203.0.113.10", "port": "51820", "asn": "64500", "carrier": "示例运营商"},
            "dst": {"ip": "10.0.0.8", "port": "443"},
            "asset": "资产结论", "threat_intel": "情报结论", "ban_status": "封禁结论", "related_log": "日志结论",
        },
        "mindmap": {"asset": {}, "basic": {}, "threat_intel": {}, "periodic": {}},
    }
    data.update(overrides)
    return data


def _adapt(payload: dict) -> dict:
    return adapt_alert_comprehensive(json.dumps(payload, ensure_ascii=False))


def test_adapter_keeps_report_fields():
    result = _adapt(_payload())
    assert result["headline"] == "外网主机成功修改了管理账号"
    assert result["root_cause"].startswith("接口未校验")
    assert result["attack_chain"][0]["action"] == "调用用户管理接口"
    assert result["risk_basis"] == [{"factor": "攻击结果", "finding": "修改已生效", "weight": "高"}]
    assert result["evidence"]["src"]["asn"] == "64500"
    assert result["evidence"]["src"]["carrier"] == "示例运营商"
    assert result["evidence"]["dst"]["asn"] == ""


def test_adapter_tolerates_missing_and_malformed_report_fields():
    payload = _payload()
    del payload["headline"], payload["root_cause"], payload["attack_chain"], payload["risk_basis"]
    payload["attack_chain"] = "不是数组"
    result = _adapt(payload)
    assert result["headline"] == "" and result["root_cause"] == ""
    assert result["attack_chain"] == [] and result["risk_basis"] == []

    result = _adapt(_payload(attack_chain=["文本", {"step": "行为识别"}, {}, {"action": "修改生效"}]))
    assert result["attack_chain"] == [{"step": "行为识别", "action": "", "evidence": ""}, {"step": "", "action": "修改生效", "evidence": ""}]


def test_adapter_still_rejects_invalid_risk_level():
    with pytest.raises(AgentCallError):
        _adapt(_payload(risk_level="紧急"))


def test_rule_result_carries_report_fields():
    alert = SimpleNamespace(
        risk_level_name="高危", src_ip='["119.147.163.9"]', dst_ip='["61.144.227.33"]', host_ip="",
        src_port="50034", dst_port="8010", alert_name="A", direction_name="外到内",
        src_region_name="", dst_region_name="",
    )
    rule = {
        "id": 1, "kind": ops.KIND_GPT_TUNE, "name": "微调", "verdict": "attack_failed",
        "conditions": {"logic": "all", "items": [{"field": "src_ip", "op": "in_cidr", "value": "119.0.0.0/8"}]},
        "scope": "all",
    }
    result = ops.build_rule_result(rule, alert)
    assert "真实攻击未成功" in result["headline"]
    assert result["attack_chain"] == []
    assert [item["factor"] for item in result["risk_basis"]] == ["判定依据", "证据完整度"]

    whitelisted = ops.build_rule_result({**rule, "kind": ops.KIND_WHITELIST, "name": "白名单"}, alert)
    assert "白名单" in whitelisted["headline"]


def test_prompt_defines_analysis_chain_and_report_fields():
    system_prompt = analyst_prompt.build_system_prompt()
    for step in ("规则命中核对", "行为识别", "原理研判", "结果验证", "误报排除", "上下文关联", "风险定性"):
        assert step in system_prompt
    for field in ("headline", "root_cause", "attack_chain", "risk_basis"):
        assert field in system_prompt and field in analyst_prompt.OUTPUT_CONTRACT
    # 取证结果与关联告警由平台随输入下发，不属于输出契约
    for field in ("prefetched", "related_alerts"):
        assert field in system_prompt and field not in analyst_prompt.OUTPUT_CONTRACT
    for factor in ("攻击结果", "资产重要性", "权限影响", "证据完整度"):
        assert factor in system_prompt


def test_context_carries_prefetched_and_related_alerts(monkeypatch):
    from app.tasks import alert_analysis_tasks as tasks

    context = tasks._build_alert_context(
        {"src_ip": ["120.234.61.145"], "dst_ip": ["203.91.37.94"], "src_port": "50034", "dst_port": "8010"},
        [], tasks.LOG_STATUS_TIMEOUT,
        prefetched={"ban": {"src": '{"banned": false}', "dst": None}},
        related_alerts=[{"time": "2026-12-10 04:32:24", "src_ip": "77.239.124.18", "alert_name": "命令注入"}],
        related_alert_count=5,
    )
    assert context["related_log_status"]["status"] == tasks.LOG_STATUS_TIMEOUT
    assert context["prefetched"]["ban"]["dst"] is None
    assert context["related_alert_count"] == 5 and len(context["related_alerts"]) == 1
    assert "prefetched" not in tasks._build_alert_context({"src_ip": "1.1.1.1"}, [], tasks.LOG_STATUS_NOT_REQUIRED)


def test_ground_endpoints_follow_alert_record():
    from app.tasks.alert_analysis_tasks import _ground_endpoints

    result = _adapt(_payload())
    _ground_endpoints(result, {"src_ip": ["120.234.61.145"], "src_port": "50034", "dst_ip": '["203.91.37.94"]', "dst_port": "8010"})
    assert result["evidence"]["src"] == {**result["evidence"]["src"], "ip": "120.234.61.145", "port": "50034"}
    assert result["evidence"]["dst"]["ip"] == "203.91.37.94" and result["evidence"]["dst"]["port"] == "8010"
    # 告警缺失目的端口时不覆盖模型输出
    result = _adapt(_payload())
    _ground_endpoints(result, {"dst_ip": ["203.91.37.94"], "dst_port": None})
    assert result["evidence"]["dst"]["port"] == "443"


def test_prefetch_text_marks_failed_lookup():
    from app.tasks.alert_analysis_tasks import _first_ip, _prefetch_text

    assert _prefetch_text({"error": "HTTP 请求失败"}) is None
    assert _prefetch_text(None) is None
    assert _prefetch_text({"banned": False}) == '{"banned": false}'
    assert _first_ip('["183.15.19.88", "203.91.37.94"]') == "183.15.19.88"
    assert _first_ip(["10.0.0.8"]) == "10.0.0.8" and _first_ip("") == ""


# ===== 超时回收 / 手动触发 / 关联告警匹配：SQLite 内存库 =====
def _memory_db():
    """SQLite 内存库：告警表、分析结果表、分析台账运行表、关联日志表。

    分析结果表主键是 BigInteger，SQLite 只有 INTEGER PRIMARY KEY 才会自增，
    所以建表时临时按 INTEGER 建主键，建完即还原（同 test_alert_ops_rules）。
    """
    from sqlalchemy import Integer, create_engine
    from sqlalchemy.orm import sessionmaker
    from app.models.alert_related_log import AlertRelatedLog

    engine = create_engine("sqlite:///:memory:")
    AlertEvent.__table__.create(engine)
    AlertRelatedLog.__table__.create(engine)
    EventAnalysisRun.__table__.create(engine)
    id_col = AlertAgentAnalysis.__table__.c.id
    id_type, id_col.type = id_col.type, Integer()
    try:
        AlertAgentAnalysis.__table__.create(engine)
    finally:
        id_col.type = id_type
    return sessionmaker(bind=engine)()


def _whitelist_rule(name="内网扫描器"):
    return {
        "id": 2, "kind": ops.KIND_WHITELIST, "name": name, "verdict": "",
        "conditions": {"logic": "all", "items": [{"field": "src_ip", "op": "in_cidr", "value": "119.0.0.0/8"}]},
        "scope": "all",
    }


def test_detail_request_failure_keeps_alert_for_next_round():
    """某批详情请求失败时不写缺失占位记录；只有接口调用成功但未返回的告警才写。"""
    from app.tasks import xdr_related_log_tasks as xdr

    class _Result:
        def __init__(self, rows):
            self._rows = rows

        def fetchall(self):
            return self._rows

    class _StubDb:
        def __init__(self):
            self.added = []

        def execute(self, *_args, **_kwargs):
            return _Result([(index, f"uuid-{index}", "", "") for index in range(4)])

        def begin_nested(self):
            return contextlib.nullcontext()

        def add(self, row):
            self.added.append(row)

        def commit(self):
            pass

        def close(self):
            pass

    db = _StubDb()
    batches = []

    def fetch(_device, uuids):
        batches.append(list(uuids))
        return None if "uuid-0" in uuids else {}

    with patch.object(xdr, "SessionLocal", lambda: db), \
            patch.object(xdr, "BATCH_SIZE", 2), \
            patch.object(xdr, "_xdr_device", lambda _db: object()), \
            patch.object(xdr, "_fetch_details", fetch):
        result = xdr.enrich_xdr_alert_context()

    assert batches == [["uuid-0", "uuid-1"], ["uuid-2", "uuid-3"]]
    assert [row.alert_uuid for row in db.added] == ["uuid-2", "uuid-3"]
    assert {row.log_type for row in db.added} == {"xdr_alert_detail_missing"}
    assert result == {"pending": 4, "logs": 0, "geo": 0}


def test_whitelist_result_depends_on_whitelist_applied():
    from app.tasks.alert_analysis_tasks import _build_whitelist_result

    alert = SimpleNamespace(
        risk_level_name="低危", src_ip='["119.147.163.9"]', dst_ip='["61.144.227.33"]', host_ip="",
        src_port="50034", dst_port="8010", alert_name="A", direction_name="外到内",
        src_region_name="", dst_region_name="", deal_status=70, deal_status_name="处置中",
    )
    rule = _whitelist_rule()
    applied = _build_whitelist_result(alert, rule, True)
    # 已自动加白：沿用原有结论
    assert applied == ops.build_rule_result(rule, alert)
    assert "已自动加白，无需处置" in applied["headline"]

    not_applied = _build_whitelist_result(alert, rule, False)
    assert "未自动加白" in not_applied["headline"]
    assert "处置中" in not_applied["headline"] and "处置中" in not_applied["summary"]
    # 结论结构与研判结论不变，仅加白相关的说明不同
    assert not_applied.keys() == applied.keys()
    assert not_applied["rule_applied"] == applied["rule_applied"]
    assert not_applied["verdict"] == applied["verdict"] == "命中告警白名单"
    assert not_applied["sections"][0]["content"].startswith(not_applied["narrative"])
    for text in (
        not_applied["headline"], not_applied["narrative"], not_applied["summary"],
        not_applied["recommendation"], not_applied["evidence"]["ban_status"],
    ):
        assert "已自动加白" not in text and "未自动加白" in text

    manual = _build_whitelist_result(alert, rule, False, manual=True)
    assert "手动重新分析" in manual["headline"] and "不改变处置状态" in manual["headline"]
    assert "处置中" in manual["summary"]

    # 处置状态名为空（未知默认值）时按状态码说明
    unknown = SimpleNamespace(**{**vars(alert), "deal_status": -1, "deal_status_name": ""})
    assert "处置状态 -1" in _build_whitelist_result(unknown, rule, False)["headline"]


def test_manual_rerun_never_applies_whitelist():
    """手动重新分析只生成结论、不改写处置状态；仅告警入库触发的分析会自动加白。"""
    from app.tasks import alert_analysis_tasks as tasks

    rule = _whitelist_rule()

    def run(trigger_source):
        db = _memory_db()
        db.add(AlertEvent(
            id=1, uuid="u1", alert_name="A", src_ip='["119.147.163.9"]',
            dst_ip='["61.144.227.33"]', deal_status=0, deal_status_name="未处置",
        ))
        db.commit()
        with patch.object(tasks, "SessionLocal", lambda: db), \
                patch.object(ops, "match_alert", lambda _db, _alert: rule), \
                patch.object(ops, "apply_whitelist", return_value=True) as apply:
            result = tasks.analyze_alert_comprehensive(1, trigger_source=trigger_source)
        row = db.query(AlertAgentAnalysis).filter(AlertAgentAnalysis.alert_id == 1).first()
        return result, apply.call_count, row

    result, applied, row = run("manual")
    assert result["status"] == "success" and result["rule_applied"] == ops.KIND_WHITELIST
    assert applied == 0
    assert "手动重新分析" in row.result["headline"] and "已自动加白" not in row.result["headline"]

    result, applied, row = run("alert_ingested")
    assert applied == 1
    assert "已自动加白，无需处置" in row.result["headline"]


def test_trigger_analysis_marks_row_pending_before_enqueue():
    from app.api.v1 import alerts as api
    from app.tasks import alert_analysis_tasks as tasks

    db = _memory_db()
    db.add(AlertEvent(id=1, uuid="u1", alert_name="A"))
    db.commit()
    queued = []
    with patch.object(
        tasks.analyze_alert_comprehensive, "delay",
        side_effect=lambda *args, **kwargs: queued.append((args, kwargs)),
    ):
        assert api.trigger_alert_agent_analysis(1, db) == {"status": "queued", "alert_id": 1}
        row = db.query(AlertAgentAnalysis).filter(AlertAgentAnalysis.alert_id == 1).first()
        assert row.status == "pending" and row.trigger_source == "manual" and row.finished_at is None

        # 排队中且未超时：不重复投递，返回当前状态
        assert api.trigger_alert_agent_analysis(1, db) == {"status": "pending", "alert_id": 1}
        # 分析中且未超时：同样不重复投递
        row.status, row.started_at = "running", beijing_now()
        db.commit()
        assert api.trigger_alert_agent_analysis(1, db) == {"status": "running", "alert_id": 1}
        assert len(queued) == 1

        # 上次分析失败：清空旧结论后重新投递
        row.status, row.result, row.error_msg = "failed", {"headline": "旧结论"}, "分析失败"
        db.commit()
        assert api.trigger_alert_agent_analysis(1, db) == {"status": "queued", "alert_id": 1}
        assert row.status == "pending" and row.result is None and row.error_msg is None

        # 分析超时中断的记录：重新置为排队中并重新投递
        row.status = "running"
        row.started_at = row.updated_at = beijing_now() - timedelta(minutes=30)
        db.commit()
        assert api.trigger_alert_agent_analysis(1, db) == {"status": "queued", "alert_id": 1}
    assert queued == [((1,), {"trigger_source": "manual"})] * 3
    # 排队中的记录不会被分析任务当作「已完成」；触发接口本身不创建台账运行
    with patch.object(tasks, "SessionLocal", lambda: db), \
            patch.object(ops, "match_alert", lambda _db, _alert: _whitelist_rule()):
        result = tasks.analyze_alert_comprehensive(1, trigger_source="manual")
    assert result["status"] == "success"
    assert db.query(AlertAgentAnalysis).filter(AlertAgentAnalysis.alert_id == 1).first().status == "success"
    assert db.query(EventAnalysisRun).count() == 0


def test_interrupted_running_analysis_is_taken_over():
    """分析中超过任务硬超时仍未写回结论的记录视为中断：接管重跑，即使仍在去重窗口内。"""
    from app.tasks import alert_analysis_tasks as tasks

    rule = _whitelist_rule()

    def run(started_at):
        db = _memory_db()
        db.add(AlertEvent(id=1, uuid="u1", alert_name="A"))
        db.add(AlertAgentAnalysis(alert_id=1, status="running", started_at=started_at, run_id="run-stale"))
        db.commit()
        with patch.object(tasks, "SessionLocal", lambda: db), \
                patch.object(tasks.settings, "ALERT_ANALYSIS_DEDUP_MINUTES", 60), \
                patch.object(ops, "match_alert", lambda _db, _alert: rule), \
                patch.object(ops, "apply_whitelist", return_value=True) as apply, \
                patch.object(tasks, "_finish_interrupted_run") as finish:
            result = tasks.analyze_alert_comprehensive(1, trigger_source="manual")
        return result, apply.call_count, finish.call_args_list

    now = beijing_now()
    # 仍在运行中的分析不重复执行
    result, applied, finished = run(now - timedelta(minutes=1))
    assert result == {"status": "skipped", "reason": "running", "alert_id": 1}
    assert applied == 0 and finished == []

    # 超时中断：接管重跑并收尾被中断的运行（手动重跑不改处置状态）
    result, applied, finished = run(now - timedelta(minutes=30))
    assert result["status"] == "success" and applied == 0
    assert [item.args[0] for item in finished] == ["run-stale"]


def test_sweep_marks_interrupted_analyses_failed():
    """回收超时的排队中/分析中记录并收尾台账运行；未超时及已有结论的记录不受影响。"""
    from app.tasks import alert_analysis_tasks as tasks

    db = _memory_db()
    now = beijing_now()
    db.add_all([
        AlertAgentAnalysis(alert_id=1, status="running", started_at=now - timedelta(minutes=30), run_id="run-stale"),
        AlertAgentAnalysis(alert_id=2, status="running", started_at=now - timedelta(minutes=1)),
        AlertAgentAnalysis(
            alert_id=3, status="pending",
            created_at=now - timedelta(hours=2), updated_at=now - timedelta(minutes=30),
        ),
        AlertAgentAnalysis(alert_id=4, status="pending", created_at=now - timedelta(minutes=1)),
        AlertAgentAnalysis(
            alert_id=5, status="pending",
            created_at=now - timedelta(minutes=1), updated_at=now - timedelta(minutes=1),
        ),
        AlertAgentAnalysis(
            alert_id=6, status="running", started_at=now - timedelta(minutes=30), run_id="run-done",
        ),
        AlertAgentAnalysis(
            alert_id=7, status="success",
            started_at=now - timedelta(days=1), finished_at=now - timedelta(days=1),
        ),
    ])
    db.add_all([
        EventAnalysisRun(run_id="run-stale", event_id=1, status="running"),
        EventAnalysisRun(run_id="run-done", event_id=6, status="success"),
    ])
    db.commit()
    with patch.object(tasks, "SessionLocal", lambda: db), patch.object(tasks, "finish_run") as finish:
        assert tasks.sweep_stale_alert_analyses() == {"swept": 3}

    statuses = {row.alert_id: row.status for row in db.query(AlertAgentAnalysis).all()}
    assert statuses == {
        1: "failed", 2: "running", 3: "failed", 4: "pending", 5: "pending", 6: "failed", 7: "success",
    }
    swept = db.query(AlertAgentAnalysis).filter(AlertAgentAnalysis.status == "failed").all()
    assert all(row.error_msg == tasks.STALE_RUN_ERROR and row.finished_at for row in swept)
    # 仅收尾仍为 running 的台账运行，不覆盖已有结论的运行
    finish.assert_called_once_with("run-stale", status="failed", error=tasks.STALE_RUN_ERROR)


def test_related_alerts_match_whole_address_only():
    from app.tasks.alert_analysis_tasks import _collect_related_alerts

    db = _memory_db()
    now = beijing_now()
    specs = [
        (1, '["10.0.0.1"]', ""),              # 当前告警自身
        (2, '["10.0.0.10"]', ""),             # 前缀相同的其他地址，不计入
        (3, '["10.0.0.1", "10.0.0.2"]', ""),  # 数组元素匹配
        (4, "10.0.0.1", ""),                  # 单个普通值匹配
        (5, "", '["10.0.0.1"]'),              # 主机地址匹配
        (6, '["210.0.0.1"]', ""),             # 包含该地址的更长地址，不计入
    ]
    for alert_id, dst_ip, host_ip in specs:
        db.add(AlertEvent(
            id=alert_id, uuid=f"u{alert_id}", alert_name=f"A{alert_id}",
            dst_ip=dst_ip, host_ip=host_ip, occur_timestamp=now,
            risk_level=2, risk_level_name="低危",
        ))
    db.commit()

    items, total = _collect_related_alerts(db, 1, {"dst_ip": ["10.0.0.1"]})
    assert total == 3
    assert sorted(item["alert_name"] for item in items) == ["A3", "A4", "A5"]


def test_ip_regions_batch_lookup_keeps_single_lookup_precedence():
    from app.api.v1 import alerts as api

    class _Record:
        def __init__(self, library_type, ip_start, ip_end, **fields):
            self.library_type, self.ip_start, self.ip_end = library_type, ip_start, ip_end
            self._fields = fields

        def to_dict(self):
            return {
                "library_type": self.library_type, "ip_start": self.ip_start,
                "ip_end": self.ip_end, **self._fields,
            }

    class _Query:
        def __init__(self, rows):
            self._rows = rows

        def filter(self, *_args):
            return self

        def order_by(self, *_args):
            return self

        def all(self):
            return list(self._rows)

    class _StubDb:
        def __init__(self, rows):
            self._rows = rows
            self.queried = []

        def query(self, model):
            self.queried.append(model.__tablename__)
            return _Query(self._rows.get(model.__tablename__, []))

    db = _StubDb({
        "ip_lib_geo_cn": [_Record("geo_cn", 100, 200, province="广东", city="深圳")],
        "ip_lib_holder_cn": [_Record("holder_cn", 0, 300, country_geo="中国", province="广东")],
        "ip_lib_overseas": [_Record("overseas", 300, 400, country_geo="美国")],
        "ip_lib_cloud_cn": [_Record("cloud_cn", 0, 1000)],
    })
    regions = api._lookup_ip_regions(db, ["0.0.0.150", "0.0.1.94", "0.0.0.99", "not-an-ip", "0.0.0.150"])
    # 地址库优先级与逐个点查一致：国内运营商地理库 > 注册持有者库 > 境外库 > 云服务库
    assert regions == {"0.0.0.150": "中国 广东 深圳", "0.0.1.94": "美国", "0.0.0.99": "中国 广东"}
    # 每个地址库只查询一次，而不是每个地址各查一次
    assert len(db.queried) == 5 == len(set(db.queried))


def test_attach_ip_context_batches_uncached_regions():
    """一次请求内缓存未命中的地址只做一次批量查询，命中进程内缓存的地址不再查询。"""
    from app.api.v1 import alerts as api

    rows = [
        SimpleNamespace(src_ip='["1.1.1.1"]', dst_ip='["2.2.2.2"]', relate_asset_name="", relate_asset_ip=""),
        SimpleNamespace(src_ip='["1.1.1.1"]', dst_ip="3.3.3.3", relate_asset_name="", relate_asset_ip=""),
    ]
    items = [{}, {}]
    lookups = []
    cache = api._IP_REGION_CACHE
    cache.clear()
    try:
        with patch("app.core.asset_index_cache.ensure_asset_index", lambda _db: {"single": {}}), \
                patch.object(api, "_lookup_ip_regions", side_effect=lambda _db, ips: (
                    lookups.append(list(ips)) or {"1.1.1.1": "中国"}
                )):
            api._attach_ip_context(None, rows, items)
            api._attach_ip_context(None, rows, items)
    finally:
        cache.clear()
    # 三条未匹配资产的地址只做一次批量查询，第二次请求全部命中缓存
    assert lookups == [["1.1.1.1", "2.2.2.2", "3.3.3.3"]]
    for item in items:
        assert [(info["ip"], info["region"]) for info in item["src_ip_info"]] == [("1.1.1.1", "中国")]
    assert [(info["ip"], info["region"]) for info in items[0]["dst_ip_info"]] == [("2.2.2.2", "")]
    assert [(info["ip"], info["region"]) for info in items[1]["dst_ip_info"]] == [("3.3.3.3", "")]


def test_token_estimate_weights_cjk_higher():
    from app.agent.hermes.budget import analysis_budget, estimate_messages_tokens, estimate_tokens

    cjk = estimate_tokens("告" * 300)
    other = estimate_tokens("a" * 300)
    assert cjk == 300 and other == 100
    # 工具调用参数计入消息估算
    messages = [
        {"role": "system", "content": "系统"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "q", "arguments": '{"ip": "1.1.1.1"}'}},
        ]},
        {"role": "tool", "tool_call_id": "c1", "content": "x" * 300},
    ]
    assert estimate_messages_tokens(messages) > estimate_tokens("系统") + 100
    budget = analysis_budget()
    assert (budget.default_result_size, budget.turn_budget) == (4000, 8000)


def test_fit_messages_to_budget_trims_oldest_tool_results_first():
    from types import SimpleNamespace

    from app.agent.hermes.budget import estimate_messages_tokens
    from app.agent.hermes.executor import HermesAgentExecutor

    def build():
        messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "告警"}]
        for index in range(4):
            messages.append({
                "role": "tool", "tool_call_id": f"c{index}", "name": "t",
                "content": "数据" * 3000,
            })
        return messages

    scoped = SimpleNamespace(messages=build(), _context_token_budget=9000, _context_trimmed_chars=0)
    assert estimate_messages_tokens(scoped.messages) > 9000
    trimmed = HermesAgentExecutor._fit_messages_to_budget(scoped)
    assert trimmed > 0
    assert estimate_messages_tokens(scoped.messages) <= 9000
    # 最旧的先压缩，最近一条工具结果保持完整
    assert "已压缩" in scoped.messages[2]["content"]
    assert scoped.messages[-1]["content"] == "数据" * 3000
    assert scoped._context_trimmed_chars == trimmed

    unlimited = SimpleNamespace(messages=build(), _context_token_budget=None, _context_trimmed_chars=0)
    assert HermesAgentExecutor._fit_messages_to_budget(unlimited) == 0
    assert HermesAgentExecutor._fit_messages_to_budget(unlimited, force=True) > 0
    assert unlimited.messages[-1]["content"] != "数据" * 3000


def test_context_overflow_recovers_only_once():
    from types import MethodType, SimpleNamespace

    from app.agent.hermes.executor import HermesAgentExecutor

    executor = SimpleNamespace(
        messages=[{"role": "tool", "tool_call_id": "c", "content": "x" * 5000}],
        _context_token_budget=None, _context_trimmed_chars=0, _context_overflow_retries=0,
        _log=lambda *_args: None,
    )
    executor._fit_messages_to_budget = MethodType(
        HermesAgentExecutor._fit_messages_to_budget, executor,
    )
    assert HermesAgentExecutor._try_recover_context_overflow(executor) is True
    assert HermesAgentExecutor._try_recover_context_overflow(executor) is False


def test_before_llm_middleware_rewrites_messages_for_requests():
    from types import MethodType, SimpleNamespace

    from app.agent.hermes.executor import HermesAgentExecutor

    class _Registry:
        def invoke_before_llm_call(self, request, _ctx):
            # 模拟脱敏中间件：返回改写后的新列表，不修改原消息
            request.messages = [
                {**m, "content": f"[redacted]{m.get('content')}"} for m in request.messages
            ]
            return None

    raw = [{"role": "user", "content": "secret"}]
    executor = SimpleNamespace(
        messages=raw, middleware_registry=_Registry(), middleware_ctx=object(),
        agent=SimpleNamespace(model_config_id=None),
    )
    executor._apply_before_llm = MethodType(HermesAgentExecutor._apply_before_llm, executor)

    sent = executor._apply_before_llm()
    assert sent[0]["content"] == "[redacted]secret"
    assert raw[0]["content"] == "secret"
    assert executor._apply_before_llm() is not raw


def test_context_breakdown_reports_each_source():
    from app.tasks.alert_analysis_tasks import _context_breakdown

    breakdown = _context_breakdown(
        {
            "alert": {"src_ip": "1.1.1.1"},
            "related_logs": [{"payload_excerpt": "{}"}],
            "prefetched": {"ban": {"src": None}},
        },
        "你是分析助手",
    )
    assert set(breakdown["sections"]) == {"alert", "related_logs", "prefetched", "system_prompt"}
    # 总量只统计输入上下文与系统提示词，各来源分项之和与之相等
    assert breakdown["chars"] == sum(item["chars"] for item in breakdown["sections"].values())
    assert breakdown["est_tokens"] == sum(item["est_tokens"] for item in breakdown["sections"].values())


def test_health_thresholds_flag_slow_and_failing_runs():
    from app.core.alert_analysis_metrics import evaluate_thresholds

    healthy = {
        "finished": 10, "failed": 0, "fail_rate": 0.0, "avg_llm_calls": 1.0,
        "llm_ms": {"p95": 60_000},
    }
    assert evaluate_thresholds(healthy, {"gate_usage": 0.5}) == []

    degraded = {
        "finished": 10, "failed": 2, "fail_rate": 0.2, "avg_llm_calls": 3.0,
        "llm_ms": {"p95": 150_000},
    }
    metrics = sorted(
        item["metric"]
        for item in evaluate_thresholds(degraded, {"gate_usage": 1.0, "queue_backlog": 3})
    )
    assert metrics == ["avg_llm_calls", "fail_rate", "gate_usage", "p95_llm_ms"]

    # 名额占满但队列没有积压属于正常满载，不触发并发告警
    full_no_backlog = {
        "finished": 10, "failed": 0, "fail_rate": 0.0, "avg_llm_calls": 1.0,
        "llm_ms": {"p95": 60_000},
    }
    assert evaluate_thresholds(full_no_backlog, {"gate_usage": 1.0, "queue_backlog": 0}) == []

    # 样本过少时不评估耗时与失败率，避免误报
    small = {**degraded, "finished": 2}
    assert evaluate_thresholds(small, {"gate_usage": 0.0}) == []


def test_model_call_timer_records_usage_and_timing(monkeypatch):
    from app.core import model_call_monitor as monitor

    captured = {}

    def fake_record(**kwargs):
        captured.update(kwargs)

    monkeypatch.setattr(monitor, "record_model_call", fake_record)
    with monitor.ModelCallTimer(model_name="m", trigger_type="alert_analysis") as timer:
        timer.set_usage(input_tokens=1200, output_tokens=300, total_tokens=1500)
        timer.set_timing(first_token_ms=800, finish_reason="stop", attempt=2, context_tokens_est=1100)
    assert captured["status"] == "success"
    assert (captured["input_tokens"], captured["output_tokens"]) == (1200, 300)
    assert (captured["first_token_ms"], captured["finish_reason"]) == (800, "stop")
    assert (captured["attempt"], captured["context_tokens_est"]) == (2, 1100)
    assert captured["trigger_type"] == "alert_analysis"
