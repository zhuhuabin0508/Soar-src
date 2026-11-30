"""工具健康检查与自动下线。

治理层能力（MCP 治理方案 5.1 第 2 项）：注册后周期探测工具连通性，
连续失败 3 次自动下线（enabled=False）+ 熔断标记，恢复后自动上线。

- ``http`` 工具：探测 ``http_config.url``（HEAD 优先回退 GET，不带鉴权，只测连通；
  4xx 视为可达——服务在线只是权限/参数问题，5xx/超时/连接失败视为异常）
- ``code``/``framework`` 工具：本地沙箱执行、无外部依赖，视为恒健康
- 人工禁用（``enabled=False`` 且非 ``auto_disabled``）的工具跳过探测，不自动恢复
"""
from __future__ import annotations

import logging
from datetime import datetime

import httpx
from sqlalchemy.orm import Session

from app.models.tool import Tool

logger = logging.getLogger(__name__)

# 连续失败多少次自动下线（方案：连续失败 3 次自动下线+熔断）
AUTO_DISABLE_THRESHOLD = 3
# 健康检查 HTTP 超时上限（秒），实际取 min(http_config.timeout, 此值)
MAX_PROBE_TIMEOUT = 8.0

STATUS_HEALTHY = "healthy"
STATUS_UNHEALTHY = "unhealthy"
STATUS_AUTO_DISABLED = "auto_disabled"
STATUS_UNKNOWN = "unknown"


def _probe_http(url: str, timeout: float) -> tuple[bool, str]:
    """探测 HTTP 工具连通性。返回 (是否可达, 简述)。"""
    try:
        with httpx.Client(timeout=timeout, follow_redirects=True) as client:
            try:
                resp = client.request("HEAD", url)
            except httpx.HTTPError:
                resp = client.get(url)  # 部分服务不支持 HEAD，回退 GET
        if resp.status_code < 500:
            return True, f"HTTP {resp.status_code}"
        return False, f"HTTP {resp.status_code}"
    except httpx.HTTPError as exc:
        return False, f"{type(exc).__name__}: {exc}"[:200]


def check_tool_health(db: Session, tool: Tool) -> dict:
    """探测单个工具健康状态，必要时自动下线/恢复。返回检查结果。"""
    now = datetime.now()
    tool_type = (tool.tool_type or "code").lower()

    if tool_type == "http":
        cfg = tool.http_config or {}
        url = (cfg.get("url") or "").strip()
        if not url:
            ok, reason = False, "http_config.url 为空"
        else:
            try:
                timeout = min(float(cfg.get("timeout") or 5.0), MAX_PROBE_TIMEOUT)
            except (TypeError, ValueError):
                timeout = 5.0
            ok, reason = _probe_http(url, timeout)
    else:
        ok, reason = True, "本地代码工具，无外部依赖"

    if ok:
        tool.health_status = STATUS_HEALTHY
        tool.last_check_at = now
        tool.consecutive_failures = 0
        recovered = False
        if getattr(tool, "auto_disabled", False):
            # 曾被自动下线且现已恢复 → 自动上线
            tool.auto_disabled = False
            tool.enabled = True
            recovered = True
        db.commit()
        if recovered:
            logger.info("工具已自动恢复上线: id=%s name=%s", tool.id, tool.name)
        return {
            "tool_id": tool.id, "name": tool.name, "healthy": True,
            "reason": reason, "recovered": recovered, "status": tool.health_status,
        }

    # 失败：累计次数，达阈值自动下线
    tool.consecutive_failures = (tool.consecutive_failures or 0) + 1
    tool.last_check_at = now
    fails = tool.consecutive_failures
    auto_disabled_now = False
    if fails >= AUTO_DISABLE_THRESHOLD and tool.enabled and not getattr(tool, "auto_disabled", False):
        tool.enabled = False
        tool.auto_disabled = True
        tool.health_status = STATUS_AUTO_DISABLED
        auto_disabled_now = True
    else:
        # 已处于自动下线状态的工具再次失败：保持 auto_disabled 标记不丢
        already_disabled = getattr(tool, "auto_disabled", False)
        tool.health_status = STATUS_AUTO_DISABLED if already_disabled else STATUS_UNHEALTHY
    db.commit()
    logger.warning(
        "工具健康检查失败: id=%s name=%s 连续失败=%s%s",
        tool.id, tool.name, fails, " → 已自动下线" if auto_disabled_now else "",
    )
    return {
        "tool_id": tool.id, "name": tool.name, "healthy": False,
        "reason": reason, "consecutive_failures": fails,
        "auto_disabled": auto_disabled_now, "status": tool.health_status,
    }


def check_all_tools_health(db: Session) -> dict:
    """探测全部工具。跳过人工禁用（enabled=False 且非 auto_disabled）。"""
    tools = db.query(Tool).all()
    results = []
    checked = skipped = 0
    for tool in tools:
        if not tool.enabled and not getattr(tool, "auto_disabled", False):
            skipped += 1
            continue
        results.append(check_tool_health(db, tool))
        checked += 1
    disabled_now = [r["name"] for r in results if r.get("auto_disabled")]
    recovered = [r["name"] for r in results if r.get("recovered")]
    return {
        "total": len(tools), "checked": checked, "skipped": skipped,
        "healthy": sum(1 for r in results if r.get("healthy")),
        "unhealthy": sum(1 for r in results if not r.get("healthy")),
        "auto_disabled_now": disabled_now,
        "recovered_now": recovered,
        "results": results,
    }
