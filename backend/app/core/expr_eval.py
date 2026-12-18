"""条件表达式求值（供循环节点 while 模式使用）。

语法：
- ``{{变量路径}}``：从 ctx 取值，点分路径（``{{node_id.field}}``），支持列表下标
- 字面量：数字、字符串、``true`` / ``false`` / ``True`` / ``False``
- 比较：``== != > < >= <=``（支持链式 ``a < b < c``）
- 逻辑：``AND`` / ``OR`` / ``NOT``，也认 ``&&`` / ``||`` / ``!``
- 函数：``contains(a, b)``、``length(a)``、``now()``、``upper(s)``、``lower(s)``、
  ``starts_with(a, b)``、``ends_with(a, b)``、``is_empty(a)``
- 括号

实现：把 ``{{path}}`` 替换成占位名后交给 ``ast.parse``，再用白名单遍历求值，
不使用 ``eval()``。
"""
import ast
import re
import time
from typing import Any

_PATH_PATTERN = re.compile(r"\{\{\s*([^{}]+?)\s*\}\}")


def _get_path(ctx: Any, path: str) -> Any:
    """按点分路径从 ctx 取值，任一段缺失返回 None。"""
    cur = ctx
    for part in str(path).strip().split("."):
        if isinstance(cur, dict):
            cur = cur.get(part)
        elif isinstance(cur, (list, tuple)) and part.lstrip("-").isdigit():
            idx = int(part)
            cur = cur[idx] if -len(cur) <= idx < len(cur) else None
        else:
            return None
    return cur


def _contains(a: Any, b: Any) -> bool:
    if isinstance(a, (list, tuple, set, frozenset)):
        return b in a
    return str(b) in str(a)


def _length(a: Any) -> int:
    try:
        return len(a)
    except TypeError:
        return len(str(a))


def _upper(s: Any) -> str:
    return str(s).upper()


def _lower(s: Any) -> str:
    return str(s).lower()


def _starts_with(a: Any, b: Any) -> bool:
    return str(a).startswith(str(b))


def _ends_with(a: Any, b: Any) -> bool:
    return str(a).endswith(str(b))


def _is_empty(a: Any) -> bool:
    return a in (None, "", [], {}, ())


_FUNCS = {
    "contains": _contains,
    "length": _length,
    "now": lambda: time.time(),
    "upper": _upper,
    "lower": _lower,
    "starts_with": _starts_with,
    "ends_with": _ends_with,
    "is_empty": _is_empty,
}

_OPERATORS = {
    ast.Eq: lambda a, b: a == b,
    ast.NotEq: lambda a, b: a != b,
    ast.Lt: lambda a, b: a < b,
    ast.LtE: lambda a, b: a <= b,
    ast.Gt: lambda a, b: a > b,
    ast.GtE: lambda a, b: a >= b,
}


def _replace_outside_quotes(text: str, mapping: dict[str, str]) -> str:
    """只在引号外做替换，避免破坏字符串字面量（如 'AND'）。"""
    out: list[str] = []
    buf: list[str] = []
    quote: str | None = None

    def flush() -> None:
        if not buf:
            return
        chunk = "".join(buf)
        for old, new in mapping.items():
            # old 里有 || && 这类正则元字符，必须先转义，否则会被当成「空或空」匹配每个位置
            pattern = rf"(?<![A-Za-z0-9_]){re.escape(old)}(?![A-Za-z0-9_])"
            chunk = re.sub(pattern, new, chunk)
        out.append(chunk)
        buf.clear()

    for ch in text:
        if quote:
            out.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in ("'", '"'):
            flush()
            quote = ch
            out.append(ch)
            continue
        buf.append(ch)
    flush()
    return "".join(out)


def _compare_with_fallback(op: Any, left: Any, right: Any) -> bool:
    func = _OPERATORS[type(op)]
    try:
        return bool(func(left, right))
    except TypeError:
        return bool(func(str(left), str(right)))


def _eval_node(node: ast.AST, values: dict[str, Any]) -> Any:
    if isinstance(node, ast.Expression):
        return _eval_node(node.body, values)
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        if node.id in values:
            return values[node.id]
        if node.id in ("True", "False"):
            return node.id == "True"
        raise ValueError(f"无法识别的变量名: {node.id}")
    if isinstance(node, ast.BoolOp):
        results = (_eval_node(v, values) for v in node.values)
        if isinstance(node.op, ast.And):
            for item in results:
                if not item:
                    return item
            return True
        for item in results:
            if item:
                return item
        return False
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return not _eval_node(node.operand, values)
    if isinstance(node, ast.Compare):
        left = _eval_node(node.left, values)
        for op, comparator in zip(node.ops, node.comparators):
            if type(op) not in _OPERATORS:
                raise ValueError(f"不支持的比较运算符: {type(op).__name__}")
            right = _eval_node(comparator, values)
            if not _compare_with_fallback(op, left, right):
                return False
            left = right
        return True
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name):
            raise ValueError("只支持具名函数调用")
        name = node.func.id
        if name not in _FUNCS:
            raise ValueError(f"不支持的函数: {name}")
        if node.keywords:
            raise ValueError("函数不支持关键字参数")
        args = [_eval_node(a, values) for a in node.args]
        return _FUNCS[name](*args)
    if isinstance(node, (ast.List, ast.Tuple)):
        items = [_eval_node(e, values) for e in node.elts]
        return items if isinstance(node, ast.List) else tuple(items)
    raise ValueError(f"不支持的表达式节点: {type(node).__name__}")


def evaluate_condition(expr: str, ctx: dict) -> bool:
    """求值条件表达式，空表达式返回 False。"""
    text = (expr or "").strip()
    if not text:
        return False

    # {{path}} → 占位名，值单独存起来
    values: dict[str, Any] = {}

    def repl(match: re.Match) -> str:
        key = f"__v{len(values)}"
        values[key] = _get_path(ctx, match.group(1))
        return key

    text = _PATH_PATTERN.sub(repl, text)

    # 逻辑运算符与布尔字面量归一化（引号内的不动）
    text = _replace_outside_quotes(text, {
        "AND": " and ",
        "OR": " or ",
        "NOT": " not ",
        "&&": " and ",
        "||": " or ",
        "true": " True ",
        "false": " False ",
        "True": " True ",
        "False": " False ",
    }).strip()

    text = text.strip()

    try:
        tree = ast.parse(text, mode="eval")
    except SyntaxError as exc:
        raise ValueError(f"条件表达式语法错误: {text}") from exc

    return bool(_eval_node(tree, values))
