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
import threading
import time
from datetime import datetime, timedelta
from typing import Any

import random
import uuid

from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import and_, func, or_
from sqlalchemy.exc import IntegrityError

from app.config import settings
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
# 未取得并发名额时的重投递间隔（秒）与最大次数（约 9 分钟封顶，超过告警时效前收敛）
GATE_RETRY_SECONDS = 20
GATE_RETRY_MAX_SECONDS = 60
GATE_MAX_RETRIES = 12
# 门闸名额短期租约：心跳续期，worker 被强杀后最多泄漏一个租约周期
GATE_SLOT_TTL_SECONDS = 180
GATE_HEARTBEAT_SECONDS = 60
# 排队中记录的回收时间：等待并发名额的积压可能较长，过短会把仍在排队的分析误判为中断
PENDING_STALE_SECONDS = 1800

# 单任务只做一次完整分析调用（执行器内部保留 2 次尝试），避免外层再叠加出 8 次模型请求
MAX_ATTEMPTS = 1
RETRY_DELAY_SECONDS = 2
# 增量补充分析的启动预算（毫秒）：主分析已耗时过长时不再追加，避免触发任务超时
INCREMENTAL_TIME_BUDGET_MS = 150_000
# 增量补充分析剩余时间下限（毫秒）：主分析 + 增量不得超过任务软超时
INCREMENTAL_MIN_REMAINING_MS = 120_000
GATE_KEY = "soar:alert_analysis:llm_gate"
# 预取结果短期缓存：门闸满重试时复用，避免重复外部查询
PREFETCH_CACHE_SECONDS = 300
# 连续模型服务失败熔断（网络/5xx/限流/过载）
BREAKER_FAIL_KEY = "soar:alert_analysis:llm_breaker:fails"
BREAKER_OPEN_KEY = "soar:alert_analysis:llm_breaker:open"
BREAKER_THRESHOLD = 5
BREAKER_WINDOW_SECONDS = 120
BREAKER_OPEN_SECONDS = 60
_BREAKER_KINDS = frozenset({"network", "server_error", "overloaded", "rate_limit"})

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

# 日志摘要字段与上限：保留证据字段，去除重复字段/原始大字段，输出保持合法 JSON
_LOG_META_FIELDS = (
    "traceBackId", "srcIp", "dstIp", "srcPort", "dstPort", "protocol",
    "direction", "alertName", "ruleName", "occurTime", "attackResult",
)
_LOG_TEXT_LIMITS = {
    "requestHead": 600,
    "responseHead": 400,
    "requestBody": 1400,
    "responseBody": 1400,
    "threatInfo": 300,
}
_LOG_ITEM_MAX_CHARS = 5000
_LOG_TOTAL_MAX_CHARS = 10000
_MAX_LOGS = 3

# 同资产关联告警：目的资产近 24 小时内的其他告警，用于判断资产是否被持续尝试
RELATED_ALERT_WINDOW_HOURS = 24
RELATED_ALERT_MAX = 20
# 分析前代查取证结果：并行调用只读工具，结果随上下文下发，失败项为 null 由模型自行补查
PREFETCH_TIMEOUT_SECONDS = 25
PREFETCH_RESULT_MAX_CHARS = 1800
PREFETCH_BAN_TOOL = "query_banned_ip"
PREFETCH_WHITELIST_TOOL = "check_whitelist"
PREFETCH_THREAT_WEB_TOOL = "get_threat_互联网_知道创宇ip_analysis"
# 内外网 IP 统一使用知道创宇 IP 情报（内网威胁情报接口已不可用，对任何 IP 均返回 404）
_PREFETCH_DB_TOOLS = (
    PREFETCH_BAN_TOOL, PREFETCH_WHITELIST_TOOL, PREFETCH_THREAT_WEB_TOOL,
)
# 各取证维度保留的关键字段；未命中时回退通用裁剪，避免工具结构变化丢信息
_PREFETCH_KEEP_KEYS = {
    "ban": {
        "ip", "banned", "in_blacklist", "ban_level", "ban_duration", "expired_at",
        "reason", "status", "violation_count", "region", "device_name", "source",
    },
    "whitelist": {
        "ip", "in_whitelist", "hit", "matched", "match_type", "entries", "entry",
        "target", "name", "reason", "remark",
    },
    "threat_intel": {
        "ip", "is_malicious", "malicious", "tags", "confidence", "threat_types",
        "severity", "first_seen", "last_seen", "source", "geo_info",
        "related_malware", "attack_patterns", "result", "description",
    },
    "assets": {
        "ip", "name", "asset_name", "hostname", "owner", "department",
        "importance", "criticality", "os", "type", "network_permission",
        "matched", "total", "items", "records", "results",
    },
}

# 告警字段白名单：仅保留研判必需字段，语义重复字段合并，空值不发送
_ALERT_FIELDS = (
    "alert_name", "risk_level_name", "confidence", "threat_type", "occur_timestamp",
    "src_ip", "src_port", "dst_ip", "dst_port", "direction_name", "protocol",
    "stage_name", "attack_state_name", "host_ip",
    "src_region_name", "dst_region_name", "risk_tag", "attck_technique",
    "device_type", "relate_asset_name", "relate_asset_ip",
    "description", "recommendation",
    # 应用层标准字段（URL / 域名 / 请求方法等，报文正文走关联日志）
    "url", "domain", "http_method", "http_status", "file_name", "virus_name",
)
_ALERT_TEXT_MAX_CHARS = 300


def _json_load(raw: Any) -> Any:
    if isinstance(raw, (dict, list)):
        return raw
    if isinstance(raw, str) and raw:
        try:
            return json.loads(raw)
        except (TypeError, ValueError):
            return raw
    return raw


def _compact_dumps(value: Any) -> str:
    """紧凑 JSON 序列化（去空白，缩短上下文）。"""
    try:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
    except (TypeError, ValueError):
        return str(value)


def _limit_text(value: Any, max_chars: int) -> Any:
    """文本/对象限长：字符串直接截断，其他类型转为紧凑 JSON 后截断。"""
    if isinstance(value, str):
        text = value
    else:
        text = _compact_dumps(value)
    return text if len(text) <= max_chars else text[:max_chars] + "…"


def _fit_json_text(value: Any, max_chars: int) -> str:
    """把任意值序列化为不超过上限的合法 JSON（超长时逐字段缩短，不直接切 JSON）。"""
    text = _compact_dumps(value)
    if len(text) <= max_chars:
        return text
    if isinstance(value, dict):
        out = dict(value)
        # 每次缩短序列化后体积最大的字段，直到落入预算
        for _ in range(len(out) + 4):
            key = max(out, key=lambda k: len(_compact_dumps(out[k])))
            current = _compact_dumps(out[key])
            if len(current) <= 32:
                break
            out[key] = _limit_text(out[key], max(16, len(current) // 2))
            candidate = _compact_dumps(out)
            if len(candidate) <= max_chars:
                return candidate
        text = _compact_dumps(out)
        if len(text) <= max_chars:
            return text
    preview = _compact_dumps(value)[: max(24, max_chars - 32)]
    return _compact_dumps({"_truncated": preview})


def _summarize_log_payload(payload: Any) -> dict:
    """提取关联日志分析证据摘要：保留报文关键字段，压缩大字段与重复字段。"""
    if not isinstance(payload, dict):
        return {"summary": _limit_text(payload, _LOG_ITEM_MAX_CHARS)}
    summary: dict[str, Any] = {}
    for key in _LOG_META_FIELDS:
        value = payload.get(key)
        if value not in (None, "", [], {}):
            summary[key] = _limit_text(value, 120)
    for key, limit in _LOG_TEXT_LIMITS.items():
        value = payload.get(key)
        if value not in (None, "", [], {}):
            summary[key] = _limit_text(value, limit)
    packet = payload.get("packetData")
    if packet not in (None, "", [], {}):
        packet_text = packet if isinstance(packet, str) else _compact_dumps(packet)
        summary["packetData"] = {
            "length": len(packet_text),
            "preview": packet_text[:160],
        }
    if not summary:
        summary = {"summary": _limit_text(payload, 1000)}
    return summary


def _log_has_evidence(log: AlertRelatedLog) -> bool:
    """日志是否包含报文证据字段（无证据字段的新增日志不触发增量分析）。"""
    payload = _json_load(log.payload)
    return isinstance(payload, dict) and any(
        payload.get(field) not in (None, "", [], {}) for field in _LOG_EVIDENCE_FIELDS
    )


def _build_related_logs(logs: list[AlertRelatedLog]) -> list[dict]:
    """按单条/总长限制构建关联日志摘要（合法 JSON、字段级裁剪）。"""
    items: list[dict] = []
    total = 0
    for log in logs[:_MAX_LOGS]:
        summary = _summarize_log_payload(_json_load(log.payload))
        text = _fit_json_text(summary, _LOG_ITEM_MAX_CHARS)
        remaining = _LOG_TOTAL_MAX_CHARS - total
        if len(text) > remaining:
            if remaining < 600:
                break
            text = _fit_json_text(summary, remaining)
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
    if any(_log_has_evidence(log) for log in logs):
        return LOG_STATUS_COMPLETE
    return LOG_STATUS_PARTIAL


def _collect_alert_fields(alert: AlertEvent) -> dict[str, Any]:
    """收集精简后的告警字段：合并重复语义字段、截断长文本、跳过空值。"""
    fields: dict[str, Any] = {}
    for name in _ALERT_FIELDS:
        value = getattr(alert, name, None)
        # 语义重复字段兜底：等级/方向优先取展示名，缺失时回退编码值
        if name == "risk_level_name" and value in (None, "", [], {}):
            value = getattr(alert, "risk_level", None)
        if name == "direction_name" and value in (None, "", [], {}):
            value = getattr(alert, "direction", None)
        if name in ("description", "recommendation", "url") and value:
            value = str(value)[:_ALERT_TEXT_MAX_CHARS]
        if name in ("src_ip", "dst_ip", "host_ip", "risk_tag", "attck_technique"):
            value = _json_load(value)
        if name == "occur_timestamp" and value is not None and hasattr(value, "isoformat"):
            value = value.isoformat(sep=" ")
        if value in (None, "", [], {}):
            continue
        fields[name] = value
    return fields


def _first_ip(raw: Any) -> str:
    """src_ip/dst_ip（数组或 JSON 数组字符串）取首个 IP。"""
    if isinstance(raw, str) and raw.strip().startswith("["):
        raw = _json_load(raw)
    if isinstance(raw, (list, tuple)):
        return str(next((item for item in raw if item), "") or "").strip()
    return str(raw or "").strip()


def _slim_prefetch_value(
    value: Any,
    *,
    depth: int = 0,
    max_items: int = 3,
    keep_keys: set[str] | None = None,
) -> Any:
    """预取结果裁剪：按维度保留关键字段、限制数组长度与单字段长度。"""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return _limit_text(value, 160)
    if isinstance(value, dict):
        source = value
        if keep_keys:
            picked = {
                key: item for key, item in value.items()
                if key in keep_keys and item not in (None, "", [], {})
            }
            if picked:
                source = picked
        out: dict[str, Any] = {}
        for key, item in source.items():
            if item in (None, "", [], {}):
                continue
            if depth >= 2 and isinstance(item, (dict, list)):
                out[str(key)] = _limit_text(item, 200)
            else:
                out[str(key)] = _slim_prefetch_value(
                    item, depth=depth + 1, max_items=max_items,
                )
            if len(out) >= 12:
                break
        return out
    if isinstance(value, (list, tuple)):
        return [
            _slim_prefetch_value(item, depth=depth + 1, max_items=max_items)
            for item in value[:max_items]
        ]
    return _limit_text(str(value), 160)


def _prefetch_text(value: Any, section: str = "") -> str | None:
    """工具返回值 → 送入模型的精简 JSON 文本；失败或空值返回 None（表示该项未取到）。"""
    if value is None or (isinstance(value, dict) and value.get("error")):
        return None
    slim = _slim_prefetch_value(value, keep_keys=_PREFETCH_KEEP_KEYS.get(section))
    try:
        text = json.dumps(slim, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        text = str(slim)
    if len(text) > PREFETCH_RESULT_MAX_CHARS:
        text = _fit_json_text(slim, PREFETCH_RESULT_MAX_CHARS)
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
        # 源/目的 IP 相同时只查询一次，结果映射回两侧
        unique_ips = list(dict.fromkeys(targets.values()))
        jobs: dict[tuple[str, str], Any] = {}
        for ip in unique_ips:
            if PREFETCH_BAN_TOOL in tools:
                jobs[("ban", ip)] = run_tool(tools[PREFETCH_BAN_TOOL], {"ip": ip})
            if PREFETCH_WHITELIST_TOOL in tools:
                jobs[("whitelist", ip)] = run_tool(tools[PREFETCH_WHITELIST_TOOL], {"ip": ip})
            threat_tool = tools.get(PREFETCH_THREAT_WEB_TOOL)
            if threat_tool is not None:
                jobs[("threat_intel", ip)] = run_tool(threat_tool, {"ip": ip})
        asset_tool = _build_asset_tool()
        if asset_tool is not None and unique_ips:
            jobs[("assets", "")] = asset_tool.coroutine(keyword=",".join(unique_ips))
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
    for (section, ip), outcome in zip(keys, outcomes):
        if isinstance(outcome, dict) and "result" in outcome:
            outcome = outcome["result"]
        text = _prefetch_text(outcome, section)
        if section == "assets":
            prefetched["assets"] = text
            continue
        for side, side_ip in targets.items():
            if side_ip == ip:
                prefetched.setdefault(section, {})[side] = text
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


def _slim_previous_analysis(result: dict) -> dict:
    """增量分析只携带上次结论的关键字段，避免重复发送完整报告。"""
    keys = ("headline", "verdict", "risk_level", "confidence", "summary", "evidence")
    return {key: result.get(key) for key in keys if result.get(key) is not None}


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
    }
    if prefetched:
        context["prefetched"] = prefetched
    if previous_result is not None:
        # 增量补充分析：只携带上次结论要点，模型在其基础上复核并输出完整结果
        context["previous_analysis"] = _slim_previous_analysis(previous_result)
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
    """调用智能体分析，失败按次数重试。返回 (结果, 最后错误, 输入 token, 输出 token, 模型请求数)。"""
    result: dict | None = None
    last_error = ""
    input_tokens = None
    output_tokens = None
    llm_calls = 0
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
            llm_calls += int(getattr(invoke_result, "llm_calls", 0) or 0)
            last_error = ""
            _record_llm_success()
            break
        except SoftTimeLimitExceeded as exc:
            # 任务级软超时：重试只会撞上硬超时，立即结束以保留已有结果
            last_error = "分析超时"
            logger.warning("告警综合分析超时 alert=%s", alert_id)
            llm_calls += int(getattr(exc, "llm_calls", 0) or 0)
            break
        except Exception as exc:  # noqa: BLE001
            last_error = str(exc)[:1000]
            # 失败的尝试也已实际发出模型请求，计入请求次数
            llm_calls += int(getattr(exc, "llm_calls", 0) or 0)
            try:
                from app.agent.hermes.error_classifier import classify_llm_error

                _record_llm_failure(classify_llm_error(exc).kind)
            except Exception:  # noqa: BLE001
                _record_llm_failure("unknown")
            logger.warning(
                "告警综合分析失败(第 %d/%d 次) alert=%s: %s",
                attempt, attempts, alert_id, last_error,
            )
            if attempt < attempts:
                time.sleep(RETRY_DELAY_SECONDS)
        finally:
            close_db_session(adb)
    return result, last_error, input_tokens, output_tokens, llm_calls


_CONTEXT_SECTIONS = (
    "alert", "related_logs", "prefetched", "related_alerts", "experience_rules",
    "previous_analysis",
)


def _context_breakdown(alert_context: dict, system_prompt: str = "") -> dict:
    """上下文构成：各来源的字符数与估算 token，用于定位膨胀来源与校准估算系数。"""
    from app.agent.hermes.budget import estimate_tokens

    sections: dict[str, dict] = {}
    total_chars = 0
    total_tokens = 0
    for key, value in (alert_context or {}).items():
        text = _compact_dumps(value)
        chars = len(text)
        tokens = estimate_tokens(text)
        total_chars += chars
        total_tokens += tokens
        if key in _CONTEXT_SECTIONS:
            sections[key] = {"chars": chars, "est_tokens": tokens}
    if system_prompt:
        sections["system_prompt"] = {
            "chars": len(system_prompt),
            "est_tokens": estimate_tokens(system_prompt),
        }
        total_chars += len(system_prompt)
        total_tokens += sections["system_prompt"]["est_tokens"]
    return {
        "chars": total_chars,
        "est_tokens": total_tokens,
        "sections": sections,
    }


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
        expires_at = now + GATE_SLOT_TTL_SECONDS
        pipe = client.pipeline(transaction=True)
        # 先清理已过期名额（占用它的 worker 已中断），再登记自己并复核总数
        pipe.zremrangebyscore(GATE_KEY, "-inf", now)
        pipe.zadd(GATE_KEY, {token: expires_at})
        pipe.zcard(GATE_KEY)
        if pipe.execute()[-1] > ANALYSIS_MAX_CONCURRENCY:
            client.zrem(GATE_KEY, token)
            return False
        client.expire(GATE_KEY, GATE_SLOT_TTL_SECONDS * 2)
        return True
    except Exception:  # noqa: BLE001
        logger.warning("告警综合分析并发名额检查失败，按放行处理", exc_info=True)
        return True


def _release_gate_slot(token: str) -> None:
    try:
        _gate_client().zrem(GATE_KEY, token)
    except Exception:  # noqa: BLE001
        logger.debug("释放告警综合分析并发名额失败", exc_info=True)


def _start_gate_heartbeat(token: str) -> tuple[threading.Event, threading.Thread]:
    """名额租约心跳：分析仍在执行时续期，进程被强杀后停止续期并快速过期。"""
    stop = threading.Event()

    def _beat() -> None:
        while not stop.wait(GATE_HEARTBEAT_SECONDS):
            try:
                client = _gate_client()
                client.zadd(GATE_KEY, {token: time.time() + GATE_SLOT_TTL_SECONDS})
                client.expire(GATE_KEY, GATE_SLOT_TTL_SECONDS * 2)
            except Exception:  # noqa: BLE001
                logger.debug("告警综合分析并发名额续期失败", exc_info=True)

    thread = threading.Thread(target=_beat, name=f"gate-hb-{token[:12]}", daemon=True)
    thread.start()
    return stop, thread


def _stop_gate_heartbeat(heartbeat: tuple[threading.Event, threading.Thread] | None) -> None:
    if heartbeat is None:
        return
    stop, thread = heartbeat
    stop.set()
    thread.join(timeout=1.0)


def _load_cached_prefetch(alert_id: int) -> dict | None:
    try:
        raw = _gate_client().get(f"soar:alert_analysis:prefetch:{alert_id}")
        if raw is None:
            return None
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except Exception:  # noqa: BLE001
        return None


def _cache_prefetch(alert_id: int, prefetched: dict) -> None:
    try:
        _gate_client().setex(
            f"soar:alert_analysis:prefetch:{alert_id}",
            PREFETCH_CACHE_SECONDS,
            json.dumps(prefetched, ensure_ascii=False, default=str),
        )
    except Exception:  # noqa: BLE001
        logger.debug("缓存告警取证预取结果失败", exc_info=True)


def _breaker_is_open() -> bool:
    try:
        return bool(_gate_client().exists(BREAKER_OPEN_KEY))
    except Exception:  # noqa: BLE001
        return False


def _record_llm_success() -> None:
    try:
        client = _gate_client()
        client.delete(BREAKER_FAIL_KEY, BREAKER_OPEN_KEY)
    except Exception:  # noqa: BLE001
        logger.debug("重置模型服务熔断计数失败", exc_info=True)


def _record_llm_failure(kind: str) -> None:
    if kind not in _BREAKER_KINDS:
        return
    try:
        client = _gate_client()
        pipe = client.pipeline(transaction=True)
        pipe.incr(BREAKER_FAIL_KEY)
        pipe.expire(BREAKER_FAIL_KEY, BREAKER_WINDOW_SECONDS)
        fails = pipe.execute()[0]
        if int(fails or 0) >= BREAKER_THRESHOLD:
            client.setex(BREAKER_OPEN_KEY, BREAKER_OPEN_SECONDS, "1")
            logger.warning("模型服务连续失败 %s 次，触发 %s 秒熔断", fails, BREAKER_OPEN_SECONDS)
    except Exception:  # noqa: BLE001
        logger.debug("记录模型服务熔断失败", exc_info=True)


def _claim_running_after_gate(row_id: int, alert_id: int, trigger_source: str) -> str:
    """在取得并发名额后再次复核并置为分析中，防止同一告警被并发重复执行。"""
    db = SessionLocal()
    try:
        row = (
            db.query(AlertAgentAnalysis)
            .filter(AlertAgentAnalysis.id == row_id)
            .with_for_update()
            .first()
        )
        if row is None:
            return "missing", None
        now = beijing_now()
        # 排队等待：从进入排队中到真正开始模型分析（含日志等待与并发名额等待）
        pending_since = (
            (row.updated_at or row.created_at) if row.status == "pending" else None
        )
        dedup_minutes = int(getattr(settings, "ALERT_ANALYSIS_DEDUP_MINUTES", 10) or 10)
        if (
            row.status == "running"
            and row.started_at is not None
            and row.started_at > now - timedelta(minutes=dedup_minutes)
        ):
            return "running", None
        if trigger_source == "alert_ingested" and row.status == "success" and row.finished_at:
            alert_created = (
                db.query(AlertEvent.created_at).filter(AlertEvent.id == alert_id).first()
            )
            if alert_created and alert_created[0] and row.finished_at >= alert_created[0]:
                return "already_analyzed", None
        _mark_running(db, row, trigger_source)
        queue_wait_ms = (
            int((now - pending_since).total_seconds() * 1000)
            if pending_since is not None else None
        )
        return "ok", queue_wait_ms
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.exception("告警综合分析占用分析记录失败: row=%s", row_id)
        return "error", None
    finally:
        close_db_session(db)


def _mark_alert_analysis_pending(alert_id: int, trigger_source: str = "alert_ingested") -> None:
    """投递前先登记排队状态，便于前端展示排队中且避免重复结果覆盖。"""
    db = SessionLocal()
    try:
        row = (
            db.query(AlertAgentAnalysis)
            .filter(AlertAgentAnalysis.alert_id == alert_id)
            .with_for_update()
            .first()
        )
        if row is None:
            try:
                db.add(AlertAgentAnalysis(alert_id=alert_id, status="pending"))
                db.commit()
            except IntegrityError:
                db.rollback()
            return
        if row.status == "failed" or (
            row.status == "pending" and is_interrupted(row, beijing_now())
        ):
            row.status = "pending"
            row.trigger_source = trigger_source
            row.updated_at = beijing_now()
            row.error_msg = None
            row.finished_at = None
            db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.debug("登记告警分析排队状态失败: alert=%s", alert_id, exc_info=True)
    finally:
        close_db_session(db)


def _run_llm_phase(
    alert_id: int,
    agent_id: int,
    alert_context: dict,
    known_log_ids: set,
    log_fetch_applicable: bool,
    log_status: str,
) -> tuple[dict | None, str, int | None, int | None, int, bool, str, int, int]:
    """执行主分析与增量补充分析，返回结果、耗时、日志状态与模型请求数。"""
    started = time.perf_counter()
    result, last_error, input_tokens, output_tokens, llm_calls = _invoke_with_retry(
        alert_id, agent_id, alert_context,
    )
    duration_ms = int((time.perf_counter() - started) * 1000)
    incremental_updated = False
    log_count = len(known_log_ids)
    current_status = log_status
    if result is not None:
        sdb = SessionLocal()
        try:
            current_logs = query_detail_logs(sdb, alert_id, limit=_MAX_LOGS + 2)
        finally:
            sdb.close()
        new_logs = [log for log in current_logs if log.id not in known_log_ids]
        log_count = len(current_logs)
        if new_logs:
            current_status = _resolve_log_status(log_fetch_applicable, current_logs)
        new_evidence_logs = [log for log in new_logs if _log_has_evidence(log)]
        remaining_ms = ANALYSIS_SOFT_TIME_LIMIT * 1000 - duration_ms
        if (
            new_evidence_logs
            and duration_ms < INCREMENTAL_TIME_BUDGET_MS
            and remaining_ms >= INCREMENTAL_MIN_REMAINING_MS
        ):
            # 增量分析只携带新增日志与上次结论要点，避免上下文翻倍
            supplement_context = _build_alert_context(
                alert_context["alert"],
                new_evidence_logs,
                current_status,
                previous_result=result,
                prefetched=alert_context.get("prefetched"),
                related_alerts=alert_context.get("related_alerts"),
                related_alert_count=alert_context.get("related_alert_count", 0),
                experience_rules=alert_context.get("experience_rules"),
            )
            supplement, supp_error, supp_in, supp_out, supp_calls = _invoke_with_retry(
                alert_id, agent_id, supplement_context, attempts=1,
            )
            llm_calls += supp_calls
            duration_ms = int((time.perf_counter() - started) * 1000)
            if supplement is not None:
                incremental_updated = True
                result = supplement
                input_tokens = _sum_tokens(input_tokens, supp_in)
                output_tokens = _sum_tokens(output_tokens, supp_out)
                logger.info(
                    "告警综合分析增量补充完成: alert=%s, 新增日志=%s",
                    alert_id, len(new_evidence_logs),
                )
            else:
                logger.warning(
                    "告警综合分析增量补充失败，保留原结论: alert=%s: %s", alert_id, supp_error,
                )
    return (
        result, last_error, input_tokens, output_tokens,
        duration_ms, incremental_updated, current_status, log_count, llm_calls,
    )


def _retry_exhausted(row_id: int | None, alert_id: int, reason: str) -> dict:
    message = (
        "等待大模型并发名额超时，请稍后重新分析"
        if reason == "gate_full"
        else "模型服务连续异常，请稍后重新分析"
    )
    if row_id is not None:
        _update_row(row_id, status="failed", error_msg=message, duration_ms=0, finished_at=beijing_now())
    return {"status": "failed", "alert_id": alert_id, "error": message}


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

    try:
        gate_retries = int(getattr(self.request, "retries", 0) or 0)
    except Exception:  # noqa: BLE001
        gate_retries = 0
    result = _analyze_alert_comprehensive(
        alert_id, trigger_source, logs_ready, scheduled_at, requested_at,
        gate_retries=gate_retries,
    )
    if isinstance(result, dict) and result.get("status") == "__retry__":
        reason = str(result.get("reason") or "gate_full")
        row_id = result.get("row_id")
        retries = 0
        try:
            retries = int(getattr(self.request, "retries", 0) or 0)
        except Exception:  # noqa: BLE001
            retries = 0
        if retries >= GATE_MAX_RETRIES:
            return _retry_exhausted(row_id, alert_id, reason)
        countdown = result.get("countdown") or min(
            GATE_RETRY_MAX_SECONDS,
            GATE_RETRY_SECONDS + GATE_RETRY_SECONDS * (retries // 3),
        )
        raise self.retry(
            countdown=float(countdown) + random.uniform(0, 5),
            max_retries=GATE_MAX_RETRIES,
        )
    return result


def _analyze_alert_comprehensive(
    alert_id: int,
    trigger_source: str,
    logs_ready: bool,
    scheduled_at: str,
    requested_at: str,
    gate_retries: int = 0,
) -> dict:
    row_id: int | None = None
    wait_started: datetime | None = None
    system_prompt = ""
    row_created_at: datetime | None = None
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

        # 运营规则优先于大模型：命中白名单（自动加白）或 GPT 研判结论微调规则时直接给出结论
        from app.core.alert_ops_rules import (
            KIND_WHITELIST,
            apply_whitelist,
            build_rule_result,
            match_alert,
        )

        ops_rule = match_alert(db, alert)
        if ops_rule is not None:
            _mark_running(db, row, trigger_source)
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
        system_prompt = str(getattr(agent, "system_prompt", "") or "")
        row_created_at = row.created_at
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

    # 取证前置：在取得大模型名额前完成并缓存，避免非 LLM 阶段占用并发槽位与重试重复查询
    prefetch_started = time.perf_counter()
    prefetched = _load_cached_prefetch(alert_id)
    if prefetched is None:
        prefetched = asyncio.run(_prefetch_evidence(alert_ips))
        _cache_prefetch(alert_id, prefetched)
    prefetch_ms = int((time.perf_counter() - prefetch_started) * 1000)
    if prefetched:
        alert_context["prefetched"] = prefetched
    queue_wait_ms: int | None = None
    llm_calls = 0

    # 并发名额只覆盖真正的 LLM 调用阶段；未取得名额时保持 pending 并交由外层有界重投
    gate_token = f"alert:{alert_id}:{uuid.uuid4()}"
    if not _acquire_gate_slot(gate_token):
        logger.info("告警综合分析并发名额已满，稍后重投: alert=%s", alert_id)
        return {
            "status": "__retry__", "reason": "gate_full", "alert_id": alert_id, "row_id": row_id,
        }
    heartbeat = _start_gate_heartbeat(gate_token)
    try:
        if _breaker_is_open():
            logger.warning("模型服务熔断中，延后告警分析: alert=%s", alert_id)
            return {
                "status": "__retry__", "reason": "breaker_open", "alert_id": alert_id,
                "row_id": row_id, "countdown": BREAKER_OPEN_SECONDS,
            }
        claim, queue_wait_ms = _claim_running_after_gate(row_id, alert_id, trigger_source)
        if claim != "ok":
            if claim == "error":
                return {"status": "failed", "reason": "claim_failed", "alert_id": alert_id}
            return {"status": "skipped", "reason": claim, "alert_id": alert_id}

        run_id = start_run(
            event_id=alert_id,
            alert_uuid=alert_uuid,
            agent_id=agent_id,
            model_name=model_name,
            trigger_source="alert_comprehensive",
        )
        _update_row(row_id, run_id=run_id or "")

        (
            result, last_error, input_tokens, output_tokens,
            duration_ms, incremental_updated, log_status, log_count, llm_calls,
        ) = _run_llm_phase(
            alert_id, agent_id, alert_context, known_log_ids, log_fetch_applicable, log_status,
        )
    finally:
        _stop_gate_heartbeat(heartbeat)
        _release_gate_slot(gate_token)

    # 运行指标：排队/预取/模型阶段耗时、模型请求数、上下文构成，随结果写入分析记录
    finished_at = beijing_now()
    metrics = {
        "queue_wait_ms": queue_wait_ms,
        "log_wait_seconds": wait_seconds,
        "gate_retries": gate_retries,
        "prefetch_ms": prefetch_ms,
        "llm_ms": duration_ms,
        "total_ms": (
            int((finished_at - row_created_at).total_seconds() * 1000)
            if row_created_at is not None else None
        ),
        "llm_calls": llm_calls,
        "context": _context_breakdown(alert_context, system_prompt),
    }

    if result is None:
        _update_row(
            row_id,
            status="failed",
            error_msg=last_error[:4000],
            duration_ms=duration_ms,
            metrics=metrics,
            finished_at=finished_at,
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
        metrics=metrics,
        finished_at=finished_at,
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


# 健康检查：统计近 15 分钟；同一类告警 30 分钟内只通知一次，避免持续超限时刷屏
HEALTH_WINDOW_MINUTES = 15
HEALTH_NOTIFY_COOLDOWN_SECONDS = 1800
HEALTH_NOTIFY_KEY = "soar:alert_analysis:health_notified"


@celery_app.task(name="check_alert_analysis_health")
def check_alert_analysis_health() -> dict:
    """按阈值检查告警综合分析的耗时/失败率/并发占用，超限时发送运营通知。"""
    from app.core.alert_analysis_metrics import collect_metrics
    from app.workflow.notify import notify_ops

    db = SessionLocal()
    try:
        report = collect_metrics(db, minutes=HEALTH_WINDOW_MINUTES)
        analysis = report["analysis"]
        issues = report["issues"]
        if not issues:
            return {"status": "ok", "finished": analysis["finished"]}
        client = _gate_client()
        if client.exists(HEALTH_NOTIFY_KEY):
            return {"status": "notified_recently", "issues": [i["metric"] for i in issues]}
        lines = [f"近 {HEALTH_WINDOW_MINUTES} 分钟告警综合分析出现 {len(issues)} 项超限："]
        for item in issues:
            lines.append(f"- {item['message']}")
        lines.append(f"失败 {analysis['failed']} 条 / 已结束 {analysis['finished']} 条")
        notify_ops(
            db, "告警综合分析运行异常", "\n".join(lines), ntype="alert_analysis_alert",
        )
        client.setex(HEALTH_NOTIFY_KEY, HEALTH_NOTIFY_COOLDOWN_SECONDS, "1")
        logger.warning("告警综合分析健康检查超限: %s", [i["metric"] for i in issues])
        return {"status": "notified", "issues": [i["metric"] for i in issues]}
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.exception("告警综合分析健康检查失败")
        return {"status": "error"}
    finally:
        close_db_session(db)
