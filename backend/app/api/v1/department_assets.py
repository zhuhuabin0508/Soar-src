"""部门资产台账 API（演示版字段）。

部门按自己的口径维护的资产台账，与 ``assets``（资产清单/资产发现）分表。
字段：系统名称、子系统名称、部署环境、资产名称、IP、资产一级/二级分类、
应用运维单位/部门、运维负责人、网络资产安全责任单位/部门、安全责任人、
所属云、网段、备注。后续按部门反馈调整字段。

数据权限与资产清单一致：列表/详情/改删/导出按 ``org_node_id`` 走组织范围，
范围外详情返回 404；写入默认落到调用人所属节点。
"""
import csv
import io

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.core.audit import get_client_ip, log_audit
from app.core.data_scope import (
    assert_in_scope,
    expand_descendants,
    resolve_org_scope,
    scope_filter,
)
from app.core.timezone import to_beijing_iso
from app.database import get_db
from app.dependencies import get_current_user, require_permission
from app.models.department_asset import DepartmentAsset
from app.models.org_node import OrgNode
from app.models.user import User

router = APIRouter(
    prefix="/department-assets",
    tags=["department-assets"],
    dependencies=[Depends(get_current_user)],
)

# 展示与导出列（顺序即前端表格与模板列顺序）
FIELD_LABELS: dict[str, str] = {
    "system_name": "系统名称",
    "subsystem_name": "子系统名称",
    "deploy_env": "部署环境",
    "asset_name": "资产名称",
    "ip": "IP",
    "category_l1": "资产一级分类",
    "category_l2": "资产二级分类",
    "app_ops_dept": "应用运维单位/部门",
    "app_ops_owner": "运维负责人",
    "network_security_dept": "网络资产安全责任单位/部门",
    "security_owner": "安全责任人",
    "cloud": "所属云",
    "network_segment": "网段",
    "remark": "备注",
}

# 导入表头别名（兼容去掉「/部门」等写法）
_HEADER_ALIASES: dict[str, str] = {
    **{label: key for key, label in FIELD_LABELS.items()},
    "应用运维单位": "app_ops_dept",
    "应用运维部门": "app_ops_dept",
    "网络资产安全责任单位": "network_security_dept",
    "网络资产安全责任部门": "network_security_dept",
    "组织节点": "org_node",
    "序号": "_skip",
}

_MAX_LENGTHS = {
    "system_name": 128,
    "subsystem_name": 128,
    "deploy_env": 32,
    "asset_name": 255,
    "ip": 2048,
    "category_l1": 64,
    "category_l2": 64,
    "app_ops_dept": 128,
    "app_ops_owner": 128,
    "network_security_dept": 128,
    "security_owner": 128,
    "cloud": 64,
    "network_segment": 255,
    "remark": 4000,
}

# 单次导入上限：避免超大文件/超长事务拖垮服务
_MAX_IMPORT_BYTES = 20 * 1024 * 1024
_MAX_IMPORT_ROWS = 5000


class DepartmentAssetIn(BaseModel):
    """新建/更新部门资产请求体。"""

    org_node_id: int | None = None
    system_name: str | None = Field(None, max_length=128)
    subsystem_name: str | None = Field(None, max_length=128)
    deploy_env: str | None = Field(None, max_length=32)
    asset_name: str | None = Field(None, max_length=255)
    ip: str | None = Field(None, max_length=2048)
    category_l1: str | None = Field(None, max_length=64)
    category_l2: str | None = Field(None, max_length=64)
    app_ops_dept: str | None = Field(None, max_length=128)
    app_ops_owner: str | None = Field(None, max_length=128)
    network_security_dept: str | None = Field(None, max_length=128)
    security_owner: str | None = Field(None, max_length=128)
    cloud: str | None = Field(None, max_length=64)
    network_segment: str | None = Field(None, max_length=255)
    remark: str | None = Field(None, max_length=4000)


def _clean(value: str | None) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _clean_payload(body: DepartmentAssetIn) -> dict:
    data = {}
    for key in FIELD_LABELS:
        data[key] = _clean(getattr(body, key, None))
    return data


def _active_node(db: Session, node_id: int) -> OrgNode:
    node = db.query(OrgNode).filter(OrgNode.id == node_id).first()
    if node is None:
        raise HTTPException(status_code=400, detail="组织节点不存在")
    if node.status != "active":
        raise HTTPException(status_code=400, detail="组织节点已停用")
    return node


def _resolve_org_node(db: Session, user: User, requested_node_id: int | None) -> int:
    """确定写入的组织节点：显式传节点需在范围内；否则落到调用人所属节点。"""
    scope = resolve_org_scope(db, user)
    if requested_node_id is not None:
        node = _active_node(db, int(requested_node_id))
        if not assert_in_scope(node.id, scope):
            raise HTTPException(status_code=403, detail="不能在权限范围外写入部门资产")
        return node.id

    if user.org_node_id is not None:
        return _active_node(db, int(user.org_node_id)).id

    if scope.all:
        root = (
            db.query(OrgNode)
            .filter(OrgNode.parent_id.is_(None), OrgNode.status == "active")
            .order_by(OrgNode.id)
            .first()
        )
        if root is not None:
            return root.id

    raise HTTPException(status_code=403, detail="当前账号没有所属组织节点，不能写入部门资产")


def _org_names(db: Session, records: list[DepartmentAsset]) -> dict[int, str]:
    node_ids = {int(r.org_node_id) for r in records if r.org_node_id is not None}
    if not node_ids:
        return {}
    rows = db.query(OrgNode.id, OrgNode.name).filter(OrgNode.id.in_(node_ids)).all()
    return {int(node_id): name for node_id, name in rows}


def _to_dict(record: DepartmentAsset, org_names: dict[int, str]) -> dict:
    data = {
        "id": record.id,
        "org_node_id": record.org_node_id,
        "org_name": org_names.get(int(record.org_node_id)) if record.org_node_id else None,
        "created_at": to_beijing_iso(record.created_at),
        "updated_at": to_beijing_iso(record.updated_at),
    }
    for key in FIELD_LABELS:
        data[key] = getattr(record, key, None)
    return data


def _get_in_scope(db: Session, user: User, asset_id: int) -> DepartmentAsset:
    record = db.query(DepartmentAsset).filter(DepartmentAsset.id == asset_id).first()
    if record is None:
        raise HTTPException(status_code=404, detail="部门资产不存在")
    if not assert_in_scope(record.org_node_id, resolve_org_scope(db, user)):
        # 范围外统一 404，避免暴露记录存在
        raise HTTPException(status_code=404, detail="部门资产不存在")
    return record


def _apply_filters(db: Session, query, keyword: str | None, org_node_id: int | None):
    if keyword:
        like = f"%{keyword.strip()}%"
        query = query.filter(
            or_(
                DepartmentAsset.system_name.ilike(like),
                DepartmentAsset.subsystem_name.ilike(like),
                DepartmentAsset.asset_name.ilike(like),
                DepartmentAsset.ip.ilike(like),
                DepartmentAsset.app_ops_owner.ilike(like),
                DepartmentAsset.security_owner.ilike(like),
                DepartmentAsset.app_ops_dept.ilike(like),
                DepartmentAsset.network_security_dept.ilike(like),
            )
        )
    if org_node_id is not None:
        # 选中父节点时同时匹配其全部下级（选中根节点即查看整棵树）
        node_ids = expand_descendants(db, [int(org_node_id)])
        query = query.filter(DepartmentAsset.org_node_id.in_(node_ids))
    return query


@router.get("")
def list_department_assets(
    keyword: str = Query("", description="关键字：系统/资产名称、IP、负责人、单位"),
    org_node_id: int | None = Query(None, description="按组织节点筛选"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    db: Session = Depends(get_db),
    current: User = Depends(require_permission("asset_department", "view")),
) -> dict:
    scope = resolve_org_scope(db, current)
    query = db.query(DepartmentAsset).filter(
        scope_filter(DepartmentAsset.org_node_id, scope)
    )
    query = _apply_filters(db, query, keyword, org_node_id)
    total = query.count()
    records = (
        query.order_by(DepartmentAsset.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    org_names = _org_names(db, records)
    return {
        "items": [_to_dict(record, org_names) for record in records],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


@router.get("/import-template")
def download_import_template(
    db: Session = Depends(get_db),
    current: User = Depends(require_permission("asset_department", "import")),
) -> StreamingResponse:
    """下载导入模板（CSV，表头为中文列名，组织节点可选）。"""
    output = io.StringIO()
    output.write("\ufeff")  # BOM for Excel
    writer = csv.writer(output)
    writer.writerow(["组织节点", "序号"] + list(FIELD_LABELS.values()))
    # 示例节点只用调用人数据范围内可见的活跃节点，避免泄露范围外组织名称
    visible_nodes = _visible_org_nodes(db, current)
    first_node = visible_nodes[0] if visible_nodes else None
    org_example = (first_node.code or first_node.name) if first_node else ""
    writer.writerow(
        [org_example, "1", "示例系统", "示例子系统", "生产", "示例资产", "192.0.2.10",
         "一级分类", "二级分类", "应用运维部门", "张三", "网络安全责任部门", "李四",
         "公有云", "192.0.2.0/24", "备注信息"]
    )
    writer.writerow([])
    writer.writerow(["# 说明：组织节点可填节点编码或名称；留空时落到当前账号所属节点。序号列导入时忽略。"])
    output.seek(0)
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=department_assets_template.csv"},
    )


def _visible_org_nodes(db: Session, current: User) -> list[OrgNode]:
    """当前操作人数据范围内的活跃节点（超管/全量为整棵树）。"""
    scope = resolve_org_scope(db, current)
    query = db.query(OrgNode).filter(OrgNode.status == "active")
    if not scope.all:
        if not scope.node_ids:
            return []
        query = query.filter(OrgNode.id.in_(scope.node_ids))
    return query.order_by(OrgNode.sort_order, OrgNode.id).all()


def _org_options_payload(nodes: list[OrgNode]) -> dict:
    return {
        "items": [
            {
                "id": node.id,
                "parent_id": node.parent_id,
                "name": node.name,
                "code": node.code,
            }
            for node in nodes
        ]
    }


@router.get("/org-options")
def department_asset_org_options(
    db: Session = Depends(get_db),
    current: User = Depends(require_permission("asset_department", "view")),
) -> dict:
    """部门资产页面使用的节点选项：只返回数据范围内可见的活跃节点。

    - 归宿多个节点（含授权节点）的用户：返回所有可见节点；
    - 只有本节点、没有「含下级」的用户：只返回本节点，不返回下级；
    - 超管/全量范围：整棵树。
    """
    return _org_options_payload(_visible_org_nodes(db, current))


@router.get("/import-options")
def department_asset_import_options(
    db: Session = Depends(get_db),
    current: User = Depends(require_permission("asset_department", "import")),
) -> dict:
    """导入目标节点选项：与页面节点选项同口径，只返回数据范围内活跃节点。"""
    return _org_options_payload(_visible_org_nodes(db, current))


def _decode_import_text(raw: bytes) -> str:
    for enc in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _parse_import_file(filename: str, raw: bytes) -> list[dict]:
    """解析 CSV/XLSX/XLS 为行字典列表（首行作表头）。"""
    name = (filename or "").lower()
    if name.endswith(".csv"):
        reader = csv.DictReader(io.StringIO(_decode_import_text(raw)))
        return [dict(row) for row in reader]
    if name.endswith(".xlsx"):
        from openpyxl import load_workbook

        wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
        try:
            ws = wb.active
            rows_iter = ws.iter_rows(values_only=True)
            try:
                headers = [str(h).strip() if h is not None else "" for h in next(rows_iter)]
            except StopIteration:
                return []
            result = []
            for row in rows_iter:
                result.append({
                    headers[i]: (row[i] if i < len(row) and row[i] is not None else "")
                    for i in range(len(headers)) if headers[i]
                })
            return result
        finally:
            wb.close()
    if name.endswith(".xls"):
        import xlrd

        book = xlrd.open_workbook(file_contents=raw)
        try:
            sheet = book.sheet_by_index(0)
            if sheet.nrows == 0:
                return []
            headers = [str(sheet.cell_value(0, c)).strip() for c in range(sheet.ncols)]
            result = []
            for r in range(1, sheet.nrows):
                result.append({
                    headers[c]: sheet.cell_value(r, c) if c < sheet.ncols else ""
                    for c in range(len(headers)) if headers[c]
                })
            return result
        finally:
            book.release_resources()
    raise ValueError(f"不支持的文件类型: {filename}（仅支持 .csv/.xlsx/.xls）")


def _match_org_node(db: Session, raw_value: str) -> OrgNode:
    value = (raw_value or "").strip()
    if not value:
        raise ValueError("组织节点为空")
    lowered = value.lower()
    node = (
        db.query(OrgNode)
        .filter(OrgNode.status == "active")
        .filter(
            or_(
                func.lower(OrgNode.code) == lowered,
                func.lower(OrgNode.name) == lowered,
            )
        )
        .first()
    )
    if node is None:
        raise ValueError(f"组织节点不存在或已停用: {value}")
    return node


@router.post("/import")
async def import_department_assets(
    request: Request,
    file: UploadFile = File(..., description="CSV/XLSX/XLS 文件"),
    org_node_id: int | None = Query(
        None,
        description="导入到的组织节点；留空时按行内「组织节点」列，再回退到调用人所属节点",
    ),
    db: Session = Depends(get_db),
    current: User = Depends(require_permission("asset_department", "import")),
) -> dict:
    """导入部门资产。

    表头使用中文列名；目标组织节点按优先级确定：
    行内「组织节点」列（编码或名称）> 导入时选择的 ``org_node_id`` >
    调用人所属节点。超管可在导入时指定任意部门，普通用户只能选自己的范围。
    单行失败不影响其他行，返回成功数与失败明细。
    """
    # 先按 UploadFile 已统计的大小拦截，避免把超大文件整体读入内存
    if getattr(file, "size", None) is not None and file.size > _MAX_IMPORT_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"文件超过 {_MAX_IMPORT_BYTES // (1024 * 1024)}MB 上限，请拆分后导入",
        )
    raw = await file.read()
    if len(raw) > _MAX_IMPORT_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"文件超过 {_MAX_IMPORT_BYTES // (1024 * 1024)}MB 上限，请拆分后导入",
        )
    try:
        rows = _parse_import_file(file.filename or "", raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if len(rows) > _MAX_IMPORT_ROWS:
        raise HTTPException(
            status_code=400,
            detail=f"单次最多导入 {_MAX_IMPORT_ROWS} 行（当前 {len(rows)} 行），请拆分后导入",
        )

    scope = resolve_org_scope(db, current)
    default_node_id: int | None
    if org_node_id is not None:
        node = _active_node(db, int(org_node_id))
        if not assert_in_scope(node.id, scope):
            raise HTTPException(status_code=403, detail="不能在权限范围外导入部门资产")
        default_node_id = node.id
    else:
        try:
            default_node_id = _resolve_org_node(db, current, None)
        except HTTPException:
            default_node_id = None

    success = 0
    errors: list[dict] = []
    created_ids: list[int] = []

    for index, row in enumerate(rows, start=2):
        mapped: dict[str, object] = {}
        org_raw = ""
        for header, value in row.items():
            key = _HEADER_ALIASES.get(str(header).strip())
            if not key:
                continue
            if key == "_skip":
                continue
            if key == "org_node":
                org_raw = "" if value is None else str(value).strip()
            else:
                mapped[key] = value

        values = {key: _clean(mapped.get(key)) for key in FIELD_LABELS}
        if not any(values.values()):
            continue  # 空行
        overlong = [
            f"{FIELD_LABELS[key]}超长（最多 {_MAX_LENGTHS[key]} 字符）"
            for key, value in values.items()
            if value is not None and key in _MAX_LENGTHS and len(value) > _MAX_LENGTHS[key]
        ]
        if overlong:
            errors.append({"row": index, "message": "；".join(overlong)})
            continue
        if not values.get("asset_name") and not values.get("ip"):
            errors.append({"row": index, "message": "资产名称和 IP 至少填写一项"})
            continue

        try:
            if org_raw:
                node = _match_org_node(db, org_raw)
                if not assert_in_scope(node.id, scope):
                    raise ValueError("组织节点不在权限范围内")
                node_id = node.id
            elif default_node_id is not None:
                node_id = default_node_id
            else:
                raise ValueError("未填组织节点且当前账号没有所属节点")
        except ValueError as exc:
            errors.append({"row": index, "message": str(exc)})
            continue

        record = DepartmentAsset(
            org_node_id=node_id,
            created_by=current.id,
            updated_by=current.id,
            **values,
        )
        db.add(record)
        db.flush()
        created_ids.append(record.id)
        success += 1

    db.commit()

    log_audit(
        db,
        user_id=current.id,
        username=current.username,
        action="import",
        resource_type="department_asset",
        detail={"success": success, "failed": len(errors), "filename": file.filename},
        ip_address=get_client_ip(request) if request else None,
    )
    db.commit()
    return {
        "success": success,
        "failed": len(errors),
        "errors": errors[:50],
        "created_ids": created_ids[:200],
    }


@router.get("/export")
def export_department_assets(
    request: Request,
    keyword: str = Query(""),
    org_node_id: int | None = Query(None),
    db: Session = Depends(get_db),
    current: User = Depends(require_permission("asset_department", "export")),
) -> StreamingResponse:
    """导出部门资产为 CSV（含组织节点列）。"""
    scope = resolve_org_scope(db, current)
    query = db.query(DepartmentAsset).filter(
        scope_filter(DepartmentAsset.org_node_id, scope)
    )
    query = _apply_filters(db, query, keyword, org_node_id)
    records = query.order_by(DepartmentAsset.id.desc()).all()
    org_names = _org_names(db, records)

    output = io.StringIO()
    output.write("\ufeff")
    writer = csv.writer(output)
    writer.writerow(["组织节点", "序号"] + list(FIELD_LABELS.values()))
    for index, record in enumerate(records, start=1):
        writer.writerow(
            [org_names.get(int(record.org_node_id), "") if record.org_node_id else "", index]
            + [getattr(record, key, None) or "" for key in FIELD_LABELS]
        )

    log_audit(
        db,
        user_id=current.id,
        username=current.username,
        action="export",
        resource_type="department_asset",
        detail={"count": len(records)},
        ip_address=get_client_ip(request) if request else None,
    )
    db.commit()

    output.seek(0)
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=department_assets.csv"},
    )


@router.get("/{asset_id}")
def get_department_asset(
    asset_id: int,
    db: Session = Depends(get_db),
    current: User = Depends(require_permission("asset_department", "view")),
) -> dict:
    record = _get_in_scope(db, current, asset_id)
    return _to_dict(record, _org_names(db, [record]))


@router.post("", status_code=201)
def create_department_asset(
    body: DepartmentAssetIn,
    request: Request,
    db: Session = Depends(get_db),
    current: User = Depends(require_permission("asset_department", "edit")),
) -> dict:
    data = _clean_payload(body)
    if not data.get("asset_name") and not data.get("ip"):
        raise HTTPException(status_code=400, detail="资产名称和 IP 至少填写一项")
    node_id = _resolve_org_node(db, current, body.org_node_id)
    record = DepartmentAsset(
        org_node_id=node_id,
        created_by=current.id,
        updated_by=current.id,
        **data,
    )
    db.add(record)
    db.commit()
    db.refresh(record)
    log_audit(
        db,
        user_id=current.id,
        username=current.username,
        action="create",
        resource_type="department_asset",
        resource_id=str(record.id),
        detail={"asset_name": record.asset_name, "ip": record.ip},
        ip_address=get_client_ip(request) if request else None,
    )
    db.commit()
    return _to_dict(record, _org_names(db, [record]))


@router.put("/{asset_id}")
def update_department_asset(
    asset_id: int,
    body: DepartmentAssetIn,
    request: Request,
    db: Session = Depends(get_db),
    current: User = Depends(require_permission("asset_department", "edit")),
) -> dict:
    record = _get_in_scope(db, current, asset_id)
    data = _clean_payload(body)
    if not data.get("asset_name") and not data.get("ip"):
        raise HTTPException(status_code=400, detail="资产名称和 IP 至少填写一项")
    if body.org_node_id is not None and int(body.org_node_id) != int(record.org_node_id or 0):
        record.org_node_id = _resolve_org_node(db, current, body.org_node_id)
    for key, value in data.items():
        setattr(record, key, value)
    record.updated_by = current.id
    db.commit()
    db.refresh(record)
    log_audit(
        db,
        user_id=current.id,
        username=current.username,
        action="update",
        resource_type="department_asset",
        resource_id=str(record.id),
        detail={"asset_name": record.asset_name, "ip": record.ip},
        ip_address=get_client_ip(request) if request else None,
    )
    db.commit()
    return _to_dict(record, _org_names(db, [record]))


@router.delete("/{asset_id}", status_code=204)
def delete_department_asset(
    asset_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current: User = Depends(require_permission("asset_department", "delete")),
) -> None:
    record = _get_in_scope(db, current, asset_id)
    name = record.asset_name
    db.delete(record)
    db.commit()
    log_audit(
        db,
        user_id=current.id,
        username=current.username,
        action="delete",
        resource_type="department_asset",
        resource_id=str(asset_id),
        detail={"asset_name": name},
        ip_address=get_client_ip(request) if request else None,
    )
    db.commit()
