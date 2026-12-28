"""工作流可运行性校验。

提供 :func:`validate_workflow`，对前端传入的 ``graph_config`` 进行结构与
语义层面的校验，返回阻断性错误（``errors``）与提示性警告（``warnings``）。

校验规则参见项目契约1：
- 空图、悬空边、环、无入口节点为阻断错误；
- 多入口、入口类型非 webhook_trigger、悬空节点、条件分支出口缺失为警告。
"""
import logging
import re

from app.core.dag import topological_sort

logger = logging.getLogger(__name__)



# ============ 变量静态校验（第2项优化）============
# 保存/发布时校验节点字段里的变量引用（${...}），只提示警告，不阻断保存。
_VAR_PATTERN = re.compile(r"\$\{([^}]+)\}")


def _iter_strings(obj, prefix=""):
    """递归遍历对象，产出 (路径, 字符串值) 用于扫描变量引用。"""
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from _iter_strings(v, f"{prefix}.{k}" if prefix else str(k))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _iter_strings(v, f"{prefix}[{i}]")
    elif isinstance(obj, str):
        yield prefix, obj


def _validate_variables(graph_config: dict, warnings: list[str]) -> None:
    """变量引用静态校验：节点存在性 / 变量存在性 / payload 字段 / 内置变量。

    只做数据源齐全的 4 类校验；字段存在性、类型匹配因信息不足跳过（避免误报）。
    发现引用问题只加 warning，不阻断保存。
    """
    nodes = (graph_config or {}).get("nodes", []) or []
    node_ids = {n.get("id") for n in nodes if n.get("id")}

    # 变量定义：graph_config.variables = [{ name, description, default_value }]
    var_names = set()
    for v in (graph_config or {}).get("variables", []) or []:
        if isinstance(v, dict) and v.get("name"):
            var_names.add(v["name"])

    # payload 字段：从 webhook 入口节点的 body_params 推断（其他入口未知，跳过）
    payload_fields = set()
    for n in nodes:
        if n.get("type") == "webhook_trigger":
            data = n.get("data") or {}
            for bp in data.get("body_params") or []:
                if isinstance(bp, dict) and bp.get("name"):
                    payload_fields.add(bp["name"])

    # 内置变量
    builtin = {"execution_id", "workflow_id", "timestamp"}

    for node in nodes:
        nid = node.get("id")
        ntype = node.get("type", "unknown")
        data = node.get("data") or {}
        for field_path, value in _iter_strings(data):
            for m in _VAR_PATTERN.finditer(value):
                path = m.group(1).strip()
                if not path:
                    continue
                parts = path.split(".")
                root = parts[0]
                if root == "payload":
                    # 仅当能确定 payload 结构（webhook 定义了 body_params）时才校验
                    if len(parts) > 1 and payload_fields and parts[1] not in payload_fields:
                        warnings.append(
                            f"节点 {nid}({ntype}) 的 {field_path} 引用了不存在的 payload 字段: {path}"
                        )
                elif root == "variables":
                    if len(parts) > 1 and parts[1] not in var_names:
                        warnings.append(
                            f"节点 {nid}({ntype}) 的 {field_path} 引用了未定义的变量: {path}"
                        )
                elif root == "env":
                    # 环境变量由运行环境注入，跳过
                    pass
                elif root in builtin:
                    # 内置变量合法
                    pass
                else:
                    # 视为节点引用 ${node_id.field}
                    if root not in node_ids:
                        warnings.append(
                            f"节点 {nid}({ntype}) 的 {field_path} 引用了不存在的节点: {path}"
                        )


def validate_workflow(graph_config: dict) -> dict:
    """校验工作流图配置的可运行性。

    Args:
        graph_config: 工作流图配置，含 ``nodes`` 与 ``edges``。

    Returns:
        ``{"valid": bool, "errors": list[str], "warnings": list[str]}``。
        ``valid`` 为 ``True`` 当且仅当 ``errors`` 为空。
    """
    errors: list[str] = []
    warnings: list[str] = []

    nodes: list[dict] = (graph_config or {}).get("nodes", []) or []
    edges: list[dict] = (graph_config or {}).get("edges", []) or []

    # 1. 空图校验
    if not nodes:
        errors.append("工作流为空，没有任何节点")
        return {"valid": False, "errors": errors, "warnings": warnings}

    node_ids: set[str] = {n.get("id") for n in nodes if n.get("id")}

    # 2. 边指向不存在节点校验
    for edge in edges:
        source = edge.get("source")
        target = edge.get("target")
        if source not in node_ids or target not in node_ids:
            errors.append(f"连线 {source}->{target} 指向不存在的节点")

    # 3. 环检测（仅在节点 id 合法时尝试，避免 topological_sort 内部 KeyError）
    if not errors:
        try:
            topological_sort(nodes, edges)
        except ValueError:
            errors.append("工作流存在环")

    # 4. 入口节点（入度为 0）分析
    in_degree: dict[str, int] = {nid: 0 for nid in node_ids}
    out_degree: dict[str, int] = {nid: 0 for nid in node_ids}
    for edge in edges:
        source = edge.get("source")
        target = edge.get("target")
        if source in in_degree and target in in_degree:
            in_degree[target] += 1
            out_degree[source] += 1

    # 入口判定范围：只看顶层可执行节点。容器内子节点（含 iteration-start）
    # 由 runner 驱动子图执行，annotation/group 是标记类节点，都不算工作流入口，
    # 否则 schedule_trigger 工作流会被误报「多入口」「非 Webhook 触发器」。
    _ENTRY_EXCLUDED_TYPES = {"iteration-start", "annotation", "group"}
    node_by_id = {n.get("id"): n for n in nodes}

    def _is_entry_candidate(nid: str) -> bool:
        n = node_by_id.get(nid) or {}
        if n.get("parentId") or n.get("parent_id"):
            return False
        return (n.get("type") or "") not in _ENTRY_EXCLUDED_TYPES

    entry_nodes: list[str] = [
        nid for nid, deg in in_degree.items() if deg == 0 and _is_entry_candidate(nid)
    ]

    if not entry_nodes:
        # 整体成环，无入口
        errors.append("未找到入口节点（入度为0的节点），可能存在环")
    else:
        # 4.1 多入口警告
        if len(entry_nodes) > 1:
            warnings.append(f"存在多个入口节点：{entry_nodes}，建议仅保留一个触发器入口")
        # 4.2 入口类型警告：只对「非触发器」类型的入口报警。
        # webhook/schedule/event/manual 四种触发器都是合法入口，
        # schedule_trigger 工作流不应被误报「不是 Webhook 触发器」。
        _TRIGGER_TYPES = {"webhook_trigger", "schedule_trigger", "event_trigger", "manual_trigger"}
        for nid in entry_nodes:
            node = next((n for n in nodes if n.get("id") == nid), None)
            if node is None:
                continue
            ntype = node.get("type", "unknown")
            if ntype not in _TRIGGER_TYPES:
                warnings.append(
                    f"入口节点 {nid}({ntype}) 不是触发器节点，可能无法被外部事件触发"
                )

    # 5. 悬空节点警告（既无入边也无出边，且不是唯一节点）
    if len(nodes) > 1:
        for node in nodes:
            nid = node.get("id")
            if nid is None:
                continue
            if in_degree.get(nid, 0) == 0 and out_degree.get(nid, 0) == 0:
                ntype = node.get("type", "unknown")
                warnings.append(f"节点 {nid}({ntype}) 未连接到任何其它节点")

    # 6. 变量静态校验（第2项优化，只警告不阻断）
    _validate_variables(graph_config, warnings)

    # 7. condition_branch 出口完整性检查
    for node in nodes:
        nid = node.get("id")
        if nid is None:
            continue
        if node.get("type") != "condition_branch":
            continue
        data = node.get("data") or {}
        _check_condition_branch_outputs(nid, data, edges, warnings)

    valid = len(errors) == 0
    logger.info(
        "工作流校验完成: valid=%s, errors=%d, warnings=%d",
        valid,
        len(errors),
        len(warnings),
    )
    return {"valid": valid, "errors": errors, "warnings": warnings}


def _check_condition_branch_outputs(
    node_id: str,
    node_data: dict,
    edges: list[dict],
    warnings: list[str],
) -> None:
    """检查条件分支节点的所有出口是否都有对应的下游边。

    Handle ID 方案（与前端 BranchHandles 对齐）：
    - if_else 模式：``true`` / ``false``
    - switch 模式：``br_0``, ``br_1``, ... ``default``

    Args:
        node_id: 条件分支节点 id。
        node_data: 节点 data 字段。
        edges: 全图边列表。
        warnings: 警告收集列表（会被追加）。
    """
    # 当前节点所有出边的 sourceHandle 集合
    out_handles: set[str] = set()
    for edge in edges:
        if edge.get("source") == node_id:
            sh = edge.get("sourceHandle")
            if sh is not None:
                out_handles.add(sh)

    mode = node_data.get("mode") or "if_else"

    if mode == "switch":
        cases = node_data.get("cases") or []
        expected_handles: list[str] = [f"br_{i}" for i in range(len(cases))]
        expected_handles.append("default")
        for i, h in enumerate(expected_handles):
            label = cases[i].get("label", f"分支{i + 1}") if i < len(cases) else "默认"
            if h not in out_handles:
                warnings.append(
                    f"条件分支节点 {node_id} 的「{label}」出口未连接下游"
                )
        return

    # if_else 模式
    if "true" not in out_handles:
        true_label = node_data.get("true_label") or "是"
        warnings.append(f"条件分支节点 {node_id} 的「{true_label}」出口未连接下游")
    if "false" not in out_handles:
        false_label = node_data.get("false_label") or "否"
        warnings.append(f"条件分支节点 {node_id} 的「{false_label}」出口未连接下游")
