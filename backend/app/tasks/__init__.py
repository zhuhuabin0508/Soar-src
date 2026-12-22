"""Celery 任务包。

导入此包时会自动注册 :func:`execute_workflow` 与工单超时扫描任务。
"""
from app.tasks.workflow_tasks import execute_workflow
from app.tasks.ticket_tasks import scan_ticket_timeouts
from app.tasks.ticket_device_tasks import execute_ticket_device_run
from app.tasks.ticket_pause_tasks import scan_ticket_pauses
from app.tasks.dashboard_cache_tasks import refresh_dashboard_cache
from app.tasks.daily_stats_tasks import rollup_daily_stats
from app.tasks.report_tasks import execute_report_run, scan_report_schedules
from app.tasks.file_receive_tasks import cleanup_file_receive, scan_file_receive_alerts
# 资产发现：Excel 静默导入 / 青藤天擎异步同步（Worker 启动时需注册任务名）
from app.tasks.govcloud_import_tasks import import_govcloud_excel_task
from app.tasks.govcloud_sync_tasks import (
    sync_qingteng_hosts_task,
    sync_tianqing_endpoints_task,
)
from app.tasks.tool_health_tasks import check_tool_health
from app.tasks.tool_eval_tasks import run_tool_evals
from app.tasks.foeye3_asset_tasks import sync_foeye3_assets
from app.tasks.xdr_taxonomy_tasks import enrich_xdr_threat_taxonomy
from app.tasks.xdr_related_log_tasks import enrich_xdr_alert_context, fetch_alert_related_log
from app.tasks.alert_analysis_tasks import analyze_alert_comprehensive
from app.tasks.alert_correction_tasks import process_alert_correction_turn
from app.tasks.backup_tasks import scan_backup_schedule
from app.tasks.disk_governance_tasks import disk_governance_check
from app.tasks.approval_timeout_tasks import check_approval_timeouts
from app.tasks.workflow_schedule_tasks import execute_scheduled_workflow, scan_workflow_schedules

__all__ = [
    "execute_workflow",
    "scan_ticket_timeouts",
    "execute_ticket_device_run",
    "scan_ticket_pauses",
    "refresh_dashboard_cache",
    "rollup_daily_stats",
    "execute_report_run",
    "scan_report_schedules",
    "cleanup_file_receive",
    "scan_file_receive_alerts",
    "import_govcloud_excel_task",
    "sync_qingteng_hosts_task",
    "sync_tianqing_endpoints_task",
    "check_tool_health",
    "run_tool_evals",
    "sync_foeye3_assets",
    "enrich_xdr_threat_taxonomy",
    "enrich_xdr_alert_context",
    "fetch_alert_related_log",
    "analyze_alert_comprehensive",
    "process_alert_correction_turn",
    "scan_backup_schedule",
    "disk_governance_check",
    "check_approval_timeouts",
    "scan_workflow_schedules",
    "execute_scheduled_workflow",
]
