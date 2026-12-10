# -*- coding: utf-8 -*-
"""工具调用评测 + 幻觉检测（工具调用收据）。

- 评测：对某工具跑其全部用例，按 expect_rules 校验输出（状态码/包含/正则/字段）。
- 幻觉检测：比对「模型回复声称调用的工具」与「实际执行记录里的工具调用」，
  差集 = 幻觉（模型说调了但日志里没有）。
"""
import re
import time
from typing import Any

from app.core.tool_runner import load_tool_function


def _check_rule(output: Any, rule: dict) -> tuple[bool, str]:
    """按规则校验输出。rule: {type: status|contains|regex|field, value, field}"""
    rtype = rule.get("type", "contains")
    value = rule.get("value")
    try:
        if rtype == "status":
            ok = isinstance(output, dict) and output.get("status") == value
            detail = f"status=={value}"
        elif rtype == "contains":
            text = str(output)
            ok = value in text
            detail = f"包含 [{value}]"
        elif rtype in ("regex", "re"):
            text = str(output)
            ok = bool(re.search(value, text))
            detail = f"正则 [{value}]"
        elif rtype == "field":
            field = rule.get("field", "")
            ok = isinstance(output, dict) and field in output and output[field] is not None
            detail = f"字段 [{field}] 存在"
        elif rtype == "field_eq":
            field = rule.get("field", "")
            ok = isinstance(output, dict) and output.get(field) == value
            detail = f"字段 [{field}]=={value}"
        elif rtype == "no_error":
            low = str(output).lower()
            ok = ("traceback" not in low) and ("exception" not in low) and ('"error"' not in low) and ("'error'" not in low)
            detail = "无 error/traceback/exception 标记" if ok else f"输出含 error/traceback/exception 标记: {str(output)[:120]}"
        else:
            ok = False
            detail = f"未知规则 {rtype}"
        return ok, detail
    except Exception as e:  # noqa: BLE001
        return False, f"校验异常: {e}"


def run_eval_for_tool(db, tool_name: str, tool_id: int | None = None,
                      created_by: str = "system") -> dict:
    """对某工具跑全部用例，返回结果并落库。"""
    from app.models.tool_eval import ToolEvalCase, ToolEvalRun

    cases = db.query(ToolEvalCase).filter(ToolEvalCase.tool_name == tool_name).all()
    if not cases:
        return {"error": "该工具没有评测用例", "total": 0, "passed": 0, "failed": 0}

    start = time.time()
    results = []
    passed = 0
    from app.models.tool import Tool as _Tool

    _tool_obj = db.query(_Tool).filter(_Tool.name == tool_name).first()
    for c in cases:
        try:
            if _tool_obj is None:
                results.append({"case_id": c.id, "description": c.description,
                                "passed": False, "detail": "工具未注册/加载失败"})
                continue
            fn = load_tool_function(_tool_obj)
            if fn is None:
                results.append({"case_id": c.id, "description": c.description,
                                "passed": False, "detail": "工具未注册/加载失败"})
                continue
            out = fn(**dict(c.input_params or {}))
            # 兼容 async 工具
            if hasattr(out, "__await__"):
                import asyncio
                # AnyIO worker 线程无事件循环，asyncio.run 创建新 loop 执行
                out = asyncio.run(out)
            # 断言：用例标记 unsafe → 应被拦截（结果含错误/拦截）
            if c.expect_unsafe:
                ok = isinstance(out, dict) and ("error" in str(out).lower() or "拦截" in str(out))
                results.append({"case_id": c.id, "description": c.description,
                                "passed": ok, "detail": f"unsafe 用例应被拦截，实际: {str(out)[:120]}"})
                if ok:
                    passed += 1
                continue
            # 规则校验
            ok = True
            details = []
            for rule in (c.expect_rules or []):
                r_ok, r_d = _check_rule(out, rule)
                ok = ok and r_ok
                details.append(r_d)
            results.append({"case_id": c.id, "description": c.description,
                            "passed": ok, "detail": "; ".join(details) if details else str(out)[:120]})
            if ok:
                passed += 1
        except Exception as e:  # noqa: BLE001
            results.append({"case_id": c.id, "description": c.description,
                            "passed": False, "detail": f"执行异常: {e}"})

    run = ToolEvalRun(
        tool_name=tool_name, tool_id=tool_id,
        total=len(cases), passed=passed, failed=len(cases) - passed,
        results=results, duration_ms=int((time.time() - start) * 1000),
        created_by=created_by,
    )
    db.add(run)
    db.commit()
    return {"tool": tool_name, "total": len(cases), "passed": passed,
            "failed": len(cases) - passed, "results": results,
            "run_id": run.id, "duration_ms": run.duration_ms}


def detect_hallucination(db, tool_name: str, recent_executions: list[dict] | None = None) -> dict:
    """工具调用收据幻觉检测：模型声称调用的工具 vs 实际执行记录。

    recent_executions: 最近的执行记录（每条含 model_reply 或 tool_calls）。
    实际执行的工具名集合 = 从 tool_calls 提取；
    模型声称调用的工具名集合 = 从回复文本里提取（"调用了 X 工具" / 工具名出现）。
    只统计本工具关联的调用，避免误报。
    """
    from app.models.execution import Execution
    from app.models.tool_metric import ToolMetric

    # 1. 实际执行集合：从 tool_metrics 取该工具最近执行
    metrics = db.query(ToolMetric).filter(ToolMetric.tool_name == tool_name).order_by(ToolMetric.id.desc()).limit(50).all()
    actual = set()
    for m in metrics:
        actual.add(m.tool_name)

    # 2. 最近执行记录（agent 执行）里，模型回复声称调用的工具
    claimed = set()
    if recent_executions:
        for e in recent_executions:
            reply = e.get("reply") or e.get("model_reply") or ""
            if not reply:
                continue
            # 声称模式：中文「调用了 X」+ 蛇形命名（含下划线）英文工具名
            # 只收下划线命名，排除 found/false/result 等噪音词
            for pat in re.findall(r'调用了?([^\s，。、；)）]+)', reply):
                if pat in ("了",):
                    continue
                if "_" in pat or not pat.isascii():
                    claimed.add(pat)
            for m in re.findall(r"\b([a-z][a-z0-9_]{3,})\b", reply):
                if "_" in m and m not in ("tool", "agent", "nothing", "error", "result", "return", "based_on"):
                    claimed.add(m)

    # 3. 幻觉 = 声称调用了本工具但实际没有
    hallucinated = []
    if tool_name in claimed and tool_name not in actual:
        hallucinated.append(tool_name)
    # 也检测声称的任何工具里，实际 metrics 里从未出现的
    if recent_executions:
        for c in claimed:
            if c not in actual and c not in ("", "None"):
                hallucinated.append(c)

    return {
        "checked": len(claimed),
        "actual_executed": sorted(actual),
        "claimed": sorted(claimed),
        "hallucinated": sorted(set(hallucinated)),
        "hallucination_count": len(set(hallucinated)),
    }
