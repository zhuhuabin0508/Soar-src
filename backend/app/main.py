"""FastAPI 应用入口。

创建 ``SOAR Platform API`` 应用，配置 CORS、挂载 ``/api/v1`` 路由，
并在启动时建表、运行轻量迁移与同步工具目录。

安全说明（P0-1/P0-2 升级）：
- CORS 不再使用 ``allow_origins=["*"]``，改为从 ``settings.CORS_ORIGINS`` 读取白名单。
- 引入 slowapi 限流器，供 webhook 等高风险端点使用。
- 启动时运行轻量迁移（补齐 workflows 表的 webhook_secret/enabled 列）。
- 启动时种子默认 admin 用户（首次启动）。
"""
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware
from sqlalchemy import text

from app.api.v1 import api_router
from app.config import settings
from app.core.validation_errors import translate_validation_errors
from app.report.errors import ReportError

# 统一日志格式（便于调试）
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

_UNIFIED_ASSET_TABLES = (
    "unified_assets",
    "unified_asset_links",
    "unified_asset_observations",
    "unified_asset_reconcile_runs",
    "unified_asset_sync_policies",
)


def _verify_unified_asset_tables(engine) -> None:
    missing: list[str] = []
    with engine.connect() as conn:
        for name in _UNIFIED_ASSET_TABLES:
            reg = conn.execute(text("SELECT to_regclass(:n)"), {"n": name}).scalar()
            if not reg:
                missing.append(name)
    if not missing:
        return
    msg = "统一资产表缺失: " + ", ".join(missing)
    logger.error(msg)
    if settings.APP_ENV.strip().lower() == "production":
        raise RuntimeError(msg)


def _init_db() -> None:
    """建表、运行轻量迁移、同步工具目录与种子默认 admin 用户（幂等）。

    使用 ``Base.metadata.create_all`` 自动建表；
    随后运行 ``run_lightweight_migrations`` 补齐新增列（如 webhook_secret）；
    预置工具由 ``ensure_preset_tools`` 统一同步，不再单独种子 TOOL_TEMPLATES。
    """
    from app.core.security import run_lightweight_migrations
    from app.database import Base, SessionLocal, engine
    import app.models  # noqa: F401  触发 ORM 注册到 Base.metadata

    # pg_trgm：IP地址库关键词搜索的 GIN trgm 索引依赖此扩展（postgres 官方镜像自带 contrib）。
    # 必须在 create_all 之前执行，随表创建的 trgm 索引才不会失败；幂等。
    try:
        with engine.begin() as conn:
            conn.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
        logger.info("pg_trgm extension ensured")
    except Exception as exc:  # noqa: BLE001
        logger.warning("pg_trgm 扩展创建失败（trgm 索引建表可能报错）: %s", exc)

    Base.metadata.create_all(bind=engine)
    logger.info("DB tables ensured via Base.metadata.create_all")
    _verify_unified_asset_tables(engine)

    # 轻量迁移：补齐新增列（不引入 Alembic 的过渡方案）
    run_lightweight_migrations(engine)
    # 迁移可能 DROP 重建政务云分表，补一次建表
    Base.metadata.create_all(bind=engine)
    _verify_unified_asset_tables(engine)

    # 迁移完成后重新同步 Hermes 内置工具（确保 is_preset 等新增字段被正确标记）。
    # entrypoint.sh 中的 ensure_seed_data() 在迁移前运行，此时 is_preset 列可能尚不存在，
    # 导致标记失败。此处补调一次，幂等无副作用。
    try:
        from app.core.tools.seed_service import ensure_preset_tools, backfill_tool_sources
        from app.database import SessionLocal

        ensure_preset_tools()
        db = SessionLocal()
        try:
            updated = backfill_tool_sources(db)
            if updated:
                db.commit()
        finally:
            db.close()
    except Exception as exc:  # noqa: BLE001
        logger.warning("迁移后 Hermes 工具同步失败（忽略）: %s", exc)

    try:
        from app.core.kb_seed import ensure_preset_knowledge_bases
        ensure_preset_knowledge_bases()
    except Exception as exc:  # noqa: BLE001
        logger.warning("内置知识库种子失败（忽略）: %s", exc)

    db = SessionLocal()
    try:
        # 种子默认 admin 用户（仅当 users 表为空时）
        _seed_admin_user(db)

        # 种子默认角色（独立调用，确保 roles 表在老库升级时也能补齐）
        _seed_default_roles(db)

        # 已有角色补齐新增权限模块（如 asset_discovery），admin 始终展开全量矩阵
        _sync_role_permission_modules(db)

        # 组织树根节点与 admin 默认归属（一次性；不覆盖后续人工调整）
        try:
            from app.core.org_seed import ensure_default_org_root

            ensure_default_org_root(db)
        except Exception as exc:  # noqa: BLE001
            logger.warning("组织树根节点初始化失败（忽略）: %s", exc)
            db.rollback()

        # 注册内置解析策略（Sangfor XDR 等，幂等；见 app/engine/strategies/）
        try:
            from app.engine.strategy_seed import seed_builtin_strategies
            seed_builtin_strategies(db)
        except Exception as exc:  # noqa: BLE001
            logger.warning("内置解析策略注册失败（忽略）: %s", exc)

        # 注册内置设备库模板（青藤万相主机安全管理，幂等；已存在时保留用户修改）
        try:
            from app.core.device_template_library import (
                seed_builtin_device_templates,
                seed_sangfor_xdr_template,
            )
            seed_builtin_device_templates(db)
            # 深信服 XDR 模板（安全告警 / 安全事件全部 OpenAPI 动作）独立幂等注册
            seed_sangfor_xdr_template(db)
            # 天擎 ODP 只读动作包：为存量/新增天擎设备幂等补齐动作
            from app.core.tianqing_odp_actions import ensure_tianqing_actions
            ensure_tianqing_actions(db)
            # 椒图云锁只读动作包：为存量/新增椒图设备幂等补齐动作
            from app.core.jiaotu_actions import ensure_jiaotu_actions
            ensure_jiaotu_actions(db)
            # 内网资产测绘只读动作包：为存量/新增测绘设备幂等补齐动作
            from app.core.foeye3_actions import ensure_foeye3_actions
            ensure_foeye3_actions(db)
            db.commit()
        except Exception as exc:  # noqa: BLE001
            logger.warning("内置设备库模板注册失败（忽略）: %s", exc)
            db.rollback()
    finally:
        db.close()


def _seed_admin_user(db) -> None:
    """首次启动时种子默认 admin 账号。

    账号密码由 ``settings.SEED_ADMIN_USERNAME`` / ``SEED_ADMIN_PASSWORD`` 控制。
    若 users 表已有数据则跳过。
    """
    from app.core.security import hash_password
    from app.models.user import User

    if db.query(User).count() > 0:
        logger.info("Users 表已有数据，跳过 admin 种子")
        return

    admin = User(
        username=settings.SEED_ADMIN_USERNAME,
        password_hash=hash_password(settings.SEED_ADMIN_PASSWORD),
        display_name="系统管理员",
        role="admin",
        is_active=True,
        # 默认弱口令种子时强制首登改密（与新建用户逻辑一致）
        must_change_password=settings.SEED_ADMIN_PASSWORD == _DEFAULT_ADMIN_PASSWORD,
    )
    db.add(admin)
    db.commit()
    logger.warning(
        "已种子默认管理员账号: username=%s（请立即登录并修改密码）",
        settings.SEED_ADMIN_USERNAME,
    )

    # 种子默认角色（admin 用户种子后执行）
    _seed_default_roles(db)


def _seed_default_roles(db) -> None:
    """首次启动时种子默认角色（admin/analyst/viewer）。

    仅当 roles 表为空时执行，不覆盖用户自定义角色。
    种子后自动为 admin 用户关联 admin 角色 ID。
    """
    from app.core.permissions import DEFAULT_ROLES
    from app.models.role import Role
    from app.models.user import User

    if db.query(Role).count() > 0:
        logger.info("Roles 表已有数据，跳过角色种子")
        return

    for role_data in DEFAULT_ROLES:
        role = Role(
            name=role_data["name"],
            description=role_data.get("description"),
            permissions=role_data.get("permissions", {}),
            is_system=role_data.get("is_system", False),
        )
        db.add(role)
    db.commit()
    logger.info("已种子 %d 个默认角色", len(DEFAULT_ROLES))

    # 为已存在的 admin 用户关联 admin 角色 ID
    admin_user = db.query(User).filter(User.role == "admin").first()
    admin_role = db.query(Role).filter(Role.name == "admin").first()
    if admin_user and admin_role:
        admin_user.role_id = admin_role.id
        db.commit()
        logger.info("已为 admin 用户关联 admin 角色ID: %s", admin_role.id)


def _sync_role_permission_modules(db) -> None:
    """启动时把新增权限模块写入已有角色，避免角色管理页和侧栏看不到新模块。

    - 系统 admin：权限矩阵与 ``PERMISSION_MODULES`` 对齐（全开）
    - 其它角色：``migrate_permissions``（含 asset_list → asset_discovery 继承）
    """
    from app.core.permissions import PERMISSION_MODULES, migrate_permissions
    from app.models.role import Role
    from app.models.system_config import SystemConfig

    roles = db.query(Role).all()
    changed = 0
    full = {mod: list(actions) for mod, actions in PERMISSION_MODULES.items()}
    # 细粒度动作（import/export 等）的兼容补权只在升级后首次启动执行一次，
    # 之后由管理员显式配置；否则管理员取消勾选后会被每次重启重新补回。
    grant_key = "permissions.granular_actions_migrated"
    grant_new_actions = (
        db.query(SystemConfig).filter(SystemConfig.key == grant_key).first() is None
    )
    # 运营规则（alert_ops_rule）是细粒度动作迁移之后才新增的模块，单独记一次性标记：
    # 已做过上面迁移的库不会再进入 grant_new_actions，否则存量角色永远补不上运营规则权限
    ops_rule_key = "permissions.alert_ops_rule_migrated"
    grant_alert_ops_rule = (
        db.query(SystemConfig).filter(SystemConfig.key == ops_rule_key).first() is None
    )
    for role in roles:
        if role.name == "admin":
            if role.permissions != full:
                role.permissions = full
                db.add(role)
                changed += 1
            continue
        # 所有非 admin 角色（含系统内置 analyst / viewer）统一走迁移：
        # 升级后首个启动补新增动作并清理旧键，后续启动保留管理员对系统角色的显式调整
        perms = role.permissions if isinstance(role.permissions, dict) else {}
        migrated = migrate_permissions(
            perms,
            grant_new_actions=grant_new_actions,
            grant_alert_ops_rule=grant_alert_ops_rule,
        )
        if migrated != perms:
            role.permissions = migrated
            db.add(role)
            changed += 1
    if grant_new_actions:
        db.add(SystemConfig(
            key=grant_key,
            value="1",
            description="权限矩阵导入/导出等细粒度动作已完成一次性升级迁移",
        ))
        changed += 1
    if grant_alert_ops_rule:
        db.add(SystemConfig(
            key=ops_rule_key,
            value="1",
            description="运营规则权限已沿用告警规则权限完成一次性升级迁移",
        ))
        changed += 1
    if changed:
        db.commit()
        logger.info("已同步 %d 个角色的权限模块（含资产发现）", changed)
    else:
        logger.info("角色权限模块已是最新，无需同步")


_DEFAULT_JWT_SECRET = "soar-dev-secret-change-me-in-production-please"
_DEFAULT_ADMIN_PASSWORD = "admin123"


def _check_security_config() -> None:
    """启动安全基线校验：生产环境禁止使用默认 JWT 密钥/管理员口令。

    - JWT_SECRET 为公开默认值时，攻击者可离线伪造 admin JWT 接管平台；
    - SEED_ADMIN_PASSWORD 为默认值时，部署即可用 admin/admin123 登录。
    APP_ENV=production 下任一命中即拒绝启动；dev 环境仅输出醒目警告。
    """
    is_prod = settings.APP_ENV.strip().lower() == "production"
    problems: list[str] = []
    if settings.JWT_SECRET == _DEFAULT_JWT_SECRET or len(settings.JWT_SECRET) < 32:
        problems.append(
            "JWT_SECRET 使用默认值或长度不足 32 字节，攻击者可伪造任意用户 token"
        )
    if settings.SEED_ADMIN_PASSWORD == _DEFAULT_ADMIN_PASSWORD:
        problems.append("SEED_ADMIN_PASSWORD 为默认弱口令 admin123")
    if not problems:
        return
    for p in problems:
        msg = f"安全基线校验失败: {p}"
        if is_prod:
            logger.critical(msg)
        else:
            logger.warning(msg + "（dev 环境放行，生产环境将拒绝启动）")
    if is_prod:
        raise RuntimeError(
            "生产环境安全基线不达标（默认 JWT_SECRET/管理员口令），"
            "请在 .env 配置强随机 JWT_SECRET（>=32 字节）与自定义 SEED_ADMIN_PASSWORD"
        )


@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用生命周期：启动时建表并种子数据。"""
    logger.info("SOAR API starting...")
    _check_security_config()
    try:
        _init_db()
    except Exception as exc:  # noqa: BLE001
        if settings.APP_ENV.strip().lower() == "production":
            raise
        # 开发环境：DB 未就绪时仍允许健康检查，但统一资产表缺失会 error 日志
        logger.warning("启动初始化失败（忽略，继续启动）: %s", exc)
    # 上次进程未完成的「同步中」占位已无在途请求，恢复为待同步（避免永久卡在同步中）
    try:
        from app.database import SessionLocal
        from app.models.workflow_ban import BanRecord

        _db = SessionLocal()
        try:
            _n = _db.query(BanRecord).filter(BanRecord.status == "syncing").update(
                {"status": "pending_sync"}, synchronize_session=False,
            )
            _db.commit()
            if _n:
                logger.info("恢复上次未完成的封禁同步占位: %d 条", _n)
        finally:
            _db.close()
    except Exception as exc:  # noqa: BLE001
        logger.warning("恢复封禁同步占位失败（忽略）: %s", exc)
    # 恢复上次进程遗留的工单研判后台任务（pending / requery_pending）
    try:
        from app.core.ticket_enrichment import resume_pending_enrichments
        from app.database import SessionLocal

        _db = SessionLocal()
        try:
            resume_pending_enrichments(_db)
        finally:
            _db.close()
    except Exception as exc:  # noqa: BLE001
        logger.warning("恢复工单研判后台任务失败（忽略）: %s", exc)
    # 工单安全分析研判智能体幂等初始化（缺失自动创建、规则版本变化刷新提示词）
    try:
        from app.core.ticket_analyst.ensure import ensure_ticket_analyst_agent
        from app.database import SessionLocal

        _db = SessionLocal()
        try:
            ensure_ticket_analyst_agent(_db)
        finally:
            _db.close()
    except Exception as exc:  # noqa: BLE001
        logger.warning("工单安全分析研判智能体初始化失败（忽略，首次调用时惰性重试）: %s", exc)
    # IP 封禁研判智能体幂等初始化（缺失自动创建、提示词版本变化刷新）
    try:
        from app.core.ban_analyst.ensure import ensure_ban_analyst_agent
        from app.database import SessionLocal

        _db = SessionLocal()
        try:
            ensure_ban_analyst_agent(_db)
        finally:
            _db.close()
    except Exception as exc:  # noqa: BLE001
        logger.warning("IP 封禁研判智能体初始化失败（忽略，首次调用时惰性重试）: %s", exc)
    # 告警综合分析智能体（安全GPT分析）幂等初始化 + 一次性停用旧「仅分析」规则
    # （仅在告警综合分析自动触发开启时执行，每个库只执行一次）
    try:
        from app.core.alert_analyst.ensure import ensure_alert_analyst_agent
        from app.database import SessionLocal
        from app.workflow.trigger import disable_legacy_analysis_rule

        _db = SessionLocal()
        try:
            ensure_alert_analyst_agent(_db)
            disable_legacy_analysis_rule(_db)
        finally:
            _db.close()
    except Exception as exc:  # noqa: BLE001
        logger.warning("告警综合分析智能体初始化失败（忽略，首次调用时惰性重试）: %s", exc)
    # 推送系统更新通知（版本变化时广播到通知中心）
    try:
        from app.core.changelog import notify_system_update
        from app.database import SessionLocal

        db = SessionLocal()
        try:
            notify_system_update(db)
        finally:
            db.close()
    except Exception as exc:  # noqa: BLE001
        logger.warning("更新通知推送失败（忽略）: %s", exc)
    # 定时备份由 Celery Beat 每分钟触发 scan_backup_schedule，不在 API 进程内启动线程
    # 启动模型健康检查调度器（每 5 分钟探测所有启用的配置）
    try:
        from app.core.model_health_scheduler import start_health_scheduler

        start_health_scheduler()
    except Exception as exc:  # noqa: BLE001
        logger.warning("模型健康检查调度器启动失败（忽略）: %s", exc)
    # 启动系统资源告警调度器（每 60 秒检查 CPU/内存/磁盘）
    try:
        from app.core.system_alert_scheduler import start_system_alert_scheduler

        start_system_alert_scheduler()
    except Exception as exc:  # noqa: BLE001
        logger.warning("系统资源告警调度器启动失败（忽略）: %s", exc)
    # 启动解析模板成功率告警调度器（每 10 分钟检查，持续 24h 低于阈值生成告警+通知）
    try:
        from app.core.parse_rate_alert_scheduler import start_parse_rate_alert_scheduler

        start_parse_rate_alert_scheduler()
    except Exception as exc:  # noqa: BLE001
        logger.warning("解析模板成功率告警调度器启动失败（忽略）: %s", exc)
    # 启动封禁工作流：事件触发 worker（告警入库 → 规则匹配 → 实例执行）
    try:
        from app.workflow.trigger import start_trigger_worker

        start_trigger_worker()
    except Exception as exc:  # noqa: BLE001
        logger.warning("封禁工作流触发 worker 启动失败（忽略）: %s", exc)
    # 启动封禁工作流定时任务（到期自动解封 / 审批超时自动驳回，每分钟扫描）
    try:
        from app.workflow.unban_scheduler import start_unban_scheduler

        start_unban_scheduler()
    except Exception as exc:  # noqa: BLE001
        logger.warning("到期解封/审批超时调度器启动失败（忽略）: %s", exc)
    # 大屏 Redis 快照 + 日汇总：随 backend 刷新（Beat 可选，见 DASHBOARD_BACKEND_REFRESH）
    try:
        from app.core.dashboard_refresh_scheduler import start_dashboard_refresh_scheduler

        start_dashboard_refresh_scheduler()
    except Exception as exc:  # noqa: BLE001
        logger.warning("大屏/日汇总内嵌调度启动失败（忽略）: %s", exc)
    # 启动设备日志接收管理器（被动接入：启动 syslog/kafka 监听 + 接收健康检查）
    try:
        from app.core.log_receiver_manager import start_log_receiver_manager

        start_log_receiver_manager()
    except Exception as exc:  # noqa: BLE001
        logger.warning("日志接收管理器启动失败（忽略）: %s", exc)
    # 启动设备后台健康检查心跳（周期探测启用设备并刷新连接状态）
    try:
        from app.devices.heartbeat import start_device_heartbeat

        start_device_heartbeat()
    except Exception as exc:  # noqa: BLE001
        logger.warning("设备心跳健康检查启动失败（忽略）: %s", exc)
    # 启动通知 WebSocket 实时推送（Redis Pub/Sub 订阅 → 在线用户 WS 连接；
    # 失败不影响通知入库，前端保留轮询兜底）
    try:
        from app.core.notification_ws import start_notification_ws_listener

        start_notification_ws_listener()
    except Exception as exc:  # noqa: BLE001
        logger.warning("通知 WebSocket 订阅启动失败（忽略，轮询兜底）: %s", exc)
    # 启动安博通全局白名单后台同步（每 5 秒全量拉取，供白名单管理与封禁预检）
    try:
        from app.core.anbotong_whitelist import start_anbotong_whitelist_sync

        start_anbotong_whitelist_sync()
    except Exception as exc:  # noqa: BLE001
        logger.warning("安博通白名单同步线程启动失败（忽略）: %s", exc)
    # 启动事件循环看门狗（单进程后端卡死时打印线程栈并退出，由 Docker 自动拉起）
    # 必须放在启动任务全部完成之后：建表/迁移/种子耗时不应被判定为卡死
    try:
        from app.core.loop_watchdog import start_loop_watchdog

        start_loop_watchdog()
    except Exception as exc:  # noqa: BLE001
        logger.warning("事件循环看门狗启动失败（忽略）: %s", exc)
    # MCP Server 会话管理器（挂载的子应用不跑自己的 lifespan，必须由宿主进入）
    try:
        from app.mcp.server import server as mcp_server

        async with mcp_server.session_manager.run():
            yield
    except Exception as exc:  # noqa: BLE001
        logger.warning("MCP 会话管理器启动失败（MCP 不可用，平台其余功能不受影响）: %s", exc)
        yield
    # 停止通知 WebSocket 订阅协程
    try:
        from app.core.notification_ws import stop_notification_ws_listener

        stop_notification_ws_listener()
    except Exception as exc:  # noqa: BLE001
        logger.warning("通知 WebSocket 订阅停止失败（忽略）: %s", exc)


from app.core.changelog import CURRENT_VERSION  # noqa: E402

app = FastAPI(title="SOAR Platform API", version=CURRENT_VERSION, lifespan=lifespan)


# ============ 请求体校验异常中文化 ============
# FastAPI 在 Pydantic 校验失败时默认返回英文 422（如 "body.title: String should have at least 5 characters"）。
# 此处统一翻译为中文摘要，避免前端再展示给用户看技术性英文。
@app.exception_handler(RequestValidationError)
async def _validation_exception_handler(request, exc: RequestValidationError):  # noqa: ARG001
    detail = translate_validation_errors(exc.errors())
    return JSONResponse(status_code=422, content={"detail": detail, "code": "validation_error"})


# 报告中心统一错误码 → HTTP 状态码，前端按 code 做精确提示
_REPORT_ERROR_STATUS = {
    "TPL_NOT_FOUND": 404,
    "CFG_NOT_FOUND": 404,
    "RUN_NOT_FOUND": 404,
    "ARTIFACT_NOT_FOUND": 404,
    "PDF_UNAVAILABLE": 503,
    "CONFLICT": 409,
    "INVALID_STATE": 409,
    "FORBIDDEN": 403,
    "AI_NOT_CONFIGURED": 400,
    "AI_FAILED": 502,
    "AI_BAD_OUTPUT": 502,
}


@app.exception_handler(ReportError)
async def _report_exception_handler(request, exc: ReportError):  # noqa: ARG001
    return JSONResponse(
        status_code=_REPORT_ERROR_STATUS.get(exc.code, 400),
        content={"detail": exc.message, "code": exc.code, "extra": exc.detail},
    )


# ============ 跨系统文件接收统一错误响应 ============
from app.core.file_receive.errors import FileReceiveError  # noqa: E402


@app.exception_handler(FileReceiveError)
async def _file_receive_exception_handler(request, exc: FileReceiveError):
    """对外接口统一错误信封；管理端复用同一异常时也返回可读消息。"""
    import uuid

    trace_id = getattr(request.state, "fr_trace_id", None) or uuid.uuid4().hex[:16]
    request_id = getattr(request.state, "fr_request_id", None)
    request.state.fr_error_code = exc.code
    content = {
        "code": exc.code,
        "message": exc.message,
        "request_id": request_id,
        "trace_id": trace_id,
        "details": exc.details,
        "retryable": exc.retryable,
        "retry_after": exc.retry_after,
    }
    headers = {"X-Trace-Id": trace_id, "X-Contract-Version": "2026-11-01"}
    if exc.retry_after is not None:
        headers["Retry-After"] = str(exc.retry_after)
    if exc.http_status >= 500:
        logger.error("文件接收异常: code=%s path=%s", exc.code, request.url.path)
    else:
        logger.info("文件接收拒绝: code=%s path=%s", exc.code, request.url.path)
    return JSONResponse(status_code=exc.http_status, content=content, headers=headers)


# ============ 限流器（slowapi）============
# 限流器实例在 app.core.limiter 中定义（独立模块避免循环导入），
# 此处挂到 app.state 并注册异常处理器与中间件。
from app.core.limiter import limiter  # noqa: E402

app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
app.add_middleware(SlowAPIMiddleware)

# ============ CORS（P0-1 修复：白名单 + 关闭通配）============
# 解析 settings.CORS_ORIGINS（逗号分隔）为列表
_cors_origins = [o.strip() for o in settings.CORS_ORIGINS.split(",") if o.strip()]
logger.info("CORS 允许源: %s", _cors_origins)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ============ 全局审计中间件（记录用户所有写操作：模块+IP+结果）============
from app.core.audit import audit_middleware  # noqa: E402


@app.middleware("http")
async def _audit_middleware(request, call_next):
    """记录用户写操作到审计日志（操作者/模块/资源ID/IP/结果）。"""
    return await audit_middleware(request, call_next)


# ============ 开放 API 调用监控中间件（记录 /api/v1/open/* 全部调用）============
from app.core.open_api_auth import open_api_call_middleware  # noqa: E402


@app.middleware("http")
async def _open_api_call_middleware(request, call_next):
    """记录开放 API 网关调用日志（应用/资源/状态码/耗时/IP），含鉴权拒绝。"""
    return await open_api_call_middleware(request, call_next)


# ============ 文件接收对外接口访问日志（仅 /file-receive/open/*）============
from app.core.file_receive.access_log import file_receive_access_middleware  # noqa: E402


@app.middleware("http")
async def _file_receive_access_middleware(request, call_next):
    """记录文件接收对外接口调用（来源/状态码/错误码/耗时/字节数）。"""
    return await file_receive_access_middleware(request, call_next)

# 所有业务路由统一前缀 /api/v1
app.include_router(api_router, prefix="/api/v1")


# ============ 公开端点：版本号（供前端左下角显示，无需认证）============
@app.get("/api/v1/version")
def get_version():
    """返回当前系统版本号与平台名称（供前端左下角与页签显示）。"""
    from app.database import SessionLocal
    from app.models.system_config import SystemConfig
    db = SessionLocal()
    try:
        cfg = db.query(SystemConfig).filter(SystemConfig.key == "platform_name").first()
        platform_name = cfg.value if cfg else "SOAR 平台"
    finally:
        db.close()
    return {"version": CURRENT_VERSION, "platform_name": platform_name}


@app.get("/api/v1/health")
async def health_check():
    """轻量健康检查（不查库、不依赖线程池，供容器 healthcheck 使用）。

    事件循环卡死时本接口同样无响应，因此 Docker 会判为 unhealthy；
    配合进程级看门狗（自动退出）与 ``restart: unless-stopped`` 实现自愈。
    """
    return {"status": "ok", "alive": True}


@app.get("/api/v1/ready")
async def ready_check():
    """就绪探针：检查 DB 与 Redis 连通，任一不可用返回 503。

    供 K8s/编排系统做就绪判定（区别于轻量 /health 只探进程存活）。
    """
    from fastapi.responses import JSONResponse

    checks = {"db": False, "redis": False}
    try:
        from app.database import Session, SessionLocal
        from sqlalchemy import text as _text

        db = SessionLocal()
        try:
            db.execute(_text("SELECT 1"))
            checks["db"] = True
        finally:
            db.close()
    except Exception:
        pass
    try:
        from app.core.redis_client import get_redis

        checks["redis"] = get_redis().ping() is True
    except Exception:
        pass
    ok = all(checks.values())
    return JSONResponse(
        status_code=200 if ok else 503,
        content={"status": "ready" if ok else "not_ready", "checks": checks},
    )

# ============ WebSocket 端点：执行进度实时推送 ============
from fastapi import WebSocket as _WS  # noqa: E402
from app.core.ws_manager import ws_manager  # noqa: E402


@app.websocket("/ws/executions/{execution_id}")
async def ws_execution_progress(websocket: _WS, execution_id: int) -> None:
    """WebSocket 端点：客户端连接后订阅指定 execution_id 的执行进度。

    推送的消息类型：
    - ``{"type": "log", "node_id": "...", "level": "info", "message": "..."}``
    - ``{"type": "trace", "node_id": "...", "node_type": "...", "status": "success", ...}``
    - ``{"type": "status", "execution_id": N, "status": "success"/"failed"}``
    """
    from app.api.v1.ws import _authenticate, _extract_token

    token = _extract_token(websocket, websocket.query_params.get("token", ""))
    requested = websocket.headers.get("sec-websocket-protocol", "")
    subprotocol = "bearer" if requested else None
    if _authenticate(token) is None:
        await websocket.accept(subprotocol=subprotocol)
        await websocket.close(code=4401)
        return
    await ws_manager.connect(execution_id, websocket, subprotocol=subprotocol)
    try:
        # 保持连接，等待服务端推送；客户端也可发送心跳
        while True:
            await websocket.receive_text()
    except Exception:
        ws_manager.disconnect(execution_id, websocket)
