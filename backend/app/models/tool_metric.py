"""工具调用指标模型（可观测性）。"""
from sqlalchemy import Boolean, Column, DateTime, Float, Integer, String, func

from app.database import Base


class ToolMetric(Base):
    """工具调用指标：每次调用记录成功率/耗时/token/成本。"""

    __tablename__ = "tool_metrics"

    id = Column(Integer, primary_key=True, autoincrement=True)
    tool_id = Column(Integer, nullable=True, index=True)
    tool_name = Column(String(255), nullable=False, index=True)
    success = Column(Boolean, nullable=False, default=False)
    duration_ms = Column(Integer, nullable=True)
    token_used = Column(Integer, nullable=True)
    cost = Column(Float, nullable=True)
    created_at = Column(DateTime, server_default=func.now(), index=True)
    # 身份委托：谁授权的哪个智能体调的（审计可追溯到人）
    operator_user_id = Column(Integer, nullable=True, index=True)
    operator_username = Column(String(64), nullable=True)
    agent_id = Column(Integer, nullable=True, index=True)
