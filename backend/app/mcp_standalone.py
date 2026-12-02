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
@app.middleware("http")
async def _mcp_auth_middleware(request: Request, call_next):
    if request.url.path.startswith("/mcp") and request.method != "OPTIONS":
        expected = os.getenv("MCP_API_KEY", "")
        if expected:
            provided = request.headers.get("X-API-Key", "")
            if provided != expected:
                return JSONResponse(status_code=401, content={"detail": "Invalid X-API-Key"})
    return await call_next(request)


# ============ MCP Server 挂载（Streamable HTTP，路径 /mcp） ============
try:
    from app.mcp.server import server as mcp_server

    app.mount("/mcp", mcp_server.streamable_http_app(streamable_http_path="/"))
    logger.info("MCP Server 已挂载: /mcp")
except Exception as exc:  # noqa: BLE001
    logger.warning("MCP Server 挂载失败（跳过）: %s", exc)


# ============ 健康检查 ============
@app.get("/health")
async def health():
    return {"status": "ok", "service": "soar-mcp", "mcp": "/mcp"}
