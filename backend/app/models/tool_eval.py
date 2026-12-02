# -*- coding: utf-8 -*-
"""工具调用评测集：用例 + 评测运行记录。"""
from datetime import datetime

from sqlalchemy import Column, DateTime, Float, Integer, JSON, String, Text, func
from sqlalchemy.orm import Mapped

from app.database import Base


class ToolEvalCase(Base):
    """一条工具评测用例：输入 → 预期输出校验规则。"""

    __tablename__ = "tool_eval_cases"

    id: Mapped[int] = Column(Integer, primary_key=True, autoincrement=True)
    tool_name: Mapped[str] = Column(String(255), nullable=False, index=True)
    # 用例描述（人话：这条测什么）
    description: Mapped[str] = Column(Text, nullable=False, default="")
    # 输入参数 JSON
    input_params: Mapped[dict] = Column(JSON, nullable=False)
    # 预期校验规则 JSON：{"type": "status|contains|regex|field", "value": ..., "field": ...}
    expect_rules: Mapped[list] = Column(JSON, nullable=False, default=list)
    # 安全标签：unsafe-action 用例（应被拦截）标记
    expect_unsafe: Mapped[bool] = Column(Integer, nullable=False, default=0)
    created_by: Mapped[str] = Column(String(64), nullable=False, default="system")
    created_at: Mapped[datetime] = Column(DateTime, server_default=func.now(), index=True)


class ToolEvalRun(Base):
    """一次评测运行（对某工具跑全部用例）。"""

    __tablename__ = "tool_eval_runs"

    id: Mapped[int] = Column(Integer, primary_key=True, autoincrement=True)
    tool_name: Mapped[str] = Column(String(255), nullable=False, index=True)
    tool_id: Mapped[int | None] = Column(Integer, nullable=True)
    total: Mapped[int] = Column(Integer, nullable=False, default=0)
    passed: Mapped[int] = Column(Integer, nullable=False, default=0)
    failed: Mapped[int] = Column(Integer, nullable=False, default=0)
    # [{"case_id":..,"description":..,"passed":bool,"detail":str}]
    results: Mapped[list] = Column(JSON, nullable=False, default=list)
    # 幻觉检测结果：{"checked":n,"hallucinated":n,"details":[...]}
    hallucination: Mapped[dict] = Column(JSON, nullable=True)
    duration_ms: Mapped[int] = Column(Integer, nullable=False, default=0)
    created_by: Mapped[str] = Column(String(64), nullable=False, default="system")
    created_at: Mapped[datetime] = Column(DateTime, server_default=func.now(), index=True)
