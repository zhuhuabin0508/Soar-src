"""轻量 EventPolicy API（R2）。

策略在归一化后、落库前执行；动作：drop/suppress/tag/priority。
权限复用 alert_rule:view/edit，避免一期新增权限模块。
"""
import json
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.v1.alert_rules import _log_audit
from app.core.log_receiver_manager.pipeline.event_policy_stage import (
    invalidate_event_policies_cache,
)
from app.database import get_db
from app.dependencies import get_current_user, require_permission
from app.models.event_policy import EventPolicy, EventPolicyDecision

router = APIRouter(
    prefix="/event-policies",
    tags=["event-policies"],
    dependencies=[Depends(get_current_user)],
)

_ALLOWED_ACTIONS = {"drop", "suppress", "tag", "priority"}
_ALLOWED_SCOPES = {"global", "device_type", "source"}


class EventPolicyBody(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    description: str = Field("", max_length=512)
    enabled: int = 1
    priority: int = 100
    scope: str = "global"
    scope_value: str = Field("", max_length=128)
    conditions: Any = Field(default_factory=list)
    action: str = "tag"
    action_config: dict = Field(default_factory=dict)
    reason: str = Field("", max_length=512)


def _parse_json(raw, default):
    try:
        value = json.loads(raw) if raw else default
        return value
    except (ValueError, TypeError):
        return default


def _serialize(row: EventPolicy) -> dict:
    return {
        "id": row.id,
        "name": row.name,
        "description": row.description or "",
        "enabled": int(row.enabled or 0),
        "priority": int(row.priority if row.priority is not None else 100),
        "scope": row.scope or "global",
        "scope_value": row.scope_value or "",
        "conditions": _parse_json(row.conditions, []),
        "action": row.action or "tag",
        "action_config": _parse_json(row.action_config, {}),
        "reason": row.reason or "",
        "author": row.author or "",
        "version": int(row.version or 1),
        "created_at": row.created_at.strftime("%Y-%m-%d %H:%M:%S") if row.created_at else None,
        "updated_at": row.updated_at.strftime("%Y-%m-%d %H:%M:%S") if row.updated_at else None,
    }


def _validate(payload: EventPolicyBody) -> tuple[str, str]:
    action = payload.action.strip().lower()
    if action not in _ALLOWED_ACTIONS:
        raise HTTPException(422, detail=f"不支持的动作: {payload.action}")
    scope = payload.scope.strip().lower()
    if scope not in _ALLOWED_SCOPES:
        raise HTTPException(422, detail=f"不支持的作用域: {payload.scope}")
    if scope != "global" and not payload.scope_value.strip():
        raise HTTPException(422, detail="非全局作用域必须填写 scope_value")
    if not isinstance(payload.conditions, (list, dict)):
        raise HTTPException(422, detail="conditions 必须是数组或对象")
    if action == "priority":
        try:
            int(payload.action_config.get("risk_level"))
        except (TypeError, ValueError):
            raise HTTPException(422, detail="priority 动作需要 action_config.risk_level 整数")
    if action in ("drop", "suppress") and not payload.reason.strip():
        raise HTTPException(422, detail="丢弃/抑制策略必须填写 reason")
    return action, scope


@router.get("")
def list_policies(
    db: Session = Depends(get_db),
    current_user=Depends(require_permission("alert_rule", "view")),
):
    rows = db.query(EventPolicy).order_by(EventPolicy.priority.asc(), EventPolicy.id.asc()).all()
    return {"items": [_serialize(row) for row in rows], "total": len(rows)}


@router.get("/decisions")
def list_decisions(
    policy_id: Optional[int] = Query(None),
    limit: int = Query(100, ge=1, le=500),
    db: Session = Depends(get_db),
    current_user=Depends(require_permission("alert_rule", "view")),
):
    query = db.query(EventPolicyDecision)
    if policy_id is not None:
        query = query.filter(EventPolicyDecision.policy_id == policy_id)
    rows = query.order_by(EventPolicyDecision.id.desc()).limit(limit).all()
    return {
        "items": [
            {
                "id": row.id,
                "policy_id": row.policy_id,
                "policy_name": row.policy_name,
                "event_uuid": row.event_uuid,
                "xdr_alert_id": row.xdr_alert_id,
                "action": row.action,
                "reason": row.reason,
                "source": row.source,
                "created_at": row.created_at.strftime("%Y-%m-%d %H:%M:%S") if row.created_at else None,
            }
            for row in rows
        ]
    }


@router.post("", status_code=201)
def create_policy(
    payload: EventPolicyBody,
    request: Request,
    db: Session = Depends(get_db),
    current_user=Depends(require_permission("alert_rule", "edit")),
):
    action, scope = _validate(payload)
    if db.query(EventPolicy.id).filter(EventPolicy.name == payload.name.strip()).first():
        raise HTTPException(422, detail=f"策略名称「{payload.name}」已存在")
    row = EventPolicy(
        name=payload.name.strip(),
        description=payload.description.strip(),
        enabled=1 if payload.enabled else 0,
        priority=payload.priority,
        scope=scope,
        scope_value=payload.scope_value.strip(),
        conditions=json.dumps(payload.conditions, ensure_ascii=False),
        action=action,
        action_config=json.dumps(payload.action_config, ensure_ascii=False),
        reason=payload.reason.strip(),
        author=current_user.username,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    invalidate_event_policies_cache()
    _log_audit(request, "event_policy.create", f"新建事件策略「{row.name}」", current_user)
    return _serialize(row)


@router.put("/{policy_id}")
def update_policy(
    policy_id: int,
    payload: EventPolicyBody,
    request: Request,
    db: Session = Depends(get_db),
    current_user=Depends(require_permission("alert_rule", "edit")),
):
    row = db.query(EventPolicy).filter(EventPolicy.id == policy_id).first()
    if row is None:
        raise HTTPException(404, detail="策略不存在")
    action, scope = _validate(payload)
    dup = (
        db.query(EventPolicy.id)
        .filter(EventPolicy.name == payload.name.strip(), EventPolicy.id != policy_id)
        .first()
    )
    if dup:
        raise HTTPException(422, detail=f"策略名称「{payload.name}」已存在")
    row.name = payload.name.strip()
    row.description = payload.description.strip()
    row.enabled = 1 if payload.enabled else 0
    row.priority = payload.priority
    row.scope = scope
    row.scope_value = payload.scope_value.strip()
    row.conditions = json.dumps(payload.conditions, ensure_ascii=False)
    row.action = action
    row.action_config = json.dumps(payload.action_config, ensure_ascii=False)
    row.reason = payload.reason.strip()
    row.author = current_user.username
    row.version = int(row.version or 1) + 1
    db.commit()
    db.refresh(row)
    invalidate_event_policies_cache()
    _log_audit(request, "event_policy.update", f"更新事件策略「{row.name}」", current_user)
    return _serialize(row)


@router.patch("/{policy_id}/toggle")
def toggle_policy(
    policy_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user=Depends(require_permission("alert_rule", "edit")),
):
    row = db.query(EventPolicy).filter(EventPolicy.id == policy_id).first()
    if row is None:
        raise HTTPException(404, detail="策略不存在")
    row.enabled = 0 if int(row.enabled or 0) else 1
    row.author = current_user.username
    db.commit()
    invalidate_event_policies_cache()
    _log_audit(
        request,
        "event_policy.toggle",
        f"{'启用' if row.enabled else '停用'}事件策略「{row.name}」",
        current_user,
    )
    return {"id": row.id, "enabled": int(row.enabled or 0)}


@router.delete("/{policy_id}", status_code=204)
def delete_policy(
    policy_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user=Depends(require_permission("alert_rule", "edit")),
):
    row = db.query(EventPolicy).filter(EventPolicy.id == policy_id).first()
    if row is None:
        raise HTTPException(404, detail="策略不存在")
    name = row.name
    db.delete(row)
    db.commit()
    invalidate_event_policies_cache()
    _log_audit(request, "event_policy.delete", f"删除事件策略「{name}」", current_user)
