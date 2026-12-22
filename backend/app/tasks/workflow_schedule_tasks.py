"""工作流定时触发器：每分钟扫描已发布工作流的 schedule_trigger 节点，到点派发执行。

- scan_workflow_schedules：Celery beat 每分钟调用；用 croniter 判断该节点在该分钟
  是否有到期点（90 秒扫描窗口），Redis SETNX 做同周期幂等，创建 Execution 并派发。
- execute_scheduled_workflow：异步执行一次定时触发（走新引擎 run_workflow，
  与「测试运行」同一条链路），并回写 traces / logs / outputs。
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from app.core.celery_app import celery_app
from app.core.timezone import beijing_now
from app.database import SessionLocal
from app.models import Execution, ExecutionLog, ExecutionTrace, Workflow

logger = logging.getLogger(__name__)

# 扫描窗口：60 秒调度间隔 + 30 秒抖动余量（与报告中心 scan_report_schedules 一致）
_SCAN_WINDOW_SECONDS = 90


def _schedule_nodes(graph: dict) -> list[dict]:
    """从工作流图里挑出 schedule_trigger 节点（返回 node_id / cron / timezone）。"""
    nodes = (graph or {}).get("nodes") or []
    out: list[dict] = []
    for n in nodes:
        if not isinstance(n, dict):
            continue
        node_type = n.get("type")
        if not node_type and isinstance(n.get("data"), dict):
            node_type = n["data"].get("type")
        if node_type != "schedule_trigger":
            continue
        data = n.get("data") if isinstance(n.get("data"), dict) else {}
        cron = str(data.get("cron") or data.get("cron_expression") or "").strip()
        tz_name = str(data.get("timezone") or "Asia/Shanghai").strip() or "Asia/Shanghai"
        if cron:
            out.append({"node_id": str(n.get("id") or ""), "cron": cron, "timezone": tz_name})
    return out


def _due_period(cron: str, tz_name: str, now_utc: datetime) -> datetime | None:
    """判断 cron 最近一次到期时间是否落在 90 秒窗口内；是则返回该时刻（UTC）。"""
    from croniter import croniter

    try:
        tz = ZoneInfo(tz_name)
    except Exception:  # noqa: BLE001
        tz = ZoneInfo("Asia/Shanghai")
    try:
        it = croniter(cron, now_utc.astimezone(tz))
        prev = it.get_prev(datetime)
    except Exception:  # noqa: BLE001
        return None
    if prev.tzinfo is None:
        prev = prev.replace(tzinfo=tz)
    prev_utc = prev.astimezone(timezone.utc)
    if (now_utc - prev_utc).total_seconds() > _SCAN_WINDOW_SECONDS:
        return None
    return prev_utc


def _claim_period(workflow_id: int, node_id: str, period_utc: datetime) -> bool:
    """同一工作流节点同一周期只触发一次（Redis SETNX，TTL 180 秒；Redis 异常不阻断）。"""
    from app.core.redis_client import get_redis

    key = f"wf_schedule:{workflow_id}:{node_id}:{period_utc.strftime('%Y%m%d%H%M')}"
    try:
        return bool(get_redis().set(key, "1", nx=True, ex=180))
    except Exception as exc:  # noqa: BLE001
        logger.warning("定时触发器幂等键写入失败（Redis 异常，继续触发）: %s", exc)
        return True


@celery_app.task(name="scan_workflow_schedules")
def scan_workflow_schedules() -> dict:
    """每分钟扫描一遍已发布且启用的工作流，到点就建 Execution 并派发执行。"""
    now_utc = datetime.now(timezone.utc)
    triggered: list[dict] = []
    db = SessionLocal()
    try:
        workflows = (
            db.query(Workflow)
            .filter(Workflow.enabled.is_(True), Workflow.status == "published")
            .all()
        )
        for wf in workflows:
            try:
                graph = wf.graph_config if isinstance(wf.graph_config, dict) else {}
                for sn in _schedule_nodes(graph):
                    period = _due_period(sn["cron"], sn["timezone"], now_utc)
                    if period is None:
                        continue
                    if not _claim_period(wf.id, sn["node_id"], period):
                        continue
                    execution = Execution(
                        workflow_id=wf.id, status="pending", trigger_type="schedule"
                    )
                    db.add(execution)
                    db.commit()
                    db.refresh(execution)
                    execute_scheduled_workflow.delay(execution.id)
                    triggered.append({
                        "workflow_id": wf.id,
                        "node_id": sn["node_id"],
                        "execution_id": execution.id,
                    })
                    logger.info(
                        "工作流定时触发: workflow_id=%s node=%s execution_id=%s cron=%s",
                        wf.id, sn["node_id"], execution.id, sn["cron"],
                    )
            except Exception:  # noqa: BLE001
                logger.exception("工作流定时扫描异常: workflow_id=%s", wf.id)
                db.rollback()
        return {"triggered": triggered}
    finally:
        db.close()


@celery_app.task(name="execute_scheduled_workflow", soft_time_limit=600, time_limit=660)
def execute_scheduled_workflow(execution_id: int) -> dict:
    """执行一次定时触发的工作流运行（新引擎 run_workflow），回写执行记录。"""
    from app.core.security import decrypt_env_value
    from app.core.workflow_runner import run_workflow

    db = SessionLocal()
    try:
        ex = db.query(Execution).filter(Execution.id == execution_id).first()
        if ex is None:
            logger.warning("execute_scheduled_workflow: execution 不存在 id=%s", execution_id)
            return {"error": "execution not found"}
        wf = db.query(Workflow).filter(Workflow.id == ex.workflow_id).first()
        if wf is None:
            ex.status = "failed"
            ex.result = {"error": "workflow not found"}
            ex.finished_at = beijing_now()
            db.commit()
            return {"error": "workflow not found"}

        ex.status = "running"
        db.commit()

        env_vars_plain: dict[str, str] = {}
        for v in (wf.env_vars or []):
            if isinstance(v, dict) and v.get("name"):
                env_vars_plain[v["name"]] = decrypt_env_value(v.get("value") or "")

        try:
            result = asyncio.run(run_workflow(
                graph_config=wf.graph_config,
                payload={},
                trigger_type="schedule",
                execution_id=ex.id,
                workflow_id=wf.id,
                env_vars=env_vars_plain,
            ))
        except Exception as exc:  # noqa: BLE001
            logger.exception("定时工作流执行异常: execution_id=%s", execution_id)
            ex.status = "failed"
            ex.result = {"error": str(exc)}
            ex.finished_at = beijing_now()
            db.commit()
            return {"error": str(exc)}

        status = result.get("status", "success")
        traces = result.get("traces", []) or []
        logs = result.get("logs", []) or []
        workflow_outputs = result.get("outputs", {}) or {}

        for trace in traces:
            db.add(ExecutionTrace(
                execution_id=ex.id,
                node_id=trace.get("node_id"),
                node_type=trace.get("node_type"),
                input=trace.get("input"),
                output=trace.get("output"),
                status=trace.get("status", "success"),
            ))
        for entry in logs:
            db.add(ExecutionLog(
                execution_id=ex.id,
                node_id=entry.get("node_id"),
                level=entry.get("level", "info"),
                message=entry.get("message", ""),
            ))

        # 运行期间 run_workflow 已把断点 run_state 写进 result，重新读一下再合并，别覆盖丢失
        db.refresh(ex)
        final_result = {"context": result.get("ctx", {}), "outputs": workflow_outputs}
        if isinstance(ex.result, dict) and ex.result.get("run_state"):
            final_result["run_state"] = ex.result["run_state"]
        ex.status = status
        ex.result = final_result
        ex.finished_at = beijing_now()
        db.commit()
        logger.info("定时工作流执行完成: execution_id=%s status=%s", ex.id, status)
        return {"execution_id": ex.id, "status": status}
    finally:
        db.close()
