# -*- coding: utf-8 -*-
"""告警综合分析任务（安全GPT分析）。

告警入库后由 ``publish_alert_ingested`` 投递，异步调用「告警综合分析智能体」，
聚合告警字段、资产、威胁情报、封禁/白名单状态与 XDR 关联日志，输出
结构化分析结果并写入 ``alert_agent_analyses``。

设计要点：
- 只读分析，不触发任何封禁/处置动作；
- 执行前置条件：GPT 分析必须在关联日志获取动作触发后才启动，日志未就绪时先触发
  获取动作（``fetch_alert_related_log``），日志返回即立即分析；超过等待阈值
  （``ALERT_ANALYSIS_LOG_WAIT_SECONDS``）无论日志是否完整都自动开始分析，流程不会阻塞；
- 分析结果标注本次分析所基于的日志获取状态（完整获取/部分获取/超时未获取）；
- 分析过程中有新日志落库时，追加到分析上下文做一次增量补充分析；
- running/success 去重，避免自动投递与手动重跑重复消耗 token；
- 所有异常只落失败状态，不向 Celery 抛出，避免无限重试。
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime, timedelta
from typing import Any

import ipaddress
import random
import uuid

from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import and_, func, or_
from sqlalchemy.exc import IntegrityError

from app.config import settings
from app.core.alert_analyst.prompt import OUTPUT_CONTRACT
from app.core.analysis_ledger import finish_run, start_run
from app.core.celery_app import celery_app
from app.core.timezone import beijing_now
from app.database import LinkageSessionLocal, SessionLocal, close_db_session
from app.models.alert_agent_analysis import AlertAgentAnalysis
from app.models.alert_event import AlertEvent
from app.models.alert_related_log import AlertRelatedLog
from app.models.llm_config import LLMConfig
from app.platform.agent_runtime import (
    OUTPUT_MODE_ALERT_COMPREHENSIVE,
    invoke_agent,
    resolve_runtime_user,
)
from app.tasks.xdr_related_log_tasks import (
    XDR_DEVICE_TYPE,
    ensure_alert_related_log,
    fetch_alert_related_log,
    query_detail_logs,
)

logger = logging.getLogger(__name__)

# 单次分析的时间上限：覆盖 Celery 全局 300/360 秒。模型单次调用在网关繁忙时可达 5-8 分钟，
# 沿用全局上限会把仍能返回结论的分析判成超时
ANALYSIS_SOFT_TIME_LIMIT = 900
ANALYSIS_HARD_TIME_LIMIT = 960
# 同时调用大模型的分析数上限：模型网关并发越高单次调用越慢（并发 1 时中位 76 秒，并发 4 时 209 秒），
# 总吞吐在并发 2 后不再增长，超过只会把分析拖向超时
ANALYSIS_MAX_CONCURRENCY = 2
# 未取得并发名额时的重投递间隔（秒）
GATE_RETRY_SECONDS = 20
# 排队中记录的回收时间：等待并发名额的积压可能较长，过短会把仍在排队的分析误判为中断
PENDING_STALE_SECONDS = 1800

MAX_ATTEMPTS = 2
RETRY_DELAY_SECONDS = 2
# 增量补充分析的启动预算（毫秒）：主分析已耗时过长时不再追加，避免触发任务超时
INCREMENTAL_TIME_BUDGET_MS = 150_000
GATE_KEY = "soar:alert_analysis:llm_gate"

# 分析中/排队中记录的回收阈值 = 任务硬超时 + 安全余量：
# 超过阈值仍未写回结论，说明执行该次分析的 worker 已中断（重启/被强制结束）
STALE_RUN_MARGIN_SECONDS = 120
STALE_RUN_ERROR = "分析任务已中断（后台任务重启或被强制结束，未返回分析结论），请重新分析"

# 关联日志获取状态（标注在分析结果的 related_log_status 中，便于追溯）
LOG_STATUS_COMPLETE = "complete"
LOG_STATUS_PARTIAL = "partial"
LOG_STATUS_TIMEOUT = "timeout"
LOG_STATUS_NOT_REQUIRED = "not_required"
LOG_STATUS_LABELS = {
    LOG_STATUS_COMPLETE: "完整获取",
    LOG_STATUS_PARTIAL: "部分获取",
    LOG_STATUS_TIMEOUT: "超时未获取",
    LOG_STATUS_NOT_REQUIRED: "无需获取",
}
# 日志报文证据字段：详情已获取但缺少全部证据字段时，视为只取到部分日志
_LOG_EVIDENCE_FIELDS = ("requestHead", "requestBody", "responseHead", "responseBody", "packetData")

# 关联日志送入模型的字段白名单（XDR getAlertInfo 的常见键）
_LOG_FIELDS = (
    "logIds", "traceBackId", "requestHead", "requestBody", "responseHead",
    "responseBody", "packetData", "gptResult", "srcIpInfos", "dstIpInfos",
    "srcIp", "dstIp", "srcPort", "dstPort", "protocol", "direction",
    "alertName", "ruleName", "occurTime", "threatInfo", "attackResult",
)
_LOG_ITEM_MAX_CHARS = 12000
_LOG_TOTAL_MAX_CHARS = 24000
_MAX_LOGS = 3

# 同资产关联告警：目的资产近 24 小时内的其他告警，用于判断资产是否被持续尝试
RELATED_ALERT_WINDOW_HOURS = 24
RELATED_ALERT_MAX = 20
# 分析前代查取证结果：并行调用只读工具，结果随上下文下发，失败项为 null 由模型自行补查
PREFETCH_TIMEOUT_SECONDS = 25
PREFETCH_RESULT_MAX_CHARS = 6000
PREFETCH_BAN_TOOL = "query_banned_ip"
PREFETCH_WHITELIST_TOOL = "check_whitelist"
PREFETCH_THREAT_WEB_TOOL = "get_threat_互联网_知道创宇ip_analysis"
PREFETCH_THREAT_INNER_TOOL = "get_threat_内网"
_PREFETCH_DB_TOOLS = (
    PREFETCH_BAN_TOOL, PREFETCH_WHITELIST_TOOL,
    PREFETCH_THREAT_WEB_TOOL, PREFETCH_THREAT_INNER_TOOL,
)

_ALERT_FIELDS = (
    "alert_name", "risk_level", "risk_level_name", "severity", "confidence",
    "threat_class", "threat_type", "threat_sub_type", "occur_timestamp",
    "src_ip", "src_port", "dst_ip", "dst_port", "direction", "direction_name",
    "protocol", "stage_name", "attack_state_name", "host_ip",
    "src_ip_tag_name", "src_region_name", "dst_region_name",
    "src_country", "src_province", "risk_tag", "attck_technique",
    "device_type", "relate_asset_type_name", "relate_asset_name",
    "relate_asset_ip", "src_asset_id", "dst_asset_id", "description",
    "recommendation", "deal_status_name", "xdr_alert_id", "aggregation_count",
    # 应用层标准字段（URL / 域名 / 请求方法等，报文正文走关联日志）
    "url", "domain", "http_method", "http_status", "referer", "user_agent",
    "file_name", "virus_name",
)


def _json_load(raw: Any) -> Any:
    if isinstance(raw, (dict, list)):
        return raw
    if isinstance(raw, str) and raw:
        try:
            return json.loads(raw)
        except (TypeError, ValueError):
            return raw
    return raw


def _extract_log_payload(payload: Any) -> Any:
    """从 XDR 详情中提取分析需要的日志证据字段。"""
    if not isinstance(payload, dict):
        return payload
    picked = {
        key: payload.get(key)
        for key in _LOG_FIELDS
        if payload.get(key) not in (None, "", [], {})
    }
    return picked or payload


def _build_related_logs(logs: list[AlertRelatedLog]) -> list[dict]:
    """按单条/总长限制构建关联日志摘录。"""
    items: list[dict] = []
    total = 0
    for log in logs[:_MAX_LOGS]:
        payload = _extract_log_payload(_json_load(log.payload))
        try:
            text = json.dumps(payload, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            text = str(payload)
        if len(text) > _LOG_ITEM_MAX_CHARS:
            text = text[:_LOG_ITEM_MAX_CHARS] + "…（已截断）"
        if total + len(text) > _LOG_TOTAL_MAX_CHARS:
            break
        items.append({
            "log_id": log.log_id or "",
            "log_type": log.log_type or "",
            "payload_excerpt": text,
        })
        total += len(text)
    return items


def _log_fetch_applicable(alert: AlertEvent) -> bool:
    """告警是否存在关联日志获取动作（仅 XDR 告警需要联动设备拉取详情）。"""
    uuid = str(getattr(alert, "uuid", "") or "").strip()
    return bool(uuid) and str(getattr(alert, "device_type", "") or "") == XDR_DEVICE_TYPE


def _resolve_log_status(applicable: bool, logs: list[AlertRelatedLog]) -> str:
    """判定本次分析所基于的日志获取状态。"""
    if not logs:
        return LOG_STATUS_TIMEOUT if applicable else LOG_STATUS_NOT_REQUIRED
    for log in logs:
        payload = _json_load(log.payload)
        if isinstance(payload, dict) and any(
            payload.get(field) not in (None, "", [], {}) for field in _LOG_EVIDENCE_FIELDS
        ):
            return LOG_STATUS_COMPLETE
    return LOG_STATUS_PARTIAL


def _collect_alert_fields(alert: AlertEvent) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    for name in _ALERT_FIELDS:
        value = getattr(alert, name, None)
        if name in ("description", "recommendation") and value:
            value = str(value)[:800]
        if name in ("src_ip", "dst_ip", "host_ip", "risk_tag", "attck_technique"):
            value = _json_load(value)
        if name == "occur_timestamp" and value is not None and hasattr(value, "isoformat"):
            value = value.isoformat(sep=" ")
        fields[name] = value
    return fields


def _first_ip(raw: Any) -> str:
    """src_ip/dst_ip（数组或 JSON 数组字符串）取首个 IP。"""
    if isinstance(raw, str) and raw.strip().startswith("["):
        raw = _json_load(raw)
    if isinstance(raw, (list, tuple)):
        return str(next((item for item in raw if item), "") or "").strip()
    return str(raw or "").strip()


def _is_private_ip(ip: str) -> bool:
    try:
        return ipaddress.ip_address(ip).is_private
    except ValueError:
        return False


def _prefetch_text(value: Any) -> str | None:
    """工具返回值 → 送入模型的 JSON 文本；失败或空值返回 None（表示该项未取到）。"""
    if value is None or (isinstance(value, dict) and value.get("error")):
        return None
    try:
        text = json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        text = str(value)
    if len(text) > PREFETCH_RESULT_MAX_CHARS:
        text = text[:PREFETCH_RESULT_MAX_CHARS] + "…（已截断）"
    return text


async def _timed(coro, timeout: float) -> Any:
    """带超时执行协程；超时或异常统一返回 error 结构，不中断其他查询。"""
    try:
        return await asyncio.wait_for(coro, timeout)
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {exc}"[:300]}


async def _prefetch_evidence(ips: dict[str, str]) -> dict:
    """分析前并行代查封禁、白名单、资产与威胁情报。

    结果写入分析上下文的 prefetched 供模型直接引用，免去模型逐个调用工具的
    多轮往返；查询失败或超时的项为 None，由模型按需自行补查。
    """
    from app.agent.tool_builders import _build_asset_tool
    from app.core.tool_runner import run_tool
    from app.models.tool import Tool

    db = LinkageSessionLocal()
    try:
        tools = {
            tool.name: tool
            for tool in db.query(Tool).filter(
                Tool.name.in_(_PREFETCH_DB_TOOLS), Tool.enabled.is_(True)
            ).all()
        }
        targets = {side: ip for side, ip in ips.items() if ip}
        jobs: dict[str, Any] = {}
        for side, ip in targets.items():
            if PREFETCH_BAN_TOOL in tools:
                jobs[f"ban.{side}"] = run_tool(tools[PREFETCH_BAN_TOOL], {"ip": ip})
            if PREFETCH_WHITELIST_TOOL in tools:
                jobs[f"whitelist.{side}"] = run_tool(tools[PREFETCH_WHITELIST_TOOL], {"ip": ip})
            threat_tool = tools.get(
                PREFETCH_THREAT_INNER_TOOL if _is_private_ip(ip) else PREFETCH_THREAT_WEB_TOOL
            )
            if threat_tool is not None:
                jobs[f"threat_intel.{side}"] = run_tool(threat_tool, {"ip": ip})
        asset_tool = _build_asset_tool()
        if asset_tool is not None and targets:
            jobs["assets"] = asset_tool.coroutine(keyword=",".join(targets.values()))
        if not jobs:
            return {}
        keys = list(jobs)
        outcomes = await asyncio.gather(
            *(_timed(jobs[key], PREFETCH_TIMEOUT_SECONDS) for key in keys)
        )
    except Exception:  # noqa: BLE001
        logger.warning("告警综合分析取证预取失败，改由模型自行取证", exc_info=True)
        return {}
    finally:
        close_db_session(db)

    prefetched: dict[str, Any] = {}
    for key, outcome in zip(keys, outcomes):
        section, _, side = key.partition(".")
        if isinstance(outcome, dict) and "result" in outcome:
            outcome = outcome["result"]
        text = _prefetch_text(outcome)
        if side:
            prefetched.setdefault(section, {})[side] = text
        else:
            prefetched[section] = text
    return prefetched


def _collect_related_alerts(db, alert_id: int, alert_fields: dict[str, Any]) -> tuple[list[dict], int]:
    """目的资产近 24 小时内的其他告警（最多 RELATED_ALERT_MAX 条）及其总数。"""
    ip = _first_ip(alert_fields.get("dst_ip")) or _first_ip(alert_fields.get("host_ip"))
    if not ip:
        return [], 0
    # 按完整地址匹配：地址字段落库为 JSON 数组字符串（或单个普通值），只匹配
    # 「等于该地址」或「数组中带引号的该地址元素」，前缀相同的其他地址不计入
    address_hit = or_(*[
        condition
        for column in (AlertEvent.dst_ip, AlertEvent.host_ip)
        for condition in (column == ip, column.like(f'%"{ip}"%'))
    ])
    # 按发生时间筛选：同一告警再次发生时只更新原记录，created_at 仍是首次入库时间
    occurred = func.coalesce(AlertEvent.occur_timestamp, AlertEvent.created_at)
    query = (
        db.query(AlertEvent, AlertAgentAnalysis.result)
        .outerjoin(AlertAgentAnalysis, AlertAgentAnalysis.alert_id == AlertEvent.id)
        .filter(
            AlertEvent.id != alert_id,
            occurred >= beijing_now() - timedelta(hours=RELATED_ALERT_WINDOW_HOURS),
            address_hit,
        )
    )
    total = query.count()
    rows = query.order_by(AlertEvent.occur_timestamp.desc(), AlertEvent.id.desc()).limit(RELATED_ALERT_MAX).all()
    items = []
    for row, result in rows:
        occurred = row.occur_timestamp or row.created_at
        items.append({
            "time": occurred.strftime("%Y-%m-%d %H:%M:%S") if occurred else "",
            "src_ip": _first_ip(row.src_ip),
            "alert_name": row.alert_name or "",
            "risk_level": row.risk_level_name or "",
            "verdict": result.get("verdict", "") if isinstance(result, dict) else "",
        })
    return items, total


def _ground_endpoints(result: dict, alert_fields: dict[str, Any]) -> None:
    """举证中的源/目的 IP 与端口以告警记录为准（模型可能改写或混用报文中的其他地址）。"""
    evidence = result.get("evidence")
    if not isinstance(evidence, dict):
        return
    for side in ("src", "dst"):
        node = evidence.get(side)
        if not isinstance(node, dict):
            continue
        ip = _first_ip(alert_fields.get(f"{side}_ip"))
        port = alert_fields.get(f"{side}_port")
        if ip:
            node["ip"] = ip
        if port not in (None, ""):
            node["port"] = str(port)


def _build_alert_context(
    alert_fields: dict[str, Any],
    logs: list[AlertRelatedLog],
    log_status: str,
    previous_result: dict | None = None,
    prefetched: dict | None = None,
    related_alerts: list[dict] | None = None,
    related_alert_count: int = 0,
    experience_rules: list[dict] | None = None,
) -> dict:
    context: dict[str, Any] = {
        "alert": alert_fields,
        "related_logs": _build_related_logs(logs),
        "related_log_count": len(logs),
        "related_log_status": {
            "status": log_status,
            "status_label": LOG_STATUS_LABELS[log_status],
        },
        "related_alerts": related_alerts or [],
        "related_alert_count": related_alert_count,
        "analysis_time": beijing_now().strftime("%Y-%m-%d %H:%M:%S"),
        "output_format": OUTPUT_CONTRACT,
    }
    if prefetched:
        context["prefetched"] = prefetched
    if previous_result is not None:
        # 增量补充分析：携带上一次结论，模型在其基础上复核并输出完整结果
        context["previous_analysis"] = {
            key: value for key, value in previous_result.items() if key != "thinking"
        }
    if experience_rules:
        # 命中当前告警的经验规则（安全专家人工纠正沉淀）
        context["experience_rules"] = experience_rules
    return context


def _get_or_create_row(db, alert_id: int) -> AlertAgentAnalysis:
    row = (
        db.query(AlertAgentAnalysis)
        .filter(AlertAgentAnalysis.alert_id == alert_id)
        .with_for_update()
        .first()
    )
    if row is not None:
        return row
    row = AlertAgentAnalysis(alert_id=alert_id, status="pending")
    db.add(row)
    try:
        db.commit()
        db.refresh(row)
        return row
    except IntegrityError:
        db.rollback()
        return (
            db.query(AlertAgentAnalysis)
            .filter(AlertAgentAnalysis.alert_id == alert_id)
            .with_for_update()
            .first()
        )


def _mark_running(db, row: AlertAgentAnalysis, trigger_source: str) -> None:
    row.status = "running"
    row.trigger_source = trigger_source
    row.started_at = beijing_now()
    row.finished_at = None
    row.error_msg = None
    row.result = None
    row.thinking = None
    row.input_tokens = None
    row.output_tokens = None
    row.duration_ms = None
    db.commit()


def _stale_run_before(now: datetime, status: str = "running") -> datetime:
    """分析中/排队中记录的回收时间点：早于该时间仍停留在该状态即视为已中断。

    分析中按本任务的硬超时计算；排队中的记录可能在等待大模型并发名额，给更长的等待时间。
    """
    if status == "pending":
        return now - timedelta(seconds=PENDING_STALE_SECONDS)
    return now - timedelta(seconds=ANALYSIS_HARD_TIME_LIMIT + STALE_RUN_MARGIN_SECONDS)


def is_interrupted(row: AlertAgentAnalysis, now: datetime) -> bool:
    """分析中/排队中的记录是否已被中断（超过任务硬超时 + 安全余量仍未写回结论）。

    分析中的记录按开始时间判断；排队中的记录尚未开始分析（``started_at`` 为空
    或是上一次分析的时间），按进入排队状态的时间判断。
    """
    if row.status == "running":
        entered_at = row.started_at
    elif row.status == "pending":
        entered_at = row.updated_at or row.created_at
    else:
        return False
    return entered_at is not None and entered_at < _stale_run_before(now, row.status)


def _finish_interrupted_run(run_id: str) -> None:
    """被中断的分析运行在台账中收尾为失败。

    分析记录上的运行号可能是更早一次已写回结论的运行（新一次分析开始后、运行号
    写入前任务被中断），因此只处理仍为 running 的运行，不覆盖已有结论的运行。
    """
    if not run_id:
        return
    from app.models.event_analysis import EventAnalysisRun

    db = SessionLocal()
    try:
        still_running = (
            db.query(EventAnalysisRun.id)
            .filter(EventAnalysisRun.run_id == run_id, EventAnalysisRun.status == "running")
            .first()
        )
    finally:
        close_db_session(db)
    if still_running:
        finish_run(run_id, status="failed", error=STALE_RUN_ERROR)


def queue_manual_analysis(db, alert_id: int) -> tuple[str, bool]:
    """手动触发/重跑分析：分析记录置为排队中并清空上一次结论。

    返回 ``(记录状态, 是否需要投递分析任务)``：记录已在排队中或分析中且未超时
    时不重复处理（避免重复投递），超时中断的记录重新置为排队中；记录不存在时创建。
    不单独提交，由调用方在同一事务内投递分析任务后提交。
    """
    def lock_row() -> AlertAgentAnalysis | None:
        return (
            db.query(AlertAgentAnalysis)
            .filter(AlertAgentAnalysis.alert_id == alert_id)
            .with_for_update()
            .first()
        )

    row = lock_row()
    created = row is None
    if created:
        try:
            row = AlertAgentAnalysis(alert_id=alert_id, status="pending")
            db.add(row)
            db.flush()
        except IntegrityError:
            # 并发触发时另一请求已创建记录：改为锁定并复核该记录
            db.rollback()
            created = False
            row = lock_row()
    if row is None:
        raise RuntimeError("分析记录创建失败")
    if (
        not created
        and row.status in ("pending", "running")
        and not is_interrupted(row, beijing_now())
    ):
        return row.status, False
    row.status = "pending"
    row.trigger_source = "manual"
    row.updated_at = beijing_now()
    row.result = None
    row.thinking = None
    row.error_msg = None
    row.input_tokens = None
    row.output_tokens = None
    row.duration_ms = None
    row.finished_at = None
    return "pending", True


def _update_row(row_id: int, **fields) -> None:
    db = SessionLocal()
    try:
        row = db.query(AlertAgentAnalysis).filter(AlertAgentAnalysis.id == row_id).first()
        if row is None:
            return
        for key, value in fields.items():
            setattr(row, key, value)
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.exception("告警综合分析结果写入失败: row=%s", row_id)
    finally:
        db.close()


def _resolve_model_name(db, agent) -> str:
    try:
        cfg = (
            db.query(LLMConfig)
            .filter(LLMConfig.id == agent.model_config_id)
            .first()
            if getattr(agent, "model_config_id", None)
            else None
        )
        return str(getattr(cfg, "model_name", "") or getattr(cfg, "name", "") or "")[:128]
    except Exception:  # noqa: BLE001
        return ""


def _parse_time(raw: str) -> datetime | None:
    try:
        return datetime.fromisoformat(raw or "")
    except (TypeError, ValueError):
        return None


def _schedule_log_wait(db, alert: AlertEvent, row: AlertAgentAnalysis, trigger_source: str) -> bool:
    """GPT 分析前置条件：关联日志未就绪时先触发获取动作，并登记超时兜底。

    返回 True 表示进入等待、分析尚未开始：日志落库后由获取任务立即触发分析；
    超过等待阈值则由超时兜底任务强制启动分析，不会无限阻塞。
    """
    if query_detail_logs(db, alert.id) or not _log_fetch_applicable(alert):
        return False

    wait_seconds = int(getattr(settings, "ALERT_ANALYSIS_LOG_WAIT_SECONDS", 120) or 120)
    now = beijing_now()
    row.status = "pending"
    row.trigger_source = trigger_source
    row.error_msg = None
    db.commit()

    fetch_alert_related_log.delay(
        alert.id, trigger_source=trigger_source, requested_at=now.isoformat(),
    )
    analyze_alert_comprehensive.apply_async(
        kwargs={
            "alert_id": alert.id,
            "trigger_source": trigger_source,
            "logs_ready": True,
            "scheduled_at": now.isoformat(),
        },
        countdown=wait_seconds,
    )
    logger.info(
        "告警关联日志未就绪，已触发获取动作并登记 %s 秒超时兜底: alert=%s",
        wait_seconds, alert.id,
    )
    return True


def _invoke_with_retry(
    alert_id: int, agent_id: int, alert_context: dict, attempts: int = MAX_ATTEMPTS,
) -> tuple[dict | None, str, int | None, int | None]:
    """调用智能体分析，失败按次数重试。返回 (结果, 最后错误, 输入 token, 输出 token)。"""
    result: dict | None = None
    last_error = ""
    input_tokens = None
    output_tokens = None
    for attempt in range(1, attempts + 1):
        adb = LinkageSessionLocal()
        try:
            invoke_result = asyncio.run(invoke_agent(
                db=adb,
                agent_id=agent_id,
                input=alert_context,
                user=resolve_runtime_user(adb),
                channel="alert_analysis",
                output_mode=OUTPUT_MODE_ALERT_COMPREHENSIVE,
                session_id=f"alert-analysis-{alert_id}",
            ))
            if invoke_result.decision is None:
                raise RuntimeError("智能体未返回结构化分析结论")
            result = invoke_result.decision
            input_tokens = invoke_result.input_tokens
            output_tokens = invoke_result.output_tokens
            last_error = ""
            break
        except SoftTimeLimitExceeded:
            # 任务级软超时：重试只会撞上硬超时，立即结束以保留已有结果
            last_error = "分析超时"
            logger.warning("告警综合分析超时 alert=%s", alert_id)
            break
        except Exception as exc:  # noqa: BLE001
            last_error = str(exc)[:1000]
            logger.warning(
                "告警综合分析失败(第 %d/%d 次) alert=%s: %s",
                attempt, attempts, alert_id, last_error,
            )
            if attempt < attempts:
                time.sleep(RETRY_DELAY_SECONDS)
        finally:
            close_db_session(adb)
    return result, last_error, input_tokens, output_tokens


def _sum_tokens(*values: int | None) -> int | None:
    known = [int(value) for value in values if value]
    return sum(known) if known else None


def _summarize_conclusion(result: dict) -> str:
    return json.dumps(
        {
            "verdict": result.get("verdict"),
            "risk_level": result.get("risk_level"),
            "confidence": result.get("confidence"),
            "summary": result.get("summary"),
        },
        ensure_ascii=False,
    )


# 分析结果中保留的经验规则字段（完整规则在经验规则库中可查）
_RULE_RESULT_KEYS = (
    "id", "name", "library", "library_label", "verdict", "risk_level", "statement", "disposal",
)


def _match_experience_rules(db, alert: AlertEvent) -> list[dict]:
    """匹配当前告警命中的经验规则；匹配失败不影响分析，按无规则继续。"""
    from app.core.alert_correction import match_for_alert

    try:
        return match_for_alert(db, alert)
    except Exception:  # noqa: BLE001
        logger.warning("经验规则匹配失败，按无经验规则继续分析: alert=%s", getattr(alert, "id", None), exc_info=True)
        return []


def _record_experience_rule_hits(
    applied: list[dict], alert_id: int, alert_name: str, run_id: str, gpt_verdict: str, narrative: str = "",
) -> None:
    """记录经验规则调用情况（命中数、GPT 结论是否采纳）；失败只记日志，不影响分析结果。"""
    if not applied:
        return
    from app.core.alert_correction import record_hits

    db = SessionLocal()
    try:
        record_hits(db, applied, alert_id, alert_name, run_id, gpt_verdict, narrative)
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.warning("经验规则调用记录写入失败: alert=%s", alert_id, exc_info=True)
    finally:
        close_db_session(db)


def _build_whitelist_result(alert, ops_rule: dict, applied: bool, manual: bool = False) -> dict:
    """白名单规则命中的结论：按是否实际加白生成说明，结构与 ``build_rule_result`` 一致。

    ``applied`` 为 False 时告警未被自动加白：``manual`` 表示手动重新分析（只生成
    结论，不改变处置状态），否则表示告警当前的处置状态不允许自动加白。
    """
    from app.core.alert_ops_rules import _cond_text, build_rule_result

    result = build_rule_result(ops_rule, alert)
    if applied:
        return result
    name = ops_rule["name"]
    alert_name = getattr(alert, "alert_name", "") or ""
    status = str(getattr(alert, "deal_status_name", "") or "").strip()
    if not status:
        code = getattr(alert, "deal_status", None)
        status = "未知状态" if code is None else f"处置状态 {code}"
    cond = _cond_text(ops_rule["conditions"])
    if manual:
        headline = f"命中告警白名单「{name}」，手动重新分析不改变处置状态，未自动加白"
        narrative = (
            f"告警「{alert_name}」命中告警白名单规则「{name}」；手动重新分析只生成结论，"
            f"不改变告警处置状态（当前为「{status}」），未自动加白，未调用大模型。\n"
            f"规则条件：{cond}。"
        )
        ban_status = f"命中告警白名单「{name}」，手动重新分析不改变告警处置状态（当前为「{status}」），未自动加白。"
        recommendation = "手动重新分析只生成结论，不改变告警处置状态，未自动加白；如需加白，请有处置权限的人员手动将告警处置为已加白。"
        summary = f"告警命中白名单规则「{name}」；手动重新分析不改变处置状态（当前为「{status}」），未自动加白。"
    else:
        headline = f"命中告警白名单「{name}」，告警当前为「{status}」，未自动加白"
        narrative = (
            f"告警「{alert_name}」命中告警白名单规则「{name}」，但告警当前处置状态为「{status}」，"
            f"仅未处置的告警会自动加白，本次未自动加白，未调用大模型。\n"
            f"规则条件：{cond}。"
        )
        ban_status = f"命中告警白名单「{name}」，告警当前处置状态为「{status}」，未自动加白。"
        recommendation = f"该告警命中白名单规则，但当前处置状态为「{status}」，未自动加白；如需加白，请有处置权限的人员手动将告警处置为已加白。"
        summary = f"告警命中白名单规则「{name}」，当前处置状态为「{status}」，未自动加白。"
    result["headline"] = headline
    result["narrative"] = narrative
    result["summary"] = summary
    result["recommendation"] = recommendation
    result["evidence"]["ban_status"] = ban_status
    scope = "全部主机" if ops_rule.get("scope") != "custom" else "自定义主机"
    result["sections"][0]["content"] = f"{narrative}\n生效范围：{scope}。"
    return result


def _gate_client():
    """并发名额使用 Celery broker 所在的 Redis，各 worker 进程共用。"""
    import redis

    return redis.Redis.from_url(settings.CELERY_BROKER_URL)


def _acquire_gate_slot(token: str) -> bool:
    """领取一个大模型并发名额；已满时返回 False。Redis 不可用时放行，不因限流阻断分析。"""
    try:
        client = _gate_client()
        now = time.time()
        expires_at = now + ANALYSIS_HARD_TIME_LIMIT + 60
        pipe = client.pipeline(transaction=True)
        # 先清理已过期名额（占用它的 worker 已中断），再登记自己并复核总数
        pipe.zremrangebyscore(GATE_KEY, "-inf", now)
        pipe.zadd(GATE_KEY, {token: expires_at})
        pipe.zcard(GATE_KEY)
        if pipe.execute()[-1] > ANALYSIS_MAX_CONCURRENCY:
            client.zrem(GATE_KEY, token)
            return False
        client.expire(GATE_KEY, ANALYSIS_HARD_TIME_LIMIT + 300)
        return True
    except Exception:  # noqa: BLE001
        logger.warning("告警综合分析并发名额检查失败，按放行处理", exc_info=True)
        return True


def _release_gate_slot(token: str) -> None:
    try:
        _gate_client().zrem(GATE_KEY, token)
    except Exception:  # noqa: BLE001
        logger.debug("释放告警综合分析并发名额失败", exc_info=True)


@celery_app.task(
    bind=True,
    name="analyze_alert_comprehensive",
    soft_time_limit=ANALYSIS_SOFT_TIME_LIMIT,
    time_limit=ANALYSIS_HARD_TIME_LIMIT,
)
def analyze_alert_comprehensive(
    self,
    alert_id: int,
    trigger_source: str = "alert_ingested",
    logs_ready: bool = False,
    scheduled_at: str = "",
    requested_at: str = "",
) -> dict:
    """对单条告警执行综合分析。

    ``logs_ready=False`` 为首次投递：关联日志未就绪时只触发获取动作并登记超时兜底，
    不执行分析；``logs_ready=True`` 表示获取动作已完成（``requested_at``）或等待
    阈值已到（``scheduled_at``），此时才启动 GPT 分析。
    """
    try:
        alert_id = int(alert_id or 0)
    except (TypeError, ValueError):
        return {"status": "invalid", "alert_id": alert_id}
    if alert_id <= 0:
        return {"status": "invalid", "alert_id": alert_id}

    # 大模型并发已满：记录保持排队中，稍后重新投递（不在任务内空等，避免占用 worker 和超时时间）
    gate_token = str(self.request.id or uuid.uuid4())
    if not _acquire_gate_slot(gate_token):
        raise self.retry(
            countdown=GATE_RETRY_SECONDS + random.uniform(0, GATE_RETRY_SECONDS),
            max_retries=None,
        )
    try:
        return _analyze_alert_comprehensive(
            alert_id, trigger_source, logs_ready, scheduled_at, requested_at,
        )
    finally:
        _release_gate_slot(gate_token)


def _analyze_alert_comprehensive(
    alert_id: int,
    trigger_source: str,
    logs_ready: bool,
    scheduled_at: str,
    requested_at: str,
) -> dict:
    row_id: int | None = None
    wait_started: datetime | None = None
    db = SessionLocal()
    try:
        alert = db.query(AlertEvent).filter(AlertEvent.id == alert_id).first()
        if alert is None:
            return {"status": "not_found", "alert_id": alert_id}

        now = beijing_now()
        max_age = int(getattr(settings, "ALERT_ANALYSIS_MAX_ALERT_AGE_MINUTES", 30) or 30)
        if (
            trigger_source == "alert_ingested"
            and alert.created_at is not None
            and alert.created_at < now - timedelta(minutes=max_age)
        ):
            logger.info("告警超过综合分析时效(%s 分钟)，跳过: alert=%s", max_age, alert_id)
            return {"status": "skipped", "reason": "stale", "alert_id": alert_id}

        row = _get_or_create_row(db, alert_id)
        if row is None:
            return {"status": "failed", "reason": "row_create_failed", "alert_id": alert_id}
        row_id = row.id

        # 分析中/排队中超过任务硬超时仍未写回结论：执行该次分析的 worker 已中断，
        # 本次触发接管重跑，并把被中断的运行在台账中收尾
        interrupted = is_interrupted(row, now)
        if interrupted:
            logger.warning(
                "告警综合分析超时未写回结论，接管重跑: alert=%s, status=%s", alert_id, row.status,
            )
            _finish_interrupted_run(row.run_id or "")

        dedup_minutes = int(getattr(settings, "ALERT_ANALYSIS_DEDUP_MINUTES", 10) or 10)
        if (
            not interrupted
            and row.status == "running"
            and row.started_at is not None
            and row.started_at > now - timedelta(minutes=dedup_minutes)
        ):
            return {"status": "skipped", "reason": "running", "alert_id": alert_id}
        if (
            trigger_source == "alert_ingested"
            and row.status == "success"
            and row.finished_at is not None
            and alert.created_at is not None
            and row.finished_at >= alert.created_at
        ):
            return {"status": "skipped", "reason": "already_analyzed", "alert_id": alert_id}

        # 执行前置条件：关联日志获取动作触发并等待日志返回，期间不执行 GPT 分析
        if not logs_ready and _schedule_log_wait(db, alert, row, trigger_source):
            return {"status": "waiting_logs", "alert_id": alert_id}

        # 等待期间已有更新的分析启动（日志返回回调 / 手动重跑）时，本次触发作废；
        # 那次分析已被中断（超时未写回结论）时不再作废，由本次触发接管
        guard_at = _parse_time(scheduled_at or requested_at)
        if (
            not interrupted
            and guard_at is not None
            and row.started_at is not None
            and row.started_at >= guard_at
        ):
            return {"status": "skipped", "reason": "superseded", "alert_id": alert_id}
        wait_started = guard_at or beijing_now()

        _mark_running(db, row, trigger_source)

        # 运营规则优先于大模型：命中白名单（自动加白）或 GPT 研判结论微调规则时直接给出结论
        from app.core.alert_ops_rules import (
            KIND_WHITELIST,
            apply_whitelist,
            build_rule_result,
            match_alert,
        )

        ops_rule = match_alert(db, alert)
        if ops_rule is not None:
            if ops_rule["kind"] == KIND_WHITELIST:
                # 自动加白只在告警入库触发的分析中执行；手动重新分析只生成结论，不改写处置状态
                applied = (
                    trigger_source == "alert_ingested" and apply_whitelist(db, alert, ops_rule)
                )
                result = _build_whitelist_result(
                    alert, ops_rule, applied, manual=trigger_source != "alert_ingested",
                )
            else:
                result = build_rule_result(ops_rule, alert)
            row.result = result
            row.thinking = result.get("thinking")
            row.status = "success"
            row.model_name = "运营规则"
            row.error_msg = None
            row.finished_at = beijing_now()
            row.duration_ms = 0
            db.commit()
            logger.info(
                "告警命中运营规则，跳过大模型分析: alert=%s, kind=%s, rule=%s",
                alert_id, ops_rule["kind"], ops_rule["name"],
            )
            return {
                "status": "success",
                "alert_id": alert_id,
                "rule_applied": ops_rule["kind"],
                "verdict": result.get("verdict"),
            }

        # 等待阈值已到仍无日志：超时前做最后一次同步获取，取不到也照常分析
        if scheduled_at and not query_detail_logs(db, alert.id):
            ensure_alert_related_log(db, alert)

        logs = query_detail_logs(db, alert.id, limit=_MAX_LOGS + 2)
        log_fetch_applicable = _log_fetch_applicable(alert)
        log_status = _resolve_log_status(log_fetch_applicable, logs)
        known_log_ids = {log.id for log in logs}
        alert_fields = _collect_alert_fields(alert)
        related_alerts, related_alert_count = _collect_related_alerts(db, alert.id, alert_fields)
        alert_context = _build_alert_context(
            alert_fields, logs, log_status,
            related_alerts=related_alerts, related_alert_count=related_alert_count,
            experience_rules=_match_experience_rules(db, alert),
        )
        alert_uuid = str(alert.uuid or "")
        alert_name = str(getattr(alert, "alert_name", "") or "")
        alert_ips = {
            "src": _first_ip(alert_fields.get("src_ip")),
            "dst": _first_ip(alert_fields.get("dst_ip")) or _first_ip(alert_fields.get("host_ip")),
        }
        wait_seconds = round((beijing_now() - wait_started).total_seconds(), 1)
        experience_rules = alert_context.get("experience_rules") or []

        # 解析托管智能体与模型名（这里使用主会话，随后关闭再进入长耗时调用）
        from app.core.alert_analyst.ensure import resolve_alert_analyst_agent

        agent = resolve_alert_analyst_agent(db)
        if agent is None:
            raise RuntimeError("告警综合分析智能体不存在且自动创建失败")
        agent_id = int(agent.id)
        model_name = _resolve_model_name(db, agent)
        row.agent_id = agent_id
        row.model_name = model_name
        db.commit()
        db.close()
        db = None
    except Exception as exc:  # noqa: BLE001
        logger.exception("告警综合分析准备失败: alert=%s", alert_id)
        if row_id is not None:
            _update_row(row_id, status="failed", error_msg=str(exc)[:4000], finished_at=beijing_now())
        return {"status": "failed", "alert_id": alert_id, "error": str(exc)[:500]}
    finally:
        if db is not None:
            close_db_session(db)

    # 取证前置：平台代查封禁/白名单/资产/情报并写入上下文，模型直接引用，减少多轮工具调用
    prefetched = asyncio.run(_prefetch_evidence(alert_ips))
    if prefetched:
        alert_context["prefetched"] = prefetched

    run_id = start_run(
        event_id=alert_id,
        alert_uuid=alert_uuid,
        agent_id=agent_id,
        model_name=model_name,
        trigger_source="alert_comprehensive",
    )
    _update_row(row_id, run_id=run_id or "")

    started = time.perf_counter()
    result, last_error, input_tokens, output_tokens = _invoke_with_retry(
        alert_id, agent_id, alert_context,
    )
    duration_ms = int((time.perf_counter() - started) * 1000)

    incremental_updated = False
    log_count = len(known_log_ids)
    if result is not None:
        # 分析过程中关联日志返回：把新增日志追加到分析上下文，做一次增量补充分析
        sdb = SessionLocal()
        try:
            current_logs = query_detail_logs(sdb, alert_id, limit=_MAX_LOGS + 2)
        finally:
            sdb.close()
        new_logs = [log for log in current_logs if log.id not in known_log_ids]
        log_count = len(current_logs)
        if new_logs and duration_ms < INCREMENTAL_TIME_BUDGET_MS:
            log_status = _resolve_log_status(log_fetch_applicable, current_logs)
            supplement_context = _build_alert_context(
                alert_context["alert"],
                new_logs + [log for log in current_logs if log.id in known_log_ids],
                log_status,
                previous_result=result,
                prefetched=alert_context.get("prefetched"),
                related_alerts=related_alerts,
                related_alert_count=related_alert_count,
                experience_rules=experience_rules,
            )
            supplement, supp_error, supp_in, supp_out = _invoke_with_retry(
                alert_id, agent_id, supplement_context, attempts=1,
            )
            duration_ms = int((time.perf_counter() - started) * 1000)
            if supplement is not None:
                incremental_updated = True
                result = supplement
                input_tokens = _sum_tokens(input_tokens, supp_in)
                output_tokens = _sum_tokens(output_tokens, supp_out)
                logger.info(
                    "告警综合分析增量补充完成: alert=%s, 新增日志=%s",
                    alert_id, len(new_logs),
                )
            else:
                logger.warning(
                    "告警综合分析增量补充失败，保留原结论: alert=%s: %s", alert_id, supp_error,
                )

    if result is None:
        _update_row(
            row_id,
            status="failed",
            error_msg=last_error[:4000],
            duration_ms=duration_ms,
            finished_at=beijing_now(),
        )
        finish_run(run_id, status="failed", error=last_error)
        return {"status": "failed", "alert_id": alert_id, "error": last_error[:500]}

    # 举证端点以告警记录为准；关联告警随结果下发，供前端在举证区展示
    _ground_endpoints(result, alert_context["alert"])
    result["related_alerts"] = related_alerts
    result["related_alert_count"] = related_alert_count
    # 命中的经验规则随结果下发：详情页展示本次分析参考的人工纠正规则
    result["experience_rules"] = [
        {key: item.get(key) for key in _RULE_RESULT_KEYS} for item in experience_rules
    ]
    # 日志获取状态标注：追溯本次分析基于的日志完整性
    result["related_log_status"] = {
        "status": log_status,
        "status_label": LOG_STATUS_LABELS[log_status],
        "log_count": log_count,
        "wait_seconds": wait_seconds,
        "incremental_updated": incremental_updated,
    }
    _update_row(
        row_id,
        status="success",
        result=result,
        thinking=str(result.get("thinking") or ""),
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        duration_ms=duration_ms,
        error_msg=None,
        finished_at=beijing_now(),
    )
    _record_experience_rule_hits(
        experience_rules, alert_id, alert_name, run_id, result.get("verdict"), result.get("narrative"),
    )
    finish_run(
        run_id,
        status="success",
        conclusion=_summarize_conclusion(result),
        confidence=result.get("confidence"),
        input_tokens=input_tokens,
        output_tokens=output_tokens,
    )
    logger.info(
        "告警综合分析完成: alert=%s, verdict=%s, risk=%s, 日志=%s, tokens=%s/%s, %sms",
        alert_id, result.get("verdict"), result.get("risk_level"), log_status,
        input_tokens, output_tokens, duration_ms,
    )
    return {
        "status": "success",
        "alert_id": alert_id,
        "run_id": run_id,
        "verdict": result.get("verdict"),
        "risk_level": result.get("risk_level"),
        "log_status": log_status,
    }


@celery_app.task(name="sweep_stale_alert_analyses")
def sweep_stale_alert_analyses() -> dict:
    """回收中断的分析记录（Celery beat 每 5 分钟触发，见 ``celery_app.py``）。

    分析中/排队中超过回收阈值仍未写回结论的记录置为失败，并在分析台账中把对应的
    运行收尾为失败。逐行加锁、复核后才更新：等待锁期间若已有新的分析开始则不再回收，
    因此可与 worker 并发执行。
    """
    now = beijing_now()
    db = SessionLocal()
    try:
        candidate_ids = [
            row[0] for row in (
                db.query(AlertAgentAnalysis.id)
                .filter(
                    AlertAgentAnalysis.status.in_(("running", "pending")),
                    or_(
                        and_(
                            AlertAgentAnalysis.status == "running",
                            AlertAgentAnalysis.started_at < _stale_run_before(now),
                        ),
                        and_(
                            AlertAgentAnalysis.status == "pending",
                            func.coalesce(AlertAgentAnalysis.updated_at, AlertAgentAnalysis.created_at)
                            < _stale_run_before(now, "pending"),
                        ),
                    ),
                )
                .all()
            )
        ]
        swept = 0
        for row_id in candidate_ids:
            row = (
                db.query(AlertAgentAnalysis)
                .filter(AlertAgentAnalysis.id == row_id)
                .with_for_update()
                .first()
            )
            if row is None or not is_interrupted(row, now):
                db.rollback()
                continue
            alert_id, run_id = row.alert_id, row.run_id or ""
            row.status = "failed"
            row.error_msg = STALE_RUN_ERROR
            row.finished_at = now
            db.commit()
            swept += 1
            _finish_interrupted_run(run_id)
            logger.warning("告警综合分析超时未写回结论，已置为失败: alert=%s, run=%s", alert_id, run_id)
        return {"swept": swept}
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.exception("告警综合分析超时记录回收失败")
        return {"swept": -1}
    finally:
        db.close()
