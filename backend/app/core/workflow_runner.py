"""工作流执行引擎（同步/测试运行版）。

与 ``app/tasks/workflow_tasks.py`` 中的 Celery 异步执行逻辑对应，
但本模块为纯 async 实现，供 ``/workflows/{id}/test-run`` 与 ``/workflows/test-node``
在请求内同步执行，便于调试与节点级测试。

执行流程：
1. 用 ``app/core/dag.py`` 的拓扑排序校验 DAG 并确定入口节点。
2. BFS 遍历节点，调用 ``node_executors.execute_node`` 执行。
3. 节点输出写入 ctx（key=节点 id）；条件节点写 ctx["_route"]，
   通过 ``find_next_nodes`` 按 edge.sourceHandle 选择下游。
4. 每个节点产生 trace（输入/输出/状态/时间戳）与 log。
"""
import asyncio
import logging
import re
from collections import deque
from datetime import datetime
from app.core.timezone import beijing_now, beijing_now_iso
from typing import Any, Callable, Optional

from app.core.dag import find_next_nodes, topological_sort
from app.core.node_executors import execute_node
from app.core import variable_types
from app.core.expr_eval import evaluate_condition

logger = logging.getLogger(__name__)

# 变量引用正则：${var} 或 ${a.b.c}
_VAR_PATTERN = re.compile(r'\$\{([^}]+)\}')


def _get_nested(ctx: dict, path: str) -> Any:
    """从 ctx 中按点分路径取值，如 payload.src_ip → ctx["payload"]["src_ip"]。"""
    parts = path.strip().split(".")
    cur: Any = ctx
    for p in parts:
        if isinstance(cur, dict):
            cur = cur.get(p)
        elif isinstance(cur, list) and p.lstrip("-").isdigit():
            idx = int(p)
            cur = cur[idx] if -len(cur) <= idx < len(cur) else None
        else:
            return None
    return cur


def _stringify(value: Any) -> str:
    """把任意类型转成可嵌入字符串的文本（类型感知）。

    - None → 空串
    - dict / list → JSON 文本（不再是 Python 的 {'a': 1} 写法）
    - 数字 0 / 布尔 False → 保留为 "0" / "False"，不再被 ``or ""`` 吞掉
    """
    if value is None:
        return ""
    if isinstance(value, (dict, list, tuple)):
        import json

        try:
            return json.dumps(value, ensure_ascii=False, default=str)
        except Exception:  # noqa: BLE001
            return str(value)
    return str(value)


def resolve_variables(value: Any, ctx: dict) -> Any:
    """递归解析 value 中的 ${var} 变量引用。

    支持的变量路径：
    - ${payload.xxx}        → 触发 payload 中的字段
    - ${variables.my_var}   → 工作流级自定义变量
    - ${execution_id}       → 当前执行 ID
    - ${workflow_id}        → 工作流 ID
    - ${timestamp}          → 执行时间戳（ISO 格式）
    - ${node_id.field}      → 上游节点输出中的字段（node_id 为节点 ID）

    若整个字符串为 ``${xxx}`` 形式，返回原始类型值（数字/对象/列表）；
    否则按类型转成文本后做字符串替换。
    """
    if isinstance(value, str):
        stripped = value.strip()
        full_match = _VAR_PATTERN.fullmatch(stripped)
        if full_match:
            return _get_nested(ctx, full_match.group(1))
        return _VAR_PATTERN.sub(
            lambda m: _stringify(_get_nested(ctx, m.group(1))), value
        )
    if isinstance(value, dict):
        return {k: resolve_variables(v, ctx) for k, v in value.items()}
    if isinstance(value, list):
        return [resolve_variables(v, ctx) for v in value]
    return value


def resolve_value_selector(selector: Any, ctx: dict) -> Any:
    """解析结构化变量引用（对齐 Dify value_selector）。

    支持两种形式：
    - 列表/元组：``["node_id", "field", ...]``（Dify 的 value_selector 形式）
    - 点号路径字符串：``"node_id.field"``（兼容旧 ${} 语义）

    返回 ctx 中对应路径的值，任一段缺失返回 None。
    """
    if isinstance(selector, (list, tuple)):
        parts = [str(p) for p in selector if p is not None]
    elif isinstance(selector, str):
        parts = selector.strip().split(".")
    else:
        return None
    if not parts:
        return None
    return _get_nested(ctx, ".".join(parts))


def _safe_jsonable(value: Any) -> Any:
    """把对象转为可 JSON 序列化的结构（剥离非基本类型）。"""
    try:
        import json

        return json.loads(json.dumps(value, default=str, ensure_ascii=False))
    except Exception:  # noqa: BLE001
        return {"_serializable": False}


def _build_node_input(node_type: str, node_data: dict, ctx: dict, payload: dict) -> dict:
    """为节点构建输入快照（用于 trace）。"""
    if node_type in ("webhook_trigger", "ai_agent"):
        return {"payload": payload}
    if node_type == "condition_branch":
        return {"decision": ctx.get("decision"), "_route": ctx.get("_route")}
    if node_type == "block_ip":
        agent_decision = ctx.get("agent_decision") or {}
        return {
            "target_ip": agent_decision.get("target_ip") or payload.get("src_ip"),
            "duration": agent_decision.get("duration"),
            "reason": agent_decision.get("reason"),
        }
    if node_type == "http_request":
        return {"url": node_data.get("url"), "method": node_data.get("method", "GET")}
    if node_type == "tool":
        return {
            "tool_name": node_data.get("tool_name"),
            "parameters": node_data.get("parameters", {}),
        }
    if node_type == "human_review":
        return {
            "title": node_data.get("title") or node_data.get("label") or "",
            "instructions": node_data.get("instructions") or "",
            "ctx_keys": list(ctx.keys()),
        }
    if node_type == "end":
        return {"end_type": node_data.get("end_type", "success")}
    return {"ctx_keys": list(ctx.keys())}


def _build_children_map(nodes: list[dict]) -> dict[str, list[dict]]:
    """按 parentId 归组容器子节点：``{容器节点 id: [子节点, ...]}``。"""
    children_map: dict[str, list[dict]] = {}
    for n in nodes:
        pid = n.get("parentId") or n.get("parent_id")
        if pid:
            children_map.setdefault(str(pid), []).append(n)
    return children_map


def _collect_subgraph(
    container_id: str, children_map: dict[str, list[dict]], edges: list[dict]
) -> tuple[list[dict], list[dict], list[str]]:
    """切出某个容器的子图。

    返回 ``(children, sub_edges, entry_ids)``：
    - children：parentId == 容器 id 的节点
    - sub_edges：两端都在子节点集合内的边
    - entry_ids：优先取 type == iteration-start 的起始点，没有则取子图入度为 0 的节点
    """
    children = children_map.get(str(container_id), [])
    child_ids = {c["id"] for c in children}
    sub_edges = [
        e
        for e in edges
        if e.get("source") in child_ids and e.get("target") in child_ids
    ]
    entry_ids = [c["id"] for c in children if c.get("type") == "iteration-start"]
    if not entry_ids:
        in_deg: dict[str, int] = {cid: 0 for cid in child_ids}
        for e in sub_edges:
            target = e.get("target")
            if target in in_deg:
                in_deg[target] += 1
        entry_ids = [cid for cid, deg in in_deg.items() if deg == 0]
    return children, sub_edges, entry_ids


async def _run_subgraph(
    container_id: str,
    children_map: dict[str, list[dict]],
    edges: list[dict],
    ctx: dict,
    payload: dict,
    log: Callable[[str, str, str], None],
    traces: list[dict],
    round_index: Optional[int] = None,
) -> dict[str, Any]:
    """执行某个容器（迭代/循环）的子图，返回 ``{node_id: output}``。

    与主循环同一套执行流程；``iteration-start`` 是标记节点，不执行、不写 trace，
    只把它的下游入队。子节点失败时按 on_failure 决定继续还是抛异常。
    ``round_index`` 不为 None 时，子图内所有日志前面会加「[第N轮]」前缀。
    """
    if round_index is not None:
        _inner_log = log

        def log(  # noqa: F811  遮蔽参数，仅本函数内生效
            node_id: str,
            level: str,
            message: str,
            _orig: Callable[[str, str, str], None] = _inner_log,
            _idx: int = round_index,
        ) -> None:
            _orig(node_id, level, f"[第{_idx + 1}轮] {message}")

    children, sub_edges, entry_ids = _collect_subgraph(container_id, children_map, edges)
    if not children:
        log(str(container_id), "warning", "容器内没有子节点，跳过子图执行")
        return {}

    sub_node_map = {c["id"]: c for c in children}
    outputs: dict[str, Any] = {}
    queue: deque[str] = deque(entry_ids)
    visited: set[str] = set()

    log(str(container_id), "info", f"开始执行子图，子节点 {len(children)} 个，入口 {entry_ids}")
    while queue:
        node_id = queue.popleft()
        if node_id in visited:
            continue
        visited.add(node_id)

        node = sub_node_map.get(node_id)
        if node is None:
            log(node_id, "warning", f"子节点不在子图中，跳过: {node_id}")
            continue

        node_type: str = node.get("type", "unknown")
        # 起始点是标记节点：不执行、不写 trace，只沿它的出边继续
        if node_type == "iteration-start":
            for nid in find_next_nodes(sub_edges, node_id):
                if nid not in visited:
                    queue.append(nid)
            continue

        node_data: dict = {**(node.get("data", {}) or {}), "id": node_id}
        node_data = resolve_variables(node_data, ctx)
        # condition_branch：variable 是变量路径，别被 resolve_variables 提前替换成值
        if node_type == "condition_branch":
            _raw_cond = node.get("data") or {}
            for _key in ("conditions", "cases"):
                _new_list = node_data.get(_key)
                _raw_list = _raw_cond.get(_key)
                if isinstance(_new_list, list) and isinstance(_raw_list, list):
                    for _i, _item in enumerate(_new_list):
                        if isinstance(_item, dict) and _i < len(_raw_list) and isinstance(_raw_list[_i], dict):
                            _rv = _raw_list[_i].get("variable")
                            if _rv:
                                _item["variable"] = _rv
        if node_type == "end":
            _raw_end = (node.get("data") or {}).get("output_variables")
            if isinstance(_raw_end, list) and isinstance(node_data.get("output_variables"), list):
                for _i, _item in enumerate(node_data["output_variables"]):
                    if isinstance(_item, dict) and _i < len(_raw_end) and isinstance(_raw_end[_i], dict):
                        _rv = _raw_end[_i].get("value")
                        if _rv is not None:
                            _item["value"] = _rv
        node_input = _build_node_input(node_type, node_data, ctx, payload)

        started_at = beijing_now()
        log(node_id, "info", f"开始执行子节点 type={node_type}")
        try:
            output = await execute_node(node_type, node_data, node_input, ctx, log)
            node_status = "success"
            log(node_id, "info", f"子节点执行完成 type={node_type}")
        except Exception as exc:  # noqa: BLE001
            logger.exception("子节点执行异常: %s", node_id)
            output = {"error": str(exc)}
            node_status = "failed"
            log(node_id, "error", f"子节点执行异常: {exc}")

        # 内层迭代：递归逐项跑它自己的子图
        if node_type == "iteration" and node_status == "success" and node_id in children_map:
            try:
                output = await _drive_iteration(
                    node_id, node_data, output, children_map, edges, ctx, payload, log, traces
                )
            except Exception as exc:  # noqa: BLE001
                output = {"error": str(exc)}
                node_status = "failed"
                log(node_id, "error", f"内层迭代子图执行异常: {exc}")

        # 内层循环：递归按轮次/条件跑它自己的子图
        if node_type == "loop" and node_status == "success" and node_id in children_map:
            try:
                output = await _drive_loop(
                    node_id, node_data, output, children_map, edges, ctx, payload, log, traces
                )
            except Exception as exc:  # noqa: BLE001
                output = {"error": str(exc)}
                node_status = "failed"
                log(node_id, "error", f"内层循环子图执行异常: {exc}")

        finished_at = beijing_now()

        traces.append({
            "node_id": node_id,
            "node_type": node_type,
            "status": node_status,
            "input": _safe_jsonable(node_input),
            "output": _safe_jsonable(output),
            "output_types": variable_types.describe_output_types(node_type, output),
            "started_at": started_at.isoformat(),
            "finished_at": finished_at.isoformat(),
            "container_id": container_id,
            "round_index": round_index,
        })
        ctx[node_id] = output
        outputs[node_id] = output

        if node_status == "failed":
            if node_data.get("on_failure", "stop") == "continue":
                log(node_id, "warning", "子节点失败，但 on_failure=continue，继续执行下游")
            else:
                raise RuntimeError(f"子图节点执行失败: {node_id}")

        if node_type == "human_review" and isinstance(output, dict):
            if output.get("status") == "waiting_for_approval":
                log(node_id, "info", "子图在人工审批节点暂停")
                return outputs

        route: Optional[str] = None
        if node_type == "condition_branch":
            route = ctx.get("_route")
        elif node_type == "intent_recognition" and isinstance(output, dict):
            route = output.get("_route")
        next_ids = find_next_nodes(sub_edges, node_id, route)
        for nid in next_ids:
            if nid not in visited:
                queue.append(nid)

    return outputs


async def _drive_iteration(
    node_id: str,
    node_data: dict,
    output: Any,
    children_map: dict[str, list[dict]],
    edges: list[dict],
    ctx: dict,
    payload: dict,
    log: Callable[[str, str, str], None],
    traces: list[dict],
) -> dict:
    """迭代节点逐项跑子图并收集结果，返回新的 output。

    主循环和 ``_run_subgraph`` 共用这一份逻辑，因此迭代里套迭代时会递归驱动内层子图。
    出错直接抛异常，由调用方 try/except 处理。
    """
    items = (
        output.get("items")
        if isinstance(output, dict) and isinstance(output.get("items"), list)
        else []
    )
    collected: list[Any] = []
    err_mode = node_data.get("error_handle_mode") or "terminated"
    try:
        parallel = int(node_data.get("parallel_nums") or 1)
    except (TypeError, ValueError):
        parallel = 1
    parallel = max(parallel, 1)
    # Worker/beat 连接池很小（compose 里 2~3）。Dify 导入常用 parallel_nums=10，
    # 每轮工具再开 Session，会打满 QueuePool。按本进程池大小封顶，给写 traces 留 1 条。
    try:
        from app.config import settings
        pool_cap = max(1, int(settings.DB_POOL_SIZE or 1))
        parallel = min(parallel, pool_cap)
    except Exception:  # noqa: BLE001
        pass

    def collect(val: Any) -> None:
        if node_data.get("flatten_output") and isinstance(val, list):
            collected.extend(val)
        else:
            collected.append(val)

    async def run_one(idx: int, item: Any, round_ctx: dict) -> Any:
        # 子节点用 ${容器id.item} / ${容器id.index} 引用当前元素和下标
        round_ctx[node_id] = {"item": item, "index": idx}
        round_out = await _run_subgraph(
            node_id, children_map, edges, round_ctx, payload, log, traces, round_index=idx
        )
        sel = node_data.get("output_selector")
        return resolve_value_selector(sel, round_ctx) if sel else round_out

    if parallel > 1 and len(items) > 1:
        sem = asyncio.Semaphore(parallel)

        async def one(idx: int, item: Any):
            # 并行时每轮用独立 ctx 副本，避免各轮互相覆盖
            round_ctx = dict(ctx)
            if isinstance(ctx.get("variables"), dict):
                round_ctx["variables"] = dict(ctx["variables"])
            async with sem:
                try:
                    return ("ok", await run_one(idx, item, round_ctx))
                except Exception as exc:  # noqa: BLE001
                    if err_mode == "continue":
                        log(
                            node_id,
                            "warning",
                            f"第 {idx + 1} 轮执行失败（error_handle_mode=continue，继续下一轮）: {exc}",
                        )
                        return ("err", str(exc))
                    raise

        results = await asyncio.gather(*[one(i, it) for i, it in enumerate(items)])
        # gather 返回顺序=提交顺序，按原顺序收集
        for status, val in results:
            if status == "err":
                collected.append({"error": val})
            else:
                collect(val)
    else:
        for idx, item in enumerate(items):
            try:
                val = await run_one(idx, item, ctx)
            except Exception as exc:  # noqa: BLE001
                if err_mode == "continue":
                    log(
                        node_id,
                        "warning",
                        f"第 {idx + 1} 轮执行失败（error_handle_mode=continue，继续下一轮）: {exc}",
                    )
                    collected.append({"error": str(exc)})
                    continue
                raise
            collect(val)
    new_output = {**(output or {}), "output": collected}
    log(
        node_id,
        "info",
        f"迭代执行完成：共 {len(items)} 项，收集结果 {len(collected)} 条",
    )
    return new_output


async def _drive_loop(
    node_id: str,
    node_data: dict,
    output: Any,
    children_map: dict[str, list[dict]],
    edges: list[dict],
    ctx: dict,
    payload: dict,
    log: Callable[[str, str, str], None],
    traces: list[dict],
) -> dict:
    """循环节点：count 按次数跑同一张子图，while 按条件跑。

    主循环和 ``_run_subgraph`` 共用这一份逻辑，循环里套循环会递归驱动内层子图。
    """
    mode = node_data.get("loop_mode") or "count"
    collected: list[Any] = []
    err_mode = node_data.get("error_handle_mode") or "terminated"

    async def run_round(idx: int) -> None:
        # 循环体内可用 ${循环节点ID.index} 引用当前轮次下标
        ctx[node_id] = {"index": idx}
        try:
            round_out = await _run_subgraph(
                node_id, children_map, edges, ctx, payload, log, traces, round_index=idx
            )
        except Exception as exc:  # noqa: BLE001
            if err_mode == "continue":
                log(
                    node_id,
                    "warning",
                    f"第 {idx + 1} 轮执行失败（error_handle_mode=continue，继续下一轮）: {exc}",
                )
                collected.append({"error": str(exc)})
                return
            raise
        sel = node_data.get("output_selector")
        val = resolve_value_selector(sel, ctx) if sel else round_out
        if node_data.get("flatten_output") and isinstance(val, list):
            collected.extend(val)
        else:
            collected.append(val)

    executed = 0
    if mode == "while":
        condition = (node_data.get("loop_condition") or "").strip()
        try:
            max_iter = int(node_data.get("max_iterations") or 100)
        except (TypeError, ValueError):
            max_iter = 100
        if not condition:
            log(node_id, "warning", "循环条件为空，while 循环不执行")
        else:
            while executed < max_iter:
                ctx[node_id] = {"index": executed}
                # 条件为假则结束；异常不抓，交给调用方处理
                if not evaluate_condition(condition, ctx):
                    break
                await run_round(executed)
                executed += 1
                if executed >= max_iter:
                    log(
                        node_id,
                        "warning",
                        f"循环达到最大次数上限 max_iterations={max_iter}，已停止",
                    )
    else:
        try:
            total = int((output or {}).get("count")) if isinstance(output, dict) else 0
        except (TypeError, ValueError):
            total = 0
        total = max(total, 0)
        for idx in range(total):
            await run_round(idx)
            executed += 1

    new_output = {**(output or {}), "output": collected, "iterations": executed}
    log(
        node_id,
        "info",
        f"循环执行完成：共 {executed} 轮，收集结果 {len(collected)} 条",
    )
    return new_output


def _load_run_state(execution_id):
    """从 Execution.result['run_state'] 读上次运行状态；异常/无记录返回 None。"""
    if not execution_id:
        return None
    try:
        from app.database import SessionLocal
        from app.models.execution import Execution

        db = SessionLocal()
        try:
            ex = db.query(Execution).filter(Execution.id == execution_id).first()
            if ex is None:
                return None
            res = ex.result if isinstance(ex.result, dict) else {}
            st = res.get("run_state")
            return st if isinstance(st, dict) else None
        finally:
            db.close()
    except Exception:  # noqa: BLE001
        logger.exception("读取 run_state 失败")
        return None


def _save_run_state(execution_id, state):
    """把执行状态写回 Execution.result['run_state']（JSON 列必须整体赋值）。异常不抛。"""
    if not execution_id:
        return
    try:
        from app.database import SessionLocal
        from app.models.execution import Execution

        db = SessionLocal()
        try:
            ex = db.query(Execution).filter(Execution.id == execution_id).first()
            if ex is None:
                return
            res = dict(ex.result) if isinstance(ex.result, dict) else {}
            res["run_state"] = state
            ex.result = res
            db.commit()
        finally:
            db.close()
    except Exception:  # noqa: BLE001
        logger.exception("写入 run_state 失败")


async def run_workflow(
    graph_config: dict,
    payload: dict,
    log_callback: Optional[Callable[[str, str, str], None]] = None,
    trigger_type: str = "test_run",
    execution_id: Optional[Any] = None,
    workflow_id: Optional[Any] = None,
    env_vars: Optional[dict[str, str]] = None,
    sub_workflow_depth: int = 0,
    resume: bool = False,
) -> dict:
    """异步执行工作流图。

    Args:
        graph_config: 工作流图配置，含 ``nodes``、``edges``、可选 ``variables``。
        payload: 触发 payload。
        log_callback: 可选日志回调，签名 ``(node_id, level, message)``。
        trigger_type: 触发类型，仅用于日志标记。
        execution_id: 执行 ID（注入到 ctx 供 ${execution_id} 引用）。
        workflow_id: 工作流 ID（注入到 ctx 供 ${workflow_id} 引用）。
        env_vars: 已解密的环境变量字典 ``{name: value}``，注入到 ctx.env 供
            节点参数中 ``${env.名称}`` 引用。None 或空字典则不注入 env 字段。

    Returns:
        ``{"status", "traces", "ctx", "logs"}``。
        traces 元素含 node_id/node_type/status/input/output/started_at/finished_at；
        logs 元素含 node_id/level/message/timestamp。
    """
    from app.core.kill_switch import is_kill_switch_on

    if is_kill_switch_on():
        return {
            "status": "failed",
            "error": "emergency_stop",
            "message": "紧急停止开关已开启",
            "traces": [],
            "logs": [],
            "ctx": {},
        }

    nodes: list[dict] = graph_config.get("nodes", []) or []
    edges: list[dict] = graph_config.get("edges", []) or []
    node_map: dict[str, dict] = {n["id"]: n for n in nodes}

    logs: list[dict[str, Any]] = []
    traces: list[dict[str, Any]] = []
    end_outputs: dict[str, Any] = {}

    # 初始化上下文：注入 payload、工作流级变量、内置上下文变量、环境变量
    ctx: dict[str, Any] = {"payload": payload, "_sub_workflow_depth": sub_workflow_depth}

    # 工作流级自定义变量：graph_config.variables = [{ name, description, default_value }]
    variables_list = graph_config.get("variables", []) or []
    workflow_vars: dict[str, Any] = {}
    for v in variables_list:
        name = v.get("name") if isinstance(v, dict) else None
        if name:
            workflow_vars[name] = v.get("default_value")
    ctx["variables"] = workflow_vars

    # 环境变量：${env.名称} 引用（已由调用方解密为明文）
    if env_vars:
        ctx["env"] = dict(env_vars)

    # 内置上下文变量
    ctx["execution_id"] = execution_id
    ctx["workflow_id"] = workflow_id
    ctx["timestamp"] = beijing_now_iso()

    def log(node_id: str, level: str, message: str) -> None:
        ts = beijing_now_iso()
        logs.append({
            "node_id": node_id,
            "level": level,
            "message": message,
            "timestamp": ts,
        })
        if log_callback is not None:
            try:
                log_callback(node_id, level, message)
            except Exception as exc:  # noqa: BLE001
                logger.debug("log_callback 异常: %s", exc)

    if workflow_vars:
        log("workflow", "info", f"已加载 {len(workflow_vars)} 个工作流变量: {list(workflow_vars.keys())}")
    if env_vars:
        log("workflow", "info", f"已加载 {len(env_vars)} 个环境变量: {list(env_vars.keys())}")

    logger.info("run_workflow 启动: trigger_type=%s, nodes=%d, edges=%d", trigger_type, len(nodes), len(edges))

    # 断点续跑：把上次已成功节点的输出回填进 ctx，主循环里直接跳过这些节点
    completed_outputs: dict[str, Any] = {}
    if resume and execution_id:
        st = _load_run_state(execution_id)
        if st:
            saved = st.get("completed") or {}
            if isinstance(saved, dict):
                completed_outputs = dict(saved)
                for nid, out in completed_outputs.items():
                    ctx[nid] = out
                if isinstance(st.get("variables"), dict):
                    ctx.setdefault("variables", {})
                    ctx["variables"].update(st["variables"])
                log("workflow", "info", f"断点续跑：跳过已完成节点 {list(completed_outputs.keys())}")

    # 1. 拓扑排序校验 DAG（检测环）
    try:
        topological_sort(nodes, edges)
    except ValueError as exc:
        log("workflow", "error", f"工作流图校验失败: {exc}")
        return {"status": "failed", "traces": traces, "ctx": _safe_jsonable(ctx), "logs": logs}

    # 2. 顶层节点（parentId 为空）与入口节点
    # 容器内子节点只属于子图，不参与顶层执行；入度只统计两端都在顶层的边
    children_map = _build_children_map(nodes)
    top_nodes = [n for n in nodes if not (n.get("parentId") or n.get("parent_id"))]
    top_ids = {n["id"] for n in top_nodes}
    in_degree: dict[str, int] = {nid: 0 for nid in top_ids}
    for edge in edges:
        src = edge.get("source")
        target = edge.get("target")
        if src in top_ids and target in top_ids:
            in_degree[target] += 1
    entry_nodes: list[str] = [nid for nid, deg in in_degree.items() if deg == 0]
    if children_map:
        log(
            "workflow",
            "info",
            f"容器子图: {len(children_map)} 个容器，涉及子节点 "
            f"{sum(len(v) for v in children_map.values())} 个（不进顶层 BFS）",
        )
    log("workflow", "info", f"入口节点: {entry_nodes}")

    if not entry_nodes:
        log("workflow", "error", "未找到入口节点")
        return {"status": "failed", "traces": traces, "ctx": _safe_jsonable(ctx), "logs": logs}

    # 3. BFS 遍历执行
    queue: deque[str] = deque(entry_nodes)
    visited: set[str] = set()
    status = "success"

    while queue:
        node_id = queue.popleft()
        if node_id in visited:
            continue
        visited.add(node_id)

        node = node_map.get(node_id)
        if node is None:
            log(node_id, "warning", f"节点不在图中，跳过: {node_id}")
            continue

        node_type: str = node.get("type", "unknown")

        # 断点续跑：该节点上次已成功，直接复用输出并沿原路由继续
        if node_id in completed_outputs:
            out = completed_outputs[node_id]
            ctx[node_id] = out
            if node_type == "condition_branch" and isinstance(out, dict) and out.get("_route") is not None:
                ctx["_route"] = out.get("_route")
            traces.append({
                "node_id": node_id,
                "node_type": node_type,
                "status": "success",
                "input": {},
                "output": _safe_jsonable(out),
                "output_types": variable_types.describe_output_types(node_type, out),
                "started_at": beijing_now().isoformat(),
                "finished_at": beijing_now().isoformat(),
                "resumed": True,
            })
            log(node_id, "info", "断点续跑：跳过已完成节点，复用上次输出")
            route = ctx.get("_route") if node_type == "condition_branch" else (
                out.get("_route")
                if node_type == "intent_recognition" and isinstance(out, dict)
                else None
            )
            next_ids = [nid for nid in find_next_nodes(edges, node_id, route) if nid in top_ids]
            for nid in next_ids:
                if nid not in visited:
                    queue.append(nid)
            continue

        node_data: dict = {**(node.get("data", {}) or {}), "id": node_id}
        # 执行前解析节点 data 中的 ${var} 变量引用（深拷贝后替换，不污染原图）
        node_data = resolve_variables(node_data, ctx)
        # condition_branch：variable 是变量路径，别被 resolve_variables 提前替换成值
        if node_type == "condition_branch":
            _raw_cond = node.get("data") or {}
            for _key in ("conditions", "cases"):
                _new_list = node_data.get(_key)
                _raw_list = _raw_cond.get(_key)
                if isinstance(_new_list, list) and isinstance(_raw_list, list):
                    for _i, _item in enumerate(_new_list):
                        if isinstance(_item, dict) and _i < len(_raw_list) and isinstance(_raw_list[_i], dict):
                            _rv = _raw_list[_i].get("variable")
                            if _rv:
                                _item["variable"] = _rv
        if node_type == "end":
            _raw_end = (node.get("data") or {}).get("output_variables")
            if isinstance(_raw_end, list) and isinstance(node_data.get("output_variables"), list):
                for _i, _item in enumerate(node_data["output_variables"]):
                    if isinstance(_item, dict) and _i < len(_raw_end) and isinstance(_raw_end[_i], dict):
                        _rv = _raw_end[_i].get("value")
                        if _rv is not None:
                            _item["value"] = _rv
        node_input = _build_node_input(node_type, node_data, ctx, payload)
        # 迭代节点 data_source=input：把直接上游节点的输出塞进 input 键，供节点当作数据源
        if node_type == "iteration" and node_data.get("data_source") == "input":
            preds = [
                e.get("source")
                for e in edges
                if e.get("target") == node_id and e.get("source") in ctx
            ]
            node_input = {
                **node_input,
                "input": ctx.get(preds[0]) if len(preds) == 1 else [ctx.get(p) for p in preds],
            }

        started_at = beijing_now()
        log(node_id, "info", f"开始执行节点 type={node_type}")
        try:
            output = await execute_node(node_type, node_data, node_input, ctx, log)
            node_status = "success"
            log(node_id, "info", f"节点执行完成 type={node_type}")
        except Exception as exc:  # noqa: BLE001
            logger.exception("节点执行异常: %s", node_id)
            output = {"error": str(exc)}
            node_status = "failed"
            log(node_id, "error", f"节点执行异常: {exc}")

        # 迭代节点：逐项跑子图并收集结果
        if node_type == "iteration" and node_status == "success" and node_id in children_map:
            try:
                output = await _drive_iteration(
                    node_id, node_data, output, children_map, edges, ctx, payload, log, traces
                )
            except Exception as exc:  # noqa: BLE001
                logger.exception("迭代子图执行异常: %s", node_id)
                output = {**(output or {}), "error": str(exc)}
                node_status = "failed"
                log(node_id, "error", f"迭代子图执行异常: {exc}")

        # 循环节点：按次数或条件反复跑子图并收集结果
        if node_type == "loop" and node_status == "success" and node_id in children_map:
            try:
                output = await _drive_loop(
                    node_id, node_data, output, children_map, edges, ctx, payload, log, traces
                )
            except Exception as exc:  # noqa: BLE001
                logger.exception("循环子图执行异常: %s", node_id)
                output = {**(output or {}), "error": str(exc)}
                node_status = "failed"
                log(node_id, "error", f"循环子图执行异常: {exc}")

        finished_at = beijing_now()

        traces.append({
            "node_id": node_id,
            "node_type": node_type,
            "status": node_status,
            "input": _safe_jsonable(node_input),
            "output": _safe_jsonable(output),
            # 输出字段的类型标注：有声明用声明，无声明按运行时推断
            "output_types": variable_types.describe_output_types(node_type, output),
            "started_at": started_at.isoformat(),
            "finished_at": finished_at.isoformat(),
        })

        if node_type == "end" and isinstance(output, dict) and isinstance(output.get("outputs"), dict):
            end_outputs = output["outputs"]

        ctx[node_id] = output

        # 进度落库：成功节点输出 + 变量快照，供后续断点续跑
        if node_status == "success" and not (
            node_type == "human_review"
            and isinstance(output, dict)
            and output.get("status") == "waiting_for_approval"
        ):
            completed_outputs[node_id] = output
            _save_run_state(execution_id, {
                "status": "running",
                "completed": _safe_jsonable(completed_outputs),
                "variables": _safe_jsonable(ctx.get("variables") or {}),
            })

        if node_status == "failed":
            on_failure = node_data.get("on_failure", "stop")
            if on_failure == "continue":
                log(node_id, "warning", f"节点执行失败，但 on_failure=continue，继续执行下游")
            else:
                status = "failed"
                break

        if node_type == "human_review" and isinstance(output, dict):
            if output.get("status") == "waiting_for_approval":
                status = "waiting_for_approval"
                log(node_id, "info", "工作流在人工审批节点暂停")
                break

        route: Optional[str] = None
        if node_type == "condition_branch":
            route = ctx.get("_route")
        elif node_type == "intent_recognition" and isinstance(output, dict):
            route = output.get("_route")
        next_ids = find_next_nodes(edges, node_id, route)
        # 只沿顶层边继续；容器内子节点由子图执行负责，不在顶层 BFS 里跑
        next_ids = [nid for nid in next_ids if nid in top_ids]
        log(node_id, "info", f"下游节点: {next_ids}")
        for nid in next_ids:
            if nid not in visited:
                queue.append(nid)

    log("workflow", "info", f"工作流执行结束 status={status}")

    # 最终状态落库（含失败节点定位，供断点续跑/排查）
    if execution_id:
        final_state = {
            "status": status,
            "completed": _safe_jsonable(completed_outputs),
            "variables": _safe_jsonable(ctx.get("variables") or {}),
        }
        if status == "failed":
            for t in reversed(traces):
                if t.get("status") == "failed":
                    final_state["failed_node"] = t.get("node_id")
                    break
        _save_run_state(execution_id, final_state)

    return {
        "status": status,
        "traces": traces,
        "ctx": _safe_jsonable(ctx),
        "logs": logs,
        "outputs": end_outputs,
    }
