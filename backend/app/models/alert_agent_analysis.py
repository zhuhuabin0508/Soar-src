"""告警综合分析结果（安全GPT分析）。

一条告警对应一条最新分析记录：智能体输出的结构化结果、深度思考、
token 用量与运行状态。唯一约束 ``alert_id`` 保证自动触发/手动重跑
只更新同一行，避免重复分析结果膨胀。
"""
from sqlalchemy import (
    BigInteger,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSON

from app.core.timezone import beijing_now
from app.database import Base


class AlertAgentAnalysis(Base):
    __tablename__ = "alert_agent_analyses"
    __table_args__ = (
        UniqueConstraint("alert_id", name="uq_alert_agent_analysis_alert"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    alert_id = Column(
        BigInteger,
        ForeignKey("alert_events.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="告警 ID",
    )
    alert_uuid = Column(String(128), default="", index=True, comment="告警 uuid")
    status = Column(
        String(16), nullable=False, default="pending", index=True,
        comment="pending/running/success/failed",
    )
    trigger_source = Column(
        String(32), nullable=False, default="alert_ingested",
        comment="alert_ingested/manual",
    )
    agent_id = Column(Integer, nullable=True, comment="智能体 ID")
    model_name = Column(String(128), nullable=False, default="", comment="模型名")
    run_id = Column(String(64), nullable=False, default="", index=True,
                    comment="关联 event_analysis_runs.run_id")
    result = Column(JSON, nullable=True, comment="结构化分析结果")
    thinking = Column(Text, nullable=True, comment="深度思考原文")
    input_tokens = Column(Integer, nullable=True)
    output_tokens = Column(Integer, nullable=True)
    duration_ms = Column(Integer, nullable=True)
    error_msg = Column(Text, nullable=True)
    # 运行指标：排队/门闸等待、预取耗时、模型调用次数与重试、上下文构成（字符/估算 token）
    metrics = Column(JSON, nullable=True)
    started_at = Column(DateTime, nullable=True, index=True)
    finished_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=beijing_now)
    updated_at = Column(DateTime, default=beijing_now, onupdate=beijing_now)

    def __repr__(self) -> str:
        return f"<AlertAgentAnalysis alert={self.alert_id} status={self.status!r}>"
