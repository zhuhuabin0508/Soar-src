# -*- coding: utf-8 -*-
"""按需暴露工具（上下文优化）。

背景：PayPal 实测 2000+ 工具 schema 占 70% 上下文，4→51 个工具准确率 43%→14%。
做法：只暴露与当前任务 top-k 相关的工具（两阶段：先精排 top-k，再按需取详情），
token 降 90%+。

- select_tools_for_query：按 query 与工具名/描述/关键词打分，取 top-k。
- 打分：名称命中 > 描述命中 > 分类命中 > 关键词命中；命中数越多分越高。
"""
import re

from sqlalchemy import or_

def _is_cjk(ch: str) -> bool:
    return "一" <= ch <= "鿿"


def _query_words(query: str) -> list[str]:
    """拆词：中文 2 字窗口 + 英文整词。"""
    q = query.strip()
    if not q:
        return []
    words = []
    # 英文整词（含下划线/点）
    for m in re.findall(r"[a-zA-Z0-9_.]{2,}", q):
        words.append(m.lower())
    # 中文 2 字窗口
    for i in range(len(q) - 1):
        if _is_cjk(q[i]) and _is_cjk(q[i + 1]):
            words.append(q[i:i + 2])
    return list(dict.fromkeys(words))  # 去重保序


def _tool_score(query: str, name: str, description: str, category: str = "", tags: str = "") -> float:
    """打分：query 拆词在名称命中权重高，描述命中次之，分类/Tags 兜底。

    名称命中(30) > 描述命中(15) > 分类命中(8) > Tags 命中(5)。命中词越多分越高。
    """
    q = query.lower()
    words = _query_words(query)
    if not words:
        return 0.0
    name_l = name.lower()
    desc_l = (description or "").lower()
    cat_l = (category or "").lower()
    tags_l = (tags or "").lower()

    score = 0.0
    for w in words:
        if w in name_l:
            score += 30.0
        elif w in desc_l:
            score += 15.0
        if w in cat_l:
            score += 8.0
        if w in tags_l:
            score += 5.0
    # 整体 query 命中（长串精确匹配）
    if q in name_l:
        score += 30.0
    if q in desc_l:
        score += 15.0
    return score


def select_tools_for_query(db, query: str, k: int = 20, tools=None) -> list[dict]:
    """按 query 相关性取 top-k 工具。

    tools: 可选，预加载的工具列表（ORM 对象）；不传则查全库。
    返回：[{id, name, description, score, reason}]
    """
    from app.models.tool import Tool

    if tools is None:
        tools = db.query(Tool).filter(Tool.enabled == True).all()  # noqa: E712
    if not query or not query.strip():
        return [{"id": t.id, "name": t.name, "description": (t.description or "")[:100],
                 "score": 0.0, "reason": "无查询，返回全部"} for t in tools[:k]]

    scored = []
    for t in tools:
        tags = " ".join(t.tags or []) if t.tags else ""
        s = _tool_score(query, t.name or "", t.description or "", t.category or "", tags)
        if s > 0:
            reason = "名称命中" if query.lower() in (t.name or "").lower() else (
                "描述命中" if query.lower() in (t.description or "").lower() else "关键词命中")
            scored.append({"id": t.id, "name": t.name, "description": (t.description or "")[:100],
                           "score": round(s, 1), "reason": reason})
    scored.sort(key=lambda x: -x["score"])
    return scored[:k]


def lazy_load_detail(db, tool_name: str) -> dict | None:
    """两阶段懒加载：按需取工具完整详情（参数 schema + 配置），不占上下文。"""
    from app.models.tool import Tool

    t = db.query(Tool).filter(Tool.name == tool_name).first()
    if not t:
        return None
    return {"id": t.id, "name": t.name, "description": t.description,
            "parameters_schema": t.parameters_schema, "tool_type": t.tool_type,
            "category": t.category, "tags": t.tags}
