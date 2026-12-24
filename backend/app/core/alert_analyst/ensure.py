# -*- coding: utf-8 -*-
"""告警综合分析智能体幂等初始化。

- 优先按 ``ALERT_ANALYST_AGENT_ID`` 解析；未配置/未命中时按名称兜底；
- 不存在则自动创建（hermes、output_mode=alert_comprehensive、只读工具、published）；
- 带 ``_managed_by=alert_analyst`` 标记的托管智能体在提示词指纹变化后自动刷新
  system_prompt 与工具清单；手工创建/编辑的智能体不覆盖。
"""
from __future__ import annotations

import logging
import threading

from sqlalchemy.orm import Session

from app.core.alert_analyst.prompt import (
    AGENT_DESCRIPTION,
    AGENT_NAME,
    build_system_prompt,
    prompt_version,
)

logger = logging.getLogger(__name__)

_MANAGED_BY = "alert_analyst"
_PROMPT_VARIABLES_KEY = "_prompt_version"
_CREATE_LOCK = threading.Lock()

# 只读工具：封禁状态、威胁情报、白名单、资产、封禁时长；禁止任何写操作工具
# 威胁情报内外网 IP 统一用知道创宇（内网威胁情报接口已不可用，返回 404）
DEFAULT_TOOLS = [
    "query_banned_ip",
    "get_threat_互联网_知道创宇ip_analysis",
    "check_whitelist",
    "calculate_ban_duration",
    "search_assets",
]
DEFAULT_ASSET_TYPES = ["host_asset", "network_segment"]
DEFAULT_TOOL_CONFIGS = {
    "guardrails": {
        "warnings_enabled": True,
        "hard_stop_enabled": True,
        "warn_after": {
            "exact_failure": 2,
            "same_tool_failure": 3,
            "idempotent_no_progress": 2,
        },
        "hard_stop_after": {
            "exact_failure": 5,
            "same_tool_failure": 8,
            "idempotent_no_progress": 5,
        },
    }
}


def resolve_alert_analyst_agent(db: Session, create: bool = True):
    """解析（可选创建）告警综合分析智能体，返回 Agent 或 None。"""
    from app.config import settings
    from app.models.agent import Agent

    configured = int(getattr(settings, "ALERT_ANALYST_AGENT_ID", 0) or 0)
    if configured > 0:
        agent = db.query(Agent).filter(Agent.id == configured).first()
        if agent is not None:
            return agent
        logger.warning(
            "ALERT_ANALYST_AGENT_ID=%s 未命中，回退按名称解析: %s",
            configured,
            AGENT_NAME,
        )

    agent = db.query(Agent).filter(Agent.name == AGENT_NAME).first()
    if agent is not None:
        return agent
    if not create:
        return None

    with _CREATE_LOCK:
        agent = db.query(Agent).filter(Agent.name == AGENT_NAME).first()
        if agent is not None:
            return agent
        return _create_managed_agent(db)


def _create_managed_agent(db: Session):
    from app.models.agent import Agent

    agent = Agent(
        name=AGENT_NAME,
        description=AGENT_DESCRIPTION,
        system_prompt=build_system_prompt(),
        model_config_id=_resolve_model_config_id(db),
        temperature=0.2,
        max_tokens=4096,
        # 该模型在 medium 下思考易失控（两次实测均耗尽 8192 输出上限且未产出结论），low 约 2 分钟出完整结论
        reasoning_effort="low",
        max_iterations=3,
        context_turns=2,
        enable_memory=False,
        tone_style="professional",
        enabled_tools=list(DEFAULT_TOOLS),
        enabled_kbs=[],
        enabled_skills=[],
        enabled_asset_types=list(DEFAULT_ASSET_TYPES),
        enabled_workflows=[],
        tool_configs=dict(DEFAULT_TOOL_CONFIGS),
        engine="hermes",
        output_mode="alert_comprehensive",
        publish_status="published",
        created_by=None,
        variables={
            "_managed_by": _MANAGED_BY,
            _PROMPT_VARIABLES_KEY: prompt_version(),
        },
    )
    db.add(agent)
    db.commit()
    db.refresh(agent)
    logger.info(
        "已自动创建告警综合分析智能体: id=%s, prompt_version=%s",
        agent.id,
        prompt_version(),
    )
    return agent


def _resolve_model_config_id(db: Session):
    """解析默认模型：默认且启用的 chat 模型 → 首个启用的 chat 模型 → None。"""
    from app.models.llm_config import LLMConfig

    cfg = (
        db.query(LLMConfig)
        .filter(
            LLMConfig.model_type == "chat",
            LLMConfig.enabled.is_(True),
        )
        .order_by(LLMConfig.is_default.desc(), LLMConfig.id.asc())
        .first()
    )
    return getattr(cfg, "id", None) if cfg is not None else None


def _sync_managed_params(db: Session, agent) -> bool:
    """托管智能体提示词与工具清单同步；手工智能体不覆盖。"""
    if not isinstance(agent.variables, dict):
        return False
    if agent.variables.get("_managed_by") != _MANAGED_BY:
        return False
    changed = False
    current = prompt_version()
    if agent.variables.get(_PROMPT_VARIABLES_KEY) != current:
        agent.system_prompt = build_system_prompt()
        agent.variables = {**agent.variables, _PROMPT_VARIABLES_KEY: current}
        changed = True
    # 工具名迁移：历史失效名 get_threat_互联网 → 真实 HTTP 情报工具；
    # get_threat_内网 对应的情报接口已不可用，一并移除
    retired = ("get_threat_互联网", "get_threat_内网")
    tools = [name for name in (agent.enabled_tools or []) if name not in retired]
    for name in DEFAULT_TOOLS:
        if name not in tools:
            tools.append(name)
    if tools != (agent.enabled_tools or []):
        agent.enabled_tools = tools
        changed = True
    # 输出预算同步：实测输出 p99 约 2.4K token，固定 4096 避免 8192 上限下长思考拖慢或超时
    if int(getattr(agent, "max_tokens", 0) or 0) != 4096:
        agent.max_tokens = 4096
        changed = True
    # 迭代上限收紧：取证结果已由平台预取，正常一次调用即出结论，多轮工具调用只会放大上下文与耗时
    if int(getattr(agent, "max_iterations", 0) or 0) != 3:
        agent.max_iterations = 3
        changed = True
    if changed:
        db.commit()
        logger.info("告警综合分析智能体参数已同步: agent_id=%s, prompt_version=%s", agent.id, current)
    return changed


def ensure_alert_analyst_agent(db: Session) -> None:
    """幂等入口：解析/创建智能体并同步托管提示词（启动时调用）。"""
    try:
        agent = resolve_alert_analyst_agent(db)
        if agent is not None:
            _sync_managed_params(db, agent)
    except Exception:  # noqa: BLE001
        logger.exception("告警综合分析智能体初始化失败（不影响启动，首次调用时惰性重试）")
