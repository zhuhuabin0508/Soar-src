# -*- coding: utf-8 -*-
"""告警运营规则 API（威胁分析 - 运营规则）。

- 两个页签共用一套 CRUD：kind=gpt_tune（GPT研判结论微调）/ whitelist（告警白名单）；
- 条件字段限定为标准告警模型列；生效主机自定义时必须为合法 IP/CIDR；
- 保存后重算该规则近 30/90 天命中数；gpt_tune 勾选回溯时同步调整 24h 内历史告警结论；
- 权限模块 alert_ops_rule：查看=view，增删改/启停/重算=edit。
"""
import json
import logging
from datetime import timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func as sa_func
from sqlalchemy.orm import Session

from app.core import alert_ops_rules as ops
from app.core.timezone import beijing_now
from app.database import get_db
from app.dependencies import get_current_user, require_permission
from app.models.alert_event import AlertEvent
from app.models.alert_ops_rule import AlertOpsRule

router = APIRouter(
    prefix="/alert-ops-rules",
    tags=["alert-ops-rules"],
    dependencies=[Depends(get_current_user)],
)

logger = logging.getLogger(__name__)

ALERT_EVENT_FIELDS = set(AlertEvent.__table__.columns.keys())


class RuleBody(BaseModel):
    kind: str = Field(..., description="gpt_tune / whitelist")
    name: str = Field(..., min_length=1, max_length=255)
    enabled: bool = True
    priority: int = 100
    conditions: dict = Field(default_factory=dict)
    scope: str = "all"
    host_ips: list[str] = Field(default_factory=list)
    verdict: str = ""
    retune_history: bool = False
    duration_days: int = 0
    trigger_types: list[str] = Field(default_factory=list)
    remark: str = Field(default="", max_length=1000)


def _username(current_user) -> str:
    return getattr(current_user, "username", None) or str(current_user or "")


def _log_audit(request: Request, action: str, detail: str, current_user) -> None:
    try:
        from app.database import SessionLocal
        from app.models.audit_log import AuditLog

        db = SessionLocal()
        try:
            db.add(AuditLog(
                action=action, resource_type="alert_ops_rule", detail=detail,
                ip_address=request.client.host if request.client else "",
                username=_username(current_user),
            ))
            db.commit()
        finally:
            db.close()
    except Exception:  # noqa: BLE001
        pass


def _validate(payload: RuleBody, exclude_id: Optional[int] = None, db: Session = None) -> dict:
    if payload.kind not in ops.KINDS:
        raise HTTPException(422, detail="规则类型仅支持 GPT研判结论微调 / 告警白名单")
    name = payload.name.strip()
    if not name:
        raise HTTPException(422, detail="请填写规则名称")
    dup = db.query(AlertOpsRule).filter(AlertOpsRule.kind == payload.kind, AlertOpsRule.name == name)
    if exclude_id:
        dup = dup.filter(AlertOpsRule.id != exclude_id)
    if dup.first() is not None:
        raise HTTPException(422, detail=f"规则名称「{name}」已存在")
    try:
        conditions = ops.normalize_conditions(payload.conditions, ALERT_EVENT_FIELDS)
        host_ips = ops.validate_host_ips(payload.host_ips)
    except ValueError as exc:
        raise HTTPException(422, detail=str(exc))
    if payload.scope not in ("all", "custom"):
        raise HTTPException(422, detail="生效主机仅支持 全部主机 / 自定义主机")
    if payload.scope == "custom" and not host_ips:
        raise HTTPException(422, detail="自定义生效主机至少填写一个 IP 或网段")
    fields = {
        "kind": payload.kind,
        "name": name,
        "enabled": 1 if payload.enabled else 0,
        "priority": payload.priority,
        "conditions": conditions,
        "scope": payload.scope,
        "host_ips": host_ips if payload.scope == "custom" else [],
        "trigger_types": [t for t in payload.trigger_types if t],
        "verdict": "",
        "retune_history": 0,
        "duration_days": 0,
        "remark": payload.remark.strip(),
    }
    if payload.kind == ops.KIND_GPT_TUNE:
        if payload.verdict not in ops.VERDICTS:
            raise HTTPException(422, detail="请选择GPT研判结论")
        fields["verdict"] = payload.verdict
        fields["retune_history"] = 1 if payload.retune_history else 0
        fields["expires_at"] = None
    else:
        if payload.duration_days not in (0, 7, 14):
            raise HTTPException(422, detail="加白时长仅支持 7天 / 14天 / 永久")
        fields["duration_days"] = payload.duration_days
        fields["expires_at"] = beijing_now() + timedelta(days=payload.duration_days) if payload.duration_days else None
    return fields


def _serialize(rule: AlertOpsRule) -> dict:
    return {
        "id": rule.id,
        "kind": rule.kind,
        "name": rule.name,
        "enabled": bool(rule.enabled),
        "priority": rule.priority,
        "conditions": ops._load_json(rule.conditions, {}),
        "scope": rule.scope or "all",
        "host_ips": ops._load_json(rule.host_ips, []),
        "verdict": rule.verdict or "",
        "retune_history": bool(rule.retune_history),
        "duration_days": rule.duration_days,
        "expires_at": rule.expires_at,
        "trigger_types": ops._load_json(rule.trigger_types, []),
        "remark": rule.remark or "",
        "hit_count_30d": rule.hit_count_30d,
        "hit_count_90d": rule.hit_count_90d,
        "expired": ops._is_expired(ops.rule_to_dict(rule)),
        "created_by": rule.created_by or "",
        "updated_by": rule.updated_by or "",
        "created_at": rule.created_at,
        "updated_at": rule.updated_at,
    }


@router.get("/trigger-types", dependencies=[Depends(require_permission("alert_ops_rule", "view"))])
def list_trigger_types(db: Session = Depends(get_db)) -> dict:
    """告警白名单「触发类型」可选项：标准告警模型中已出现的威胁分类。"""
    rows = (
        db.query(AlertEvent.threat_class, sa_func.count(AlertEvent.id))
        .filter(AlertEvent.threat_class.isnot(None), AlertEvent.threat_class != "")
        .group_by(AlertEvent.threat_class)
        .order_by(sa_func.count(AlertEvent.id).desc())
        .limit(50)
        .all()
    )
    return {"items": [{"value": c, "label": c, "count": n} for c, n in rows]}


@router.get("", dependencies=[Depends(require_permission("alert_ops_rule", "view"))])
def list_rules(
    kind: str = Query(..., description="gpt_tune / whitelist"),
    keyword: str = Query("", description="规则名称关键字"),
    owner: str = Query("", description="创建人/修改人"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    db: Session = Depends(get_db),
) -> dict:
    if kind not in ops.KINDS:
        raise HTTPException(422, detail="规则类型仅支持 GPT研判结论微调 / 告警白名单")
    q = db.query(AlertOpsRule).filter(AlertOpsRule.kind == kind)
    if keyword.strip():
        q = q.filter(AlertOpsRule.name.ilike(f"%{keyword.strip()}%"))
    if owner.strip():
        like = f"%{owner.strip()}%"
        q = q.filter((AlertOpsRule.created_by.ilike(like)) | (AlertOpsRule.updated_by.ilike(like)))
    total = q.count()
    rows = (
        q.order_by(AlertOpsRule.priority.asc(), AlertOpsRule.id.asc())
        .offset((page - 1) * page_size).limit(page_size).all()
    )
    return {"items": [_serialize(r) for r in rows], "total": total, "page": page, "page_size": page_size}


@router.post("", dependencies=[Depends(require_permission("alert_ops_rule", "edit"))])
def create_rule(payload: RuleBody, request: Request, db: Session = Depends(get_db), current_user=Depends(get_current_user)) -> dict:
    fields = _validate(payload, db=db)
    user = _username(current_user)
    rule = AlertOpsRule(**{k: _to_stored(k, v) for k, v in fields.items()}, created_by=user, updated_by=user)
    db.add(rule)
    db.commit()
    db.refresh(rule)
    _after_save(db, rule)
    db.refresh(rule)
    _log_audit(request, "alert_ops_rules.create", f"新建运营规则「{rule.name}」（#{rule.id}，{rule.kind}）", current_user)
    return _serialize(rule)


def _to_stored(key: str, value):
    if key in ("conditions", "host_ips", "trigger_types"):
        return json.dumps(value, ensure_ascii=False)
    return value


@router.put("/{rule_id}", dependencies=[Depends(require_permission("alert_ops_rule", "edit"))])
def update_rule(rule_id: int, payload: RuleBody, request: Request, db: Session = Depends(get_db), current_user=Depends(get_current_user)) -> dict:
    rule = db.query(AlertOpsRule).filter(AlertOpsRule.id == rule_id).first()
    if rule is None:
        raise HTTPException(404, detail="运营规则不存在")
    fields = _validate(payload, exclude_id=rule.id, db=db)
    for key, value in fields.items():
        setattr(rule, key, _to_stored(key, value))
    rule.updated_by = _username(current_user)
    db.commit()
    db.refresh(rule)
    _after_save(db, rule)
    db.refresh(rule)
    _log_audit(request, "alert_ops_rules.update", f"更新运营规则「{rule.name}」（#{rule.id}，{rule.kind}）", current_user)
    return _serialize(rule)


def _after_save(db: Session, rule: AlertOpsRule) -> None:
    """保存后：重算命中数；微调规则勾选回溯时调整 24h 内历史告警结论。"""
    try:
        ops.recalc_hit_counts(db, [rule.id])
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.exception("运营规则命中数重算失败: rule=%s", rule.id)
    if rule.kind == ops.KIND_GPT_TUNE and rule.enabled and rule.retune_history:
        try:
            ops.apply_retune_history(db, ops.rule_to_dict(rule))
        except Exception:  # noqa: BLE001
            db.rollback()
            logger.exception("运营规则回溯历史告警失败: rule=%s", rule.id)


@router.post("/{rule_id}/toggle", dependencies=[Depends(require_permission("alert_ops_rule", "edit"))])
def toggle_rule(rule_id: int, db: Session = Depends(get_db)) -> dict:
    rule = db.query(AlertOpsRule).filter(AlertOpsRule.id == rule_id).first()
    if rule is None:
        raise HTTPException(404, detail="运营规则不存在")
    rule.enabled = 0 if rule.enabled else 1
    db.commit()
    db.refresh(rule)
    return _serialize(rule)


@router.post("/{rule_id}/recalc", dependencies=[Depends(require_permission("alert_ops_rule", "edit"))])
def recalc_rule(rule_id: int, db: Session = Depends(get_db)) -> dict:
    rule = db.query(AlertOpsRule).filter(AlertOpsRule.id == rule_id).first()
    if rule is None:
        raise HTTPException(404, detail="运营规则不存在")
    ops.recalc_hit_counts(db, [rule.id])
    db.refresh(rule)
    return _serialize(rule)


@router.delete("/{rule_id}", dependencies=[Depends(require_permission("alert_ops_rule", "edit"))])
def delete_rule(rule_id: int, request: Request, db: Session = Depends(get_db), current_user=Depends(get_current_user)) -> dict:
    rule = db.query(AlertOpsRule).filter(AlertOpsRule.id == rule_id).first()
    if rule is None:
        raise HTTPException(404, detail="运营规则不存在")
    db.delete(rule)
    db.commit()
    _log_audit(request, "alert_ops_rules.delete", f"删除运营规则「{rule.name}」（#{rule.id}，{rule.kind}）", current_user)
    return {"ok": True}
