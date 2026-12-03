"""L4 LookupList API：名单 CRUD、启停与审计。"""
import ipaddress
import json
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.audit import get_client_ip, log_audit
from app.core.lookup_list import invalidate_lookup_cache
from app.core.lookup_list_versions import ensure_baseline, rollback as rollback_version, snapshot
from app.core.timezone import beijing_now
from app.database import get_db
from app.dependencies import get_current_user, require_permission
from app.models.lookup_list import LookupList, LookupListVersion
from app.models.user import User

router = APIRouter(
    prefix="/lookup-lists",
    tags=["lookup-lists"],
    dependencies=[Depends(get_current_user)],
)

LIST_TYPES = ("ip", "domain", "string")
MAX_VALUES = 20000


class LookupListBody(BaseModel):
    name: str = Field(..., min_length=1, max_length=128)
    list_type: str = Field("ip", description="ip / domain / string")
    description: str = Field("", max_length=500)
    values: list[str] = Field(default_factory=list)
    enabled: int = Field(1, ge=0, le=1)
    source: str = Field("manual", max_length=32)


class RollbackBody(BaseModel):
    version_no: int = Field(..., ge=1)
    remark: str = Field("", max_length=500)


def _normalize_values(values: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in values:
        value = str(raw or "").strip()
        if not value or value in seen:
            continue
        seen.add(value)
        out.append(value)
    if len(out) > MAX_VALUES:
        raise HTTPException(status_code=422, detail=f"名单值超过上限 {MAX_VALUES} 条")
    return out


def _serialize(row: LookupList, *, detail: bool = False) -> dict:
    try:
        values = json.loads(row.values or "[]")
    except (TypeError, ValueError):
        values = []
    if not isinstance(values, list):
        values = []
    data = {
        "id": row.id,
        "name": row.name,
        "list_type": row.list_type,
        "description": row.description,
        "value_count": len(values),
        "version": row.version,
        "source": row.source,
        "enabled": row.enabled,
        "updated_by": row.updated_by,
        "created_at": row.created_at.strftime("%Y-%m-%d %H:%M:%S") if row.created_at else None,
        "updated_at": row.updated_at.strftime("%Y-%m-%d %H:%M:%S") if row.updated_at else None,
    }
    if detail:
        data["values"] = values
        if row.list_type == "ip":
            invalid = []
            for v in values:
                try:
                    ipaddress.ip_network(v, strict=False)
                except ValueError:
                    invalid.append(v)
            data["invalid_values"] = invalid[:50]
    return data


def _get_or_404(db: Session, list_id: int) -> LookupList:
    row = db.query(LookupList).filter(LookupList.id == list_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="名单不存在")
    return row


def _serialize_version(row: LookupListVersion, *, detail: bool = False) -> dict:
    data = {
        "id": row.id,
        "list_id": row.list_id,
        "version_no": row.version_no,
        "name": row.name,
        "list_type": row.list_type,
        "description": row.description,
        "value_count": row.value_count,
        "remark": row.remark,
        "created_by": row.created_by,
        "created_at": row.created_at.strftime("%Y-%m-%d %H:%M:%S") if row.created_at else None,
    }
    if detail:
        try:
            values = json.loads(row.values or "[]")
        except (TypeError, ValueError):
            values = []
        data["values"] = values if isinstance(values, list) else []
    return data


@router.get("", dependencies=[Depends(require_permission("alert_rule", "view"))])
def list_lookup_lists(db: Session = Depends(get_db)) -> dict:
    rows = db.query(LookupList).order_by(LookupList.id.asc()).all()
    return {"items": [_serialize(r) for r in rows]}


@router.get("/{list_id}", dependencies=[Depends(require_permission("alert_rule", "view"))])
def get_lookup_list(list_id: int, db: Session = Depends(get_db)) -> dict:
    return _serialize(_get_or_404(db, list_id), detail=True)


@router.post("", status_code=201, dependencies=[Depends(require_permission("alert_rule", "edit"))])
def create_lookup_list(
    body: LookupListBody,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    name = body.name.strip()
    if body.list_type not in LIST_TYPES:
        raise HTTPException(status_code=422, detail=f"不支持的名单类型: {body.list_type}")
    if db.query(LookupList).filter(LookupList.name == name).first() is not None:
        raise HTTPException(status_code=409, detail=f"名单名称已存在: {name}")
    row = LookupList(
        name=name,
        list_type=body.list_type,
        description=body.description.strip(),
        values=json.dumps(_normalize_values(body.values), ensure_ascii=False),
        version=1,
        source=body.source or "manual",
        enabled=body.enabled,
        updated_by=getattr(user, "username", "") or "",
    )
    db.add(row)
    db.flush()
    snapshot(db, row, created_by=getattr(user, "username", "") or "", remark="创建")
    db.commit()
    db.refresh(row)
    invalidate_lookup_cache(name)
    log_audit(
        db, user_id=getattr(user, "id", None), username=getattr(user, "username", ""),
        action="create", resource_type="lookup_list", resource_id=str(row.id),
        detail={"name": name, "type": body.list_type, "count": len(json.loads(row.values))},
        ip_address=get_client_ip(request),
    )
    return _serialize(row, detail=True)


@router.put("/{list_id}", dependencies=[Depends(require_permission("alert_rule", "edit"))])
def update_lookup_list(
    list_id: int,
    body: LookupListBody,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    row = _get_or_404(db, list_id)
    ensure_baseline(db, row, created_by=getattr(user, "username", "") or "")
    name = body.name.strip()
    if body.list_type not in LIST_TYPES:
        raise HTTPException(status_code=422, detail=f"不支持的名单类型: {body.list_type}")
    conflict = (
        db.query(LookupList.id)
        .filter(LookupList.name == name, LookupList.id != list_id)
        .first()
    )
    if conflict is not None:
        raise HTTPException(status_code=409, detail=f"名单名称已存在: {name}")
    old_name = row.name
    row.name = name
    row.list_type = body.list_type
    row.description = body.description.strip()
    row.values = json.dumps(_normalize_values(body.values), ensure_ascii=False)
    row.version = int(row.version or 1) + 1
    row.enabled = body.enabled
    row.updated_by = getattr(user, "username", "") or ""
    row.updated_at = beijing_now()
    db.flush()
    snapshot(db, row, created_by=getattr(user, "username", "") or "", remark="更新")
    db.commit()
    db.refresh(row)
    invalidate_lookup_cache(old_name)
    if name != old_name:
        invalidate_lookup_cache(name)
    log_audit(
        db, user_id=getattr(user, "id", None), username=getattr(user, "username", ""),
        action="update", resource_type="lookup_list", resource_id=str(row.id),
        detail={"name": name, "version": row.version, "count": len(json.loads(row.values))},
        ip_address=get_client_ip(request),
    )
    return _serialize(row, detail=True)


@router.patch("/{list_id}/status", dependencies=[Depends(require_permission("alert_rule", "edit"))])
def toggle_lookup_list(
    list_id: int,
    request: Request,
    enabled: int = Query(..., ge=0, le=1),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    row = _get_or_404(db, list_id)
    row.enabled = enabled
    row.updated_at = beijing_now()
    db.commit()
    db.refresh(row)
    invalidate_lookup_cache(row.name)
    log_audit(
        db, user_id=getattr(user, "id", None), username=getattr(user, "username", ""),
        action="toggle", resource_type="lookup_list", resource_id=str(row.id),
        detail={"name": row.name, "enabled": int(row.enabled or 0)},
        ip_address=get_client_ip(request),
    )
    return _serialize(row)


@router.get(
    "/{list_id}/versions",
    dependencies=[Depends(require_permission("alert_rule", "view"))],
)
def list_lookup_list_versions(list_id: int, db: Session = Depends(get_db)) -> dict:
    _get_or_404(db, list_id)
    rows = (
        db.query(LookupListVersion)
        .filter(LookupListVersion.list_id == list_id)
        .order_by(LookupListVersion.version_no.desc())
        .all()
    )
    return {"items": [_serialize_version(r) for r in rows]}


@router.get(
    "/{list_id}/versions/{version_no}",
    dependencies=[Depends(require_permission("alert_rule", "view"))],
)
def get_lookup_list_version(
    list_id: int,
    version_no: int,
    db: Session = Depends(get_db),
) -> dict:
    _get_or_404(db, list_id)
    row = (
        db.query(LookupListVersion)
        .filter(
            LookupListVersion.list_id == list_id,
            LookupListVersion.version_no == version_no,
        )
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="版本不存在")
    return _serialize_version(row, detail=True)


@router.post(
    "/{list_id}/rollback",
    dependencies=[Depends(require_permission("alert_rule", "edit"))],
)
def rollback_lookup_list(
    list_id: int,
    body: RollbackBody,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    row = _get_or_404(db, list_id)
    old_version = int(row.version or 1)
    target = rollback_version(
        db,
        row,
        body.version_no,
        created_by=getattr(user, "username", "") or "",
        remark=body.remark,
    )
    if target is None:
        db.rollback()
        raise HTTPException(status_code=404, detail="目标版本不存在")
    db.commit()
    db.refresh(row)
    invalidate_lookup_cache(row.name)
    log_audit(
        db, user_id=getattr(user, "id", None), username=getattr(user, "username", ""),
        action="rollback", resource_type="lookup_list", resource_id=str(row.id),
        detail={
            "name": row.name,
            "from_version": old_version,
            "to_version": body.version_no,
            "new_version": row.version,
            "remark": body.remark or "",
        },
        ip_address=get_client_ip(request),
    )
    return {
        "list": _serialize(row, detail=True),
        "rolled_back_to": body.version_no,
        "new_version": row.version,
    }


@router.delete("/{list_id}", status_code=204, dependencies=[Depends(require_permission("alert_rule", "edit"))])
def delete_lookup_list(
    list_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> None:
    row = _get_or_404(db, list_id)
    name = row.name
    version = int(row.version or 1)
    db.delete(row)
    db.commit()
    invalidate_lookup_cache(name)
    log_audit(
        db, user_id=getattr(user, "id", None), username=getattr(user, "username", ""),
        action="delete", resource_type="lookup_list", resource_id=str(list_id),
        detail={"name": name, "version": version},
        ip_address=get_client_ip(request),
    )
