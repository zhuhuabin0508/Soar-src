"""安全GPT分析结果人工纠正（经验规则沉淀）数据模型。

- AlertCorrectionSession：一次人工纠正会话（专家纠正输入 → 多轮澄清 → 生成规则）；
- AlertCorrectionTurn：会话中的每一轮交互（专家输入 + GPT 输出），全链路可追溯；
- AlertExperienceRule：最终生成的标准化经验规则，按特征自动分类到运营规则库或知识库；
- AlertExperienceRuleHit：经验规则被后续告警分析调用（命中）的记录。
"""
from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSON

from app.core.timezone import beijing_now
from app.database import Base

# 会话状态：安全GPT处理中 / 等待专家补充（GPT 已提出澄清问题）/ 已生成规则 / 失败 / 已取消
SESSION_PROCESSING = "processing"
SESSION_CLARIFYING = "clarifying"
SESSION_COMPLETED = "completed"
SESSION_FAILED = "failed"
SESSION_CANCELLED = "cancelled"
# 进行中的会话：同一告警同时只允许一个
ACTIVE_SESSION_STATUSES = (SESSION_PROCESSING, SESSION_CLARIFYING)

# 交互轮次状态：处理中 / 澄清提问 / 生成规则 / 调用失败
TURN_PROCESSING = "processing"
TURN_CLARIFY = "clarify"
TURN_RULE = "rule"
TURN_ERROR = "error"

# 规则存储位置：运营规则库（可按标准告警字段精确匹配）/ 知识库（研判知识，按特征关键词匹配）
LIBRARY_OPS_RULE = "ops_rule"
LIBRARY_KNOWLEDGE = "knowledge"
LIBRARY_LABELS = {LIBRARY_OPS_RULE: "运营规则库", LIBRARY_KNOWLEDGE: "知识库"}


class AlertCorrectionSession(Base):
    __tablename__ = "alert_correction_sessions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    alert_id = Column(Integer, nullable=False, index=True, comment="告警 ID")
    status = Column(String(16), nullable=False, default=SESSION_PROCESSING, index=True, comment="processing/clarifying/completed/failed/cancelled")
    # 专家提交的结构化纠正内容：error_description / correct_verdict / risk_level / disposal / error_fields
    correction = Column(JSON, nullable=False, default=dict, comment="安全专家的纠正输入")
    # 发起纠正时安全GPT的原始结论快照（verdict / risk_level / headline / summary）
    original_result = Column(JSON, nullable=True, comment="被纠正的GPT分析结论快照")
    round_count = Column(Integer, nullable=False, default=0, comment="GPT 交互轮次")
    rule_id = Column(Integer, nullable=True, comment="生成的经验规则 ID")
    error_msg = Column(Text, nullable=True)
    created_by = Column(String(128), nullable=False, default="", comment="发起人用户名")
    created_at = Column(DateTime, default=beijing_now)
    updated_at = Column(DateTime, default=beijing_now, onupdate=beijing_now)
    finished_at = Column(DateTime, nullable=True, comment="规则生成时间")

    def __repr__(self) -> str:
        return f"<AlertCorrectionSession id={self.id} alert={self.alert_id} status={self.status!r}>"


class AlertCorrectionTurn(Base):
    """一轮纠正交互：专家本轮输入与 GPT 本轮输出（澄清问题或最终规则）。"""

    __tablename__ = "alert_correction_turns"

    id = Column(Integer, primary_key=True, autoincrement=True)
    session_id = Column(
        Integer, ForeignKey("alert_correction_sessions.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    round = Column(Integer, nullable=False, default=1, comment="第几轮（从 1 开始）")
    # 本轮专家提交的内容：首轮为结构化纠正输入，后续为对各澄清问题的回答
    expert_input = Column(JSON, nullable=True, comment="专家本轮输入")
    # GPT 本轮结构化输出：status=clarify（questions）或 status=rule（rule）
    gpt_output = Column(JSON, nullable=True, comment="GPT 本轮输出")
    status = Column(String(16), nullable=False, default=TURN_PROCESSING, comment="processing/clarify/rule/error")
    model_name = Column(String(128), nullable=False, default="", comment="模型名")
    input_tokens = Column(Integer, nullable=True)
    output_tokens = Column(Integer, nullable=True)
    duration_ms = Column(Integer, nullable=True)
    error_msg = Column(Text, nullable=True)
    created_at = Column(DateTime, default=beijing_now)

    def __repr__(self) -> str:
        return f"<AlertCorrectionTurn id={self.id} session={self.session_id} round={self.round} status={self.status!r}>"


class AlertExperienceRule(Base):
    """人工纠正沉淀的标准化经验规则，供告警综合分析（安全GPT）自动调用。"""

    __tablename__ = "alert_experience_rules"
    __table_args__ = (
        Index("ix_alert_experience_rules_enabled_id", "enabled", "id"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    session_id = Column(Integer, ForeignKey("alert_correction_sessions.id", ondelete="SET NULL"), nullable=True)
    alert_id = Column(Integer, nullable=False, index=True, comment="来源告警 ID")
    alert_name = Column(String(255), nullable=False, default="", comment="来源告警名称")
    name = Column(String(255), nullable=False, comment="规则名称")
    # 自动分类的存储位置
    library = Column(String(16), nullable=False, default=LIBRARY_KNOWLEDGE, comment="ops_rule / knowledge")
    library_reason = Column(Text, nullable=False, default="", comment="分类依据")
    verdict = Column(String(128), nullable=False, default="", comment="正确判定结论")
    risk_level = Column(String(16), nullable=False, default="", comment="严重/高危/中危/低危/信息")
    statement = Column(Text, nullable=False, default="", comment="规则内容（什么情况下应如何判定）")
    reasoning = Column(Text, nullable=False, default="", comment="判定依据")
    conditions = Column(Text, nullable=False, default="{}", comment="标准告警模型字段的条件树 JSON（运营规则库规则）")
    keywords = Column(Text, nullable=False, default="[]", comment="特征匹配关键词 JSON 数组")
    disposal = Column(Text, nullable=False, default="", comment="处置参考")
    scope_note = Column(Text, nullable=False, default="", comment="适用范围与例外")
    # 实际存储位置明细：{ops_rule_library: "运营规则-经验规则", knowledge_base: {kb_id, kb_name, doc_id}}
    storage = Column(JSON, nullable=True, comment="存储位置")
    enabled = Column(Integer, nullable=False, default=1, comment="1 启用 / 0 停用")
    hit_count = Column(Integer, nullable=False, default=0, comment="被后续告警分析调用次数")
    adopted_count = Column(Integer, nullable=False, default=0, comment="调用后GPT结论与规则一致次数")
    last_hit_at = Column(DateTime, nullable=True)
    created_by = Column(String(128), nullable=False, default="", comment="创建人用户名")
    created_at = Column(DateTime, default=beijing_now)
    updated_at = Column(DateTime, default=beijing_now, onupdate=beijing_now)

    def __repr__(self) -> str:
        return f"<AlertExperienceRule id={self.id} name={self.name!r} library={self.library!r}>"


class AlertExperienceRuleHit(Base):
    """经验规则调用记录：哪条告警的哪次分析调用了哪条规则、GPT 最终结论是否与规则一致。"""

    __tablename__ = "alert_experience_rule_hits"

    id = Column(Integer, primary_key=True, autoincrement=True)
    rule_id = Column(
        Integer, ForeignKey("alert_experience_rules.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    alert_id = Column(Integer, nullable=False, index=True, comment="被分析的告警 ID")
    alert_name = Column(String(255), nullable=False, default="")
    run_id = Column(String(64), nullable=False, default="", index=True, comment="关联 event_analysis_runs.run_id")
    rule_verdict = Column(String(128), nullable=False, default="", comment="规则给出的判定结论")
    gpt_verdict = Column(String(128), nullable=False, default="", comment="GPT 最终研判结论")
    adopted = Column(Integer, nullable=False, default=0, comment="1=GPT 结论采纳了该规则 / 0=未采纳")
    created_at = Column(DateTime, default=beijing_now, index=True)

    def __repr__(self) -> str:
        return f"<AlertExperienceRuleHit rule={self.rule_id} alert={self.alert_id} adopted={self.adopted}>"
