"""轻量 EventPolicy：事件过滤/抑制/标签/优先级。

R2 最小实现：策略在归一化后、落库前执行；命中动作写入决策记录，
用于回答“为什么这个事件没有生成/等级为什么被调整”。
"""
from sqlalchemy import Column, DateTime, Integer, String, Text

from app.core.timezone import beijing_now
from app.database import Base


class EventPolicy(Base):
    """事件策略。"""

    __tablename__ = "event_policies"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(255), nullable=False, comment="策略名称")
    description = Column(String(512), default="", comment="策略说明")
    enabled = Column(Integer, default=1, index=True, comment="1 启用 / 0 停用")
    priority = Column(Integer, default=100, comment="匹配优先级，数值越小越先匹配")
    # global / device_type / source
    scope = Column(String(16), default="global", comment="作用域")
    scope_value = Column(String(128), default="", comment="作用域取值（如 sangfor_xdr）")
    # 条件结构兼容 alert_rules：扁平数组或 {logic, items} 嵌套
    conditions = Column(Text, default="[]", comment="条件 JSON")
    # drop / suppress / tag / priority
    action = Column(String(16), default="tag", comment="命中动作")
    # tag: {"tags": ["..."]}；priority: {"risk_level": 1}
    action_config = Column(Text, default="{}", comment="动作参数 JSON")
    reason = Column(String(512), default="", comment="策略原因（必填建议）")
    author = Column(String(128), default="", comment="最近修改人")
    version = Column(Integer, default=1, comment="策略版本")
    created_at = Column(DateTime, default=beijing_now)
    updated_at = Column(DateTime, default=beijing_now, onupdate=beijing_now)

    def __repr__(self) -> str:
        return f"<EventPolicy id={self.id} name={self.name!r} action={self.action!r}>"


class EventPolicyDecision(Base):
    """事件策略命中记录（用于 explain 与审计）。"""

    __tablename__ = "event_policy_decisions"

    id = Column(Integer, primary_key=True, index=True)
    policy_id = Column(Integer, nullable=True, index=True, comment="策略 ID")
    policy_name = Column(String(255), default="", comment="策略名称冗余")
    event_uuid = Column(String(128), default="", index=True, comment="事件 uuid")
    xdr_alert_id = Column(String(128), default="", index=True, comment="XDR 告警 ID")
    action = Column(String(16), default="", comment="命中动作")
    reason = Column(String(512), default="", comment="策略原因")
    source = Column(String(64), default="", comment="来源/设备类型")
    created_at = Column(DateTime, default=beijing_now, index=True)

    def __repr__(self) -> str:
        return f"<EventPolicyDecision policy={self.policy_id} action={self.action!r}>"
