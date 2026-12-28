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
            # 已处理过的单直接跳过（人工已审批 / 上一轮超时已自动处理），
            # 避免老 waiting 单每 10 分钟被来回重扫、重复拉起
            if result.get("handled_at") or result.get("outcome"):
                continue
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

            if signal == "reject":
                # 超时拒绝：直接置终态，不重新拉起工作流
                ex.status = "rejected"
                ex.finished_at = beijing_now()
                db.commit()
                handled += 1
                logger.info(
                    "审批超时自动处理（拒绝，置终态）: execution_id=%s", ex.id
                )
                continue

            # 超时视为通过 / 继续执行：续跑前先置 running，避免下一轮扫描重复处理
            ex.status = "running"
            db.commit()

            try:
                from app.core.redis_client import get_redis

                get_redis().lpush(f"approval:{ex.id}", signal)
            except Exception:  # noqa: BLE001
                logger.exception("写入审批超时信号失败: execution_id=%s", ex.id)

            # P0-修复：改走新引擎断点续跑（与人工审批通过同一条链路），
            # 不重放已执行节点、不重复建审批单；执行结束后由任务写终态
            try:
                from app.tasks.workflow_tasks import run_workflow_task

                if ex.workflow_id is not None:
                    run_workflow_task.delay(
                        ex.id,
                        trigger_type="approval_timeout",
                        resume=True,
                        resume_signal=signal,
                    )
                else:
                    logger.warning(
                        "审批超时自动处理但 workflow 缺失，无法拉起: execution_id=%s", ex.id
                    )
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
