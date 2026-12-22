"""工作流已发链接表：定时通知（漏洞通报等）的去重记录。"""
from sqlalchemy import Column, DateTime, Integer, String, func

from app.database import Base


class WorkflowSentUrl(Base):
    """工作流已发送链接记录（查重 + 登记用）。"""

    __tablename__ = "workflow_sent_urls"

    id = Column(Integer, primary_key=True, autoincrement=True)
    url = Column(String(512), nullable=False, unique=True, index=True)
    created_at = Column(DateTime, server_default=func.now())
