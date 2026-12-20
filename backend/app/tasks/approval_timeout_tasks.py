"""审批超时自动处理 / 升级扫描。

由 Celery beat 每 10 分钟触发（见 ``celery_app.py`` 的 ``check-approval-timeouts``）：

1. 扫描 ``status == "waiting_for_approval"`` 的执行记录；
2. 超过 ``review_meta.timeout_hours``（默认 24 小时）未处理时：
   - 配了 ``escalate_to`` 且尚未升级 → 先转交上级并记 ``escalated_at``，本轮不自动处理；
   - 否则按 ``on_timeout`` 自动处理：approve / reject / continue（escalate 视为 approve 兜底）；
3. 自动处理后写 Redis 信号并重新拉起工作流（与人工审批一致）。
"""
import logging
from datetime import timedelta

from app.core.celery_app import celery_app
from app.core.timezone import beijing_now, beijing_now_iso
from app.database import SessionLocal

logger = logging.getLogger(__name__)


@celery_app.task(name="check_approval_timeouts")
def check_approval_timeouts() -> dict:
    """扫描超时的待审批记录，按配置升级或自动处理。"""
    from app.models.execution import Execution

    db = SessionLocal()
    handled = 0
    rows = []
    # DB 列与 beijing_now() 都是北京时间 naive，可直接比较
    now = beijing_now()
    try:
        rows = (
            db.query(Execution)
            .filter(Execution.status == "waiting_for_approval")
            .all()
        )
        for ex in rows:
            result = dict(ex.result or {})
            meta = result.get("review_meta") or {}
            try:
                timeout_hours = float(meta.get("timeout_hours") or 24)
            except (TypeError, ValueError):
                timeout_hours = 24.0

            if ex.created_at is None:
                continue
            if ex.created_at + timedelta(hours=timeout_hours) > now:
                continue

            # ① 配了上级且还没升级过：先转交，本轮不自动处理
            if meta.get("escalate_to") and not meta.get("escalated"):
                meta2 = dict(meta)
                meta2["escalated"] = True
                meta2["escalated_to"] = meta.get("escalate_to")
                meta2["escalated_at"] = beijing_now_iso()
                result["review_meta"] = meta2
                result["escalated_at"] = beijing_now_iso()
                ex.result = result
                db.commit()
                handled += 1
                logger.info(
                    "审批超时已升级: execution_id=%s, to=%s",
                    ex.id,
                    meta.get("escalate_to"),
                )
                continue

            # ② 按 on_timeout 自动处理
            on_timeout = (meta.get("on_timeout") or "approve").lower()
            signal = on_timeout if on_timeout in ("approve", "reject", "continue") else "approve"
            result["outcome"] = f"timeout_{signal}"
            result["handled_at"] = beijing_now_iso()
            result["handled_by"] = "system_timeout"
            ex.result = result
            db.commit()

            try:
                from app.core.redis_client import get_redis

                get_redis().lpush(f"approval:{ex.id}", signal)
            except Exception:  # noqa: BLE001
                logger.exception("写入审批超时信号失败: execution_id=%s", ex.id)

            try:
                from app.tasks.workflow_tasks import execute_workflow

                wf = ex.workflow
                payload = (result.get("context") or {}).get("payload", {})
                graph = result.get("graph_config") or (
                    wf.graph_config if wf is not None else None
                )
                if graph is not None and ex.workflow_id is not None:
                    execute_workflow.delay(ex.workflow_id, payload, graph, ex.id)
            except Exception:  # noqa: BLE001
                logger.exception("审批超时后重新拉起工作流失败: execution_id=%s", ex.id)

            handled += 1
            logger.info(
                "审批超时自动处理: execution_id=%s, signal=%s", ex.id, signal
            )
    finally:
        db.close()

    logger.info("审批超时扫描完成: checked=%d, handled=%d", len(rows), handled)
    return {"checked": len(rows), "handled": handled}
