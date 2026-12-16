"""API v1 路由聚合。

所有业务路由统一前缀 ``/api/v1``，在此处聚合注册。
新增模块的 router 在此 include 即可。
"""
from fastapi import APIRouter

from app.api.v1 import (
    agents,
    agent_files,
    alert_rule_groups,
    alert_rules,
    alert_ops_rules,
    alert_corrections,
    alerts,
    approvals,
    asset_center,
    asset_templates,
    asset_v7,
    asset_v7_import,
    asset_v7_meta,
    assets,
    auth,
    ban_workflow,
    banned_ips,
    backup,
    bigscreen,
    dashboard,
    data_scope,
    deliverables,
    department_assets,
    device_templates,
    devices,
    disk_governance,
    duty,
    event_policies,
    event_spine,
    event_analysis,
    executions,
    feedback,
    file_receive,
    file_receive_open,
    govcloud,
    ingest,
    ip_library,
    knowledge_base,
    llm_config,
    log_center,
    log_receivers,
    lookup_lists,
    monitor,
    normalization,
    notification_rules,
    notifications,
    open_api,
    open_api_admin,
    org_nodes,
    reports,
    resource_shares,
    roles,
    skills,
    system_config,
    system_monitor,
    ticket_groups,
    ticket_flows,
    ticket_scores,
    ticket_sla,
    tickets,
    tools,
    tools_manage,
    users,
    webhook,
    workflows,
    workflow_versions,
    ws,
    xdr_queries,
)

api_router = APIRouter()

# 认证（登录/当前用户/改密）
api_router.include_router(auth.router)
# 工作流与执行
api_router.include_router(workflows.router)
api_router.include_router(workflow_versions.router)
api_router.include_router(webhook.router)
api_router.include_router(executions.router)
# 审批与大屏
api_router.include_router(approvals.router)
api_router.include_router(dashboard.router)
# 报告中心：模板库 / 配置 / 运行 / 审核
api_router.include_router(reports.router)
api_router.include_router(bigscreen.router)
api_router.include_router(bigscreen.router2)
# 工具能力（IP 综合查询 / 封禁）
api_router.include_router(tools.router)
# 工具管理（可编辑 Python 工具）
api_router.include_router(tools_manage.router)
# LLM 配置
api_router.include_router(llm_config.router)
# 安全设备与设备动作管理
api_router.include_router(devices.router)
# 内置设备库（模板条目与模板动作，复用模板创建设备）
api_router.include_router(device_templates.router)
# XDR 查询游标与预算（D3：分页续查、限流退避、预算消耗）
api_router.include_router(xdr_queries.router)
# 智能体
api_router.include_router(agents.router)
# 知识库
api_router.include_router(knowledge_base.router)
# 智能体文件（不做 RAG，原样存储供 read_document 工具读取）
api_router.include_router(agent_files.router)
# 技能（纯文本指令，注入 Agent system prompt）
api_router.include_router(skills.router)
# 用户与角色管理
api_router.include_router(users.router)
api_router.include_router(roles.router)
# 组织架构（数据权限的组织树主数据）
api_router.include_router(org_nodes.router)
# 数据范围摘要（页面范围提示）
api_router.include_router(data_scope.router)
# 系统配置
api_router.include_router(system_config.router)
# 系统监控（健康检查/性能指标/审计日志）
api_router.include_router(system_monitor.router)
# 通知中心
api_router.include_router(notifications.router)
# 通知规则（事件类型路由 → 目标用户/角色）
api_router.include_router(notification_rules.router)
# WebSocket 实时推送（通知实时提醒通道，query token 鉴权）
api_router.include_router(ws.router)
# 数据备份与恢复
api_router.include_router(backup.router)
# 磁盘管控（系统设置：按模块配置日志/数据自动清理规则）
api_router.include_router(disk_governance.router)
# 已封禁 IP 管理
api_router.include_router(banned_ips.router)
# 资产管理
api_router.include_router(assets.router)
# 资产中心（跨来源统一资产视图：总览/待认领/发现/防护/关联）
api_router.include_router(asset_center.router)
# 资产模块 V7：真资产台账 / 信息系统 / 认领 / 入库退库
api_router.include_router(asset_v7.router)
# 资产模块 V7：标签 / 趋势 / 机房 / API 资产 / 网段
api_router.include_router(asset_v7_meta.router)
# 资产模块 V7：批量导入中心（7 个模板）
api_router.include_router(asset_v7_import.router)
# 部门资产（部门自维护台账，演示版字段）
api_router.include_router(department_assets.router)
# 资产类型模板
api_router.include_router(asset_templates.router)
# 资源共享授权管理（owner 把资源编辑权限共享给其他用户）
api_router.include_router(resource_shares.router)
# 系统 BUG 与优化建议反馈
api_router.include_router(feedback.download_router)  # 附件下载（支持 query token）
api_router.include_router(feedback.router)

api_router.include_router(deliverables.router)
# 政务云爬取资产（Excel 全量导入与展示）
api_router.include_router(govcloud.router)
# 统一资产（发现数据归集视图）
from app.api.v1 import unified_assets, unified_asset_sync  # noqa: E402

api_router.include_router(unified_assets.router)
api_router.include_router(unified_asset_sync.router)
# IP地址信息库（4 库 IPv4 数据源：查询/导入/批次）
api_router.include_router(ip_library.router)
# 日志中心（统一查看操作日志/执行日志/模型调用日志 + 保留策略）
api_router.include_router(log_center.router)
# 设备日志接收（被动接入：syslog/kafka 配置、接收情况查看、异常通知）
api_router.include_router(log_receivers.router)
# 值班管理（人员/排班/请假/调班）
api_router.include_router(duty.router)
# 告警解析入库引擎（策略驱动：接入/策略管理/错误队列/指标）
api_router.include_router(ingest.router)
# 归一化真实样本回放门禁（R5：样本/证明/发布前回放）
api_router.include_router(normalization.router)
# 标准告警列表（分页筛选/详情/统计/导出）
api_router.include_router(alerts.router)
# 告警规则（告警规则引擎：解析成功的日志匹配规则后才产生告警）
api_router.include_router(alert_rules.router)
# 告警规则分组（XDR 列表页左侧分组树面板）
api_router.include_router(alert_rule_groups.router)
# 威胁分析 - 运营规则（GPT 研判结论微调 / 告警白名单）
api_router.include_router(alert_ops_rules.router)
# 安全GPT分析结果人工纠正（澄清交互 → 经验规则生成 → 自动分类入库 → 后续分析调用）
api_router.include_router(alert_corrections.router)
# 轻量事件策略（过滤/抑制/标签/优先级，R2）
api_router.include_router(event_policies.router)
# 名单库（L4：LookupList，供 in_list / not_in_list 条件引用）
api_router.include_router(lookup_lists.router)
# 事件脊柱（L2：状态、DLQ、重放）
api_router.include_router(event_spine.router)
# 分析溯源与证据（P4：分析运行/证据时间线/分析包导出）
api_router.include_router(event_analysis.router)
# 解析入库监控（概览/策略统计/趋势/服务日志/健康/错误队列重试）
api_router.include_router(monitor.router)
# 告警自动封禁工作流（实例管理/触发规则/熔断/审批/封禁工作台/统计）
api_router.include_router(ban_workflow.router)
from app.config import settings

if settings.APP_ENV.strip().lower() != "production":
    from app.api.v1 import internal_mock
    api_router.include_router(internal_mock.router)
# 工单中心（发起/流转/取消 + 附件）
api_router.include_router(tickets.router)
api_router.include_router(tickets.download_router)
# 工单价值评分（规则配置 / 版本历史 / 工单评分提交）
api_router.include_router(ticket_scores.router)
# 工单配置（处理分组 / 流程模板 / SLA 目标）
api_router.include_router(ticket_groups.router)
api_router.include_router(ticket_flows.router)
api_router.include_router(ticket_sla.router)
# API 开放（网关统一数据端点 /open/* + 管理端 /open-admin/*）
api_router.include_router(open_api.router)
api_router.include_router(open_api_admin.router)
# 跨系统文件接收（对外签名接口 + 管理端）
api_router.include_router(file_receive_open.router)
api_router.include_router(file_receive.router)
