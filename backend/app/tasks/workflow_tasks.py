"""工作流执行 Celery 任务（阶段四重构版）。

支持条件路由、AI 决策、防火墙封禁、人工审批阻塞与节点轨迹记录。
执行采用 BFS 遍历：从入度为 0 的入口节点出发，根据节点类型分发处理，
遇到 ``condition_branch`` 时依据 ``context["decision"]`` 选择生效下游分支；
当决策为 ``need_human_approval`` 时，通过 Redis 阻塞等待人工审批信号。
"""
import asyncio
import logging
import time
from collections import deque
from datetime import datetime
from app.core.timezone import beijing_now, beijing_now_iso
from typing import Any, Callable, Optional

from app.core.celery_app import celery_app
from app.core.dag import find_next_nodes
from app.core.redis_client import get_redis
from app.database import SessionLocal
from app.devices.firewall import block_ip_on_firewall
from app.models import Execution, ExecutionLog, ExecutionTrace, Workflow

logger = logging.getLogger(__name__)


def _persist_logs(execution_id: Optional[int], logs: list[dict]) -> None:
    """将执行过程中收集的日志批量写入 ExecutionLog 表。

    Args:
        execution_id: 关联的 Execution 记录 ID；为 None 时直接返回不持久化。
        logs: 日志列表，每项含 ``node_id`` / ``level`` / ``message``。
    """
    if execution_id is None or not logs:
        return
    db = SessionLocal()
    try:
        for entry in logs:
            db.add(
                ExecutionLog(
                    execution_id=execution_id,
                    node_id=entry.get("node_id"),
                    level=entry.get("level", "info"),
                    message=entry.get("message", ""),
                )
            )
        db.commit()
        logger.info("已持久化 %d 条执行日志: execution_id=%s", len(logs), execution_id)
    except Exception as exc:  # noqa: BLE001
        logger.exception("持久化执行日志失败: %s", exc)
        db.rollback()
    finally:
        db.close()


@celery_app.task(
    name="execute_workflow",
    # P0-5：单任务超时（覆盖全局配置），防止死循环或卡住的 AI 调用
    soft_time_limit=300,
    time_limit=360,
)
def execute_workflow(
    workflow_id: int,
    payload: dict,
    graph_config: dict,
    execution_id: Optional[int] = None,
) -> dict:
    """异步执行工作流（支持条件路由 / AI 决策 / 封禁 / 人工审批）。

    .. deprecated:: DEPRECATED（2026-12-28 工作流引擎统一）
        老引擎。webhook / 审批续跑 / 审批超时三条触发链已全部改走
        ``app.core.workflow_runner.run_workflow``（经 ``run_workflow_task``），
        本函数与 ``_execute_node`` **不在任何触发链中使用**。
        - 新代码禁止调用本函数 / 本模块的 ``_execute_node``，请改用新引擎。
        - 其中 http_request / send_notification 历史上是 mock 占位（假 200 / 假 sent），
          现已改为直接返回 error 字典，防止将来被误用时静默假成功。
        保留仅为历史执行记录排查参考，后续可整体删除。

    Args:
        workflow_id: 工作流 ID。
        payload: 触发该执行的告警 payload（含 src_ip / dest_ip / alert_type 等）。
        graph_config: 工作流图配置，含 ``nodes`` 与 ``edges``。
        execution_id: 关联的 Execution 记录 ID，用于回写状态与节点轨迹。
            为 None 时仅执行不持久化。

    Returns:
        ``{"status": "success"/"failed", "context": context}``。
    """
    logger.info(
        "工作流开始执行: workflow_id=%s, execution_id=%s", workflow_id, execution_id
    )
    logger.debug("Payload: %s", payload)
    logger.debug("Graph config: %s", graph_config)

    # 贯穿执行的日志收集列表与回调
    logs: list[dict] = []

    def log(node_id: str, level: str, message: str) -> None:
        """收集日志到 logs 列表（结束时由 _persist_logs 批量写入 DB）。"""
        logs.append({"node_id": node_id, "level": level, "message": message})
        logger.debug("[exec-log] %s/%s: %s", node_id, level, message)

    log("workflow", "info", f"工作流开始执行: workflow_id={workflow_id}, execution_id={execution_id}")

    nodes: list[dict] = graph_config.get("nodes", [])
    edges: list[dict] = graph_config.get("edges", [])
    node_map: dict[str, dict] = {n["id"]: n for n in nodes}

    # 计算入度，确定入口节点（入度为 0）
    in_degree: dict[str, int] = {n["id"]: 0 for n in nodes}
    for edge in edges:
        target = edge.get("target")
        if target in in_degree:
            in_degree[target] += 1
    entry_nodes: list[str] = [nid for nid, deg in in_degree.items() if deg == 0]
    logger.info("入口节点(入度=0): %s", entry_nodes)
    log("workflow", "info", f"入口节点(入度=0): {entry_nodes}")

    if not entry_nodes:
        logger.error("未找到入口节点，工作流终止: workflow_id=%s", workflow_id)
        log("workflow", "error", "未找到入口节点，工作流终止")
        _persist_logs(execution_id, logs)
        _finalize_execution(execution_id, status="failed", result={"error": "no entry node"})
        return {"status": "failed", "context": {}}

    # 执行上下文：存各节点结果与跨节点共享数据
    context: dict[str, Any] = {"payload": payload}

    # 工作流级自定义变量：graph_config.variables = [{ name, description, default_value }]
    from app.core.workflow_runner import resolve_variables
    variables_list = graph_config.get("variables", []) or []
    workflow_vars: dict[str, Any] = {}
    for v in variables_list:
        name = v.get("name") if isinstance(v, dict) else None
        if name:
            workflow_vars[name] = v.get("default_value")
    context["variables"] = workflow_vars
    # 内置上下文变量
    context["execution_id"] = execution_id
    context["workflow_id"] = workflow_id
    context["timestamp"] = beijing_now_iso()
    if workflow_vars:
        log("workflow", "info", f"已加载 {len(workflow_vars)} 个工作流变量: {list(workflow_vars.keys())}")

    # 环境变量：从数据库加载并解密注入 ctx.env（供 ${env.名称} 引用）
    try:
        from app.core.security import decrypt_env_value
        from app.models.workflow import Workflow as _Workflow

        _env_db = SessionLocal()
        try:
            wf_for_env = _env_db.query(_Workflow).filter(_Workflow.id == workflow_id).first()
            env_vars_plain: dict[str, str] = {}
            if wf_for_env is not None:
                for v in (wf_for_env.env_vars or []):
                    if isinstance(v, dict) and v.get("name"):
                        env_vars_plain[v["name"]] = decrypt_env_value(v.get("value") or "")
            if env_vars_plain:
                context["env"] = env_vars_plain
                log("workflow", "info", f"已加载 {len(env_vars_plain)} 个环境变量: {list(env_vars_plain.keys())}")
        finally:
            _env_db.close()
    except Exception as exc:  # noqa: BLE001
        logger.warning("加载环境变量失败（忽略继续）: %s", exc)

    # P0-1 修复：执行租约——审批通过后原任务（brpop 被信号唤醒）与重投任务并存，
    # 用 Redis SETNX 保证同一 execution 只有一份在执行（防重复封禁/重复副作用）。
    # 租约在正常结束/超时/异常时释放（_release_lease），Redis 异常时放行不阻断。
    # 紧急停止：新流程不触发（总闸开启时拒绝执行）
    if execution_id is not None:
        from app.core.kill_switch import is_kill_switch_on

        if is_kill_switch_on():
            logger.warning(
                "紧急停止已开启，拒绝执行新工作流: execution_id=%s", execution_id
            )
            _finalize_execution(
                execution_id,
                status="failed",
                result={"error": "emergency_stop", "reason": "紧急停止开关已开启"},
            )
            return {"status": "failed", "reason": "emergency_stop"}

    _lease_key = f"workflow:exec:{execution_id}" if execution_id is not None else None
    if _lease_key is not None:
        _lease_redis = get_redis()
        if _lease_redis is not None:
            try:
                _got_lease = _lease_redis.set(_lease_key, "1", nx=True, ex=600)
            except Exception:  # noqa: BLE001
                _got_lease = True  # Redis 异常放行，不阻断主流程
            if not _got_lease:
                logger.warning(
                    "执行租约被占用，跳过重复执行: execution_id=%s", execution_id
                )
                return {"status": "skipped", "reason": "execution_lease_busy"}

    resume_mode: bool = False
    db = SessionLocal()
    execution: Optional[Execution] = None
    if execution_id is not None:
        execution = (
            db.query(Execution).filter(Execution.id == execution_id).first()
        )
        if execution is not None:
            # P5-修复：审批后恢复——status 为 waiting_for_approval 且 result 含完整
            # context 时，从断点恢复（不重放已执行节点，避免副作用重复）。
            if (
                execution.status == "waiting_for_approval"
                and (execution.result or {}).get("context")
            ):
                resume_context = execution.result["context"]
                context = dict(resume_context)
                context["execution_id"] = execution_id
                context["workflow_id"] = workflow_id
                resume_mode = True
                logger.info(
                    "审批后恢复执行，从断点继续: execution_id=%s, resume=True", execution_id
                )
            execution.status = "running"
            db.commit()
            logger.info("Execution 状态更新为 running: id=%s", execution_id)

    # BFS 遍历
    queue: deque[str] = deque(entry_nodes)
    visited: set[str] = set()
    approval_handled_nodes: set[str] = set()

    try:
        while queue:
            # 紧急停止：在途流程尽快停止（每轮检查，开关一开即停）
            from app.core.kill_switch import is_kill_switch_on

            if is_kill_switch_on():
                logger.warning(
                    "紧急停止已开启，终止在途工作流: execution_id=%s", execution_id
                )
                _persist_logs(execution_id, logs)
                _finalize_execution(
                    execution_id,
                    status="failed",
                    result={"error": "emergency_stop", "reason": "紧急停止开关已开启"},
                )
                return {"status": "failed", "reason": "emergency_stop"}
            node_id = queue.popleft()
            if node_id in visited:
                continue
            visited.add(node_id)

            node = node_map.get(node_id)
            if node is None:
                logger.warning("节点不在图中，跳过: %s", node_id)
                continue

            node_type: str = node.get("type", "unknown")
            node_data: dict = node.get("data", {}) or {}
            # 执行前解析节点 data 中的 ${var} 变量引用（深拷贝后替换，不污染原图）
            node_data = resolve_variables(node_data, context)
            node_label: Optional[str] = node_data.get("label") or node.get("label")

            # P5-修复：恢复模式跳过已执行节点（context 中已有输出）或审批节点
            # （human_review，审批已通过，不重复执行避免重复建工单）。
            if resume_mode and node_id in context:
                if node_type == "human_review":
                    logger.info(
                        "恢复模式，审批节点已通过，跳过: id=%s, type=%s",
                        node_id,
                        node_type,
                    )
                    context["human_review_decision"] = "approve"
                else:
                    logger.info(
                        "恢复模式，跳过已执行节点: id=%s, type=%s", node_id, node_type
                    )
                decision_value = None
                if node_type == "condition_branch":
                    decision_value = context.get("decision")
                next_ids = find_next_nodes(edges, node_id, decision_value)
                for _nid in next_ids:
                    if _nid not in visited:
                        queue.append(_nid)
                continue

            logger.info(
                "执行节点: id=%s, type=%s, label=%s", node_id, node_type, node_label
            )
            log(node_id, "info", f"开始执行节点: type={node_type}, label={node_label}")

            # 准备节点输入快照
            node_input = _build_node_input(node_type, node_data, context, payload)

            # 创建轨迹记录（started_at 由 DB server_default 生成）
            trace: Optional[ExecutionTrace] = None
            if execution_id is not None:
                trace = ExecutionTrace(
                    execution_id=execution_id,
                    node_id=node_id,
                    node_type=node_type,
                    node_label=node_label,
                    input=node_input,
                    status="running",
                )
                db.add(trace)
                db.commit()
                db.refresh(trace)
                logger.debug(
                    "轨迹记录已创建: trace_id=%s, node_id=%s", trace.id, node_id
                )

            # 执行节点
            exec_ok = True
            node_error: Optional[str] = None
            try:
                output = _execute_node(
                    node_type, node_data, context, payload, log=log,
                    execution_id=execution_id,
                )
                # 老引擎节点失败时返回 error 字典，不能再记成功
                if isinstance(output, dict) and output.get("error") not in (None, ""):
                    exec_ok = False
                    node_error = str(output.get("error"))
                    logger.error("节点执行失败: id=%s, error=%s", node_id, node_error)
                    log(node_id, "error", f"节点执行失败: {node_error}")
                    if trace is not None:
                        trace.status = "failed"
                        trace.output = output
                        trace.finished_at = beijing_now()
                        db.commit()
                else:
                    logger.info("节点执行成功: id=%s, output=%s", node_id, output)
                    log(node_id, "info", f"节点执行成功: {output}")
            except Exception as exc:
                exec_ok = False
                node_error = str(exc)
                logger.exception("节点执行异常: id=%s, error=%s", node_id, exc)
                log(node_id, "error", f"节点执行异常: {exc}")
                if trace is not None:
                    trace.status = "failed"
                    trace.output = {"error": node_error}
                    trace.finished_at = beijing_now()
                    db.commit()

            # 失败处理：on_failure（continue=继续执行下游；stop=中断，默认，保持现状）
            if not exec_ok:
                on_failure = node_data.get("on_failure", "stop")
                if on_failure != "continue":
                    _persist_logs(execution_id, logs)
                    _finalize_execution(
                        execution_id,
                        status="failed",
                        result={"error": node_error, "context": _safe_context(context)},
                    )
                    return {"status": "failed", "context": _safe_context(context)}
                log(node_id, "warning", f"节点执行失败，但 on_failure=continue，继续执行下游")
                context[node_id] = {"error": node_error}
            else:
                # 写回轨迹输出
                if trace is not None:
                    trace.status = "success"
                    trace.output = output
                    trace.finished_at = beijing_now()
                    db.commit()
                    logger.debug(
                        "轨迹记录已更新: trace_id=%s, status=success", trace.id
                    )

                context[node_id] = output

            # 确定下游节点
            decision_value: Optional[str] = None
            if node_type == "condition_branch":
                decision_value = context.get("decision")
                logger.info(
                    "条件路由: node=%s, decision=%s", node_id, decision_value
                )
                log(node_id, "info", f"条件路由决策: decision={decision_value}")

            next_ids = find_next_nodes(edges, node_id, decision_value)

            # 人工审批阻塞触发条件：
            #   a) condition_branch 决策为 need_human_approval（兼容旧逻辑）
            #   b) human_review 节点（独立人工介入节点，走到即生成工单等待）
            need_approval = (
                node_type == "human_review"
                or (
                    node_type == "condition_branch"
                    and decision_value == "need_human_approval"
                )
            )
            if need_approval and node_id not in approval_handled_nodes:
                approval_handled_nodes.add(node_id)
                if resume_mode:
                    # 恢复模式：审批已通过，跳过审批节点（不重复执行 human_review，
                    # 避免重复创建审批工单 / 副作用重放）。
                    logger.info(
                        "恢复模式，审批节点已通过，跳过: id=%s, type=%s",
                        node_id,
                        node_type,
                    )
                    log(node_id, "info", "审批已通过，跳过审批节点")
                    context["human_review_decision"] = "approve"
                else:
                    logger.info(
                        "进入人工审批阻塞: execution_id=%s, node=%s, type=%s",
                        execution_id,
                        node_id,
                        node_type,
                    )
                    log(node_id, "info", "进入人工审批阻塞，等待审批信号")
                    # 节点级元数据（标题/说明）一并写入工单，便于工作台展示
                    node_meta = {
                        "title": node_data.get("title") or node_data.get("label") or "",
                        "description": node_data.get("description") or "",
                        "instructions": node_data.get("instructions") or "",
                    }
                    signal = _wait_for_approval(
                        execution_id, context, db, execution, node_meta, node_id=node_id,
                        graph_config=graph_config,
                    )
                    if signal == "reject":
                        logger.info(
                            "审批被拒绝（忽略），工作流结束: execution_id=%s", execution_id
                        )
                        log(node_id, "info", "工作人员选择忽略，工作流结束")
                        _persist_logs(execution_id, logs)
                        _finalize_execution(
                            execution_id,
                            status="success",
                            result={
                                "context": _safe_context(context),
                                "outcome": "rejected",
                                "review_node_id": node_id,
                            },
                        )
                        return {
                            "status": "success",
                            "context": _safe_context(context),
                            "outcome": "rejected",
                        }
                    if signal == "timeout":
                        # 审批超时：任务结束释放 worker 槽位，execution 保持
                        # waiting_for_approval，由审批人 approve/reject 时重新拉起。
                        logger.info(
                            "审批等待超时，任务结束释放 worker（exec 保持 waiting_for_approval）: id=%s",
                            execution_id,
                        )
                        log(node_id, "info", "审批等待超时，任务结束释放 worker，等待审批人后续处理")
                        _persist_logs(execution_id, logs)
                        _release_lease(execution_id)  # P0-1：释放租约，让重投任务能抢到
                        return {
                            "status": "success",
                            "context": _safe_context(context),
                            "outcome": "waiting",
                        }
                    logger.info(
                        "审批通过（同意封禁），继续执行: execution_id=%s", execution_id
                    )
                    log(node_id, "info", "工作人员同意封禁，继续执行下游")
                    context["human_review_decision"] = "approve"

            # 入队下游节点
            for nid in next_ids:
                if nid not in visited:
                    queue.append(nid)
                    logger.debug("入队下游节点: %s", nid)

        # 全部节点执行完成
        logger.info(
            "工作流执行完成: workflow_id=%s, execution_id=%s", workflow_id, execution_id
        )
        log("workflow", "info", "工作流执行完成")
        _persist_logs(execution_id, logs)
        _finalize_execution(
            execution_id,
            status="success",
            result={"context": _safe_context(context)},
        )
        return {"status": "success", "context": _safe_context(context)}
    finally:
        db.close()


@celery_app.task(name="run_workflow_task", soft_time_limit=600, time_limit=660)
def run_workflow_task(
    execution_id: int,
    payload: Optional[dict] = None,
    trigger_type: str = "webhook",
    resume: bool = False,
    resume_signal: Optional[str] = None,
) -> dict:
    """新引擎执行任务（``core.workflow_runner.run_workflow``）。

    webhook 触发、审批通过续跑、审批超时自动处理三条触发链统一走本任务，
    与「测试运行 / 定时触发」同一条执行链路：失败判定、断点续跑（run_state）、
    容器子图行为完全一致。老引擎 ``execute_workflow`` 仅保留作历史执行记录兼容，
    不再被任何触发链调用。

    Args:
        execution_id: 关联的 Execution 记录 ID。
        payload: 触发 payload；None 时（审批续跑）从 result.context.payload 取。
        trigger_type: 触发类型标记（webhook / approval_resume / approval_timeout）。
        resume: 是否断点续跑（按 run_state.completed 跳过已完成节点）。
        resume_signal: 审批续跑信号（approve / continue / reject）。

    Returns:
        ``{"execution_id", "status"}`` 或 ``{"error": ...}``。
    """
    import asyncio

    from app.core.security import decrypt_env_value
    from app.core.workflow_runner import run_workflow

    db = SessionLocal()
    try:
        ex = db.query(Execution).filter(Execution.id == execution_id).first()
        if ex is None:
            logger.warning("run_workflow_task: execution 不存在 id=%s", execution_id)
            return {"error": "execution not found"}

        prev_result = ex.result if isinstance(ex.result, dict) else {}
        wf_id = ex.workflow_id

        # 图来源：优先用执行时保存的图快照（审批恢复按快照跑，防等待期间流程被改）
        graph = prev_result.get("graph_config")
        if not isinstance(graph, dict) or not graph.get("nodes"):
            wf = db.query(Workflow).filter(Workflow.id == wf_id).first()
            if wf is None:
                ex.status = "failed"
                ex.result = {**prev_result, "error": "workflow not found"}
                ex.finished_at = beijing_now()
                db.commit()
                return {"error": "workflow not found"}
            graph = wf.graph_config
        if not isinstance(graph, dict):
            graph = {"nodes": [], "edges": []}

        if payload is None:
            payload = (prev_result.get("context") or {}).get("payload") or {}

        ex.status = "running"
        db.commit()

        # 环境变量解密注入 ctx.env（供节点参数 ${env.名称} 引用）
        env_vars_plain: dict[str, str] = {}
        try:
            wf_row = db.query(Workflow).filter(Workflow.id == wf_id).first()
            for v in (getattr(wf_row, "env_vars", None) or []):
                if isinstance(v, dict) and v.get("name"):
                    env_vars_plain[v["name"]] = decrypt_env_value(v.get("value") or "")
        except Exception as exc:  # noqa: BLE001
            logger.warning("加载环境变量失败（忽略继续）: %s", exc)

        try:
            result = asyncio.run(run_workflow(
                graph_config=graph,
                payload=payload,
                trigger_type=trigger_type,
                execution_id=execution_id,
                workflow_id=wf_id,
                env_vars=env_vars_plain,
                resume=resume,
                resume_signal=resume_signal,
            ))
        except Exception as exc:  # noqa: BLE001
            logger.exception("工作流执行异常: execution_id=%s", execution_id)
            db.refresh(ex)
            prev = dict(ex.result) if isinstance(ex.result, dict) else {}
            ex.status = "failed"
            ex.result = {**prev, "error": str(exc)}
            ex.finished_at = beijing_now()
            db.commit()
            return {"error": str(exc)}

        status = result.get("status", "success")
        for trace in result.get("traces", []) or []:
            db.add(ExecutionTrace(
                execution_id=execution_id,
                node_id=trace.get("node_id"),
                node_type=trace.get("node_type"),
                input=trace.get("input"),
                output=trace.get("output"),
                status=trace.get("status", "success"),
            ))
        for entry in result.get("logs", []) or []:
            db.add(ExecutionLog(
                execution_id=execution_id,
                node_id=entry.get("node_id"),
                level=entry.get("level", "info"),
                message=entry.get("message", ""),
            ))

        # 运行期间 run_workflow 已把 run_state / 审批工单信息写进 result，
        # 重新读再合并，别覆盖丢失（outcome/handled_by/review_meta/graph_config）
        db.refresh(ex)
        prev = dict(ex.result) if isinstance(ex.result, dict) else {}
        final_result = {
            **prev,
            "context": result.get("ctx", {}),
            "outputs": result.get("outputs", {}) or {},
        }
        ex.status = status
        ex.result = final_result
        if status != "waiting_for_approval":
            ex.finished_at = beijing_now()
        db.commit()
        logger.info("工作流执行完成: execution_id=%s, status=%s", execution_id, status)
        return {"execution_id": execution_id, "status": status}
    finally:
        db.close()


def _execute_node(
    node_type: str,
    node_data: dict,
    context: dict,
    payload: dict,
    log: Optional[Callable[[str, str, str], None]] = None,
    execution_id: Optional[int] = None,
) -> dict:
    """根据节点类型执行对应逻辑并返回输出。

    .. deprecated:: DEPRECATED（2026-12-28）
        老引擎节点执行器，仅被同文件已废弃的 ``execute_workflow`` 调用。
        新代码请使用 ``app.core.node_executors.execute_node`` + 新引擎
        ``run_workflow``。http_request / send_notification 的 mock 分支
        已改为返回 error 字典。

    Args:
        node_type: 节点类型。
        node_data: 节点附加数据。
        context: 执行上下文（可读写，用于跨节点传递 decision 等）。
        payload: 触发执行的告警 payload。
        log: 可选日志回调 ``(node_id, level, message)``；为 None 时仅写 logger。

    Returns:
        节点执行结果字典。
    """
    node_id = str(node_data.get("id", "") or node_data.get("node_id", "") or "unknown")

    def _emit(level: str, message: str) -> None:
        """同时写 logger 与可选 log 回调。"""
        getattr(logger, level if level in ("info", "warning", "error", "debug") else "info")(message)
        if log is not None:
            try:
                log(node_id, level, message)
            except Exception as exc:  # noqa: BLE001
                logger.debug("log 回调异常: %s", exc)

    if node_type == "webhook_trigger":
        logger.info("webhook_trigger: 接收告警 payload")
        _emit("info", "webhook_trigger: 接收告警 payload")
        return {"received": True, "alert_data": payload}

    if node_type == "http_request":
        # DEPRECATED 老引擎：历史上这里是 mock 假 200。新引擎已接管（真实请求），
        # 此处改为直接报错，防止老引擎被误用时静默假成功。
        url = node_data.get("url", "")
        logger.error("http_request: 老引擎已废弃（mock 分支移除），url=%s", url)
        _emit("error", "http_request: 老引擎已废弃，请使用新引擎（run_workflow）")
        return {
            "error": "老引擎 execute_workflow 已废弃：http_request 不再提供 mock 假成功，"
            "请走新引擎 app.core.workflow_runner.run_workflow",
            "status": None,
        }

    if node_type == "ai_agent":
        logger.info("ai_agent: 调用 AI 决策, payload=%s", payload)
        _emit("info", "ai_agent: 调用 AI 决策")

        from app.core.node_executors import execute_ai_agent

        async def _run_ai_agent():
            def log_cb(nid: str, level: str, message: str) -> None:
                _emit(level, message)

            return await execute_ai_agent(node_data, payload, context, log_cb)

        try:
            agent_result = asyncio.run(asyncio.wait_for(_run_ai_agent(), timeout=120))
        except asyncio.TimeoutError:
            logger.error("ai_agent: AI 决策超时（120s）")
            _emit("error", "ai_agent: AI 决策超时（120s），使用降级决策")
            agent_result = {
                "decision": "need_human_approval",
                "target_ip": payload.get("src_ip", "unknown"),
                "reason": "AI 决策超时，需人工确认",
                "duration": "24h",
                "messages": [],
                "logs": [{"level": "error", "message": "AI 决策超时"}],
            }
        logger.info("ai_agent: 决策结果=%s", agent_result)
        _emit("info", f"ai_agent: 决策结果={agent_result.get('decision')}")
        context["decision"] = agent_result.get("decision")
        context["agent_decision"] = agent_result
        context["agent_messages"] = agent_result.get("messages", [])
        return agent_result

    if node_type == "condition_branch":
        decision = context.get("decision")
        logger.info("condition_branch: 当前决策=%s", decision)
        _emit("info", f"condition_branch: 当前决策={decision}")
        return {"decision": decision}

    if node_type == "block_ip":
        agent_decision = context.get("agent_decision", {}) or {}
        target_ip = agent_decision.get("target_ip") or payload.get(
            "src_ip", "unknown"
        )
        duration = agent_decision.get("duration", "24h")
        reason = agent_decision.get("reason", "auto block by SOAR")
        logger.info(
            "block_ip: 调用防火墙封禁 ip=%s, duration=%s, reason=%s",
            target_ip,
            duration,
            reason,
        )
        _emit("info", f"block_ip: 封禁 ip={target_ip}, duration={duration}")
        result = asyncio.run(
            block_ip_on_firewall(target_ip, duration, reason)
        )
        logger.info("block_ip: 封禁结果=%s", result)
        _emit("info", f"block_ip: 封禁结果={result.get('status')}")
        context["block_result"] = result
        return result

    if node_type == "send_notification":
        # DEPRECATED 老引擎：历史上这里是 mock 假 sent。新引擎已接管（真实发送），
        # 此处改为直接报错，防止老引擎被误用时静默假成功。
        logger.error("send_notification: 老引擎已废弃（mock 分支移除）")
        _emit("error", "send_notification: 老引擎已废弃，请使用新引擎（run_workflow）")
        return {
            "sent": False,
            "error": "老引擎 execute_workflow 已废弃：send_notification 不再提供 mock 假发送，"
            "请走新引擎 app.core.workflow_runner.run_workflow",
            "channel": node_data.get("channel", "email"),
        }

    if node_type == "end":
        logger.info("end: 工作流结束节点")
        _emit("info", "end: 工作流结束节点")
        return {"status": "ended", "end_type": node_data.get("end_type", "success")}

    if node_type == "human_review":
        # P1-9（修复）：进入每个审批节点执行前，清掉上一次审批残留的防重锁，
        # 否则多审批节点流程里第二个审批点会因 approval:done 锁未过期而被拦死。
        if execution_id is not None:
            try:
                _hr_redis = get_redis()
                if _hr_redis is not None:
                    _hr_redis.delete(f"approval:done:{execution_id}")
                    _hr_redis.delete(f"approval:done:{str(execution_id)}")
            except Exception:  # noqa: BLE001
                pass
        from app.core.node_executors import execute_human_review_node

        async def _run_human_review():
            def log_cb(nid: str, level: str, message: str) -> None:
                _emit(level, message)

            return await execute_human_review_node(node_data, payload, context, log_cb)

        return asyncio.run(_run_human_review())

    logger.error("未知节点类型，拒绝假成功: type=%s", node_type)
    _emit("error", f"未知节点类型，无法执行: type={node_type}")
    return {
        "error": f"老引擎 execute_workflow 已废弃：未知节点类型 {node_type} 不再返回假成功",
        "executed": False,
    }


def _build_node_input(
    node_type: str, node_data: dict, context: dict, payload: dict
) -> dict:
    """为节点轨迹构建输入快照。

    Args:
        node_type: 节点类型。
        node_data: 节点附加数据。
        context: 当前执行上下文。
        payload: 告警 payload。

    Returns:
        该节点的输入字典（用于轨迹记录）。
    """
    if node_type == "webhook_trigger":
        return {"payload": payload}
    if node_type == "ai_agent":
        return {"payload": payload}
    if node_type == "condition_branch":
        return {"decision": context.get("decision")}
    if node_type == "block_ip":
        agent_decision = context.get("agent_decision", {}) or {}
        return {
            "target_ip": agent_decision.get("target_ip") or payload.get("src_ip"),
            "duration": agent_decision.get("duration"),
            "reason": agent_decision.get("reason"),
        }
    if node_type == "http_request":
        return {"url": node_data.get("url")}
    if node_type == "human_review":
        return {
            "title": node_data.get("title") or node_data.get("label") or "",
            "instructions": node_data.get("instructions") or "",
            "ctx_keys": list(context.keys()),
        }
    if node_type == "end":
        return {"end_type": node_data.get("end_type", "success")}
    return {}


def _wait_for_approval(
    execution_id: Optional[int],
    context: dict,
    db,
    execution: Optional[Execution],
    node_meta: Optional[dict] = None,
    node_id: Optional[str] = None,
    graph_config: Optional[dict] = None,
) -> str:
    """阻塞等待人工审批信号。

    将 Execution 状态置为 ``waiting_for_approval``，并把完整上下文与
    节点元数据写入 result 字段供工作台读取；随后向 Redis
    ``approval_queue`` 推送 execution_id，并通过 ``brpop`` 阻塞等待
    ``approval:{execution_id}`` 信号。

    Args:
        execution_id: 执行记录 ID。
        context: 执行上下文（含 payload、各节点输出等完整信息）。
        db: 数据库会话。
        execution: Execution ORM 对象。
        node_meta: 触发审批的节点元数据（title/description/instructions）。

    Returns:
        审批信号字符串（"approve" 或 "reject"）。
    """
    redis_client = _get_redis_long_poll()  # 长连接：brpop 等审批
    node_meta = node_meta or {}

    if execution is not None:
        execution.status = "waiting_for_approval"
        execution.result = {
            # 完整上下文，供工作台展示所有节点输入输出
            "context": _safe_context(context),
            # 兼容旧审批中心字段（仅含告警与 Agent 决策）
            "alert_data": context.get("payload"),
            "agent_messages": context.get("agent_messages", []),
            "agent_decision": context.get("agent_decision", {}),
            # 节点级元数据
            "review_meta": node_meta,
            # 触发审批的节点 id（恢复执行时定位断点）
            "review_node_id": node_id,
            # ⑤：执行时的图快照，审批恢复时按快照跑，避免等待期间流程被改后跑错版本
            "graph_config": graph_config,
        }
        db.commit()
        logger.info(
            "Execution 状态更新为 waiting_for_approval: id=%s", execution_id
        )

    if execution_id is not None:
        _requeue_approval(execution_id)  # 去重入队（P5-修复）
        logger.info("已推入审批队列: approval_queue <- %s", execution_id)

    logger.info("开始阻塞等待审批信号: approval:%s", execution_id)
    # P1-5: brpop 不永久阻塞（timeout=0 → 300s 一轮）；Redis 故障/超时都置回
    # pending 并重投，避免 task retries=0 时工单永久卡死在 waiting_for_approval。
    signal = None
    while signal is None:
        try:
            # P1-7 修复：brpop 260s < 任务 soft_time_limit 300s，让超时先走正常
            # 分支（返回 None），不依赖 Celery 软超时异常兜底。
            result = redis_client.brpop(f"approval:{execution_id}", timeout=260)
        except Exception as exc:  # noqa: BLE001
            # P5-修复：Redis 不可用不再原地无限重等（会占着 worker 槽位），
            # 置回队列后本任务结束释放 worker，由审批人 approve/reject 时重新拉起。
            logger.error("等待审批信号失败（Redis 不可用），置回队列并结束任务: %s", exc)
            _requeue_approval(execution_id)
            return "timeout"
        if result is None:
            # 300 秒无审批信号：任务结束释放 worker 槽位，execution 保持
            # waiting_for_approval，由审批人 approve/reject 时重新拉起执行。
            logger.warning("审批等待超时（300s），任务结束释放 worker: execution_id=%s", execution_id)
            _requeue_approval(execution_id)
            return "timeout"
        signal = result[1]
    logger.info(
        "收到审批信号: execution_id=%s, signal=%s", execution_id, signal
    )

    # 恢复执行状态（仅审批通过时；reject 时 status 已是 success 终态，不回 running）
    if signal == "reject":
        logger.info("审批被拒绝，保持终态: execution_id=%s", execution_id)
    elif execution is not None:
        execution.status = "running"
        db.commit()
        logger.info(
            "Execution 状态恢复为 running: id=%s, signal=%s", execution_id, signal
        )

    return signal


def _get_redis_long_poll():
    """审批阻塞专用 Redis 连接：brpop 需要远大于共享单例 socket_timeout=3 的读超时，
    否则 brpop 会在 3 秒后抛超时（等不到审批），所以用独立连接池（socket_timeout=300）。
    连接由连接池复用，Celery worker 为长驻进程，无需显式 close。
    """
    from redis import Redis
    from app.config import settings

    return Redis.from_url(
        settings.REDIS_URL,
        decode_responses=True,
        socket_timeout=300,
        socket_connect_timeout=1,
    )


def _release_lease(execution_id: Optional[int]) -> None:
    """释放执行租约（正常结束/超时/异常时调用），让后续重投任务能抢到。

    审批通过后原任务与重投任务并存，租约保证同一 execution 只有一份执行；
    任务结束必须释放，否则重投任务会因租约被占而永远跳过。
    """
    if execution_id is None:
        return
    try:
        redis_client = get_redis()
        if redis_client is not None:
            redis_client.delete(f"workflow:exec:{execution_id}")
    except Exception as exc:  # noqa: BLE001
        logger.warning("释放执行租约失败: %s", exc)


def _requeue_approval(execution_id: Optional[int]) -> None:
    """把审批执行重新放回审批队列（Redis 故障/超时后置回 pending）。

    Redis 不可用时 lpush 可能同样失败，这里单独捕获，避免二次异常
    把整个 worker 任务打崩。Redis 恢复后由审批信号（approval:{id}）直接唤醒。
    """
    if execution_id is None:
        return
    try:
        redis_client = get_redis()
        # P5-修复：去重——用 seen 集合标记已入队，避免 300s 超时反复入队堆积
        if not redis_client.sismember("approval_queue:seen", execution_id):
            redis_client.lpush("approval_queue", execution_id)
            # ⑨：队列只写不读（真正消费走 approval:{id}），限长+过期防无限增长
            redis_client.ltrim("approval_queue", 0, 199)
            redis_client.expire("approval_queue", 86400)
            redis_client.sadd("approval_queue:seen", execution_id)
            redis_client.expire("approval_queue:seen", 86400)
        else:
            logger.info("审批队列已存在，跳过重复入队: execution_id=%s", execution_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("重新入队审批失败（Redis 仍不可用）: %s", exc)


def _finalize_execution(
    execution_id: Optional[int], status: str, result: dict
) -> None:
    """更新 Execution 最终状态与完成时间。

    Args:
        execution_id: 执行记录 ID；为 None 时直接返回。
        status: 最终状态（success / failed）。
        result: 最终结果数据。
    """
    if execution_id is None:
        return
    db = SessionLocal()
    try:
        execution = (
            db.query(Execution).filter(Execution.id == execution_id).first()
        )
        if execution is None:
            logger.warning(
                "Finalize 时未找到 Execution: id=%s", execution_id
            )
            return
        # P1-5 修复：保留审批人字段（approve/reject 写入的 handled_by/handled_at），
        # 不整体覆盖，保证审批可追溯不断链。
        old_result = execution.result or {}
        if isinstance(old_result, dict):
            merged = dict(result)
            for _k in ("handled_by", "handled_at", "handled_by_id", "outcome"):
                if _k in old_result and _k not in merged:
                    merged[_k] = old_result[_k]
            result = merged
        execution.status = status
        execution.result = result
        execution.finished_at = beijing_now()
        db.commit()
        # P1-6 修复：审批完成后从 seen 集合移除，避免同一 execution 后续
        # 审批节点（多个 human_review）无法再次入队。
        try:
            redis_client = get_redis()
            if redis_client is not None:
                redis_client.srem("approval_queue:seen", execution_id)
                redis_client.srem("approval_queue:seen", str(execution_id))
                # P1-9：审批锁解锁——流程结束清理 approval:done（int 与 str 都删）
                redis_client.delete(f"approval:done:{execution_id}")
                redis_client.delete(f"approval:done:{str(execution_id)}")
        except Exception:  # noqa: BLE001
            pass
        _release_lease(execution_id)  # P0-1：任务结束释放租约
        logger.info(
            "Execution 已终结: id=%s, status=%s, finished_at=%s",
            execution_id,
            status,
            execution.finished_at,
        )

        # 执行失败时走通知规则路由派发通知
        if status == "failed":
            try:
                from app.core.notification_dispatch import dispatch_notification
                from app.models.workflow import Workflow as _Workflow

                wf = (
                    db.query(_Workflow)
                    .filter(_Workflow.id == execution.workflow_id)
                    .first()
                ) if execution.workflow_id else None
                wf_name = wf.name if wf else f"#{execution.workflow_id}"
                error_msg = ""
                if isinstance(result, dict):
                    err = result.get("error")
                    if err:
                        error_msg = str(err)[:300]
                dispatch_notification(
                    db,
                    event_type="execution_failed",
                    title=f"工作流执行失败：{wf_name}",
                    content=(
                        f"工作流「{wf_name}」执行失败。\n"
                        f"执行 ID：{execution_id}\n"
                        f"{'错误：' + error_msg if error_msg else '请查看执行追溯获取详情'}\n"
                        f"时间：{beijing_now().strftime('%Y-%m-%d %H:%M:%S')}"
                    ),
                    related_type="execution",
                    related_id=execution_id,
                    created_by="system",
                )
                logger.info("execution_failed 通知已派发: execution_id=%s", execution_id)
            except Exception as exc:  # noqa: BLE001
                logger.warning("派发 execution_failed 通知失败: %s", exc)
    finally:
        db.close()


def _safe_context(context: dict) -> dict:
    """对上下文做安全序列化（剥离不可 JSON 序列化的对象）。

    Args:
        context: 执行上下文。

    Returns:
        可安全写入 JSON 列的字典。
    """
    try:
        import json

        return json.loads(json.dumps(context, default=str, ensure_ascii=False))
    except Exception:
        return {"_serializable": False}
