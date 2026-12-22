"""Celery 应用实例与配置。

broker / backend 均指向 Redis，时区设置为 ``Asia/Shanghai``。
启动时会自动发现 ``app`` 包下的 ``tasks`` 模块。
"""
import logging

from celery import Celery

from app.config import settings

logger = logging.getLogger(__name__)

logger.info(
    "Creating Celery app: broker=%s, backend=%s",
    settings.CELERY_BROKER_URL,
    settings.CELERY_RESULT_BACKEND,
)

celery_app = Celery(
    "soar_platform",
    broker=settings.CELERY_BROKER_URL,
    backend=settings.CELERY_RESULT_BACKEND,
)

celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    timezone="Asia/Shanghai",
    enable_utc=True,
    worker_log_format="[%(asctime)s] [%(levelname)s] %(name)s: %(message)s",
    worker_task_log_format=(
        "[%(asctime)s] [%(levelname)s] [%(task_name)s(%(task_id)s)] %(message)s"
    ),
    # P0-5：任务超时保护，防止死循环节点或卡住的 AI 调用永久占用 worker
    # soft_time_limit：软超时（300s），抛 SoftTimeLimitExceeded，任务可捕获清理
    # time_limit：硬超时（360s），worker 强制终止任务
    task_soft_time_limit=300,
    task_time_limit=360,
    # 任务确认延迟到执行完成，worker 崩溃时任务会被重新投递
    task_acks_late=True,
    # worker 并发数（默认 4，可根据机器调整）
    worker_concurrency=4,
    # 预取策略：一次只预取 1 个任务，避免长任务时其他 worker 空闲
    worker_prefetch_multiplier=1,
    # 任务失败最大重试次数（0 = 不自动重试，由业务逻辑控制）
    task_default_max_retries=0,
    # 文件接收清理/告警走独立队列，避免与工单/报告任务互相阻塞
    task_routes={
        "cleanup_file_receive": {"queue": "file_receive"},
        "scan_file_receive_alerts": {"queue": "file_receive"},
    },
)

# ============================================================================
# Celery Beat 定时任务调度
# ============================================================================
# beat 服务通过 `celery -A app.core.celery_app beat` 启动（见 docker-compose.yml 的 beat-dev）。
# 每个条目：{"task-name": {"task": "celery_task_name", "schedule": crontab(...)}}
from celery.schedules import crontab  # noqa: E402

celery_app.conf.beat_schedule = {
    # 资产扫描任务已改为手动触发（通过 /assets/scan 接口），不再每小时定时执行
    # 工单节点停留超时扫描：检查进行中工单是否超过当前节点超时阈值并推送提醒
    "scan-ticket-timeouts": {
        "task": "scan_ticket_timeouts",
        "schedule": crontab(minute="*/5"),
    },
    # 工单暂停扫描：到期前提醒 + 到期自动恢复/升级/转办
    "scan-ticket-pauses": {
        "task": "scan_ticket_pauses",
        "schedule": crontab(minute="*/5"),
    },
    # 大屏 / 监控 Redis 快照（约 60s 一次，见 DASHBOARD_CACHE_*）
    "refresh-dashboard-cache": {
        "task": "refresh_dashboard_cache",
        "schedule": 60.0,
    },
    "rollup-daily-stats": {
        "task": "rollup_daily_stats",
        "schedule": crontab(minute="*/15"),
    },
    # 报告中心：每分钟检查已发布配置的 cron 是否到点
    "scan-report-schedules": {
        "task": "scan_report_schedules",
        "schedule": crontab(minute="*"),
    },
    # 文件接收：每分钟扫描成功率/磁盘/积压/签名异常并告警
    "scan-file-receive-alerts": {
        "task": "scan_file_receive_alerts",
        "schedule": 60.0,
    },
    # 文件接收：每 10 分钟清理过期会话、孤儿临时目录、无引用对象与旧访问日志
    "cleanup-file-receive": {
        "task": "cleanup_file_receive",
        "schedule": 600.0,
    },
    # XDR 威胁分类：每 2 分钟把近期仍为数字编码的告警批量翻译为中文
    "enrich-xdr-threat-taxonomy": {
        "task": "enrich_xdr_threat_taxonomy",
        "schedule": crontab(minute="*/2"),
    },
    "enrich-xdr-alert-context": {
        "task": "enrich_xdr_alert_context",
        "schedule": crontab(minute="1-59/2"),
    },
    # 告警综合分析：每 5 分钟回收超时仍停留在排队中/分析中的分析记录（置为失败）
    "sweep-stale-alert-analyses": {
        "task": "sweep_stale_alert_analyses",
        "schedule": crontab(minute="*/5"),
    },
    # 磁盘管控：每 5 分钟按各模块规则清理历史日志/数据（配置见系统设置-磁盘管控）
    "disk-governance-check": {
        "task": "disk_governance_check",
        "schedule": crontab(minute="*/5"),
    },
    # 定时备份：每分钟检查是否到达备份策略的计划时间
    "scan-backup-schedule": {
        "task": "scan_backup_schedule",
        "schedule": crontab(minute="*"),
    },
}

# 统一资产：多来源归集暂缓（UNIFIED_ASSET_ENABLED=false 时不注册夜间任务）
if settings.UNIFIED_ASSET_ENABLED:
    celery_app.conf.beat_schedule["nightly-unified-asset-reconcile"] = {
        "task": "reconcile_unified_assets",
        "schedule": crontab(hour=2, minute=30),
        "kwargs": {"trigger": "scheduled", "deactivate_missing_links": False},
    }

# 自动发现 app 包下的 tasks 模块（即 app.tasks）

# 治理：工具健康检查（15 分钟探测，连续失败自动下线/半开恢复）+ 定时评测（每天凌晨 2 点）
celery_app.conf.beat_schedule["check-tool-health"] = {
    "task": "check_tool_health",
    "schedule": crontab(minute="*/15"),
}
celery_app.conf.beat_schedule["run-tool-evals"] = {
    "task": "run_tool_evals",
    "schedule": crontab(hour=2, minute=0),
}
# 审批门：超时自动处理 / 升级（每 10 分钟扫描一次）
celery_app.conf.beat_schedule["check-approval-timeouts"] = {
    "task": "check_approval_timeouts",
    "schedule": crontab(minute="*/10"),
}

# 工作流定时触发：每分钟扫描已发布工作流里的 schedule_trigger 节点，到点派发执行
celery_app.conf.beat_schedule["scan-workflow-schedules"] = {
    "task": "scan_workflow_schedules",
    "schedule": crontab(minute="*"),
}

celery_app.autodiscover_tasks(["app"])

logger.info("Celery app configured and tasks autodiscovered")
