"""变量类型系统（阶段一后端）。

与前端 ``frontend/src/constants/nodeOutputs.js`` 的类型表保持一致，
提供三件事：

1. 节点输出「字段 → 类型」声明表（``NODE_OUTPUT_TYPES``）
2. 运行时类型推断与校验（``infer_value_type`` / ``is_type_match``）
3. 结构化变量引用解析（``resolve_typed_selector``，对齐 Dify 的 value_selector）

类型枚举：string / number / boolean / object /
array[string] / array[number] / array[object] / any
"""
from typing import Any

STRING = "string"
NUMBER = "number"
BOOLEAN = "boolean"
OBJECT = "object"
ARRAY_STRING = "array[string]"
ARRAY_NUMBER = "array[number]"
ARRAY_OBJECT = "array[object]"
ANY = "any"

# 全部合法类型
VALUE_TYPES = (
    STRING, NUMBER, BOOLEAN, OBJECT,
    ARRAY_STRING, ARRAY_NUMBER, ARRAY_OBJECT, ANY,
)

# 数组类型的元素类型
_ARRAY_ELEMENT_TYPE = {
    ARRAY_STRING: STRING,
    ARRAY_NUMBER: NUMBER,
    ARRAY_OBJECT: OBJECT,
}

# 节点类型 → {输出字段: 声明类型}
# 未登记的类型/字段按 any 处理，保证存量节点不受影响
NODE_OUTPUT_TYPES: dict[str, dict[str, str]] = {
    "tool": {"result": ANY},
    "ai_agent": {"response": STRING, "decision": STRING},
    "llm": {"text": STRING},
    "http_request": {"status": NUMBER, "headers": OBJECT, "body": ANY},
    "condition_branch": {"_route": STRING, "_satisfied": BOOLEAN},
    "send_notification": {"sent": BOOLEAN},
    "block_ip": {"status": STRING, "success": BOOLEAN},
    "device_action": {"output": ANY, "status_code": NUMBER, "success": BOOLEAN},
    "human_review": {"status": STRING},
    "code_execute": {"output": ANY},
    "loop": {"loop_mode": STRING, "output": ANY, "iterations": NUMBER},
    "iteration": {
        "iteration_count": NUMBER,
        "items": ARRAY_OBJECT,
        "data_source_type": STRING,
        "output": ANY,
    },
    "knowledge_retrieval": {
        "results": ARRAY_OBJECT,
        "count": NUMBER,
        "context": STRING,
    },
    "webhook_trigger": {"payload": OBJECT},
}


def infer_value_type(value: Any) -> str:
    """按运行时值推断类型。空列表无法判断元素类型，返回 any。"""
    if isinstance(value, bool):
        return BOOLEAN
    if isinstance(value, (int, float)):
        return NUMBER
    if isinstance(value, str):
        return STRING
    if isinstance(value, dict):
        return OBJECT
    if isinstance(value, (list, tuple)):
        items = list(value)
        if not items:
            return ANY
        elem_types = {infer_value_type(v) for v in items}
        if len(elem_types) == 1:
            elem = elem_types.pop()
            if elem in (STRING, NUMBER, OBJECT):
                return f"array[{elem}]"
        return ANY
    if value is None:
        return ANY
    return ANY


def is_type_match(expected: str, value: Any) -> bool:
    """判断值是否符合声明类型。``any`` 与未声明类型一律通过。"""
    if not expected or expected == ANY:
        return True
    actual = infer_value_type(value)
    if actual == ANY:
        # 无法推断（空列表/None）时不判定为不匹配，避免误报
        return True
    if expected in _ARRAY_ELEMENT_TYPE:
        if actual == expected:
            return True
        if not isinstance(value, (list, tuple)):
            return False
        elem_expected = _ARRAY_ELEMENT_TYPE[expected]
        return all(infer_value_type(v) in (elem_expected, ANY) for v in value)
    return expected == actual


def get_declared_type(node_type: str, field: str) -> str:
    """查节点某输出字段的声明类型，未登记返回 any。"""
    return (NODE_OUTPUT_TYPES.get(node_type) or {}).get(field, ANY)


def describe_output_types(node_type: str, output: Any) -> dict[str, str]:
    """给 trace 用的输出类型标注：有声明用声明，没有则按运行时推断。"""
    if not isinstance(output, dict):
        return {"*": infer_value_type(output)}
    declared = NODE_OUTPUT_TYPES.get(node_type) or {}
    return {k: declared.get(k) or infer_value_type(v) for k, v in output.items()}


def _walk(ctx: Any, parts: list[str]) -> Any:
    """按点分路径从 ctx 取值（支持列表下标）。任一段缺失返回 None。"""
    cur = ctx
    for part in parts:
        if isinstance(cur, dict):
            cur = cur.get(part)
        elif isinstance(cur, (list, tuple)) and part.lstrip("-").isdigit():
            idx = int(part)
            cur = cur[idx] if -len(cur) <= idx < len(cur) else None
        else:
            return None
    return cur


def resolve_typed_selector(selector: Any, ctx: dict) -> dict:
    """解析结构化变量引用，并带上运行时类型（对齐 Dify value_selector）。

    ``selector`` 支持两种形式：
    - 列表：``["node_id", "field", ...]``
    - 字符串：``"node_id.field"``

    返回 ``{"node_id", "field", "type", "value"}``，其中 ``type`` 为运行时推断类型
    （声明类型需要节点类型，调用方可用 ``get_declared_type`` 单独查）。
    """
    if isinstance(selector, (list, tuple)):
        parts = [str(p) for p in selector if p is not None]
    elif isinstance(selector, str) and selector.strip():
        parts = selector.strip().split(".")
    else:
        parts = []

    value = _walk(ctx, parts) if parts else None
    return {
        "node_id": parts[0] if parts else "",
        "field": ".".join(parts[1:]) if len(parts) > 1 else "",
        "type": infer_value_type(value),
        "value": value,
    }


def coerce_data_source(value: Any) -> tuple[Any, str]:
    """迭代数据源类型纠正：JSON 数组字符串 → 真正的数组。

    返回 ``(纠正后的值, 说明)``，无需纠正时说明为空串。
    仅处理形如 ``[ ... ]`` 的字符串，其它原样返回。
    """
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("[") and text.endswith("]"):
            import json

            try:
                parsed = json.loads(text)
            except Exception:  # noqa: BLE001
                return value, ""
            if isinstance(parsed, list):
                return parsed, "字符串已按 JSON 解析为数组"
    return value, ""
