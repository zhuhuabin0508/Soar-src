"""熔断日志模型：工具连续失败触发熔断时的记录。"""
from datetime import datetime

from sqlalchemy import Column, DateTime, Integer, String

from app.database import Base


class ToolCircuitLog(Base):
    """一条熔断记录：哪个工具连续失败被自动熔断。"""

    __tablename__ = "tool_circuit_logs"

    id: int = Column(Integer, primary_key=True, autoincrement=True)
    # 被熔断的工具名
    tool_name: str = Column(String(255), nullable=False, index=True)
    # 触发熔断时的连续失败次数
    fail_count: int = Column(Integer, nullable=False, default=0)
    # 熔断时长（秒）
    break_seconds: int = Column(Integer, nullable=False, default=60)
    created_at: datetime = Column(DateTime, nullable=False, default=datetime.utcnow)
