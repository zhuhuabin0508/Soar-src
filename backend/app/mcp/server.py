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

_engines: dict[int, Any] = {}
_engine_snapshot: dict[int, tuple] = {}
_engines_lock = threading.Lock()


def reset_engine():
    """清除 MCP 引擎缓存（切换暴露开关后调用，使下次 tools/list 生效）。"""
    global _engines, _engine_snapshot
    with _engines_lock:
        _engines.clear()
        _engine_snapshot.clear()


def _build_engine(user):
    """构建一个 MCP HermesToolEngine（复用平台执行路径，与智能体同一套）。

    安全策略：危险工具先不对外。用 ToolRegistryBuilder 构建工具清单，
    过滤掉 danger_level=high 的工具（会改数据的写工具），只暴露安全工具
    给 MCP 外部系统调用。
    """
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
    builder = ToolRegistryBuilder(db, agent, user=user, user_id=getattr(user, "id", None))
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
    engine = HermesToolEngine(db, safe_agent, user=user)
    logger.info(
        "MCP HermesToolEngine 初始化完成（安全模式, user=%s）: tools=%s",
        getattr(user, "username", None) if user is not None else "none",
        len(engine.list_tools()),
    )
    return engine


def _tool_snapshot():
    """工具表轻量快照（数量 + 最新修改时间），工具变更后自动重建 MCP 引擎缓存。"""
    from app.database import SessionLocal
    from sqlalchemy import text

    db = SessionLocal()
    try:
        row = db.execute(
            text(
                "SELECT COUNT(*), COALESCE(MAX(updated_at)::text, '') FROM tools "
                "WHERE enabled = TRUE AND (status IS NULL OR status = 'active') "
                "AND mcp_exposed = TRUE"
            )
        ).one()
        return (row[0], str(row[1]))
    finally:
        db.close()


def _get_engine(user=None):
    """按用户取 MCP 引擎（按 user.id 缓存，同一用户复用同一引擎）。

    user 为 None（tools/list 等无主体场景）时不过滤权限，返回全部安全工具；
    tools/call 传入 X-API-Key 绑定的用户时按角色/组织过滤。

    工具表有变更（新增/编辑/暴露开关/下线）时自动重建引擎，保证热生效。
    """
    uid = getattr(user, "id", None) if user is not None else None
    key = uid if uid is not None else 0
    snap = _tool_snapshot()
    with _engines_lock:
        engine = _engines.get(key)
        if engine is None or _engine_snapshot.get(key) != snap:
            engine = _build_engine(user)
            _engines[key] = engine
            _engine_snapshot[key] = snap
    return engine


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


def _log_mcp_call(name: str, error: str | None, duration_ms: int,
                 client_ip: str | None = None, client_name: str | None = None,
                 caller: str | None = None, app_id: int | None = None) -> None:
    """记录一次 MCP 外部调用（失败不阻塞主流程）。"""
    try:
        from app.database import SessionLocal
        from app.models.mcp_call_log import MCPCallLog

        db = SessionLocal()
        try:
            db.add(
                MCPCallLog(
                    tool_name=name,
                    status="error" if error else "success",
                    error=error,
                    duration_ms=duration_ms,
                    client_ip=client_ip,
                    client_name=client_name,
                    caller=caller,
                )
            )
            # 开放平台应用用量统计：MCP 通道调用也累计（修复 total_calls 恒 0）
            if app_id:
                from app.models.open_api import OpenApiApp
                from app.core.timezone import beijing_now
                db.query(OpenApiApp).filter(OpenApiApp.id == app_id).update(
                    {"total_calls": OpenApiApp.total_calls + 1, "last_call_at": beijing_now()}
                )
            db.commit()
        finally:
            db.close()
    except Exception:  # noqa: BLE001
        logger.warning("MCP 调用记录失败: %s", name, exc_info=True)


async def _on_call_tool(ctx, params) -> types.CallToolResult:
    """MCP tools/call：执行平台工具。"""
    import time as _time

    from app.agent.hermes.types import ToolCall

    name = params.name
    arguments: dict[str, Any] = params.arguments or {}
    # 取当前请求的调用主体（X-API-Key 绑定用户），无则系统账号
    user = None
    mcp_app = None  # P2-13 修复：req 为 None 时 finally 也要引用 mcp_app，先初始化
    req = getattr(ctx, "request", None)
    client_ip = None
    client_name = None
    caller = None
    if req is not None:
        user = getattr(req.state, "mcp_user", None)
        mcp_app = getattr(req.state, "mcp_app", None)
        client_ip = req.client.host if req.client else None
        client_name = (req.headers.get("User-Agent") or "")[:80] if req.headers else None
        parts = []
        if user is not None and getattr(user, "username", None):
            parts.append(f"用户:{user.username}")
        if mcp_app is not None and getattr(mcp_app, "app_name", None):
            parts.append(f"应用:{getattr(mcp_app, 'app_name', None) or ''}")
        caller = " / ".join(parts) if parts else None
    engine = _get_engine(user)
    _t0 = _time.time()
    error: str | None = None
    try:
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
            error = "工具执行无返回"
        else:
            r = results[0]
            text = json.dumps(r.content, ensure_ascii=False, default=str)
            content = [types.TextContent(type="text", text=text)]
            # 工具结果错误（is_error 或内容含 error 标记）也要记为失败，避免监控失真
            if getattr(r, "is_error", False):
                error = text[:500]
            elif isinstance(text, str) and ("\"error\":" in text or text.startswith("{\"error\"")):
                error = text[:500]
        return types.CallToolResult(content=content)
    except Exception as exc:  # noqa: BLE001
        error = str(exc)[:500]
        raise
    finally:
        _log_mcp_call(name, error, int((_time.time() - _t0) * 1000),
                      client_ip, client_name, caller,
                      app_id=getattr(mcp_app, "id", None) if mcp_app else None)


server = Server(
    "SOAR Platform Tools",
    on_list_tools=_on_list_tools,
    on_call_tool=_on_call_tool,
)
