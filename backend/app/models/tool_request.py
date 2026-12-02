# -*- coding: utf-8 -*-
"""工具申请单：Agent 自主申请工具 → 审批 → 下发。"""
from datetime import datetime

from sqlalchemy import Column, DateTime, Integer, String, Text, func
from sqlalchemy.orm import Mapped

from app.database import Base


class ToolRequest(Base):
    __tablename__ = "tool_requests"

    id: Mapped[int] = Column(Integer, primary_key=True, autoincrement=True)
    agent_id: Mapped[int | None] = Column(Integer, nullable=True, index=True)
    agent_name: Mapped[str] = Column(String(255), nullable=False, default="")
    tool_name: Mapped[str] = Column(String(255), nullable=False, index=True)
    # 申请理由（Agent 说为什么需要）
    reason: Mapped[str] = Column(Text, nullable=False, default="")
    # 是否已存在于平台（存在=直接下发，不存在=先建工具再下发）
    tool_exists: Mapped[int] = Column(Integer, nullable=False, default=0)
    # pending / approved / rejected
    status: Mapped[str] = Column(String(16), nullable=False, default="pending", index=True)
    reviewed_by: Mapped[str] = Column(String(64), nullable=True)
    review_note: Mapped[str] = Column(Text, nullable=True)
    created_at: Mapped[datetime] = Column(DateTime, server_default=func.now(), index=True)
    reviewed_at: Mapped[datetime | None] = Column(DateTime, nullable=True)
