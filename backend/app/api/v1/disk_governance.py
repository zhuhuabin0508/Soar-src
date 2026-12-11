"""磁盘管控 API。

系统设置-磁盘管控：按模块配置日志/数据的自动清理规则（保留天数、最大容量、磁盘阈值），
配置保存后立即生效，无需重启服务。

- GET  /system/disk-governance          面板数据（全局配置、磁盘占用、各模块占用与运行态）
- PUT  /system/disk-governance          保存配置并立即触发一轮清理
- POST /system/disk-governance/cleanup  手动立即清理（可指定模块）
- POST /system/disk-governance/preview  预估某模块按保留天数会清理的数据量
- GET  /system/disk-governance/logs     磁盘管控操作日志

权限：查看需 system_config.view，修改/清理需 system_config.edit。
"""
import logging

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.audit import get_client_ip
from app.core import disk_governance as gov
from app.database import get_db
from app.dependencies import require_permission
from app.models.audit_log import AuditLog
from app.models.user import User
from app.tasks.disk_governance_tasks import disk_governance_check

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/system/disk-governance",
    tags=["disk-governance"],
    dependencies=[Depends(require_permission("system_config", "view"))],
)


def _dispatch(trigger: str, module: str | None, operator: str) -> dict:
    """清理在 Celery Worker 中执行，接口立即返回；前端稍后刷新面板查看结果。"""
    disk_governance_check.apply_async(
        kwargs={"trigger": trigger, "module": module, "operator": operator})
    return {"ok": True, "message": "已提交后台执行，稍后刷新查看清理结果"}


@router.get("")
def get_status(db: Session = Depends(get_db)) -> dict:
    """磁盘管控面板数据。"""
    return gov.build_status(db)


class DiskGovernanceUpdate(BaseModel):
    """配置保存请求：全局配置与各模块规则均为可选，仅更新传入的字段。"""

    global_config: dict | None = Field(None, description="全局配置：enabled / disk_threshold_pct / target_pct")
    modules: dict | None = Field(None, description="按模块键索引的规则：enabled / retention_days 等")


@router.put("")
def update_config(
    payload: DiskGovernanceUpdate,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("system_config", "edit")),
) -> dict:
    """保存磁盘管控配置并立即生效（保存后马上按新规则执行一轮清理）。"""
    try:
        changes = gov.update_config(db, payload.global_config, payload.modules)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    if changes:
        gov.write_audit(db, user.username, "update", None, {"operator_id": user.id, "changes": changes},
                        ip_address=get_client_ip(request) if request else None)
        logger.info("磁盘管控配置已更新: %s", list(changes))
    _dispatch("config_change", None, user.username)
    return {"ok": True, "changes": changes, "status": gov.build_status(db)}


class ManualCleanupRequest(BaseModel):
    module: str | None = Field(None, description="仅清理该模块；为空时按全部已启用规则清理")


@router.post("/cleanup", dependencies=[Depends(require_permission("system_config", "edit"))])
def manual_cleanup(
    payload: ManualCleanupRequest,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("system_config", "edit")),
) -> dict:
    """手动立即清理：按当前已配置的规则执行（指定模块时不受启用开关限制）。"""
    module = payload.module
    if module is not None and module not in gov.MODULES:
        raise HTTPException(status_code=422, detail="未知的管控模块")
    gov.write_audit(db, user.username, "execute", module, {"module": gov.MODULES[module].name if module else "全部模块",
                                                            "operator_id": user.id},
                    ip_address=get_client_ip(request) if request else None)
    return _dispatch("manual", module, user.username)


class PreviewRequest(BaseModel):
    module: str = Field(..., description="模块键")


@router.post("/preview")
def preview(payload: PreviewRequest, db: Session = Depends(get_db)) -> dict:
    """预估某模块按当前保留天数会清理的数据量（不执行删除）。"""
    if payload.module not in gov.MODULES:
        raise HTTPException(status_code=422, detail="未知的管控模块")
    return gov.preview_module(db, payload.module)


@router.get("/logs")
def list_logs(
    limit: int = Query(20, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
) -> dict:
    """磁盘管控操作日志（配置修改、手动触发、自动清理结果）。"""
    q = db.query(AuditLog).filter(AuditLog.resource_type == gov.AUDIT_RESOURCE)
    return {
        "total": q.count(),
        "logs": [
            {
                "id": row.id,
                "username": row.username,
                "action": row.action,
                "module": row.resource_id,
                "detail": row.detail,
                "ip_address": row.ip_address,
                "result": row.result,
                "created_at": row.created_at.isoformat() if row.created_at else None,
            }
            for row in q.order_by(AuditLog.created_at.desc()).offset(offset).limit(limit).all()
        ],
    }
