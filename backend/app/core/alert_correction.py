# -*- coding: utf-8 -*-
"""安全GPT分析结果人工纠正：澄清交互 → 经验规则生成 → 自动分类入库 → 后续分析调用。

流程（每轮一次模型调用，由 API 同步触发）：
1. 安全专家在告警的「安全GPT分析」区域提交结构化纠正（纠正说明 / 正确判定结论 / 处置参考）；
2. 模型判断输入是否足以形成可复用规则：表述模糊、关键判定维度缺失或不足以标准化时，
   输出澄清问题（最多 ``MAX_QUESTIONS`` 个）请专家补充，否则直接输出经验规则；
3. 澄清轮次达到 ``MAX_ROUNDS`` 后强制生成规则；仍无法生成则会话置为失败；
4. 生成的规则按特征自动分类：
   - 运营规则库（ops_rule）：判定条件可基于标准告警字段表达，且能命中来源告警；
   - 知识库（knowledge）：无法用字段条件表达，按研判知识写入系统知识库「安全GPT经验规则库」；
5. 后续告警分析前匹配启用的经验规则并注入分析上下文，命中情况写入调用记录，
   用于观测规则被调用与被采纳的效果。
"""
from __future__ import annotations

import json
import logging
import time
from datetime import timedelta
from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.timezone import beijing_now
from app.models.alert_correction import (
    AlertCorrectionSession,
    AlertCorrectionTurn,
    AlertExperienceRule,
    AlertExperienceRuleHit,
    LIBRARY_KNOWLEDGE,
    LIBRARY_LABELS,
    LIBRARY_OPS_RULE,
    SESSION_CANCELLED,
    SESSION_CLARIFYING,
    SESSION_COMPLETED,
    SESSION_FAILED,
    SESSION_PROCESSING,
    TURN_CLARIFY,
    TURN_ERROR,
    TURN_PROCESSING,
    TURN_RULE,
)

logger = logging.getLogger(__name__)

# 澄清轮次上限：达到后本轮强制生成规则
MAX_ROUNDS = 6
# 每轮最多提出的澄清问题数
MAX_QUESTIONS = 3
MAX_NAME_LEN = 80
MAX_VERDICT_LEN = 60
MAX_KEYWORDS = 8
MAX_KEYWORD_LEN = 40
RISK_LEVELS = ("严重", "高危", "中危", "低危", "信息")
# 经验规则写入的系统知识库名称（不存在时自动创建）
EXPERIENCE_KB_NAME = "安全GPT经验规则库"
EXPERIENCE_KB_DESCRIPTION = "安全专家人工纠正安全GPT分析结果后沉淀的研判经验，由人工纠正流程自动写入。"
# 单次分析注入的经验规则条数上限
MAX_APPLIED_RULES = 5
# 注入分析上下文的规则字段
_CONTEXT_RULE_KEYS = (
    "id", "name", "library", "library_label", "verdict", "risk_level", "statement", "reasoning",
    "scope_note", "conditions_text", "disposal",
)
# 交互轮次处理中超过该分钟数仍未写回结果，视为中断并回收（可重试）
STALE_MINUTES = 10
# GPT 结论与规则结论的字符二元组重合度达到该值，视为采纳了规则
ADOPT_SIMILARITY = 0.5
# 运营规则库规则的存储位置标识
OPS_RULE_LIBRARY_LABEL = "运营规则 / 经验规则"

# 送入模型的告警关键字段（值统一转成文本）
_BRIEF_FIELDS = (
    "alert_name", "risk_level_name", "severity", "threat_class", "threat_type",
    "threat_sub_type", "src_ip", "src_port", "dst_ip", "dst_port", "host_ip",
    "protocol", "direction_name", "attack_state_name", "stage_name", "risk_tag",
    "attck_technique", "device_type", "url", "domain", "http_method", "http_status",
    "file_name", "virus_name", "description", "recommendation",
)
_BRIEF_MAX_CHARS = 600


class CorrectionError(Exception):
    """纠正流程业务错误（消息可直接展示给用户）。"""


class LLMReply:
    """一次模型调用的结果。"""

    def __init__(self, text: str = "", model_name: str = "", input_tokens: int | None = None,
                 output_tokens: int | None = None, duration_ms: int | None = None):
        self.text = text
        self.model_name = model_name
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        self.duration_ms = duration_ms


# ===== 文本工具 =====

def _text(value: Any, limit: int | None = None) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple, set)):
        value = "、".join(_text(item) for item in value if _text(item))
    elif isinstance(value, dict):
        value = json.dumps(value, ensure_ascii=False, default=str)
    out = str(value).strip()
    return out[:limit] if limit and len(out) > limit else out


def _load_json(raw: Any, default: Any) -> Any:
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw) if raw else default
    except (TypeError, ValueError):
        return default


def alert_brief(alert: Any) -> dict:
    """告警关键字段 → 文本字典（送入纠正对话与规则匹配）。"""
    out: dict[str, str] = {}
    for field in _BRIEF_FIELDS:
        value = _text(_load_json(getattr(alert, field, None), getattr(alert, field, None)), _BRIEF_MAX_CHARS)
        if value:
            out[field] = value
    return out


def result_snapshot(result: Any) -> dict:
    """安全GPT分析结论快照：被纠正的原始结论，随会话留档。"""
    if not isinstance(result, dict):
        return {}
    return {key: _text(result.get(key), 1200) for key in (
        "verdict", "risk_level", "headline", "summary", "recommendation", "root_cause",
    ) if _text(result.get(key))}


def extract_json(text: str) -> dict | None:
    """从模型输出提取 JSON 对象：兼容代码块包裹与前后解释文字。"""
    cleaned = (text or "").strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    candidates = [cleaned, cleaned[cleaned.find("{"): cleaned.rfind("}") + 1]]
    for candidate in candidates:
        if not candidate.strip().startswith("{"):
            continue
        try:
            data = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(data, dict):
            return data
    return None


# ===== 提示词 =====

def _condition_fields() -> list[dict]:
    """规则条件可用的标准告警字段（含中文名）。"""
    from app.models.alert_event import AlertEvent

    from app.core import alert_ops_rules as ops

    columns = set(AlertEvent.__table__.columns.keys())
    return [
        {"field": field, "label": label}
        for field, label in ops.FIELD_LABELS.items()
        if field in columns
    ]


def _condition_ops() -> list[dict]:
    from app.core import alert_ops_rules as ops

    return [{"op": op, "label": label} for op, label in ops.OP_LABELS.items() if op in ops.VALID_OPS]


def build_system_prompt() -> str:
    return f"""你是安全运营平台的「经验规则提炼助手」。安全专家发现某条告警的「安全GPT分析」结论有误并提交了人工纠正，\
你负责与专家协作，把这次纠正提炼成一条可被告警分析智能体复用的标准化经验规则。

# 每轮输入（JSON）
- alert：被纠正告警的关键字段
- gpt_result：安全GPT当时的分析结论（verdict / risk_level / headline / summary / recommendation / root_cause）
- correction：专家的结构化纠正内容：error_description（纠正说明）、correct_verdict（正确判定结论）、\
risk_level、disposal（处置参考）、error_fields（被纠正的维度）
- history：此前的澄清问答记录，每项 {{round, questions, answers}}
- expert_input：专家本轮提交的内容（首轮即 correction，之后为对上一轮澄清问题的回答）
- round：当前轮次；force_rule 为 true 时本轮必须输出规则，不得再提问
- condition_fields / condition_ops：规则条件可用的标准告警字段与操作符

# 输出要求
每轮只输出一个 JSON 对象，不要 markdown 代码块，不要任何解释文字。

信息不足时输出澄清：
{{"status": "clarify", "understanding": "对专家纠正内容的当前理解，1-2 句", \
"questions": [{{"question": "向专家提出的一个具体问题", "dimension": "判定结论/判定条件/特征匹配/处置参考/适用范围", \
"reason": "需要补充的原因", "example": "可参照的回答示例"}}]}}

信息充分时输出规则：
{{"status": "rule", "rule": {{"name": "规则名称，{MAX_NAME_LEN} 字以内", \
"verdict": "正确判定结论，{MAX_VERDICT_LEN} 字以内", "risk_level": "严重/高危/中危/低危/信息", \
"statement": "规则内容：在什么条件下应判定为什么", "reasoning": "判定依据", \
"conditions": {{"logic": "all", "items": []}}, "keywords": ["特征关键词"], \
"disposal": "处置参考", "scope_note": "适用范围与例外"}}}}

# 何时必须澄清
专家输入存在以下任一情况时必须澄清，不得替专家猜测：
1. 表述模糊：纠正说明笼统（如只写「分析错了」「结论不对」），没有说明错在哪里、正确结论的依据是什么；
2. 关键判定维度缺失：缺少正确判定结论，或没有说明依据哪些特征（告警名称、威胁类型、请求与响应特征、\
资产或来源属性等）得出该结论；
3. 不足以形成标准化可复用规则：只能说明这一条告警的情况，无法归纳出同类告警都满足的判定条件与特征匹配方式。
以上情况都不存在时直接生成规则。每轮最多 {MAX_QUESTIONS} 个问题，每个问题只问一件事。
history 中专家已回答过的内容不要重复追问；专家明确表示无法补充的信息不再追问，按已有信息生成规则并在 \
scope_note 中写明局限。force_rule 为 true 时必须输出规则。

# 规则要求
- statement 必须是可直接复用的判定语句，写清「满足什么条件 → 判定为什么结论」；
- conditions 使用标准告警模型字段的条件树，结构与运营规则一致：\
{{"logic": "all|any", "items": [{{"field": "字段名", "op": "操作符", "value": "比较值"}} | {{"type": "group", "logic": "all|any", "items": []}}]}}，\
字段与操作符只能取自 condition_fields / condition_ops；规则无法用字段条件表达时输出空条件 \
{{"logic": "all", "items": []}}，不要编造字段；
- keywords 给出 2-{MAX_KEYWORDS} 个用于匹配同类告警的特征关键词（告警名称片段、威胁类型、接口路径、工具名、协议等），\
不要填写「告警」「攻击」这类过于宽泛的词；
- disposal 写清处置对象、动作与验证方法；verdict 与 correction.correct_verdict 保持一致，专家未填写时按你的研判填写；
- risk_level 取专家给出的等级，专家未给出时按你的研判填写。"""


def build_turn_input(
    brief: dict, gpt_result: dict, correction: dict, history: list[dict],
    expert_input: Any, round_no: int, force_rule: bool,
) -> str:
    return json.dumps({
        "alert": brief,
        "gpt_result": gpt_result,
        "correction": correction,
        "history": history,
        "expert_input": expert_input,
        "round": round_no,
        "force_rule": force_rule,
        "condition_fields": _condition_fields(),
        "condition_ops": _condition_ops(),
    }, ensure_ascii=False, default=str)


# ===== 规则校验与分类 =====

def _normalize_conditions(raw: Any) -> dict | None:
    """模型给出的条件 → 合法条件树；不合法或为空返回 None（按知识库规则处理）。"""
    from app.models.alert_event import AlertEvent

    from app.core import alert_ops_rules as ops

    if not isinstance(raw, dict) or not isinstance(raw.get("items"), list) or not raw["items"]:
        return None
    try:
        return ops.normalize_conditions(raw, set(AlertEvent.__table__.columns.keys()))
    except ValueError:
        return None


def normalize_rule(raw: Any) -> tuple[dict | None, list[str]]:
    """模型输出的规则 → 规范化字典；必填项缺失时返回 ``(None, 缺失项说明)``。"""
    if not isinstance(raw, dict):
        return None, ["正确判定结论", "规则内容"]
    rule = {
        "name": _text(raw.get("name"), MAX_NAME_LEN),
        "verdict": _text(raw.get("verdict"), MAX_VERDICT_LEN),
        "risk_level": _text(raw.get("risk_level")),
        "statement": _text(raw.get("statement"), 2000),
        "reasoning": _text(raw.get("reasoning"), 2000),
        "conditions": _normalize_conditions(raw.get("conditions")),
        "disposal": _text(raw.get("disposal"), 2000),
        "scope_note": _text(raw.get("scope_note"), 1000),
    }
    keywords: list[str] = []
    for item in raw.get("keywords") if isinstance(raw.get("keywords"), list) else []:
        keyword = _text(item, MAX_KEYWORD_LEN)
        if keyword and keyword not in keywords:
            keywords.append(keyword)
    rule["keywords"] = keywords[:MAX_KEYWORDS]
    missing = [label for key, label in (
        ("verdict", "正确判定结论"), ("statement", "规则内容"),
    ) if not rule[key]]
    return (None, missing) if missing else (rule, [])


def classify_rule(alert: Any, rule: dict) -> tuple[str, str]:
    """按规则特征自动判断存储位置。

    判定条件能基于标准告警字段表达、且能命中来源告警的规则进入运营规则库（可精确匹配同类告警）；
    其余规则（条件缺失、不合法或与来源告警不符）作为研判知识进入知识库，按特征关键词匹配。
    """
    from app.core import alert_ops_rules as ops

    conditions = rule.get("conditions")
    if conditions is None:
        return LIBRARY_KNOWLEDGE, "判定条件无法用标准告警字段表达，按研判知识存入知识库"
    values = ops.extract_values(alert, ops.condition_fields(conditions) | {"host_ip", "dst_ip", "src_ip", "threat_class"})
    matcher = {"conditions": conditions, "scope": "all", "trigger_types": []}
    if ops.rule_matches(matcher, values):
        return LIBRARY_OPS_RULE, "判定条件可基于标准告警字段精确匹配且命中来源告警，存入运营规则库"
    return LIBRARY_KNOWLEDGE, "判定条件未能命中来源告警，按研判知识存入知识库"


def conditions_text(conditions: Any) -> str:
    from app.core import alert_ops_rules as ops

    tree = _load_json(conditions, None) if not isinstance(conditions, dict) else conditions
    if not isinstance(tree, dict) or not tree.get("items"):
        return ""
    try:
        return ops._cond_text(tree)
    except (KeyError, TypeError, AttributeError):
        return ""


def rule_to_dict(rule: AlertExperienceRule) -> dict:
    library = rule.library or LIBRARY_KNOWLEDGE
    return {
        "id": rule.id,
        "session_id": rule.session_id,
        "alert_id": rule.alert_id,
        "alert_name": rule.alert_name or "",
        "name": rule.name,
        "library": library,
        "library_label": LIBRARY_LABELS.get(library, library),
        "library_reason": rule.library_reason or "",
        "verdict": rule.verdict,
        "risk_level": rule.risk_level or "",
        "statement": rule.statement,
        "reasoning": rule.reasoning or "",
        "conditions": _load_json(rule.conditions, {}),
        "conditions_text": conditions_text(rule.conditions),
        "keywords": _load_json(rule.keywords, []),
        "disposal": rule.disposal or "",
        "scope_note": rule.scope_note or "",
        "storage": rule.storage or {},
        "enabled": bool(rule.enabled),
        "hit_count": rule.hit_count or 0,
        "adopted_count": rule.adopted_count or 0,
        "last_hit_at": rule.last_hit_at,
        "created_by": rule.created_by or "",
        "created_at": rule.created_at,
    }


def rule_text(rule: AlertExperienceRule) -> str:
    """经验规则 → 知识库文档正文。"""
    lines = [f"【经验规则】{rule.name}", f"【判定结论】{rule.verdict}" + (f"（{rule.risk_level}）" if rule.risk_level else "")]
    cond = conditions_text(rule.conditions)
    if cond:
        lines.append(f"【判定条件】{cond}")
    lines += [f"【规则内容】{rule.statement}"]
    if rule.reasoning:
        lines.append(f"【判定依据】{rule.reasoning}")
    if rule.disposal:
        lines.append(f"【处置参考】{rule.disposal}")
    if rule.scope_note:
        lines.append(f"【适用范围】{rule.scope_note}")
    lines.append(f"【来源】告警「{rule.alert_name}」（ID {rule.alert_id}）的人工纠正")
    return "\n".join(lines)


def session_to_dict(session: AlertCorrectionSession, turns: list[AlertCorrectionTurn] | None = None,
                    rule: AlertExperienceRule | None = None) -> dict:
    data = {
        "id": session.id,
        "alert_id": session.alert_id,
        "status": session.status,
        "correction": session.correction or {},
        "original_result": session.original_result or {},
        "round_count": session.round_count or 0,
        "rule_id": session.rule_id,
        "rule": rule_to_dict(rule) if rule is not None else None,
        "error_msg": session.error_msg,
        "created_by": session.created_by or "",
        "created_at": session.created_at,
        "finished_at": session.finished_at,
        "turns": [],
    }
    for turn in turns or []:
        data["turns"].append({
            "id": turn.id,
            "round": turn.round,
            "expert_input": turn.expert_input,
            "gpt_output": turn.gpt_output,
            "status": turn.status,
            "model_name": turn.model_name or "",
            "duration_ms": turn.duration_ms,
            "input_tokens": turn.input_tokens,
            "output_tokens": turn.output_tokens,
            "error_msg": turn.error_msg,
            "created_at": turn.created_at,
        })
    return data


# ===== 模型调用 =====

def _create_llm(db: Session):
    """创建纠正对话使用的模型：告警综合分析智能体所用模型 → 默认对话模型。"""
    from app.core.alert_analyst.ensure import resolve_alert_analyst_agent
    from app.core.llm_helper import create_llm_from_config, normalize_reasoning_effort
    from app.models.llm_config import LLMConfig

    config_id = None
    try:
        agent = resolve_alert_analyst_agent(db, create=False)
        config_id = getattr(agent, "model_config_id", None)
    except Exception:  # noqa: BLE001
        logger.warning("读取告警综合分析智能体模型失败，回退默认模型", exc_info=True)
    query = db.query(LLMConfig).filter(LLMConfig.enabled.is_(True), LLMConfig.model_type == "chat")
    cfg = query.filter(LLMConfig.id == config_id).first() if config_id else None
    if cfg is None:
        cfg = query.order_by(LLMConfig.is_default.desc(), LLMConfig.id.asc()).first()
    if cfg is None or not (cfg.api_key or "").strip():
        raise CorrectionError("未配置可用的对话模型，请先在「模型设置」中配置并启用")
    # 纠正对话是结构化问答：推理模型默认用低思考深度（模型配置显式设置时以配置为准），
    # 避免思考过程占满 max_tokens 导致没有正文输出
    effort = getattr(cfg, "reasoning_effort", None) or "low"
    llm, info = create_llm_from_config(
        cfg, temperature=0.2, max_tokens=4096,
        reasoning_effort=normalize_reasoning_effort(effort) or "low",
    )
    return llm, {"config_id": cfg.id, "model_name": cfg.model_name or "", "provider": cfg.provider or ""}


async def _invoke_stream(llm: Any, system_prompt: str, user_input: str) -> LLMReply:
    """流式调用模型并拼接正文。

    OpenAI 兼容网关均以 SSE 返回（即便未声明 stream），非流式 ``ainvoke`` 会解析失败，
    因此与智能体对话一致走原生 ``create(stream=True)``；其余供应商回退 LangChain ``astream``。
    """
    raw_client = getattr(llm, "async_client", None)
    if raw_client is None or not hasattr(raw_client, "create"):
        parts: list[str] = []
        input_tokens = output_tokens = None
        async for chunk in llm.astream([
            HumanMessage(content=system_prompt), HumanMessage(content=user_input),
        ]):
            parts.append(str(getattr(chunk, "content", "") or ""))
            usage = getattr(chunk, "usage_metadata", None) or {}
            input_tokens = usage.get("input_token_count", input_tokens)
            output_tokens = usage.get("output_token_count", output_tokens)
        return LLMReply(text="".join(parts), input_tokens=input_tokens, output_tokens=output_tokens)

    api_kwargs: dict[str, Any] = {
        "model": llm.model_name,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_input},
        ],
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if llm.temperature is not None:
        api_kwargs["temperature"] = llm.temperature
    if getattr(llm, "max_tokens", None):
        api_kwargs["max_tokens"] = llm.max_tokens
    effort = (getattr(llm, "model_kwargs", None) or {}).get("reasoning_effort")
    if effort:
        api_kwargs["reasoning_effort"] = effort
    parts: list[str] = []
    reasoning_len = 0
    finish_reason = ""
    input_tokens = output_tokens = None
    async for chunk in await raw_client.create(**api_kwargs):
        usage = getattr(chunk, "usage", None)
        if usage:
            input_tokens = getattr(usage, "prompt_tokens", None) or input_tokens
            output_tokens = getattr(usage, "completion_tokens", None) or output_tokens
        if not chunk.choices:
            continue
        choice = chunk.choices[0]
        finish_reason = getattr(choice, "finish_reason", None) or finish_reason
        delta = choice.delta
        reasoning = getattr(delta, "reasoning_content", None) or getattr(delta, "reasoning", None) or ""
        reasoning_len += len(str(reasoning))
        parts.append(getattr(delta, "content", None) or "")
    text = "".join(parts).strip()
    if not text:
        if reasoning_len:
            raise ValueError(f"模型仅返回思考过程、未输出正文（finish_reason={finish_reason}，思考 {reasoning_len} 字）")
        raise ValueError("模型未返回内容（可能模型名错误或网关空流）")
    return LLMReply(text=text, input_tokens=input_tokens, output_tokens=output_tokens)


async def _call_llm(db: Session, system_prompt: str, user_input: str) -> LLMReply:
    """调用模型并记录模型调用日志；失败抛 ``CorrectionError``。"""
    from langchain_core.messages import HumanMessage

    from app.core.model_call_monitor import record_model_call

    llm, meta = _create_llm(db)
    # 模型配置已读取完毕：结束事务，归还数据库连接后再进行长耗时调用
    db.commit()
    started = time.perf_counter()
    try:
        reply = None
        # 网关偶发返回空流：自动重试一次
        for _attempt in range(2):
            try:
                reply = await _invoke_stream(llm, system_prompt, user_input)
                break
            except ValueError as exc:
                if "模型未返回内容" not in str(exc) or _attempt == 1:
                    raise
                logger.warning("人工纠正模型返回空流，重试一次: %s", exc)
    except Exception as exc:  # noqa: BLE001
        logger.warning("人工纠正模型调用失败: %s", exc)
        record_model_call(
            model_config_id=meta["config_id"], model_name=meta["model_name"], provider=meta["provider"],
            status="failed", latency_ms=int((time.perf_counter() - started) * 1000),
            error_message=str(exc), trigger_type="alert_correction",
        )
        raise CorrectionError("安全GPT响应失败，请稍后重试") from exc
    duration_ms = int((time.perf_counter() - started) * 1000)
    record_model_call(
        model_config_id=meta["config_id"], model_name=meta["model_name"], provider=meta["provider"],
        status="success", latency_ms=duration_ms, trigger_type="alert_correction",
        input_tokens=reply.input_tokens, output_tokens=reply.output_tokens,
    )
    reply.model_name = meta["model_name"]
    reply.duration_ms = duration_ms
    return reply


# ===== 规则入库 =====

async def _ensure_experience_kb(db: Session):
    from app.models.knowledge_base import KnowledgeBase

    kb = db.query(KnowledgeBase).filter(KnowledgeBase.name == EXPERIENCE_KB_NAME).first()
    if kb is not None:
        return kb
    kb = KnowledgeBase(name=EXPERIENCE_KB_NAME, description=EXPERIENCE_KB_DESCRIPTION, created_by=None)
    db.add(kb)
    db.flush()
    logger.info("已创建经验规则知识库: kb_id=%s", kb.id)
    return kb


async def store_rule(db: Session, session: AlertCorrectionSession, alert: Any, rule: dict, username: str) -> AlertExperienceRule:
    """生成经验规则记录，按特征分类并写入对应的运营规则库或知识库。"""
    from app.core.timezone import beijing_now
    from app.models.knowledge_base import KnowledgeDocument

    from app.core.kb_service import ingest_document

    library, reason = classify_rule(alert, rule)
    keywords = list(rule["keywords"])
    if not keywords:
        # 未给出特征关键词时回退为来源告警的名称与威胁类型，保证规则仍可被同类告警调用
        keywords = [item for item in (rule.get("_alert_name"), rule.get("_threat_type")) if item]
    row = AlertExperienceRule(
        session_id=session.id, alert_id=session.alert_id,
        alert_name=rule.get("_alert_name", ""), name=rule["name"] or rule["verdict"][:MAX_NAME_LEN],
        library=library, library_reason=reason, verdict=rule["verdict"], risk_level=rule["risk_level"],
        statement=rule["statement"], reasoning=rule["reasoning"],
        conditions=json.dumps(rule["conditions"], ensure_ascii=False) if rule["conditions"] else "{}",
        keywords=json.dumps(keywords, ensure_ascii=False), disposal=rule["disposal"],
        scope_note=rule["scope_note"], created_by=username,
    )
    db.add(row)
    db.flush()
    storage: dict[str, Any] = {}
    doc = kb = None
    if library == LIBRARY_OPS_RULE:
        storage["ops_rule_library"] = OPS_RULE_LIBRARY_LABEL
    else:
        kb = await _ensure_experience_kb(db)
        doc = KnowledgeDocument(
            kb_id=kb.id, title=row.name, content=rule_text(row), source_type="text",
            category="安全GPT经验规则",
            description=f"来源告警「{row.alert_name}」的人工纠正（会话 #{session.id}）",
            tags={"rule_id": row.id, "alert_id": session.alert_id, "verdict": row.verdict},
            status="parsing", progress=0,
        )
        db.add(doc)
        db.flush()
        storage["knowledge_base"] = {"kb_id": kb.id, "kb_name": kb.name, "doc_id": doc.id}
    row.storage = storage
    session.rule_id = row.id
    session.status = SESSION_COMPLETED
    session.error_msg = None
    session.finished_at = beijing_now()
    db.commit()
    logger.info("人工纠正经验规则已生成: session=%s, rule=%s, library=%s", session.id, row.id, library)
    if doc is not None and kb is not None:
        # 规则已保存：知识库文档分段入库失败不影响规则本身，文档状态会标记为失败便于在知识库中重试
        try:
            await ingest_document(db, doc, kb)
        except Exception:  # noqa: BLE001
            logger.exception("经验规则写入知识库失败（规则本身已保存）: rule=%s", row.id)
    return row


def _clarify_output(questions: list, understanding: str = "") -> dict:
    return {"status": "clarify", "understanding": _text(understanding, 500), "questions": questions}


def _normalize_questions(raw: Any) -> list[dict]:
    questions = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict) or not _text(item.get("question")):
            continue
        questions.append({
            key: _text(item.get(key), 600)
            for key in ("question", "dimension", "reason", "example") if _text(item.get(key))
        })
        questions[-1].setdefault("dimension", "判定条件")
    return questions[:MAX_QUESTIONS]


def start_turn(db: Session, session_id: int, alert_id: int, expert_input: Any) -> AlertCorrectionTurn:
    """登记一轮交互（处理中）：会话置为处理中并新增轮次记录，由调用方投递任务后提交事务。"""
    session = db.query(AlertCorrectionSession).filter(AlertCorrectionSession.id == session_id).first()
    if session is None or session.alert_id != alert_id:
        raise CorrectionError("纠正会话不存在")
    turn = AlertCorrectionTurn(
        session_id=session_id, round=(session.round_count or 0) + 1, expert_input=expert_input,
        status=TURN_PROCESSING,
    )
    db.add(turn)
    session.status = SESSION_PROCESSING
    session.error_msg = None
    db.flush()
    return turn


def fail_turn(db: Session, session: AlertCorrectionSession, turn: AlertCorrectionTurn, message: str) -> None:
    """本轮处理失败：保留专家输入与错误信息，会话回到等待补充状态以便重试。"""
    turn.status = TURN_ERROR
    turn.error_msg = message
    if session.status != SESSION_CANCELLED:
        session.status = SESSION_CLARIFYING
        session.error_msg = message
    db.commit()


async def run_turn(
    db: Session, session_id: int, alert_id: int, expert_input: Any = None, round_no: int | None = None,
) -> AlertCorrectionSession:
    """执行一轮纠正交互：调用模型，输出澄清问题或生成并入库经验规则。

    轮次记录由 ``start_turn`` 预先登记（未登记时在此补建）；同一轮次已处理过则直接返回，
    保证任务重复投递时不重复调用模型。模型调用失败时抛 ``CorrectionError``，
    本轮专家输入与错误信息仍留档。
    """
    from app.core.timezone import beijing_now

    alert_model = _alert_model()
    session = db.query(AlertCorrectionSession).filter(AlertCorrectionSession.id == session_id).first()
    alert = db.query(alert_model).filter(alert_model.id == alert_id).first()
    if session is None or alert is None:
        raise CorrectionError("纠正会话或告警不存在")
    if round_no is None:
        round_no = (session.round_count or 0) + 1
    turn = (
        db.query(AlertCorrectionTurn).filter(
            AlertCorrectionTurn.session_id == session_id, AlertCorrectionTurn.round == round_no,
        ).order_by(AlertCorrectionTurn.id.desc()).first()
    )
    if turn is None:
        turn = AlertCorrectionTurn(session_id=session_id, round=round_no, expert_input=expert_input, status=TURN_PROCESSING)
        db.add(turn)
        db.flush()
    elif turn.status == TURN_ERROR:
        # 上一轮调用失败后重试：复用本轮记录，失败的模型调用信息以最新一次为准
        turn.status, turn.error_msg = TURN_PROCESSING, None
    elif turn.status != TURN_PROCESSING:
        return session
    expert_input = turn.expert_input
    prior_turns = (
        db.query(AlertCorrectionTurn).filter(AlertCorrectionTurn.session_id == session_id)
        .order_by(AlertCorrectionTurn.round.asc(), AlertCorrectionTurn.id.asc()).all()
    )
    clarify_turns = [item for item in prior_turns if item.status == TURN_CLARIFY]
    # 每轮澄清问题的回答取下一轮的专家输入；最近一轮澄清的回答即本轮提交的内容
    history = []
    for index, item in enumerate(clarify_turns):
        answered = (
            next((following.expert_input for following in prior_turns if following.id > item.id), None)
            if index < len(clarify_turns) - 1 else expert_input
        )
        history.append({
            "round": item.round, "questions": (item.gpt_output or {}).get("questions", []),
            "answers": answered.get("answers") if isinstance(answered, dict) else [],
        })
    brief = alert_brief(alert)
    correction = dict(session.correction or {})
    gpt_result = dict(session.original_result or {})
    force_rule = round_no >= MAX_ROUNDS
    system_prompt = build_system_prompt()
    user_input = build_turn_input(brief, gpt_result, correction, history, expert_input, round_no, force_rule)
    alert_name, threat_type = brief.get("alert_name", ""), brief.get("threat_type", "")
    db.commit()  # 释放连接：以上内容已取出，模型调用期间不占用数据库连接

    try:
        reply = await _call_llm(db, system_prompt, user_input)
    except CorrectionError as exc:
        fail_turn(db, session, turn, str(exc))
        raise
    session.round_count = round_no
    turn.model_name, turn.duration_ms = reply.model_name, reply.duration_ms
    turn.input_tokens, turn.output_tokens = reply.input_tokens, reply.output_tokens
    data = extract_json(reply.text)
    status = _text(data.get("status")) if data else ""
    if data is None:
        turn.gpt_output = {"status": "unparsed", "raw": reply.text[:4000]}
        message = "安全GPT返回内容无法识别，请重试"
        fail_turn(db, session, turn, message)
        raise CorrectionError(message)
    if status == "rule" and isinstance(data.get("rule"), dict):
        rule, missing = normalize_rule(data["rule"])
        if rule is not None:
            # 专家填写的正确判定结论优先；专家未填写等级或处置参考时取规则输出
            correction_verdict = _text(correction.get("correct_verdict"), MAX_VERDICT_LEN)
            rule["verdict"] = correction_verdict or rule["verdict"]
            if rule["risk_level"] not in RISK_LEVELS:
                rule["risk_level"] = correction.get("risk_level") if correction.get("risk_level") in RISK_LEVELS else ""
            if not rule["disposal"]:
                rule["disposal"] = _text(correction.get("disposal"), 2000)
            if not rule["name"]:
                rule["name"] = rule["verdict"][:MAX_NAME_LEN]
            rule["_alert_name"], rule["_threat_type"] = alert_name, threat_type
            turn.gpt_output = {"status": "rule", "rule": {k: v for k, v in rule.items() if not k.startswith("_")}}
            turn.status = TURN_RULE
            await store_rule(db, session, alert, rule, session.created_by)
            db.refresh(turn)
            return session
        # 必填内容缺失：转为澄清，请专家补充（达到轮次上限仍缺失则失败）
        questions = [{"question": f"请补充经验规则的{'、'.join(missing)}", "dimension": "规则内容",
                      "reason": "生成的经验规则缺少必要内容，无法保存"}]
    elif status == "clarify":
        questions = _normalize_questions(data.get("questions"))
        if not questions:
            questions = [{"question": "请补充判定依据：该告警应判定为什么结论，依据哪些特征？", "dimension": "判定条件",
                          "reason": "未能识别到有效的澄清问题"}]
    else:
        turn.gpt_output = {"status": status or "unknown", "raw": reply.text[:4000]}
        message = "安全GPT返回内容无法识别，请重试"
        fail_turn(db, session, turn, message)
        raise CorrectionError(message)
    turn.gpt_output = _clarify_output(questions, _text(data.get("understanding"), 500))
    if force_rule:
        turn.status = TURN_ERROR
        turn.error_msg = f"澄清轮次已达上限（{MAX_ROUNDS} 轮），未能生成经验规则"
        session.status = SESSION_FAILED
        session.error_msg = "澄清轮次已达上限，未能生成经验规则，可发起新的人工纠正"
        session.finished_at = beijing_now()
    else:
        turn.status = TURN_CLARIFY
        session.status = SESSION_CLARIFYING
        session.error_msg = None
    db.commit()
    return session


def recover_stale_sessions(db: Session) -> int:
    """回收中断的交互轮次：处理中超过 ``STALE_MINUTES`` 分钟仍未写回结果的，置为失败并允许重试。"""
    cutoff = beijing_now() - timedelta(minutes=STALE_MINUTES)
    stale = db.query(AlertCorrectionSession).filter(
        AlertCorrectionSession.status == SESSION_PROCESSING, AlertCorrectionSession.updated_at < cutoff,
    ).all()
    for session in stale:
        turn = (
            db.query(AlertCorrectionTurn).filter(
                AlertCorrectionTurn.session_id == session.id, AlertCorrectionTurn.status == TURN_PROCESSING,
            ).order_by(AlertCorrectionTurn.id.desc()).first()
        )
        if turn is not None:
            fail_turn(db, session, turn, "安全GPT处理超时，请重试")
            logger.warning("人工纠正交互轮次处理超时已回收: session=%s, turn=%s", session.id, turn.id)
    return len(stale)


def _alert_model():
    from app.models.alert_event import AlertEvent

    return AlertEvent


def list_sessions(db: Session, alert_id: int) -> list[dict]:
    recover_stale_sessions(db)
    sessions = (
        db.query(AlertCorrectionSession).filter(AlertCorrectionSession.alert_id == alert_id)
        .order_by(AlertCorrectionSession.id.desc()).all()
    )
    if not sessions:
        return []
    ids = [item.id for item in sessions]
    turns_by_session: dict[int, list[AlertCorrectionTurn]] = {}
    for turn in (
        db.query(AlertCorrectionTurn).filter(AlertCorrectionTurn.session_id.in_(ids))
        .order_by(AlertCorrectionTurn.round.asc()).all()
    ):
        turns_by_session.setdefault(turn.session_id, []).append(turn)
    rule_ids = [item.rule_id for item in sessions if item.rule_id]
    rules = {
        row.id: row for row in db.query(AlertExperienceRule).filter(AlertExperienceRule.id.in_(rule_ids)).all()
    } if rule_ids else {}
    return [
        session_to_dict(item, turns_by_session.get(item.id, []), rules.get(item.rule_id))
        for item in sessions
    ]


# ===== 后续告警分析调用 =====

def _match_text(brief: dict) -> str:
    # 特征关键词的匹配范围：告警名称、威胁分类与类型、标签、请求特征、文件与描述
    return " ".join(
        brief.get(field, "") for field in (
            "alert_name", "threat_class", "threat_type", "threat_sub_type", "risk_tag",
            "device_type", "url", "domain", "http_method", "file_name", "virus_name", "description",
        )
    ).lower()


def match_for_alert(db: Session, alert: Any, limit: int = MAX_APPLIED_RULES) -> list[dict]:
    """匹配当前告警可用的经验规则：运营规则库规则按条件精确匹配，知识库规则按特征关键词匹配。"""
    from app.core import alert_ops_rules as ops

    rules = (
        db.query(AlertExperienceRule).filter(AlertExperienceRule.enabled == 1)
        .order_by(AlertExperienceRule.library.desc(), AlertExperienceRule.id.asc()).all()
    )
    if not rules:
        return []
    field_rules = [(row, _load_json(row.conditions, {})) for row in rules if row.library == LIBRARY_OPS_RULE]
    fields: set[str] = {"host_ip", "dst_ip", "src_ip", "threat_class"}
    for _, conditions in field_rules:
        fields |= ops.condition_fields(conditions)
    values = ops.extract_values(alert, fields)
    text = _match_text(alert_brief(alert))
    matched: list[dict] = []
    for row, conditions in field_rules:
        if ops.rule_matches({"conditions": conditions, "scope": "all", "trigger_types": []}, values):
            matched.append(row)
    for row in rules:
        if row.library == LIBRARY_OPS_RULE:
            continue
        keywords = [str(item).strip().lower() for item in _load_json(row.keywords, []) if str(item).strip()]
        if any(len(keyword) >= 2 and keyword in text for keyword in keywords):
            matched.append(row)
    # 仅保留研判所需的字段：上下文会整体序列化后送入模型，不能带时间等不可序列化的对象
    return [
        {key: item.get(key) for key in _CONTEXT_RULE_KEYS}
        for item in (rule_to_dict(row) for row in matched[:limit])
    ]


# 标准结论档位：GPT 分析输出与经验规则结论可能落在同一套取值上，需精确比较
STANDARD_VERDICTS = (
    "真实攻击成功", "真实攻击未成功", "误报", "脆弱性访问",
    "主机失陷活动", "病毒木马活动", "疑似攻击行为", "数据不足",
)


def _verdict_bigrams(value: str) -> set[str]:
    normalized = "".join(ch for ch in str(value or "") if ch.isalnum()).lower()
    return {normalized[index:index + 2] for index in range(len(normalized) - 1)}


def verdict_adopted(rule_verdict: str, gpt_verdict: str, narrative: str = "", rule_name: str = "") -> bool:
    """GPT 最终结论是否采纳了经验规则的判定结论。

    研判结论是自由文本短语（如「误报（公开站点地图文件）」与「误报：公开站点地图被正常访问」），
    采用两种信号任一成立即视为采纳：结论的字符二元组重合度不低于 ``ADOPT_SIMILARITY``；
    或分析叙述中明确引用了规则名称。
    """
    rule, gpt = _text(rule_verdict), _text(gpt_verdict)
    narrative = _text(narrative)
    if narrative and any(_text(item) and _text(item) in narrative for item in (rule_name, rule)):
        return True
    # 双方都是标准结论档位：必须完全一致，避免「真实攻击未成功」与「真实攻击成功」相似度误判
    if rule in STANDARD_VERDICTS and gpt in STANDARD_VERDICTS:
        return rule == gpt
    # 结论被显式否定（如「非误报」）时不视为采纳
    if rule and f"非{rule}" in gpt:
        return False
    # 标准结论档位是短语：一方包含另一方（如规则「误报（公开站点地图文件）」与结论「误报」）即视为采纳
    if len(rule) >= 2 and len(gpt) >= 2 and (rule in gpt or gpt in rule):
        return True
    rule_grams, gpt_grams = _verdict_bigrams(rule), _verdict_bigrams(gpt)
    if not rule_grams or not gpt_grams:
        return False
    return len(rule_grams & gpt_grams) / len(rule_grams) >= ADOPT_SIMILARITY


def record_hits(
    db: Session, applied: list[dict], alert_id: int, alert_name: str, run_id: str, gpt_verdict: str,
    narrative: str = "",
) -> None:
    """记录经验规则调用情况并累计命中数（由调用方提交事务）。"""
    from app.core.timezone import beijing_now

    if not applied:
        return
    rows = {
        row.id: row for row in db.query(AlertExperienceRule)
        .filter(AlertExperienceRule.id.in_([item["id"] for item in applied])).all()
    }
    now = beijing_now()
    for item in applied:
        row = rows.get(item["id"])
        if row is None:
            continue
        adopted = verdict_adopted(row.verdict, gpt_verdict, narrative, row.name)
        db.add(AlertExperienceRuleHit(
            rule_id=row.id, alert_id=alert_id, alert_name=alert_name or "", run_id=run_id or "",
            rule_verdict=row.verdict, gpt_verdict=gpt_verdict or "", adopted=1 if adopted else 0,
            created_at=now,
        ))
        row.hit_count = (row.hit_count or 0) + 1
        row.adopted_count = (row.adopted_count or 0) + (1 if adopted else 0)
        row.last_hit_at = now
    db.flush()


def rule_stats(db: Session, days: int = 14) -> dict:
    """经验规则积累与调用效果统计：总量、分类、调用与采纳、近 N 天趋势。"""
    from app.core.timezone import beijing_now

    def count(model, *criteria):
        return db.query(func.count(model.id)).filter(*criteria).scalar() or 0

    total = count(AlertExperienceRule)
    hit_total = count(AlertExperienceRuleHit)
    adopted_total = count(AlertExperienceRuleHit, AlertExperienceRuleHit.adopted == 1)
    start = beijing_now().replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=days - 1)
    # 趋势按天在应用侧汇总（数据量为规则数与调用数，远小于告警量），不依赖数据库日期函数
    rule_days: dict[str, int] = {}
    for (created_at,) in db.query(AlertExperienceRule.created_at).filter(AlertExperienceRule.created_at >= start).all():
        key = created_at.strftime("%Y-%m-%d")
        rule_days[key] = rule_days.get(key, 0) + 1
    hit_days: dict[str, list[int]] = {}
    hit_query = db.query(AlertExperienceRuleHit.created_at, AlertExperienceRuleHit.adopted)
    for created_at, adopted in hit_query.filter(AlertExperienceRuleHit.created_at >= start).all():
        bucket = hit_days.setdefault(created_at.strftime("%Y-%m-%d"), [0, 0])
        bucket[0] += 1
        bucket[1] += 1 if adopted else 0
    trend = []
    for offset in range(days):
        day = (start + timedelta(days=offset)).strftime("%Y-%m-%d")
        hits, adopted = hit_days.get(day, [0, 0])
        trend.append({"date": day, "rules": rule_days.get(day, 0), "hits": hits, "adopted": adopted})
    return {
        "total": total,
        "ops_rule_total": count(AlertExperienceRule, AlertExperienceRule.library == LIBRARY_OPS_RULE),
        "knowledge_total": count(AlertExperienceRule, AlertExperienceRule.library == LIBRARY_KNOWLEDGE),
        "enabled_total": count(AlertExperienceRule, AlertExperienceRule.enabled == 1),
        "hit_total": hit_total,
        "adopted_total": adopted_total,
        "adoption_rate": round(adopted_total / hit_total, 4) if hit_total else None,
        "corrections_total": count(AlertCorrectionSession),
        "completed_total": count(AlertCorrectionSession, AlertCorrectionSession.status == SESSION_COMPLETED),
        "trend": trend,
    }
