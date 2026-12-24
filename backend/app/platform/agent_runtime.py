"""Agent 运行时统一入口（invoke_agent / invoke_agent_sse）。"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, AsyncIterator, Optional

from sqlalchemy.orm import Session

from app.agent.prompt_assembler import assemble_system_prompt
from app.models.agent import Agent
from app.workflow.agent_client import REQUIRED_FIELDS as BAN_RISK_REQUIRED_FIELDS

logger = logging.getLogger(__name__)

OUTPUT_MODE_CHAT = "chat"
OUTPUT_MODE_SOC_DECISION = "soc_decision"
OUTPUT_MODE_BAN_RISK_ANALYZE = "ban_risk_analyze"
OUTPUT_MODE_TICKET_ANALYST = "ticket_analyst"
OUTPUT_MODE_ALERT_COMPREHENSIVE = "alert_comprehensive"


@dataclass
class RunContext:
    agent_id: int
    engine: str
    channel: str
    output_mode: str
    user_id: Optional[int] = None
    stream: bool = False


@dataclass
class AgentInvokeResult:
    response: str = ""
    messages: list = field(default_factory=list)
    logs: list = field(default_factory=list)
    decision: Optional[dict] = None
    raw: Optional[dict] = None
    # 本次调用的 token 用量（执行器未提供时为 None）；整个执行过程各次模型调用求和
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    # 本次调用实际发起的模型请求数（含重试）
    llm_calls: int = 0


def resolve_runtime_user(db: Session):
    from app.config import settings
    from app.models.user import User

    uid = int(getattr(settings, "WORKFLOW_SYSTEM_USER_ID", 0) or 0)
    if uid > 0:
        try:
            user = db.query(User).filter(User.id == uid).first()
            if user is not None:
                return user
        except Exception:  # noqa: BLE001
            pass
    return SimpleNamespace(id=0, username="runtime-system", role=None, role_id=None)


def resolve_output_mode(agent: Agent) -> str:
    raw = (getattr(agent, "output_mode", None) or OUTPUT_MODE_CHAT).strip()
    if raw in (
        OUTPUT_MODE_CHAT,
        OUTPUT_MODE_SOC_DECISION,
        OUTPUT_MODE_BAN_RISK_ANALYZE,
        OUTPUT_MODE_TICKET_ANALYST,
        OUTPUT_MODE_ALERT_COMPREHENSIVE,
    ):
        return raw
    return OUTPUT_MODE_CHAT


def agent_uses_soc_decision(agent: Agent) -> bool:
    return resolve_output_mode(agent) == OUTPUT_MODE_SOC_DECISION


def workflow_result_from_invoke(result: AgentInvokeResult, *, output_mode: str) -> dict:
    decision = result.decision or {}
    if output_mode == OUTPUT_MODE_SOC_DECISION and decision:
        response = result.response or decision.get("reason") or decision.get("decision") or ""
        return {
            "response": response,
            "decision": decision.get("decision"),
            "target_ip": decision.get("target_ip"),
            "reason": decision.get("reason"),
            "duration": decision.get("duration"),
            "messages": result.messages,
            "logs": (result.raw or {}).get("logs") or [],
        }
    if output_mode == OUTPUT_MODE_BAN_RISK_ANALYZE and decision:
        return {
            "response": result.response,
            "messages": result.messages,
            "logs": [],
            **decision,
        }
    return {
        "response": result.response,
        "messages": result.messages,
        "logs": [],
    }


async def invoke_agent_for_workflow(
    db: Session,
    agent: Agent,
    user_message: str,
    input_data: dict,
    *,
    channel: str = "workflow",
    session_key: str | None = None,
    override=None,
) -> dict:
    output_mode = resolve_output_mode(agent)
    if output_mode == OUTPUT_MODE_SOC_DECISION:
        alert_data = dict(input_data) if isinstance(input_data, dict) else {"input": input_data}
        if isinstance(input_data, str):
            try:
                parsed = json.loads(input_data)
                if isinstance(parsed, dict):
                    alert_data = parsed
            except (json.JSONDecodeError, TypeError):
                alert_data = {"input": user_message, **(alert_data if isinstance(alert_data, dict) else {})}
        if "input" not in alert_data and user_message:
            alert_data.setdefault("input", user_message)
        invoke_input = alert_data
    elif output_mode == OUTPUT_MODE_BAN_RISK_ANALYZE:
        alert_data = dict(input_data) if isinstance(input_data, dict) else {"input": input_data}
        invoke_input = alert_data
    else:
        invoke_input = user_message
        output_mode = OUTPUT_MODE_CHAT
    session_id = session_key or f"wf_agent_{agent.id}"
    result = await invoke_agent(
        db=db,
        agent=agent,
        input=invoke_input,
        user=resolve_runtime_user(db),
        channel=channel,
        output_mode=output_mode,
        session_id=session_id,
        override=override,
    )
    return workflow_result_from_invoke(result, output_mode=output_mode)


def resolve_engine(agent: Agent) -> str:
    # 平台唯一推理引擎为 Hermes；engine 列仅作兼容，异常值统一按 Hermes 路由
    raw = (getattr(agent, "engine", None) or "hermes").lower()
    if raw != "hermes":
        logger.warning(
            "agent_id=%s engine=%s 非受支持引擎，已路由到 hermes",
            agent.id,
            raw,
        )
    return "hermes"


def adapt_soc_decision(content: str, src_ip: str = "unknown") -> dict:
    from app.agent.output_adapt import _parse_action_decision_from_content

    return _parse_action_decision_from_content(content, src_ip)


def sanitize_override(override, *, channel: str):
    """正式对话保留模型选择（含工具调用所用模型），仅忽略系统提示词覆盖。"""
    if override is None or channel == "test":
        return override
    if getattr(override, "system_prompt", None) is not None:
        override.system_prompt = None
        logger.info("正式对话忽略覆盖字段: system_prompt")
    return override


def adapt_ban_risk_analyze(content: str) -> dict:
    from app.agent.output_adapt import _extract_json_object
    from app.workflow.agent_client import AgentCallError

    candidate = _extract_json_object(content)
    if candidate is None:
        candidate = (content or "").strip()
    if not candidate:
        raise AgentCallError("响应为空，无法解析 ban_risk_analyze JSON")
    try:
        data = json.loads(candidate)
    except (json.JSONDecodeError, TypeError) as exc:
        # 附实际输出片段便于定位智能体输出不符合契约的问题
        snippet = candidate if len(candidate) <= 120 else f"{candidate[:120]}…"
        raise AgentCallError(
            f"响应 JSON 解析失败: {exc}（输出前120字符: {snippet!r}）"
        ) from exc
    if not isinstance(data, dict):
        raise AgentCallError("响应不是 JSON 对象")
    missing = [f for f in BAN_RISK_REQUIRED_FIELDS if f not in data]
    if missing:
        raise AgentCallError(f"响应缺少必填字段: {', '.join(missing)}")
    return data


_ALERT_RISK_LEVELS = ("严重", "高危", "中危", "低危", "信息")
_ALERT_ENDPOINT_KEYS = ("ip", "port", "scope", "region", "asn", "carrier", "asset")
_ALERT_EVIDENCE_TEXT_KEYS = ("asset", "threat_intel", "ban_status", "related_log")
# 行为链 / 风险依据：对象数组，缺失时按空数组展示（旧结果与运营规则结果没有这些字段）
_ALERT_CHAIN_KEYS = ("step", "action", "evidence")
_ALERT_RISK_BASIS_KEYS = ("factor", "finding", "weight")
_ALERT_MINDMAP_ASSET_KEYS = (
    "type", "os", "hostname", "name", "network_permission", "criticality", "ip", "owner",
)


def _text_value(value) -> str:
    """任意值 → 展示文本（对象/数组序列化，None → 空串）。"""
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        try:
            return json.dumps(value, ensure_ascii=False)
        except (TypeError, ValueError):
            return str(value)
    return str(value).strip()


def _object_list(raw, keys, limit: int) -> list[dict]:
    """对象数组归一化：丢弃非对象项与字段全空的项，并截断到 limit。"""
    items: list[dict] = []
    if not isinstance(raw, list):
        return items
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        item = {key: _text_value(entry.get(key)) for key in keys}
        if any(item.values()):
            items.append(item)
        if len(items) >= limit:
            break
    return items


def adapt_alert_comprehensive(content: str) -> dict:
    """告警综合分析契约适配器（alert_comprehensive）。

    校验 XDR 安全GPT分析所需的 8 个必填字段，并把 evidence/mindmap
    归一化为前端可直接渲染的固定键结构；缺失/非法抛 AgentCallError
    交由分析任务重试，避免把错误结构落库。
    """
    from app.agent.output_adapt import _extract_json_object
    from app.workflow.agent_client import AgentCallError

    candidate = _extract_json_object(content)
    if candidate is None:
        candidate = (content or "").strip()
    if not candidate:
        raise AgentCallError("响应为空，无法解析 alert_comprehensive JSON")
    try:
        data = json.loads(candidate)
    except (json.JSONDecodeError, TypeError) as exc:
        snippet = candidate if len(candidate) <= 120 else f"{candidate[:120]}…"
        raise AgentCallError(
            f"响应 JSON 解析失败: {exc}（输出前120字符: {snippet!r}）"
        ) from exc
    if not isinstance(data, dict):
        raise AgentCallError("响应不是 JSON 对象")

    required = (
        "verdict", "risk_level", "thinking", "narrative",
        "sections", "summary", "evidence", "mindmap",
    )
    missing = [field for field in required if field not in data]
    if missing:
        raise AgentCallError(f"响应缺少必填字段: {', '.join(missing)}")

    risk_level = _text_value(data.get("risk_level"))
    if risk_level not in _ALERT_RISK_LEVELS:
        raise AgentCallError(
            f"risk_level 非法: {risk_level!r}（须为 {'/'.join(_ALERT_RISK_LEVELS)}）"
        )
    verdict = _text_value(data.get("verdict"))
    narrative = _text_value(data.get("narrative"))
    summary = _text_value(data.get("summary"))
    thinking = _text_value(data.get("thinking"))
    if not verdict or not narrative or not summary:
        raise AgentCallError("verdict/narrative/summary 须为非空字符串")

    raw_sections = data.get("sections")
    if not isinstance(raw_sections, list) or not raw_sections:
        raise AgentCallError("sections 须为非空数组")
    sections: list[dict] = []
    for item in raw_sections:
        if isinstance(item, dict):
            title = _text_value(item.get("title")) or "分析"
            body = _text_value(item.get("content"))
        elif isinstance(item, str):
            title, body = "分析", item.strip()
        else:
            continue
        if body:
            sections.append({"title": title, "content": body})
    if not sections:
        raise AgentCallError("sections 须包含至少一个非空分析小节")

    raw_evidence = data.get("evidence")
    if not isinstance(raw_evidence, dict):
        raise AgentCallError("evidence 须为对象")
    evidence: dict = {}
    for side in ("src", "dst"):
        node = raw_evidence.get(side)
        node = node if isinstance(node, dict) else {}
        evidence[side] = {key: _text_value(node.get(key)) for key in _ALERT_ENDPOINT_KEYS}
    for key in _ALERT_EVIDENCE_TEXT_KEYS:
        evidence[key] = _text_value(raw_evidence.get(key))

    raw_mindmap = data.get("mindmap")
    if not isinstance(raw_mindmap, dict):
        raise AgentCallError("mindmap 须为对象")
    asset_raw = raw_mindmap.get("asset")
    asset_raw = asset_raw if isinstance(asset_raw, dict) else {}
    basic_raw = raw_mindmap.get("basic")
    basic_raw = basic_raw if isinstance(basic_raw, dict) else {}
    intel_raw = raw_mindmap.get("threat_intel")
    intel_raw = intel_raw if isinstance(intel_raw, dict) else {}
    periodic_raw = raw_mindmap.get("periodic")
    periodic_raw = periodic_raw if isinstance(periodic_raw, dict) else {}
    mindmap = {
        "asset": {key: _text_value(asset_raw.get(key)) for key in _ALERT_MINDMAP_ASSET_KEYS},
        "basic": {
            "direction": _text_value(basic_raw.get("direction")),
            "verdict": _text_value(basic_raw.get("verdict")),
        },
        "threat_intel": {"result": _text_value(intel_raw.get("result"))},
        "periodic": {"result": _text_value(periodic_raw.get("result"))},
    }

    confidence = data.get("confidence")
    if confidence is not None:
        try:
            confidence = float(confidence)
            if confidence > 1:
                confidence = confidence / 100 if confidence <= 100 else 1.0
            confidence = max(0.0, min(1.0, confidence))
        except (TypeError, ValueError):
            confidence = None

    return {
        "headline": _text_value(data.get("headline")),
        "verdict": verdict,
        "risk_level": risk_level,
        "confidence": confidence,
        "thinking": thinking,
        "narrative": narrative,
        "root_cause": _text_value(data.get("root_cause")),
        "attack_chain": _object_list(data.get("attack_chain"), _ALERT_CHAIN_KEYS, 8),
        "sections": sections,
        "risk_basis": _object_list(data.get("risk_basis"), _ALERT_RISK_BASIS_KEYS, 6),
        "summary": summary,
        "recommendation": _text_value(data.get("recommendation")),
        "evidence": evidence,
        "mindmap": mindmap,
    }


def _validate_reason_modules(reasons: list[str]) -> None:
    """校验 reasons 的 5 要素模块前缀齐全且顺序正确（前端卡片按名取字段）。

    任一模块缺失或顺序错乱都会导致卡片字段错位/内容缺失，此时抛出
    AgentCallError 交由调用方重试，而不是把错误结构落库。
    """
    from app.core.ticket_analyst.prompt import REASON_ELEMENTS
    from app.workflow.agent_client import AgentCallError

    text = "\n".join(reasons)
    cursor = 0
    missing: list[str] = []
    for prefix, _desc in REASON_ELEMENTS:
        idx = text.find(prefix, cursor)
        if idx < 0:
            missing.append(prefix)
            continue
        cursor = idx + len(prefix)
    if missing:
        raise AgentCallError(
            "reasons 缺少 5 要素模块（须按顺序输出 "
            + "→".join(p for p, _ in REASON_ELEMENTS)
            + "）: "
            + "".join(missing)
        )


def adapt_ticket_analyst(content: str) -> dict:
    """工单研判契约适配器：严格 3 字段（risk_level/action/reasons）。

    - risk_level 须在前端展示词汇表内（严重/高危/高/中危/中/低危/低）
    - action 须为 ban/monitor/ignore
    - reasons 须为非空字符串数组
    - 多余字段剥离（保证落库形态，不浪费重试）
    缺字段/词汇非法抛 AgentCallError，由调用方重试。
    """
    from app.agent.output_adapt import _extract_json_object
    from app.core.ticket_analyst.rules import ACTIONS, RISK_LEVELS
    from app.workflow.agent_client import AgentCallError

    candidate = _extract_json_object(content)
    if candidate is None:
        candidate = (content or "").strip()
    if not candidate:
        raise AgentCallError("响应为空，无法解析 ticket_analyst JSON")
    try:
        data = json.loads(candidate)
    except (json.JSONDecodeError, TypeError) as exc:
        snippet = candidate if len(candidate) <= 120 else f"{candidate[:120]}…"
        raise AgentCallError(
            f"响应 JSON 解析失败: {exc}（输出前120字符: {snippet!r}）"
        ) from exc
    if not isinstance(data, dict):
        raise AgentCallError("响应不是 JSON 对象")
    missing = [f for f in ("risk_level", "action", "reasons") if f not in data]
    if missing:
        raise AgentCallError(f"响应缺少必填字段: {', '.join(missing)}")
    risk_level = str(data["risk_level"]).strip()
    if risk_level not in RISK_LEVELS:
        raise AgentCallError(f"risk_level 非法: {risk_level!r}（须为 {'/'.join(RISK_LEVELS)}）")
    action = str(data["action"]).strip()
    if action not in ACTIONS:
        raise AgentCallError(f"action 非法: {action!r}（须为 {'/'.join(ACTIONS)}）")
    reasons = data["reasons"]
    if not isinstance(reasons, list) or not reasons:
        raise AgentCallError("reasons 须为非空字符串数组")
    reasons = [str(r) for r in reasons if str(r).strip()]
    if not reasons:
        raise AgentCallError("reasons 须为非空字符串数组")
    _validate_reason_modules(reasons)
    extra = [k for k in data if k not in ("risk_level", "action", "reasons")]
    if extra:
        logger.warning("ticket_analyst 输出含多余字段，已剥离: %s", extra)
    return {"risk_level": risk_level, "action": action, "reasons": reasons}


def _log_invoke(ctx: RunContext) -> None:
    logger.info(
        "invoke_agent agent_id=%s engine=%s channel=%s output_mode=%s stream=%s user_id=%s",
        ctx.agent_id,
        ctx.engine,
        ctx.channel,
        ctx.output_mode,
        ctx.stream,
        ctx.user_id,
    )


def _load_agent(db: Session, agent_id: int | None, agent: Agent | None) -> Agent:
    if agent is not None:
        return agent
    if agent_id is None:
        raise ValueError("agent_id or agent is required")
    row = db.query(Agent).filter(Agent.id == agent_id).first()
    if row is None:
        raise ValueError(f"Agent not found: {agent_id}")
    return row


def _normalize_user(user):
    if user is not None:
        return user
    return SimpleNamespace(id=0, username="runtime-system", role=None, role_id=None)


def _parse_input(input_data: str | dict) -> tuple[str, dict]:
    if isinstance(input_data, dict):
        return json.dumps(input_data, ensure_ascii=False), input_data
    text = input_data or ""
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return text, parsed
    except (json.JSONDecodeError, TypeError):
        pass
    return text, {"input": text}


def _resolve_system_prompt(
    db: Session,
    agent: Agent,
    override,
    *,
    for_decision: bool = False,
    extra_skill_ids: list[int] | None = None,
) -> str | None:
    if override is not None and getattr(override, "system_prompt", None) is not None:
        # 自定义 system_prompt 也不能绕过当前时间块（与常规组装路径保持一致）
        from app.agent.prompt_assembler import _append_time_block

        return _append_time_block(override.system_prompt)
    if for_decision:
        return assemble_system_prompt(db, agent, allow_none=True)
    return assemble_system_prompt(
        db,
        agent,
        fallback_prompt="你是一个智能助手，请根据用户输入给出有帮助的回答。",
        extra_skill_ids=extra_skill_ids,
    )


def build_hermes_executor(
    db: Session,
    agent: Agent,
    user,
    *,
    override=None,
    system_prompt: str | None = None,
    restrict_framework_tools: bool = False,
    disable_output_escalation: bool = False,
    llm_max_attempts: int = 4,
    llm_total_timeout: float | None = None,
    tight_tool_budget: bool = False,
    context_token_budget: int | None = None,
    trigger_type: str = "agent_test",
):
    from app.agent.hermes import HermesAgentExecutor

    if system_prompt is None:
        system_prompt = _resolve_system_prompt(db, agent, override)
    return HermesAgentExecutor(
        db=db,
        agent=agent,
        user=_normalize_user(user),
        override=override,
        system_prompt=system_prompt,
        restrict_framework_tools=restrict_framework_tools,
        disable_output_escalation=disable_output_escalation,
        llm_max_attempts=llm_max_attempts,
        llm_total_timeout=llm_total_timeout,
        tight_tool_budget=tight_tool_budget,
        context_token_budget=context_token_budget,
        trigger_type=trigger_type,
    )


async def _collect_hermes_text(executor, user_message: str, session_id: str) -> str:
    final_text = ""
    async for event in executor.run(user_message, session_id=session_id):
        etype = event.get("type") if isinstance(event, dict) else getattr(event, "type", None)
        if etype == "done":
            final_text = (
                event.get("content", "")
                if isinstance(event, dict)
                else getattr(event, "content", "")
            ) or final_text
        elif etype == "error":
            msg = (
                event.get("message", "hermes error")
                if isinstance(event, dict)
                else getattr(event, "message", "hermes error")
            )
            raise RuntimeError(msg)
    return final_text


async def invoke_agent(
    *,
    db: Session,
    agent_id: int | None = None,
    agent: Agent | None = None,
    input: str | dict,
    user,
    channel: str = "api",
    stream: bool = False,
    output_mode: str = OUTPUT_MODE_CHAT,
    override=None,
    session_id: str = "default",
    history: list[dict] | None = None,
) -> AgentInvokeResult:
    if stream:
        raise ValueError("stream=True 请使用 invoke_agent_sse()")

    agent = _load_agent(db, agent_id, agent)
    engine = resolve_engine(agent)
    user = _normalize_user(user)
    user_id = getattr(user, "id", None)

    ctx = RunContext(
        agent_id=agent.id,
        engine=engine,
        channel=channel,
        output_mode=output_mode,
        user_id=user_id,
        stream=False,
    )
    _log_invoke(ctx)

    user_message, payload = _parse_input(input)
    for_decision = output_mode in (
        OUTPUT_MODE_SOC_DECISION,
        OUTPUT_MODE_BAN_RISK_ANALYZE,
        OUTPUT_MODE_TICKET_ANALYST,
        OUTPUT_MODE_ALERT_COMPREHENSIVE,
    )
    system_prompt = _resolve_system_prompt(db, agent, override, for_decision=for_decision)
    is_alert_analysis = output_mode == OUTPUT_MODE_ALERT_COMPREHENSIVE
    executor = build_hermes_executor(
        db,
        agent,
        user,
        override=override,
        system_prompt=system_prompt,
        restrict_framework_tools=is_alert_analysis,
        disable_output_escalation=is_alert_analysis,
        llm_max_attempts=2 if is_alert_analysis else 4,
        llm_total_timeout=180.0 if is_alert_analysis else None,
        tight_tool_budget=is_alert_analysis,
        # 分析通道请求前预算：估算输入超过该 token 数时先压缩历史工具结果
        context_token_budget=24000 if is_alert_analysis else None,
        # 监控来源：仅告警综合分析单独标记，其余通道沿用“智能体对话”（监控页按该取值筛选与展示）
        trigger_type="alert_analysis" if is_alert_analysis else "agent_test",
    )
    _LINKAGE_CHANNELS = frozenset({
        "ban_workflow", "workflow", "workflow_ai_agent", "ticket_analyst", "alert_analysis",
    })
    if channel in _LINKAGE_CHANNELS:
        from app.database import LinkageSessionLocal, close_db_session

        executor._session_factory = LinkageSessionLocal
        executor.tool_engine._session_factory = LinkageSessionLocal
        close_db_session(db)
        executor.db = None
        executor.tool_engine.db = None
    if history:
        executor.load_history(history)

    try:
        final_text = await _collect_hermes_text(executor, user_message, session_id)
    except Exception as exc:
        # 执行失败时也带出已实际发起的模型请求数，供调用方统计重试开销
        calls = int(getattr(executor, "_llm_call_count", 0) or 0)
        if calls:
            exc.llm_calls = calls
        raise
    new_messages = executor.get_new_messages()

    # Hermes 执行器在流式响应中累计 token 用量；0 视为未知，避免写入误导性的 0
    usage = getattr(executor, "_token_usage", None) or {}
    input_tokens = int(usage.get("input_tokens") or 0) or None
    output_tokens = int(usage.get("output_tokens") or 0) or None

    if output_mode == OUTPUT_MODE_SOC_DECISION:
        src_ip = (
            payload.get("src_ip")
            or payload.get("ip")
            or payload.get("target_ip")
            or "unknown"
        )
        decision = adapt_soc_decision(final_text, str(src_ip))
        return AgentInvokeResult(
            response=final_text,
            messages=new_messages,
            decision=decision,
            raw={**decision, "messages": new_messages, "logs": []},
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )

    if output_mode == OUTPUT_MODE_BAN_RISK_ANALYZE:
        decision = adapt_ban_risk_analyze(final_text)
        return AgentInvokeResult(
            response=final_text,
            messages=new_messages,
            decision=decision,
            raw=decision,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )

    if output_mode == OUTPUT_MODE_ALERT_COMPREHENSIVE:
        decision = adapt_alert_comprehensive(final_text)
        return AgentInvokeResult(
            response=final_text,
            messages=new_messages,
            decision=decision,
            raw=decision,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            llm_calls=int(getattr(executor, "_llm_call_count", 0) or 0),
        )

    if output_mode == OUTPUT_MODE_TICKET_ANALYST:
        decision = adapt_ticket_analyst(final_text)
        return AgentInvokeResult(
            response=final_text,
            messages=new_messages,
            decision=decision,
            raw=decision,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )

    return AgentInvokeResult(
        response=final_text,
        messages=new_messages,
        raw={"response": final_text, "messages": new_messages},
        input_tokens=input_tokens,
        output_tokens=output_tokens,
    )


async def invoke_agent_sse(
    *,
    db: Session,
    agent_id: int | None = None,
    agent: Agent | None = None,
    input: str | dict,
    user,
    channel: str = "api",
    override=None,
    session_id: str = "default",
    history: list[dict] | None = None,
    executor_holder: list | None = None,
    skill_ids: list[int] | None = None,
) -> AsyncIterator[str]:
    agent = _load_agent(db, agent_id, agent)
    engine = resolve_engine(agent)
    user = _normalize_user(user)
    user_id = getattr(user, "id", None)

    ctx = RunContext(
        agent_id=agent.id,
        engine=engine,
        channel=channel,
        output_mode=OUTPUT_MODE_CHAT,
        user_id=user_id,
        stream=True,
    )
    _log_invoke(ctx)

    user_message, _payload = _parse_input(input)
    system_prompt = _resolve_system_prompt(db, agent, override, extra_skill_ids=skill_ids)
    executor = build_hermes_executor(
        db, agent, user, override=override, system_prompt=system_prompt,
    )
    if history:
        executor.load_history(history)
    if executor_holder is not None:
        executor_holder.append(executor)

    from app.agent.hermes.sse import sse_stream

    async for chunk in sse_stream(executor, user_message, session_id=session_id):
        yield chunk
