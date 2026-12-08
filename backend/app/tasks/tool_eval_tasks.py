"""工具评测定时任务（治理层：每天凌晨跑全量评测，发现行为退化）。"""
from __future__ import annotations

import logging

from app.core.celery_app import celery_app
from app.core.tool_eval import run_eval_for_tool
from app.database import SessionLocal
from app.models.tool import Tool

logger = logging.getLogger(__name__)


@celery_app.task(name="run_tool_evals")
def run_tool_evals() -> dict:
    """每天凌晨跑全部有评测用例的工具评测，汇总通过情况。

    通过率低于 80% 的工具记入 failed_tools，供前端/告警展示。
    """
    from app.models.tool_eval import ToolEvalCase

    db = SessionLocal()
    try:
        tools = db.query(Tool).filter(Tool.enabled.is_(True)).all()
        total = passed = failed = no_cases = 0
        failed_tools: list[str] = []
        for t in tools:
            has_cases = (
                db.query(ToolEvalCase)
                .filter(ToolEvalCase.tool_name == t.name)
                .first()
            )
            if not has_cases:
                no_cases += 1
                continue
            r = run_eval_for_tool(db, t.name, tool_id=t.id, created_by="scheduled")
            if r.get("error"):
                failed += 1
                failed_tools.append(f"{t.name}: {r['error']}")
            elif r.get("failed", 0) > 0:
                failed += 1
                failed_tools.append(f"{t.name}: {r['failed']}/{r['total']} 未通过")
            else:
                passed += 1
            total += 1

        logger.info(
            "定时评测完成: 有评测工具=%s 通过=%s 失败=%s 无用例=%s",
            total, passed, failed, no_cases,
        )
        return {
            "total": total,
            "passed": passed,
            "failed": failed,
            "no_cases": no_cases,
            "failed_tools": failed_tools,
        }
    finally:
        db.close()
