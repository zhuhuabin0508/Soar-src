"""MCP 调用方会话记录：session_id -> 来源 IP / 客户端 / 用户 / 应用。

MCP 2.3.0 有状态：每个会话在 initialize 时建立，后续请求带 Mcp-Session-Id。
HTTP 中间件在鉴权后记录 session_id -> (来源 IP, 客户端自称, 绑定用户, 开放平台应用)，
tools/call 时用 session_id 关联调用方，写进 mcp_call_logs。
"""
import threading
import time

_SESSIONS: dict[str, dict] = {}
_LOCK = threading.Lock()
_MAX = 5000
_TTL = 3600  # 秒：会话 1 小时无活动清理


def record_session(
    session_id: str,
    client_ip: str,
    client_name: str,
    user_id: int | None = None,
    username: str | None = None,
    app_name: str | None = None,
) -> None:
    """记录/刷新一个会话的调用方信息。"""
    if not session_id:
        return
    now = time.time()
    with _LOCK:
        expired = [k for k, v in _SESSIONS.items() if now - v["ts"] > _TTL]
        for k in expired:
            _SESSIONS.pop(k, None)
        if len(_SESSIONS) > _MAX:
            _SESSIONS.clear()
        _SESSIONS[session_id] = {
            "ip": client_ip,
            "client": client_name,
            "user_id": user_id,
            "username": username,
            "app": app_name,
            "ts": now,
        }


def get_session(session_id: str) -> dict | None:
    """查询会话调用方信息。"""
    if not session_id:
        return None
    with _LOCK:
        info = _SESSIONS.get(session_id)
        if info:
            return info
        return None
