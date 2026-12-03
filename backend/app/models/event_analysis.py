"""P4 事件分析运行与证据模型（分析台账）。

一次 Agent 研判 = 一条 ``event_analysis_runs``；研判期间每次工具调用 =
一条 ``event_evidence``，通过 ``run_id`` 串起“查询 → 证据 → 结论”。
"""
from sqlalchemy import Column, DateTime, Float, Integer, String, Text, UniqueConstraint

from app.core.timezone import beijing_now
from app.database import Base


class EventAnalysisRun(Base):
    """一次事件分析运行（run_id 为外部可见标识）。"""

    __tablename__ = "event_analysis_runs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    run_id = Column(String(64), nullable=False, unique=True, index=True)
    event_id = Column(Integer, nullable=True, index=True, comment="AlertEvent.id")
    alert_uuid = Column(String(128), nullable=False, default="", index=True)
    agent_id = Column(Integer, nullable=True, index=True)
    model_name = Column(String(128), nullable=False, default="")
    trigger_source = Column(String(64), nullable=False, default="", comment="ban_workflow/manual/api")
    status = Column(String(16), nullable=False, default="running", index=True, comment="running/success/failed")
    conclusion = Column(Text, nullable=True, comment="结论摘要")
    confidence = Column(Float, nullable=True, comment="置信度 0~1")
    input_tokens = Column(Integer, nullable=True)
    output_tokens = Column(Integer, nullable=True)
    token_cost = Column(Integer, nullable=True, comment="总 token（input+output）")
    error = Column(Text, nullable=True)
    started_at = Column(DateTime, default=beijing_now, index=True)
    finished_at = Column(DateTime, nullable=True)

    def __repr__(self) -> str:
        return f"<EventAnalysisRun run_id={self.run_id!r} event={self.event_id} status={self.status!r}>"


class EventEvidence(Base):
    """分析期间的单条工具证据（结果 hash 去重）。"""

    __tablename__ = "event_evidence"
    __table_args__ = (
        UniqueConstraint("run_id", "query_hash", "result_hash", name="uq_event_evidence_dedup"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    run_id = Column(String(64), nullable=False, index=True)
    event_id = Column(Integer, nullable=True, index=True)
    tool_name = Column(String(128), nullable=False, default="")
    query_hash = Column(String(64), nullable=False, default="", index=True)
    result_hash = Column(String(64), nullable=False, default="")
    log_ids = Column(Text, nullable=False, default="[]", comment="结果中提取的日志/告警 ID JSON")
    summary = Column(Text, nullable=True, comment="结果摘要（截断）")
    raw_ref = Column(String(512), nullable=False, default="", comment="完整结果落盘引用（如有）")
    is_error = Column(Integer, nullable=False, default=0)
    duration_ms = Column(Integer, nullable=True)
    retrieved_at = Column(DateTime, default=beijing_now, index=True)

    def __repr__(self) -> str:
        return f"<EventEvidence run={self.run_id!r} tool={self.tool_name!r} error={bool(self.is_error)}>"
