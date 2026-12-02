# -*- coding: utf-8 -*-
"""主动工具发现：Agent 自主申请工具 → 审批 → 下发。

- apply_tool：Agent 提交申请（工具存在/不存在都记录）。
- approve_tool：审批通过 → 工具存在→挂到 Agent enabled_tools；不存在→建占位工具（disabled）再挂。
- reject_tool：驳回。
"""
from datetime import datetime

from app.database import SessionLocal


def apply_tool(db, agent_id: int | None, tool_name: str, reason: str,
               agent_name: str = "") -> dict:
    """Agent 申请工具。返回 {id, status}。"""
    from app.models.tool_request import ToolRequest
    from app.models.tool import Tool

    exists = db.query(Tool).filter(Tool.name == tool_name).first() is not None
    req = ToolRequest(agent_id=agent_id, agent_name=agent_name, tool_name=tool_name,
                      reason=reason, tool_exists=1 if exists else 0)
    db.add(req)
    db.commit()
    return {"id": req.id, "tool_name": tool_name, "tool_exists": exists, "status": req.status}


def approve_tool(db, req_id: int, reviewer: str = "admin", note: str = "") -> dict:
    """审批通过：把工具挂到 Agent 的 enabled_tools。"""
    from app.models.tool_request import ToolRequest
    from app.models.agent import Agent
    from app.models.tool import Tool

    req = db.query(ToolRequest).filter(ToolRequest.id == req_id).first()
    if not req:
        return {"error": "申请单不存在"}
    if req.status != "pending":
        return {"error": f"申请单已处理（{req.status}）"}

    # 工具存在性
    tool = db.query(Tool).filter(Tool.name == req.tool_name).first()
    if not tool:
        # 不存在：建占位工具（disabled，不启用，待配置）
        tool = Tool(name=req.tool_name, description=f"由 Agent 申请创建（{req.reason[:60]}）",
                    tool_type="code", code="async def run(**kw):\n    return {'error': '占位工具，待配置'}\n",
                    enabled=False, created_by=req.agent_id)
        db.add(tool)
        db.flush()

    # 下发：挂到 Agent enabled_tools
    if req.agent_id:
        agent = db.query(Agent).filter(Agent.id == req.agent_id).first()
        if agent:
            enabled = list(agent.enabled_tools or [])
            if req.tool_name not in enabled:
                enabled.append(req.tool_name)
                agent.enabled_tools = enabled

    req.status = "approved"
    req.reviewed_by = reviewer
    req.review_note = note
    req.reviewed_at = datetime.now()
    db.commit()
    return {"id": req.id, "tool_name": req.tool_name, "status": "approved",
            "agent_id": req.agent_id, "tool_created": tool is not None and req.tool_exists == 0}


def reject_tool(db, req_id: int, reviewer: str = "admin", note: str = "") -> dict:
    """驳回申请。"""
    from app.models.tool_request import ToolRequest

    req = db.query(ToolRequest).filter(ToolRequest.id == req_id).first()
    if not req:
        return {"error": "申请单不存在"}
    if req.status != "pending":
        return {"error": f"申请单已处理（{req.status}）"}
    req.status = "rejected"
    req.reviewed_by = reviewer
    req.review_note = note
    req.reviewed_at = datetime.now()
    db.commit()
    return {"id": req.id, "tool_name": req.tool_name, "status": "rejected"}


def list_requests(db, status: str | None = None, limit: int = 50) -> list[dict]:
    """列出申请单（可按状态过滤）。"""
    from app.models.tool_request import ToolRequest

    q = db.query(ToolRequest).order_by(ToolRequest.id.desc())
    if status:
        q = q.filter(ToolRequest.status == status)
    rows = q.limit(limit).all()
    return [{"id": r.id, "agent_id": r.agent_id, "agent_name": r.agent_name,
             "tool_name": r.tool_name, "reason": r.reason,
             "tool_exists": bool(r.tool_exists), "status": r.status,
             "reviewed_by": r.reviewed_by, "review_note": r.review_note,
             "created_at": r.created_at.isoformat() if r.created_at else None}
            for r in rows]
