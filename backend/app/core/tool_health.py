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
from datetime import datetime, timedelta

import httpx
from sqlalchemy.orm import Session

from app.models.tool import Tool
from app.database import SessionLocal

logger = logging.getLogger(__name__)

# 连续失败多少次自动下线（方案：连续失败 3 次自动下线+熔断）
AUTO_DISABLE_THRESHOLD = 3
# 健康检查 HTTP 超时上限（秒），实际取 min(http_config.timeout, 此值)
MAX_PROBE_TIMEOUT = 8.0

STATUS_HEALTHY = "healthy"
STATUS_UNHEALTHY = "unhealthy"
STATUS_AUTO_DISABLED = "auto_disabled"
STATUS_HALF_OPEN = "half_open"
STATUS_UNKNOWN = "unknown"

# 滑动窗口熔断：最近 WINDOW_MINUTES 分钟内实际调用失败率 >= WINDOW_FAIL_RATE
# 且样本数 >= WINDOW_MIN_SAMPLES 时自动下线（区别于连续失败计数，抗偶发抖动）
WINDOW_MINUTES = 5
WINDOW_MIN_SAMPLES = 5
WINDOW_FAIL_RATE = 0.8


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


def _window_error_rate(db: Session, tool: Tool, now: datetime) -> bool:
    """滑动窗口熔断：最近 WINDOW_MINUTES 分钟内实际调用失败率 >= WINDOW_FAIL_RATE。

    基于 ToolMetric 真实调用记录（成功/失败），样本不足 WINDOW_MIN_SAMPLES 时不触发，
    避免偶发一次失败就误伤。时区与 get_tool_metrics 一致（UTC）。
    """
    try:
        from app.models.tool_metric import ToolMetric

        since = now - timedelta(minutes=WINDOW_MINUTES)
        rows = (
            db.query(ToolMetric)
            .filter(ToolMetric.tool_id == tool.id, ToolMetric.created_at >= since)
            .all()
        )
        if len(rows) < WINDOW_MIN_SAMPLES:
            return False
        failed = sum(1 for r in rows if not r.success)
        return failed / len(rows) >= WINDOW_FAIL_RATE
    except Exception as exc:  # noqa: BLE001
        logger.warning("滑动窗口错误率计算失败（不影响主流程）: %s", exc)
        return False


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
        tool.last_check_at = now
        tool.consecutive_failures = 0
        recovered = False
        if getattr(tool, "auto_disabled", False):
            if tool.health_status == STATUS_HALF_OPEN:
                # 半开状态：连续第二次探测成功 → 确认恢复上线
                tool.auto_disabled = False
                tool.enabled = True
                tool.health_status = STATUS_HEALTHY
                recovered = True
            else:
                # 首次探测成功：先进入半开（放一个试探），等下一次确认才恢复
                tool.health_status = STATUS_HALF_OPEN
        else:
            tool.health_status = STATUS_HEALTHY
        db.commit()
        if recovered:
            logger.info("工具已自动恢复上线（半开确认）: id=%s name=%s", tool.id, tool.name)
        return {
            "tool_id": tool.id, "name": tool.name, "healthy": True,
            "reason": reason, "recovered": recovered, "status": tool.health_status,
        }

    # 失败：累计次数 + 滑动窗口错误率，双信号触发自动下线
    tool.consecutive_failures = (tool.consecutive_failures or 0) + 1
    tool.last_check_at = now
    fails = tool.consecutive_failures
    already_disabled = getattr(tool, "auto_disabled", False)
    window_trip = _window_error_rate(db, tool, now)  # 滑动窗口：最近 5 分钟实际调用失败率
    auto_disabled_now = False
    if tool.enabled and not already_disabled and (fails >= AUTO_DISABLE_THRESHOLD or window_trip):
        tool.enabled = False
        tool.auto_disabled = True
        tool.health_status = STATUS_AUTO_DISABLED
        auto_disabled_now = True
    elif already_disabled:
        # 半开确认失败（或仍在下线中）：保持 auto_disabled，重置到下线态
        tool.health_status = STATUS_AUTO_DISABLED
    else:
        tool.health_status = STATUS_UNHEALTHY
    db.commit()
    logger.warning(
        "工具健康检查失败: id=%s name=%s 连续失败=%s 窗口熔断=%s%s",
        tool.id, tool.name, fails, window_trip,
        " → 已自动下线" if auto_disabled_now else "",
    )
    return {
        "tool_id": tool.id, "name": tool.name, "healthy": False,
        "reason": reason, "consecutive_failures": fails,
        "window_trip": window_trip, "auto_disabled": auto_disabled_now,
        "status": tool.health_status,
    }


def check_all_tools_health(db: Session) -> dict:
    """探测全部工具。跳过人工禁用（enabled=False 且非 auto_disabled）。"""
    tools = db.query(Tool).all()
    results = []
    checked = skipped = 0
    # 并发探活：HTTP 探活是 IO 密集，串行逐个等会抖到几十秒（102 工具曾 51.96s），
    # 用线程池并发（上限 8），单轮耗时压到秒级
    from concurrent.futures import ThreadPoolExecutor

    def _probe_one(item):
        tool_id, name = item
        db2 = SessionLocal()
        try:
            tool = db2.query(Tool).filter(Tool.id == tool_id).first()
            if tool is None:
                return None
            if not tool.enabled and not getattr(tool, "auto_disabled", False):
                return None
            return check_tool_health(db2, tool)
        except Exception as exc:  # noqa: BLE001
            logger.error("健康检查线程异常 id=%s name=%s err=%s", tool_id, name, exc)
            return None
        finally:
            db2.close()

    with ThreadPoolExecutor(max_workers=8) as pool:
        for r in pool.map(_probe_one, [(t.id, t.name) for t in tools]):
            if r is None:
                skipped += 1
                continue
            results.append(r)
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
