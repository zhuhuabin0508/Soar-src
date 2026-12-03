"""P4 分析台账：事件分析运行、工具证据与时间线。

使用 ContextVar 把当前分析 run 传给工具执行层：Agent 研判期间的工具调用
（XDR 查询、资产/情报查询等）自动记为 ``event_evidence``，无需逐个工具改造。
所有写入失败只记日志，不影响研判主流程。
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any, Optional

from app.core.timezone import beijing_now

logger = logging.getLogger(__name__)

_current_run_id: ContextVar[Optional[str]] = ContextVar("event_analysis_run_id", default=None)

# 从工具结果中提取的可引用 ID 字段（去重后作为 log_ids）
_ID_KEYS = frozenset({
    "alertId", "alert_id", "alertUuid", "alert_uuid", "logId", "log_id",
    "eventId", "event_id", "uuid", "incidentId", "incident_id",
})
_ID_LIMIT = 50
_SUMMARY_LIMIT = 2000


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="ignore")).hexdigest()


def current_run_id() -> Optional[str]:
    return _current_run_id.get()


def _json_default(value: Any) -> str:
    return str(value)


def _serialize(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=_json_default, sort_keys=True)
    except Exception:  # noqa: BLE001
        return str(value)


def _extract_log_ids(value: Any, out: set[str]) -> None:
    if len(out) >= _ID_LIMIT or value is None:
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if key in _ID_KEYS and isinstance(item, (str, int)) and str(item).strip():
                out.add(str(item).strip())
            elif isinstance(item, (dict, list)):
                _extract_log_ids(item, out)
    elif isinstance(value, list):
        for item in value[:100]:
            _extract_log_ids(item, out)


def _strip_untrusted(text: str) -> str:
    """去掉不可信包裹标记，保留数据内容。"""
    return re.sub(r"<<<UNTRUSTED_[A-Z_]+\n?|UNTRUSTED_[A-Z_]+>>>", "", text)


def start_run(
    *,
    event_id: Optional[int],
    alert_uuid: str = "",
    agent_id: Optional[int] = None,
    model_name: str = "",
    trigger_source: str = "",
) -> Optional[str]:
    """创建分析运行并设置上下文；失败返回 None。"""
    run_id = uuid.uuid4().hex
    _current_run_id.set(run_id)
    from app.database import SessionLocal
    from app.models.event_analysis import EventAnalysisRun

    db = SessionLocal()
    try:
        db.add(EventAnalysisRun(
            run_id=run_id,
            event_id=event_id,
            alert_uuid=str(alert_uuid or "")[:128],
            agent_id=agent_id,
            model_name=str(model_name or "")[:128],
            trigger_source=str(trigger_source or "")[:64],
            status="running",
        ))
        db.commit()
        return run_id
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.exception("分析运行创建失败（研判继续）")
        # 创建失败必须清空上下文，否则后续工具证据会挂到不存在的 run
        if _current_run_id.get() == run_id:
            _current_run_id.set(None)
        return None
    finally:
        db.close()


def finish_run(
    run_id: Optional[str],
    *,
    status: str = "success",
    conclusion: str = "",
    confidence: Optional[float] = None,
    input_tokens: Optional[int] = None,
    output_tokens: Optional[int] = None,
    error: str = "",
) -> None:
    """结束分析运行并清理上下文。"""
    if run_id:
        from app.database import SessionLocal
        from app.models.event_analysis import EventAnalysisRun

        total = None
        if input_tokens is not None or output_tokens is not None:
            total = int(input_tokens or 0) + int(output_tokens or 0)
        db = SessionLocal()
        try:
            row = db.query(EventAnalysisRun).filter(EventAnalysisRun.run_id == run_id).first()
            if row is not None:
                row.status = status
                row.conclusion = (conclusion or "")[:8000] or None
                row.confidence = confidence
                row.input_tokens = input_tokens
                row.output_tokens = output_tokens
                row.token_cost = total
                row.error = (error or "")[:4000] or None
                row.finished_at = beijing_now()
                db.commit()
        except Exception:  # noqa: BLE001
            db.rollback()
            logger.exception("分析运行结束写入失败 run_id=%s", run_id)
        finally:
            db.close()
    if _current_run_id.get() == run_id:
        _current_run_id.set(None)


def record_tool_evidence(
    *,
    tool_name: str,
    arguments: Any,
    result: Any,
    is_error: bool = False,
    duration_ms: Optional[int] = None,
    raw_ref: str = "",
) -> None:
    """记录一次工具调用证据（仅在分析 run 上下文中生效）。

    (run_id, query_hash, result_hash) 唯一，重复调用/重复查询不会产生重复证据。
    """
    run_id = _current_run_id.get()
    if not run_id:
        return
    query_hash = _sha256(_serialize(arguments))
    result_hash = _sha256(_serialize(result))
    ids: set[str] = set()
    _extract_log_ids(result, ids)
    summary = _strip_untrusted(_serialize(result))[:_SUMMARY_LIMIT]

    from app.database import SessionLocal
    from app.models.event_analysis import EventAnalysisRun, EventEvidence

    db = SessionLocal()
    try:
        run = db.query(EventAnalysisRun).filter(EventAnalysisRun.run_id == run_id).first()
        exists = (
            db.query(EventEvidence.id)
            .filter(
                EventEvidence.run_id == run_id,
                EventEvidence.query_hash == query_hash,
                EventEvidence.result_hash == result_hash,
            )
            .first()
        )
        if exists:
            return
        db.add(EventEvidence(
            run_id=run_id,
            event_id=run.event_id if run else None,
            tool_name=str(tool_name or "")[:128],
            query_hash=query_hash,
            result_hash=result_hash,
            log_ids=json.dumps(sorted(ids), ensure_ascii=False),
            summary=summary,
            raw_ref=str(raw_ref or "")[:512],
            is_error=1 if is_error else 0,
            duration_ms=duration_ms,
        ))
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
        # 并发重复写入由唯一约束兜底，属正常情况，不打断工具
        logger.debug("证据写入跳过（可能重复）: run=%s tool=%s", run_id, tool_name)
    finally:
        db.close()


def _run_dict(row) -> dict:
    return {
        "run_id": row.run_id,
        "event_id": row.event_id,
        "alert_uuid": row.alert_uuid,
        "agent_id": row.agent_id,
        "model_name": row.model_name,
        "trigger_source": row.trigger_source,
        "status": row.status,
        "conclusion": row.conclusion,
        "confidence": row.confidence,
        "input_tokens": row.input_tokens,
        "output_tokens": row.output_tokens,
        "token_cost": row.token_cost,
        "error": row.error,
        "started_at": row.started_at.strftime("%Y-%m-%d %H:%M:%S") if row.started_at else None,
        "finished_at": row.finished_at.strftime("%Y-%m-%d %H:%M:%S") if row.finished_at else None,
    }


def _evidence_dict(row, include_summary: bool = True) -> dict:
    try:
        log_ids = json.loads(row.log_ids or "[]")
    except (TypeError, ValueError):
        log_ids = []
    out = {
        "id": row.id,
        "run_id": row.run_id,
        "event_id": row.event_id,
        "tool_name": row.tool_name,
        "query_hash": row.query_hash,
        "result_hash": row.result_hash,
        "log_ids": log_ids if isinstance(log_ids, list) else [],
        "raw_ref": row.raw_ref,
        "is_error": bool(row.is_error),
        "duration_ms": row.duration_ms,
        "retrieved_at": row.retrieved_at.strftime("%Y-%m-%d %H:%M:%S") if row.retrieved_at else None,
    }
    if include_summary:
        out["summary"] = row.summary
    return out


def timeline(event_id: int, *, include_summary: bool = True) -> dict:
    """按事件还原分析时间线：runs（含证据列表）。"""
    from app.database import SessionLocal
    from app.models.event_analysis import EventAnalysisRun, EventEvidence

    db = SessionLocal()
    try:
        runs = (
            db.query(EventAnalysisRun)
            .filter(EventAnalysisRun.event_id == event_id)
            .order_by(EventAnalysisRun.id.desc())
            .all()
        )
        run_ids = [r.run_id for r in runs]
        evidence = []
        if run_ids:
            evidence = (
                db.query(EventEvidence)
                .filter(EventEvidence.run_id.in_(run_ids))
                .order_by(EventEvidence.id.asc())
                .all()
            )
        grouped: dict[str, list] = {}
        for row in evidence:
            grouped.setdefault(row.run_id, []).append(_evidence_dict(row, include_summary))
        items = []
        for run in runs:
            item = _run_dict(run)
            item["evidence"] = grouped.get(run.run_id, [])
            items.append(item)
        return {"event_id": event_id, "runs": items, "total_runs": len(items)}
    finally:
        db.close()


def export_pack(event_id: int) -> dict:
    """导出事件分析包（JSON-serializable）。"""
    from app.database import SessionLocal
    from app.models.alert_event import AlertEvent

    data = timeline(event_id)
    db = SessionLocal()
    try:
        alert = db.query(AlertEvent).filter(AlertEvent.id == event_id).first()
        if alert is not None:
            data["event"] = {
                "id": alert.id,
                "uuid": alert.uuid,
                "alert_name": alert.alert_name,
                "risk_level": alert.risk_level,
                "risk_level_name": alert.risk_level_name,
                "src_ip": alert.src_ip,
                "dst_ip": alert.dst_ip,
                "occur_timestamp": alert.occur_timestamp.isoformat() if alert.occur_timestamp else None,
                "xdr_alert_id": alert.xdr_alert_id or "",
                "event_version": alert.event_version,
            }
    finally:
        db.close()
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "event_id": event_id,
        **data,
    }
