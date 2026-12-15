"""磁盘管控引擎：按模块自动清理历史日志与数据，防止磁盘写满。

清理规则（每个模块独立配置，互不影响）：
1. 按时间：删除「保留天数」之前的数据；
2. 按容量：模块占用超过「最大容量」时，从最早的数据开始向前覆盖；
3. 按磁盘阈值：全局磁盘使用率达到阈值时，各已启用模块按占用占比分摊释放量；
   模块也可单独设置阈值（模块占用 / 磁盘总容量）。阈值触发的清理以保留天数为下限：
   只删除早于保留期的数据，不删除保留期内的数据；仍不足以降到目标时提醒管理员
   处理受管控模块之外的占用。

配置项存于 SystemConfig（``disk.gov.*``），每次运行时读取，修改后无需重启即生效。
每次配置修改与实际清理都会写入操作审计日志（``resource_type = disk_governance``）。

空间口径：PostgreSQL 删除行后空间先在表内标记为可复用，文件系统占用不会立即下降。
引擎按「有效占用 = 物理占用 − 待回收空间」判断是否需要继续清理，避免因物理占用
未回落在后续轮次重复超额删除。
"""
import json
import logging
import math
import shutil
import threading
import time
from datetime import timedelta
from typing import NamedTuple, Optional

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.timezone import beijing_now
from app.models.system_config import SystemConfig

logger = logging.getLogger(__name__)

MB = 1024 * 1024
GB = 1024 ** 3
# 每批删除的行数：小批量提交，避免长事务与大量行锁
BATCH_ROWS = 5000
# 单次运行的时间预算（秒）：低于 Celery 软超时（300s），未完成部分留待下一轮
TIME_BUDGET_SECONDS = 200
# 磁盘占用率监听路径（数据库数据卷与备份卷所在分区）
DISK_MONITOR_PATH = "/"

AUDIT_RESOURCE = "disk_governance"
GLOBAL_KEY = "disk.gov.global"
MODULE_KEY = "disk.gov.module.%s"
STATE_KEY = "disk.gov.state.%s"
RUN_STATE_KEY = "disk.gov.state._last_run"
LOCK_KEY = "disk:gov:run_lock"

DEFAULT_GLOBAL = {"enabled": True, "disk_threshold_pct": 85, "target_pct": 80}
DEFAULT_MODULE = {"enabled": False, "retention_days": 30, "max_storage_mb": 0, "disk_threshold_pct": 0}

# 各配置项取值范围：(最小值, 最大值)
RANGES = {
    "retention_days": (0, 3650),
    "max_storage_mb": (0, 1048576),
    "disk_threshold_pct": (50, 99),
    "target_pct": (10, 98),
}
LABELS = {
    "enabled": "自动清理开关",
    "retention_days": "保留天数",
    "max_storage_mb": "最大容量",
    "disk_threshold_pct": "磁盘使用率阈值",
    "target_pct": "目标使用率",
}


class ModuleSpec(NamedTuple):
    """受管控的业务模块（一张主表 + 可选的级联子表）。"""

    key: str
    name: str
    table: str
    ts_column: str
    # (子表, 外键列)：删除主表行前先删除对应子表行
    children: tuple = ()
    # 与日志中心共用的保留天数配置键（两处界面读写同一份数据）
    retention_key: Optional[str] = None
    default_retention_days: int = 30


# 受管控模块注册表；retention_days=0 / max_storage_mb=0 / disk_threshold_pct=0 表示不启用该类规则
MODULES: dict[str, ModuleSpec] = {}
for _spec in (
    ModuleSpec("device_receive_logs", "设备原始日志", "device_receive_logs", "received_at"),
    ModuleSpec("event_spine", "事件脊柱", "event_spine", "created_at"),
    ModuleSpec("parse_error_queue", "解析失败队列", "parse_error_queue", "created_at"),
    ModuleSpec("open_api_call_logs", "开放平台调用日志", "open_api_call_logs", "created_at"),
    ModuleSpec(
        "audit_logs", "操作审计日志", "audit_logs", "created_at",
        retention_key="log.audit_retention_days", default_retention_days=90,
    ),
    ModuleSpec(
        "executions", "工作流执行记录", "executions", "created_at",
        children=(("execution_logs", "execution_id"), ("execution_traces", "execution_id")),
        retention_key="log.executions_retention_days", default_retention_days=30,
    ),
    ModuleSpec(
        "execution_logs", "工作流执行日志", "execution_logs", "timestamp",
        retention_key="log.execution_logs_retention_days", default_retention_days=30,
    ),
    ModuleSpec(
        "model_call_logs", "模型调用日志", "model_call_logs", "created_at",
        retention_key="log.model_calls_retention_days", default_retention_days=7,
    ),
):
    MODULES[_spec.key] = _spec

_run_lock = threading.Lock()


# ============ 配置读写 ============

def _read_json(db: Session, key: str, default: dict) -> dict:
    cfg = db.query(SystemConfig).filter(SystemConfig.key == key).first()
    if not cfg or not cfg.value:
        return dict(default)
    try:
        data = json.loads(cfg.value)
    except (TypeError, ValueError):
        return dict(default)
    merged = dict(default)
    if isinstance(data, dict):
        merged.update({k: v for k, v in data.items() if not default or k in default})
    return merged


def _write_json(db: Session, key: str, value: dict, description: str) -> None:
    cfg = db.query(SystemConfig).filter(SystemConfig.key == key).first()
    raw = json.dumps(value, ensure_ascii=False)
    if cfg:
        cfg.value = raw
    else:
        db.add(SystemConfig(key=key, value=raw, description=description))


def _to_int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _to_bool(value) -> bool:
    return str(value).strip().lower() in ("true", "1", "yes", "on")


def get_global_config(db: Session) -> dict:
    return _read_json(db, GLOBAL_KEY, DEFAULT_GLOBAL)


def get_module_config(db: Session, key: str) -> dict:
    spec = MODULES[key]
    conf = _read_json(
        db, MODULE_KEY % key,
        {**DEFAULT_MODULE, "retention_days": spec.default_retention_days},
    )
    if spec.retention_key:
        # 保留天数以日志中心的配置为准
        row = db.query(SystemConfig).filter(SystemConfig.key == spec.retention_key).first()
        conf["retention_days"] = _to_int(row.value, spec.default_retention_days) if row else spec.default_retention_days
    return conf


def get_config(db: Session) -> dict:
    return {
        "global": get_global_config(db),
        "modules": {key: get_module_config(db, key) for key in MODULES},
    }


def _validate(field: str, value, lo: int, hi: int, label_prefix: str = "") -> int:
    label = f"{label_prefix}{LABELS[field]}"
    try:
        num = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{label}必须是整数")
    if num < lo or num > hi:
        raise ValueError(f"{label}需在 {lo}–{hi} 之间")
    return num


def update_config(
    db: Session,
    global_patch: Optional[dict] = None,
    module_patches: Optional[dict] = None,
) -> dict:
    """校验并保存磁盘管控配置，返回发生变化的项 ``{配置名: {from, to}}``。

    Raises:
        ValueError: 配置值非法（message 为可直接展示的中文提示）。
    """
    changes: dict = {}

    if global_patch:
        g = get_global_config(db)
        # 先校验再写入，避免部分保存
        if "disk_threshold_pct" in global_patch:
            global_patch["disk_threshold_pct"] = _validate(
                "disk_threshold_pct", global_patch["disk_threshold_pct"], *RANGES["disk_threshold_pct"])
        if "target_pct" in global_patch:
            global_patch["target_pct"] = _validate("target_pct", global_patch["target_pct"], *RANGES["target_pct"])
        threshold = global_patch.get("disk_threshold_pct", g["disk_threshold_pct"])
        target = global_patch.get("target_pct", g["target_pct"])
        if target >= threshold:
            raise ValueError("目标使用率必须小于磁盘使用率阈值")
        for field in ("enabled", "disk_threshold_pct", "target_pct"):
            if field not in global_patch:
                continue
            new = _to_bool(global_patch[field]) if field == "enabled" else global_patch[field]
            if new != g[field]:
                changes[f"global.{field}"] = {"from": g[field], "to": new}
            g[field] = new
        _write_json(db, GLOBAL_KEY, g, "磁盘管控-全局配置")

    for key, patch in (module_patches or {}).items():
        if key not in MODULES:
            raise ValueError(f"未知的管控模块：{key}")
        spec = MODULES[key]
        if not isinstance(patch, dict):
            raise ValueError(f"模块「{spec.name}」的配置格式不正确")
        conf = get_module_config(db, key)
        # 保留天数范围：与日志中心共用的模块沿用其 7–365 天限制
        lo, hi = RANGES["retention_days"]
        if spec.retention_key:
            lo, hi = 7, 365
        # 模块磁盘阈值填写 0 表示不单独限制，因此下限为 0（全局阈值仍为 50–99）
        for field, (f_lo, f_hi) in (("retention_days", (lo, hi)), ("max_storage_mb", RANGES["max_storage_mb"]),
                                    ("disk_threshold_pct", (0, 99))):
            if field in patch:
                patch[field] = _validate(field, patch[field], f_lo, f_hi, f"{spec.name}·")
        for field in ("enabled", "retention_days", "max_storage_mb", "disk_threshold_pct"):
            if field not in patch:
                continue
            new = _to_bool(patch[field]) if field == "enabled" else patch[field]
            if new != conf[field]:
                changes[f"{key}.{field}"] = {"from": conf[field], "to": new}
            conf[field] = new
        # 与日志中心共用的保留天数写回同一配置键
        if spec.retention_key and "retention_days" in patch:
            row = db.query(SystemConfig).filter(SystemConfig.key == spec.retention_key).first()
            if row:
                row.value = str(conf["retention_days"])
            else:
                db.add(SystemConfig(key=spec.retention_key, value=str(conf["retention_days"]),
                                    description="日志保留天数"))
            stored = {k: v for k, v in conf.items() if k != "retention_days"}
        else:
            stored = conf
        _write_json(db, MODULE_KEY % key, stored, f"磁盘管控-{spec.name}")

    db.commit()
    return changes


# ============ 测量 ============

def measure_disk() -> dict:
    """磁盘占用（数据卷所在分区）。"""
    usage = shutil.disk_usage(DISK_MONITOR_PATH)
    return {
        "total_bytes": usage.total,
        "used_bytes": usage.used,
        "free_bytes": usage.free,
        "percent": round(usage.used / usage.total * 100, 1) if usage.total else 0.0,
        "path": DISK_MONITOR_PATH,
    }


def _measure_tables(db: Session, tables: list[str]) -> dict[str, dict]:
    """各主表的物理占用（含索引 / TOAST）与估算行数（统计信息，不做全表 count）。"""
    if not tables:
        return {}
    rows = db.execute(
        text(
            "SELECT c.relname, pg_total_relation_size(c.oid), "
            "GREATEST(COALESCE(s.n_live_tup, 0), COALESCE(c.reltuples, 0)) "
            "FROM pg_class c LEFT JOIN pg_stat_user_tables s ON s.relid = c.oid "
            "WHERE c.relkind = 'r' AND c.relname = ANY(:tables)"
        ),
        {"tables": tables},
    ).fetchall()
    return {name: {"bytes": int(size or 0), "est_rows": float(rows_) or 0.0} for name, size, rows_ in rows}


def _oldest_at(db: Session, spec: ModuleSpec) -> Optional[str]:
    row = db.execute(text(f"SELECT min({spec.ts_column}) FROM {spec.table}")).fetchone()
    return row[0].isoformat() if row and row[0] else None


def _decayed_pending(pending: float, baseline: float, measured: float) -> float:
    """按物理占用相对上次基线的变化，折减「待回收空间」。

    物理占用增长说明已回收空间被新数据占用或写入了新页；物理占用下降说明空间已真正
    归还文件系统。两种情况待回收量都相应减少。
    """
    if measured <= 0:
        return 0.0
    delta = measured - baseline if baseline else 0.0
    return max(0.0, min(pending - abs(delta), measured))


def _capacity_boundary(min_id: int, max_id: int, est_rows: float, rows_needed: int) -> int:
    """按主键大致连续的假设，估算「最早 N 行」对应的主键上界。"""
    span = max_id - min_id + 1
    if est_rows <= 0 or rows_needed >= est_rows:
        return max_id
    return min_id + math.ceil(rows_needed * span / est_rows) - 1


def _expired_bytes(db: Session, spec: ModuleSpec, cutoff, bytes_per_row: float) -> float:
    """时间列早于 cutoff 的行的估算占用：以 cutoff 为下限清理时最多只能释放这些。"""
    rows = db.execute(
        text(f"SELECT count(*) FROM {spec.table} WHERE {spec.ts_column} < :cutoff"),
        {"cutoff": cutoff},
    ).scalar()
    return int(rows or 0) * bytes_per_row


def _delete_oldest(
    db: Session,
    spec: ModuleSpec,
    *,
    cutoff=None,
    need_bytes: Optional[float] = None,
    bytes_per_row: float = 0.0,
    est_rows: float = 0.0,
    deadline: float,
) -> tuple[int, float, int]:
    """从最早的数据开始分批删除，返回 (删除行数, 估算释放字节数, 未完成标记)。

    - ``cutoff``：删除时间列早于该时间的全部数据；
    - ``need_bytes``：从最早的行开始删除，直到估算释放量达到该值。
    未完成标记：0=已完成，1=达到时间预算，2=数据已全部删除仍不足。
    """
    table = spec.table
    boundary = None
    if cutoff is None:
        min_id, max_id = db.execute(text(f"SELECT min(id), max(id) FROM {table}")).fetchone()
        if min_id is None or bytes_per_row <= 0:
            return 0, 0.0, 2
        boundary = _capacity_boundary(
            int(min_id), int(max_id), est_rows, math.ceil(need_bytes / bytes_per_row))

    deleted = 0
    last_id = 0
    incomplete = 0
    while True:
        conds = ["id > :last_id"]
        params: dict = {"last_id": last_id, "batch": BATCH_ROWS}
        if cutoff is not None:
            conds.append(f"{spec.ts_column} < :cutoff")
            params["cutoff"] = cutoff
        if boundary is not None:
            conds.append("id <= :boundary")
            params["boundary"] = boundary
        ids = [r[0] for r in db.execute(
            text(f"SELECT id FROM {table} WHERE {' AND '.join(conds)} ORDER BY id LIMIT :batch"), params)]
        if not ids:
            if boundary is not None and need_bytes and deleted * bytes_per_row < need_bytes:
                incomplete = 2
            break
        for child, fk in spec.children:
            db.execute(text(f"DELETE FROM {child} WHERE {fk} = ANY(:ids)"), {"ids": ids})
        deleted += db.execute(text(f"DELETE FROM {table} WHERE id = ANY(:ids)"), {"ids": ids}).rowcount
        db.commit()
        last_id = ids[-1]
        if need_bytes and deleted * bytes_per_row >= need_bytes:
            break
        if time.time() >= deadline:
            incomplete = 1
            break
    return deleted, deleted * bytes_per_row, incomplete


def _vacuum_later(tables: list[str]) -> None:
    """后台 VACUUM 被清理过的表，使已删除行的空间尽快可被复用（限速，不阻塞业务）。"""
    if not tables:
        return

    def _run() -> None:
        from app.database import engine

        try:
            conn = engine.connect().execution_options(isolation_level="AUTOCOMMIT")
            try:
                conn.execute(text("SET vacuum_cost_delay = 10"))
                conn.execute(text("SET vacuum_cost_limit = 200"))
                for table in tables:
                    conn.execute(text(f"VACUUM {table}"))
            finally:
                conn.close()
        except Exception as exc:  # noqa: BLE001
            logger.warning("磁盘管控后台 VACUUM 失败（忽略）: %s", exc)

    threading.Thread(target=_run, daemon=True, name="disk-governance-vacuum").start()


class _RunLock:
    """跨进程运行锁（Redis；不可用时退化为进程内锁），避免定时与手动触发并发清理。"""

    def __init__(self) -> None:
        self._kind: Optional[str] = None

    def __enter__(self) -> bool:
        try:
            from app.core.redis_client import get_redis

            if get_redis().set(LOCK_KEY, "1", nx=True, ex=290):
                self._kind = "redis"
                return True
            return False  # Redis 可用但锁已被其他任务持有
        except Exception as exc:  # noqa: BLE001
            logger.debug("磁盘管控 Redis 锁不可用，退化进程内锁: %s", exc)
        if _run_lock.acquire(blocking=False):
            self._kind = "local"
            return True
        return False

    def __exit__(self, *exc) -> None:
        if self._kind == "redis":
            try:
                from app.core.redis_client import get_redis

                get_redis().delete(LOCK_KEY)
            except Exception:  # noqa: BLE001
                pass
        elif self._kind == "local":
            _run_lock.release()
        self._kind = None


def write_audit(db: Session, operator: str, action: str, resource_id: Optional[str], detail: dict,
                ip_address: Optional[str] = None) -> None:
    """写一条磁盘管控操作日志（操作人 / 动作 / 模块 / 详情）。"""
    from app.core.audit import log_audit

    log_audit(db, username=operator, action=action, resource_type=AUDIT_RESOURCE,
              resource_id=resource_id, detail=detail, ip_address=ip_address)


def _notify_unmanaged_usage(db: Session, unmanaged_bytes: float, freeable_bytes: float,
                            disk: dict, global_cfg: dict) -> None:
    """全局磁盘缺口超出受管模块可清理量时提醒管理员（失败不阻断清理）。

    磁盘管控不会删除保留期内的数据，剩余占用需管理员自行处理。
    """
    content = (
        f"磁盘使用率 {disk['percent']}% 已达到阈值 {global_cfg['disk_threshold_pct']}%"
        f"（目标 {global_cfg['target_pct']}%）。受管控模块中超期的数据最多可释放 "
        f"{freeable_bytes / GB:.1f} GB，清理后仍有约 {unmanaged_bytes / GB:.1f} GB 无法降到目标，"
        "这部分占用来自受管控模块之外的数据（如备份文件、上传文件或其他程序）。"
        "磁盘管控不会删除保留期内的数据，请手动清理，或调整各模块的保留天数。"
    )
    logger.warning(
        "磁盘使用率超过阈值但受管数据可清理量不足: 可释放=%.0fMB, 缺口=%.0fMB",
        freeable_bytes / MB, unmanaged_bytes / MB,
    )
    try:
        from app.core.notification_dispatch import dispatch_notification

        dispatch_notification(
            db, event_type="system_alert", title="磁盘使用率超阈值，剩余占用需手动处理",
            content=content, related_type=AUDIT_RESOURCE, created_by="system",
        )
        db.commit()
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        logger.warning("磁盘管控提醒发送失败（忽略）: %s", exc)


# ============ 执行清理 ============

def run_enforcement(db: Session, *, trigger: str = "scheduled", only: Optional[str] = None,
                    operator: str = "system") -> dict:
    """执行一轮磁盘管控，返回各模块清理结果。

    Args:
        trigger: ``scheduled``（定时）/ ``config_change``（配置保存后）/ ``manual``（手动立即清理）。
        only: 仅处理该模块；手动触发时按该模块已配置的规则执行，不受启用开关限制。
        operator: 触发人（写入操作日志）。
    """
    with _RunLock() as acquired:
        if not acquired:
            return {"skipped": "running"}
        return _run(db, trigger=trigger, only=only, operator=operator)


def _run(db: Session, *, trigger: str, only: Optional[str], operator: str) -> dict:
    started = time.time()
    deadline = started + TIME_BUDGET_SECONDS
    manual = trigger == "manual"
    now = beijing_now()
    last_run = _read_json(db, RUN_STATE_KEY, {})

    cfg = get_config(db)
    global_cfg = cfg["global"]
    mod_cfg = cfg["modules"]
    disk = measure_disk()
    keys = [only] if only else list(MODULES)
    measured = _measure_tables(db, [MODULES[k].table for k in keys])

    entries = {}
    for key in keys:
        spec = MODULES[key]
        m = measured.get(spec.table) or {"bytes": 0, "est_rows": 0.0}
        state = _read_json(db, STATE_KEY % key, {})
        entries[key] = {
            "spec": spec,
            "bytes": m["bytes"],
            "rows": m["est_rows"],
            "pending": _decayed_pending(float(state.get("pending_bytes", 0)),
                                        float(state.get("baseline_bytes", 0)), m["bytes"]),
            "state": state,
            "had_state": bool(state),
            "deleted": 0,
            "released": 0.0,
            "reasons": [],
            "floor": None,
        }

    def active(key: str) -> bool:
        # 仅手动指定了单个模块时不受启用开关限制；未指定模块时只处理已启用的模块
        return (manual and only is not None) or (global_cfg["enabled"] and mod_cfg[key]["enabled"])

    def effective(entry: dict) -> float:
        # 本轮已清理的量同样计入待回收，避免第二轮重复要求释放
        return max(entry["bytes"] - entry["pending"] - entry["released"], 0.0)

    def under_floor(key: str, entry: dict) -> tuple:
        """模块的保留期下限（cutoff）及该时间之前数据的估算占用（按需统计一次）。"""
        if entry["floor"] is None:
            spec = entry["spec"]
            cutoff = now - timedelta(days=mod_cfg[key]["retention_days"] or spec.default_retention_days)
            entry["floor"] = (cutoff, _expired_bytes(db, spec, cutoff, entry["bytes"] / entry["rows"]))
        return entry["floor"]

    # ---- 第一轮：按保留天数清理 ----
    for key, entry in entries.items():
        days = mod_cfg[key]["retention_days"]
        if not days or not active(key) or time.time() >= deadline:
            continue
        cutoff = now - timedelta(days=days)
        bpr = entry["bytes"] / entry["rows"] if entry["rows"] else 0.0
        deleted, released, _ = _delete_oldest(
            db, entry["spec"], cutoff=cutoff, bytes_per_row=bpr, deadline=deadline)
        if deleted:
            entry["deleted"] += deleted
            entry["released"] += released
            entry["reasons"].append("retention")

    # ---- 第二轮：模块容量 / 模块阈值 / 全局磁盘阈值 ----
    global_need = 0.0
    if not only and global_cfg["enabled"] and global_cfg["disk_threshold_pct"]:
        effective_used = disk["used_bytes"] - sum(e["pending"] + e["released"] for e in entries.values())
        if effective_used / disk["total_bytes"] * 100 >= global_cfg["disk_threshold_pct"]:
            global_need = effective_used - disk["total_bytes"] * global_cfg["target_pct"] / 100
    # 仅启用的模块参与全局分摊
    total_effective = sum(effective(e) for key, e in entries.items() if e["rows"] > 0 and active(key))

    # 各启用模块按保留期下限实际可释放的总量（与全局缺口比较，判断剩余占用是否在受管数据内）
    freeable = 0.0
    for key, entry in entries.items():
        if entry["rows"] <= 0 or not active(key):
            continue
        eff = effective(entry)
        need, reason = 0.0, None
        conf = mod_cfg[key]
        capacity_need = 0.0
        if conf["max_storage_mb"] and eff > conf["max_storage_mb"] * MB:
            need, reason = eff - conf["max_storage_mb"] * MB, "capacity"
            capacity_need = need
        if conf["disk_threshold_pct"] and eff > disk["total_bytes"] * conf["disk_threshold_pct"] / 100:
            module_need = eff - disk["total_bytes"] * conf["disk_threshold_pct"] / 100
            if module_need > need:
                need, reason = module_need, "module_threshold"
        if global_need > 0 and total_effective > 0:
            share = global_need * eff / total_effective
            if share > need:
                need, reason = share, "global_threshold"
        cutoff = None
        if global_need > 0:
            freeable += under_floor(key, entry)[1]
        if reason != "capacity":
            # 阈值触发：只删除早于保留期的数据，清理量不超过这部分（未设置保留天数时
            # 取模块默认保留天数），避免整盘缺口把模块内的数据全部删除
            cutoff, deletable = under_floor(key, entry)
            need = min(need, deletable)
            if capacity_need > need:
                # 阈值可清理量小于容量规则要求的释放量：容量规则从最早的数据开始覆盖，
                # 不受保留期下限限制
                need, reason, cutoff = capacity_need, "capacity", None
        if need <= 0 or time.time() >= deadline:
            continue
        rows_left = entry["rows"] - entry["deleted"]
        deleted, released, incomplete = _delete_oldest(
            db, entry["spec"], cutoff=cutoff, need_bytes=need,
            bytes_per_row=entry["bytes"] / entry["rows"], est_rows=rows_left, deadline=deadline)
        if deleted:
            entry["deleted"] += deleted
            entry["released"] += released
            entry["reasons"].append(reason)

    # 全局缺口超过可释放总量：清理到此为止，剩余占用不在受管数据内
    unmanaged = max(global_need - freeable, 0.0)
    notified_on = last_run.get("unmanaged_notified_on")
    # 定时清理每 5 分钟一轮：同一情况每天至多提醒一次
    notify_unmanaged = unmanaged > 0 and notified_on != now.date().isoformat()

    # ---- 保存运行态并记录操作日志 ----
    touched = []
    for key, entry in entries.items():
        state = entry["state"]
        state["pending_bytes"] = entry["pending"] + entry["released"]
        state["baseline_bytes"] = entry["bytes"]
        if entry["deleted"]:
            state.update({
                "last_cleanup_at": beijing_now().isoformat(),
                "last_deleted": entry["deleted"],
                "last_reason": "+".join(entry["reasons"]),
                "last_released_mb": round(entry["released"] / MB, 2),
            })
            touched.append(entry["spec"].table)
        # 无待回收空间且从未清理过的模块不落运行态，避免每轮空写
        if entry["deleted"] or state["pending_bytes"] or entry["had_state"]:
            _write_json(db, STATE_KEY % key, state, "磁盘管控-模块运行态")
    timed_out = time.time() >= deadline
    _write_json(db, RUN_STATE_KEY, {
        "last_run_at": beijing_now().isoformat(),
        "last_trigger": trigger,
        "last_operator": operator,
        "disk_percent": disk["percent"],
        "global_threshold_triggered": global_need > 0,
        "unmanaged_mb": round(unmanaged / MB, 2),
        # 最近一次提醒「剩余占用不在受管数据内」的日期（用于每天至多提醒一次）
        "unmanaged_notified_on": now.date().isoformat() if notify_unmanaged else notified_on,
        "timed_out": timed_out,
    }, "磁盘管控-最近一次运行")
    db.commit()

    for key, entry in entries.items():
        if not entry["deleted"]:
            continue
        write_audit(db, operator, "cleanup", key, {
            "module": entry["spec"].name,
            "trigger": trigger,
            "reason": "+".join(entry["reasons"]),
            "deleted_rows": entry["deleted"],
            "released_mb": round(entry["released"] / MB, 2),
        })

    if notify_unmanaged:
        _notify_unmanaged_usage(db, unmanaged, freeable, disk, global_cfg)

    _vacuum_later(touched)

    return {
        "trigger": trigger,
        "timed_out": timed_out,
        "duration_seconds": round(time.time() - started, 2),
        "disk": disk,
        "global_threshold_triggered": global_need > 0,
        "unmanaged_mb": round(unmanaged / MB, 2),
        "modules": {
            key: {
                "deleted_rows": entry["deleted"],
                "released_mb": round(entry["released"] / MB, 2),
                "reason": "+".join(entry["reasons"]),
            }
            for key, entry in entries.items()
        },
    }


# ============ 状态与预估 ============

def preview_module(db: Session, key: str) -> dict:
    """预估某模块按当前保留天数会清理多少数据（只统计，不删除）。"""
    spec = MODULES[key]
    conf = get_module_config(db, key)
    cutoff = beijing_now() - timedelta(days=conf["retention_days"])
    m = _measure_tables(db, [spec.table]).get(spec.table) or {"bytes": 0, "est_rows": 0.0}
    expired_rows = 0
    if conf["retention_days"]:
        expired_rows = db.execute(
            text(f"SELECT count(*) FROM {spec.table} WHERE {spec.ts_column} < :cutoff"), {"cutoff": cutoff}).scalar()
    bytes_per_row = m["bytes"] / m["est_rows"] if m["est_rows"] else 0.0
    return {
        "key": key,
        "retention_days": conf["retention_days"],
        "cutoff": cutoff.isoformat(),
        "expired_rows": int(expired_rows or 0),
        "estimated_bytes": int(expired_rows * bytes_per_row),
    }


def build_status(db: Session) -> dict:
    """磁盘管控面板数据：全局配置、磁盘占用、各模块占用与运行态、最近一次运行。"""
    cfg = get_config(db)
    disk = measure_disk()
    measured = _measure_tables(db, [spec.table for spec in MODULES.values()])
    modules = []
    for key, spec in MODULES.items():
        m = measured.get(spec.table) or {"bytes": 0, "est_rows": 0.0}
        state = _read_json(db, STATE_KEY % key, {})
        pending = _decayed_pending(float(state.get("pending_bytes", 0)),
                                   float(state.get("baseline_bytes", 0)), m["bytes"])
        modules.append({
            "key": key,
            "name": spec.name,
            "table": spec.table,
            "config": cfg["modules"][key],
            "storage_bytes": m["bytes"],
            "pending_bytes": pending,
            "effective_bytes": max(m["bytes"] - pending, 0),
            "est_rows": int(m["est_rows"]),
            "oldest_at": _oldest_at(db, spec),
            "last_cleanup_at": state.get("last_cleanup_at"),
            "last_deleted": state.get("last_deleted", 0),
            "last_reason": state.get("last_reason", ""),
            "shared_retention": bool(spec.retention_key),
        })
    return {
        "global": cfg["global"],
        "disk": disk,
        "modules": modules,
        "last_run": _read_json(db, RUN_STATE_KEY, {}),
    }
