"""MCP 外部调用日志：外部平台通过 MCP 协议调用工具的记录。"""
from datetime import datetime

from sqlalchemy import Column, DateTime, Integer, String, Text

from app.database import Base


class MCPCallLog(Base):
    """一条 MCP 外部调用记录（tools/call）。"""

    __tablename__ = "mcp_call_logs"

    id: int = Column(Integer, primary_key=True, autoincrement=True)
    # 被调用的工具名
    tool_name: str = Column(String(255), nullable=False, index=True)
    # success | error
    status: str = Column(String(16), nullable=False, default="success")
    # 错误信息（成功为空）
    error: str = Column(Text, nullable=True)
    # 调用耗时（毫秒）
    duration_ms: int = Column(Integer, nullable=False, default=0)
    # 调用方来源 IP（MCP 会话中间件记录）
    client_ip: str = Column(String(64), nullable=True)
    # 调用方客户端自称（MCP initialize 的 clientInfo.name，或 User-Agent）
    client_name: str = Column(String(255), nullable=True)
    # 调用方人话标识：用户:xxx / 应用:xxx（开放平台密钥绑定）
    caller: str = Column(String(255), nullable=True)
    created_at: datetime = Column(DateTime, nullable=False, default=datetime.utcnow)
