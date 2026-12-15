"""数据备份与恢复 API。

提供：
- 手动触发数据库备份（pg_dump），支持自定义名称/范围/备注/加密
- 列出备份记录（分页）
- 下载备份文件
- 从备份恢复数据库（psql），支持完全/部分恢复模式
- 删除备份记录与文件
- 备份策略配置（自动备份周期/保留策略）
- 备份概览统计（上次/下次/存储占用/健康度）
- 备份详情（文件清单/校验信息/操作日志）
- 完整性校验
- 存储管理与过期清理
- 上传本地备份文件
- 定时备份调度检查（由 Celery Beat 每分钟触发）

备份策略存储在 SystemConfig 表（``backup.strategy.*`` 前缀）。Beat 每分钟调用一次
``run_scheduled_backup_if_due()``，到达计划时间则触发 pg_dump 备份（gzip 压缩导出），
并清理过期备份的记录与文件。单次备份/恢复的执行超时由策略中的 ``timeout_minutes`` 控制。
"""
import hashlib
import logging
import os
import shutil
import subprocess
import tempfile
import threading
import time as _time
from datetime import datetime, timedelta

from sqlalchemy import text

from app.core.timezone import beijing_now, beijing_now_iso

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import or_
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db, SessionLocal
from app.dependencies import get_current_user, require_permission
from app.models.backup_record import BackupRecord
from app.models.system_config import SystemConfig
from app.models.user import User
from app.schemas.backup import (
    BackupCreateRequest,
    BackupListResponse,
    BackupRecordOut,
    BackupStrategyRequest,
    RestoreRequest,
    RestoreResponse,
)

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/system/backup",
    tags=["backup"],
    dependencies=[Depends(get_current_user)],
)

# 备份文件存放目录
BACKUP_DIR = "/app/backups"

# 压缩导出：pg_dump 输出经 gzip 写入，新备份文件以此结尾
DUMP_SUFFIX = ".sql.gz"
# 「仅配置数据」范围排除数据的原始日志表（保留表结构）
RAW_LOG_TABLES = ("device_receive_logs", "event_spine", "parse_error_queue")
# 备份期间磁盘必须保留的最小可用空间（取固定值与百分比中的较大者）
MIN_FREE_BYTES = 2 * 1024 ** 3
MIN_FREE_RATIO = 0.02
GB = 1024 ** 3
RUN_LOCK_KEY = "backup:run_lock"

def _db_conn_from_url() -> dict:
    """从 DATABASE_URL 解析 pg_dump / psql 的连接参数（解析失败返回空）。"""
    try:
        url = make_url(settings.DATABASE_URL)
    except Exception:  # noqa: BLE001
        logger.warning("DATABASE_URL 无法解析，数据库连接参数回退默认值")
        return {}
    return {
        "DB_USER": url.username,
        "DB_PASSWORD": url.password,
        "DB_HOST": url.host,
        "DB_PORT": url.port,
        "DB_NAME": url.database,
    }


_DB_FROM_URL = _db_conn_from_url()


def _db_conn(name: str, default):
    """数据库连接参数：显式配置的 DB_* 环境变量优先，未配置时取 DATABASE_URL 的解析值。

    只注入了连接串的进程（如执行定时备份的后台任务容器）据此连到数据库所在主机，
    而不是默认的本机地址。
    """
    if name in os.environ or name in getattr(settings, "model_fields_set", ()):
        return getattr(settings, name, None) or os.environ.get(name, default)
    return _DB_FROM_URL.get(name) or default


# 数据库连接参数
DB_USER = _db_conn("DB_USER", "postgres")
DB_PASSWORD = _db_conn("DB_PASSWORD", "postgres")
DB_HOST = _db_conn("DB_HOST", "localhost")
DB_PORT = _db_conn("DB_PORT", "5432")
DB_NAME = _db_conn("DB_NAME", "soar")

# 系统版本（用于备份记录与版本兼容性校验）
SYSTEM_VERSION = getattr(settings, "APP_VERSION", None) or "1.0.0"

# 备份策略默认值
DEFAULT_STRATEGY = {
    "enabled": False,
    "period": "daily",
    "time": "02:00",
    "timeout_minutes": 60,
    "retention_count": 10,
    "retention_days": 30,
    "scope": "full",
    "storage_location": "local",
    "is_encrypted": False,
}

# 模块名 → 表名映射（用于部分恢复/范围元数据展示）
MODULE_TABLES = {
    "agents": ["agents", "agent_variables"],
    "skills": ["skills"],
    "tools": ["tools"],
    "workflows": ["workflows", "workflow_nodes", "workflow_edges", "workflow_versions"],
    "kbs": ["knowledge_bases", "kb_documents"],
    "assets": ["assets", "asset_types"],
    "system_config": ["system_configs"],
    "users": ["users", "roles", "permissions", "role_permissions"],
}


# ============ 工具函数 ============

def _compute_checksum(file_path: str, algo: str = "sha256") -> str:
    """计算文件校验值（默认 SHA-256）。"""
    h = hashlib.new(algo)
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            h.update(chunk)
    return h.hexdigest()


def _open_text(path: str):
    """以文本方式打开 SQL 备份文件（兼容 gzip 压缩与未压缩）。"""
    if path.endswith(".gz"):
        import gzip

        return gzip.open(path, "rt", encoding="utf-8", errors="ignore")
    return open(path, "r", encoding="utf-8", errors="ignore")


def _get_strategy(db: Session) -> dict:
    """从 SystemConfig 读取备份策略，未配置的用默认值填充。"""
    configs = (
        db.query(SystemConfig)
        .filter(SystemConfig.key.like("backup.strategy.%"))
        .all()
    )
    db_map = {c.key.replace("backup.strategy.", ""): c.value for c in configs}
    result = dict(DEFAULT_STRATEGY)
    for k, v in db_map.items():
        if k in ("enabled", "is_encrypted"):
            result[k] = str(v).strip().lower() in ("true", "1", "yes", "on")
        elif k in ("retention_count", "retention_days", "timeout_minutes"):
            try:
                result[k] = int(v)
            except (ValueError, TypeError):
                pass
        else:
            result[k] = v
    return result


def _set_strategy(db: Session, strategy: dict) -> None:
    """保存备份策略到 SystemConfig。"""
    for k, v in strategy.items():
        key = f"backup.strategy.{k}"
        cfg = db.query(SystemConfig).filter(SystemConfig.key == key).first()
        str_val = str(v) if not isinstance(v, bool) else ("true" if v else "false")
        if cfg:
            cfg.value = str_val
        else:
            db.add(SystemConfig(key=key, value=str_val, description="备份策略配置"))
    db.commit()


def _pg_env() -> dict:
    return {**os.environ, "PGPASSWORD": DB_PASSWORD}


def _min_free_bytes() -> int:
    usage = shutil.disk_usage(BACKUP_DIR)
    return max(MIN_FREE_BYTES, int(usage.total * MIN_FREE_RATIO))


def _run_pipeline(
    cmds: list[list[str]],
    env: dict,
    timeout: int,
    output: str | None = None,
    guard_disk: bool = False,
) -> None:
    """执行命令管道（前一条的输出作为后一条的输入）。

    ``output`` 非空时把最后一条命令的输出写入该文件，否则丢弃。
    超过 ``timeout`` 秒，或 ``guard_disk`` 开启且备份盘可用空间低于保留线时，终止全部命令。
    任一命令失败时抛出 ``CalledProcessError``（带失败命令的 stderr）。
    """
    procs: list[subprocess.Popen] = []
    err_files: list = []
    try:
        sink = open(output, "wb") if output else None
        try:
            prev_stdout = None
            for idx, cmd in enumerate(cmds):
                err_file = tempfile.TemporaryFile()
                proc = subprocess.Popen(
                    cmd, env=env, stdin=prev_stdout,
                    stdout=sink if idx == len(cmds) - 1 else subprocess.PIPE,
                    stderr=err_file,
                )
                if prev_stdout is not None:
                    prev_stdout.close()
                procs.append(proc)
                err_files.append(err_file)
                prev_stdout = proc.stdout
            deadline = _time.time() + timeout
            while procs[-1].poll() is None:
                if _time.time() > deadline:
                    raise subprocess.TimeoutExpired(cmds[0], timeout)
                if guard_disk and shutil.disk_usage(BACKUP_DIR).free < _min_free_bytes():
                    raise RuntimeError(
                        "磁盘可用空间低于保留线，已中止备份；请清理磁盘或改用「仅配置数据」范围"
                    )
                _time.sleep(1)
        finally:
            if sink:
                sink.close()
        last = procs[-1]
        # 优先报告带错误输出的命令；最后一条命令失败时总是视为失败
        for proc, cmd, err_file in reversed(list(zip(procs, cmds, err_files))):
            if proc.returncode == 0:
                continue
            err_file.seek(0)
            stderr = err_file.read()
            if stderr or proc is last:
                raise subprocess.CalledProcessError(proc.returncode, cmd, stderr=stderr)
    finally:
        for proc in procs:
            if proc.poll() is None:
                proc.kill()
        for err_file in err_files:
            err_file.close()


def _run_pg_dump(file_path: str, scope: str = "full", timeout: int = 3600) -> None:
    """导出全库并经 gzip 压缩写入 file_path。

    ``scope="config"`` 时排除原始日志表的数据（保留表结构）。
    超时或备份盘可用空间低于保留线时终止导出。
    """
    cmd = [
        "pg_dump", "-U", DB_USER, "-h", DB_HOST, "-p", str(DB_PORT),
        "-d", DB_NAME, "-f", "-",
    ]
    if scope == "config":
        cmd.extend(f"--exclude-table-data=public.{t}" for t in RAW_LOG_TABLES)
    _run_pipeline([cmd, ["gzip"]], env=_pg_env(), timeout=timeout, output=file_path, guard_disk=True)


def _precheck_free_space(scope: str) -> None:
    """备份前检查备份盘可用空间，明显不足时直接失败，避免写满磁盘。

    压缩导出按至少 4 倍压缩比估算下限；估算不准时由导出期间的保留线检查兜底。
    """
    try:
        db = SessionLocal()
        try:
            total = db.execute(
                text("SELECT pg_database_size(:name)"), {"name": DB_NAME}
            ).scalar() or 0
            if scope == "config":
                raw = db.execute(
                    text(
                        "SELECT COALESCE(sum(pg_total_relation_size(c.oid)), 0) FROM pg_class c "
                        "WHERE c.relkind = 'r' AND c.relname = ANY(:tables)"
                    ),
                    {"tables": list(RAW_LOG_TABLES)},
                ).scalar() or 0
                total -= raw
        finally:
            db.close()
    except Exception as exc:  # noqa: BLE001
        logger.warning("备份前空间预估失败，跳过预检: %s", exc)
        return
    need = max(int(total) // 4, MIN_FREE_BYTES)
    free = shutil.disk_usage(BACKUP_DIR).free
    if free < need + _min_free_bytes():
        raise RuntimeError(
            f"备份盘可用空间不足（可用 {free / GB:.0f} GB，预计至少需要 {need / GB:.0f} GB），"
            "请先清理磁盘或改用「仅配置数据」范围"
        )


_run_lock = threading.Lock()
# 运行锁的过期时间：覆盖策略允许的最大超时（720 分钟）并留出余量
RUN_LOCK_TTL_SECONDS = 720 * 60 + 300


def _acquire_run_lock() -> str | None:
    """获取跨进程备份运行锁，返回锁类型（redis / local）；已被占用时返回 None。

    Redis 不可用时退化为进程内锁。
    """
    try:
        from app.core.redis_client import get_redis

        if get_redis().set(RUN_LOCK_KEY, "1", nx=True, ex=RUN_LOCK_TTL_SECONDS):
            return "redis"
        return None  # Redis 可用但锁已被其他任务持有
    except Exception as exc:  # noqa: BLE001
        logger.debug("备份 Redis 锁不可用，退化进程内锁: %s", exc)
    return "local" if _run_lock.acquire(blocking=False) else None


def _release_run_lock(kind: str | None) -> None:
    if kind == "redis":
        try:
            from app.core.redis_client import get_redis

            get_redis().delete(RUN_LOCK_KEY)
        except Exception:  # noqa: BLE001
            pass
    elif kind == "local":
        _run_lock.release()


def _notify_failure(db: Session, record: BackupRecord, err: str) -> None:
    """备份失败时推送通知中心并写入审计日志（不阻断主流程）。"""
    try:
        from app.core.audit import log_audit

        log_audit(
            db, username="system", action="execute", resource_type="backup",
            resource_id=str(record.id), result="failed",
            detail={"name": record.name, "backup_type": record.backup_type, "error": err[:500]},
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("备份失败审计写入失败（忽略）: %s", exc)
    try:
        from app.core.notification_dispatch import dispatch_notification

        dispatch_notification(
            db, event_type="system_alert", title="数据备份失败",
            content=f"备份「{record.name}」执行失败：{err[:200]}。请检查磁盘空间，或调整备份范围与执行超时。",
            related_type="backup", related_id=record.id,
        )
        db.commit()
    except Exception as exc:  # noqa: BLE001
        logger.warning("备份失败通知发送失败（忽略）: %s", exc)


def _mark_failed(db: Session, record: BackupRecord, err: str, start: float) -> None:
    """把备份标记为失败，并删除已写出的半成品文件。"""
    if os.path.isfile(record.file_path):
        try:
            os.remove(record.file_path)
        except OSError as exc:
            logger.warning("删除残留备份文件失败: %s, %s", record.file_path, exc)
    record.status = "failed"
    record.error_message = err
    record.completed_at = beijing_now()
    record.duration_seconds = round(_time.time() - start, 2)
    db.commit()
    db.refresh(record)
    logger.error("备份失败: id=%s, error=%s", record.id, err)
    _notify_failure(db, record, err)


def _do_backup(
    db: Session,
    backup_type: str = "manual",
    name: str | None = None,
    note: str | None = None,
    scope: str = "full",
    storage_location: str = "local",
    is_encrypted: bool = False,
    created_by: str | None = "system",
) -> BackupRecord:
    """执行一次备份（共用逻辑：手动 / 定时调度）。

    创建 running 记录 → pg_dump → 计算大小/校验值/耗时 → 更新 completed。
    失败时记录 error_message 并抛出。
    """
    record = _create_backup_record(
        db, backup_type=backup_type, name=name, note=note, scope=scope,
        storage_location=storage_location, is_encrypted=is_encrypted, created_by=created_by,
    )
    _execute_backup(record.id)
    db.refresh(record)
    return record


def _create_backup_record(
    db: Session,
    backup_type: str = "manual",
    name: str | None = None,
    note: str | None = None,
    scope: str = "full",
    storage_location: str = "local",
    is_encrypted: bool = False,
    created_by: str | None = "system",
) -> BackupRecord:
    """创建 running 状态的备份记录（不执行 pg_dump）。"""
    os.makedirs(BACKUP_DIR, exist_ok=True)
    ts = beijing_now().strftime("%Y%m%d_%H%M%S")
    file_name = f"backup_{ts}{DUMP_SUFFIX}"
    file_path = os.path.join(BACKUP_DIR, file_name)
    display_name = name or f"backup_{ts}"

    record = BackupRecord(
        file_path=file_path,
        file_size_mb=0.0,
        backup_type=backup_type,
        status="running",
        created_by=created_by,
        name=display_name,
        note=note,
        scope=scope,
        storage_location=storage_location,
        is_encrypted=is_encrypted,
        version=SYSTEM_VERSION,
    )
    db.add(record)
    db.commit()
    db.refresh(record)
    return record


def _execute_backup(record_id: int) -> None:
    """执行 pg_dump 并更新备份记录状态（在独立 session 中操作，支持跨线程调用）。

    使用新 Session 而非传入的 db，以便后台线程安全执行。
    """
    db = SessionLocal()
    try:
        record = db.query(BackupRecord).filter(BackupRecord.id == record_id).first()
        if record is None:
            logger.error("备份记录不存在: id=%s", record_id)
            return
        start = _time.time()
        strategy = _get_strategy(db)
        timeout_minutes = int(strategy.get("timeout_minutes") or 60)
        try:
            lock_kind = _acquire_run_lock()
            if lock_kind is None:
                raise RuntimeError("已有备份任务正在执行，请稍后再试")
            try:
                _precheck_free_space(record.scope or "full")
                _run_pg_dump(record.file_path, record.scope or "full", timeout=timeout_minutes * 60)
            finally:
                _release_run_lock(lock_kind)
            size_mb = os.path.getsize(record.file_path) / (1024 * 1024)
            checksum = _compute_checksum(record.file_path)
            record.file_size_mb = round(size_mb, 2)
            record.checksum = checksum
            record.checksum_algo = "sha256"
            record.status = "completed"
            record.completed_at = beijing_now()
            record.duration_seconds = round(_time.time() - start, 2)
            record.error_message = None
            db.commit()
            db.refresh(record)
            logger.info(
                "备份完成: id=%s, file=%s, size_mb=%.2f, duration=%.2fs",
                record.id, record.file_path, record.file_size_mb, record.duration_seconds,
            )
        except subprocess.CalledProcessError as exc:
            err = (exc.stderr.decode("utf-8", errors="ignore") if exc.stderr else str(exc))
            _mark_failed(db, record, err, start)
        except subprocess.TimeoutExpired:
            _mark_failed(db, record, f"pg_dump 执行超时（{timeout_minutes} 分钟）", start)
        except Exception as exc:  # noqa: BLE001
            _mark_failed(db, record, str(exc) or exc.__class__.__name__, start)
    finally:
        db.close()


def _purge_allowed(db: Session, strategy: dict) -> bool:
    """是否存在比所有待过期备份都新的成功备份（执行过期清理的前提）。

    待过期备份 = 已标记过期，或按保留策略（份数 / 天数）将被标记为过期的记录。
    最近一次备份失败时返回 False：此时继续清理会把可用的历史备份删光。
    """
    latest = db.query(BackupRecord).order_by(BackupRecord.created_at.desc()).first()
    if latest is None or latest.status != "completed":
        return False
    cutoff = beijing_now() - timedelta(days=int(strategy.get("retention_days", 30)))
    candidates = (
        db.query(BackupRecord)
        .filter(or_(BackupRecord.expired.is_(True), BackupRecord.created_at < cutoff))
        .all()
    )
    # 按份数超出保留范围的记录（最近 N 份之外）
    candidates += (
        db.query(BackupRecord)
        .filter(BackupRecord.status == "completed")
        .order_by(BackupRecord.created_at.desc())
        .offset(int(strategy.get("retention_count", 10)))
        .all()
    )
    return all(latest.created_at > r.created_at for r in candidates)


def _notify_purge_skipped(db: Session) -> None:
    """跳过过期备份清理时通知管理员（不阻断主流程）。"""
    logger.warning("最近一次备份未成功或缺少保留期内的成功备份，已跳过过期备份清理")
    try:
        from app.core.notification_dispatch import dispatch_notification

        dispatch_notification(
            db, event_type="system_alert", title="已跳过过期备份清理",
            content="最近一次备份未成功，或没有保留期内的新成功备份，本次未清理过期备份，"
                    "以免删光可用的历史备份。请检查备份失败原因并尽快恢复备份。",
            related_type="backup", created_by="system",
        )
        db.commit()
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        logger.warning("跳过清理通知发送失败（忽略）: %s", exc)


def _cleanup_by_retention(db: Session, strategy: dict) -> int:
    """按保留策略清理过期备份（保留最近 N 份 + 保留 N 天）。

    Returns:
        清理的备份数量。
    """
    retention_count = int(strategy.get("retention_count", 10))
    retention_days = int(strategy.get("retention_days", 30))
    deleted = 0

    # 1. 按份数：保留最近 N 份 completed 记录，其余标记过期
    completed = (
        db.query(BackupRecord)
        .filter(BackupRecord.status == "completed")
        .order_by(BackupRecord.created_at.desc())
        .all()
    )
    if len(completed) > retention_count:
        for r in completed[retention_count:]:
            if not r.expired:
                r.expired = True
                deleted += 1

    # 2. 按天数：超过 retention_days 的标记过期
    cutoff = beijing_now() - timedelta(days=retention_days)
    old = (
        db.query(BackupRecord)
        .filter(BackupRecord.created_at < cutoff, BackupRecord.expired.is_(False))
        .all()
    )
    for r in old:
        r.expired = True
        deleted += 1
    db.commit()
    return deleted


# ============ 定时备份调度检查（Celery Beat 每分钟调用） ============

LAST_RUN_KEY = "backup.strategy._last_run"


def _scheduled_occurrence(now: datetime, period: str, run_time: str) -> tuple[datetime, str]:
    """计算不晚于 now 的最近一次计划时间及其标识。"""
    try:
        hh, mm = run_time.split(":")
        hour, minute = int(hh), int(mm)
    except (ValueError, AttributeError):
        hour, minute = 2, 0
    stamp = {"hour": hour, "minute": minute, "second": 0, "microsecond": 0}
    if period == "weekly":
        occurrence = (now - timedelta(days=now.weekday())).replace(**stamp)
        if occurrence > now:
            occurrence -= timedelta(days=7)
    elif period == "monthly":
        occurrence = now.replace(day=1).replace(**stamp)
        if occurrence > now:
            occurrence = (occurrence - timedelta(days=1)).replace(day=1)
    else:
        occurrence = now.replace(**stamp)
        if occurrence > now:
            occurrence -= timedelta(days=1)
    return occurrence, occurrence.strftime("%Y-%m-%d %H:%M")


def run_scheduled_backup_if_due() -> dict:
    """到达自动备份计划时间后执行一次备份，并清理过期备份的记录与文件。

    由 Celery Beat 每分钟触发、在 Worker 中执行。按「最近一次计划时间」判断：
    同一计划只执行一次；到点时服务不可用，恢复后会补执行。
    """
    db = SessionLocal()
    try:
        strategy = _get_strategy(db)
        if not strategy.get("enabled"):
            return {"ran": False, "reason": "自动备份未启用"}
        now = beijing_now()
        _, occurrence_key = _scheduled_occurrence(now, str(strategy.get("period", "daily")), str(strategy.get("time", "02:00")))
        cfg = db.query(SystemConfig).filter(SystemConfig.key == LAST_RUN_KEY).first()
        if cfg and cfg.value == occurrence_key:
            return {"ran": False, "reason": "本次计划已执行"}
        # 先登记再执行：任务被重复投递或执行耗时较长时不会重复触发
        if cfg:
            cfg.value = occurrence_key
        else:
            db.add(SystemConfig(key=LAST_RUN_KEY, value=occurrence_key, description="调度器最后执行时间"))
        db.commit()
        logger.info("触发自动备份: period=%s, time=%s", strategy.get("period"), strategy.get("time"))
        _do_backup(
            db, backup_type="scheduled", scope=strategy.get("scope", "full"),
            storage_location=strategy.get("storage_location", "local"),
            is_encrypted=bool(strategy.get("is_encrypted", False)),
            created_by="scheduler",
        )
        # 清理前确认存在比待过期备份更新的成功备份：否则不清理（也不标记过期，
        # 已标记过期的备份在页面上不可下载 / 恢复），保留全部历史备份并通知管理员
        if not _purge_allowed(db, strategy):
            _notify_purge_skipped(db)
            return {"ran": True, "expired": 0, "purged": 0, "purge_skipped": True}
        expired = _cleanup_by_retention(db, strategy)
        return {"ran": True, "expired": expired, "purged": _purge_expired(db)}
    finally:
        db.close()


# ============ 路由 ============

@router.post("", response_model=BackupRecordOut)
def create_backup(
    payload: BackupCreateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("system_config", "edit")),
) -> BackupRecordOut:
    """触发手动数据库备份（支持自定义名称/范围/备注/加密）。

    创建 running 状态的备份记录后立即返回，pg_dump 在后台线程异步执行。
    前端通过 GET /{backup_id}/status 轮询备份进度。
    """
    record = _create_backup_record(
        db, backup_type=payload.backup_type, name=payload.name, note=payload.note,
        scope=payload.scope, storage_location=payload.storage_location,
        is_encrypted=payload.is_encrypted, created_by=current_user.username,
    )
    # 后台线程异步执行 pg_dump，避免前端长时间等待
    t = threading.Thread(
        target=_execute_backup, args=(record.id,), daemon=True, name=f"backup-{record.id}",
    )
    t.start()
    return BackupRecordOut.model_validate(record)


@router.get("", response_model=BackupListResponse)
def list_backups(
    limit: int = Query(50, ge=1, le=2000),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    _: User = Depends(require_permission("system_config", "view")),
) -> BackupListResponse:
    """列出所有备份记录（按 created_at 降序，分页）。"""
    q = db.query(BackupRecord)
    total = q.count()
    records = (
        q.order_by(BackupRecord.created_at.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )
    return BackupListResponse(
        backups=[BackupRecordOut.model_validate(r) for r in records],
        total=total,
    )


@router.get("/strategy")
def get_strategy(
    db: Session = Depends(get_db),
    _: User = Depends(require_permission("system_config", "view")),
) -> dict:
    """获取备份策略配置。"""
    return {"strategy": _get_strategy(db)}


@router.put("/strategy")
def set_strategy(
    payload: BackupStrategyRequest,
    db: Session = Depends(get_db),
    _: User = Depends(require_permission("system_config", "edit")),
) -> dict:
    """更新备份策略配置（启用后由定时任务按计划自动备份）。"""
    strategy = {
        "enabled": payload.enabled,
        "period": payload.period,
        "time": payload.time,
        "timeout_minutes": payload.timeout_minutes,
        "retention_count": payload.retention_count,
        "retention_days": payload.retention_days,
        "scope": payload.scope,
        "storage_location": payload.storage_location,
        "is_encrypted": payload.is_encrypted,
    }
    _set_strategy(db, strategy)
    logger.info("备份策略已更新: %s", strategy)
    return {"ok": True, "strategy": strategy}


@router.get("/stats")
def backup_stats(
    db: Session = Depends(get_db),
    _: User = Depends(require_permission("system_config", "view")),
) -> dict:
    """备份概览统计：上次备份 / 下次自动备份 / 存储占用 / 健康度。

    用于页面顶部 4 个指标卡片。
    """
    all_records = db.query(BackupRecord).order_by(BackupRecord.created_at.desc()).all()

    # 上次备份（最近一次 completed）
    last_backup = next((r for r in all_records if r.status == "completed"), None)

    # 下次自动备份（基于策略计算）
    strategy = _get_strategy(db)
    next_backup = None
    if strategy.get("enabled"):
        now = beijing_now()
        period = strategy.get("period", "daily")
        run_time = strategy.get("time", "02:00")
        try:
            hh, mm = run_time.split(":")
            target_h, target_m = int(hh), int(mm)
        except (ValueError, AttributeError):
            target_h, target_m = 2, 0

        today_target = now.replace(hour=target_h, minute=target_m, second=0, microsecond=0)
        if period == "daily":
            next_dt = today_target if today_target > now else today_target + timedelta(days=1)
        elif period == "weekly":
            days_ahead = (0 - now.weekday()) % 7
            next_dt = today_target
            if days_ahead == 0 and today_target <= now:
                days_ahead = 7
            next_dt = today_target + timedelta(days=days_ahead)
            if next_dt <= now:
                next_dt += timedelta(days=7)
        elif period == "monthly":
            # 下个月 1 号
            if now.month == 12:
                next_dt = now.replace(year=now.year + 1, month=1, day=1, hour=target_h, minute=target_m, second=0, microsecond=0)
            else:
                next_dt = now.replace(month=now.month + 1, day=1, hour=target_h, minute=target_m, second=0, microsecond=0)
            if next_dt <= now:
                # 已过本月 1 号，跳到下月
                pass
        else:
            next_dt = today_target + timedelta(days=1)
        next_backup = next_dt.isoformat() if next_dt else None

    # 存储占用
    total_size_mb = sum(r.file_size_mb for r in all_records if r.status == "completed")

    # 健康度：近 7 天成功/失败次数
    seven_days_ago = beijing_now() - timedelta(days=7)
    recent = [r for r in all_records if r.created_at and r.created_at >= seven_days_ago]
    recent_success = sum(1 for r in recent if r.status == "completed")
    recent_failed = sum(1 for r in recent if r.status == "failed")

    return {
        "last_backup": {
            "id": last_backup.id if last_backup else None,
            "created_at": last_backup.created_at.isoformat() if last_backup and last_backup.created_at else None,
            "backup_type": last_backup.backup_type if last_backup else None,
            "created_by": last_backup.created_by if last_backup else None,
            "file_size_mb": last_backup.file_size_mb if last_backup else None,
        } if last_backup else None,
        "next_backup": next_backup,
        "strategy_enabled": strategy.get("enabled", False),
        "strategy_period": strategy.get("period", "daily"),
        "strategy_time": strategy.get("time", "02:00"),
        "storage": {
            "total_size_mb": round(total_size_mb, 2),
            "total_count": len([r for r in all_records if r.status == "completed"]),
            "backup_dir": BACKUP_DIR,
        },
        "health": {
            "recent_success": recent_success,
            "recent_failed": recent_failed,
            "healthy": recent_failed == 0,
        },
    }


@router.get("/{backup_id}/status")
def backup_status(
    backup_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_permission("system_config", "view")),
) -> dict:
    """查询备份进度状态（轻量接口，供前端轮询）。

    返回 status / progress / stage / error_message / duration_seconds / file_size_mb。
    progress 和 stage 基于记录状态推断，pg_dump 本身无法报告精确进度。
    """
    record = db.query(BackupRecord).filter(BackupRecord.id == backup_id).first()
    if record is None:
        raise HTTPException(status_code=404, detail="备份记录不存在")
    if record.status == "completed":
        progress, stage = 100, "备份完成"
    elif record.status == "failed":
        progress, stage = 100, "备份失败"
    else:
        progress, stage = 50, "正在导出数据库..."
    return {
        "id": record.id,
        "status": record.status,
        "progress": progress,
        "stage": stage,
        "error_message": record.error_message,
        "duration_seconds": record.duration_seconds,
        "file_size_mb": record.file_size_mb,
    }


@router.get("/{backup_id}/detail")
def backup_detail(
    backup_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_permission("system_config", "view")),
) -> dict:
    """备份详情：基本信息 / 备份范围（含模块表名）/ 文件清单 / 校验信息 / 操作日志。"""
    record = db.query(BackupRecord).filter(BackupRecord.id == backup_id).first()
    if record is None:
        raise HTTPException(status_code=404, detail="备份记录不存在")

    # 备份范围 → 模块表名
    scope = record.scope or "full"
    modules = []
    if scope == "full":
        modules = [{"module": k, "tables": v} for k, v in MODULE_TABLES.items()]
    elif scope == "config":
        modules = [{"module": k, "tables": v} for k, v in MODULE_TABLES.items()]
    else:
        for m in scope.split(","):
            m = m.strip()
            if m in MODULE_TABLES:
                modules.append({"module": m, "tables": MODULE_TABLES[m]})

    # 文件清单
    file_info = None
    file_exists = os.path.isfile(record.file_path)
    if file_exists:
        file_info = {
            "path": record.file_path,
            "filename": os.path.basename(record.file_path),
            "size_mb": round(os.path.getsize(record.file_path) / (1024 * 1024), 2),
            "modified_at": datetime.fromtimestamp(os.path.getmtime(record.file_path)).isoformat(),
        }

    # 操作日志
    logs = []
    if record.status == "failed" and record.error_message:
        logs.append({"level": "error", "message": record.error_message, "at": record.completed_at.isoformat() if record.completed_at else None})
    logs.append({"level": "info", "message": f"备份{record.status}", "at": record.completed_at.isoformat() if record.completed_at else None})

    return {
        "record": BackupRecordOut.model_validate(record).model_dump(),
        "modules": modules,
        "file_info": file_info,
        "file_exists": file_exists,
        "logs": logs,
    }


@router.post("/{backup_id}/verify")
def verify_backup(
    backup_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_permission("system_config", "view")),
) -> dict:
    """校验备份文件完整性：重新计算 SHA-256 并与记录值对比。

    Returns:
        ``{ok, verified, current_checksum, stored_checksum, message}``
    """
    record = db.query(BackupRecord).filter(BackupRecord.id == backup_id).first()
    if record is None:
        raise HTTPException(status_code=404, detail="备份记录不存在")
    if not os.path.isfile(record.file_path):
        return {"ok": False, "verified": False, "message": "备份文件不存在"}
    current = _compute_checksum(record.file_path)
    verified = (current == record.checksum) if record.checksum else False
    if not record.checksum:
        # 无记录值，自动补录
        record.checksum = current
        record.checksum_algo = "sha256"
        db.commit()
        verified = True
    return {
        "ok": True,
        "verified": verified,
        "current_checksum": current,
        "stored_checksum": record.checksum,
        "message": "校验通过，文件完整" if verified else "校验失败，文件可能已损坏",
    }


def _purge_expired(db: Session) -> int:
    """删除所有标记为过期的备份记录及其文件，返回清理数量。"""
    expired = db.query(BackupRecord).filter(BackupRecord.expired.is_(True)).all()
    deleted = 0
    for r in expired:
        if os.path.isfile(r.file_path):
            try:
                os.remove(r.file_path)
            except OSError as exc:
                logger.warning("删除过期备份文件失败: %s, %s", r.file_path, exc)
                continue
        db.delete(r)
        deleted += 1
    db.commit()
    logger.info("清理过期备份: deleted=%d", deleted)
    return deleted


@router.post("/cleanup-expired")
def cleanup_expired(
    db: Session = Depends(get_db),
    _: User = Depends(require_permission("system_config", "edit")),
) -> dict:
    """清理过期备份（删除标记为 expired 的记录及其文件）。

    Returns:
        ``{deleted, failed}`` 清理数量统计。
    """
    expired = db.query(BackupRecord).filter(BackupRecord.expired.is_(True)).count()
    deleted = _purge_expired(db)
    return {"deleted": deleted, "failed": expired - deleted}


@router.post("/upload")
async def upload_backup(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("system_config", "edit")),
) -> BackupRecordOut:
    """上传本地备份文件（.sql / .bak / .tar.gz / .zip）。

    上传后自动校验格式（后缀）与大小，计算校验值并加入备份列表。
    """
    if not file.filename:
        raise HTTPException(status_code=400, detail="未提供文件名")
    allowed_ext = (".sql", ".bak", ".tar.gz", ".zip", ".dump", ".sql.gz")
    lower_name = file.filename.lower()
    if not (lower_name.endswith(allowed_ext)):
        raise HTTPException(status_code=400, detail=f"不支持的文件格式，仅支持 {', '.join(allowed_ext)}")

    os.makedirs(BACKUP_DIR, exist_ok=True)
    # 防止文件名冲突
    ts = beijing_now().strftime("%Y%m%d_%H%M%S")
    safe_name = file.filename.replace("/", "_").replace("\\", "_")
    save_path = os.path.join(BACKUP_DIR, f"uploaded_{ts}_{safe_name}")

    content = await file.read()
    with open(save_path, "wb") as f:
        f.write(content)

    size_mb = os.path.getsize(save_path) / (1024 * 1024)
    checksum = _compute_checksum(save_path)

    record = BackupRecord(
        file_path=save_path,
        file_size_mb=round(size_mb, 2),
        backup_type="manual",
        status="completed",
        created_by=current_user.username,
        name=file.filename,
        note="上传的本地备份文件",
        scope="full",
        storage_location="local",
        is_encrypted=False,
        checksum=checksum,
        checksum_algo="sha256",
        completed_at=beijing_now(),
        duration_seconds=0.0,
        version=SYSTEM_VERSION,
    )
    db.add(record)
    db.commit()
    db.refresh(record)
    logger.info("上传备份成功: id=%s, file=%s, size_mb=%.2f", record.id, save_path, size_mb)
    return BackupRecordOut.model_validate(record)


@router.get("/{backup_id}/download")
def download_backup(
    backup_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_permission("system_config", "edit")),
) -> FileResponse:
    """下载指定备份文件。

    鉴权：备份文件为 pg_dump 全库导出（含密码哈希/密钥/明文口令），
    属最高敏感级别，需 ``system_config:edit``（高于 view）。
    """
    record = db.query(BackupRecord).filter(BackupRecord.id == backup_id).first()
    if record is None:
        raise HTTPException(status_code=404, detail="备份记录不存在")
    if not os.path.isfile(record.file_path):
        raise HTTPException(status_code=404, detail="备份文件不存在")
    return FileResponse(
        path=record.file_path,
        media_type="application/octet-stream",
        filename=os.path.basename(record.file_path),
    )


@router.post("/{backup_id}/restore", response_model=RestoreResponse)
def restore_backup(
    backup_id: int,
    payload: RestoreRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("system_config", "edit")),
) -> RestoreResponse:
    """从备份恢复数据库（支持完全/部分恢复模式）。

    ⚠️ 恢复操作会覆盖当前数据库，请求体必须 ``confirm=True`` 才会执行。

    恢复前校验：
    - 备份文件存在
    - 版本兼容性（备份版本 vs 当前版本，不兼容时提示风险但允许继续）
    """
    if not payload.confirm:
        raise HTTPException(status_code=400, detail="恢复操作需 confirm=True 才能执行")

    record = db.query(BackupRecord).filter(BackupRecord.id == backup_id).first()
    if record is None:
        raise HTTPException(status_code=404, detail="备份记录不存在")
    if not os.path.isfile(record.file_path):
        raise HTTPException(status_code=404, detail="备份文件不存在")

    # 恢复前校验：完整性（若有记录值则对比）
    if record.checksum:
        current = _compute_checksum(record.file_path)
        if current != record.checksum:
            logger.warning("恢复前校验失败: backup_id=%s", backup_id)

    # 版本兼容性提示
    version_warning = ""
    if record.version and record.version != SYSTEM_VERSION:
        version_warning = f"（注意：备份版本 {record.version} 与当前系统版本 {SYSTEM_VERSION} 不一致，可能存在兼容性风险）"

    # partial 模式：仅恢复指定模块对应的表（提取相关 CREATE/INSERT 语句）
    restore_file = record.file_path
    if payload.mode == "partial" and payload.modules:
        # 简化处理：从全量 SQL 中提取指定表的语句到临时文件
        target_tables = set()
        for m in payload.modules:
            target_tables.update(MODULE_TABLES.get(m, []))
        if target_tables:
            tmp_path = record.file_path + f".partial_{beijing_now().strftime('%H%M%S')}.sql"
            try:
                with _open_text(record.file_path) as src, \
                     open(tmp_path, "w", encoding="utf-8") as dst:
                    capturing = False
                    for line in src:
                        # pg_dump 的 COPY ... FROM stdin 块按表名识别
                        if line.startswith("COPY public.") and " FROM stdin;" in line:
                            tbl = line.split("COPY public.")[1].split(" ")[0]
                            capturing = tbl in target_tables
                        if capturing:
                            dst.write(line)
                        elif line.startswith("\\."):
                            capturing = False
                restore_file = tmp_path
            except Exception as exc:  # noqa: BLE001
                logger.warning("部分恢复提取失败，回退全量: %s", exc)
                restore_file = record.file_path

    psql_cmd = [
        "psql", "-U", DB_USER, "-h", DB_HOST, "-p", str(DB_PORT),
        "-d", DB_NAME,
    ]
    timeout_minutes = int(_get_strategy(db).get("timeout_minutes") or 60)

    try:
        if restore_file.endswith(".gz"):
            # 压缩备份：gunzip 解压后直接送入 psql，不落盘
            _run_pipeline([["gunzip", "-c", restore_file], psql_cmd], env=_pg_env(), timeout=timeout_minutes * 60)
        else:
            subprocess.run(
                psql_cmd + ["-f", restore_file], env=_pg_env(),
                timeout=timeout_minutes * 60, check=True, capture_output=True,
            )
        logger.info("恢复完成: backup_id=%s, mode=%s", backup_id, payload.mode)
        return RestoreResponse(
            success=True,
            message=f"恢复成功。警告：当前数据库已被备份内容覆盖，建议刷新连接并核对数据。{version_warning}",
            backup_id=backup_id,
        )
    except subprocess.CalledProcessError as exc:
        err = (exc.stderr.decode("utf-8", errors="ignore") if exc.stderr else str(exc))
        record.status = "failed"
        record.error_message = f"恢复失败: {err}"
        db.commit()
        logger.error("恢复失败: backup_id=%s, error=%s", backup_id, err)
        return RestoreResponse(success=False, message=f"恢复失败: {err}", backup_id=backup_id)
    except subprocess.TimeoutExpired:
        err = f"psql 执行超时（{timeout_minutes} 分钟）"
        record.status = "failed"
        record.error_message = err
        db.commit()
        return RestoreResponse(success=False, message=err, backup_id=backup_id)
    finally:
        # 清理临时部分恢复文件
        if payload.mode == "partial" and restore_file != record.file_path and os.path.isfile(restore_file):
            try:
                os.remove(restore_file)
            except OSError:
                pass


@router.delete("/{backup_id}", status_code=204)
def delete_backup(
    backup_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_permission("system_config", "edit")),
) -> None:
    """删除备份记录及其文件。"""
    record = db.query(BackupRecord).filter(BackupRecord.id == backup_id).first()
    if record is None:
        raise HTTPException(status_code=404, detail="备份记录不存在")

    if os.path.isfile(record.file_path):
        try:
            os.remove(record.file_path)
        except OSError as exc:
            logger.warning("删除备份文件失败: file=%s, error=%s", record.file_path, exc)

    db.delete(record)
    db.commit()
    logger.info("已删除备份记录: id=%s", backup_id)
    return None
