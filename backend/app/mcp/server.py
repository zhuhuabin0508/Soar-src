"""SOAR 平台 MCP Server：把平台工具暴露为 MCP 标准工具。

阶段一：MCP 通路。
- 用低层 Server API（on_list_tools / on_call_tool）动态注册，
  适配平台工具是「数据」（ToolCatalog 注册表 + DB）而非「静态函数」的特点。
- 工具来源：全量注册（DB 中启用+active 的全部工具）。framework 类型工具
  （clarify/delegate_task/plan 等）为智能体 ReAct 循环设计，不暴露给 MCP。
- 执行：走平台 HermesToolEngine（与智能体同一执行路径，含分段并行/审计/守卫）。

挂载方式（在 main.py 中）：
    from app.mcp.server import server as mcp_server
    # lifespan 中：async with mcp_server.session_manager.run(): yield
    # app.mount("/mcp", mcp_server.streamable_http_app(streamable_http_path="/"))
"""
import json
import logging
import threading
from types import SimpleNamespace
from typing import Any

import mcp.types as types
from mcp.server.lowlevel import Server

logger = logging.getLogger(__name__)

_engine = None
_engine_lock = threading.Lock()


def reset_engine():
    """清除 MCP 引擎缓存（切换暴露开关后调用，使下次 tools/list 生效）。"""
    global _engine
    with _engine_lock:
        _engine = None


def _get_engine():
    """惰性初始化 MCP HermesToolEngine（复用平台执行路径，与智能体同一套）。

    安全策略：危险工具先不对外。用 ToolRegistryBuilder 构建工具清单，
    过滤掉 danger_level=high 的工具（会改数据的写工具），只暴露安全工具
    给 MCP 外部系统调用。
    """
    global _engine
    if _engine is None:
        with _engine_lock:
            if _engine is None:
                from app.agent.hermes.tool_engine import HermesToolEngine
                from app.core.tools.registry_builder import ToolRegistryBuilder
                from app.database import SessionLocal
                from app.models.tool import Tool
                from sqlalchemy import or_

                db = SessionLocal()
                tools = (
                    db.query(Tool)
                    .filter(
                        Tool.enabled.is_(True),
                        or_(Tool.status.is_(None), Tool.status == "active"),
                        Tool.mcp_exposed.is_(True),
                    )
                    .all()
                )
                names = [t.name for t in tools]
                # MCP 通用入口：暴露全部资产类型，使资产查询工具 search_assets 注册
                from app.models.asset import AssetTypeTemplate

                asset_types = [
                    t.code
                    for t in db.query(AssetTypeTemplate)
                    .order_by(AssetTypeTemplate.code)
                    .all()
                ]
                # 全量 agent：仅用于构建工具注册表，不落库、不参与业务
                agent = SimpleNamespace(
                    id=0,
                    enabled_tools=names,
                    enabled_kbs=[],
                    enabled_asset_types=asset_types,
                    enabled_workflows=[],
                    enabled_devices=[],
                    tool_configs=None,
                )
                # 用 Builder 构建描述符，按危险等级过滤：high 不对外
                builder = ToolRegistryBuilder(db, agent)
                descriptors = builder.build()
                safe_names = [
                    n
                    for n, d in descriptors.items()
                    if (d.danger_level or "low").lower() != "high"
                ]
                logger.info(
                    "MCP 工具过滤: 全部=%s, 安全暴露=%s, 危险不对外=%s",
                    len(descriptors),
                    len(safe_names),
                    len(descriptors) - len(safe_names),
                )
                # 用安全名单构造 agent（enabled_tools 白名单过滤）
                safe_agent = SimpleNamespace(
                    id=0,
                    enabled_tools=safe_names,
                    enabled_kbs=[],
                    enabled_asset_types=asset_types,
                    enabled_workflows=[],
                    enabled_devices=[],
                    tool_configs=None,
                )
                from app.platform.agent_runtime import resolve_runtime_user

                _engine = HermesToolEngine(db, safe_agent, user=resolve_runtime_user(db))
                logger.info(
                    "MCP HermesToolEngine 初始化完成（安全模式）: tools=%s",
                    len(_engine.list_tools()),
                )
    return _engine


async def _on_list_tools(ctx, params) -> types.ListToolsResult:
    """MCP tools/list：返回平台工具（agent 实际注册的，与智能体一致）。"""
    engine = _get_engine()
    tools: list[types.Tool] = []
    for t in engine.get_openai_tools():
        fn = t.get("function", {})
        tools.append(
            types.Tool(
                name=fn.get("name", ""),
                description=fn.get("description", ""),
                input_schema=fn.get("parameters", {"type": "object", "properties": {}}),
            )
        )
    return types.ListToolsResult(tools=tools)


async def _on_call_tool(ctx, params) -> types.CallToolResult:
    """MCP tools/call：执行平台工具。"""
    from app.agent.hermes.types import ToolCall

    name = params.name
    arguments: dict[str, Any] = params.arguments or {}
    engine = _get_engine()
    results = await engine.execute_tool_calls(
        [
            ToolCall(
                original_index=0,
                id=f"mcp-{name}",
                name=name,
                arguments=arguments,
            )
        ]
    )
    if not results:
        content = [types.TextContent(type="text", text="工具执行无返回")]
    else:
        r = results[0]
        text = json.dumps(r.content, ensure_ascii=False, default=str)
        content = [types.TextContent(type="text", text=text)]
    return types.CallToolResult(content=content)


server = Server(
    "SOAR Platform Tools",
    on_list_tools=_on_list_tools,
    on_call_tool=_on_call_tool,
)
