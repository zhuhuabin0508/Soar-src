"""数据模型汇总导出。

注册所有 ORM 模型，确保 ``Base.metadata.create_all`` 能发现全部表。
新增模型在此 import 即可完成注册。
"""
from app.models.agent import Agent
from app.models.agent_file import AgentFile
from app.models.alert_event import AlertEvent
from app.models.alert_handle_log import AlertHandleLog
from app.models.alert_related_log import AlertRelatedLog
from app.models.alert_agent_analysis import AlertAgentAnalysis
from app.models.alert_rule import AlertRule
from app.models.alert_rule_group import AlertRuleGroup
from app.models.alert_rule_hit import AlertRuleHit
from app.models.alert_ops_rule import AlertOpsRule
from app.models.alert_correction import (
    AlertCorrectionSession,
    AlertCorrectionTurn,
    AlertExperienceRule,
    AlertExperienceRuleHit,
)
from app.models.event_analysis import EventAnalysisRun, EventEvidence
from app.models.event_policy import EventPolicy, EventPolicyDecision
from app.models.event_spine import EventSpine
from app.models.normalization import NormalizationProof, NormalizationSample
from app.models.xdr_query import XdrQueryCursor
from app.models.anbotong_whitelist import AnbotongWhitelist
from app.models.asset import (
    Asset,
    AssetTypeTemplate,
    AssetCustomField,
    AssetChange,
    AssetTag,
    AssetIpInterval,
    AssetIpv6Interval,
)
from app.models.audit_log import AuditLog
from app.models.backup_record import BackupRecord
from app.models.banned_ip import BannedIP
from app.models.ban_hit_stat import BanHitStat
from app.models.ban_hit_daily import BanHitDaily
from app.models.chat_message import ChatMessage
from app.models.chat_session import ChatSession
from app.models.deliverable import ServiceCategory, Deliverable
from app.models.department_asset import DepartmentAsset
from app.models.asset_v7 import (
    ApiAsset,
    AssetApiEndpoint,
    AssetDiscoveryLink,
    AssetDiscoveryMark,
    AssetEntryDraft,
    AssetFieldChange,
    AssetImportBatch,
    AssetImportDeptBinding,
    AssetImportRow,
    AssetLifecycleOrder,
    AssetSourceSyncState,
    AssetSystemRel,
    AssetCategory,
    AssetTagDict,
    AssetTagRel,
    BusinessSubsystem,
    BusinessSystem,
    BusinessSystemAlias,
    NetworkSegment,
    NetworkSegmentSystem,
    ServerRoom,
)
from app.models.device import Device, DeviceAction
from app.models.device_template import DeviceTemplate, DeviceTemplateAction
from app.models.duty import (
    DutyMember,
    DutyRecord,
    DutyRotationCursor,
    DutyAdjustmentLog,
    DutyLeaveLog,
)
from app.models.execution import Execution
from app.models.execution_log import ExecutionLog
from app.models.execution_trace import ExecutionTrace
from app.models.feedback import Feedback, FeedbackHistory
from app.models.file_receive import (
    FileReceiveSource,
    FileReceiveObject,
    FileReceiveBizNoSequence,
    FileReceiveRecord,
    FileReceivePart,
    FileReceiveEvent,
    FileReceiveAccessLog,
)
from app.models.govcloud_asset import (
    GovCloudImportBatch,
    GovCloudCloudHost,
    GovCloudBareMetal,
    GovCloudNetwork,
    GovCloudElasticIP,
)
from app.models.ingestion_metric import IngestionMetric
from app.models.stats_daily import (
    StatsDailyExecution,
    StatsDailyExecutionDim,
    StatsDailyModelCall,
    StatsDailyModelCallDim,
)
from app.models.log_receiver import (
    DeviceReceiveLog,
    DeviceReceiveMetric,
    LogReceiver,
)
from app.models.jiaotu_asset_item import JiaotuAssetItem
from app.models.jiaotu_host import JiaotuHostAsset
from app.models.foeye3_host import Foeye3HostAsset
from app.models.foeye3_service import Foeye3ServiceAsset
from app.models.qingteng_host import QingtengHostAsset
from app.models.qingteng_component import QingtengComponentAsset
from app.models.qingteng_asset_item import QingtengAssetItem
from app.models.ip_library import (
    IpLibraryImportBatch,
    IpLibCloudCn,
    IpLibGeoCn,
    IpLibHkMo,
    IpLibHolderCn,
    IpLibOverseas,
)
from app.models.log_source_entry import LogSourceEntry
from app.models.lookup_list import LookupList, LookupListVersion
from app.models.ticket import (
    TicketGroup,
    TicketGroupMember,
    TicketFlow,
    TicketFlowVersion,
    Ticket,
    TicketNodeRecord,
    TicketDeviceRun,
    TicketPause,
)
from app.models.ticket_score import TicketScore, TicketScoreRuleVersion
from app.models.knowledge_base import KnowledgeBase, KnowledgeDocument, KnowledgeSegment
from app.models.llm_config import LLMConfig
from app.models.model_call_log import ModelCallLog
from app.models.notification import Notification
from app.models.notification_rule import NotificationRule
from app.models.open_api import OpenApiApp, OpenApiScope, OpenApiCallLog
from app.models.org_node import OrgNode, UserOrgGrant
from app.models.user_notification_pref import UserNotificationPref
from app.models.parse_error import ParseErrorQueue
from app.models.parse_strategy import ParseStrategy, ParseStrategyVersion
from app.models.resource_share import ResourceShare
from app.models.report import (
    ReportTemplate,
    ReportTemplateVersion,
    ReportConfig,
    ReportConfigVersion,
    ReportRun,
    ReportRunSource,
    ReportArtifact,
)
from app.models.role import Role
from app.models.skill import Skill
from app.models.system_config import SystemConfig
from app.models.tianqing_endpoint import TianqingEndpointAsset
from app.models.tianqing_software import TianqingSoftwareAsset
from app.models.std_asset import StdAssetComponent, StdAssetHost, StdAssetItem, StdAssetSurface
from app.models.unified_asset import (
    UnifiedAsset,
    UnifiedAssetLink,
    UnifiedAssetObservation,
)
from app.models.unified_asset_sync import (
    UnifiedAssetReconcileRun,
    UnifiedAssetSyncPolicy,
)
from app.models.tool import Tool
from app.models.tool_version import ToolVersion
from app.models.user import User
from app.models.workflow import Workflow
from app.models.workflow_version import WorkflowVersion
from app.models.workflow_ban import (
    WorkflowTriggerRule,
    WorkflowInstance,
    WorkflowNodeLog,
    ApprovalTicket,
    BanRecord,
    MonitorLog,
    AgentInvocationLog,
)

__all__ = [
    "Workflow",
    "WorkflowVersion",
    "Execution",
    "ExecutionTrace",
    "ExecutionLog",
    "LLMConfig",
    "ModelCallLog",
    "Tool",
    "ToolVersion",
    "Agent",
    "AgentFile",
    "Asset",
    "AssetTypeTemplate",
    "AssetCustomField",
    "AssetChange",
    "AssetTag",
    "DepartmentAsset",
    "AgentMemory",
    "KnowledgeBase",
    "KnowledgeDocument",
    "KnowledgeSegment",
    "User",
    "Role",
    "OrgNode",
    "UserOrgGrant",
    "Skill",
    "SystemConfig",
    "AuditLog",
    "BannedIP",
    "BanHitStat",
    "EventPolicy",
    "EventPolicyDecision",
    "EventSpine",
    "EventAnalysisRun",
    "EventEvidence",
    "NormalizationProof",
    "NormalizationSample",
    "XdrQueryCursor",

    "ChatMessage",
    "ChatSession",
    "Notification",
    "NotificationRule",
    "OpenApiApp",
    "OpenApiScope",
    "OpenApiCallLog",
    "UserNotificationPref",
    "Feedback",
    "FeedbackHistory",
    "FileReceiveSource",
    "FileReceiveObject",
    "FileReceiveBizNoSequence",
    "FileReceiveRecord",
    "FileReceivePart",
    "FileReceiveEvent",
    "FileReceiveAccessLog",
    "GovCloudImportBatch",
    "GovCloudCloudHost",
    "GovCloudBareMetal",
    "GovCloudNetwork",
    "GovCloudElasticIP",
    "TianqingEndpointAsset",
    "StdAssetHost",
    "StdAssetComponent",
    "StdAssetItem",
    "StdAssetSurface",
    "UnifiedAsset",
    "UnifiedAssetLink",
    "UnifiedAssetObservation",
    "UnifiedAssetSyncPolicy",
    "UnifiedAssetReconcileRun",
    "QingtengHostAsset",
    "QingtengComponentAsset",
    "QingtengAssetItem",
    "IpLibraryImportBatch",
    "IpLibCloudCn",
    "IpLibGeoCn",
    "IpLibHkMo",
    "IpLibHolderCn",
    "IpLibOverseas",
    "BackupRecord",
    "Device",
    "DeviceAction",
    "DeviceTemplate",
    "DeviceTemplateAction",
    "ResourceShare",
    "ReportTemplate",
    "ReportTemplateVersion",
    "ReportConfig",
    "ReportConfigVersion",
    "ReportRun",
    "ReportRunSource",
    "ReportArtifact",
    "ServiceCategory",
    "Deliverable",
    "AlertEvent",
    "AlertHandleLog",
    "AlertRelatedLog",
    "AlertAgentAnalysis",
    "AlertRule",
    "AlertRuleGroup",
    "AlertRuleHit",
    "AlertOpsRule",
    "AnbotongWhitelist",
    "ParseStrategy",
    "ParseStrategyVersion",
    "ParseErrorQueue",
    "IngestionMetric",
    "StatsDailyExecution",
    "StatsDailyExecutionDim",
    "StatsDailyModelCall",
    "StatsDailyModelCallDim",
    "LogReceiver",
    "LogSourceEntry",
    "LookupList",
    "LookupListVersion",
    "DeviceReceiveLog",
    "DeviceReceiveMetric",
    "TicketGroup",
    "TicketGroupMember",
    "TicketFlow",
    "TicketFlowVersion",
    "Ticket",
    "TicketNodeRecord",
    "TicketDeviceRun",
    "TicketPause",
    "TicketScore",
    "TicketScoreRuleVersion",
    "WorkflowTriggerRule",
    "WorkflowInstance",
    "WorkflowNodeLog",
    "ApprovalTicket",
    "BanRecord",
    "MonitorLog",
    "AgentInvocationLog",
    "AlertCorrectionSession",
    "AlertCorrectionTurn",
    "AlertExperienceRule",
    "AlertExperienceRuleHit",
]
