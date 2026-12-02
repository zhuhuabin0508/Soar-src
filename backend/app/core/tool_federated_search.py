# -*- coding: utf-8 -*-
"""工具×Agent 联邦检索：双层检索。

第一层：工具层（按名称/描述/来源/关键词匹配工具）
第二层：Agent 层（按挂载工具/技能/名称匹配智能体）
返回：工具 + 每个工具被哪些 Agent 挂载（Recall@5 提升的关键：工具级和 Agent
级双层命中，避免只找到工具却不知道哪个智能体能用它）。
"""
import re

from sqlalchemy import or_


def _kw_list(q: str) -> list[str]:
    """把查询拆成关键词（中英文混合拆分）。"""
    parts = re.split(r"[\s,，;；/、]+", q)
    return [p.strip() for p in parts if p.strip()]


def _match_score(score: float, text: str, kws: list[str]) -> float:
    """文本命中加分：关键词在文本里出现越多分越高。"""
    text_l = text.lower()
    hit = 0
    for k in kws:
        if k.lower() in text_l:
            hit += 1
    return score + hit * 10.0


def federated_search(db, query: str, limit: int = 20) -> dict:
    """双层检索：工具 + Agent。"""
    from app.models.tool import Tool
    from app.models.agent import Agent

    kws = _kw_list(query)
    if not kws:
        return {"tools": [], "agents": [], "total": 0}

    # ── 第一层：工具层 ──
    like = [f"%{k}%" for k in kws]
    cond = or_(
        *[Tool.name.ilike(like[i]) for i in range(len(kws))],
        *[Tool.description.ilike(like[i]) for i in range(len(kws))],
        *[Tool.tool_source.ilike(like[i]) for i in range(len(kws))],
        *[Tool.category.ilike(like[i]) for i in range(len(kws))],
    )
    tools = db.query(Tool).filter(cond, Tool.enabled == True).limit(limit * 2).all()  # noqa: E712

    tool_rows = []
    tool_map = {}
    for t in tools:
        matched = [k for k in kws if k.lower() in (t.name or "").lower() or k.lower() in (t.description or "").lower()]
        score = _match_score(t.id, f"{t.name} {t.description} {t.tool_source or ''} {t.category or ''}", kws)
        tool_rows.append({"id": t.id, "name": t.name, "description": (t.description or "")[:120],
                          "source": t.tool_source or "", "tool_type": t.tool_type, "score": round(score, 1),
                          "matched_kw": matched})
        tool_map[t.id] = t

    # ── 第二层：Agent 层（挂载了这些工具/描述匹配的智能体）──
    agent_rows = []
    agent_kw_cond = or_(
        *[Agent.name.ilike(like[i]) for i in range(len(kws))],
        *[Agent.description.ilike(like[i]) for i in range(len(kws))],
    )
    agents = db.query(Agent).filter(agent_kw_cond).limit(limit).all()
    seen_agents = set()
    for a in agents:
        seen_agents.add(a.id)
        agent_rows.append({"id": a.id, "name": a.name, "description": (a.description or "")[:120],
                           "matched_kw": [k for k in kws if k.lower() in (a.name or "").lower() or k.lower() in (a.description or "").lower()]})

    # 挂载关联：工具被哪些 Agent 挂载
    mounted = {}
    for t in tool_rows:
        owners = []
        for a in db.query(Agent).all():
            if _agent_has_tool(a, t["name"]):
                owners.append({"id": a.id, "name": a.name})
        mounted[t["name"]] = owners

    return {
        "tools": tool_rows,
        "agents": agent_rows,
        "mounted": mounted,
        "total": len(tool_rows) + len(agent_rows),
        "query": query,
    }


def _agent_has_tool(agent, tool_name: str) -> bool:
    """判断 Agent 是否挂载了该工具（tool_ids / tools 字段兼容）。"""
    try:
        tids = getattr(agent, "tool_ids", None) or []
        if tids:
            from app.models.tool import Tool
        names = getattr(agent, "tools", None) or []
        if isinstance(names, list):
            for n in names:
                if isinstance(n, str) and n == tool_name:
                    return True
                if isinstance(n, dict) and n.get("name") == tool_name:
                    return True
        return tool_name in str(getattr(agent, "tool_ids", ""))
    except Exception:  # noqa: BLE001
        return False
