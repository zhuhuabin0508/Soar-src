# -*- coding: utf-8 -*-
"""SOAR MCP 独立服务：只挂 MCP 端点，独立容器运行（故障隔离）。

与主 backend 同一镜像，单独进程：
- 主服务挂了 / MCP 挂了互不影响
- 只暴露 /mcp（Streamable HTTP）+ /health
- 鉴权与主 backend 一致（X-API-Key）

用法：uvicorn mcp_standalone:app --host 0.0.0.0 --port 8003
"""
import logging
import os
from contextlib import asynccontextmanager

logger = logging.getLogger(__name__)

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse


@asynccontextmanager
async def _lifespan(app: FastAPI):
    # 与主 backend 一致：MCP 会话管理器由宿主进程启动
    try:
        from app.mcp.server import server as mcp_server

        async with mcp_server.session_manager.run():
            yield
    except Exception as exc:  # noqa: BLE001
        logger.warning("MCP 会话管理器启动失败（降级）: %s", exc)
        yield


app = FastAPI(title="SOAR MCP Standalone", lifespan=_lifespan)


# ============ MCP 传输边界鉴权（X-API-Key，与主 backend 一致） ============
# 支持两种 key：
#   1) 开放平台密钥（ak_xxx:sk_xxx，每应用一把，绑定 user_id -> 数据权限隔离）
#   2) 兼容旧版：MCP_API_KEY 环境变量（全局一把，未绑定用户，视为系统账号）
# 鉴权通过后把解析出的用户挂到 request.state.mcp_user，供 MCP server 回调使用。
@app.middleware("http")
async def _mcp_auth_middleware(request: Request, call_next):
    if not (request.url.path.startswith("/mcp") and request.method != "OPTIONS"):
        return await call_next(request)
    provided = request.headers.get("X-API-Key", "")
    # 1) 优先走开放平台密钥（ak:secret 格式）
    if ":" in provided:
        from app.core.open_api_auth import authenticate_request
        from app.database import SessionLocal
        try:
            db = SessionLocal()
            try:
                app = authenticate_request(request, provided, db, resource_code="")
                # 解析绑定用户：user_id 有值 -> 该用户；否则系统账号
                from app.models.user import User
                user = None
                if getattr(app, "user_id", None):
                    user = db.query(User).filter(User.id == app.user_id).first()
                if user is None:
                    from app.platform.agent_runtime import resolve_runtime_user
                    user = resolve_runtime_user(db)
                request.state.mcp_user = user
                request.state.mcp_app = app
            finally:
                db.close()
        except Exception as exc:
            # authenticate_request 抛 HTTPException（401/403/429），原样返回
            from fastapi import HTTPException
            if isinstance(exc, HTTPException):
                return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
            logger.warning("MCP 开放平台鉴权异常: %s", exc)
            return JSONResponse(status_code=401, content={"detail": "Invalid X-API-Key"})
    else:
        # 2) 兼容旧全局 key 或未配置（系统账号）
        expected = os.getenv("MCP_API_KEY", "")
        if expected and provided != expected:
            return JSONResponse(status_code=401, content={"detail": "Invalid X-API-Key"})
        from app.database import SessionLocal
        from app.platform.agent_runtime import resolve_runtime_user
        db = SessionLocal()
        try:
            user = resolve_runtime_user(db)
            # 全局 key 是系统级通道：若未配置系统用户（id=0），回退到 admin，
            # 保证 search_assets 等需要调用人的工具在旧通道下可用
            if getattr(user, "id", 0) == 0:
                from app.models.user import User

                admin = db.query(User).filter(User.username == "admin").first()
                if admin is not None:
                    user = admin
            request.state.mcp_user = user
        finally:
            db.close()
    # 记录调用方会话（MCP 有状态：session_id 关联来源 IP/客户端/用户）
    client_name = None
    try:
        body = await request.body()
        if body:
            import json

            data = json.loads(body)
            if data.get("method") == "initialize":
                ci = (data.get("params") or {}).get("clientInfo") or {}
                client_name = ci.get("name") or ""
    except Exception:  # noqa: BLE001
        pass
    response = await call_next(request)
    sid = response.headers.get("Mcp-Session-Id") or request.headers.get("Mcp-Session-Id", "")
    if sid:
        try:
            from app.mcp.call_logger import record_session

            user = getattr(request.state, "mcp_user", None)
            app = getattr(request.state, "mcp_app", None)
            record_session(
                sid,
                request.client.host if request.client else "?",
                client_name or request.headers.get("User-Agent", "")[:80],
                user_id=getattr(user, "id", None),
                username=getattr(user, "username", None) or getattr(user, "name", None),
                app_name=getattr(app, "app_name", None),
            )
        except Exception:  # noqa: BLE001
            pass
    return response


# ============ MCP Server 挂载（Streamable HTTP，路径 /mcp） ============
try:
    from app.mcp.server import server as mcp_server

    from mcp.server.transport_security import TransportSecuritySettings

    _allowed_hosts = [h.strip() for h in os.getenv("MCP_ALLOWED_HOSTS", "").split(",") if h.strip()]
    # 来源列表不使用 "*"（当前 MCP 库按精确匹配处理，"*" 不是通配符，带 Origin 的浏览器请求会被拒绝）：
    # 未显式配置时按白名单主机推导 http/https 两个来源
    _allowed_origins = [
        o.strip() for o in os.getenv("MCP_ALLOWED_ORIGINS", "").split(",") if o.strip()
    ]
    if _allowed_hosts:
        if not _allowed_origins:
            for _host in _allowed_hosts:
                _base = _host.rsplit(":", 1)[0] if ":" in _host and not _host.endswith(":*") else _host
                _allowed_origins += [f"https://{_base}", f"http://{_base}"]
        _ts = TransportSecuritySettings(
            allowed_hosts=_allowed_hosts, allowed_origins=_allowed_origins,
        )
    else:
        if not os.getenv("MCP_API_KEY"):
            logger.warning(
                "MCP 未配置 MCP_ALLOWED_HOSTS：已关闭传输层主机校验，且 MCP_API_KEY 为空（接口无鉴权）；"
                "对外暴露前请配置主机白名单与访问密钥"
            )
        _ts = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    app.mount("/mcp", mcp_server.streamable_http_app(streamable_http_path="/", transport_security=_ts))
    logger.info("MCP Server 已挂载: /mcp")
except Exception as exc:  # noqa: BLE001
    logger.warning("MCP Server 挂载失败（跳过）: %s", exc)


# ============ 健康检查 ============
@app.get("/health")
async def health():
    return {"status": "ok", "service": "soar-mcp", "mcp": "/mcp"}


@app.get("/ready")
async def ready():
    """就绪探针：检查 DB / Redis 依赖是否可用。"""
    from app.database import SessionLocal
    from sqlalchemy import text
    checks = {}
    ok = True
    try:
        db = SessionLocal()
        try:
            db.execute(text("SELECT 1"))
            checks["db"] = True
        finally:
            db.close()
    except Exception as exc:  # noqa: BLE001
        checks["db"] = False
        ok = False
        logger.warning("MCP /ready DB 检查失败: %s", exc)
    try:
        from app.core.redis_client import get_redis
        r = get_redis()
        r.ping()
        checks["redis"] = True
    except Exception as exc:  # noqa: BLE001
        checks["redis"] = False
        ok = False
        logger.warning("MCP /ready Redis 检查失败: %s", exc)
    return JSONResponse(status_code=200 if ok else 503,
                        content={"status": "ready" if ok else "not_ready", "checks": checks})
