"""CSV 导出单元格的安全处理。

对外提供两个函数：

- ``csv_cell_value``：字段值 → CSV 单元格文本（布尔转是/否，其余字符串化）；
- ``csv_formula_safe``：在 ``csv_cell_value`` 基础上防止 CSV 公式注入。

Excel / WPS 打开 CSV 时，以 ``=``、``+``、``-``、``@``、制表符、回车开头的单元格
会被当作公式执行（CWE-1236）。整格文本命中这些前缀时，在值前面加单引号，
让表格软件按文本处理。

注意：单引号规则只适用于独占单元格的文本。拼接在「【节点】label：」这类前缀后面
的字段值不会被解释为公式，调用方应使用 ``csv_cell_value``，不要额外加单引号。
"""
from __future__ import annotations

from typing import Any

# 会被 Excel / WPS 当作公式起始的字符
CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def csv_cell_value(value: Any) -> str:
    """字段值 → CSV 单元格文本（布尔转是/否，None 转空串，其余字符串化）。"""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "是" if value else "否"
    return str(value)


def csv_formula_safe(value: Any) -> str:
    """整格文本防公式注入：危险前缀前置单引号，其余原样返回。"""
    text = csv_cell_value(value)
    return ("'" + text) if text[:1] in CSV_FORMULA_PREFIXES else text
