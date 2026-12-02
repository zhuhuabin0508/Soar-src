"""工具可观测性：每次调用记录成功率/耗时，支持 P99/成功率统计。

设计：
- 每次工具执行后写一条 tool_metrics 记录（tool_id, tool_name, success, duration_ms, token_used, cost）。
- 查询接口：按工具聚合成功率 / P50 / P95 / P99 / 平均耗时 / 调用次数。
"""
import logging
import time
from datetime import datetime, timedelta

logger = logging.getLogger(__name__)


def record_tool_metric(
    db,
    tool_id: int | None,
    tool_name: str,
    success: bool,
    duration_ms: int,
    token_used: int | None = None,
    cost: float | None = None,
    operator_user_id: int | None = None,
    operator_username: str | None = None,
    agent_id: int | None = None,
) -> None:
    """记录一次工具调用指标（失败不阻断主流程）。

    身份委托：operator_* + agent_id 记录「谁授权的哪个智能体调的」。
    """
    try:
        from app.models.tool_metric import ToolMetric

        db.add(
            ToolMetric(
                tool_id=tool_id,
                tool_name=tool_name,
                success=success,
                duration_ms=duration_ms,
                token_used=token_used,
                cost=cost,
                operator_user_id=operator_user_id,
                operator_username=operator_username,
                agent_id=agent_id,
            )
        )
        db.commit()
    except Exception as exc:  # noqa: BLE001
        logger.warning("工具指标记录失败（不影响主流程）: %s", exc)
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass


def get_tool_metrics(db, tool_name: str, hours: int = 24) -> dict:
    """聚合工具指标：成功率 / P50 / P95 / P99 / 平均耗时 / 调用次数。"""
    from app.models.tool_metric import ToolMetric

    since = datetime.utcnow() - timedelta(hours=hours)
    rows = (
        db.query(ToolMetric)
        .filter(ToolMetric.tool_name == tool_name, ToolMetric.created_at >= since)
        .all()
    )
    if not rows:
        return {
            "tool_name": tool_name, "hours": hours, "total": 0,
            "success_rate": None, "avg_ms": None, "p50_ms": None, "p95_ms": None, "p99_ms": None,
        }
    total = len(rows)
    success = sum(1 for r in rows if r.success)
    durations = sorted(r.duration_ms or 0 for r in rows)
    n = len(durations)

    def pct(p):
        if not n:
            return None
        return durations[min(n - 1, int(n * p))]

    return {
        "tool_name": tool_name,
        "hours": hours,
        "total": total,
        "success": success,
        "failed": total - success,
        "success_rate": round(success / total * 100, 2),
        "avg_ms": round(sum(durations) / n, 1) if n else None,
        "p50_ms": pct(0.5),
        "p95_ms": pct(0.95),
        "p99_ms": pct(0.99),
    }
