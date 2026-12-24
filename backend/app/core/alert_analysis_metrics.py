# -*- coding: utf-8 -*-
"""告警综合分析运行指标：汇总近一段时间内的耗时、token、上下文构成与队列/并发状态。

供监控接口返回看板数据，并由定时健康检查按阈值触发运营通知。
只做只读查询，不改变任何分析记录。
"""
from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import Session, load_only

from app.core.timezone import beijing_now

logger = logging.getLogger(__name__)

# 健康阈值（任一触发即告警）
HEALTH_THRESHOLDS = {
    # 模型阶段耗时 p95 上限（毫秒）
    "p95_llm_ms": 120_000,
    # 失败率上限（失败 / 已结束）
    "fail_rate": 0.05,
    # 平均单次分析发出的模型请求数上限（正常为 1，含重试/增量时增加）
    "avg_llm_calls": 2.0,
    # 大模型并发名额占用率上限：占用率超过该值且队列有积压时才告警
    # （名额上限为 2，两条分析并行属正常满载，不能仅凭占用率判定异常）
    "gate_usage": 0.9,
    # 触发并发告警所需的最小队列积压条数
    "gate_min_backlog": 1,
}
# 至少有多少条已结束记录才评估耗时与失败率，避免小样本误报
MIN_SAMPLES_FOR_RATIO = 5


def _percentile(values: list[float], ratio: float) -> int | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round(ratio * (len(ordered) - 1)))))
    return int(ordered[index])


def _avg(values: list[float]) -> int | None:
    return int(sum(values) / len(values)) if values else None


def _runtime_state() -> dict:
    """队列积压、并发名额占用与熔断状态（Redis 不可用时各项为 None）。"""
    state: dict[str, Any] = {
        "queue_backlog": None, "gate_used": None, "gate_capacity": None,
        "gate_usage": None, "breaker_open": None,
    }
    try:
        from app.tasks import alert_analysis_tasks as tasks

        client = tasks._gate_client()
        now = client.time()[0]  # 与名额过期判断使用同一时钟，避免 worker 与 Redis 时钟偏差
        client.zremrangebyscore(tasks.GATE_KEY, "-inf", now)
        backlog = int(client.llen("alert_analysis") or 0)
        gate_used = int(client.zcard(tasks.GATE_KEY) or 0)
        state.update(
            queue_backlog=backlog,
            gate_used=gate_used,
            gate_capacity=tasks.ANALYSIS_MAX_CONCURRENCY,
            gate_usage=round(gate_used / tasks.ANALYSIS_MAX_CONCURRENCY, 3),
            breaker_open=bool(client.exists(tasks.BREAKER_OPEN_KEY)),
        )
    except Exception:  # noqa: BLE001
        logger.debug("读取告警分析运行状态失败", exc_info=True)
    return state


def _analysis_summary(db: Session, since) -> dict:
    from app.models.alert_agent_analysis import AlertAgentAnalysis

    rows = (
        # 指标只用这几列，不加载分析结果、思维过程等大字段
        db.query(AlertAgentAnalysis)
        .options(
            load_only(
                AlertAgentAnalysis.status,
                AlertAgentAnalysis.duration_ms,
                AlertAgentAnalysis.input_tokens,
                AlertAgentAnalysis.output_tokens,
                AlertAgentAnalysis.metrics,
            )
        )
        .filter(AlertAgentAnalysis.finished_at.isnot(None), AlertAgentAnalysis.finished_at >= since)
        .order_by(AlertAgentAnalysis.id.desc())
        .limit(5000)
        .all()
    )
    finished = len(rows)
    failed = sum(1 for row in rows if row.status == "failed")
    running = (
        db.query(func.count(AlertAgentAnalysis.id))
        .filter(AlertAgentAnalysis.status.in_(("pending", "running")))
        .scalar() or 0
    )
    llm_ms = [row.duration_ms for row in rows if row.status == "success" and row.duration_ms]
    input_tokens = [row.input_tokens for row in rows if row.input_tokens]
    output_tokens = [row.output_tokens for row in rows if row.output_tokens]

    queue_wait: list[float] = []
    gate_retries = 0
    llm_calls: list[float] = []
    context_tokens: list[float] = []
    sections: dict[str, list[float]] = {}
    for row in rows:
        metrics = row.metrics if isinstance(row.metrics, dict) else None
        if not metrics:
            continue
        if metrics.get("queue_wait_ms") is not None:
            queue_wait.append(float(metrics["queue_wait_ms"]))
        gate_retries += int(metrics.get("gate_retries") or 0)
        if metrics.get("llm_calls"):
            llm_calls.append(float(metrics["llm_calls"]))
        context = metrics.get("context") or {}
        if context.get("est_tokens"):
            context_tokens.append(float(context["est_tokens"]))
        for name, item in (context.get("sections") or {}).items():
            if isinstance(item, dict) and item.get("est_tokens"):
                sections.setdefault(name, []).append(float(item["est_tokens"]))

    return {
        "finished": finished,
        "success": sum(1 for row in rows if row.status == "success"),
        "failed": failed,
        "in_flight": int(running),
        "fail_rate": round(failed / finished, 4) if finished else 0.0,
        "llm_ms": {
            "p50": _percentile(llm_ms, 0.5),
            "p95": _percentile(llm_ms, 0.95),
            "p99": _percentile(llm_ms, 0.99),
            "max": int(max(llm_ms)) if llm_ms else None,
            "avg": _avg(llm_ms),
        },
        "input_tokens": {"avg": _avg([float(v) for v in input_tokens]), "p95": _percentile([float(v) for v in input_tokens], 0.95)},
        "output_tokens": {"avg": _avg([float(v) for v in output_tokens]), "p95": _percentile([float(v) for v in output_tokens], 0.95)},
        "queue_wait_ms": {"avg": _avg(queue_wait), "p95": _percentile(queue_wait, 0.95)},
        "gate_retries": gate_retries,
        "avg_llm_calls": round(sum(llm_calls) / len(llm_calls), 2) if llm_calls else None,
        "context_est_tokens": {"avg": _avg(context_tokens), "p95": _percentile(context_tokens, 0.95)},
        "context_sections_avg": {
            name: _avg(values) for name, values in sorted(sections.items())
        },
    }


def _model_call_summary(db: Session, since) -> dict:
    from app.models.model_call_log import ModelCallLog

    rows = (
        db.query(
            ModelCallLog.latency_ms, ModelCallLog.status, ModelCallLog.first_token_ms,
            ModelCallLog.finish_reason, ModelCallLog.attempt, ModelCallLog.input_tokens,
            ModelCallLog.context_tokens_est,
        )
        .filter(
            ModelCallLog.trigger_type == "alert_analysis",
            ModelCallLog.created_at >= since,
        )
        .order_by(ModelCallLog.id.desc())
        .limit(20000)
        .all()
    )
    latency = [float(r.latency_ms) for r in rows if r.status == "success" and r.latency_ms]
    first_token = [float(r.first_token_ms) for r in rows if r.status == "success" and r.first_token_ms]
    finish_reasons: dict[str, int] = {}
    retries = 0
    ratios: list[float] = []
    for r in rows:
        if r.finish_reason:
            finish_reasons[r.finish_reason] = finish_reasons.get(r.finish_reason, 0) + 1
        if (r.attempt or 1) > 1:
            retries += 1
        if r.input_tokens and r.context_tokens_est:
            ratios.append(r.context_tokens_est / r.input_tokens)
    total = len(rows)
    failed = sum(1 for r in rows if r.status == "failed")
    return {
        "calls": total,
        "failed": failed,
        "fail_rate": round(failed / total, 4) if total else 0.0,
        "retried": retries,
        "latency_ms": {"p50": _percentile(latency, 0.5), "p95": _percentile(latency, 0.95)},
        "first_token_ms": {"avg": _avg(first_token), "p95": _percentile(first_token, 0.95)},
        "finish_reasons": finish_reasons,
        # 估算 token / 实际输入 token：接近 1 说明估算准确，明显偏离需调整估算系数
        "est_to_actual_ratio": round(sum(ratios) / len(ratios), 3) if ratios else None,
    }


def evaluate_thresholds(summary: dict, runtime: dict) -> list[dict]:
    """按阈值检查，返回超限项列表（空列表表示健康）。"""
    issues: list[dict] = []
    if summary["finished"] >= MIN_SAMPLES_FOR_RATIO:
        if summary["fail_rate"] > HEALTH_THRESHOLDS["fail_rate"]:
            issues.append({
                "metric": "fail_rate", "value": summary["fail_rate"],
                "threshold": HEALTH_THRESHOLDS["fail_rate"],
                "message": f"失败率 {summary['fail_rate']:.1%} 超过阈值 {HEALTH_THRESHOLDS['fail_rate']:.0%}",
            })
        p95 = summary["llm_ms"]["p95"]
        if p95 is not None and p95 > HEALTH_THRESHOLDS["p95_llm_ms"]:
            issues.append({
                "metric": "p95_llm_ms", "value": p95,
                "threshold": HEALTH_THRESHOLDS["p95_llm_ms"],
                "message": f"模型阶段耗时 p95 {p95 / 1000:.0f} 秒超过阈值 {HEALTH_THRESHOLDS['p95_llm_ms'] // 1000} 秒",
            })
        avg_calls = summary["avg_llm_calls"]
        if avg_calls is not None and avg_calls > HEALTH_THRESHOLDS["avg_llm_calls"]:
            issues.append({
                "metric": "avg_llm_calls", "value": avg_calls,
                "threshold": HEALTH_THRESHOLDS["avg_llm_calls"],
                "message": f"单次分析平均发起 {avg_calls:.1f} 次模型请求，超过阈值 {HEALTH_THRESHOLDS['avg_llm_calls']}",
            })
    usage = runtime.get("gate_usage")
    backlog = runtime.get("queue_backlog")
    # 名额占满且队列确有积压才算异常：仅两条分析并行（占满 2 个名额）是正常满载
    if (
        usage is not None
        and usage > HEALTH_THRESHOLDS["gate_usage"]
        and backlog is not None
        and int(backlog) >= int(HEALTH_THRESHOLDS["gate_min_backlog"])
    ):
        issues.append({
            "metric": "gate_usage", "value": usage,
            "threshold": HEALTH_THRESHOLDS["gate_usage"],
            "message": f"大模型并发名额占用 {runtime.get('gate_used')}/{runtime.get('gate_capacity')}，队列积压 {runtime.get('queue_backlog')} 条",
        })
    return issues


def collect_metrics(
    db: Session, hours: int = 24, *, minutes: int | None = None,
) -> dict:
    """汇总统计窗口内的分析耗时/token/上下文指标、模型调用指标与运行状态。

    ``minutes`` 优先于 ``hours``，供短窗口的健康检查使用。
    """
    if minutes:
        window = timedelta(minutes=max(1, int(minutes)))
        hours = minutes / 60
    else:
        hours = max(1, min(int(hours or 24), 24 * 30))
        window = timedelta(hours=hours)
    since = beijing_now() - window
    summary = _analysis_summary(db, since)
    runtime = _runtime_state()
    return {
        "window_hours": hours,
        "analysis": summary,
        "model_calls": _model_call_summary(db, since),
        "runtime": runtime,
        "thresholds": HEALTH_THRESHOLDS,
        "issues": evaluate_thresholds(summary, runtime),
        "collected_at": beijing_now().strftime("%Y-%m-%d %H:%M:%S"),
    }
