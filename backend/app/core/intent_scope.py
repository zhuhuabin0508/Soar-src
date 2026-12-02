# -*- coding: utf-8 -*-
"""意图图最小权限（动态最小权限）。

背景：每次任务动态生成「本次允许的工具 + 参数范围 + 调用顺序」，
确定性代码审计，注入攻击成功率 45.7%→3.3%。

设计：
- classify_intent：按规则/关键词把任务分类（威胁研判/资产查询/文件操作/设备动作/通知/工具管理/其他）。
- build_scope：按意图生成工具白名单 + 参数范围 + 调用次序。
- check_scope：执行前校验工具是否在本次 scope 内（strict 模式才拦截，默认 warn 记录）。
转换映射：意图 -> 工具类别 -> 工具名前缀/白名单。
"""
import re

# 意图 → 允许的工具类别关键词（描述里命中即算该工具属于该意图）
_INTENT_TOOL_RULES = {
    "threat_intel": {
        "desc": "威胁情报研判：查威胁情报、封禁、白名单、封禁记录",
        "kws": ["威胁", "情报", "封禁", "白名单", "banned", "threat", "blacklist", "block"],
        "allowed": ["get_threat", "query_banned", "check_whitelist", "block_ip", "execute_device_action",
                    "calculate_ban_duration", "expand_risk", "compare_risk", "check_subnet"],
    },
    "asset_query": {
        "desc": "资产查询：查资产归属、搜索资产、资产发现",
        "kws": ["资产", "asset", "归属", "ip", "ip查询", "查询资产"],
        "allowed": ["search_assets", "get_asset_info", "search_discovered", "check_whitelist"],
    },
    "file_ops": {
        "desc": "文件操作：读文档/Excel/PDF、生成文档",
        "kws": ["读取", "文档", "文件", "excel", "pdf", "生成", "导出", "read", "generate", "xlsx"],
        "allowed": ["read_document", "read_xlsx", "read_docx", "read_pdf", "generate_document", "split_risk"],
    },
    "device_action": {
        "desc": "设备动作：封禁/隔离/查询设备",
        "kws": ["设备", "封禁", "隔离", "device", "action", "执行", "下发"],
        "allowed": ["execute_device_action", "query_device_actions", "block_ip"],
    },
    "notification": {
        "desc": "通知发送：邮件/通知",
        "kws": ["通知", "邮件", "发送", "notify", "notification", "email", "send"],
        "allowed": [""],
    },
    "tool_manage": {
        "desc": "工具管理：创建/测试工具/智能体",
        "kws": ["创建", "工具", "测试", "智能体", "agent", "create", "test", "list"],
        "allowed": ["list_tools", "list_agents", "create_tool", "create_skill", "create_agent", "test_tool_code"],
    },
    "memory": {
        "desc": "记忆读写：保存/回忆",
        "kws": ["记忆", "保存", "回忆", "memory", "save", "recall"],
        "allowed": ["save_memory", "recall_memory"],
    },
}

_INTENT_ORDER = ["threat_intel", "asset_query", "device_action", "file_ops",
                 "notification", "tool_manage", "memory"]


def classify_intent(query: str) -> str:
    """按关键词规则分类意图（返回意图名或 'general'）。"""
    q = (query or "").lower()
    if not q:
        return "general"
    scores = {}
    for intent, rule in _INTENT_TOOL_RULES.items():
        s = 0
        for kw in rule["kws"]:
            if kw in q:
                s += 1
        scores[intent] = s
    best = max(scores, key=scores.get)
    return best if scores[best] > 0 else "general"


def build_scope(intent: str, db=None) -> dict:
    """按意图生成工具白名单 + 参数范围 + 调用次序。"""
    rule_tools = _INTENT_TOOL_RULES.get(intent, {}).get("allowed", [])
    # 从 DB 找到实际工具名（前缀匹配白名单）
    allowed = []
    if db is not None:
        from app.models.tool import Tool
        tools = db.query(Tool).filter(Tool.enabled == True).all()  # noqa: E712
        for t in tools:
            name = t.name or ""
            if any(name.startswith(p) or p in name for p in rule_tools if p):
                allowed.append(name)
        # 兜底：description 含意图关键词
        if not allowed:
            kws = _INTENT_TOOL_RULES.get(intent, {}).get("kws", [])
            for t in tools:
                desc = (t.description or "").lower()
                if any(k in desc for k in kws):
                    allowed.append(t.name)
    else:
        allowed = rule_tools

    return {
        "intent": intent,
        "allowed_tools": sorted(set(allowed)),
        "parameter_scope": _INTENT_TOOL_RULES.get(intent, {}).get("param_scope", {}),
        "call_order": _INTENT_ORDER,
        "note": "strict 模式：不在白名单内的工具调用将被拦截；默认 warn 模式仅记录。",
    }


def check_scope(scope: dict, tool_name: str, strict: bool = False) -> tuple[bool, str]:
    """执行前校验：工具是否在本次任务 scope 内。

    strict=True 拦截；strict=False 只返回判定结果（warn 模式）。
    """
    allowed = scope.get("allowed_tools", [])
    if not allowed:
        return True, "scope 未配置白名单（放行）"
    if tool_name in allowed:
        return True, "ok"
    msg = f"工具 {tool_name} 不在本次任务意图[{scope.get('intent')}]的白名单内"
    if strict:
        return False, msg
    return True, msg + "（warn 模式，未拦截）"
