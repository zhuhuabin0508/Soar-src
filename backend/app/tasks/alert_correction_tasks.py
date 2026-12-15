# -*- coding: utf-8 -*-
"""安全GPT分析结果人工纠正的后台任务。

每轮纠正交互（提交纠正 / 回答澄清问题）由 API 登记轮次后投递本任务，
模型调用在 worker 中完成，前端轮询会话状态。交互明细写入纠正轮次表，
每个处理完成的轮次同时写入审计日志（audit_logs），支持全链路追溯。
"""
import asyncio
import logging

from celery.exceptions import SoftTimeLimitExceeded

from app.core.alert_correction import (
    AlertCorrectionSession,
    AlertCorrectionTurn,
    CorrectionError,
    fail_turn,
    run_turn,
    session_to_dict,
)
from app.core.celery_app import celery_app
from app.database import SessionLocal, close_db_session

logger = logging.getLogger(__name__)


def _audit_turn(db, session, turn) -> None:
    """轮次处理结果写入审计日志（独立会话，失败不影响任务）。"""
    from app.core.audit import log_audit

    output = turn.gpt_output or {}
    rule = None
    if turn.status == "rule" and session.rule_id:
        from app.models.alert_correction import AlertExperienceRule

        rule = db.query(AlertExperienceRule).filter(AlertExperienceRule.id == session.rule_id).first()
    detail = {
        "session_id": session.id,
        "round": turn.round,
        "turn_status": turn.status,
        "expert_input": turn.expert_input,
        "model_name": turn.model_name,
        "duration_ms": turn.duration_ms,
        "clarify_questions": [item.get("question") for item in output.get("questions") or []],
        "error_msg": turn.error_msg,
        "rule": None,
    }
    if rule is not None:
        data = session_to_dict(session, [], rule)["rule"]
        detail["rule"] = {key: data.get(key) for key in (
            "id", "name", "verdict", "risk_level", "statement", "disposal", "library", "library_label",
            "library_reason", "storage",
        )}
    audit_db = SessionLocal()
    try:
        log_audit(
            audit_db, username=session.created_by or "", action="alert_correction.turn_done",
            resource_type="alert_correction", resource_id=str(session.alert_id), detail=detail, ip_address="",
        )
    except Exception:  # noqa: BLE001
        logger.warning("人工纠正轮次审计日志写入失败: session=%s", session.id, exc_info=True)
    finally:
        close_db_session(audit_db)


def _fail(db, session_id: int, round_no: int, message: str) -> None:
    session = db.query(AlertCorrectionSession).filter(AlertCorrectionSession.id == session_id).first()
    turn = (
        db.query(AlertCorrectionTurn).filter(
            AlertCorrectionTurn.session_id == session_id, AlertCorrectionTurn.round == round_no,
            AlertCorrectionTurn.status == "processing",
        ).order_by(AlertCorrectionTurn.id.desc()).first()
    )
    if session is not None and turn is not None:
        fail_turn(db, session, turn, message)


@celery_app.task(bind=True, name="process_alert_correction_turn")
def process_alert_correction_turn(self, session_id: int, alert_id: int, round_no: int) -> dict:
    """执行一轮人工纠正交互：输出澄清问题，或生成经验规则并自动分类入库。"""
    db = SessionLocal()
    status = ""
    try:
        session = asyncio.run(run_turn(db, session_id, alert_id, round_no=round_no))
        status = session.status
        turn = (
            db.query(AlertCorrectionTurn).filter(
                AlertCorrectionTurn.session_id == session_id, AlertCorrectionTurn.round == round_no,
            ).order_by(AlertCorrectionTurn.id.desc()).first()
        )
        if turn is not None and turn.status != "processing":
            _audit_turn(db, session, turn)
    except SoftTimeLimitExceeded:
        _fail(db, session_id, round_no, "安全GPT处理超时，请重试")
        status = "timeout"
    except CorrectionError:
        # 调用失败已在 run_turn 中留档（专家输入与错误信息），等待专家重试
        status = "error"
    except Exception:  # noqa: BLE001
        logger.exception("人工纠正交互失败: session=%s, round=%s", session_id, round_no)
        _fail(db, session_id, round_no, "人工纠正处理失败，请稍后重试")
        status = "error"
    finally:
        close_db_session(db)
    return {"session_id": session_id, "round": round_no, "status": status}
