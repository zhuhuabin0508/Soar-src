"""MCP 工具对外口径（唯一数据源）。

为什么要有这个模块
------------------
「MCP 暴露了多少工具」此前在三个地方各算一遍：

1. 管理接口 ``GET /api/v1/mcp/tools`` —— 只数「打过暴露标记」的工具；
2. MCP 服务端 ``_build_engine`` —— 再多加「启用 + active」，并剔除高危；
3. 前端工具页状态卡 —— 拿接口的数除以工具总数，副标题又引用框架工具数。

三处口径不同，页面数字对不上（89 / 87 / 拼接值）。本模块把口径收敛到
一处：接口侧与服务端都调用 ``mcp_tool_catalog()``，不再各自写 SQL。

口径定义（唯一权威）
--------------------
MCP 对外可用 = 已启用
             且 生命周期状态为 active
             且 已开启 MCP 暴露开关（mcp_exposed）
             且 非框架内置工具（framework 类型仅限对话内使用）
             且 危险等级非 high / critical（写类高危工具不对外）
             且 调用主体拥有该工具权限（按 user 角色过滤）

每个工具必属且只属一类，恒等式：``可用 + Σ各排除原因 == 工具总数``。
对不上即视为代码缺陷（``consistent=False`` 并打 ERROR 日志）。
"""
from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any, Optional

from app.models.tool import Tool

logger = logging.getLogger(__name__)

# 排除原因码 → 中文说明（前端按此展示，勿随意改名）
REASON_LABELS: dict[str, str] = {
    "framework": "框架内置工具（仅对话内使用，不对外开放）",
    "not_exposed": "未开启 MCP 暴露开关",
    "disabled": "已停用 / 已自动下线",
    "high_risk": "高危工具（会改数据，不对外）",
    "no_permission": "调用主体无该工具权限",
    "unregistered": "未能注册（工具代码加载失败）",
}


def _status_ok(t: Tool) -> bool:
    return (t.status or "active").lower() == "active"


def _is_high_risk(danger: Optional[str]) -> bool:
    return (danger or "low").lower() in ("high", "critical")


def _build_descriptors(db, names, user) -> dict:
    """用统一的 ToolRegistryBuilder 构建描述符（据此取 danger_level / 权限）。

    - ``user=None`` 时 builder 不做权限过滤，返回全量描述符；
    - 传 user 时按角色权限过滤并剔除 critical。
    两种调用都在本模块内，保持口径单一。
    """
    if not names:
        return {}
    from app.core.tools.registry_builder import ToolRegistryBuilder
    from app.models.asset import AssetTypeTemplate

    asset_types = [
        t.code
        for t in db.query(AssetTypeTemplate).order_by(AssetTypeTemplate.code).all()
    ]
    agent = SimpleNamespace(
        id=0,
        enabled_tools=list(names),
        enabled_kbs=[],
        enabled_asset_types=asset_types,
        enabled_workflows=[],
        enabled_devices=[],
        tool_configs=None,
    )
    builder = ToolRegistryBuilder(
        db, agent, user=user, user_id=getattr(user, "id", None)
    )
    try:
        return builder.build()
    except Exception as exc:  # pragma: no cover - 构建失败不应阻断接口
        logger.error("MCP 口径：构建工具描述符失败: %s", exc)
        return {}


def _brief(t: Tool) -> dict:
    return {
        "id": t.id,
        "name": t.name,
        "tool_type": (t.tool_type or "code"),
        "tool_source": getattr(t, "tool_source", None) or "",
        "category": getattr(t, "category", None) or "",
        "description": (t.description or "")[:120],
    }


def mcp_tool_catalog(db, user: Any = None) -> dict:
    """按唯一口径拆解全部工具，返回可用清单 + 排除清单（带原因）。

    Args:
        db: 数据库会话。
        user: 调用主体；None 表示系统级视角（不做权限过滤）。

    Returns:
        dict，含 total / available_count / excluded_count / consistent /
        reason_counts / reason_labels / available / excluded。
    """
    tools = db.query(Tool).order_by(Tool.id).all()
    total = len(tools)

    available: list[Tool] = []
    excluded: list[tuple[Tool, str]] = []
    candidates: list[Tool] = []

    # 第一步：DB 层可判定的原因（框架内置 / 未暴露 / 已停用）
    for t in tools:
        if (t.tool_type or "code").lower() == "framework":
            excluded.append((t, "framework"))
        elif not t.mcp_exposed:
            excluded.append((t, "not_exposed"))
        elif not t.enabled or not _status_ok(t):
            excluded.append((t, "disabled"))
        else:
            candidates.append(t)

    # 第二步：用注册表判定危险等级与权限（服务端 MCP 用的就是这份名单）
    desc_by_user = _build_descriptors(db, [t.name for t in candidates], user)
    need_recheck: list[Tool] = []
    for t in candidates:
        desc = desc_by_user.get(t.name)
        if desc is None:
            need_recheck.append(t)
            continue
        if _is_high_risk(desc.danger_level):
            excluded.append((t, "high_risk"))
        else:
            available.append(t)

    # 第三步：差集（critical / 无权限 / 注册失败）再单独判定原因
    if need_recheck:
        desc_all = _build_descriptors(db, [t.name for t in need_recheck], None)
        for t in need_recheck:
            desc = desc_all.get(t.name)
            if desc is None:
                excluded.append((t, "unregistered"))
            elif _is_high_risk(desc.danger_level):
                excluded.append((t, "high_risk"))
            elif user is None:
                available.append(t)
            else:
                excluded.append((t, "no_permission"))

    reason_counts: dict[str, int] = {}
    for _, reason in excluded:
        reason_counts[reason] = reason_counts.get(reason, 0) + 1

    consistent = (len(available) + len(excluded)) == total
    if not consistent:
        logger.error(
            "MCP 口径自检失败：可用=%s + 排除=%s != 总数=%s",
            len(available), len(excluded), total,
        )

    return {
        "total": total,
        "available_count": len(available),
        "excluded_count": len(excluded),
        "consistent": consistent,
        "reason_counts": reason_counts,
        "reason_labels": REASON_LABELS,
        "available": [_brief(t) for t in available],
        "excluded": [
            {**_brief(t), "reason": reason, "reason_label": REASON_LABELS.get(reason, reason)}
            for t, reason in excluded
        ],
    }
