# -*- coding: utf-8 -*-
"""安全GPT分析结果人工纠正 API。

- ``GET  /alerts/{alert_id}/corrections``：告警的人工纠正记录（纠正输入、澄清交互、生成的规则）；
- ``POST /alerts/{alert_id}/corrections``：提交结构化纠正并投递首轮交互，返回处理中的会话；
- ``POST /alerts/{alert_id}/corrections/{session_id}/answers``：回答澄清问题并投递下一轮交互；
- ``POST /alerts/{alert_id}/corrections/{session_id}/cancel``：取消等待补充的纠正；
- ``GET  /alert-experience-rules``：经验规则列表与调用效果统计；
- ``POST /alert-experience-rules/{rule_id}/toggle``：启用 / 停用经验规则。

每轮交互（提交纠正 / 回答澄清）由后台任务 ``process_alert_correction_turn`` 调用模型，
会话状态 processing → clarifying（待专家补充）/ completed（已生成规则）/ failed；
前端轮询 ``GET /alerts/{alert_id}/corrections`` 获取结果。
纠正流程每个关键节点均写入审计日志（audit_logs），交互明细保存在纠正会话与轮次表中。
"""
import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core import alert_correction as correction
from app.core.audit import get_client_ip, log_audit
from app.core.timezone import beijing_now
from app.database import get_db
from app.dependencies import get_current_user, require_permission
from app.models.alert_agent_analysis import AlertAgentAnalysis
from app.models.alert_correction import (
    ACTIVE_SESSION_STATUSES,
    AlertCorrectionSession,
    AlertCorrectionTurn,
    AlertExperienceRule,
    AlertExperienceRuleHit,
    LIBRARY_LABELS,
    LIBRARY_OPS_RULE,
    LIBRARY_KNOWLEDGE,
)
from app.models.alert_event import AlertEvent

logger = logging.getLogger(__name__)

router = APIRouter(tags=["alert-corrections"], dependencies=[Depends(get_current_user)])

AUDIT_RESOURCE = "alert_correction"


class CorrectionBody(BaseModel):
    error_description: str = Field(..., max_length=4000, description="纠正说明")
    correct_verdict: str = Field(..., max_length=128, description="正确判定结论")
    risk_level: str = Field("", max_length=16)
    disposal: str = Field("", max_length=4000, description="处置参考")
    error_fields: list[str] = Field(default_factory=list, description="被纠正的维度")


class AnswerItem(BaseModel):
    question: str = Field(..., max_length=1000)
    answer: str = Field("", max_length=2000)


class AnswerBody(BaseModel):
    answers: list[AnswerItem] = Field(default_factory=list)
    # 上一轮模型调用失败后重试：不携带新的回答，按原有内容重新交互
    retry: bool = False


def _username(current_user) -> str:
    return getattr(current_user, "username", None) or str(current_user or "")


def _get_alert(db: Session, alert_id: int) -> AlertEvent:
    alert = db.query(AlertEvent).filter(AlertEvent.id == alert_id).first()
    if alert is None:
        raise HTTPException(status_code=404, detail="告警不存在或已被删除")
    return alert


def _audit(request: Request, current_user, alert_id: int, action: str, detail: dict) -> None:
    """纠正流程节点审计：独立会话写入，不提交业务会话。"""
    from app.database import SessionLocal

    db = SessionLocal()
    try:
        log_audit(
            db, username=_username(current_user), action=action, resource_type=AUDIT_RESOURCE,
            resource_id=str(alert_id), detail=detail, ip_address=get_client_ip(request),
        )
    finally:
        db.close()


def _session_json(db: Session, alert_id: int, session_id: int) -> dict:
    for item in correction.list_sessions(db, alert_id):
        if item["id"] == session_id:
            return item
    raise HTTPException(status_code=404, detail="纠正记录不存在")


def _enqueue_turn(
    request: Request, db: Session, current_user, alert_id: int, session_id: int, expert_input: Any, action: str,
) -> dict:
    """登记一轮交互并投递后台任务；投递失败时回滚，会话保持提交前的状态。"""
    from app.tasks.alert_correction_tasks import process_alert_correction_turn

    turn = correction.start_turn(db, session_id, alert_id, expert_input)
    try:
        process_alert_correction_turn.delay(session_id, alert_id, turn.round)
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        logger.exception("人工纠正任务投递失败: alert=%s, session=%s", alert_id, session_id)
        raise HTTPException(status_code=503, detail="纠正任务投递失败，请稍后重试") from exc
    db.commit()
    _audit(request, current_user, alert_id, action, {
        "session_id": session_id, "round": turn.round, "expert_input": expert_input,
    })
    return _session_json(db, alert_id, session_id)


@router.get(
    "/alerts/{alert_id}/corrections",
    dependencies=[Depends(require_permission("alert", "view"))],
)
def list_alert_corrections(alert_id: int, db: Session = Depends(get_db)) -> dict:
    """告警的人工纠正记录（含澄清交互过程与生成的经验规则）。"""
    _get_alert(db, alert_id)
    return {"items": correction.list_sessions(db, alert_id)}


@router.post(
    "/alerts/{alert_id}/corrections",
    dependencies=[Depends(require_permission("alert", "handle"))],
)
def create_alert_correction(
    alert_id: int, payload: CorrectionBody, request: Request,
    db: Session = Depends(get_db), current_user=Depends(get_current_user),
) -> dict:
    """提交人工纠正：创建纠正会话并投递首轮交互（后台生成澄清问题或经验规则）。"""
    alert = _get_alert(db, alert_id)
    body = payload.model_dump()
    body["error_description"] = (body["error_description"] or "").strip()
    body["correct_verdict"] = (body["correct_verdict"] or "").strip()
    body["disposal"] = (body["disposal"] or "").strip()
    body["risk_level"] = (body["risk_level"] or "").strip()
    body["error_fields"] = [item for item in body["error_fields"] if item]
    if not body["error_description"]:
        raise HTTPException(status_code=422, detail="请填写纠正说明")
    if not body["correct_verdict"]:
        raise HTTPException(status_code=422, detail="请填写正确判定结论")
    if body["risk_level"] and body["risk_level"] not in correction.RISK_LEVELS:
        raise HTTPException(status_code=422, detail="风险等级仅支持 严重 / 高危 / 中危 / 低危 / 信息")
    active = (
        db.query(AlertCorrectionSession)
        .filter(AlertCorrectionSession.alert_id == alert_id,
                AlertCorrectionSession.status.in_(ACTIVE_SESSION_STATUSES))
        .first()
    )
    if active is not None:
        raise HTTPException(status_code=409, detail="该告警已有进行中的人工纠正，请先完成或取消")
    analysis = db.query(AlertAgentAnalysis).filter(AlertAgentAnalysis.alert_id == alert_id).first()
    if analysis is None or analysis.status != "success" or not isinstance(analysis.result, dict):
        raise HTTPException(status_code=409, detail="安全GPT尚未完成分析，暂无可纠正的分析结果")
    session = AlertCorrectionSession(
        alert_id=alert_id, correction=body, original_result=correction.result_snapshot(analysis.result),
        created_by=_username(current_user),
    )
    db.add(session)
    db.flush()
    _audit(request, current_user, alert_id, "alert_correction.create", {
        "session_id": session.id, "alert_name": getattr(alert, "alert_name", "") or "", "correction": body,
        "original_result": session.original_result,
    })
    # 首轮交互与纠正会话在同一事务内登记：投递失败时会话一并回滚
    return _enqueue_turn(request, db, current_user, alert_id, session.id, body, "alert_correction.create_turn")


@router.post(
    "/alerts/{alert_id}/corrections/{session_id}/answers",
    dependencies=[Depends(require_permission("alert", "handle"))],
)
def answer_alert_correction(
    alert_id: int, session_id: int, payload: AnswerBody, request: Request,
    db: Session = Depends(get_db), current_user=Depends(get_current_user),
) -> dict:
    """回答安全GPT的澄清问题，继续下一轮交互。"""
    _get_alert(db, alert_id)
    session = db.query(AlertCorrectionSession).filter(
        AlertCorrectionSession.id == session_id, AlertCorrectionSession.alert_id == alert_id,
    ).first()
    if session is None:
        raise HTTPException(status_code=404, detail="纠正记录不存在")
    if session.status != "clarifying":
        if session.status == "processing":
            raise HTTPException(status_code=409, detail="安全GPT正在处理上一轮内容，请稍后再补充")
        raise HTTPException(status_code=409, detail="该纠正已结束，不能继续补充")
    answers = [
        {"question": item.question.strip(), "answer": item.answer.strip()}
        for item in payload.answers if item.answer.strip()
    ]
    if not answers:
        # 不带回答时只允许在上一轮模型调用失败的情况下重试
        latest = (
            db.query(AlertCorrectionTurn).filter(AlertCorrectionTurn.session_id == session_id)
            .order_by(AlertCorrectionTurn.round.desc(), AlertCorrectionTurn.id.desc()).first()
        )
        if not (payload.retry and latest is not None and latest.status == "error"):
            raise HTTPException(status_code=422, detail="请至少回答一个澄清问题")
    return _enqueue_turn(
        request, db, current_user, alert_id, session_id, {"answers": answers, "retry": not answers}, "alert_correction.answer",
    )


@router.post(
    "/alerts/{alert_id}/corrections/{session_id}/cancel",
    dependencies=[Depends(require_permission("alert", "handle"))],
)
def cancel_alert_correction(
    alert_id: int, session_id: int, request: Request,
    db: Session = Depends(get_db), current_user=Depends(get_current_user),
) -> dict:
    """取消进行中的人工纠正（已提交的内容保留，可重新发起）。"""
    _get_alert(db, alert_id)
    session = db.query(AlertCorrectionSession).filter(
        AlertCorrectionSession.id == session_id, AlertCorrectionSession.alert_id == alert_id,
    ).first()
    if session is None:
        raise HTTPException(status_code=404, detail="纠正记录不存在")
    if session.status != "clarifying":
        if session.status == "processing":
            raise HTTPException(status_code=409, detail="安全GPT正在处理本轮内容，请稍后再取消")
        raise HTTPException(status_code=409, detail="该纠正已结束，无需取消")
    session.status = "cancelled"
    session.finished_at = beijing_now()
    db.commit()
    _audit(request, current_user, alert_id, "alert_correction.cancel", {"session_id": session_id})
    return _session_json(db, alert_id, session_id)


@router.get("/alert-experience-rules", dependencies=[Depends(require_permission("alert_ops_rule", "view"))])
def list_experience_rules(
    library: str = Query("", description="ops_rule / knowledge"),
    keyword: str = Query("", description="规则名称 / 结论 / 关键词"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    db: Session = Depends(get_db),
) -> dict:
    """经验规则列表（按存储位置分类）与调用效果统计。"""
    if library and library not in (LIBRARY_OPS_RULE, LIBRARY_KNOWLEDGE):
        raise HTTPException(status_code=422, detail="存储位置仅支持 运营规则库 / 知识库")
    query = db.query(AlertExperienceRule)
    if library:
        query = query.filter(AlertExperienceRule.library == library)
    if keyword.strip():
        like = f"%{keyword.strip()}%"
        from sqlalchemy import or_

        query = query.filter(or_(
            AlertExperienceRule.name.ilike(like), AlertExperienceRule.verdict.ilike(like),
            AlertExperienceRule.statement.ilike(like), AlertExperienceRule.alert_name.ilike(like),
        ))
    total = query.count()
    rows = query.order_by(AlertExperienceRule.id.desc()).offset((page - 1) * page_size).limit(page_size).all()
    return {
        "items": [correction.rule_to_dict(row) for row in rows],
        "total": total,
        "page": page,
        "page_size": page_size,
        "stats": correction.rule_stats(db),
    }


@router.get("/alert-experience-rules/{rule_id}/hits", dependencies=[Depends(require_permission("alert_ops_rule", "view"))])
def list_rule_hits(rule_id: int, limit: int = Query(50, ge=1, le=200), db: Session = Depends(get_db)) -> dict:
    """某条经验规则最近被哪些告警的分析调用（含 GPT 是否采纳）。"""
    if db.query(AlertExperienceRule.id).filter(AlertExperienceRule.id == rule_id).first() is None:
        raise HTTPException(status_code=404, detail="经验规则不存在")
    rows = (
        db.query(AlertExperienceRuleHit).filter(AlertExperienceRuleHit.rule_id == rule_id)
        .order_by(AlertExperienceRuleHit.id.desc()).limit(limit).all()
    )
    return {"items": [{
        "id": row.id, "alert_id": row.alert_id, "alert_name": row.alert_name, "run_id": row.run_id,
        "rule_verdict": row.rule_verdict, "gpt_verdict": row.gpt_verdict, "adopted": bool(row.adopted),
        "created_at": row.created_at,
    } for row in rows]}


@router.post("/alert-experience-rules/{rule_id}/toggle", dependencies=[Depends(require_permission("alert_ops_rule", "edit"))])
def toggle_experience_rule(rule_id: int, request: Request, db: Session = Depends(get_db),
                           current_user=Depends(get_current_user)) -> dict:
    """启用 / 停用经验规则：停用后不再注入后续告警分析，规则与调用记录均保留。"""
    rule = db.query(AlertExperienceRule).filter(AlertExperienceRule.id == rule_id).first()
    if rule is None:
        raise HTTPException(status_code=404, detail="经验规则不存在")
    rule.enabled = 0 if rule.enabled else 1
    db.commit()
    db.refresh(rule)
    _audit(request, current_user, rule.alert_id, "alert_experience_rule.toggle", {
        "rule_id": rule.id, "name": rule.name, "library": rule.library,
        "library_label": LIBRARY_LABELS.get(rule.library, rule.library), "enabled": bool(rule.enabled),
    })
    return correction.rule_to_dict(rule)
