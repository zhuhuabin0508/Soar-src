"""HermesAgentExecutor：Hermes 风格 ReAct 执行器。

集成 ToolEngine + SkillEngine（+ Stage B 的 Compressor + Memory + Delegator）。

主循环：
1. 预取记忆（Stage B 接入）
2. while budget.consume():
   a. 压缩上下文（Stage B 接入）
   b. 调 LLM（含 tools）
   c. 拦截响应：
      - 纯文本且无 tool_calls → 最终回答，结束
      - tool_calls → tool_engine.execute_tool_calls，拼结果消息
      - trigger_workflow_skill → skill_engine.trigger_skill
   d. 同步记忆（Stage B 接入）
3. 预算耗尽 → grace call 让 LLM 给出最终答案

SSE 事件契约：start → (token | tool_start | tool_end | skill_interrupt)* → done | error
"""
from __future__ import annotations

import json
import logging
import random
import re
import time
from typing import Any, AsyncIterator, Callable, Optional

from app.agent.hermes.sse import SSEEventDict, make_event
from app.agent.hermes.types import IterationBudget, ToolCall
from app.agent.hermes.delegator import Delegator

logger = logging.getLogger(__name__)

# 历史回放中单条工具消息的上下文预算（字符数）：超过则瘦身。
# 只影响本轮 LLM 看到的内容，不改 DB 与前端展示。
_HISTORY_TOOL_MAX_CHARS = 24000


def _diet_history_message(m: dict) -> dict:
    """历史回放瘦身：压缩过大的历史工具结果，控制多轮上下文膨胀。

    - query_device_actions（full=true 的动作定义）：压成动作摘要
      （action_id / 类型 / 名称 / 必填参数），需要完整定义时模型可重新查询；
    - 其余超大工具结果：截断到预算内并注明原始大小与重查方式。
    """
    if m.get("role") != "tool":
        return m
    name = str(m.get("name") or "")
    content = m.get("content")
    if not isinstance(content, str) or len(content) <= _HISTORY_TOOL_MAX_CHARS:
        return m
    if name == "query_device_actions":
        try:
            data = json.loads(content)
            if isinstance(data, dict) and isinstance(data.get("actions"), list):
                keep_keys = (
                    "action_id", "action_type", "name", "http_method",
                    "api_path", "risk_level", "required_params",
                )
                data["actions"] = [
                    {k: a.get(k) for k in keep_keys if k in a}
                    if isinstance(a, dict) else a
                    for a in data["actions"]
                ]
                data["history_trimmed"] = (
                    "历史回放已压缩为动作摘要；需要完整参数定义时用 full=true 重新查询"
                )
                new_content = json.dumps(data, ensure_ascii=False)
                if len(new_content) <= _HISTORY_TOOL_MAX_CHARS:
                    return {**m, "content": new_content}
        except (ValueError, TypeError):
            pass
    return {
        **m,
        "content": (
            content[:_HISTORY_TOOL_MAX_CHARS]
            + f"\n...[历史工具结果过长（原始 {len(content)} 字符），已截断；"
            "如需完整数据请重新调用工具获取]"
        ),
    }


# --- 退化最终回答检测（防“复读机”式收尾） ---
# 计划性表述开头的片段（“让我整理数据”“现在我需要生成…”）：
# 正常最终回答里偶发一两条无妨；占比过半说明模型陷入计划复读、没有产出结论。
_DEGENERATE_PLAN_RE = re.compile(r"^(让我|现在我需要|接下来我|我需要|我将要?|考虑到|由于数据量)")
# 触发检测的最少非空片段数：短回复不检测，避免误伤正常回答
_DEGENERATE_MIN_SEGMENTS = 6


def _split_segments(text: str) -> list[str]:
    """把回复切成语义片段：按换行与中英文句末标点切分，忽略空白片段。"""
    return [s.strip() for s in re.split(r"[\n。！？!?]+", text or "") if s.strip()]


def _is_degenerate_final(text: str) -> bool:
    """判断一段“最终回答”是否为退化的重复计划性叙述。

    判据（满足其一即视为退化）：
    1. 计划性表述开头的片段占比 ≥ 50%（且片段数 ≥ 6）；
    2. 完全重复的片段占比 ≥ 50%（且片段数 ≥ 8）——模型原地复读相同句子。
    """
    segments = _split_segments(text)
    if len(segments) < _DEGENERATE_MIN_SEGMENTS:
        return False
    planish = sum(1 for s in segments if _DEGENERATE_PLAN_RE.match(s))
    if planish >= len(segments) * 0.5:
        return True
    if len(segments) >= 8 and len(set(segments)) < len(segments) * 0.5:
        return True
    return False


def _to_openai_message(msg: dict) -> dict:
    """内部消息（OpenAI dict 格式）→ 请求用消息；content 统一为字符串。"""
    role = msg.get("role", "user")
    content = msg.get("content", "")
    if isinstance(content, list):
        content = json.dumps(content, ensure_ascii=False)
    m: dict = {"role": role, "content": content or ""}
    if role == "assistant" and msg.get("tool_calls"):
        m["tool_calls"] = msg["tool_calls"]  # 已是 OpenAI 格式
    elif role == "tool":
        m["tool_call_id"] = msg.get("tool_call_id", "")
    return m


def _dedupe_paragraphs(text: str) -> str:
    """按段落去重（保留首次出现顺序），用于预算耗尽时的兜底输出。"""
    seen: set[str] = set()
    kept: list[str] = []
    for para in (p.strip() for p in re.split(r"\n+", text or "")):
        if not para:
            continue
        key = re.sub(r"\s+", "", para)
        if key in seen:
            continue
        seen.add(key)
        kept.append(para)
    return "\n\n".join(kept)


_TRUNCATION_NOTICE = (
    "\n\n[回复因达到该智能体的最大输出长度限制被截断，以上内容可能不完整。"
    "请联系管理员在智能体设置中调大「最大输出长度」]"
)


def _final_answer_truncation_notice(finish_reason: Optional[str], content: str) -> Optional[str]:
    """最终回答被 max_tokens 硬截断时返回可读提示文案，否则返回 None。

    截断的表格/结论会误导用户（表现即“回复不完整”且无任何说明），
    这里显式告知内容不完整并给出调整路径。空内容交由兜底提示分支
    （“本轮未生成有效回复”）处理，不叠加截断提示。
    """
    if finish_reason == "length" and (content or "").strip():
        return _TRUNCATION_NOTICE
    return None


class HermesAgentExecutor:
    """Hermes 风格 ReAct 执行器。"""

    def __init__(
        self,
        db,
        agent,
        user,
        *,
        system_prompt: Optional[str] = None,
        max_iterations: Optional[int] = None,
        context_turns: Optional[int] = None,
        enable_memory: Optional[bool] = None,
        log_handler: Optional[Callable] = None,
        override: Any = None,
        restrict_framework_tools: bool = False,
        disable_output_escalation: bool = False,
        llm_max_attempts: int = 4,
        llm_total_timeout: Optional[float] = None,
        tight_tool_budget: bool = False,
        context_token_budget: Optional[int] = None,
        trigger_type: str = "agent_test",
    ):
        """初始化执行器。

        Args:
            db: 数据库会话
            agent: Agent ORM 实例（engine 应为 "hermes"）
            user: 当前用户
            system_prompt: 自定义系统提示词；None 则用 assemble_system_prompt 组装
            max_iterations: 最大迭代轮数；None 用 agent.max_iterations
            context_turns: 上下文轮数；None 用 agent.context_turns
            enable_memory: 记忆开关；None 用 agent.enable_memory
            log_handler: 日志回调 (level, message)
            override: 会话级参数覆盖（ChatOverride 实例）；None 时走 Agent 配置。
                含 model_config_id/temperature/max_tokens/top_p 等字段，按需启用。
        """
        self.db = db
        self._session_factory = None
        self.agent = agent
        self.user = user
        self.log_handler = log_handler
        self.override = override  # 会话级参数覆盖（Playground 调试用）
        # 联动/分析通道收紧项：框架工具白名单、关闭输出上限翻倍、限制单次调用尝试与总时限
        self._restrict_framework_tools = restrict_framework_tools
        self._disable_output_escalation = disable_output_escalation
        self._llm_max_attempts = max(1, int(llm_max_attempts or 1))
        self._llm_total_timeout = (
            float(llm_total_timeout) if llm_total_timeout and llm_total_timeout > 0 else None
        )
        # 分析通道：工具结果预算收紧、请求前按估算 token 裁剪历史工具结果
        self._tight_tool_budget = tight_tool_budget
        self._context_token_budget = (
            int(context_token_budget) if context_token_budget and context_token_budget > 0 else None
        )
        # 模型调用监控的触发来源（告警综合分析等联动通道与普通对话区分统计）
        self._trigger_type = trigger_type or "agent_test"

        # 配置
        self.max_iterations = max_iterations or agent.max_iterations or 5
        self.context_turns = context_turns or agent.context_turns or 10
        self.enable_memory = enable_memory if enable_memory is not None else (agent.enable_memory or False)
        self.session_id: str = ""

        # 构建 LLM
        self.llm = self._build_llm()
        if self.llm is None:
            raise RuntimeError("LLM 创建失败，请检查 Agent 的 model_config_id 或环境变量")

        # 缓存模型监控元数据（供 ModelCallTimer 记录调用指标）
        self._model_meta = self._resolve_model_meta()

        # 流式调用结果缓存（_call_llm_stream 完成后写入，供 _react_loop 读取）
        self._streamed_response = None
        # 参数 JSON 修复后仍不完整的工具调用 id 集合（供 _parse_response 标记 malformed）
        self._malformed_tool_ids: set[str] = set()
        # 退化最终回答（重复计划叙述）的重试次数：每次执行最多重试一次
        self._degenerate_retries = 0
        # 空最终回答（推理模型思维链耗尽 max_tokens 等）的重试次数：最多重试一次
        self._empty_response_retries = 0
        # 上一次 LLM 调用的 finish_reason（"length" 表示输出被 max_tokens 截断）
        self._last_finish_reason: Optional[str] = None
        # Token 用量累积（整个 ReAct 过程各次调用求和，供监控记录读取）
        self._token_usage = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
        # 最近一次 LLM 调用的用量（仅该次请求）
        self._last_call_usage = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
        # LLM 实际调用次数（含重试）与请求前裁剪掉的字符数
        self._llm_call_count = 0
        self._context_trimmed_chars = 0
        # 上下文超长错误后的强制裁剪重试次数（每次执行最多一次）
        self._context_overflow_retries = 0
        # ReAct 迭代次数（供监控记录读取）
        self._iteration_count = 0
        # 思维链字符数累积（供监控记录读取）
        self._thinking_chars = 0
        # 最近一次 LLM 调用失败时的重试次数（供失败日志关联）
        self._last_llm_call_attempts = 0

        # 构建 system prompt
        if system_prompt is not None:
            self.system_prompt = system_prompt
        else:
            from app.agent.prompt_assembler import assemble_system_prompt

            self.system_prompt = assemble_system_prompt(
                db, agent, fallback_prompt="你是一个智能助手，请根据用户输入给出有帮助的回答。"
            )

        # Stage B 配置：从 Agent.tool_configs 加载中间件 / 守卫 / 验证配置
        tool_configs = getattr(agent, "tool_configs", None) or {}
        from app.agent.hermes.budget import budget_for_context_window, analysis_budget
        from app.agent.hermes.guardrails import ToolCallGuardrailConfig
        from app.agent.hermes.middleware import MiddlewareContext, MiddlewareRegistry
        from app.agent.hermes.verification import VerificationConfig

        self.middleware_registry = MiddlewareRegistry.from_agent_config(tool_configs)
        self.guardrail_config = ToolCallGuardrailConfig.from_mapping(tool_configs.get("guardrails"))
        self.verification_config = VerificationConfig.from_mapping(tool_configs.get("verification"))
        from app.core.tools.policy import ConfirmationConfig
        self.confirmation_config = ConfirmationConfig.from_mapping(
            tool_configs.get("confirmation") if isinstance(tool_configs, dict) else None
        )
        # P4 模型分层（可选）：tool_configs.fast_model_config_id 指定快模型时，
        # ReAct 工具迭代用快模型、grace 收尾仍用主模型；未配置/创建失败则全用主模型
        self.llm_fast = self._build_fast_llm(tool_configs)
        # 快模型的监控归属元数据（未配置快模型时为空 meta，监控记主模型）
        _fast_cfg_raw = tool_configs.get("fast_model_config_id")
        self._fast_model_meta = (
            self._resolve_model_meta(int(_fast_cfg_raw))
            if _fast_cfg_raw not in (None, "", 0, "0")
            else {"model_config_id": None, "model_name": "", "provider": ""}
        )
        # 模型上下文窗口未存库，用默认预算（200K token 基准；budget_for_context_window(None) 降级为 DEFAULT_BUDGET）
        self.budget_config = (
            analysis_budget() if self._tight_tool_budget else budget_for_context_window(None)
        )

        # 构建工具引擎（注入 Stage B 配置）
        from app.agent.hermes.tool_engine import HermesToolEngine

        self.tool_engine = HermesToolEngine(
            db,
            agent,
            log_handler=log_handler,
            user=user,
            middleware_registry=self.middleware_registry,
            guardrail_config=self.guardrail_config,
            budget_config=self.budget_config,
            verification_config=self.verification_config,
            confirmation_config=self.confirmation_config,
        )

        # 绑定工具到 LLM
        # 框架级工具（trigger_workflow_skill/list_workflow_skills/delegate_task/clarify）
        # 从 DB 加载 schema（tool_type='framework'），作为额外工具传入装配器。
        # 这些工具是核心工具（永不延迟），在 _react_loop 中被拦截走专属处理方法。
        from app.agent.hermes.skill_engine import WorkflowSkillBridge
        from app.models.tool import Tool as ToolModel

        self.skill_engine = WorkflowSkillBridge(db, agent, user, log_handler=log_handler)

        # 从 DB 查询启用的框架级工具，构造 OpenAI tool-defs
        framework_tools = db.query(ToolModel).filter(
            ToolModel.tool_type == "framework",
            ToolModel.enabled.is_(True),
        ).all()
        # 构建类框架工具（智能体创建助手专用）仅对显式启用的智能体可见，
        # 避免这些创建能力暴露给所有 hermes 智能体
        from app.agent.hermes.builder import BUILDER_TOOL_NAMES
        from app.agent.workflow_as_tool import GLOBAL_WORKFLOW_TOOL_NAMES

        from app.core.tools.governance_legacy import FRAMEWORK_REQUIRES_EXPLICIT_ENABLE

        enabled_tool_names = set(agent.enabled_tools or [])
        framework_tools = [
            t for t in framework_tools
            if (t.name not in BUILDER_TOOL_NAMES or t.name in enabled_tool_names)
            and (t.name not in GLOBAL_WORKFLOW_TOOL_NAMES or t.name in enabled_tool_names)
            and (t.name not in FRAMEWORK_REQUIRES_EXPLICIT_ENABLE or t.name in enabled_tool_names)
            # 联动分析通道仅注入显式启用的框架工具，避免 plan/clarify/delegate_task 等额外 schema 与递归调用
            and (not self._restrict_framework_tools or t.name in enabled_tool_names)
        ]
        extra_tool_defs = [
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": t.description or "",
                    "parameters": t.parameters_schema or {"type": "object", "properties": {}},
                },
            }
            for t in framework_tools
        ]
        # 框架级工具全部标记为核心 source（永不延迟，直接调用）
        # delegate_task 单独标记为 "delegate"（用于子代理工具剥离逻辑）
        extra_source_map = {
            t.name: ("delegate" if t.name == "delegate_task" else "builtin")
            for t in framework_tools
        }
        # get_assembled_openai_tools 会按阈值门控决定是否激活 tool_search 桥接：
        # 可延迟工具（db_code/db_http/openapi_dynamic/workflow）token 超阈值时
        # 替换为 tool_search/tool_describe/tool_call 三个桥接工具
        openai_tools = self.tool_engine.get_assembled_openai_tools(
            extra_tool_defs=extra_tool_defs,
            extra_source_map=extra_source_map,
        )

        if openai_tools:
            # P4 模型分层：tool_configs.fast_model_config_id 指定时，ReAct 工具迭代
            # （选参数/翻页/编排类轻推理）用快模型，grace 收尾与无工具长文仍用主模型；
            # 未配置时行为不变。快模型创建失败自动降级回主模型。
            iter_llm = getattr(self, "llm_fast", None) or self.llm
            try:
                # parallel_tool_calls=False：强制 LLM 每轮只调用一个工具，
                # 确保按提示词定义的顺序执行（如先查资产，未命中再查威胁情报），
                # 避免 LLM 自主并行调用导致流程错乱。OpenAI 兼容 API 均支持此参数。
                self.llm_with_tools = iter_llm.bind_tools(
                    openai_tools, parallel_tool_calls=False
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("bind_tools(parallel_tool_calls=False) 失败，回退默认: %s", exc)
                try:
                    self.llm_with_tools = iter_llm.bind_tools(openai_tools)
                except Exception as exc2:  # noqa: BLE001
                    logger.warning("bind_tools 失败（降级为无工具）: %s", exc2)
                    self.llm_with_tools = iter_llm
        else:
            self.llm_with_tools = self.llm

        # 迭代预算
        self.budget = IterationBudget(self.max_iterations)

        # 消息历史（OpenAI 格式）
        self.messages: list[dict] = []
        self._init_messages()

        # Stage B/C 扩展点
        self.context_compressor = None  # Stage B: ContextCompressor
        self.memory_manager = None  # Stage B: MemoryManager
        # Stage C: 子代理委派器（递归构造 HermesAgentExecutor，独立预算，SSE 转发）
        self.delegator = Delegator(
            db=db,
            user=user,
            log_handler=log_handler,
            child_max_iterations=min(self.max_iterations, 5),
            blocked_extra=self.tool_engine._mutating_tool_names,
        )
        # 中间件上下文（per-turn，由 _react_loop 构造并注入 tool_engine）
        self.middleware_ctx: Optional[MiddlewareContext] = None
        # Execution.variables 引用（供 budget 持久化大工具结果；None 时降级为内联截断）
        self._execution_variables: Optional[dict] = None

    def set_execution_variables(self, variables: dict) -> None:
        """注入 Execution.variables 引用，供 budget 持久化大工具结果。

        由 API 路由在创建 Execution 后调用。未调用时 budget 降级为内联截断
        （结果不丢失，但不可通过 query_persisted_result 取回全量）。
        """
        self._execution_variables = variables

    def _build_llm(self):
        """创建 LLM 实例。"""
        from app.core.llm_helper import create_llm_for_agent

        llm, err = create_llm_for_agent(self.agent, self.db, override=self.override)
        if llm is None:
            logger.error("LLM 创建失败: %s", err)
            return None
        return llm

    def _build_fast_llm(self, tool_configs: dict):
        """创建可选的快模型实例（P4 模型分层）。

        tool_configs.fast_model_config_id 指定时，用该模型配置构建第二个 LLM，
        供 ReAct 工具迭代使用（选参数/翻页/编排类轻推理）；
        温度等采样参数沿用 Agent 配置，仅替换模型。

        Returns:
            LLM 实例；未配置、会话显式选择了模型或创建失败返回 None（调用方降级用主模型）。
        """
        raw = tool_configs.get("fast_model_config_id")
        if raw in (None, "", 0, "0"):
            return None
        if self.override is not None and getattr(self.override, "model_config_id", None) is not None:
            # 对话中显式选择了模型：工具迭代也用所选模型，快模型不生效
            return None
        try:
            from app.api.v1.agents import ChatOverride, _create_llm

            fast_llm, err = _create_llm(
                self.agent, self.db,
                override=ChatOverride(model_config_id=int(raw)),
            )
            if fast_llm is None:
                logger.warning("快模型创建失败，ReAct 迭代继续用主模型: %s", err)
                return None
            return fast_llm
        except Exception as exc:  # noqa: BLE001
            logger.warning("快模型初始化异常，忽略（用主模型）: %s", exc)
            return None

    def _resolve_model_meta(self, model_config_id: Optional[int] = None) -> dict:
        """解析当前 Agent 使用的模型配置元数据，供监控记录使用。

        override.model_config_id 优先于 agent.model_config_id（让监控记录反映实际使用的模型）。
        传入 model_config_id 时直接解析该配置（如快模型的监控归属）。

        Returns:
            ``{"model_config_id", "model_name", "provider"}``，解析失败时各字段为空/None。
        """
        meta = {"model_config_id": None, "model_name": "", "provider": ""}
        try:
            # override 优先：Playground 切换模型后，监控记录应反映实际使用的模型
            cfg_id = (
                model_config_id
                if model_config_id is not None
                else (
                    self.override.model_config_id
                    if (self.override and getattr(self.override, "model_config_id", None) is not None)
                    else getattr(self.agent, "model_config_id", None)
                )
            )
            meta["model_config_id"] = cfg_id
            if cfg_id:
                from app.models.llm_config import LLMConfig

                cfg = self.db.query(LLMConfig).filter(LLMConfig.id == cfg_id).first()
                if cfg is not None:
                    meta["model_name"] = cfg.model_name or ""
                    meta["provider"] = cfg.provider or ""
        except Exception as exc:  # noqa: BLE001
            logger.debug("解析模型元数据失败: %s", exc)
        return meta

    def _init_messages(self) -> None:
        """初始化消息列表。"""
        self.messages = [
            {"role": "system", "content": self.system_prompt},
        ]
        # 已注入的历史消息条数（load_history 设置）。
        # get_new_messages 据此返回 system+history 之后的新增消息，供持久化。
        self._history_len = 0

    def load_history(self, history: list[dict]) -> None:
        """注入历史对话消息（OpenAI 格式，不含 system）。

        在 sse_stream 调用 executor.run() 之前由 API 路由调用，使本轮 LLM 能
        看到历史 user/assistant/tool 消息（多轮对话上下文）。history 追加到
        system 消息之后；随后 run() 追加的当前 user_input 与 ReAct 产生的新消息
        均位于历史之后，get_new_messages 可据此返回本轮新增消息供持久化。

        Args:
            history: OpenAI 格式消息字典列表（role 为 user/assistant/tool）。
                assistant 消息可含 tool_calls；tool 消息含 tool_call_id/name。
        """
        if not history:
            self._history_len = 0
            return
        # 仅保留合法角色，丢弃可能的 system 消息（避免重复）
        clean = [m for m in history if m.get("role") in ("user", "assistant", "tool")]
        # 历史瘦身：压缩过大的历史工具结果（不影响 DB 与前端回放），
        # 避免多轮会话上下文滚雪球（实测曾膨胀到 115K tokens，拖慢每次推理）
        clean = [_diet_history_message(m) for m in clean]
        self.messages.extend(clean)
        self._history_len = len(clean)

    def get_new_messages(self) -> list[dict]:
        """返回本轮新增的消息（system + 历史之后的部分）。

        流式结束后由 API 路由调用，将本轮 user_input + assistant + tool 消息
        持久化到 chat_messages 表，供下一轮加载。

        Returns:
            OpenAI 格式消息字典列表（含本轮 user 输入及其后续所有消息）。
        """
        # self.messages = [system] + history + [本轮新消息...]
        start = 1 + self._history_len
        return self.messages[start:]

    def _inject_approval_results(self, *, session_id: str) -> None:
        """把本会话已审批完毕的 agent_tool 工单结果注入 context（每张单只注入一次）。"""
        if not session_id:
            return
        try:
            from app.models.workflow_ban import ApprovalTicket

            rows = (
                self.db.query(ApprovalTicket)
                .filter(
                    ApprovalTicket.kind == "agent_tool",
                    ApprovalTicket.agent_id == getattr(self.agent, "id", None),
                    ApprovalTicket.session_id == session_id,
                    ApprovalTicket.status.in_(("approved", "rejected")),
                    ApprovalTicket.result.isnot(None),
                    ApprovalTicket.result_delivered.is_(False),
                )
                .order_by(ApprovalTicket.id.asc())
                .limit(5)
                .all()
            )
            if not rows:
                return
            lines = [
                f"- 工单 #{t.id}（工具 {t.tool_name}，审批结果 {t.status}）：{t.result}"
                for t in rows
            ]
            for t in rows:
                t.result_delivered = True
            self.db.commit()
            self.messages.append({
                "role": "system",
                "content": "[人工审批结果]\n" + "\n".join(lines),
            })
            self._log("info", f"注入审批结果 {len(rows)} 条")
        except Exception as exc:  # noqa: BLE001
            logger.warning("注入审批结果失败: %s", exc)

    def _log(self, level: str, message: str) -> None:
        """输出日志并回调。"""
        logger.log(getattr(logging, level.upper(), logging.INFO), message)
        if self.log_handler is not None:
            try:
                self.log_handler(level, message)
            except Exception:  # noqa: BLE001
                pass

    def _release_db_for_io(self) -> None:
        """长 I/O（LLM）前释放 ORM 会话连接；联动链路启用 session_factory。"""
        if getattr(self, "_session_factory", None) is None and self.db is None:
            return
        from app.database import close_db_session

        # 兜底：释放主会话后挂上 SessionLocal 工厂，执行期权限闸/高危审批/网关
        # 仍需查库（user_may_call / create_tool_approval / authorize_tool_call），
        # 用 _acquire_exec_session 按需临时建会话，避免 NoneType 查库崩溃。
        from app.database import SessionLocal as _SL

        if self.db is not None:
            close_db_session(self.db)
            self.db = None
        if self.tool_engine is not None:
            if self.tool_engine.db is not None:
                close_db_session(self.tool_engine.db)
                self.tool_engine.db = None
            if getattr(self.tool_engine, "_session_factory", None) is None:
                self.tool_engine._session_factory = _SL

    # ========================================================================
    # 主循环
    # ========================================================================

    async def run(
        self,
        user_input: str,
        *,
        session_id: str = "",
    ) -> AsyncIterator[SSEEventDict]:
        """主循环，yield SSE 事件。

        Args:
            user_input: 用户输入
            session_id: 会话 ID

        Yields:
            SSEEventDict 事件
        """
        self.session_id = session_id
        self._log("info", f"Hermes 引擎启动: agent_id={self.agent.id}, session={session_id}")

        # 1. 预取记忆（Stage B 接入）
        memory_block = ""
        if self.enable_memory and self.memory_manager is not None:
            try:
                memory_block = await self.memory_manager.prefetch_all(
                    user_input,
                    user_id=self.user.id,
                    agent_id=self.agent.id,
                    session_id=session_id,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("记忆预取失败: %s", exc)

        # 2. 注入上一轮被闸拦下、现已审批完毕的工具调用结果
        self._inject_approval_results(session_id=session_id)

        # 3. 追加用户消息（原编号顺延）
        user_content = user_input
        if memory_block:
            user_content = f"{user_input}\n\n[相关记忆]\n{memory_block}"
        self.messages.append({"role": "user", "content": user_content})

        yield make_event("start", message="Hermes 引擎已启动")

        # 3. ReAct 循环
        try:
            async for event in self._react_loop():
                yield event
        except Exception as exc:  # noqa: BLE001
            logger.exception("ReAct 循环异常: %s", exc)
            yield make_event("error", message=f"执行异常: {exc}")

    def _apply_before_llm(self) -> list[dict]:
        """执行调用前中间件并返回实际要发送的消息（脱敏/截断等改写都体现在返回值中）。"""
        if self.middleware_registry is None or self.middleware_ctx is None:
            return self.messages
        from app.agent.hermes.middleware import LLMCallRequest

        llm_request = LLMCallRequest(
            messages=self.messages,
            tools=[],  # 工具 schema 已 bind 到 llm_with_tools，此处不重复
            model=str(getattr(self.agent, "model_config_id", "") or ""),
        )
        short_circuit = self.middleware_registry.invoke_before_llm_call(llm_request, self.middleware_ctx)
        if short_circuit is not None:
            raise RuntimeError(f"LLM 调用被中间件短路: {short_circuit.reason}")
        return llm_request.messages

    def _fit_messages_to_budget(self, *, force: bool = False) -> int:
        """请求前预算检查：估算 token 超预算时，把历史工具结果从最旧开始压缩为预览。

        系统提示、用户输入与最近一次工具结果不动（它们是当前推理的直接依据）；
        ``force`` 用于模型已返回上下文超长后的兜底，压缩到预算的一半并保留更短预览。
        返回本次压缩掉的字符数。
        """
        from app.agent.hermes.budget import estimate_messages_tokens

        budget = self._context_token_budget
        if budget is None and not force:
            return 0
        target = (budget or 0) // 2 if force else (budget or 0)
        if estimate_messages_tokens(self.messages) <= target:
            return 0

        preview_chars = 300 if force else 600
        tool_indexes = [i for i, m in enumerate(self.messages) if m.get("role") == "tool"]
        # 最旧的先压；非强制时保留最近一条工具结果完整，避免丢掉当前取证结论
        skippable = 1 if tool_indexes and not force else 0
        trimmed = 0
        for idx in (tool_indexes[:-1] if skippable else tool_indexes):
            content = self.messages[idx].get("content")
            if not isinstance(content, str) or len(content) <= preview_chars:
                continue
            original = len(content)
            self.messages[idx]["content"] = (
                f"{content[:preview_chars]}\n…[历史工具结果已压缩：原 {original} 字符，"
                "需要完整内容时请重新调用该工具]"
            )
            trimmed += original - len(self.messages[idx]["content"])
            if estimate_messages_tokens(self.messages) <= target:
                break
        self._context_trimmed_chars += trimmed
        return trimmed

    def _try_recover_context_overflow(self) -> bool:
        """模型返回上下文超长时强制压缩历史工具结果；每次执行最多恢复一次。"""
        if self._context_overflow_retries >= 1:
            return False
        self._context_overflow_retries += 1
        trimmed = self._fit_messages_to_budget(force=True)
        self._log(
            "warning",
            f"模型返回上下文超长，已强制压缩历史工具结果 {trimmed} 字符后重试",
        )
        return True

    async def _react_loop(self) -> AsyncIterator[SSEEventDict]:
        """ReAct 主循环。"""
        from app.agent.hermes.middleware import MiddlewareContext

        while self.budget.consume():
            self._iteration_count += 1
            self._log(
                "info",
                f"ReAct 迭代 {self.budget.used}/{self.budget.max_total}，消息数={len(self.messages)}",
            )

            # Stage B: 构造 per-turn 中间件上下文 + 重置 tool_engine per-turn 状态
            # tool_history 在 turn 内累积（供 verification 查询证据链 + guardrail 计数）
            self.middleware_ctx = MiddlewareContext(
                agent_id=getattr(self.agent, "id", 0),
                user_id=getattr(self.user, "id", 0),
                session_id=self.session_id,
            )
            self.tool_engine.reset_for_turn(
                middleware_ctx=self.middleware_ctx,
                variables=self._execution_variables,
            )

            # 请求前预算检查：估算 token 超预算时先压缩历史工具结果，避免整包请求被拒
            trimmed = self._fit_messages_to_budget()
            if trimmed:
                self._log("warning", f"上下文超出预算，已压缩历史工具结果 {trimmed} 字符")

            # Stage B: 上下文压缩
            if self.context_compressor is not None:
                try:
                    self.messages = await self.context_compressor.maybe_compress(self.messages, self.llm)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("上下文压缩失败: %s", exc)

            # 调 LLM（流式）
            try:
                async for event in self._call_llm_stream():
                    yield event
                response = self._streamed_response
            except Exception as exc:  # noqa: BLE001
                from app.agent.hermes.llm_failure import report_llm_failure

                err_msg = report_llm_failure(
                    exc,
                    agent_id=getattr(self.agent, "id", None),
                    session_id=self.session_id,
                    model_meta=getattr(self, "_model_meta", None),
                    attempts=self._last_llm_call_attempts,
                    phase="react_stream",
                )
                yield make_event("error", message=err_msg)
                return

            # 拦截响应
            content, tool_calls, thinking = self._parse_response(response)

            # 输出思考过程（如果有 <think> 块且流式未已输出）
            # 注：流式过程中已通过状态机分流 thinking 内容，
            # 但若模型将 think 内容放在 reasoning_content 而非 <think> 标签中，
            # _parse_response 仍可能提取到 thinking，此处补充输出。
            if thinking:
                yield make_event("thinking", content=thinking)

            # 追加 assistant 消息
            assistant_msg: dict = {"role": "assistant", "content": content or ""}
            if tool_calls:
                assistant_msg["tool_calls"] = [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {"name": tc.name, "arguments": tc.raw_arguments},
                    }
                    for tc in tool_calls
                ]
            self.messages.append(assistant_msg)

            # 无 tool_calls → 最终回答（token 已在流式过程中输出）
            if not tool_calls:

                # 退化最终回答守卫：模型输出大段重复的计划性叙述（无结论、无数据）
                # 时直接结束，用户会看到“复读机”式回复。先发 reset 事件让前端
                # 清空气泡中已流式的退化文本，再注入纠正消息重试一次；已重试过
                # 或预算耗尽则按段落去重后作为兜底输出。
                if _is_degenerate_final(content):
                    yield make_event(
                        "reset", message="检测到重复的计划性叙述，正在重新生成最终回答"
                    )
                    if self._degenerate_retries < 1:
                        self._degenerate_retries += 1
                        self._log(
                            "warning",
                            "最终回答为重复性计划叙述，注入纠正消息重试一次",
                        )
                        # 先清空该退化消息的 content：它没有 tool_calls，
                        # persist_new_messages 会原样入库，刷新回放时不应该
                        # 重新出现这段已被 reset 事件隐藏的退化文本
                        self.messages[-1]["content"] = ""
                        # role 用 system：LLM 可见（OpenAI 格式透传），但
                        # persist_new_messages 只入库 user/assistant/tool，
                        # 该内部纠正消息不会污染对话历史，也不会被历史回放。
                        self.messages.append({
                            "role": "system",
                            "content": (
                                "你刚才的回复是重复的计划性叙述（反复出现“让我整理数据/"
                                "我将生成”之类表述），不是可交付的最终答案。请直接给出最终回答："
                                "汇总已完成的操作与关键结果；已生成文件的话列出文件名、行数与"
                                "下载方式。不要重复计划表述，不要再调用工具。"
                            ),
                        })
                        continue
                    deduped = _dedupe_paragraphs(content)
                    if deduped != content:
                        content = deduped
                        self.messages[-1]["content"] = content
                        self._log("warning", "重试后仍为重复叙述，已按段落去重输出")

                # 模型返回空内容（推理模型思维链耗尽 max_tokens 被截断，或仅输出
                # reasoning 未输出正文）时：先注入纠正消息并临时提高输出上限重试
                # 一次；仍为空则给出可读兜底提示，避免前端出现空白回答气泡
                if not (content or "").strip():
                    if self._empty_response_retries < 1:
                        self._empty_response_retries += 1
                        truncated = self._last_finish_reason == "length"
                        self._log(
                            "warning",
                            "模型返回空内容（无 tool_calls，finish_reason=%s），"
                            "注入纠正消息并提高输出上限后重试一次"
                            % (self._last_finish_reason or "unknown"),
                        )
                        yield make_event("status", message="模型未产出正文，正在提高输出上限重新生成最终回答")
                        # 临时提高输出上限（推理模型思维链计入输出 token，8K 级
                        # 配额易被耗尽）；本次执行实例内生效，不影响配置持久化
                        orig_max_tokens = getattr(self.llm, "max_tokens", None)
                        if orig_max_tokens and not self._disable_output_escalation:
                            try:
                                # 翻倍但封顶 65536；原上限已高于 65536 时
                                # 不得反向调低，否则重试更易再次被截断
                                self.llm.max_tokens = max(
                                    int(orig_max_tokens),
                                    min(int(orig_max_tokens) * 2, 65536),
                                )
                            except Exception:  # noqa: BLE001
                                pass
                        # role 用 system：LLM 可见（OpenAI 格式透传），但
                        # persist_new_messages 只入库 user/assistant/tool，
                        # 该内部纠正消息不会污染对话历史，也不会被历史回放
                        self.messages.append({
                            "role": "system",
                            "content": (
                                "你上一轮没有输出任何正文"
                                + ("（思考过程耗尽了输出长度上限，回复被截断）" if truncated else "")
                                + "。请直接给出最终回答：用简洁的中文汇总已完成的操作与关键结果，"
                                "不要展开长篇思考，不要再调用工具。"
                            ),
                        })
                        continue
                    content = "本轮未生成有效回复：请补充或拆分问题后重试。"
                    self.messages[-1]["content"] = content
                    self._log("warning", "模型返回空内容（无 tool_calls），已使用兜底提示")
                    yield make_event("token", content=content)

                # 最终回答被长度上限硬截断时附加可读提示（token 已流式输出，
                # 追加提示事件并同步到持久化消息），避免用户误以为内容完整
                notice = _final_answer_truncation_notice(self._last_finish_reason, content)
                if notice:
                    content += notice
                    self.messages[-1]["content"] = content
                    self._log("warning", "最终回答达到长度上限被截断，已附加截断提示")
                    yield make_event("token", content=notice)

                # 同步记忆（Stage B 接入）
                if self.enable_memory and self.memory_manager is not None:
                    try:
                        await self.memory_manager.sync_all(
                            self.messages,
                            user_id=self.user.id,
                            agent_id=self.agent.id,
                            session_id=self.session_id,
                        )
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("记忆同步失败: %s", exc)

                yield make_event("done", content=content or "", message="完成", usage=self._token_usage)
                return

            # 有 tool_calls → 执行
            yield make_event("status", message=f"正在执行 {len(tool_calls)} 个工具调用...")

            # 分离普通工具调用、技能触发、子代理委派、澄清问答、构建类工具
            normal_calls: list[ToolCall] = []
            skill_calls: list[ToolCall] = []
            delegate_calls: list[ToolCall] = []
            clarify_calls: list[ToolCall] = []
            builder_calls: list[ToolCall] = []
            from app.agent.hermes.builder import BUILDER_TOOL_NAMES

            for tc in tool_calls:
                if tc.name == "trigger_workflow_skill":
                    skill_calls.append(tc)
                elif tc.name == "list_workflow_skills":
                    # 直接返回技能列表，不走工具引擎
                    skills = self.skill_engine.list_workflow_skills()
                    self.messages.append({
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "name": tc.name,
                        "content": str(skills),
                    })
                elif tc.name == "delegate_task":
                    # Stage C: 子代理委派（独立处理，递归构造子 executor）
                    delegate_calls.append(tc)
                elif tc.name == "clarify":
                    # 框架级工具：澄清问答，走专属处理（不走 tool_engine）
                    clarify_calls.append(tc)
                elif tc.name in BUILDER_TOOL_NAMES:
                    # 构建类框架工具：创建工具/技能/智能体（走受信任处理，不走沙箱）
                    builder_calls.append(tc)
                else:
                    normal_calls.append(tc)

            # 执行普通工具
            if normal_calls:
                async for event in self._execute_tools(normal_calls):
                    yield event

            # 执行技能触发
            for tc in skill_calls:
                async for event in self._handle_skill_call(tc):
                    yield event

            # 执行子代理委派（Stage C）
            for tc in delegate_calls:
                async for event in self._handle_delegate_call(tc):
                    yield event

            # 执行澄清问答（向用户提问，等待回答）
            for tc in clarify_calls:
                async for event in self._handle_clarify_call(tc):
                    yield event

            # 执行构建类框架工具（创建工具/技能/智能体）
            for tc in builder_calls:
                async for event in self._handle_builder_call(tc):
                    yield event

            # Stage B: guardrail halt 检查（工具循环严重，终止 turn 进 grace call）
            guard_ctrl = self.tool_engine.guardrail_controller
            if guard_ctrl is not None and guard_ctrl.halt_decision is not None:
                halt = guard_ctrl.halt_decision
                self._log("warning", f"工具循环硬停止: {halt.message}")
                yield make_event("status", message=f"工具循环硬停止: {halt.message}")
                break

        # 预算耗尽 → grace call
        self._log("info", "迭代预算耗尽，执行 grace call")
        async for event in self._grace_call():
            yield event

    async def _call_llm(self):
        """调用 LLM，返回响应（Stage B：中间件 + 错误分类重试）。

        流程：
        1. middleware before_llm_call（可改写 messages / 短路）
        2. 转换为 LangChain 消息
        3. ainvoke + error_classifier 分类重试（最多 3 次重试，指数退避）
        4. middleware after_llm_call（审计）
        """
        import asyncio as _asyncio

        from app.agent.hermes.middleware import LLMCallRequest, LLMCallResponse

        # Stage B: 中间件 before_llm_call（可能改写 messages 或短路，如 rate_limit）
        messages_to_send = self.messages
        if self.middleware_registry is not None and self.middleware_ctx is not None:
            llm_request = LLMCallRequest(
                messages=self.messages,
                tools=[],  # 工具 schema 已 bind 到 llm_with_tools，此处不重复
                model=str(getattr(self.agent, "model_config_id", "") or ""),
            )
            short_circuit = self.middleware_registry.invoke_before_llm_call(llm_request, self.middleware_ctx)
            if short_circuit is not None:
                # 短路（如 rate_limited）：抛异常由 _react_loop 捕获报错
                raise RuntimeError(f"LLM 调用被中间件短路: {short_circuit.reason}")
            # 中间件可能改写了 messages（RedactMiddleware 内部调 sanitize_messages 脱敏 + 消毒）
            messages_to_send = llm_request.messages

        # 转换为 LangChain 消息格式
        from langchain_core.messages import (
            AIMessage,
            HumanMessage,
            SystemMessage,
            ToolMessage,
        )

        lc_messages = []
        for msg in messages_to_send:
            role = msg.get("role", "user")
            content = msg.get("content", "")
            if role == "system":
                lc_messages.append(SystemMessage(content=content))
            elif role == "user":
                lc_messages.append(HumanMessage(content=content))
            elif role == "assistant":
                tc = msg.get("tool_calls")
                if tc:
                    # self.messages 中 tool_calls 为 OpenAI 格式：
                    #   {"id":..., "type":"function", "function":{"name":..., "arguments":"<json str>"}}
                    # LangChain AIMessage 期望的 tool_calls 格式：
                    #   {"id":..., "type":"tool_call", "name":..., "args":{...}}
                    # 直接传 OpenAI 格式会报 tool_call() got an unexpected keyword argument 'function'
                    import json as _json

                    lc_tc = []
                    for raw in tc:
                        if isinstance(raw, dict) and "function" in raw:
                            fn = raw["function"]
                            args_raw = fn.get("arguments", "{}")
                            if isinstance(args_raw, str):
                                try:
                                    args = _json.loads(args_raw) if args_raw else {}
                                except _json.JSONDecodeError:
                                    args = {}
                            else:
                                args = args_raw or {}
                            lc_tc.append({
                                "id": raw.get("id", ""),
                                "type": "tool_call",
                                "name": fn.get("name", ""),
                                "args": args,
                            })
                        else:
                            # 已是 LangChain 格式，原样保留
                            lc_tc.append(raw)
                    lc_messages.append(AIMessage(content=content, tool_calls=lc_tc))
                else:
                    lc_messages.append(AIMessage(content=content))
            elif role == "tool":
                lc_messages.append(ToolMessage(
                    content=content,
                    tool_call_id=msg.get("tool_call_id", ""),
                    name=msg.get("name", ""),
                ))

        # Stage B: 错误分类 + 重试
        from app.agent.hermes.error_classifier import classify_llm_error, should_retry_error
        from app.core.model_call_monitor import ModelCallTimer

        attempt = 0
        response = None
        while True:
            attempt += 1
            try:
                # 推理期间不持有数据库连接
                self._release_db_for_io()
                with ModelCallTimer(
                    model_config_id=self._model_meta.get("model_config_id"),
                    model_name=self._model_meta.get("model_name", ""),
                    provider=self._model_meta.get("provider", ""),
                    trigger_type=self._trigger_type,
                    agent_id=getattr(self.agent, "id", None),
                ) as timer:
                    response = await self.llm_with_tools.ainvoke(lc_messages)
                    timer.set_response(response)
                break
            except Exception as exc:  # noqa: BLE001
                # 提取状态码 / 响应体（不同 SDK 异常结构不同）
                status_code = (
                    getattr(exc, "status_code", None)
                    or getattr(exc, "code", None)
                    or getattr(getattr(exc, "response", None), "status_code", None)
                )
                resp_body = getattr(exc, "response", None)
                resp_body_str = str(resp_body) if resp_body is not None else None
                classification = classify_llm_error(
                    exc, status_code=status_code, response_body=resp_body_str,
                )
                self._log(
                    "warning",
                    f"LLM 调用失败(尝试 {attempt}): type={classification.kind}, "
                    f"retry={classification.should_retry}, msg={classification.message}",
                )
                # context_length 错误：强制压缩历史工具结果后重试一次，仍超长再抛出
                if classification.needs_context_compression:
                    if self._try_recover_context_overflow():
                        return await self._call_llm()
                    raise RuntimeError(
                        f"LLM 上下文超长，需压缩上下文后重试: {classification.message}"
                    ) from exc
                if not should_retry_error(classification, attempt):
                    self._last_llm_call_attempts = attempt
                    raise
                # 指数退避（尊重 retry-after）
                retry_after = classification.retry_after_s or (2.0 ** attempt)
                await _asyncio.sleep(min(retry_after, 30.0))

        # Stage B: 中间件 after_llm_call（审计记录）
        if self.middleware_registry is not None and self.middleware_ctx is not None:
            llm_response = LLMCallResponse(
                content=getattr(response, "content", "") or "",
                tool_calls=[],
                model=str(getattr(self.agent, "model_config_id", "") or ""),
            )
            self.middleware_registry.invoke_after_llm_call(llm_response, self.middleware_ctx)

        return response

    async def _call_llm_stream(self) -> AsyncIterator[SSEEventDict]:
        """流式调用 LLM，逐 token yield 事件。

        **优先使用原生 OpenAI async client 进行流式调用**，以支持 ``reasoning_content``
        字段（GLM-5.2 / DeepSeek-R1 等推理模型的思维链）。LangChain 0.2.0 的
        ``astream()`` 会丢弃 ``reasoning_content``，导致推理阶段（可能长达数十秒）
        无任何事件输出，用户感知为"卡住"。

        原生路径从 ``delta.reasoning_content`` 提取思维链 → ``thinking`` 事件，
        从 ``delta.content`` 提取正文 → ``token`` 事件（含 ``<think>`` 标签过滤）。
        非 OpenAI 兼容模型（如 Anthropic）回退到 LangChain ``astream()``。

        完成后设置 ``self._streamed_response``。

        重试策略：连接阶段（首个 chunk 前）失败可重试；流开始后不重试。

        Yields:
            ``token`` / ``thinking`` 事件
        """
        import asyncio as _asyncio
        import json as _json

        from app.agent.hermes.middleware import LLMCallRequest, LLMCallResponse
        from langchain_core.messages import AIMessage

        # 每次 LLM 调用重置参数修复失败记录（供 _parse_response 标记 malformed）
        self._malformed_tool_ids.clear()
        self._last_finish_reason = None

        # 1. 中间件 before_llm_call（与 _call_llm 相同）
        messages_to_send = self._apply_before_llm()

        # 2. 准备 OpenAI 格式消息（self.messages 已是 OpenAI dict 格式）
        openai_messages: list[dict] = [_to_openai_message(m) for m in messages_to_send]

        # 3. 获取工具定义（bind_tools 存储在 kwargs["tools"]）
        bound_kwargs = getattr(self.llm_with_tools, "kwargs", {}) or {}
        tool_defs = bound_kwargs.get("tools")

        # 4. 流式调用 + 重试（仅连接阶段重试）
        from app.agent.hermes.error_classifier import classify_llm_error, should_retry_error
        from app.core.model_call_monitor import ModelCallTimer

        # 重置结束原因：避免上一轮迭代的 finish_reason 残留到本轮
        self._last_finish_reason = None
        self._last_llm_call_attempts = 0

        # 检查是否可用原生 OpenAI streaming（支持 reasoning_content）
        # ★ P4 模型分层：工具绑定后的 llm_with_tools 是 RunnableBinding，
        #   其 bound 才是实际迭代用 LLM（快模型）；此前直接读 self.llm，
        #   流式路径始终请求主模型，快模型配置实际未生效。
        base_llm = getattr(self.llm_with_tools, "bound", None) or self.llm
        raw_async_client = getattr(base_llm, "async_client", None)
        use_raw_stream = raw_async_client is not None and hasattr(raw_async_client, "create")

        attempt = 0
        streaming_started = False
        # 本次请求的输入估算 token（用于与网关返回的实际用量对比校准）
        from app.agent.hermes.budget import estimate_messages_tokens, estimate_tokens

        request_tokens_est = estimate_messages_tokens(openai_messages) + (
            estimate_tokens(tool_defs) if tool_defs else 0
        )
        first_token_ms: Optional[int] = None
        llm_deadline = (
            time.monotonic() + self._llm_total_timeout
            if self._llm_total_timeout is not None
            else None
        )

        # <think> 块过滤状态机（content 中可能内嵌 <think> 标签）
        THINK_OPEN = "<think>"
        THINK_CLOSE = "</think>"
        in_think_block = False
        tag_buffer = ""

        # 响应累积
        full_content = ""
        full_reasoning = ""
        tool_calls_acc: dict[int, dict] = {}  # index → {id, name, arguments}

        while True:
            attempt += 1
            first_token_ms = None
            self._last_call_usage = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
            attempt_started = time.monotonic()
            try:
                self._release_db_for_io()
                # 监控归属：实际迭代用快模型时记快模型配置，否则记主模型
                call_meta = (
                    self._fast_model_meta
                    if base_llm is getattr(self, "llm_fast", None)
                    else self._model_meta
                )
                with ModelCallTimer(
                    model_config_id=call_meta.get("model_config_id"),
                    model_name=call_meta.get("model_name", ""),
                    provider=call_meta.get("provider", ""),
                    trigger_type=self._trigger_type,
                    agent_id=getattr(self.agent, "id", None),
                ) as timer:
                    if use_raw_stream:
                        # ===== 原生 OpenAI streaming（支持 reasoning_content） =====
                        api_kwargs: dict = {
                            "model": base_llm.model_name,
                            "messages": openai_messages,
                            "stream": True,
                        }
                        # 传递 temperature / max_tokens（None 时不传）
                        if base_llm.temperature is not None:
                            api_kwargs["temperature"] = base_llm.temperature
                        if base_llm.max_tokens is not None:
                            api_kwargs["max_tokens"] = base_llm.max_tokens
                        # 推理模型思考深度（模型配置 reasoning_effort：
                        # GLM-5.3 等推理模型实测 low 可大幅缩短思考耗时）
                        effort = (getattr(base_llm, "model_kwargs", None) or {}).get("reasoning_effort")
                        if effort:
                            api_kwargs["reasoning_effort"] = effort
                        if tool_defs:
                            api_kwargs["tools"] = tool_defs
                        # 请求流式返回 token 用量（最后一个 chunk 包含 usage）
                        api_kwargs["stream_options"] = {"include_usage": True}

                        stream = await raw_async_client.create(**api_kwargs)
                        streaming_started = True
                        # 请求已实际发出即计数（无论后续成功与否）
                        self._llm_call_count += 1

                        async for chunk in stream:
                            if first_token_ms is None:
                                first_token_ms = int((time.monotonic() - attempt_started) * 1000)
                            if llm_deadline is not None and time.monotonic() > llm_deadline:
                                raise TimeoutError(
                                    f"LLM 单次调用超过总时限 {self._llm_total_timeout:.0f}s"
                                )
                            # 捕获 token 用量（include_usage=True 时最后一个 chunk 包含 usage）
                            chunk_usage = getattr(chunk, "usage", None)
                            if chunk_usage:
                                self._last_call_usage = {
                                    "input_tokens": getattr(chunk_usage, "prompt_tokens", 0) or 0,
                                    "output_tokens": getattr(chunk_usage, "completion_tokens", 0) or 0,
                                    "total_tokens": getattr(chunk_usage, "total_tokens", 0) or 0,
                                }
                            if not chunk.choices:
                                continue
                            choice = chunk.choices[0]
                            # 记录结束原因：finish_reason="length" 表示模型输出被
                            # max_tokens 硬性截断（长表格/长参数最容易触发）
                            finish_reason = getattr(choice, "finish_reason", None)
                            if finish_reason:
                                self._last_finish_reason = finish_reason
                            delta = choice.delta

                            # ★ 提取 reasoning_content → thinking 事件
                            # GLM-5.2 / DeepSeek-R1 等推理模型将思维链放在此字段，
                            # 而非 content。LangChain 0.2.0 的 astream() 会丢弃它。
                            # GLM-5.3 部分网关/版本使用 reasoning 字段名，需同时兼容，
                            # 否则推理阶段（可能长达数分钟）前端完全无输出。
                            reasoning = (
                                getattr(delta, "reasoning_content", None)
                                or getattr(delta, "reasoning", None)
                                or ""
                            )
                            if reasoning:
                                full_reasoning += reasoning
                                self._thinking_chars += len(reasoning)
                                yield make_event("thinking", content=reasoning)

                            # 提取 content → token 事件（带 <think> 标签过滤）
                            token = delta.content or ""
                            if token:
                                full_content += token
                                tag_buffer += token
                                while tag_buffer:
                                    if not in_think_block:
                                        idx = tag_buffer.find(THINK_OPEN)
                                        if idx == -1:
                                            safe = len(tag_buffer) - (len(THINK_OPEN) - 1)
                                            if safe > 0:
                                                yield make_event("token", content=tag_buffer[:safe])
                                                tag_buffer = tag_buffer[safe:]
                                            else:
                                                break
                                        else:
                                            if idx > 0:
                                                yield make_event("token", content=tag_buffer[:idx])
                                            tag_buffer = tag_buffer[idx + len(THINK_OPEN):]
                                            in_think_block = True
                                    else:
                                        idx = tag_buffer.find(THINK_CLOSE)
                                        if idx == -1:
                                            safe = len(tag_buffer) - (len(THINK_CLOSE) - 1)
                                            if safe > 0:
                                                yield make_event("thinking", content=tag_buffer[:safe])
                                                tag_buffer = tag_buffer[safe:]
                                            else:
                                                break
                                        else:
                                            if idx > 0:
                                                yield make_event("thinking", content=tag_buffer[:idx])
                                            tag_buffer = tag_buffer[idx + len(THINK_CLOSE):]
                                            in_think_block = False

                            # 累积 tool_calls（OpenAI 流式分片发送）
                            if delta.tool_calls:
                                for tc in delta.tool_calls:
                                    idx = tc.index
                                    if idx not in tool_calls_acc:
                                        tool_calls_acc[idx] = {
                                            "id": tc.id or "",
                                            "name": "",
                                            "arguments": "",
                                        }
                                    if tc.function:
                                        if tc.function.name:
                                            tool_calls_acc[idx]["name"] = tc.function.name
                                        if tc.function.arguments:
                                            tool_calls_acc[idx]["arguments"] += tc.function.arguments

                        for key, value in self._last_call_usage.items():
                            self._token_usage[key] = self._token_usage.get(key, 0) + int(value or 0)
                        timer.set_usage(**self._last_call_usage)
                        timer.set_timing(
                            first_token_ms=first_token_ms,
                            finish_reason=self._last_finish_reason,
                            attempt=attempt,
                            context_tokens_est=request_tokens_est,
                        )
                        timer.set_response(AIMessage(content=full_content))
                    else:
                        # ===== LangChain astream() 回退（Anthropic 等非 OpenAI 模型） =====
                        from langchain_core.messages import (
                            AIMessageChunk,
                            HumanMessage,
                            SystemMessage,
                            ToolMessage,
                        )

                        lc_messages = []
                        for msg in messages_to_send:
                            role = msg.get("role", "user")
                            content = msg.get("content", "")
                            if role == "system":
                                lc_messages.append(SystemMessage(content=content))
                            elif role == "user":
                                lc_messages.append(HumanMessage(content=content))
                            elif role == "assistant":
                                tc = msg.get("tool_calls")
                                if tc:
                                    lc_tc = []
                                    for raw in tc:
                                        if isinstance(raw, dict) and "function" in raw:
                                            fn = raw["function"]
                                            args_raw = fn.get("arguments", "{}")
                                            if isinstance(args_raw, str):
                                                try:
                                                    args = _json.loads(args_raw) if args_raw else {}
                                                except _json.JSONDecodeError:
                                                    args = {}
                                            else:
                                                args = args_raw or {}
                                            lc_tc.append({
                                                "id": raw.get("id", ""),
                                                "type": "tool_call",
                                                "name": fn.get("name", ""),
                                                "args": args,
                                            })
                                        else:
                                            lc_tc.append(raw)
                                    lc_messages.append(AIMessage(content=content, tool_calls=lc_tc))
                                else:
                                    lc_messages.append(AIMessage(content=content))
                            elif role == "tool":
                                lc_messages.append(ToolMessage(
                                    content=content,
                                    tool_call_id=msg.get("tool_call_id", ""),
                                    name=msg.get("name", ""),
                                ))

                        full_chunk: AIMessageChunk | None = None
                        async for chunk in self.llm_with_tools.astream(lc_messages):
                            if first_token_ms is None:
                                first_token_ms = int((time.monotonic() - attempt_started) * 1000)
                            if llm_deadline is not None and time.monotonic() > llm_deadline:
                                raise TimeoutError(
                                    f"LLM 单次调用超过总时限 {self._llm_total_timeout:.0f}s"
                                )
                            if not streaming_started:
                                # 首个数据块到达：请求已实际发出，计数（无论后续成功与否）
                                self._llm_call_count += 1
                            streaming_started = True
                            if full_chunk is None:
                                full_chunk = chunk
                            else:
                                full_chunk = full_chunk + chunk

                            token = getattr(chunk, "content", "") or ""
                            if not token:
                                continue

                            tag_buffer += token
                            while tag_buffer:
                                if not in_think_block:
                                    idx = tag_buffer.find(THINK_OPEN)
                                    if idx == -1:
                                        safe = len(tag_buffer) - (len(THINK_OPEN) - 1)
                                        if safe > 0:
                                            yield make_event("token", content=tag_buffer[:safe])
                                            tag_buffer = tag_buffer[safe:]
                                        else:
                                            break
                                    else:
                                        if idx > 0:
                                            yield make_event("token", content=tag_buffer[:idx])
                                        tag_buffer = tag_buffer[idx + len(THINK_OPEN):]
                                        in_think_block = True
                                else:
                                    idx = tag_buffer.find(THINK_CLOSE)
                                    if idx == -1:
                                        safe = len(tag_buffer) - (len(THINK_CLOSE) - 1)
                                        if safe > 0:
                                            yield make_event("thinking", content=tag_buffer[:safe])
                                            tag_buffer = tag_buffer[safe:]
                                        else:
                                            break
                                    else:
                                        if idx > 0:
                                            yield make_event("thinking", content=tag_buffer[:idx])
                                        tag_buffer = tag_buffer[idx + len(THINK_CLOSE):]
                                        in_think_block = False

                        if full_chunk is not None:
                            full_content = getattr(full_chunk, "content", "") or ""
                            raw_tool_calls = getattr(full_chunk, "tool_calls", None) or []
                            for i, tc in enumerate(raw_tool_calls):
                                tool_calls_acc[i] = {
                                    "id": tc.get("id", "") if isinstance(tc, dict) else getattr(tc, "id", ""),
                                    "name": tc.get("name", "") if isinstance(tc, dict) else getattr(tc, "name", ""),
                                    "arguments": _json.dumps(
                                        tc.get("args", {}) if isinstance(tc, dict) else getattr(tc, "args", {}),
                                        ensure_ascii=False,
                                    ),
                                }
                            if full_chunk is not None:
                                usage_meta = getattr(full_chunk, "usage_metadata", None)
                                if isinstance(usage_meta, dict):
                                    self._last_call_usage = {
                                        "input_tokens": int(usage_meta.get("input_tokens") or 0),
                                        "output_tokens": int(usage_meta.get("output_tokens") or 0),
                                        "total_tokens": int(usage_meta.get("total_tokens") or 0),
                                    }
                                    for key, value in self._last_call_usage.items():
                                        self._token_usage[key] = self._token_usage.get(key, 0) + value
                                    timer.set_usage(**self._last_call_usage)
                                timer.set_timing(
                                    first_token_ms=first_token_ms,
                                    finish_reason=self._last_finish_reason,
                                    attempt=attempt,
                                    context_tokens_est=request_tokens_est,
                                )
                            timer.set_response(full_chunk)
                break
            except Exception as exc:  # noqa: BLE001
                self._last_llm_call_attempts = attempt
                if streaming_started:
                    raise
                # 连接阶段失败，尝试重试
                status_code = (
                    getattr(exc, "status_code", None)
                    or getattr(exc, "code", None)
                    or getattr(getattr(exc, "response", None), "status_code", None)
                )
                resp_body = getattr(exc, "response", None)
                resp_body_str = str(resp_body) if resp_body is not None else None
                classification = classify_llm_error(
                    exc, status_code=status_code, response_body=resp_body_str,
                )
                self._log(
                    "warning",
                    f"LLM 流式调用失败(尝试 {attempt}): type={classification.kind}, "
                    f"retry={classification.should_retry}, msg={classification.message}",
                )
                if classification.needs_context_compression:
                    if self._try_recover_context_overflow():
                        # 压缩后的消息需重新经过调用前中间件（脱敏/截断），再生成请求
                        messages_to_send = self._apply_before_llm()
                        openai_messages = [_to_openai_message(m) for m in messages_to_send]
                        continue
                    raise RuntimeError(
                        f"LLM 上下文超长，需压缩上下文后重试: {classification.message}"
                    ) from exc
                if not should_retry_error(
                    classification, attempt, max_attempts=self._llm_max_attempts,
                ):
                    self._last_llm_call_attempts = attempt
                    raise
                retry_after = min(classification.retry_after_s or (2.0 ** attempt), 30.0)
                await _asyncio.sleep(retry_after + random.uniform(0, min(1.5, retry_after * 0.2)))

        # 输出缓冲区剩余内容
        if tag_buffer:
            if in_think_block:
                yield make_event("thinking", content=tag_buffer)
            else:
                yield make_event("token", content=tag_buffer)

        # 上下文估算校准日志：估算值与网关实际用量对比，供后续调整估算系数
        logger.info(
            "LLM 调用统计: agent_id=%s, trigger=%s, est_in=%s, actual_in=%s, out=%s, "
            "first_token_ms=%s, finish_reason=%s, iterations=%s, trimmed_chars=%s",
            getattr(self.agent, "id", None), self._trigger_type, request_tokens_est,
            self._last_call_usage.get("input_tokens"), self._last_call_usage.get("output_tokens"),
            first_token_ms, self._last_finish_reason, self._iteration_count,
            self._context_trimmed_chars,
        )

        if self._last_finish_reason == "length":
            logger.warning(
                "LLM 输出达到 max_tokens 上限被截断: agent_id=%s, max_tokens=%s",
                getattr(self.agent, "id", None),
                getattr(base_llm, "max_tokens", None),
            )
            self._log(
                "warning",
                "模型输出达到长度上限：请精简问题、减少单次数据量，或调大该智能体的最大输出长度",
            )

        # 5. 构造完整 AIMessage
        # 将累积的 tool_calls 转为 LangChain 格式
        # 流式累积的 arguments 是原始 JSON 字符串：模型输出较长（如生成
        # Excel 的大段 content）时可能被 max_tokens 截断或含非法转义，直接用
        # json.loads 失败会把**全部参数**丢成 {}，导致工具报"缺少 file_name"。
        # 这里改用带修复的 parse_json_safely，尽量保住已输出的参数。
        from app.agent.hermes.json_repair import parse_json_safely

        lc_tool_calls = []
        for idx in sorted(tool_calls_acc.keys()):
            tc = tool_calls_acc[idx]
            args_str = tc.get("arguments", "")
            if isinstance(args_str, dict):
                args, malformed = args_str, False
            elif args_str:
                args, malformed = parse_json_safely(args_str)
            else:
                args, malformed = {}, False
            call_id = tc.get("id") or f"call_{idx}"
            if malformed:
                self._malformed_tool_ids.add(call_id)
                self._log(
                    "warning",
                    f"工具 {tc.get('name', '')} 参数 JSON 解析失败，已尝试修复"
                    f"（保留参数: {list(args.keys())}）",
                )
            lc_tool_calls.append({
                "id": call_id,
                "type": "tool_call",
                "name": tc.get("name", ""),
                "args": args,
            })

        # 剥离 <think> 块后的正文（reasoning_content 已通过 thinking 事件输出，
        # 此处仅处理 content 中可能内嵌的 <think> 标签）
        from app.agent.hermes.think_scrubber import strip_think_blocks

        clean_content = strip_think_blocks(full_content)
        response = AIMessage(content=clean_content, tool_calls=lc_tool_calls)

        # 6. 中间件 after_llm_call（审计记录）
        if self.middleware_registry is not None and self.middleware_ctx is not None:
            llm_response = LLMCallResponse(
                content=clean_content,
                tool_calls=[],
                model=str(getattr(self.agent, "model_config_id", "") or ""),
            )
            self.middleware_registry.invoke_after_llm_call(llm_response, self.middleware_ctx)

        self._streamed_response = response

    def _parse_response(self, response) -> tuple[str, list[ToolCall], str]:
        """解析 LLM 响应，返回 (content, tool_calls, thinking)。

        Args:
            response: LangChain AIMessage

        Returns:
            (文本内容, ToolCall 列表, 思考过程文本)
            thinking 为 ``<think>...</think>`` 块内提取的内容，无思维块时为空串。
        """
        content = getattr(response, "content", "") or ""
        # 提取思维块内容（供前端展示思考过程），再做流式状态机清洗防破坏 JSON 解析
        from app.agent.hermes.think_scrubber import extract_think_blocks, strip_think_blocks

        thinking, content = extract_think_blocks(content)
        content = strip_think_blocks(content)
        raw_tool_calls = getattr(response, "tool_calls", None) or []

        tool_calls: list[ToolCall] = []
        for idx, tc in enumerate(raw_tool_calls):
            # LangChain ToolCall 格式：{"name": ..., "args": ..., "id": ...}
            if isinstance(tc, dict):
                name = tc.get("name", "")
                args = tc.get("args", {})
                tc_id = tc.get("id", f"call_{idx}")
                raw_args = tc.get("args", {})
            else:
                # pydantic 对象
                name = getattr(tc, "name", "")
                args = getattr(tc, "args", {})
                tc_id = getattr(tc, "id", f"call_{idx}")
                raw_args = args

            # 序列化 raw_arguments
            import json

            if isinstance(raw_args, str):
                raw_arguments = raw_args
            else:
                raw_arguments = json.dumps(raw_args, ensure_ascii=False, default=str)

            # 参数解析（含 JSON 容错）
            from app.agent.hermes.json_repair import parse_json_safely

            if isinstance(args, dict):
                parsed_args = args
                malformed = False
            elif isinstance(args, str):
                parsed_args, malformed = parse_json_safely(args)
            else:
                parsed_args = {}
                malformed = True

            # 流式解析阶段已记录过修复失败的工具调用，沿用其 malformed 标记
            if tc_id in self._malformed_tool_ids:
                malformed = True

            tool_calls.append(ToolCall(
                original_index=idx,
                id=tc_id,
                name=name,
                arguments=parsed_args,
                malformed=malformed,
                raw_arguments=raw_arguments,
            ))

        return content, tool_calls, thinking

    async def _execute_tools(self, tool_calls: list[ToolCall]) -> AsyncIterator[SSEEventDict]:
        """执行工具调用并 yield 事件。"""
        # 20 意图图最小权限：Agent 配置 tool_configs.intent_scope.enabled 时，
        # 按用户消息分类意图，拦截不在意图白名单内的工具调用（仅告警，可配置）。
        _tool_cfg = getattr(self.agent, "tool_configs", None) or {}
        _is_cfg = _tool_cfg.get("intent_scope", {}) if isinstance(_tool_cfg, dict) else {}
        if _is_cfg.get("enabled"):
            from app.core.intent_scope import classify_intent, build_scope, check_scope

            _user_msg = ""
            for _m in reversed(self.messages):
                if _m.get("role") == "user" and isinstance(_m.get("content"), str):
                    _user_msg = _m["content"]
                    break
            _scope = build_scope(classify_intent(_user_msg), self.tool_engine.db)
            _kept = []
            for _tc in tool_calls:
                _ok, _reason = check_scope(_scope, _tc.name, strict=True)
                if _ok:
                    _kept.append(_tc)
                else:
                    logger.warning("意图范围拦截: %s", _reason)
            tool_calls = _kept
        # yield tool_start 事件
        for tc in tool_calls:
            yield make_event(
                "tool_start",
                tool_name=tc.name,
                tool_call_id=tc.id,
                args=tc.arguments,
                message=f"开始执行工具: {tc.name}",
            )

        # 执行
        results = await self.tool_engine.execute_tool_calls(tool_calls)

        # yield tool_end 事件 + 拼回消息
        import json

        turn_tool_messages: list[dict] = []
        for tc, result in zip(tool_calls, results):
            # 结果内容序列化（tool_engine._execute_one 已统一为 str，此处兜底）
            if isinstance(result.content, str):
                content_str = result.content
            else:
                content_str = json.dumps(result.content, ensure_ascii=False, default=str)

            yield make_event(
                "tool_end",
                tool_name=tc.name,
                tool_call_id=tc.id,
                result=result.content,
                message=f"工具 {tc.name} 完成" + ("（错误）" if result.is_error else ""),
            )

            pending = None
            raw_for_pending = result.content
            if isinstance(raw_for_pending, str):
                try:
                    pending = json.loads(raw_for_pending)
                except Exception:  # noqa: BLE001
                    pending = None
            elif isinstance(raw_for_pending, dict):
                pending = raw_for_pending
            if isinstance(pending, dict) and pending.get("status") == "pending_approval":
                yield make_event(
                    "tool_confirm",
                    tool_name=tc.name,
                    tool_call_id=tc.id,
                    message=pending.get("message") or f"高危工具 {tc.name} 待确认",
                    args=pending.get("arguments") if isinstance(pending.get("arguments"), dict) else tc.arguments,
                    ticket_id=pending.get("ticket_id"),
                    danger_level=pending.get("danger_level") or "",
                )

            if getattr(result, "generated_file", None):
                yield make_event("file", **result.generated_file)

            # 拼回 messages
            tool_msg = {
                "role": "tool",
                "tool_call_id": tc.id,
                "name": tc.name,
                "content": content_str,
            }
            self.messages.append(tool_msg)
            turn_tool_messages.append(tool_msg)

        # Stage B: per-turn 聚合预算（Layer 3）—— 总量超预算则把最大结果持久化到 variables
        # enforce_turn_budget 原地修改 tool_msg["content"]（dict 同引用，self.messages 同步生效）
        if self.budget_config is not None and turn_tool_messages:
            from app.agent.hermes.budget import enforce_turn_budget

            enforce_turn_budget(
                turn_tool_messages,
                variables=self._execution_variables,
                config=self.budget_config,
            )

    async def _handle_builder_call(self, tc: ToolCall) -> AsyncIterator[SSEEventDict]:
        """处理构建类框架工具（创建工具/技能/智能体）。

        由受信任的 builder 模块执行（不走代码沙箱），创建的资源归属对话用户，
        工具代码存储前经 validate_tool_code 静态审查。
        """
        import json as _json

        from app.agent.hermes.builder import run_builder_tool

        yield make_event(
            "tool_start",
            tool_name=tc.name,
            tool_call_id=tc.id,
            args=tc.arguments,
            message=f"正在执行 {tc.name} ...",
        )
        content = ""
        try:
            result = await run_builder_tool(tc, self.db, self.user)
            content = _json.dumps(result, ensure_ascii=False, default=str)
            is_error = not result.get("ok", True)
        except Exception as exc:  # noqa: BLE001
            logger.exception("构建工具 %s 异常: %s", tc.name, exc)
            content = _json.dumps({"ok": False, "error": f"执行异常：{exc}"}, ensure_ascii=False)
            is_error = True
        yield make_event(
            "tool_end",
            tool_name=tc.name,
            tool_call_id=tc.id,
            result=content,
            message=f"工具 {tc.name} 完成" + ("（错误）" if is_error else ""),
        )
        self.messages.append({
            "role": "tool",
            "tool_call_id": tc.id,
            "name": tc.name,
            "content": content,
        })

    async def _handle_skill_call(self, tc: ToolCall) -> AsyncIterator[SSEEventDict]:
        """处理 trigger_workflow_skill 工具调用。"""
        workflow_id = tc.arguments.get("workflow_id")
        payload = tc.arguments.get("input", {})
        resume_token = tc.arguments.get("resume_token")

        if workflow_id is None:
            self.messages.append({
                "role": "tool",
                "tool_call_id": tc.id,
                "name": tc.name,
                "content": '{"error": "missing workflow_id"}',
            })
            return

        if (
            not resume_token
            and self.confirmation_config is not None
            and self.confirmation_config.enabled
        ):
            import json

            from app.agent.workflow_as_tool import workflow_danger, workflow_self_gates
            from app.core.tools.policy import SCENARIO_AGENT, requires_confirmation
            from app.models.workflow import Workflow
            from app.platform.approval import create_tool_approval

            try:
                _wf_id = int(workflow_id)
            except (TypeError, ValueError):
                _wf_id = None
            if _wf_id is not None:
                _wf = self.db.query(Workflow).filter(Workflow.id == _wf_id).first()
                if _wf is not None:
                    _danger = workflow_danger(_wf.graph_config)
                    if requires_confirmation(_danger, SCENARIO_AGENT) and not workflow_self_gates(_wf.graph_config):
                        _ticket = create_tool_approval(
                            self.db,
                            tool_name=tc.name,
                            arguments=tc.arguments if isinstance(tc.arguments, dict) else {},
                            danger_level=_danger,
                            agent_id=getattr(self.agent, "id", None),
                            user_id=getattr(self.user, "id", None),
                            session_id=self.session_id or None,
                        )
                        pending = {
                            "status": "pending_approval",
                            "ticket_id": _ticket.id,
                            "tool": tc.name,
                            "workflow_id": _wf_id,
                            "danger_level": _danger,
                            "arguments": tc.arguments if isinstance(tc.arguments, dict) else {},
                            "message": (
                                f"该工作流危险等级为 {_danger}，"
                                f"需您在对话中确认后才会执行（工单 #{_ticket.id}）。"
                            ),
                            "hint": "请在对话界面点击「确认」或「拒绝」。",
                        }
                        content = json.dumps(pending, ensure_ascii=False)
                        self.messages.append({
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "name": tc.name,
                            "content": content,
                        })
                        yield make_event(
                            "tool_end",
                            tool_name=tc.name,
                            tool_call_id=tc.id,
                            result=content,
                            message=f"工具 {tc.name} 待确认",
                        )
                        yield make_event(
                            "tool_confirm",
                            tool_name=tc.name,
                            tool_call_id=tc.id,
                            message=pending["message"],
                            args=pending["arguments"],
                            ticket_id=_ticket.id,
                            danger_level=_danger,
                        )
                        return

        try:
            if resume_token:
                # 恢复技能
                ctx = await self.skill_engine.resume_skill(resume_token, "approve")
            else:
                # 触发技能
                ctx = await self.skill_engine.trigger_skill(
                    workflow_id=int(workflow_id),
                    payload=payload if isinstance(payload, dict) else {},
                )

            # 根据状态 yield 事件
            if ctx.status == "interrupted":
                yield make_event(
                    "skill_interrupt",
                    skill={
                        "skill_run_id": ctx.skill_run_id,
                        "execution_id": ctx.execution_id,
                        "interrupt_node_id": ctx.interrupt_node_id,
                        "pending_approval": ctx.pending_approval,
                    },
                    message=f"技能中断等待审批: execution_id={ctx.execution_id}",
                )
                content = f'{{"status": "interrupted", "skill_run_id": "{ctx.skill_run_id}", "execution_id": {ctx.execution_id}, "message": "技能已中断，等待人工审批"}}'
            elif ctx.status == "completed":
                import json

                content = json.dumps(
                    {
                        "status": "completed",
                        "skill_run_id": ctx.skill_run_id,
                        "node_outputs": ctx.node_outputs,
                    },
                    ensure_ascii=False,
                    default=str,
                )
            else:
                import json

                content = json.dumps(
                    {"status": ctx.status, "skill_run_id": ctx.skill_run_id},
                    ensure_ascii=False,
                    default=str,
                )

            self.messages.append({
                "role": "tool",
                "tool_call_id": tc.id,
                "name": tc.name,
                "content": content,
            })

        except Exception as exc:  # noqa: BLE001
            logger.exception("技能调用异常: %s", exc)
            self.messages.append({
                "role": "tool",
                "tool_call_id": tc.id,
                "name": tc.name,
                "content": f'{{"error": "{exc}"}}',
            })

    async def _handle_clarify_call(self, tc: ToolCall) -> AsyncIterator[SSEEventDict]:
        """处理 clarify 工具调用（框架级工具：向用户提问）。

        在流式对话场景中，SSE 是单向的（服务端→客户端），无法等待用户实时回答。
        因此处理策略为：
        1. 发送 clarify 事件（前端可弹出输入框或展示问题）
        2. 将问题作为 tool result 返回给 LLM，告知"已向用户提问，请在下一轮对话中等待用户回答"
        3. LLM 收到后应输出问题文本并结束当前轮次，等待用户下一轮输入
        """
        import json

        question = tc.arguments.get("question", "")
        choices = tc.arguments.get("choices")

        # 发送 clarify 事件（前端可据此渲染提问 UI）
        yield make_event(
            "clarify",
            question=question,
            choices=choices,
            tool_call_id=tc.id,
        )

        # tool_start + tool_end 事件（保持与其他工具一致的事件序列）
        yield make_event(
            "tool_start",
            tool_name="clarify",
            tool_call_id=tc.id,
            args=tc.arguments,
            message="向用户提问",
        )

        result = json.dumps({
            "question": question,
            "choices": choices,
            "status": "已向用户提问，等待用户在下一轮对话中回答",
        }, ensure_ascii=False)

        yield make_event(
            "tool_end",
            tool_name="clarify",
            tool_call_id=tc.id,
            result=result,
            message="clarify 完成（等待用户回答）",
        )

        # 拼回 messages：告知 LLM 已提问，应输出问题并结束当前轮次
        self.messages.append({
            "role": "tool",
            "tool_call_id": tc.id,
            "name": "clarify",
            "content": result,
        })

    async def _handle_delegate_call(self, tc: ToolCall) -> AsyncIterator[SSEEventDict]:
        """处理 delegate_task 工具调用（Stage C: 子代理委派）。

        流程：
        1. yield tool_start 事件
        2. 调用 Delegator.delegate() 递归构造子代理执行器
        3. 子代理事件以嵌套 ``delegate`` SSE 事件实时转发（含 subagent_id）
        4. 汇总结果作为 tool 消息回灌 self.messages
        5. yield tool_end 事件

        子代理拥有独立预算、隔离上下文、剥离的工具集（无 delegate_task/clarify/
        memory_write 等）。委派深度由 ContextVar 跟踪，超限时返回错误。
        """
        import json

        yield make_event(
            "tool_start",
            tool_name="delegate_task",
            tool_call_id=tc.id,
            args=tc.arguments,
            message="开始委派子代理...",
        )

        result_content = ""
        try:
            async for event in self.delegator.delegate(tc.arguments, parent_executor=self):
                if event.get("type") == "_result":
                    # 汇总结果（Delegator 最后 yield 的事件）
                    result_content = event.get("content", "")
                else:
                    # 嵌套子代理事件，以 delegate 类型转发
                    yield make_event("delegate", result=event)
        except Exception as exc:  # noqa: BLE001
            logger.exception("子代理委派异常: %s", exc)
            result_content = json.dumps(
                {"error": f"委派执行异常: {exc}"}, ensure_ascii=False,
            )
            yield make_event("error", message=f"委派执行异常: {exc}")

        # 结果回灌为 tool 消息（供 LLM 下一步推理）
        self.messages.append({
            "role": "tool",
            "tool_call_id": tc.id,
            "name": "delegate_task",
            "content": result_content,
        })

        yield make_event(
            "tool_end",
            tool_name="delegate_task",
            tool_call_id=tc.id,
            result=result_content,
            message="子代理委派完成",
        )

    async def _grace_call(self) -> AsyncIterator[SSEEventDict]:
        """预算耗尽时的一次 grace call：注入提示让 LLM 给出最终答案（流式）。"""
        self.messages.append({
            "role": "system",
            "content": (
                "【本轮工具调用次数已用尽】禁止再调用工具，禁止输出“让我…/接下来我要/由于数据量大”"
                "这类计划性表述。请立即输出完整、可交付的最终回复，必须包含三部分：\n"
                "1. 已完成：已获取到的数据范围与关键结论（给出具体数字）；\n"
                "2. 未完成：因调用次数或数据量限制未能完成的部分（如实说明）；\n"
                "3. 下一步建议：给出用户可直接执行的一步（如缩小查询范围、分批生成文档）。\n"
                "全文不超过 400 字，必须以完整句子结束，不得出现未完成的句子。"
            ),
        })

        try:
            from app.core.model_call_monitor import ModelCallTimer

            # <think> 块过滤状态机
            THINK_OPEN = "<think>"
            THINK_CLOSE = "</think>"
            in_think_block = False
            tag_buffer = ""
            full_content = ""

            with ModelCallTimer(
                model_config_id=self._model_meta.get("model_config_id"),
                model_name=self._model_meta.get("model_name", ""),
                provider=self._model_meta.get("provider", ""),
                trigger_type=self._trigger_type,
                agent_id=getattr(self.agent, "id", None),
            ) as timer:
                from langchain_core.messages import AIMessageChunk

                full_chunk: AIMessageChunk | None = None
                # grace call 不绑定工具：只允许生成文本，避免再次产生 tool_calls
                async for chunk in self.llm.astream(
                    self._to_langchain_messages(self.messages)
                ):
                    if full_chunk is None:
                        # 收尾调用同样是实际发出的模型请求
                        self._llm_call_count += 1
                        full_chunk = chunk
                    else:
                        full_chunk = full_chunk + chunk

                    token = getattr(chunk, "content", "") or ""
                    if not token:
                        continue
                    full_content += token

                    # <think> 块过滤
                    tag_buffer += token
                    while tag_buffer:
                        if not in_think_block:
                            idx = tag_buffer.find(THINK_OPEN)
                            if idx == -1:
                                safe = len(tag_buffer) - (len(THINK_OPEN) - 1)
                                if safe > 0:
                                    yield make_event("token", content=tag_buffer[:safe])
                                    tag_buffer = tag_buffer[safe:]
                                else:
                                    break
                            else:
                                if idx > 0:
                                    yield make_event("token", content=tag_buffer[:idx])
                                tag_buffer = tag_buffer[idx + len(THINK_OPEN):]
                                in_think_block = True
                        else:
                            idx = tag_buffer.find(THINK_CLOSE)
                            if idx == -1:
                                safe = len(tag_buffer) - (len(THINK_CLOSE) - 1)
                                if safe > 0:
                                    yield make_event("thinking", content=tag_buffer[:safe])
                                    tag_buffer = tag_buffer[safe:]
                                else:
                                    break
                            else:
                                if idx > 0:
                                    yield make_event("thinking", content=tag_buffer[:idx])
                                tag_buffer = tag_buffer[idx + len(THINK_CLOSE):]
                                in_think_block = False

                if full_chunk is not None:
                    timer.set_response(full_chunk)

            # 输出缓冲区剩余内容
            if tag_buffer:
                if in_think_block:
                    yield make_event("thinking", content=tag_buffer)
                else:
                    yield make_event("token", content=tag_buffer)

            # 清洗思维块后的最终内容
            from app.agent.hermes.think_scrubber import strip_think_blocks
            clean_content = strip_think_blocks(full_content)
            if not (clean_content or "").strip():
                clean_content = (
                    "本轮已达工具调用次数上限，未能生成完整结论。"
                    "建议缩小查询范围（如指定单个平台或设备）后重试。"
                )
                yield make_event("token", content=clean_content)
            # 把最终回复写入消息列表，保证 get_new_messages 能持久化本轮回答
            # （否则前端流式结束后刷新会话看不到这段收尾内容）
            self.messages.append({"role": "assistant", "content": clean_content})
            yield make_event("done", content=clean_content, message="完成（已达迭代上限）", usage=self._token_usage)
        except Exception as exc:  # noqa: BLE001
            from app.agent.hermes.llm_failure import report_llm_failure

            err_msg = report_llm_failure(
                exc,
                agent_id=getattr(self.agent, "id", None),
                session_id=self.session_id,
                model_meta=getattr(self, "_model_meta", None),
                attempts=self._last_llm_call_attempts,
                phase="grace_stream",
            )
            yield make_event("error", message=err_msg)

    @staticmethod
    def _to_langchain_messages(messages: list[dict]):
        """转换为 LangChain 消息格式（不带 tool_calls 的简化版）。"""
        from langchain_core.messages import (
            AIMessage,
            HumanMessage,
            SystemMessage,
            ToolMessage,
        )

        lc_messages = []
        for msg in messages:
            role = msg.get("role", "user")
            content = msg.get("content", "")
            if role == "system":
                lc_messages.append(SystemMessage(content=content))
            elif role == "user":
                lc_messages.append(HumanMessage(content=content))
            elif role == "assistant":
                lc_messages.append(AIMessage(content=content))
            elif role == "tool":
                lc_messages.append(ToolMessage(
                    content=content,
                    tool_call_id=msg.get("tool_call_id", ""),
                    name=msg.get("name", ""),
                ))
        return lc_messages
