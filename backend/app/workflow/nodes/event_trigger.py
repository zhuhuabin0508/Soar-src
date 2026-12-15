"""事件触发节点：从告警记录提取工作流输入变量。"""
import ipaddress
import json
from typing import Any

from sqlalchemy.orm import Session

from app.models.alert_event import AlertEvent
from app.models.workflow_ban import WorkflowInstance
from .base import BaseNode, NodeResult


def _parse_ip_list(raw: Any) -> list[str]:
    """src_ip 字段（JSON 数组字符串或单值）→ IP 列表。"""
    if not raw:
        return []
    if isinstance(raw, list):
        return [str(x) for x in raw]
    s = str(raw)
    if s.startswith("["):
        try:
            return [str(x) for x in json.loads(s)]
        except (ValueError, TypeError):
            pass
    return [s]


def _is_public_ip(ip: str) -> bool:
    """是否公网 IP（非私网/回环/链路本地/保留地址）。"""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return not (addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_reserved or addr.is_multicast)


class EventTriggerNode(BaseNode):
    key = "event_trigger"
    name = "事件触发"

    def execute(self, db: Session, instance: WorkflowInstance, ctx: dict[str, Any]) -> NodeResult:
        alert = db.query(AlertEvent).filter(AlertEvent.id == instance.alert_id).first()
        if alert is None:
            return NodeResult(status="fail", action="abort", error=f"告警记录不存在: {instance.alert_id}")

        src_ips = _parse_ip_list(alert.src_ip)
        # ip 取 src_ip 第一个外网 IP，若无外网 IP 则取第一个
        public_ips = [ip for ip in src_ips if _is_public_ip(ip)]
        ip = (public_ips or src_ips or [""])[0]
        # 合并进来的源 IP 由触发器按「告警 uuid#源 IP」单独建实例，处置目标是该源 IP 本身；
        # 普通实例仍取告警 src_ip 的首个公网 IP
        merged_ip = "#" in str(instance.alert_uuid or "")
        if merged_ip and str(instance.src_ip or "") in src_ips:
            ip = str(instance.src_ip)

        variables = {
            "ip": ip,
            "alert_id": alert.id,
            "alert_uuid": alert.uuid,
            "xdr_alert_id": alert.xdr_alert_id or "",
            "alert_name": alert.alert_name or "",
            "risk_level": alert.risk_level_name or "",
            "occur_timestamp": str(alert.occur_timestamp or ""),
            "alert_type": alert.threat_class or "",
            "threat_class": alert.threat_class or "",
            "threat_type": alert.threat_type or "",
            "threat_sub_type": alert.threat_sub_type or "",
            "severity": alert.severity,
            "confidence": alert.confidence,
            "attack_state_name": alert.attack_state_name or "",
            "stage_name": alert.stage_name or "",
            "deal_status_name": alert.deal_status_name or "",
            "src_ip": alert.src_ip or "",
            "dst_ip": alert.dst_ip or "",
            "src_port": alert.src_port or "",
            "dst_port": alert.dst_port or "",
            "src_ip_tag_name": alert.src_ip_tag_name or "",
            "src_region_name": alert.src_region_name or "",
            "dst_region_name": alert.dst_region_name or "",
            "host_ip": alert.host_ip or "",
            "protocol": alert.protocol or "",
            "direction": alert.direction or "",
            "direction_name": alert.direction_name or "",
            "src_country": alert.src_country or "",
            "risk_tag": alert.risk_tag or "",
            "attck_technique": alert.attck_technique or "",
            "device_type": alert.device_type or "",
            "tenant": alert.tenant or "",
            "relate_asset_id": alert.relate_asset_id or "",
            "relate_asset_name": alert.relate_asset_name or "",
            "relate_asset_ip": alert.relate_asset_ip or "",
            "description": alert.description or "",
            "recommendation": alert.recommendation or "",
        }
        ctx.update(variables)
        return NodeResult(output={"variables": variables, "src_ip_list": src_ips,
                                 "is_public": _is_public_ip(ip) if merged_ip else bool(public_ips)})
