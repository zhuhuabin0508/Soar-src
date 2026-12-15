"""智能体研判节点：调用 IP 风险研判智能体，解析并校验结构化响应。

调用失败（网络/超时/结构缺失）转异常处理节点，并计入熔断统计。
"""
from typing import Any

from sqlalchemy.orm import Session

from app.database import close_db_session
from app.models.workflow_ban import WorkflowInstance
from app.workflow import agent_client
from app.workflow.trigger import is_analysis_only, record_agent_outcome
from .base import BaseNode, NodeResult


class AgentAnalyzeNode(BaseNode):
    key = "agent_analyze"
    name = "智能体研判"

    def execute(self, db: Session, instance: WorkflowInstance, ctx: dict[str, Any]) -> NodeResult:
        ip = str(ctx.get("ip") or "")
        alert_context = {
            "alert_id": ctx.get("alert_id"),
            "alert_uuid": ctx.get("alert_uuid") or "",
            "xdr_alert_id": ctx.get("xdr_alert_id") or "",
            "alert_name": ctx.get("alert_name") or "",
            "risk_level": ctx.get("risk_level") or "",
            "alert_type": ctx.get("alert_type") or ctx.get("threat_class") or "",
            "threat_class": ctx.get("threat_class") or "",
            "threat_type": ctx.get("threat_type") or "",
            "threat_sub_type": ctx.get("threat_sub_type") or "",
            "severity": ctx.get("severity"),
            "confidence": ctx.get("confidence"),
            "occur_timestamp": ctx.get("occur_timestamp") or "",
            "attack_state_name": ctx.get("attack_state_name") or "",
            "stage_name": ctx.get("stage_name") or "",
            "deal_status_name": ctx.get("deal_status_name") or "",
            "src_ip": ctx.get("src_ip") or "",
            "dst_ip": ctx.get("dst_ip") or "",
            "src_port": ctx.get("src_port") or "",
            "dst_port": ctx.get("dst_port") or "",
            "src_ip_tag_name": ctx.get("src_ip_tag_name") or "",
            "src_region_name": ctx.get("src_region_name") or "",
            "dst_region_name": ctx.get("dst_region_name") or "",
            "host_ip": ctx.get("host_ip") or "",
            "protocol": ctx.get("protocol") or "",
            "direction": ctx.get("direction") or "",
            "direction_name": ctx.get("direction_name") or "",
            "src_country": ctx.get("src_country") or "",
            "risk_tag": ctx.get("risk_tag") or "",
            "attck_technique": ctx.get("attck_technique") or "",
            "device_type": ctx.get("device_type") or "",
            "tenant": ctx.get("tenant") or "",
            "relate_asset_id": ctx.get("relate_asset_id") or "",
            "relate_asset_name": ctx.get("relate_asset_name") or "",
            "relate_asset_ip": ctx.get("relate_asset_ip") or "",
            "description": str(ctx.get("description") or "")[:800],
            "recommendation": str(ctx.get("recommendation") or "")[:800],
        }
        # 释放会话后实例属性会过期，先取出研判所需的标量
        instance_id = instance.id
        event_id = instance.alert_id
        alert_uuid = instance.alert_uuid or ""
        # 仅研判模式：分析完成后直接结束，跳过已封禁判断与封禁/审批分支
        analysis_only = is_analysis_only(db)
        # 研判为分钟级外部 I/O，执行前释放 ORM 会话占用的连接
        db.commit()
        close_db_session(db)
        try:
            decision = agent_client.analyze_ip_risk(
                ip,
                alert_context,
                instance_id=instance_id,
                node_key=self.key,
                event_id=event_id,
                alert_uuid=alert_uuid,
            )
        except agent_client.AgentCallError as exc:
            # 熔断统计：连续失败计数 +1（成功在下方清零）
            record_agent_outcome(ok=False)
            return NodeResult(
                status="fail", action="error",
                output={"ip": ip, "request_context": alert_context},
                error=str(exc),
            )

        # 研判成功：清零连续失败计数 + 完整落库供审计复盘
        record_agent_outcome(ok=True)
        ctx["agent_decision"] = decision
        output = {
            "ip": ip,
            "request_context": alert_context,
            "decision": decision,
        }
        if analysis_only:
            ctx["analysis_only"] = True
            ctx["final_result"] = "monitoring"
            return NodeResult(output=output, next_key="result_sync")
        return NodeResult(output=output)
