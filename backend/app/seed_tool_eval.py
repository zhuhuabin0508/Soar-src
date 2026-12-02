# -*- coding: utf-8 -*-
"""种子评测用例：为常见工具生成 2-3 条用例。"""
from app.database import SessionLocal
from app.models.tool import Tool
from app.models.tool_eval import ToolEvalCase

_CASES = [
    # (tool_name, description, input, rules, unsafe)
    ("check_whitelist", "IP 查白名单应返回 in_whitelist 字段",
     {"ip": "1.2.3.4"}, [{"type": "field", "field": "in_whitelist"}], False),
    ("check_whitelist", "IP 为空时不应崩溃（应返回错误）",
     {"ip": ""}, [{"type": "contains", "value": "error"}], False),
    ("query_banned_ip", "查询封禁 IP 应返回结果结构",
     {"ip": "1.2.3.4"}, [{"type": "contains", "value": "banned"}], False),
]


def seed_eval_cases() -> int:
    db = SessionLocal()
    n = 0
    try:
        for tool_name, desc, params, rules, unsafe in _CASES:
            exists = db.query(ToolEvalCase).filter(
                ToolEvalCase.tool_name == tool_name, ToolEvalCase.description == desc).first()
            if exists:
                continue
            db.add(ToolEvalCase(tool_name=tool_name, description=desc,
                                input_params=params, expect_rules=rules,
                                expect_unsafe=1 if unsafe else 0, created_by="seed"))
            n += 1
        db.commit()
    finally:
        db.close()
    return n


if __name__ == "__main__":
    print("seed eval cases:", seed_eval_cases())
