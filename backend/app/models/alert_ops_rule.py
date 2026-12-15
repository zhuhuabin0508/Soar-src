"""告警运营规则模型（alert_ops_rules 表，XDR「运营规则」的告警部分）。

两类规则（kind）：
- gpt_tune   GPT 研判结论微调：命中的告警不再调用大模型，研判结论直接取规则设定值
             （verdict：attack_success 真实攻击成功 / attack_failed 真实攻击未成功 /
             insufficient 数据不足）；
- whitelist  告警白名单：命中的新告警自动置为「已加白」，安全GPT分析短路为白名单结论。

规则条件 conditions 为标准告警模型字段的嵌套条件树（与告警规则同构：
{"logic": "all|any", "items": [叶 {field, op, value} | 组 {type: "group", ...}]}）。
hit_count_30d / hit_count_90d 为最近命中告警数的缓存，列表展示用，可按需重算。
"""
from sqlalchemy import Column, DateTime, Integer, String, Text

from app.core.timezone import beijing_now
from app.database import Base


class AlertOpsRule(Base):
    __tablename__ = "alert_ops_rules"

    id = Column(Integer, primary_key=True, autoincrement=True)
    kind = Column(String(16), nullable=False, index=True, comment="gpt_tune / whitelist")
    name = Column(String(255), nullable=False, comment="规则名称（同类型内唯一）")
    enabled = Column(Integer, nullable=False, default=1, index=True, comment="1 启用 / 0 停用")
    priority = Column(Integer, nullable=False, default=100, comment="优先级，数值越小越先匹配")
    conditions = Column(Text, nullable=False, default="{}", comment="规则条件 JSON（嵌套条件树）")
    # 生效主机：all 全部主机 / custom 自定义主机（host_ips 为 IP/CIDR 列表 JSON）
    scope = Column(String(16), nullable=False, default="all", comment="生效主机：all / custom")
    host_ips = Column(Text, nullable=False, default="[]", comment="自定义生效主机 IP/CIDR 列表 JSON")
    # 仅 gpt_tune：研判结论与是否回溯调整 24h 内历史告警
    verdict = Column(String(32), nullable=False, default="", comment="gpt_tune 研判结论")
    retune_history = Column(Integer, nullable=False, default=0, comment="保存时回溯调整 24h 内历史告警结论")
    # 仅 whitelist：加白时长（天，0=永久）、到期时间、备注、触发类型
    duration_days = Column(Integer, nullable=False, default=0, comment="加白时长（天，0=永久）")
    expires_at = Column(DateTime, nullable=True, comment="加白到期时间（空=永久）")
    trigger_types = Column(Text, nullable=False, default="[]", comment="触发类型列表 JSON")
    remark = Column(Text, nullable=False, default="", comment="备注")
    # 命中数缓存
    hit_count_30d = Column(Integer, nullable=False, default=0, comment="近 30 天命中告警数")
    hit_count_90d = Column(Integer, nullable=False, default=0, comment="近 90 天命中告警数")
    created_by = Column(String(128), nullable=False, default="", comment="创建人用户名")
    updated_by = Column(String(128), nullable=False, default="", comment="最近更新人用户名")
    created_at = Column(DateTime, default=beijing_now)
    updated_at = Column(DateTime, default=beijing_now, onupdate=beijing_now)

    def __repr__(self):
        return f"<AlertOpsRule id={self.id} kind={self.kind!r} name={self.name!r} enabled={self.enabled}>"
