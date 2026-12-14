"""用户管理 API。

仅授权用户可查看用户列表，编辑/删除需更高权限。
不可删除/禁用当前登录账号，系统至少保留一个管理员。
"""
import csv
import io
import json
import logging
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, File, Header, HTTPException, Query, Request, UploadFile
from fastapi.responses import StreamingResponse
from sqlalchemy import func, inspect, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.security import hash_password
from app.core.data_scope import (
    expand_descendants,
    resolve_org_maintain_scope,
    resolve_org_scope,
)
from app.core.timezone import BEIJING_TZ, to_beijing_iso
from app.database import get_db
from app.dependencies import get_current_user, is_admin, require_permission
from app.models.agent_memory import AgentMemory
from app.models.chat_message import ChatMessage
from app.models.chat_session import ChatSession
from app.models.feedback import Feedback
from app.models.notification import Notification
from app.models.notification_rule import NotificationRule
from app.models.org_node import OrgNode, UserOrgGrant
from app.models.resource_share import ResourceShare
from app.models.role import Role
from app.models.ticket import TicketCc, TicketGroupMember
from app.models.user import User
from app.models.user_notification_pref import UserNotificationPref
from app.schemas.user import (
    DataScopeAllUpdate,
    OrgGrantUpdate,
    ResetPasswordRequest,
    UserCreate,
    UserOptionOut,
    UserOut,
    UserUpdate,
)

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/users",
    tags=["users"],
    dependencies=[Depends(get_current_user)],
)


_USERNAME_MIN_LEN = 2
_USERNAME_MAX_LEN = 64


def _normalize_username(raw: Optional[str]) -> Optional[str]:
    """去空格并校验用户名长度；``None`` 原样返回（表示未提交该字段）。"""
    if raw is None:
        return None
    username = raw.strip()
    if not username or not (_USERNAME_MIN_LEN <= len(username) <= _USERNAME_MAX_LEN):
        raise HTTPException(
            status_code=400,
            detail=f"用户名长度需为 {_USERNAME_MIN_LEN}-{_USERNAME_MAX_LEN} 个字符",
        )
    return username


def _username_conflict(db: Session, username: str, exclude_id: Optional[int] = None) -> bool:
    """用户名唯一性校验（不区分大小写，避免 Admin/admin 混淆）。"""
    query = db.query(User.id).filter(func.lower(User.username) == username.lower())
    if exclude_id is not None:
        query = query.filter(User.id != exclude_id)
    return query.first() is not None


def _is_username_integrity_error(exc: IntegrityError) -> bool:
    """判断完整性错误是否由用户名唯一约束触发（兼容 SQLite/PostgreSQL 报错文本）。"""
    return "username" in str(getattr(exc, "orig", exc)).lower()


def _root_org_node(db: Session) -> OrgNode:
    root = (
        db.query(OrgNode)
        .filter(OrgNode.parent_id.is_(None))
        .order_by(OrgNode.id)
        .first()
    )
    if root is None:
        raise HTTPException(status_code=400, detail="请先在组织架构中创建根节点")
    return root


def _active_org_node(db: Session, node_id: int | None) -> OrgNode | None:
    if node_id is None:
        return None
    node = db.query(OrgNode).filter(OrgNode.id == node_id).first()
    if node is None:
        raise HTTPException(status_code=400, detail="所属组织节点不存在")
    if node.status != "active":
        raise HTTPException(status_code=400, detail="所属组织节点已停用")
    return node


def _allowed_org_node_ids(db: Session, current: User) -> set[int] | None:
    """当前操作人可管理/分配用户的节点集合；``None`` 表示不限制。

    口径与“维护范围”一致：
    - admin、``org:edit``（整棵树维护）不限制；
    - 其余账号为本人所属节点（按含下级开关展开）+ 未过期的 ``can_maintain``
      授权节点。仅 ``can_view`` 的授权不授予用户管理能力。
    """
    if is_admin(current, db):
        return None
    maintain_scope = resolve_org_maintain_scope(db, current)
    if maintain_scope.all:
        return None
    allowed = set(maintain_scope.node_ids)
    own_node_id = getattr(current, "org_node_id", None)
    if own_node_id is not None:
        allowed.add(int(own_node_id))
        if bool(getattr(current, "org_include_descendants", False)):
            allowed.update(expand_descendants(db, [own_node_id]))
    return allowed


def _scope_user_query(db: Session, current: User):
    """按可分配节点过滤用户查询。

    admin、全量数据范围、``org:edit``（整棵树维护）保持不限制。
    其余账号只能看到这些节点上的用户；未归属节点的账号仅全量操作人可见。
    """
    query = db.query(User)
    allowed = _allowed_org_node_ids(db, current)
    if allowed is None:
        return query
    return query.filter(User.org_node_id.in_(allowed))


def _get_scoped_user(db: Session, current: User, user_id: int) -> User:
    """读取操作人可见的用户；不存在或范围外统一 404。"""
    user = _scope_user_query(db, current).filter(User.id == user_id).first()
    if user is None:
        raise HTTPException(status_code=404, detail="用户不存在")
    return user


def _validate_org_node_for_current(
    db: Session,
    current: User,
    node_id: int | None,
    *,
    required: bool = False,
) -> OrgNode | None:
    if node_id is None:
        if required:
            raise HTTPException(status_code=422, detail="新建用户必须指定所属组织节点")
        return None
    node = _active_org_node(db, node_id)
    allowed = _allowed_org_node_ids(db, current)
    if allowed is not None and node_id not in allowed:
        raise HTTPException(status_code=403, detail="不能在权限范围外分配所属组织节点")
    return node


def _org_node_name(db: Session, node_id: int | None) -> str | None:
    if node_id is None:
        return None
    return (
        db.query(OrgNode.name)
        .filter(OrgNode.id == node_id)
        .scalar()
    )


def _attach_org_node_name(db: Session, user: User) -> User:
    """给 ORM 实例挂一个非持久化展示字段，供 UserOut 序列化。"""
    setattr(user, "org_node_name", _org_node_name(db, user.org_node_id))
    return user


def _role_name_for_user(db: Session, user: User) -> str | None:
    if not user.role_id:
        return None
    role = db.query(Role).filter(Role.id == user.role_id).first()
    return role.name if role else None


def _to_beijing_naive(dt):
    if dt is None or dt.tzinfo is None:
        return dt
    return dt.astimezone(BEIJING_TZ).replace(tzinfo=None)


def _purge_if_table_exists(db: Session, inspector, model, *criteria) -> int:
    """按条件清理用户关联数据；表尚未创建时跳过，避免旧库上删除用户报错。

    Returns:
        实际清理的行数，用于删除日志汇总。
    """
    if not inspector.has_table(model.__tablename__):
        return 0
    return int(db.query(model).filter(*criteria).delete(synchronize_session=False) or 0)


@router.get("", response_model=list[UserOut])
def list_users(
    db: Session = Depends(get_db),
    current: User = Depends(require_permission("user", "view")),
) -> list[UserOut]:
    """列出当前操作人可见的用户（含角色显示名与冻结状态）。

    admin 与整棵树维护者看到全部账号；其余账号只看到自己可分配节点上的用户。
    """
    from app.core.security_policy import get_security_policy, is_account_locked

    logger.info("列出用户: operator=%s", current.username)
    users = _scope_user_query(db, current).order_by(User.id).all()
    # 批量查询角色名和组织节点名，避免 N+1
    role_ids = {u.role_id for u in users if u.role_id}
    roles_map: dict[int, str] = {}
    if role_ids:
        roles = db.query(Role).filter(Role.id.in_(role_ids)).all()
        roles_map = {r.id: r.name for r in roles}
    org_node_ids = {u.org_node_id for u in users if u.org_node_id}
    org_nodes_map: dict[int, str] = {}
    if org_node_ids:
        org_nodes = db.query(OrgNode).filter(OrgNode.id.in_(org_node_ids)).all()
        org_nodes_map = {n.id: n.name for n in org_nodes}
    # 按当前安全策略计算冻结状态（「需人工解锁」模式下 locked_until
    # 过期仍视为冻结，需管理员调用解锁接口）
    policy = get_security_policy(db)
    result = []
    for u in users:
        data = UserOut.model_validate(u)
        data.role_name = roles_map.get(u.role_id) if u.role_id else None
        data.org_node_name = org_nodes_map.get(u.org_node_id) if u.org_node_id else None
        data.is_locked = is_account_locked(u, policy)[0]
        result.append(data)
    return result


@router.get("/options", response_model=list[UserOptionOut])
def list_user_options(
    db: Session = Depends(get_db),
    current: User = Depends(require_permission("user", "view")),
) -> list[UserOptionOut]:
    """协作用户选择器：返回当前操作人可见范围内的账号。

    与用户管理列表区分：这里按“数据查看范围”过滤（含 ``can_view`` 授权），
    供资源共享、工单分组成员、通知对象、告警处理人等选择场景使用，
    仅用于选择，不授予对用户账号的修改权限。包含停用账号（带 ``is_active``），
    由各选择器按需过滤；既有共享关系也能解析出用户名。
    """
    scope = resolve_org_scope(db, current)
    query = db.query(User)
    if not scope.all:
        query = query.filter(User.org_node_id.in_(scope.node_ids))
    return [
        UserOptionOut.model_validate(user)
        for user in query.order_by(User.id).all()
    ]


@router.post("", response_model=UserOut, status_code=201)
def create_user(
    body: UserCreate,
    db: Session = Depends(get_db),
    current: User = Depends(require_permission("user", "edit")),
) -> User:
    """创建用户。

    安全防护（防特权提升）：指定角色（``role``/``role_id``）或启用状态
    （``is_active``）为高敏感操作，仅限 admin 执行；非 admin 用户仅能以
    默认 ``analyst`` 角色创建普通用户，不能创建管理员账号。
    """
    # 角色/启用状态为敏感字段：仅 admin 可指定（防特权升级 / Mass Assignment）
    if not is_admin(current, db):
        if body.role not in ("analyst", None) or body.role_id is not None or body.is_active is not True:
            raise HTTPException(status_code=403, detail="仅管理员可创建管理员或指定角色/启用状态")

    username = _normalize_username(body.username)
    if _username_conflict(db, username):
        raise HTTPException(status_code=409, detail=f"用户名 '{username}' 已存在")

    # 等保密码复杂度校验（与系统设置中的密码策略一致）
    from app.core.security_policy import get_security_policy, validate_password_complexity
    policy = get_security_policy(db)
    errors = validate_password_complexity(body.password, policy)
    if errors:
        raise HTTPException(status_code=400, detail="；".join(errors))

    # 根据 role 名称解析 role_id；同时确定目标角色名，用于判断新用户是否 admin
    role_id = body.role_id
    role_name = body.role
    if role_id:
        role = db.query(Role).filter(Role.id == role_id).first()
        if role:
            role_name = role.name
    elif body.role:
        role = db.query(Role).filter(Role.name == body.role).first()
        if role:
            role_id = role.id
    target_is_admin = role_name == "admin"

    # 组织归属：admin 新建 admin 可不传，默认根节点；其他情况必须显式指定
    if is_admin(current, db) and body.org_node_id is None and target_is_admin:
        org_node = _root_org_node(db)
    else:
        org_node = _validate_org_node_for_current(
            db, current, body.org_node_id, required=True
        )

    user = User(
        username=username,
        password_hash=hash_password(body.password),
        display_name=body.display_name,
        email=body.email,
        role=body.role,
        role_id=role_id,
        org_node_id=org_node.id if org_node else None,
        # 数据范围开关属于敏感配置，非 admin 创建用户时强制关闭
        org_include_descendants=bool(body.org_include_descendants) if is_admin(current, db) else False,
        data_scope_all=target_is_admin,
        is_active=body.is_active,
        allowed_login_methods=body.allowed_login_methods,
        # 新建用户首次登录需改密
        must_change_password=True,
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if _is_username_integrity_error(exc):
            raise HTTPException(status_code=409, detail=f"用户名 '{username}' 已存在")
        logger.warning("用户创建失败（完整性约束冲突）: username=%s", username, exc_info=True)
        raise HTTPException(status_code=400, detail="用户数据校验失败，请检查输入")
    db.refresh(user)
    _attach_org_node_name(db, user)
    logger.info("用户创建: id=%s, username=%s", user.id, user.username)
    return user


# ==================== 批量导入 / 导出 ====================

# 导入模板列（顺序即模板列顺序）
_IMPORT_HEADERS = ["用户名", "初始密码", "显示名", "邮箱", "角色", "状态", "允许登录方式", "手机", "部门"]
# 导出列（不含密码哈希等敏感字段）
_EXPORT_HEADERS = ["用户名", "显示名", "邮箱", "角色", "状态", "允许登录方式", "手机", "部门", "创建时间", "最后登录时间"]
_LOGIN_METHOD_VALUES = {"password", "otp", "sso"}
_BUILTIN_ROLES = {"admin", "analyst", "viewer"}


def _xlsx_bytes(rows: list[list], sheet_name: str = "Sheet1") -> bytes:
    """生成 .xlsx 字节流（首行表头蓝底白字，参考 duty 模块样式）。"""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = sheet_name
    header_fill = PatternFill(start_color="FF0066CC", end_color="FF0066CC", fill_type="solid")
    header_font = Font(color="FFFFFFFF", bold=True)
    for r_idx, row in enumerate(rows, 1):
        for c_idx, val in enumerate(row, 1):
            cell = ws.cell(row=r_idx, column=c_idx, value=val)
            if r_idx == 1:
                cell.fill = header_fill
                cell.font = header_font
                cell.alignment = Alignment(horizontal="center")
    # 简单列宽：表头字符数 * 2 + 4
    for c_idx, h in enumerate(rows[0] if rows else [], 1):
        ws.column_dimensions[get_column_letter(c_idx)].width = min(40, len(str(h)) * 2 + 8)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _parse_import_rows(filename: str, raw: bytes) -> list[list]:
    """解析上传文件为行列表（含表头行）。支持 .xlsx / .csv。"""
    name = (filename or "").lower()
    if name.endswith(".xlsx"):
        from openpyxl import load_workbook

        try:
            wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f"Excel 文件解析失败: {exc}") from exc
        ws = wb.active
        rows = []
        for row in ws.iter_rows(values_only=True):
            rows.append(["" if c is None else str(c).strip() for c in row])
        return rows
    if name.endswith(".csv"):
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("gbk", errors="replace")
        return [["" if c is None else str(c).strip() for c in row] for row in csv.reader(io.StringIO(text))]
    raise ValueError("仅支持 .xlsx / .csv 文件")


def _parse_bool(val: str) -> Optional[bool]:
    """解析状态列：启用/true/是/1 → True；禁用/false/否/0 → False；其他 → None。"""
    v = (val or "").strip().lower()
    if v in ("启用", "true", "是", "1", "yes"):
        return True
    if v in ("禁用", "false", "否", "0", "no"):
        return False
    return None


def _parse_login_methods(val: str) -> Optional[list[str]]:
    """解析允许登录方式列：逗号/顿号/分号分隔；空 → None（允许全部）。"""
    v = (val or "").strip()
    if not v:
        return None
    parts = [p.strip().lower() for p in v.replace("，", ",").replace("、", ",").replace(";", ",").split(",") if p.strip()]
    invalid = [p for p in parts if p not in _LOGIN_METHOD_VALUES]
    if invalid:
        raise ValueError(f"允许登录方式取值无效: {'、'.join(invalid)}（仅支持 password/otp/sso）")
    return parts or None


@router.get("/import-template")
def download_import_template(
    _: User = Depends(require_permission("user", "view")),
) -> StreamingResponse:
    """下载用户批量导入 Excel 模板（含示例行与填写说明）。"""
    example = ["zhangsan", "Init@2026", "张三", "zhangsan@example.com", "analyst", "启用", "password,otp", "13800138000", "安全运营部"]
    notes = [
        ["# 用户名（必填）：2-64 字符，唯一；初始密码（新建必填）：需满足系统密码复杂度策略"],
        ["# 角色：admin / analyst / viewer 或系统中的自定义角色名；留空默认 analyst（仅管理员可指定其他角色）"],
        ["# 状态：启用 / 禁用；留空默认启用（仅管理员可指定）；允许登录方式：password/otp/sso 逗号分隔，留空允许全部"],
        ["# 已存在用户：跳过策略忽略该行；覆盖策略按非空列更新（初始密码非空则重置，留空保留原密码）"],
        ["# 导入时请删除以 # 开头的说明行"],
    ]
    content = _xlsx_bytes([_IMPORT_HEADERS, example] + notes, "用户导入模板")
    return StreamingResponse(
        io.BytesIO(content),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename=users_import_template.xlsx"},
    )


@router.post("/import")
async def import_users(
    file: UploadFile = File(..., description="xlsx/csv 用户清单"),
    conflict_strategy: str = Query("skip", description="冲突策略：skip 跳过已存在 / overwrite 覆盖更新"),
    db: Session = Depends(get_db),
    current: User = Depends(require_permission("user", "import")),
) -> dict:
    """批量导入用户（xlsx/csv）。

    安全防护（与单个创建/更新接口一致）：
    - 非 admin 仅可导入 analyst 角色且默认启用的用户，不可指定其他角色/禁用状态；
    - 非 admin 覆盖更新时仅更新资料字段（显示名/邮箱/手机/部门/登录方式/重置密码），
      且不可覆盖管理员账号；
    - 每行密码均做等保复杂度校验；新建用户强制首次登录改密。
    - 返回 ``{total, inserted, updated, skipped, errors}``，行级错误不中断整体导入。
    """
    from app.core.security_policy import get_security_policy, validate_password_complexity

    raw = await file.read()
    try:
        rows = _parse_import_rows(file.filename or "", raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    if not rows:
        raise HTTPException(status_code=400, detail="文件为空")
    # 跳过首部空行，取第一个非空行为表头
    header_idx = next((i for i, r in enumerate(rows) if any(c for c in r)), -1)
    if header_idx < 0:
        raise HTTPException(status_code=400, detail="文件为空")
    header = rows[header_idx]
    data_rows = rows[header_idx + 1:]
    if len(data_rows) > 10000:
        raise HTTPException(status_code=413, detail=f"行数过多（{len(data_rows)}），请分批导入（每次 ≤10000 行）")

    # 列名 → 索引（容错包含匹配）
    def col(name: str) -> int:
        for i, h in enumerate(header):
            if h and name in h:
                return i
        return -1

    idx = {k: col(k) for k in _IMPORT_HEADERS}
    if idx["用户名"] < 0:
        raise HTTPException(status_code=400, detail="缺少必填列：用户名")

    # 预加载：已有用户名（统一小写作为 key，保证导入匹配不区分大小写）、角色名 → ID、密码策略
    existing_users: dict[str, User] = {u.username.lower(): u for u in db.query(User).all()}
    roles_map: dict[str, int] = {r.name: r.id for r in db.query(Role).all()}
    policy = get_security_policy(db)
    strategy = conflict_strategy if conflict_strategy in ("skip", "overwrite") else "skip"
    admin_op = is_admin(current, db)
    operator_allowed = _allowed_org_node_ids(db, current)
    # 有节点范围的操作人：新用户统一落到自己的所属节点（须启用且仍在范围内），
    # 避免出现导入后自己看不到、或数据落到停用节点的情况。
    import_org_id: int | None = None
    import_org_error: str | None = None
    if operator_allowed is not None:
        try:
            import_org_id = _validate_org_node_for_current(
                db, current, current.org_node_id, required=True
            ).id
        except HTTPException as exc:
            import_org_error = (
                exc.detail if isinstance(exc.detail, str) else "当前账号没有可归属的组织节点"
            )

    def _user_visible(user: User) -> bool:
        if operator_allowed is None:
            return True
        return user.org_node_id is not None and int(user.org_node_id) in operator_allowed

    def cell(row: list, key: str) -> str:
        i = idx[key]
        return row[i] if 0 <= i < len(row) else ""

    total = inserted = updated = skipped = 0
    errors: list[dict] = []
    seen: set[str] = set()  # 文件内重复用户名去重

    for line, row in enumerate(data_rows, start=header_idx + 2):
        if not row or all(c == "" for c in row):
            continue
        first = row[0] or ""
        if first.startswith("#"):
            continue
        total += 1
        username = cell(row, "用户名").strip()
        password = cell(row, "初始密码")
        display_name = cell(row, "显示名")
        email = cell(row, "邮箱")
        role_name = cell(row, "角色")
        status_val = cell(row, "状态")
        methods_val = cell(row, "允许登录方式")
        phone = cell(row, "手机")
        department = cell(row, "部门")

        def fail(msg: str):
            errors.append({"row": line, "username": username, "msg": msg})
            nonlocal skipped
            skipped += 1

        if not username or not (_USERNAME_MIN_LEN <= len(username) <= _USERNAME_MAX_LEN):
            fail(f"用户名必填且长度 {_USERNAME_MIN_LEN}-{_USERNAME_MAX_LEN}")
            continue
        username_key = username.lower()
        if username_key in seen:
            fail("文件内重复的用户名")
            continue
        seen.add(username_key)

        # 状态 / 角色解析（带合法性校验）
        is_active_val = _parse_bool(status_val)
        if status_val.strip() and is_active_val is None:
            fail(f"状态取值无效: {status_val}（应为 启用/禁用）")
            continue
        try:
            allowed_methods = _parse_login_methods(methods_val)
        except ValueError as exc:
            fail(str(exc))
            continue

        role_id: Optional[int] = None
        if role_name:
            if role_name in roles_map:
                role_id = roles_map[role_name]
            elif role_name not in _BUILTIN_ROLES:
                fail(f"角色不存在: {role_name}")
                continue
        # 非 admin 防特权提升：仅可导入默认启用的 analyst（状态留空视为默认启用，仅明确禁用被拒）
        if not admin_op and (role_name not in ("", "analyst") or is_active_val is False):
            fail("仅管理员可指定角色或禁用状态")
            continue

        existing = existing_users.get(username_key)
        if existing and strategy == "skip":
            skipped += 1
            continue

        if existing:
            # ===== 覆盖更新 =====
            if not _user_visible(existing):
                fail("不能修改权限范围外的用户")
                continue
            if not admin_op and is_admin(existing, db):
                fail("仅管理员可覆盖管理员账号")
                continue
            # 不可通过导入禁用/降级自己
            if existing.id == current.id and is_active_val is False:
                fail("不可禁用当前登录账号")
                continue
            # 非 admin 不可改角色/启用状态（敏感字段，与更新接口一致）
            if not admin_op and (role_name or is_active_val is not None):
                fail("仅管理员可修改用户角色或启用状态")
                continue
            # 密码校验前置：失败则整行跳过，不落任何字段修改
            if password:
                pwd_errors = validate_password_complexity(password, policy)
                if pwd_errors:
                    fail("；".join(pwd_errors))
                    continue
            if display_name:
                existing.display_name = display_name
            if email:
                existing.email = email
            if phone:
                existing.phone = phone
            if department:
                existing.department = department
            if allowed_methods is not None:
                existing.allowed_login_methods = allowed_methods
            if admin_op:
                if role_name:
                    existing.role = role_name
                    existing.role_id = role_id
                if is_active_val is not None:
                    existing.is_active = is_active_val
            if password:
                existing.password_hash = hash_password(password)
                existing.must_change_password = True
                # 重置即解冻（与单个重置密码接口一致）：清零失败计数与锁定状态
                existing.failed_login_count = 0
                existing.locked_until = None
            updated += 1
        else:
            # ===== 新建 =====
            if not password:
                fail("新建用户初始密码必填")
                continue
            pwd_errors = validate_password_complexity(password, policy)
            if pwd_errors:
                fail("；".join(pwd_errors))
                continue
            final_role = role_name or "analyst"
            if operator_allowed is not None and import_org_error:
                fail(import_org_error)
                continue
            user = User(
                username=username,
                password_hash=hash_password(password),
                display_name=display_name or None,
                email=email or None,
                role=final_role,
                role_id=role_id,
                org_node_id=import_org_id,
                is_active=is_active_val if is_active_val is not None else True,
                allowed_login_methods=allowed_methods,
                phone=phone or None,
                department=department or None,
                must_change_password=True,
            )
            db.add(user)
            existing_users[username_key] = user
            inserted += 1

    db.commit()
    logger.info(
        "用户批量导入: operator=%s, total=%d, inserted=%d, updated=%d, skipped=%d, errors=%d",
        current.username, total, inserted, updated, skipped, len(errors),
    )
    return {
        "total": total,
        "inserted": inserted,
        "updated": updated,
        "skipped": skipped,
        "errors": errors[:100],
    }


@router.get("/export")
def export_users(
    ids: str = Query("", description="指定用户 ID 列表（逗号分隔）；为空导出全部"),
    db: Session = Depends(get_db),
    current: User = Depends(require_permission("user", "export")),
    request: Request = None,
) -> StreamingResponse:
    """导出用户列表为 xlsx（不含密码等敏感字段）。

    - 未传 ``ids``：导出当前操作人可见的全部用户；
    - 传 ``ids``：只导出选中且在可见范围内的用户（用于「导出选中」）。
    """
    from app.core.audit import get_client_ip, log_audit

    query = _scope_user_query(db, current)
    if ids:
        id_list = [int(p) for p in ids.split(",") if p.strip().isdigit()]
        if id_list:
            query = query.filter(User.id.in_(id_list))
    users = query.order_by(User.id).all()

    # 角色名映射（自定义角色优先显示 role_name）
    role_ids = {u.role_id for u in users if u.role_id}
    roles_map: dict[int, str] = {}
    if role_ids:
        roles_map = {r.id: r.name for r in db.query(Role).filter(Role.id.in_(role_ids)).all()}

    def _fmt(t) -> str:
        return t.strftime("%Y-%m-%d %H:%M:%S") if t else ""

    rows = [_EXPORT_HEADERS]
    for u in users:
        role_display = (roles_map.get(u.role_id) if u.role_id else None) or u.role
        rows.append([
            u.username,
            u.display_name or "",
            u.email or "",
            role_display,
            "启用" if u.is_active else "禁用",
            ",".join(u.allowed_login_methods) if u.allowed_login_methods else "",
            u.phone or "",
            u.department or "",
            _fmt(u.created_at),
            _fmt(u.last_login_at),
        ])

    content = _xlsx_bytes(rows, "用户列表")
    # 审计：导出操作（GET 请求不被中间件捕获，需手动记录）
    log_audit(
        db, user_id=current.id, username=current.username, action="export",
        resource_type="user", ip_address=get_client_ip(request) if request else None,
        result="success", detail={"count": len(users), "ids": ids},
    )
    db.commit()
    filename = f"users_{datetime.now().strftime('%Y%m%d')}.xlsx"
    return StreamingResponse(
        io.BytesIO(content),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@router.put("/{user_id}", response_model=UserOut)
def update_user(
    user_id: int,
    body: UserUpdate,
    db: Session = Depends(get_db),
    current: User = Depends(require_permission("user", "edit")),
) -> User:
    """更新用户信息（不含密码）。

    安全防护（防特权提升）：修改角色字段（``role``/``role_id``）与启用状态
    （``is_active``）为高敏感操作，仅限 admin 执行。仅拥有 ``user:edit``
    权限的非 admin 用户只能更新 ``display_name``/``email``/``allowed_login_methods``
    等非敏感资料字段，杜绝通过批量更新把普通账号提升为管理员。
    """
    user = _get_scoped_user(db, current, user_id)

    # 角色/启用状态为敏感字段：仅 admin 可修改（防特权升级 / Mass Assignment）
    sensitive_fields = ("role", "role_id", "is_active")
    if any(getattr(body, f, None) is not None for f in sensitive_fields) and not is_admin(current, db):
        raise HTTPException(status_code=403, detail="仅管理员可修改用户角色或启用状态")
    # 登录用户名是身份标识：仅 admin 可改名（非 admin 仍可提交未变化的用户名，
    # 比较时忽略大小写与首尾空格，避免「只改大小写」绕过权限限制）
    if (
        body.username is not None
        and body.username.strip().lower() != (user.username or "").lower()
        and not is_admin(current, db)
    ):
        raise HTTPException(status_code=403, detail="仅管理员可修改用户登录用户名")

    was_admin = is_admin(user, db)
    org_node_id_provided = "org_node_id" in body.model_fields_set
    org_node = None
    if org_node_id_provided:
        if not is_admin(current, db):
            if current.id == user.id:
                raise HTTPException(status_code=403, detail="不能修改自己的所属组织节点")
            if is_admin(user, db):
                raise HTTPException(status_code=403, detail="不能修改管理员用户的所属组织节点")
        if body.org_node_id is None:
            raise HTTPException(status_code=400, detail="所属组织节点不能为空")
        org_node = _validate_org_node_for_current(
            db, current, body.org_node_id, required=True
        )

    org_include_provided = "org_include_descendants" in body.model_fields_set
    if org_include_provided and not is_admin(current, db):
        raise HTTPException(status_code=403, detail="仅管理员可修改组织数据范围")

    update_data = body.model_dump(exclude_unset=True)
    update_data.pop("org_node_id", None)
    update_data.pop("org_include_descendants", None)

    # 用户名可改：统一去空格、校验长度与唯一性（避免数据库唯一约束抛 500）
    if "username" in update_data:
        new_username = _normalize_username(update_data.pop("username"))
        if new_username is not None:
            if _username_conflict(db, new_username, exclude_id=user_id):
                raise HTTPException(status_code=409, detail="用户名已存在")
            update_data["username"] = new_username

    old_username = user.username
    for key, value in update_data.items():
        setattr(user, key, value)

    if org_node is not None:
        user.org_node_id = org_node.id
    if org_include_provided:
        user.org_include_descendants = bool(body.org_include_descendants)

    # 角色在 admin 与普通角色之间变化时，同步全量范围默认值：
    # 新 admin 默认看全部；降级后关闭全量，避免旧标记继续生效。
    now_admin = is_admin(user, db)
    if now_admin and not was_admin:
        user.data_scope_all = True
        if user.org_node_id is None:
            user.org_node_id = _root_org_node(db).id
    elif was_admin and not now_admin:
        user.data_scope_all = False

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if _is_username_integrity_error(exc):
            raise HTTPException(status_code=409, detail="用户名已存在，请更换后重试")
        logger.warning("用户更新失败（完整性约束冲突）: id=%s", user_id, exc_info=True)
        raise HTTPException(status_code=400, detail="用户数据校验失败，请检查输入")
    db.refresh(user)
    _attach_org_node_name(db, user)
    logger.info("用户更新: id=%s", user_id)
    if user.username != old_username:
        # 用户名是审计身份标识：除普通 logger 外，落一条带 old→new 明细的审计日志
        from app.core.audit import log_audit

        log_audit(
            db,
            user_id=current.id,
            username=current.username,
            action="update_username",
            resource_type="user",
            resource_id=user.id,
            detail={"old_username": old_username, "new_username": user.username},
        )
        logger.info("用户名变更: id=%s, %s -> %s", user_id, old_username, user.username)
    return user


@router.get("/{user_id}/org-grants")
def get_user_org_grants(
    user_id: int,
    db: Session = Depends(get_db),
    current: User = Depends(require_permission("user", "view")),
) -> dict:
    """读取用户的额外组织节点授权（仅 admin 可见）。"""
    if not is_admin(current, db):
        raise HTTPException(status_code=403, detail="仅管理员可查看额外组织授权")
    _get_scoped_user(db, current, user_id)
    return {"items": _org_grant_items(db, user_id)}


@router.put("/{user_id}/org-grants")
def update_user_org_grants(
    user_id: int,
    body: OrgGrantUpdate,
    db: Session = Depends(get_db),
    current: User = Depends(require_permission("user", "edit")),
) -> dict:
    """替换用户的额外组织节点授权（仅 admin）。"""
    if not is_admin(current, db):
        raise HTTPException(status_code=403, detail="仅管理员可配置额外组织授权")
    _get_scoped_user(db, current, user_id)

    node_ids = [item.org_node_id for item in body.grants]
    if len(node_ids) != len(set(node_ids)):
        raise HTTPException(status_code=400, detail="节点授权不能重复")
    if any(not (item.can_view or item.can_maintain) for item in body.grants):
        raise HTTPException(status_code=400, detail="每条授权至少选择「查看数据」或「维护节点」")
    if node_ids:
        nodes = db.query(OrgNode).filter(OrgNode.id.in_(node_ids)).all()
        nodes_map = {node.id: node for node in nodes}
        missing = [node_id for node_id in node_ids if node_id not in nodes_map]
        if missing:
            raise HTTPException(status_code=400, detail=f"组织节点不存在: {missing}")
        disabled = [node.name for node in nodes if node.status != "active"]
        if disabled:
            raise HTTPException(status_code=400, detail=f"组织节点已停用: {', '.join(disabled)}")

    db.query(UserOrgGrant).filter(UserOrgGrant.user_id == user_id).delete()
    for item in body.grants:
        db.add(UserOrgGrant(
            user_id=user_id,
            org_node_id=item.org_node_id,
            include_descendants=item.include_descendants,
            can_view=item.can_view,
            can_maintain=item.can_maintain,
            granted_by=current.id,
            reason=item.reason,
            expires_at=_to_beijing_naive(item.expires_at),
        ))
    db.commit()

    from app.core.audit import log_audit

    log_audit(
        db,
        user_id=current.id,
        username=current.username,
        action="update_org_grants",
        resource_type="user",
        resource_id=str(user_id),
        detail={"grants": [
            {
                "org_node_id": item.org_node_id,
                "include_descendants": item.include_descendants,
                "can_view": item.can_view,
                "can_maintain": item.can_maintain,
                "reason": item.reason,
                "expires_at": to_beijing_iso(_to_beijing_naive(item.expires_at)),
            }
            for item in body.grants
        ]},
    )
    db.commit()
    return {"items": _org_grant_items(db, user_id)}


@router.patch("/{user_id}/data-scope-all")
def update_user_data_scope_all(
    user_id: int,
    body: DataScopeAllUpdate,
    db: Session = Depends(get_db),
    current: User = Depends(require_permission("user", "edit")),
) -> dict:
    """设置 admin 用户是否查看全部已挂节点数据（仅 admin）。"""
    if not is_admin(current, db):
        raise HTTPException(status_code=403, detail="仅管理员可修改全量数据范围")
    user = _get_scoped_user(db, current, user_id)
    if not is_admin(user, db):
        raise HTTPException(status_code=400, detail="仅 admin 用户支持全量数据范围")
    if body.data_scope_all and user.org_node_id is None:
        user.org_node_id = _root_org_node(db).id
    user.data_scope_all = body.data_scope_all
    db.commit()
    db.refresh(user)
    _attach_org_node_name(db, user)

    from app.core.audit import log_audit

    log_audit(
        db,
        user_id=current.id,
        username=current.username,
        action="update_data_scope_all",
        resource_type="user",
        resource_id=str(user_id),
        detail={"data_scope_all": body.data_scope_all},
    )
    db.commit()
    return {"data_scope_all": user.data_scope_all}


def _org_grant_items(db: Session, user_id: int) -> list[dict]:
    grants = (
        db.query(UserOrgGrant)
        .filter(UserOrgGrant.user_id == user_id)
        .order_by(UserOrgGrant.id)
        .all()
    )
    node_ids = {grant.org_node_id for grant in grants}
    nodes_map: dict[int, OrgNode] = {}
    if node_ids:
        nodes = db.query(OrgNode).filter(OrgNode.id.in_(node_ids)).all()
        nodes_map = {node.id: node for node in nodes}
    return [
        {
            "id": grant.id,
            "org_node_id": grant.org_node_id,
            "org_node_name": nodes_map.get(grant.org_node_id).name if nodes_map.get(grant.org_node_id) else None,
            "include_descendants": grant.include_descendants,
            "can_view": grant.can_view,
            "can_maintain": grant.can_maintain,
            "reason": grant.reason,
            "expires_at": to_beijing_iso(grant.expires_at),
            "granted_by": grant.granted_by,
            "created_at": to_beijing_iso(grant.created_at),
        }
        for grant in grants
    ]


@router.delete("/{user_id}", status_code=204)
def delete_user(
    user_id: int,
    db: Session = Depends(get_db),
    current: User = Depends(require_permission("user", "delete")),
) -> None:
    """删除用户（不可删除自己，系统至少保留一个管理员）。"""
    if current.id == user_id:
        raise HTTPException(status_code=400, detail="不可删除当前登录账号")

    user = _get_scoped_user(db, current, user_id)

    # 保护最后一个管理员（role 字段或 role_id 指向 admin 角色均计入）
    if is_admin(user, db):
        admin_role_ids = [r.id for r in db.query(Role).filter(Role.name == "admin").all()]
        conds = [User.role == "admin"]
        if admin_role_ids:
            conds.append(User.role_id.in_(admin_role_ids))
        admin_count = db.query(User).filter(or_(*conds)).count()
        if admin_count <= 1:
            raise HTTPException(status_code=400, detail="系统至少保留一个管理员账号")

    # 先清理直接引用该用户的数据。ticket_group_members / agent_memories 存在
    # 数据库外键，直接删用户会被 PostgreSQL 拒绝并返回 500。
    # 部分部署中 agent_memories 等表可能尚未创建，按实际表结构跳过。
    # 复用当前 Session 的连接做反射，避免额外连接与当前事务相互干扰。
    #
    # 删除策略：
    # - 清理用户私有数据（对话/记忆/通知/通知偏好/工单分组成员）与失效的抄送记录；
    # - ResourceShare 按 granted_by 一并清理：账号删除后不再保留其授出的共享权限（安全收敛）；
    # - 工单/反馈等业务记录保留，依赖创建人/处理人名称快照展示，仅清除会悬空的处理人引用。
    inspector = inspect(db.connection())
    purged = 0
    purged += _purge_if_table_exists(
        db, inspector, TicketGroupMember, TicketGroupMember.user_id == user_id
    )
    purged += _purge_if_table_exists(
        db, inspector, AgentMemory, AgentMemory.user_id == user_id
    )
    purged += _purge_if_table_exists(
        db, inspector, ChatMessage, ChatMessage.user_id == user_id
    )
    purged += _purge_if_table_exists(
        db, inspector, ChatSession, ChatSession.user_id == user_id
    )
    purged += _purge_if_table_exists(
        db, inspector, UserNotificationPref, UserNotificationPref.user_id == user_id
    )
    purged += _purge_if_table_exists(
        db, inspector, Notification, Notification.user_id == user_id
    )
    purged += _purge_if_table_exists(
        db, inspector, ResourceShare,
        or_(ResourceShare.shared_with == user_id, ResourceShare.granted_by == user_id),
    )
    purged += _purge_if_table_exists(
        db, inspector, TicketCc,
        TicketCc.target_type == "user", TicketCc.target_id == user_id,
    )
    # 节点授权随用户删除清理：避免孤儿授权让组织节点无法删除
    purged += _purge_if_table_exists(
        db, inspector, UserOrgGrant, UserOrgGrant.user_id == user_id
    )

    # 反馈记录属于业务数据需保留：清空该用户的处理人，避免继续指向已删除账号
    if inspector.has_table(Feedback.__tablename__):
        purged += int(
            db.query(Feedback)
            .filter(Feedback.assignee_id == user_id)
            .update({Feedback.assignee_id: None}, synchronize_session=False)
            or 0
        )

    # 通知规则中的目标用户 ID 同步移除，避免后续通知继续投递给已删除用户
    if inspector.has_table(NotificationRule.__tablename__):
        for rule in db.query(NotificationRule).all():
            target_ids = rule.get_target_user_ids()
            if user_id in target_ids:
                rule.target_user_ids = json.dumps(
                    [i for i in target_ids if i != user_id], ensure_ascii=False
                )
                purged += 1

    try:
        db.delete(user)
        db.commit()
    except IntegrityError:
        db.rollback()
        logger.warning("用户删除失败（仍被其他业务数据引用）: id=%s", user_id, exc_info=True)
        raise HTTPException(status_code=409, detail="该用户仍被其他业务数据引用，无法删除")
    logger.info("用户删除: id=%s, 清理关联数据=%d 条", user_id, purged)
    return None


@router.post("/{user_id}/reset-password", response_model=UserOut)
def reset_password(
    user_id: int,
    body: ResetPasswordRequest,
    db: Session = Depends(get_db),
    current: User = Depends(require_permission("user", "edit")),
) -> User:
    """管理员重置用户密码。

    安全防护（防接管）：重置 admin 账号密码为高敏感操作，仅限 admin 执行，
    防止仅持 ``user:edit`` 的自定义角色用户重置管理员密码后登录接管系统。

    重置即解冻：被冻结账户多因密码连续错误，重置后同步清零失败计数、
    清空锁定截止时间，用户可直接用新密码登录（首登仍强制改密）。
    """
    user = _get_scoped_user(db, current, user_id)

    # 目标是管理员账号时仅 admin 可重置（防垂直越权接管）
    if is_admin(user, db) and not is_admin(current, db):
        raise HTTPException(status_code=403, detail="仅管理员可重置管理员账号的密码")

    # 等保密码复杂度校验（与系统设置中的密码策略一致）
    from app.core.security_policy import get_security_policy, validate_password_complexity
    policy = get_security_policy(db)
    errors = validate_password_complexity(body.new_password, policy)
    if errors:
        raise HTTPException(status_code=400, detail="；".join(errors))

    was_frozen = bool(user.failed_login_count or user.locked_until)
    user.password_hash = hash_password(body.new_password)
    # 管理员重置后强制用户下次登录改密
    user.must_change_password = True
    # 重置即解冻：清除连续登录失败计数与锁定状态
    user.failed_login_count = 0
    user.locked_until = None
    db.commit()
    db.refresh(user)
    logger.info(
        "密码重置: user_id=%s, operator=%s, target_is_admin=%s, unlocked=%s",
        user_id, current.username, is_admin(user, db), was_frozen,
    )
    return user


@router.post("/{user_id}/toggle-active", response_model=UserOut)
def toggle_active(
    user_id: int,
    db: Session = Depends(get_db),
    current: User = Depends(require_permission("user", "edit")),
) -> User:
    """启用/禁用用户（不可禁用自己；禁用管理员需 admin 且系统至少保留一个）。"""
    if current.id == user_id:
        raise HTTPException(status_code=400, detail="不可禁用当前登录账号")

    user = _get_scoped_user(db, current, user_id)

    # 禁用/启用管理员账号为高敏感操作：仅 admin 可执行
    if is_admin(user, db) and not is_admin(current, db):
        raise HTTPException(status_code=403, detail="仅管理员可启停管理员账号")
    # 禁用（而非启用）admin 时校验最后一个管理员保护
    if user.is_active and is_admin(user, db):
        conds = [User.role == "admin"]
        from app.models.role import Role as _Role
        admin_role_ids = [
            r.id for r in db.query(_Role.id).filter(_Role.name == "admin").all()
        ]
        if admin_role_ids:
            conds.append(User.role_id.in_(admin_role_ids))
        from sqlalchemy import or_ as _or
        admin_count = db.query(User).filter(_or(*conds)).count()
        if admin_count <= 1:
            raise HTTPException(status_code=400, detail="系统至少保留一个管理员账号")

    user.is_active = not user.is_active
    db.commit()
    db.refresh(user)
    logger.info("用户启停: user_id=%s, active=%s, operator=%s", user_id, user.is_active, current.username)
    return user


@router.post("/{user_id}/unlock", response_model=UserOut)
def unlock_user(
    user_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current: User = Depends(require_permission("user", "edit")),
) -> User:
    """解锁因连续登录失败被冻结的账户（管理员操作）。

    密码连续错误达到 ``security.max_login_attempts`` 阈值后账户被冻结
    （``locked_until``）；本接口重置失败计数与锁定截止时间，
    用户可立即重新登录。适用于不想等待锁定时长（或策略为
    「需人工解锁」模式）的场景。

    安全策略：
    - 解锁管理员账号为高敏感操作，仅 admin 可执行（与重置密码/启停一致）；
    - 记录审计日志（含操作者 IP）。

    Args:
        user_id: 目标用户 ID。
        request: HTTP 请求（用于获取客户端 IP）。
        db: 数据库会话。
        current: 当前登录用户（鉴权）。

    Returns:
        解锁后的用户信息。
    """
    from app.core.audit import get_client_ip, log_audit
    from app.core.security_policy import get_security_policy, is_account_locked

    user = _get_scoped_user(db, current, user_id)

    # 解锁管理员账号为高敏感操作：仅 admin 可执行（防越权解除管理员锁定）
    if is_admin(user, db) and not is_admin(current, db):
        raise HTTPException(status_code=403, detail="仅管理员可解锁管理员账号")

    policy = get_security_policy(db)
    locked, _remaining = is_account_locked(user, policy)
    if not locked and not user.failed_login_count:
        raise HTTPException(status_code=400, detail="该账户当前未被冻结")

    user.failed_login_count = 0
    user.locked_until = None
    db.commit()
    db.refresh(user)
    log_audit(
        db,
        user_id=current.id,
        username=current.username,
        action="unlock",
        resource_type="user",
        resource_id=str(user_id),
        ip_address=get_client_ip(request),
        result="success",
        detail={"target_user": user.username},
    )
    db.commit()
    logger.info(
        "账户解锁: user_id=%s, username=%s, operator=%s",
        user_id, user.username, current.username,
    )
    return user


@router.post("/{user_id}/force-logout")
def force_logout(
    user_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current: User = Depends(require_permission("user", "edit")),
    authorization: Optional[str] = Header(None),
) -> dict:
    """强制下线指定用户的所有会话（管理员操作）。

    将该用户当前所有活跃会话的 token 拉黑并删除会话记录，
    受影响的设备在下一次请求时将收到 401 未认证错误。

    安全策略：
    - 不可强制下线自己（避免误操作，请使用「退出登录」）
    - 记录审计日志（含操作者 IP）
    - 默认下线该用户全部会话；如需保留当前管理员会话，
      ``except_sid`` 可由调用方扩展（当前不传，下线目标用户的全部）

    Args:
        user_id: 目标用户 ID。
        request: HTTP 请求（用于获取客户端 IP）。
        db: 数据库会话。
        current: 当前登录用户（鉴权）。
        authorization: Authorization 头（保留以与 auth 模块一致，本接口不使用）。

    Returns:
        ``{"ok": True, "revoked": <被下线的会话数>}``。
    """
    from app.core.session import revoke_all_sessions
    from app.core.audit import get_client_ip, log_audit

    if current.id == user_id:
        raise HTTPException(status_code=400, detail="不可强制下线当前登录账号，请使用「退出登录」")

    user = _get_scoped_user(db, current, user_id)

    revoked = revoke_all_sessions(user_id)
    ip = get_client_ip(request)
    log_audit(
        db,
        user_id=current.id,
        username=current.username,
        action="force_logout",
        resource_type="user",
        resource_id=str(user_id),
        ip_address=ip,
        result="success",
        detail={"target_user": user.username, "revoked_sessions": revoked},
    )
    logger.info(
        "强制下线: operator=%s, target_user_id=%s, target_username=%s, revoked=%d",
        current.username, user_id, user.username, revoked,
    )
    return {"ok": True, "revoked": revoked}
