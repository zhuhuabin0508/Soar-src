"""R5 归一化真实样本回放门禁。

样本走与线上一致的预处理 + ParseEngine 解析，再经 Event v1 投影计算核心字段
覆盖率；发布前必须通过（失败可用 break-glass + 原因放行并留证）。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
from typing import Any, Optional

from app.core.log_receiver_manager.activity_projection import apply_activity_projection
from app.core.log_receiver_manager.events import NormalizedEvent
from app.core.log_receiver_manager.pipeline.preprocessors import (
    DEFAULT_PREPROCESSOR_CHAIN,
    run_preprocessor_chain,
)
from app.engine.parser_engine import ParseEngine

logger = logging.getLogger(__name__)

# 告警事件必须具备的核心字段（用于覆盖率口径；源/目的 IP 允许为空）
CORE_FIELDS: tuple[str, ...] = (
    "uuid",
    "alert_name",
    "risk_level",
    "occur_timestamp",
    "device_type",
)
DEFAULT_MIN_COVERAGE = 0.9
DEFAULT_MIN_SAMPLES = 1


def min_coverage() -> float:
    try:
        return float(os.getenv("R5_MIN_COVERAGE", str(DEFAULT_MIN_COVERAGE)))
    except (TypeError, ValueError):
        return DEFAULT_MIN_COVERAGE


def min_samples() -> int:
    try:
        return int(os.getenv("R5_MIN_SAMPLES", str(DEFAULT_MIN_SAMPLES)))
    except (TypeError, ValueError):
        return DEFAULT_MIN_SAMPLES


def sample_hash(raw: str) -> str:
    return hashlib.sha256(str(raw or "").encode("utf-8", errors="ignore")).hexdigest()


def _is_empty(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, dict, tuple, set)):
        return len(value) == 0
    return False


def coverage_of(fields: dict) -> tuple[float, list[str]]:
    """核心字段覆盖率 + 缺失字段列表。"""
    missing = [name for name in CORE_FIELDS if _is_empty(fields.get(name))]
    return round((len(CORE_FIELDS) - len(missing)) / len(CORE_FIELDS), 4), missing


def _parse_raw(raw: str) -> list[Any]:
    payload = run_preprocessor_chain(DEFAULT_PREPROCESSOR_CHAIN, str(raw or ""))
    if isinstance(payload, list):
        return payload
    return [payload]


def replay_one(
    engine: ParseEngine,
    strategy: dict,
    sample: dict,
) -> dict:
    """单条样本回放：返回状态、命中规则、覆盖率与缺失字段。"""
    raw = str(sample.get("raw") or "")
    name = str(sample.get("name") or f"样本#{sample.get('id') or ''}")
    try:
        expected = json.loads(sample.get("expected_fields") or "[]")
    except (TypeError, ValueError):
        expected = []
    if not isinstance(expected, list):
        expected = []

    items = _parse_raw(raw)
    best: Optional[dict] = None
    errors: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            errors.append("预处理结果不是 JSON 对象")
            continue
        result = engine.parse_one(item, strategy=strategy)
        if result is None or result.status == "fail":
            errors.append((result.error_msg if result else "") or "解析失败")
            continue
        norm = NormalizedEvent.from_parse_result(result)
        apply_activity_projection(norm)
        fields = norm.to_alert_fields()
        coverage, missing = coverage_of(fields)
        missing_expected = [k for k in expected if _is_empty(fields.get(k))]
        candidate = {
            "sample_id": sample.get("id"),
            "name": name,
            "sample_hash": sample_hash(raw),
            "status": result.status,
            "rule_id": result.rule_id or "",
            "log_type": result.log_type or "",
            "field_count": len(fields),
            "coverage": coverage,
            "missing_core": missing,
            "missing_expected": missing_expected,
            "error": "",
        }
        if best is None or candidate["coverage"] > best["coverage"]:
            best = candidate

    if best is not None:
        return best
    return {
        "sample_id": sample.get("id"),
        "name": name,
        "sample_hash": sample_hash(raw),
        "status": "fail",
        "rule_id": "",
        "log_type": "",
        "field_count": 0,
        "coverage": 0.0,
        "missing_core": list(CORE_FIELDS),
        "missing_expected": expected,
        "error": "; ".join(errors[:3]) or "未命中任何解析规则",
    }


def replay_samples(
    strategy: dict,
    samples: list[dict],
    *,
    threshold: Optional[float] = None,
    required_samples: Optional[int] = None,
) -> dict:
    """回放全部启用样本并给出门禁结论。"""
    threshold = min_coverage() if threshold is None else float(threshold)
    required_samples = min_samples() if required_samples is None else int(required_samples)
    engine = ParseEngine(loader=None, sink=None)

    details = [replay_one(engine, strategy, sample) for sample in samples]
    total = len(details)
    failed = [d for d in details if d["status"] == "fail"]
    coverage = round(sum(d["coverage"] for d in details) / total, 4) if total else 0.0
    missing_expected = [d for d in details if d.get("missing_expected")]
    passed = (
        total >= required_samples
        and not failed
        and not missing_expected
        and coverage >= threshold
    )
    reason = ""
    if total == 0:
        reason = "未配置启用的真实样本，已跳过门禁"
    elif total < required_samples:
        reason = f"启用样本不足：{total} < 要求 {required_samples}"
    elif failed:
        reason = f"{len(failed)} 条样本解析失败"
    elif missing_expected:
        reason = f"{len(missing_expected)} 条样本缺少期望字段"
    elif coverage < threshold:
        reason = f"核心字段覆盖率 {coverage:.0%} 低于阈值 {threshold:.0%}"

    return {
        "sample_count": total,
        "passed_count": total - len(failed),
        "failed_count": len(failed),
        "coverage": coverage,
        "min_coverage": threshold,
        "required_samples": required_samples,
        "core_fields": list(CORE_FIELDS),
        "passed": passed,
        "skipped": total == 0,
        "reason": reason,
        "details": details,
    }


def proof_summary(
    strategy_id: int,
    verdict: dict,
    *,
    version_no: Optional[int] = None,
    break_glass: bool = False,
    reason: str = "",
    created_by: str = "",
) -> dict:
    """构造可直接写入 NormalizationProof 的字段 dict（不含 ORM/DB 操作）。"""
    return {
        "strategy_id": strategy_id,
        "version_no": version_no,
        "sample_count": verdict["sample_count"],
        "passed_count": verdict["passed_count"],
        "failed_count": verdict["failed_count"],
        "coverage": verdict["coverage"],
        "min_coverage": verdict["min_coverage"],
        "core_fields": json.dumps(verdict["core_fields"], ensure_ascii=False),
        "sample_hashes": json.dumps(
            [d.get("sample_hash") or "" for d in verdict["details"]],
            ensure_ascii=False,
        ),
        "details": json.dumps(verdict["details"], ensure_ascii=False, default=str),
        "passed": 1 if verdict["passed"] else 0,
        "break_glass": 1 if break_glass else 0,
        "reason": (reason or verdict.get("reason") or "")[:500],
        "created_by": created_by or "",
    }
