"""节点执行器集合。

为工作流图中的每种节点类型实现异步执行器，签名统一为::

    async def execute_xxx(node_data, input_data, ctx, log) -> dict

其中 ``log`` 为 ``Callable[[str, str, str], None]``，参数依次为
``(node_id, level, message)``。执行器从 ``node_data`` 读取节点配置，
从 ``input_data`` / ``ctx`` 读取输入，返回输出字典。
"""
import asyncio
import logging
import os
import re
from typing import Any, Callable

from app.core import variable_types as vt

logger = logging.getLogger(__name__)

# 日志级别常量
_INFO = "info"
_WARN = "warning"
_ERROR = "error"

# 时长单位 -> 缩写映射（用于 block_ip duration 拼装）
_UNIT_ABBR = {
    "seconds": "s", "second": "s", "sec": "s", "s": "s",
    "minutes": "m", "minute": "m", "min": "m", "m": "m",
    "hours": "h", "hour": "h", "h": "h",
    "days": "d", "day": "d", "d": "d",
    "秒": "s", "分": "m", "分钟": "m", "时": "h", "小时": "h", "日": "d", "天": "d",
}


_ATTACH_MAX_BYTES = 25 * 1024 * 1024
_BACKEND_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_UPLOAD_ROOT = os.path.realpath(os.path.join(_BACKEND_ROOT, "uploads"))


def _attachment_items(raw: Any) -> list:
    if raw is None:
        return [None]
    if raw == "":
        return []
    if isinstance(raw, list):
        items = []
        for item in raw:
            items.extend(_attachment_items(item))
        return items
    return [raw]


def _safe_attachment_name(name: Any) -> str:
    base = os.path.basename(str(name or "attachment")).replace("\x00", "").strip()
    return base or "attachment"


def _upload_file_path(path: str) -> str:
    text = str(path or "").strip()
    if not text or text.startswith("${") or text.startswith("{{"):
        raise ValueError("附件变量没有解析出文件")
    candidate = text if os.path.isabs(text) else os.path.join(_UPLOAD_ROOT, text)
    real = os.path.realpath(candidate)
    if real != _UPLOAD_ROOT and not real.startswith(_UPLOAD_ROOT + os.sep):
        raise ValueError("附件只能使用 uploads 目录里的文件")
    if not os.path.isfile(real):
        raise ValueError(f"附件文件不存在: {_safe_attachment_name(real)}")
    if os.path.getsize(real) > _ATTACH_MAX_BYTES:
        raise ValueError(f"附件超过 25MB: {_safe_attachment_name(real)}")
    return real


def _read_attachment(item: Any) -> tuple[str, bytes]:
    import base64

    if isinstance(item, dict):
        name = _safe_attachment_name(item.get("filename") or item.get("name") or item.get("path"))
        content = item.get("content", item.get("blob", item.get("data")))
        if content is not None:
            if isinstance(content, str):
                try:
                    payload = base64.b64decode(content, validate=True)
                except Exception as exc:  # noqa: BLE001
                    raise ValueError(f"附件内容不是有效文件: {name}") from exc
            elif isinstance(content, (bytes, bytearray)):
                payload = bytes(content)
            else:
                raise ValueError(f"附件内容无法读取: {name}")
            if len(payload) > _ATTACH_MAX_BYTES:
                raise ValueError(f"附件超过 25MB: {name}")
            return name, payload
        path = item.get("path") or item.get("url") or ""
        real = _upload_file_path(str(path))
        with open(real, "rb") as fh:
            return name if name != "attachment" else _safe_attachment_name(real), fh.read()
    if isinstance(item, str):
        real = _upload_file_path(item)
        with open(real, "rb") as fh:
            return _safe_attachment_name(real), fh.read()
    raise ValueError("附件必须是文件变量")


def _node_id(node_data: dict) -> str:
    """从 node_data 安全取节点 id（由 runner 注入）。"""
    return str(node_data.get("id", "") or node_data.get("node_id", "") or "unknown")


_TOOL_MUSTACHE = re.compile(r"\{\{\s*([\w.]+)\s*\}\}")


def _resolve_tool_param_value(value: Any, ctx: dict) -> Any:
    """解析工具参数里的 ${path} 和 {{path}}，整段引用保留原始类型。"""
    if not isinstance(value, str):
        return value
    from app.core.workflow_runner import resolve_variables

    resolved = resolve_variables(value, ctx)
    if not isinstance(resolved, str):
        return resolved
    stripped = resolved.strip()
    full = _TOOL_MUSTACHE.fullmatch(stripped)
    if full:
        return _resolve_variable(ctx, full.group(1))
    if "{{" not in resolved:
        return resolved

    def _replace(match: re.Match) -> str:
        got = _resolve_variable(ctx, match.group(1))
        return "" if got is None else str(got)

    return _TOOL_MUSTACHE.sub(_replace, resolved)


def _resolve_variable(ctx: dict, path: str) -> Any:
    """按点号路径从 ctx 取值，如 ``agent_decision.target_ip``。

    支持字典与对象属性。任一段缺失返回 ``None``。
    """
    if not path:
        return None
    current: Any = ctx
    for segment in str(path).split("."):
        if current is None:
            return None
        if isinstance(current, dict):
            current = current.get(segment)
        else:
            current = getattr(current, segment, None)
    return current


def _safe_ctx(ctx: dict) -> dict:
    """返回 ctx 的可序列化浅拷贝（过滤内部字段，转 JSON 安全类型）。"""
    import json

    if not isinstance(ctx, dict):
        return {}
    safe = {k: v for k, v in ctx.items() if not k.startswith("_")}
    try:
        # 用 json.dumps + loads 规范化（剔除不可序列化对象）
        return json.loads(json.dumps(safe, default=str, ensure_ascii=False))
    except Exception:  # noqa: BLE001
        return {k: str(v) for k, v in safe.items()}


def _compare(actual: Any, operator: str, expected: Any) -> bool:
    """按操作符比较 actual 与 expected，返回布尔结果。

    支持 ==,!=,>,<,>=,<=,contains,not_contains,starts_with,ends_with,
    is_empty,is_not_empty,in,not_in,matches,type_is。

    类型化比较：==/!= 两边都能转数字时按数值比（bool 除外），> < >= <=
    数值失败后尝试 ISO 时间比较；expected 是 "true" 而 actual 是布尔时按布尔比。
    """
    # expected 为字符串、actual 为布尔：先按语义转布尔再比
    if isinstance(expected, str) and isinstance(actual, bool) and operator in ("==", "!="):
        exp_bool = expected.strip().lower() in ("true", "1", "yes")
        return exp_bool if operator == "==" else not exp_bool

    if operator in ("==", "!="):
        if not isinstance(actual, bool) and not isinstance(expected, bool):
            try:
                eq = float(actual) == float(expected)
            except (TypeError, ValueError):
                eq = str(actual) == str(expected)
        else:
            eq = str(actual) == str(expected)
        return eq if operator == "==" else not eq
    if operator in (">", "<", ">=", "<="):
        try:
            a = float(actual)
            b = float(expected)
        except (TypeError, ValueError):
            # 数值比较失败：退化为 ISO 时间比较
            try:
                from datetime import datetime

                a = datetime.fromisoformat(str(actual).replace("Z", "+00:00"))
                b = datetime.fromisoformat(str(expected).replace("Z", "+00:00"))
            except (TypeError, ValueError):
                return False
        if operator == ">":
            return a > b
        if operator == "<":
            return a < b
        if operator == ">=":
            return a >= b
        if operator == "<=":
            return a <= b
    if operator == "contains":
        return str(expected) in str(actual) if actual is not None else False
    if operator == "not_contains":
        return str(expected) not in str(actual) if actual is not None else True
    if operator == "starts_with":
        return str(actual).startswith(str(expected)) if actual is not None else False
    if operator == "ends_with":
        return str(actual).endswith(str(expected)) if actual is not None else False
    if operator == "in":
        if isinstance(expected, (list, tuple)):
            return actual in expected
        if isinstance(actual, str) and isinstance(expected, str):
            return actual in expected
        return False
    if operator == "not_in":
        if isinstance(expected, (list, tuple)):
            return actual not in expected
        if isinstance(actual, str) and isinstance(expected, str):
            return actual not in expected
        return True
    if operator == "matches":
        import re

        try:
            return bool(re.search(str(expected), str(actual)))
        except re.error as exc:  # noqa: BLE001
            logger.warning("条件正则非法，按 False 处理: %s (%s)", expected, exc)
            return False
    if operator == "type_is":
        actual_type = vt.infer_value_type(actual)
        exp_type = str(expected).strip().lower()
        # 'array' 可命中 'array[string]' 这类具体类型
        return actual_type == exp_type or actual_type.startswith(f"{exp_type}[")
    if operator == "is_empty":
        return actual in (None, "", [], {}, ())
    if operator == "is_not_empty":
        return actual not in (None, "", [], {}, ())
    logger.warning("未知操作符，按 False 处理: %s", operator)
    return False


def _eval_condition(cond: dict, ctx: dict) -> dict:
    """对单条条件求值，返回可展示的明细（含实际值、期望值、是否命中）。"""
    var = str(cond.get("variable", "") or "").strip()
    if var.startswith("${") and var.endswith("}"):
        var = var[2:-1].strip()
    elif var.startswith("{{") and var.endswith("}}"):
        var = var[2:-2].strip()
    op = cond.get("operator", "==")
    val = cond.get("value")
    vtype = (cond.get("value_type") or "").lower()
    # 期望值按声明的类型先做转换
    if vtype == "number":
        try:
            val = float(val)
        except (TypeError, ValueError):
            pass
    elif vtype == "boolean" and isinstance(val, str):
        val = val.strip().lower() in ("true", "1", "yes")

    actual = _resolve_variable(ctx, var)
    try:
        ok = _compare(actual, op, val)
    except Exception:  # noqa: BLE001
        logger.exception("条件求值异常: var=%s, op=%s", var, op)
        ok = False
    actual_safe = actual if isinstance(
        actual, (str, int, float, bool, list, dict, type(None))
    ) else str(actual)
    return {
        "variable": var,
        "operator": op,
        "expected": val,
        "actual": actual_safe,
        "satisfied": bool(ok),
    }


async def execute_webhook_trigger(
    node_data: dict, input_data: dict, ctx: dict, log: Callable[[str, str, str], None]
) -> dict:
    """webhook_trigger：记录收到数据并返回 payload。"""
    nid = _node_id(node_data)
    log(nid, _INFO, f"webhook_trigger 收到数据: {input_data}")
    return {"payload": input_data}


def _kv_list_to_dict(items: Any) -> dict:
    """把前端键值表格 [{key, value}, ...] 转成 dict；已是 dict 则规整为字符串值。"""
    if isinstance(items, dict):
        return {
            str(k).strip(): ("" if v is None else str(v))
            for k, v in items.items()
            if str(k).strip()
        }
    out: dict = {}
    if isinstance(items, list):
        for it in items:
            if isinstance(it, dict):
                k = it.get("key") if it.get("key") is not None else it.get("name")
                k = str(k).strip() if k is not None else ""
                v = it.get("value")
                if k:
                    out[k] = "" if v is None else str(v)
            elif isinstance(it, (list, tuple)) and len(it) >= 2 and str(it[0]).strip():
                out[str(it[0]).strip()] = "" if it[1] is None else str(it[1])
    return out


async def execute_http_request(
    node_data: dict, input_data: dict, ctx: dict, log: Callable[[str, str, str], None]
) -> dict:
    """http_request：用 httpx 真实发起 HTTP 请求，支持超时与重试。

    node_data 字段：method/url/headers/query/body/auth/timeout（未配置时默认
    30 秒，与前端表单默认值对齐）/retry。
    """
    nid = _node_id(node_data)
    try:
        import httpx
    except ImportError as exc:  # noqa: BLE001
        log(nid, _ERROR, "httpx 未安装，无法发起 HTTP 请求")
        return {"error": "httpx not installed", "status": None}

    import json

    method = (node_data.get("method") or "GET").upper()
    url = node_data.get("url") or ""
    # 兼容前端表单字段：headers/query_params 为键值表格（[{key,value}]）；后端原生为 dict
    headers = _kv_list_to_dict(node_data.get("headers"))
    query = node_data.get("query")
    if not query:
        query = node_data.get("query_params") or node_data.get("params") or None
    if query:
        query = _kv_list_to_dict(query)
    body = node_data.get("body")
    raw_content = None
    form_data = None
    files = None
    # 前端表单 Body：body_type + body_content / body_form（仅在未直接传 body 时生效）
    if body is None:
        bt = str(node_data.get("body_type") or "none").lower()
        if bt == "json":
            raw = str(node_data.get("body_content") or "").strip()
            if raw:
                try:
                    body = json.loads(raw)
                except (TypeError, ValueError):
                    raw_content = node_data.get("body_content") or ""
                    headers.setdefault("Content-Type", "application/json")
        elif bt == "raw":
            raw_content = node_data.get("body_content") or ""
        elif bt in ("form", "urlencoded"):
            kv = _kv_list_to_dict(node_data.get("body_form"))
            if bt == "form":
                files = [(k, (None, v)) for k, v in kv.items()]
            else:
                form_data = kv
    auth_cfg = node_data.get("auth")
    timeout = node_data.get("timeout") or 30
    retry = int(node_data.get("retry") or 0)
    retry_interval = float(node_data.get("retry_interval") or 0)

    def _num(key: str) -> float:
        try:
            return float(node_data.get(key) or 0)
        except (TypeError, ValueError):
            return 0.0

    # 超时拆分：连接/读取/写入任一 > 0 就走三段式，都没设则沿用总超时
    tc, tr, tw = _num("timeout_connect"), _num("timeout_read"), _num("timeout_write")
    timeout_arg: Any = timeout
    if tc > 0 or tr > 0 or tw > 0:
        timeout_arg = httpx.Timeout(
            connect=tc or timeout,
            read=tr or timeout,
            write=tw or timeout,
            pool=timeout,
        )

    # SSL 校验开关：兼容 false / "false" / "0"
    ssl_verify = node_data.get("ssl_verify", True)
    if isinstance(ssl_verify, str):
        ssl_verify = ssl_verify.strip().lower() not in ("false", "0")
    elif ssl_verify is None:
        ssl_verify = True

    log(nid, _INFO, f"HTTP {method} -> {url}")

    # 组装 auth（兼容前端 auth_type + auth 对象，以及后端旧 auth={type:...}）
    auth = None
    auth_dict = auth_cfg if isinstance(auth_cfg, dict) else {}
    auth_kind = str(node_data.get("auth_type") or auth_dict.get("type") or "none").lower()
    if auth_kind == "basic":
        auth = (str(auth_dict.get("username") or ""), str(auth_dict.get("password") or ""))
    elif auth_kind == "bearer":
        token = auth_dict.get("token") or ""
        if token:
            headers["Authorization"] = f"Bearer {token}"
    elif auth_kind == "api_key":
        key_name = auth_dict.get("key_name") or ""
        if key_name:
            headers[key_name] = str(auth_dict.get("key_value") or "")

    last_error: str = ""
    for attempt in range(retry + 1):
        try:
            async with httpx.AsyncClient(timeout=timeout_arg, verify=ssl_verify) as client:
                resp = await client.request(
                    method,
                    url,
                    headers=headers,
                    params=query,
                    json=body if body is not None else None,
                    data=form_data,
                    files=files,
                    content=raw_content,
                    auth=auth,
                )
            log(nid, _INFO, f"HTTP 响应 status={resp.status_code}")
            try:
                resp_body = resp.json()
            except Exception:  # noqa: BLE001
                resp_body = resp.text
            return {
                "status": resp.status_code,
                "headers": dict(resp.headers),
                "body": resp_body,
            }
        except Exception as exc:  # noqa: BLE001
            last_error = str(exc)
            log(nid, _WARN, f"HTTP 请求失败(第{attempt + 1}次): {exc}")
            if attempt >= retry:
                break
            if retry_interval > 0:
                await asyncio.sleep(retry_interval)
    log(nid, _ERROR, f"HTTP 请求最终失败: {last_error}")
    return {"error": last_error, "status": None}


async def execute_knowledge_retrieval(
    node_data: dict, input_data: dict, ctx: dict, log: Callable[[str, str, str], None]
) -> dict:
    """knowledge_retrieval：按查询语句检索知识库分段。

    node_data 字段：``kb_ids``（空=全部启用知识库）、``query``、``top_k``、
    ``score_threshold``。多库结果合并后统一按分数降序截断 top_k。
    """
    from app.core.kb_retriever import search_kb

    nid = _node_id(node_data)

    # 查询语句：兼容 {{...}} 引用；为空时退回上游输入
    query = node_data.get("query") or ""
    if isinstance(query, str):
        text = query.strip()
        if text.startswith("{{") and text.endswith("}}"):
            query = _resolve_variable(ctx, text[2:-2].strip())
        else:
            query = text
    if not query:
        if isinstance(input_data, dict) and input_data.get("query"):
            query = input_data.get("query")
        else:
            query = str(input_data)
    query = str(query)

    try:
        top_k = int(node_data.get("top_k") or 5)
    except (TypeError, ValueError):
        top_k = 5
    try:
        score_threshold = float(node_data.get("score_threshold") or 0)
    except (TypeError, ValueError):
        score_threshold = 0.0

    kb_ids = [int(x) for x in (node_data.get("kb_ids") or []) if str(x).strip()]
    if not kb_ids:
        # 未指定时检索所有启用知识库
        from app.database import SessionLocal
        from app.models.knowledge_base import KnowledgeBase

        db = SessionLocal()
        try:
            # KnowledgeBase 模型没有 enabled 字段：未指定 kb_ids 时查全部知识库
            rows = db.query(KnowledgeBase.id).all()
            kb_ids = [r[0] for r in rows]
        finally:
            db.close()

    hits: list[dict[str, Any]] = []
    for kb_id in kb_ids:
        hits.extend(await search_kb(kb_id, query, top_k))

    # 过滤低分 → 按分数降序 → 多库合并后统一截断
    if score_threshold > 0:
        hits = [h for h in hits if float(h.get("score") or 0) >= score_threshold]
    hits.sort(key=lambda h: float(h.get("score") or 0), reverse=True)
    hits = hits[:top_k]

    context = "\n\n".join(
        f"【{h.get('title') or ''}】\n{h.get('content') or ''}" for h in hits
    )
    log(nid, _INFO, f"知识库检索: query={query!r}, kb_ids={kb_ids}, 命中 {len(hits)} 条")
    return {
        "results": hits,
        "count": len(hits),
        "context": context,
        "query": query,
        "kb_ids": kb_ids,
    }


async def execute_ai_agent(
    node_data: dict, input_data: dict, ctx: dict, log: Callable[[str, str, str], None]
) -> dict:
    """ai_agent：调用**已创建的智能体**进行推理，返回响应。

    工作流的 AI 智能体节点不再在节点内重新配置模型/提示词/工具，而是引用
    「智能体管理」中已创建的 Agent（``agent_id``），复用其完整配置（模型、
    系统提示词、工具、知识库、技能等）。节点仅需配置：
    - ``agent_id``：要调用的智能体 ID
    - ``user_prompt``：输入提示词，支持 ``${node_id.field}`` 引用上游节点输出

    执行流程：
    1. 解析 user_prompt 中的 ``${node.field}`` 变量引用。
    2. 从 DB 加载 Agent。
    3. 经 ``invoke_agent_for_workflow`` 执行（统一 Hermes runtime）。
    4. 返回决策/回复并合并到 ctx。

    无 ``agent_id`` 时使用 ``WORKFLOW_SOC_AGENT_ID``；均未配置则 ``need_human_approval``。
    """
    import json
    import re

    nid = _node_id(node_data)
    agent_id = node_data.get("agent_id")
    user_prompt_template = node_data.get("user_prompt") or ""

    # 变量解析：${node.field} → ctx 中的值
    var_pattern = re.compile(r"\$\{([\w.]+)\}")

    def _render(text: str) -> str:
        if not text:
            return ""
        return var_pattern.sub(
            lambda m: str(_resolve_variable(ctx, m.group(1)) or ""), text
        )

    user_message = _render(user_prompt_template)
    if not user_message:
        if isinstance(input_data, str):
            user_message = input_data
        elif isinstance(input_data, dict):
            user_message = json.dumps(input_data, ensure_ascii=False, default=str)
        else:
            user_message = str(input_data or "")

    from app.config import settings
    from types import SimpleNamespace

    if not agent_id:
        fallback = int(getattr(settings, "WORKFLOW_SOC_AGENT_ID", 0) or 0)
        if fallback > 0:
            agent_id = fallback
            log(
                nid,
                _WARN,
                f"ai_agent 未配置 agent_id，使用 WORKFLOW_SOC_AGENT_ID={fallback}",
            )
        else:
            log(nid, _ERROR, "ai_agent 缺少 agent_id 且未配置 WORKFLOW_SOC_AGENT_ID")
            src_ip = (
                input_data.get("src_ip", "unknown")
                if isinstance(input_data, dict)
                else "unknown"
            )
            return {
                "decision": "need_human_approval",
                "target_ip": src_ip,
                "reason": "未配置 agent_id 或 WORKFLOW_SOC_AGENT_ID",
                "duration": "24h",
                "response": "",
                "messages": [],
            }

    from app.database import LinkageSessionLocal
    from app.models.agent import Agent
    from app.platform.agent_runtime import invoke_agent_for_workflow

    db = LinkageSessionLocal()
    try:
        agent = db.query(Agent).filter(Agent.id == int(agent_id)).first()
        if agent is None:
            log(nid, _ERROR, f"智能体不存在: agent_id={agent_id}")
            return {"response": "", "error": f"Agent {agent_id} not found"}

        log(
            nid,
            _INFO,
            f"调用智能体(runtime): id={agent.id}, name={agent.name}, engine={agent.engine}, msg_len={len(user_message)}",
        )
        wf_input = input_data if isinstance(input_data, dict) else {"input": user_message}
        override = None
        if any(
            node_data.get(k) is not None
            for k in ("system_prompt", "temperature", "max_tokens", "max_iterations", "model")
        ):
            override = SimpleNamespace(
                system_prompt=node_data.get("system_prompt"),
                temperature=node_data.get("temperature"),
                max_tokens=node_data.get("max_tokens"),
                max_iterations=node_data.get("max_iterations"),
                model_name=node_data.get("model"),
            )
        try:
            result = await invoke_agent_for_workflow(
                db,
                agent,
                user_message,
                wf_input,
                channel="workflow_ai_agent",
                session_key=f"wf_node_{nid}_{agent.id}",
                override=override,
            )
        except Exception as exc:  # noqa: BLE001
            log(nid, _ERROR, f"invoke_agent 失败: {exc}")
            return {"response": "", "error": str(exc)}

        ctx["agent_response"] = result.get("response")
        ctx["agent_decision"] = result
        ctx["decision"] = result.get("decision") or result.get("response")
        ctx["agent_messages"] = result.get("messages", [])
        return result
    finally:
        db.close()


async def execute_condition_branch(
    node_data: dict, input_data: dict, ctx: dict, log: Callable[[str, str, str], None]
) -> dict:
    """condition_branch：if_else / switch 两种模式，输出 ``_route``。

    _route 值与前端 Handle ID 对齐：
    - switch 模式：命中第 i 个 case → ``br_{i}``；未命中 → ``default``
    - if_else 模式：满足 → ``true``；不满足 → ``false``
    这样 edge.sourceHandle 与 _route 能正确匹配。
    """
    nid = _node_id(node_data)
    mode = node_data.get("mode") or "if_else"

    if mode == "switch":
        cases = node_data.get("cases") or []
        details = []
        for idx, case in enumerate(cases):
            if not isinstance(case, dict):
                continue
            label = case.get("label", f"分支{idx + 1}")
            conds = case.get("conditions")
            case_details: list = []
            if isinstance(conds, list) and conds:
                # 新结构：{label, logic, conditions: [{variable,operator,value}, ...]}
                case_details = [_eval_condition(c, ctx) for c in conds if isinstance(c, dict)]
                logic = str(case.get("logic") or "AND").upper()
                if logic == "OR":
                    satisfied = any(d["satisfied"] for d in case_details)
                else:
                    satisfied = all(d["satisfied"] for d in case_details) if case_details else False
            elif "variable" in case:
                # 兼容旧数据：case 自带单条条件字段（variable/operator/value）
                detail = _eval_condition(case, ctx)
                case_details = [detail]
                satisfied = detail["satisfied"]
            else:
                # 两种结构都没有 → 该 case 视为不命中
                satisfied = False
            detail = {
                "case_label": label,
                "conditions": case_details,
                "satisfied": bool(satisfied),
            }
            details.append(detail)
            if detail["satisfied"]:
                route = f"br_{idx}"
                log(nid, _INFO, f"switch 命中分支: {label} → {route}")
                ctx["_route"] = route
                return {"_route": route, "_matched_label": label, "_eval": details}
        log(nid, _INFO, "switch 未命中任何 case，走 default")
        ctx["_route"] = "default"
        return {"_route": "default", "_eval": details}

    # if_else 模式
    conditions = node_data.get("conditions") or []
    logic = (node_data.get("logic") or "AND").upper()
    details = [_eval_condition(cond, ctx) for cond in conditions]
    results = [d["satisfied"] for d in details]
    if logic == "OR":
        satisfied = any(results)
    else:
        satisfied = all(results) if results else False
    route = "true" if satisfied else "false"
    hit = sum(1 for r in results if r)
    log(
        nid,
        _INFO,
        f"if_else 评估结果={satisfied}, route={route}（{len(results)} 条条件命中 {hit} 条）",
    )
    ctx["_route"] = route
    return {"_route": route, "_satisfied": satisfied, "_conditions": details}


async def execute_block_ip(
    node_data: dict, input_data: dict, ctx: dict, log: Callable[[str, str, str], None]
) -> dict:
    """block_ip：调用防火墙封禁/解封。

    node_data 字段：target_ip/value/unit/reason/action(block|unblock)。
    target_ip 缺省时从 ctx.agent_decision 或 input_data.src_ip 取。
    """
    nid = _node_id(node_data)
    agent_decision = ctx.get("agent_decision") or {}
    target_ip = (
        node_data.get("target_ip")
        or agent_decision.get("target_ip")
        or (input_data or {}).get("src_ip")
        or "unknown"
    )
    reason = node_data.get("reason") or agent_decision.get("reason") or "auto block by SOAR"
    value = node_data.get("value")
    if value is None:
        value = node_data.get("duration_value")
    unit = node_data.get("unit") or node_data.get("duration_unit") or "h"
    duration = f"{value}{_UNIT_ABBR.get(unit, 'h')}" if value is not None else agent_decision.get("duration", "24h")
    action = (node_data.get("action") or "block").lower()

    if action == "unblock":
        # 当前防火墙 mock 未提供解封能力，记录日志即可
        log(nid, _WARN, f"解封 IP {target_ip}：当前设备未实现解封接口，仅记录")
        return {"status": "logged", "action": "unblock", "ip": target_ip, "reason": reason}

    log(nid, _INFO, f"封禁 IP: {target_ip}, duration={duration}, reason={reason}")

    from app.database import SessionLocal
    from app.devices.as_tool import resolve_default_block_device
    from app.devices.gateway import DeviceGateway, build_idempotency_key

    db = SessionLocal()
    try:
        # 设备解析：节点显式 device_id 优先；否则走默认解析（O1=Y：唯一即用 / 多台 tags 消歧）
        explicit_id = node_data.get("device_id")
        if explicit_id:
            from types import SimpleNamespace
            resolver_agent = SimpleNamespace(variables={"default_device_id": int(explicit_id)})
            res = resolve_default_block_device(db, resolver_agent, None)
        else:
            res = resolve_default_block_device(db, None, None)   # 工作流无 agent 作用域

        if not res.ok:
            log(nid, _ERROR, f"封禁设备解析失败: {res.error}")
            return {
                "status": "failed", "success": False, "action": "block",
                "ip": target_ip, "error": res.error, "hint": res.hint,
            }

        params = {"ip": target_ip, "duration": duration, "reason": reason}
        workflow_id = ctx.get("workflow_id")
        result = await DeviceGateway.invoke(
            db,
            res.device.id,
            action_id=res.action.id,
            params=params,
            source="workflow",
            workflow_id=workflow_id,
            correlation_id=f"wf-{workflow_id}-{nid}" if workflow_id else None,
            idempotency_key=build_idempotency_key(
                source="workflow",
                device_id=res.device.id,
                action_type=res.action.action_type,
                params=params,
                workflow_id=workflow_id,
            ),
        )
    finally:
        db.close()

    ok = bool(result.get("success"))
    out = {
        "status": "success" if ok else "failed",
        "success": ok,
        "action": "block",
        "ip": target_ip,
        "duration": duration,
        "reason": reason,
        "device_id": res.device.id,
        "device_name": getattr(res.device, "name", ""),
        "status_code": result.get("status_code"),
        "error": result.get("error"),
        "response_body": result.get("response_body"),
        # 兼容旧字段：mock 曾返回 rule_id；真实值在 response_body 里
        "rule_id": None,
        "idempotent_replay": result.get("idempotent_replay", False),
    }
    log(nid, _INFO if ok else _ERROR,
        f"封禁{'成功' if ok else '失败'}: device={out['device_name']}, "
        f"status_code={out['status_code']}, err={out['error']}")
    ctx["block_result"] = out
    return out


async def execute_send_notification(
    node_data: dict, input_data: dict, ctx: dict, log: Callable[[str, str, str], None]
) -> dict:
    """send_notification：按 channel 发送通知。

    支持渠道：
    - **email**：通过 SMTP 真实发送邮件。需配置 smtp_host/port/use_ssl/username/
      password（QQ 邮箱填授权码）/from_email/recipients/cc/subject/body。
      subject/body 中的 ``{{变量路径}}`` 会从 ctx 解析后替换。
    - **webhook**：用 httpx POST 到指定 URL（含 auth headers）。
    - **im** / **sms**：记录日志，预留对接企业微信/钉钉/短信网关。

    node_data 字段（email）：smtp_host/smtp_port/use_ssl/smtp_username/smtp_password/
    from_email/recipients/cc/subject/body/charset/attachments。
    attachments 为文件变量列表，运行前会解析成文件路径或文件对象。
    """
    nid = _node_id(node_data)
    channel = node_data.get("channel") or "email"
    severity = node_data.get("severity") or "info"

    # 变量解析辅助：把 {{a.b.c}} 替换为 ctx 中的值
    def _render(text: str) -> str:
        if not text or not isinstance(text, str):
            return text or ""
        import re
        pattern = re.compile(r"\{\{\s*([\w.]+)\s*\}\}")

        def repl(m):
            return str(_resolve_variable(ctx, m.group(1)) or "")

        return pattern.sub(repl, text)

    subject = _render(node_data.get("subject") or "")
    body = _render(node_data.get("body") or "")

    if channel == "email":
        smtp_host = node_data.get("smtp_host") or ""
        smtp_port = int(node_data.get("smtp_port") or 465)
        use_ssl = node_data.get("use_ssl")
        # use_ssl 可能是 bool 或字符串；兼容前端传 "true"/"false"
        if isinstance(use_ssl, str):
            use_ssl = use_ssl.lower() in ("true", "1", "yes", "on")
        use_ssl = bool(use_ssl) if use_ssl is not None else (smtp_port == 465)
        smtp_username = node_data.get("smtp_username") or ""
        smtp_password = node_data.get("smtp_password") or ""
        from_email = node_data.get("from_email") or smtp_username
        recipients_raw = node_data.get("recipients") or ""
        cc_raw = node_data.get("cc") or ""
        charset = node_data.get("charset") or "utf-8"

        recipients = [r.strip() for r in str(recipients_raw).split(",") if r.strip()]
        cc = [r.strip() for r in str(cc_raw).split(",") if r.strip()]

        if not smtp_host:
            log(nid, _ERROR, "邮件发送失败：未配置 SMTP 服务器")
            return {"sent": False, "error": "SMTP host not configured", "channel": channel}
        if not recipients:
            log(nid, _ERROR, "邮件发送失败：未配置收件人")
            return {"sent": False, "error": "no recipients", "channel": channel}
        if not smtp_username or not smtp_password:
            log(nid, _ERROR, "邮件发送失败：未配置 SMTP 用户名/密码（QQ 邮箱需填授权码）")
            return {"sent": False, "error": "SMTP credentials not configured", "channel": channel}

        log(
            nid,
            _INFO,
            f"发送邮件: host={smtp_host}:{smtp_port}, ssl={use_ssl}, "
            f"from={from_email}, to={recipients}, cc={cc}, subject={subject}",
        )

        try:
            import smtplib
            import ssl
            import socket
            from email import encoders
            from email.mime.base import MIMEBase
            from email.mime.multipart import MIMEMultipart
            from email.mime.text import MIMEText
        except ImportError as exc:  # noqa: BLE001
            log(nid, _ERROR, f"邮件依赖未安装: {exc}")
            return {"sent": False, "error": "smtplib not installed", "channel": channel}

        try:
            attachment_files = [_read_attachment(item) for item in _attachment_items(node_data.get("attachments"))]
        except ValueError as exc:
            log(nid, _ERROR, f"邮件发送失败：{exc}")
            return {"sent": False, "error": str(exc), "channel": channel}

        # 正文含 HTML 标签时按 text/html 发送（如报告邮件），否则保持纯文本
        import re as _re

        _body_is_html = bool(
            _re.search(
                r"<\s*(html|body|div|p|table|tr|td|th|span|br|h[1-6]|ul|ol|li|a|strong|b)\b",
                body or "",
                _re.I,
            )
        )
        body_part = MIMEText(body, "html" if _body_is_html else "plain", charset)

        # 有附件时用 mixed，正文仍按原来的文本/HTML 发送
        msg = MIMEMultipart("mixed" if attachment_files else "alternative")
        msg["Subject"] = subject
        msg["From"] = from_email
        msg["To"] = ", ".join(recipients)
        if cc:
            msg["Cc"] = ", ".join(cc)
        msg.attach(body_part)
        for filename, payload in attachment_files:
            part = MIMEBase("application", "octet-stream")
            part.set_payload(payload)
            encoders.encode_base64(part)
            part.add_header("Content-Disposition", "attachment", filename=filename)
            msg.attach(part)
        if attachment_files:
            log(nid, _INFO, f"邮件附件: {', '.join(name for name, _ in attachment_files)}")

        # 同步发送邮件的内部函数（在 thread pool 中执行，避免阻塞事件循环）
        # 改用标准库 smtplib 替代 aiosmtplib，解决 Docker 容器中 TLS 握手
        # 不稳定 / Connection lost 问题（QQ 邮箱 465 端口需 SMTP_SSL 直连）
        # 每一步都记录日志，便于定位「Connection unexpectedly closed」的失败阶段
        def _send_smtp_sync():
            smtp_timeout = 30
            # 注意：不使用 socket.setdefaulttimeout()（全局副作用），仅用连接级 timeout
            context = ssl.create_default_context()
            server = None
            try:
                # 步骤 1：建立连接
                if use_ssl:
                    server = smtplib.SMTP_SSL(
                        smtp_host, smtp_port, timeout=smtp_timeout, context=context
                    )
                else:
                    server = smtplib.SMTP(smtp_host, smtp_port, timeout=smtp_timeout)
                log(nid, _INFO, "SMTP 步骤1: 连接建立成功")

                # 步骤 2：EHLO
                code, _resp = server.ehlo()
                log(nid, _INFO, f"SMTP 步骤2: EHLO 返回码={code}")
                if code != 250:
                    raise RuntimeError(f"EHLO 失败, 返回码={code}")

                # 非 SSL 需升级 STARTTLS
                if not use_ssl:
                    server.starttls(context=context)
                    server.ehlo()
                    log(nid, _INFO, "SMTP 步骤2b: STARTTLS 升级完成")

                # 步骤 3：登录（QQ 邮箱此处最易失败：授权码错误 / SMTP 未开启）
                try:
                    server.login(smtp_username, smtp_password)
                except smtplib.SMTPAuthenticationError as auth_exc:
                    log(nid, _ERROR, f"SMTP 步骤3: 认证失败 {auth_exc}")
                    raise RuntimeError(
                        f"SMTP 认证失败（请检查：1)QQ邮箱设置→账户→开启SMTP服务；"
                        f"2)密码栏填16位授权码而非QQ密码；3)发件人地址与登录账号一致）"
                    ) from auth_exc
                except smtplib.SMTPServerDisconnected as disc_exc:
                    log(nid, _ERROR, f"SMTP 步骤3: 登录时连接被关闭 {disc_exc}")
                    raise RuntimeError(
                        f"SMTP 登录时服务器关闭连接（常见原因：授权码错误、SMTP服务未开启、"
                        f"或账号被临时锁定。请到QQ邮箱→设置→账户→POP3/SMTP服务 确认已开启并使用最新授权码）"
                    ) from disc_exc
                log(nid, _INFO, "SMTP 步骤3: 登录成功")

                # 步骤 4：发送邮件
                server.sendmail(from_email, recipients + cc, msg.as_string())
                log(nid, _INFO, "SMTP 步骤4: 邮件投递成功")
            finally:
                if server:
                    try:
                        server.quit()
                    except Exception:  # noqa: BLE001
                        pass

        try:
            import asyncio
            # 在默认线程池中执行同步 SMTP 调用，避免阻塞 async 工作流执行
            loop = asyncio.get_event_loop()
            await loop.run_in_executor(None, _send_smtp_sync)
            log(nid, _INFO, f"邮件发送成功: {len(recipients)} 收件人")
            return {
                "sent": True,
                "channel": "email",
                "subject": subject,
                "recipients": recipients,
                "cc": cc,
                "severity": severity,
            }
        except Exception as exc:  # noqa: BLE001
            import traceback
            log(nid, _ERROR, f"邮件发送失败: {type(exc).__name__}: {exc}")
            log(nid, _ERROR, f"SMTP 详情: host={smtp_host}:{smtp_port}, tls={use_ssl}, user={smtp_username}")
            log(nid, _ERROR, traceback.format_exc(limit=3))
            return {"sent": False, "error": str(exc), "error_type": type(exc).__name__, "channel": "email"}

    if channel == "webhook":
        url = node_data.get("webhook_url") or ""
        if not url:
            log(nid, _ERROR, "webhook 发送失败：未配置 URL")
            return {"sent": False, "error": "no webhook url", "channel": channel}
        try:
            import httpx
        except ImportError as exc:  # noqa: BLE001
            log(nid, _ERROR, f"httpx 未安装: {exc}")
            return {"sent": False, "error": "httpx not installed", "channel": channel}
        payload = {
            "subject": subject,
            "body": body,
            "severity": severity,
            "context": _safe_ctx(ctx),
        }
        log(nid, _INFO, f"发送 webhook: url={url}, severity={severity}")
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                resp = await client.post(url, json=payload)
            log(nid, _INFO, f"webhook 响应 status={resp.status_code}")
            return {
                "sent": resp.status_code < 400,
                "channel": "webhook",
                "status": resp.status_code,
                "url": url,
            }
        except Exception as exc:  # noqa: BLE001
            log(nid, _ERROR, f"webhook 发送失败: {exc}")
            return {"sent": False, "error": str(exc), "channel": "webhook"}

    # im / sms 渠道：记录日志，预留对接
    log(nid, _WARN, f"{channel} 渠道尚未对接真实发送，仅记录")
    return {
        "sent": True,
        "channel": channel,
        "subject": subject,
        "body": body,
        "severity": severity,
        "note": f"{channel} 渠道为模拟发送，需对接企业微信/钉钉/短信网关",
    }


async def execute_tool_node(
    node_data: dict, input_data: dict, ctx: dict, log: Callable[[str, str, str], None]
) -> dict:
    """tool：执行 DB 工具节点。

    node_data 字段：``tool_name`` (str) 与 ``parameters`` (dict)。
    ``parameters`` 中的值若为 ``"{{path}}"`` 形式则从 ``ctx`` 按点号路径解析变量，
    否则原样传递。查 DB 找到启用工具后经 ``invoke_tool`` 统一入口执行
    （与 Agent 共用注册表 + 治理链，架构 §7.1）。

    返回 ``{"result": <工具返回>, "error": <错误或 None>, "tool_name": <名>}``。
    """
    # 延迟导入避免循环依赖
    from app.core.tool_runner import run_tool
    from app.database import LinkageSessionLocal
    from app.models.tool import Tool
    from app.platform.tool_runtime import invoke_tool

    nid = _node_id(node_data)
    tool_name = node_data.get("tool_name") or ""
    parameters = dict(node_data.get("parameters") or {})

    # 变量解析：${path}、{{path}}，以及文字里夹着的变量
    resolved: dict[str, Any] = {}
    for k, v in parameters.items():
        resolved[k] = _resolve_tool_param_value(v, ctx)

    # 参数 Schema 校验：声明后执行前强制校验（必填缺失 / 类型不符 / 枚举外）
    import json

    for sch in node_data.get("paramSchemas") or []:
        if not isinstance(sch, dict):
            continue
        nm = str(sch.get("name") or "").strip()
        if not nm:
            continue
        v = resolved.get(nm)
        if v is None or v == "":
            if sch.get("default") not in (None, ""):
                resolved[nm] = sch.get("default")
                v = resolved[nm]
            elif sch.get("required"):
                log(nid, _ERROR, f"工具参数缺失必填项: {nm}")
                return {"error": f"工具参数缺失必填项: {nm}", "tool_name": tool_name}
            else:
                continue
        tp = (sch.get("type") or "string").lower()
        if tp == "number":
            if isinstance(v, str):
                try:
                    text = v.strip()
                    resolved[nm] = int(text) if text.lstrip("-").isdigit() else float(text)
                    v = resolved[nm]
                except (TypeError, ValueError):
                    log(nid, _ERROR, f"工具参数 {nm} 需要 number，实际 {v!r}")
                    return {
                        "error": f"工具参数 {nm} 需要 number，实际 {v!r}",
                        "tool_name": tool_name,
                    }
        elif tp == "boolean":
            if isinstance(v, str):
                resolved[nm] = v.strip().lower() in ("true", "1", "yes", "on")
                v = resolved[nm]
        elif tp in ("array", "object"):
            if isinstance(v, str):
                try:
                    resolved[nm] = json.loads(v)
                    v = resolved[nm]
                except (TypeError, ValueError):
                    pass
        opts = sch.get("options")
        if isinstance(opts, list) and opts and v not in opts:
            log(nid, _ERROR, f"工具参数 {nm} 不在可选值内: {opts}")
            return {"error": f"工具参数 {nm} 不在可选值内: {opts}", "tool_name": tool_name}

    log(nid, _INFO, f"执行工具节点: tool={tool_name}, params={resolved}")

    db = LinkageSessionLocal()
    try:
        # 前置校验：工具存在且启用（错误信息比注册表检查更具体）
        tool = db.query(Tool).filter(Tool.name == tool_name, Tool.enabled.is_(True)).first()
        if tool is None:
            log(nid, _ERROR, f"工具未找到或未启用: {tool_name}")
            return {"error": f"工具未找到或未启用: {tool_name}", "tool_name": tool_name}

        # 统一入口（C2-2）：与 Agent 共用注册表 + 治理链
        # verify=False：工作流 SOP 即保证，无对话证据上下文（与 device_action 节点一致）
        inv = await invoke_tool(
            tool_name,
            resolved,
            db=db,
            log_handler=lambda level, message: log(nid, level, message),
            verify=False,
        )
    finally:
        db.close()

    if not inv.ok:
        log(nid, _ERROR, f"工具执行失败: {inv.error}")
        return {"error": inv.error or str(inv.content), "tool_name": tool_name}

    # 用 raw_content（结构化）保证下游 {{node.result.字段}} 引用不断；
    # content 是 LLM 视角的不可信包装字符串，节点侧不需要
    result_value = inv.raw_content if inv.raw_content is not None else inv.content
    log(nid, _INFO, f"工具执行完成: {result_value}")
    return {"result": result_value, "tool_name": tool_name}


async def execute_human_review_node(
    node_data: dict, input_data: dict, ctx: dict, log: Callable[[str, str, str], None]
) -> dict:
    """human_review：人工介入节点。

    创建审批工单（Execution 记录，status=waiting_for_approval）到数据库，
    使其出现在工作台的待审批列表中。工作人员可在工作台点击「同意」或「拒绝」。

    同步测试模式下不阻塞等待，仅创建工单并返回工单信息。
    线上 Celery 执行时会通过 Redis brpop 阻塞等待审批结果。

    node_data 字段：``title`` / ``instructions`` / ``description``。
    """
    nid = _node_id(node_data)
    title = node_data.get("title") or node_data.get("label") or "人工审批工单"
    instructions = node_data.get("instructions") or ""

    log(nid, _INFO, f"人工介入节点: title={title}")

    # 创建审批工单到数据库（使工作台可见）
    from datetime import datetime
    from app.core.timezone import beijing_now
    from app.database import LinkageSessionLocal
    from app.models import Execution

    workflow_id = ctx.get("workflow_id")
    execution_id = None
    try:
        db = LinkageSessionLocal()
        execution = Execution(
            workflow_id=workflow_id,
            status="waiting_for_approval",
            result={
                "alert_data": input_data,
                "review_meta": {
                    "title": title,
                    "instructions": instructions,
                    "node_id": nid,
                    # 多级审批 + 超时处理配置
                    "approvers": node_data.get("approvers") or [],
                    "approval_levels": node_data.get("approval_levels") or [],
                    "timeout_hours": node_data.get("timeout_hours") or 24,
                    "on_timeout": node_data.get("on_timeout") or "approve",
                    "escalate_to": node_data.get("escalate_to") or "",
                },
                "context": {k: v for k, v in ctx.items() if k != "_loop_config"} if ctx else None,
            },
            created_at=beijing_now(),
        )
        db.add(execution)
        db.commit()
        db.refresh(execution)
        execution_id = execution.id
        db.close()
        log(nid, _INFO, f"已创建审批工单: execution_id={execution_id}")

        # 产生待审批任务时走通知规则路由派发通知
        try:
            from app.core.notification_dispatch import dispatch_notification

            db2 = LinkageSessionLocal()
            try:
                dispatch_notification(
                    db2,
                    event_type="approval_pending",
                    title=f"待审批：{title}",
                    content=(
                        f"产生新的待审批任务。\n"
                        f"标题：{title}\n"
                        f"执行 ID：{execution_id}\n"
                        f"说明：{instructions or '无'}\n"
                        f"时间：{beijing_now().strftime('%Y-%m-%d %H:%M:%S')}"
                    ),
                    related_type="execution",
                    related_id=execution_id,
                    created_by="system",
                )
                log(nid, _INFO, "approval_pending 通知已派发")
            finally:
                db2.close()
        except Exception as exc:  # noqa: BLE001
            log(nid, _ERROR, f"派发 approval_pending 通知失败: {exc}")
    except Exception as exc:  # noqa: BLE001
        log(nid, _ERROR, f"创建审批工单失败: {exc}")

    return {
        "status": "waiting_for_approval",
        "message": "人工审批节点，等待工作人员处理",
        "title": title,
        "instructions": instructions,
        "execution_id": execution_id,
        "current_level": 0,
        "total_levels": max(1, len(node_data.get("approval_levels") or [])),
    }


async def execute_device_action(
    node_data: dict, input_data: dict, ctx: dict, log: Callable[[str, str, str], None]
) -> dict:
    """device_action：调用安全设备执行动作。

    根据节点配置的 device_id 和 action_id，查找设备和动作配置，
    实际调用设备 API 执行封禁/解封/隔离等操作。
    """
    nid = _node_id(node_data)
    device_id = node_data.get("device_id")
    action_id = node_data.get("action_id")
    params = node_data.get("params") or {}

    if not device_id or not action_id:
        log(nid, _ERROR, "设备动作节点：未配置设备或动作")
        return {"error": "未配置设备或动作", "output": None}

    from app.database import LinkageSessionLocal
    from app.models.device import Device, DeviceAction
    from app.devices.gateway import DeviceGateway, build_idempotency_key
    from app.devices.as_tool import is_write_action

    db = LinkageSessionLocal()
    try:
        device = db.query(Device).filter(Device.id == device_id).first()
        action = db.query(DeviceAction).filter(DeviceAction.id == action_id, DeviceAction.device_id == device_id).first()

        if not device:
            return {"error": f"设备不存在: id={device_id}", "output": None}
        if not action:
            return {"error": f"动作不存在: id={action_id}", "output": None}

        # 解析变量引用：与工具节点一致，走 _resolve_tool_param_value
        # （嵌入式 ${...} 替换 / 整段引用保留原始类型 / {{...}} 兼容），非字符串值原样保留
        resolved_params = {k: _resolve_tool_param_value(v, ctx) for k, v in params.items()}

        log(nid, _INFO, f"设备动作: device={device.name}, action={action.name}, url={device.api_url}/{action.api_path}, method={action.http_method}")

        # 统一执行缝：经 DeviceGateway（幂等键 + correlation_id + 统一调用日志）
        # 已是 async，无需线程池包装；幂等键仅对写动作生效（读动作每次都要真实查询）
        workflow_id = ctx.get("workflow_id")
        result = await DeviceGateway.invoke(
            db,
            device_id,
            action_id=action_id,
            params=resolved_params,
            source="workflow",
            workflow_id=workflow_id,
            correlation_id=f"wf-{workflow_id}-{nid}" if workflow_id else None,
            idempotency_key=(
                build_idempotency_key(
                    source="workflow",
                    device_id=device_id,
                    action_type=action.action_type,
                    params=resolved_params,
                    workflow_id=workflow_id,
                ) if is_write_action(action) else None
            ),
        )
        try:
            resp_body = result.get("response_body")
        except Exception:
            resp_body = None

        if result.get("success"):
            log(nid, _INFO, f"设备动作成功: status={result.get('status_code')}")
            return {"output": resp_body, "status_code": result.get("status_code"), "success": True}
        else:
            err = result.get("error")
            log(nid, _ERROR, f"设备动作失败: {err}, body={str(resp_body)[:200]}")
            return {"error": err, "output": resp_body,
                    "status_code": result.get("status_code"), "success": False}

    except Exception as exc:  # noqa: BLE001
        import traceback
        log(nid, _ERROR, f"设备动作执行异常: {type(exc).__name__}: {exc}")
        log(nid, _ERROR, traceback.format_exc(limit=3))
        return {"error": str(exc), "output": None, "success": False}
    finally:
        db.close()


async def execute_end_node(
    node_data: dict, input_data: dict, ctx: dict, log: Callable[[str, str, str], None]
) -> dict:
    """end：工作流结束节点；按「输出变量」把指定值整理成 outputs 返回给调用方。"""
    nid = _node_id(node_data)
    end_type = node_data.get("end_type") or "success"
    outputs: dict = {}
    for item in (node_data.get("output_variables") or []):
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        raw = item.get("value")
        val = raw
        if isinstance(raw, str):
            s = raw.strip()
            if s.startswith("${") and s.endswith("}"):
                s = s[2:-1].strip()
            elif s.startswith("{{") and s.endswith("}}"):
                s = s[2:-2].strip()
            if s:
                got = _resolve_variable(ctx, s)
                if got is not None:
                    val = got
                elif "${" in raw:
                    try:
                        from app.core.workflow_runner import resolve_variables as _resolve_tpl

                        val = _resolve_tpl(raw, ctx)
                    except Exception:  # noqa: BLE001
                        val = raw
        outputs[name] = val
    log(nid, _INFO, f"工作流结束节点: end_type={end_type}, 输出变量={list(outputs.keys())}")
    return {"status": "ended", "end_type": end_type, "outputs": outputs}


async def execute_code_execute(
    node_data: dict, input_data: dict, ctx: dict, log: Callable[[str, str, str], None]
) -> dict:
    """code_execute：执行用户自定义 Python3 代码（进程隔离沙箱）。

    三层防御（渗透测试整改 漏洞2：Python 沙箱逃逸）：
    1. 进程隔离（必须）：用户代码在独立子进程 ``sys.executable -I wrapper`` 中执行，
       子进程 ``env={}``（切断 JWT/数据库/Redis 等凭据泄露路径）、``cwd`` 专用临时目录、
       ``preexec_fn`` 设置 RLIMIT 资源上限并 setuid/setgid 降权到 nobody。
    2. AST 预检（第二层）：执行前 ``ast.parse`` 用户代码，拒绝 dunder 属性访问
       （``__class__.__mro__.__subclasses__`` 逃逸链）与危险内置名引用。
    3. 攻击面收敛：``test_node`` / ``test_run_workflow`` 端点增加权限门槛。

    代码中可用变量：input_data（上游输入）、ctx（工作流上下文）、result（输出变量）。
    """
    nid = _node_id(node_data)
    code = node_data.get("code") or ""
    if not code.strip():
        log(nid, _ERROR, "代码执行节点：未配置代码")
        return {"error": "no code", "output": None}

    log(nid, _INFO, f"代码执行节点启动, 代码长度={len(code)}")

    # 组装具名参数：代码里可直接写 def main(参数名, ...)
    raw_vars = node_data.get("variables") or []
    params: dict[str, Any] = {}
    for v in raw_vars:
        if not isinstance(v, dict):
            continue
        name = str(v.get("name") or "").strip()
        if not name:
            continue
        sel = v.get("value_selector")
        if isinstance(sel, (list, tuple)):
            val = vt.resolve_typed_selector(sel, ctx)["value"]
        elif isinstance(sel, str) and sel.strip().startswith("{{") and sel.strip().endswith("}}"):
            val = vt.resolve_typed_selector(sel.strip()[2:-2].strip(), ctx)["value"]
        else:
            val = sel
        params[name] = val

    # ===== 第二层：AST 预检（拒绝危险代码，不执行） =====
    reason = _check_code_forbidden(code)
    if reason:
        log(nid, _ERROR, f"代码被安全策略拒绝: {reason}")
        return {"error": f"代码被安全策略拒绝: {reason}", "output": None}

    import asyncio
    import json
    import os
    import subprocess
    import sys
    import tempfile

    # 序列化输入；ctx 含不可序列化对象时降级为只传 input_data
    payload = {"code": code, "input_data": input_data, "ctx": ctx, "params": params}
    try:
        json.dumps(payload)
    except (TypeError, ValueError):
        payload = {"code": code, "input_data": input_data, "ctx": {}, "params": params}
        log(nid, _WARN, "ctx 含不可序列化对象，子进程内仅传入 input_data（ctx 不可用）")

    runner = os.path.join(os.path.dirname(__file__), "safe_code_runner.py")
    timeout = int(node_data.get("timeout") or 30)

    def _preexec() -> None:
        """子进程降权与资源限制（Linux 容器以 root 运行，可降权到 nobody=65534）。"""
        import resource

        def _setrlimit(res, lim):
            try:
                resource.setrlimit(res, lim)
            except (ValueError, OSError):
                pass

        _setrlimit(resource.RLIMIT_CPU, (timeout, timeout))
        _setrlimit(resource.RLIMIT_AS, (512 * 1024 * 1024, 512 * 1024 * 1024))  # 512MB
        _setrlimit(resource.RLIMIT_NPROC, (64, 64))
        # 放宽到 10MB：设为 0 会连子进程写结果文件一起拦死，导致「子进程输出无法解析」
        _setrlimit(resource.RLIMIT_FSIZE, (10 * 1024 * 1024, 10 * 1024 * 1024))
        try:
            os.setgid(65534)
            os.setuid(65534)
        except OSError:
            # 父进程非 root 时降权失败不阻断（已是低权运行）
            pass

    def _run() -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-I", runner, inp, out],
            env={},  # 空环境变量：切断宿主机凭据泄露路径
            cwd=tmpdir,  # 专用临时目录作为工作目录
            timeout=timeout,
            capture_output=True,
            # preexec_fn 在多线程父进程下略有不安全，但为满足降权/资源限制要求而使用；
            # subprocess.run 已 fork 子进程后再执行，目标平台为 Linux 容器。
            preexec_fn=_preexec if os.name != "nt" else None,
        )

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = asyncio.get_event_loop()

    with tempfile.TemporaryDirectory(prefix="soar-code-") as tmpdir:
        inp = os.path.join(tmpdir, "input.json")
        out = os.path.join(tmpdir, "output.json")
        with open(inp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)

        try:
            proc = await loop.run_in_executor(None, _run)
        except subprocess.TimeoutExpired:
            log(nid, _ERROR, "代码执行超时，已强制终止")
            return {"error": "代码执行超时，已强制终止", "output": None}
        except Exception as exc:  # noqa: BLE001
            log(nid, _ERROR, f"代码执行进程启动失败: {type(exc).__name__}: {exc}")
            return {"error": f"代码执行进程启动失败: {exc}", "output": None}

        # 读取子进程回传的 JSON 结果
        if os.path.exists(out):
            try:
                with open(out, "r", encoding="utf-8") as f:
                    res = json.load(f)
            except (ValueError, json.JSONDecodeError):
                res = {"error": "子进程输出无法解析"}
        else:
            stderr = (proc.stderr or b"").decode("utf-8", "replace")[:500]
            res = {"error": stderr or "代码执行失败（无输出）"}

    if "error" in res:
        log(nid, _ERROR, f"代码执行失败: {res['error']}")
        return {"error": res["error"], "output": None}
    log(nid, _INFO, f"代码执行完成, output={str(res.get('result'))[:200]}")
    return {"output": res.get("result")}


def _check_code_forbidden(code: str):
    """AST 预检用户自定义代码；通过返回 None，拒绝返回原因字符串。

    第二层防御（第一层为子进程隔离）：
    - 拒绝 ``Attribute`` 节点访问 dunder 属性（``__globals__``/``__subclasses__``/
      ``__mro__``/``__class__``/``__builtins__``/``__init__``/``__import__``/``__dict__`` 等，
      即渗透报告中的 ``().__class__.__mro__[1].__subclasses__()`` 逃逸链）；
    - 拒绝 ``Name`` 节点引用 eval/exec/compile/open/getattr/setattr/globals/locals/vars/dir。
    """
    import ast

    forbidden_attrs = {
        "__globals__", "__subclasses__", "__mro__", "__class__", "__builtins__",
        "__init__", "__import__", "__dict__", "__bases__", "__self__", "__closure__",
        "__code__", "__func__", "__getattribute__", "__getattr__", "__setattr__",
        "__delattr__", "__new__", "__reduce__", "__loader__", "__spec__",
    }
    forbidden_names = {
        "eval", "exec", "compile", "open", "getattr", "setattr",
        "globals", "locals", "vars", "dir", "__import__",
    }

    try:
        tree = ast.parse(code, mode="exec")
    except SyntaxError as exc:
        return f"代码语法错误: {exc}"

    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            if node.attr in forbidden_attrs:
                return f"代码包含被禁止的 dunder 属性访问: {node.attr}"
        elif isinstance(node, ast.Name):
            if node.id in forbidden_names:
                return f"代码引用了被禁止的内置名: {node.id}"
    return None


async def execute_loop(
    node_data: dict, input_data: dict, ctx: dict, log: Callable[[str, str, str], None]
) -> dict:
    """loop：循环节点。支持两种模式：count（固定次数）和 while（条件循环）。

    循环体不在本节点内执行，而是由 workflow_runner 识别 loop 节点后，
    对其子图重复执行。本节点仅设置循环参数到 ctx 供 runner 使用。
    """
    nid = _node_id(node_data)
    mode = node_data.get("loop_mode") or "count"
    if mode == "count":
        raw_count = node_data.get("count") or 1
        # 类型校验：循环次数必须是数字（数字字符串按旧行为兼容）
        try:
            count = int(raw_count)
        except (TypeError, ValueError):
            log(
                nid,
                _WARN,
                f"循环次数类型不匹配：期望 {vt.NUMBER}，实际 {vt.infer_value_type(raw_count)}"
                f"（{raw_count!r}），已回退为 1",
            )
            count = 1
        log(nid, _INFO, f"循环节点: count 模式, 次数={count}")
        ctx["_loop_config"] = {"mode": "count", "count": count, "node_id": nid}
        return {"loop_mode": "count", "count": count}
    else:
        # while 模式：条件表达式存储，由 runner 每轮评估
        condition = node_data.get("loop_condition") or ""
        max_iter = int(node_data.get("max_iterations") or 100)
        log(nid, _INFO, f"循环节点: while 模式, condition={condition}, max={max_iter}")
        ctx["_loop_config"] = {"mode": "while", "condition": condition,
                               "max_iterations": max_iter, "node_id": nid}
        return {"loop_mode": "while", "condition": condition, "max_iterations": max_iter}


async def execute_iteration(
    node_data: dict, input_data: dict, ctx: dict, log: Callable[[str, str, str], None]
) -> dict:
    """iteration：迭代节点。遍历一个数组/列表，对每个元素执行子流程。

    数据源可以是：上游节点输出、ctx 中的变量、或直接配置的 JSON 数组。
    """
    nid = _node_id(node_data)
    # 解析数据源：优先新字段 iterator_selector（结构化引用），未配置再走旧的 data_source 三种模式
    iterator_selector = node_data.get("iterator_selector")
    data_source = node_data.get("data_source") or "input"
    if iterator_selector:
        raw = vt.resolve_typed_selector(iterator_selector, ctx)["value"]
        source_desc = f"iterator_selector={iterator_selector}"
    elif data_source == "input":
        # 上游输入：runner 会把直接上游节点的输出放进 input 键，优先取它
        raw = (
            input_data.get("input")
            if isinstance(input_data, dict) and "input" in input_data
            else input_data
        )
        source_desc = "节点输入"
    elif data_source == "ctx":
        var_name = node_data.get("ctx_var") or ""
        raw = vt.resolve_typed_selector(var_name, ctx)["value"]
        source_desc = f"ctx.{var_name}"
    else:  # custom
        import json
        try:
            raw = json.loads(node_data.get("custom_data") or "[]")
        except Exception:  # noqa: BLE001
            raw = []
        source_desc = "自定义数据"

    # 类型纠正：JSON 数组字符串 → 数组（存量工作流常见）
    raw, coerce_note = vt.coerce_data_source(raw)
    if coerce_note:
        log(nid, _INFO, f"迭代数据源类型纠正: {coerce_note}")

    actual_type = vt.infer_value_type(raw)
    if not isinstance(raw, list):
        # 类型不匹配：期望数组，实际是标量/对象 → 明确报错，并按单元素容错执行
        log(
            nid,
            _WARN,
            f"迭代数据源类型不匹配：期望 array，实际 {actual_type}"
            f"（来源：{source_desc}），已按单元素处理",
        )
        items = [raw]
    else:
        items = raw

    log(
        nid,
        _INFO,
        f"迭代节点: 数据源={data_source}（{source_desc}）, "
        f"类型={actual_type}, 元素数={len(items)}",
    )
    ctx["_iteration_config"] = {"items": items, "node_id": nid, "index": 0}
    return {
        "iteration_count": len(items),
        "items": items,
        "data_source_type": actual_type,
    }


def _normalize_image_url(u: str) -> str:
    """把图片地址规整成可直接发送的形式：http(s)/data: 原样，本地文件转 data URL。"""
    if not u:
        return u
    if u.startswith("http://") or u.startswith("https://") or u.startswith("data:"):
        return u
    import base64
    import mimetypes
    import os

    if os.path.exists(u):
        mime = mimetypes.guess_type(u)[0] or "image/png"
        with open(u, "rb") as f:
            b64 = base64.b64encode(f.read()).decode()
        return f"data:{mime};base64,{b64}"
    return u


async def execute_llm(
    node_data: dict, input_data: dict, ctx: dict, log: Callable[[str, str, str], None]
) -> dict:
    """llm：纯大模型文本生成节点（对标 Dify LLM 节点）。

    与 ``ai_agent`` 的区别：不携带工具调用循环，仅做一次模型推理，
    适用于文本摘要 / 翻译 / 分类 / 信息抽取等场景。

    node_data 字段：
    - model_config_id：关联 LLMConfig.id（优先级最高）
    - model：模型名（model_config_id 为空时配合默认配置使用）
    - system_prompt：系统提示词（支持 ${node.field} 变量引用）
    - user_prompt：用户提示词（支持 ${node.field} 变量引用）
    - temperature / max_tokens
    """
    import re

    nid = _node_id(node_data)
    model_config_id = node_data.get("model_config_id")
    system_prompt = node_data.get("system_prompt") or ""
    user_prompt = node_data.get("user_prompt") or ""
    temperature = node_data.get("temperature")
    max_tokens = node_data.get("max_tokens") or 1024
    # 多模态图片输入
    enable_vision = bool(node_data.get("enable_vision"))
    image_urls = node_data.get("image_urls") or []

    # 变量解析：把 ${node.field} 替换为 ctx 中的值
    var_pattern = re.compile(r"\$\{([\w.]+)\}")

    def _render(text: str) -> str:
        if not text:
            return ""
        return var_pattern.sub(
            lambda m: str(_resolve_variable(ctx, m.group(1)) or ""), text
        )

    system_prompt = _render(system_prompt)
    user_prompt = _render(user_prompt)

    if not user_prompt:
        log(nid, _WARN, "LLM 节点：user_prompt 为空，跳过执行")
        return {"text": "", "error": "user_prompt is empty"}

    # 加载 LLM 配置
    from app.database import LinkageSessionLocal
    from app.models.llm_config import LLMConfig

    db = LinkageSessionLocal()
    try:
        cfg = None
        if model_config_id:
            cfg = db.query(LLMConfig).filter(LLMConfig.id == int(model_config_id)).first()
        if cfg is None:
            # 回退到默认配置
            cfg = db.query(LLMConfig).filter(LLMConfig.is_default.is_(True)).first()
        if cfg is None:
            log(nid, _ERROR, "LLM 节点：未找到可用的模型配置")
            return {"text": "", "error": "no LLM config available"}
    finally:
        db.close()

    api_key = (cfg.api_key or "").strip()
    if not api_key:
        log(nid, _ERROR, "LLM 节点：API Key 为空")
        return {"text": "", "error": "API key is empty"}

    provider = (cfg.provider or "openai").lower()
    model_name = node_data.get("model") or cfg.model_name or "gpt-3.5-turbo"
    log(nid, _INFO, f"LLM 节点：调用 {provider}/{model_name}")

    try:
        if provider == "anthropic":
            # Anthropic 原生 API
            from langchain_anthropic import ChatAnthropic
            from langchain_core.messages import HumanMessage, SystemMessage

            llm_kwargs = {
                "model": model_name,
                "api_key": api_key,
                "max_tokens": int(max_tokens),
            }
            if temperature is not None:
                llm_kwargs["temperature"] = float(temperature)
            if cfg.base_url:
                llm_kwargs["anthropic_api_url"] = cfg.base_url
            llm = ChatAnthropic(**llm_kwargs)
            msgs = []
            if system_prompt:
                msgs.append(SystemMessage(content=system_prompt))
            msgs.append(HumanMessage(content=user_prompt))
            resp = llm.invoke(msgs)
            text = str(resp.content)
        else:
            # OpenAI 兼容接口
            import httpx

            from app.core.llm_helper import _no_proxy_http_client

            base = (cfg.base_url or "https://api.openai.com/v1").strip()
            if base.endswith("/chat/completions"):
                url = base
            elif re.search(r"/v\d+$", base):
                url = f"{base}/chat/completions"
            else:
                url = f"{base}/v1/chat/completions"

            messages = []
            if system_prompt:
                messages.append({"role": "system", "content": system_prompt})
            # 多模态：启用后 user 消息改用 text + image_url 数组形式
            urls = []
            if enable_vision:
                urls = [
                    _normalize_image_url(u)
                    for u in (_render(str(x)) for x in (image_urls or []))
                    if u
                ]
            if urls:
                content: Any = [{"type": "text", "text": user_prompt}] + [
                    {"type": "image_url", "image_url": {"url": u}} for u in urls
                ]
                messages.append({"role": "user", "content": content})
                log(nid, _INFO, f"LLM 节点：多模态输入 {len(urls)} 张图片")
            else:
                messages.append({"role": "user", "content": user_prompt})

            payload = {
                "model": model_name,
                "messages": messages,
                "max_tokens": int(max_tokens),
            }
            if temperature is not None:
                payload["temperature"] = float(temperature)

            headers = {
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            }
            # IP 型 base_url 直连（与 llm_helper 约定一致），域名走默认代理
            with _no_proxy_http_client(base, 60) as client:
                r = client.post(url, json=payload, headers=headers)
            if r.status_code != 200:
                log(nid, _ERROR, f"LLM 节点：HTTP {r.status_code}: {r.text[:300]}")
                return {"text": "", "error": f"HTTP {r.status_code}: {r.text[:400]}"}
            data = r.json()
            text = data.get("choices", [{}])[0].get("message", {}).get("content", "")
    except Exception as exc:  # noqa: BLE001
        log(nid, _ERROR, f"LLM 节点调用失败: {exc}")
        return {"text": "", "error": str(exc)[:500]}

    log(nid, _INFO, f"LLM 节点：生成完成，长度={len(text)}")
    return {"text": text}


_WAIT_MAX_SECONDS = 10


def _text_from_input(input_data: Any) -> str:
    import json

    if isinstance(input_data, str):
        return input_data
    if isinstance(input_data, dict):
        for key in ("text", "user_message", "message", "payload"):
            val = input_data.get(key)
            if isinstance(val, str) and val.strip():
                return val
        return json.dumps(input_data, ensure_ascii=False, default=str)
    return str(input_data or "")


async def execute_manual_trigger(
    node_data: dict, input_data: dict, ctx: dict, log: Callable[[str, str, str], None]
) -> dict:
    nid = _node_id(node_data)
    payload = ctx.get("payload") if isinstance(ctx.get("payload"), dict) else {}
    merged = {**payload, **(input_data if isinstance(input_data, dict) else {"input": input_data})}
    log(nid, _INFO, "manual_trigger 已启动")
    ctx["payload"] = merged
    return {"payload": merged, "trigger": "manual"}


async def execute_schedule_trigger(
    node_data: dict, input_data: dict, ctx: dict, log: Callable[[str, str, str], None]
) -> dict:
    nid = _node_id(node_data)
    cron = node_data.get("cron") or "0 * * * *"
    tz = node_data.get("timezone") or "Asia/Shanghai"
    log(nid, _INFO, f"schedule_trigger 配置 cron={cron}, timezone={tz}（测试运行仅记录，实际调度由平台触发）")
    return {"trigger": "schedule", "cron": cron, "timezone": tz, "payload": ctx.get("payload") or {}}


async def execute_event_trigger(
    node_data: dict, input_data: dict, ctx: dict, log: Callable[[str, str, str], None]
) -> dict:
    nid = _node_id(node_data)
    source = node_data.get("event_source") or "alert"
    event_type = node_data.get("event_type") or "*"
    log(nid, _INFO, f"event_trigger source={source}, type={event_type}")
    return {
        "trigger": "event",
        "event_source": source,
        "event_type": event_type,
        "payload": ctx.get("payload") or input_data,
    }


async def execute_wait(
    node_data: dict, input_data: dict, ctx: dict, log: Callable[[str, str, str], None]
) -> dict:
    import asyncio
    from datetime import datetime

    nid = _node_id(node_data)
    mode = node_data.get("wait_mode") or "duration"
    slept = 0.0
    if mode == "until":
        until_raw = node_data.get("until_time") or ""
        try:
            target = datetime.fromisoformat(str(until_raw).replace("Z", "+00:00"))
            delta = (target - datetime.now(target.tzinfo)).total_seconds()
            slept = float(max(0.0, min(delta, _WAIT_MAX_SECONDS)))
        except (TypeError, ValueError):
            log(nid, _WARN, f"wait until 时间无效: {until_raw!r}，跳过等待")
            slept = 0.0
    else:
        try:
            duration = float(node_data.get("duration") or 0)
        except (TypeError, ValueError):
            duration = 0.0
        slept = min(max(duration, 0.0), float(_WAIT_MAX_SECONDS))
    if slept > 0:
        log(nid, _INFO, f"wait 暂停 {slept:.1f}s（测试运行上限 {_WAIT_MAX_SECONDS}s）")
        await asyncio.sleep(slept)
    return {"wait_mode": mode, "slept_seconds": slept}


async def execute_parallel(
    node_data: dict, input_data: dict, ctx: dict, log: Callable[[str, str, str], None]
) -> dict:
    nid = _node_id(node_data)
    branches = int(node_data.get("branches") or 2)
    wait_all = bool(node_data.get("wait_all", True))
    log(
        nid,
        _INFO,
        f"parallel 节点: branches={branches}, wait_all={wait_all}（线性执行器将依次遍历所有出边）",
    )
    return {"branches": branches, "wait_all": wait_all, "input": input_data}


async def execute_sub_workflow(
    node_data: dict, input_data: dict, ctx: dict, log: Callable[[str, str, str], None]
) -> dict:
    import json

    from app.core.workflow_runner import run_workflow
    from app.database import LinkageSessionLocal
    from app.models.workflow import Workflow

    nid = _node_id(node_data)
    sub_id = node_data.get("sub_workflow_id")
    if not sub_id:
        log(nid, _WARN, "sub_workflow 未配置 sub_workflow_id")
        return {"error": "sub_workflow_id is required"}

    depth = int(ctx.get("_sub_workflow_depth") or 0)
    if depth >= 3:
        log(nid, _ERROR, "子流程嵌套超过 3 层，中止")
        return {"error": "sub_workflow nesting limit exceeded"}

    mapping = node_data.get("input_mapping") or {}
    sub_payload: dict[str, Any] = {}
    if isinstance(mapping, dict):
        for key, expr in mapping.items():
            if isinstance(expr, str) and expr.strip():
                sub_payload[key] = _resolve_variable(ctx, expr.strip()) or expr
            else:
                sub_payload[key] = expr
    else:
        sub_payload = dict(input_data) if isinstance(input_data, dict) else {"input": input_data}

    db = LinkageSessionLocal()
    try:
        wf = db.query(Workflow).filter(Workflow.id == int(sub_id)).first()
        if wf is None:
            log(nid, _ERROR, f"子流程不存在: id={sub_id}")
            return {"error": f"workflow {sub_id} not found"}
        graph_config = wf.graph_config
        if isinstance(graph_config, str):
            graph_config = json.loads(graph_config)
    finally:
        db.close()

    if not isinstance(graph_config, dict):
        log(nid, _ERROR, "子流程 graph_config 无效")
        return {"error": "invalid sub workflow graph_config"}

    log(nid, _INFO, f"sub_workflow 开始执行 workflow_id={sub_id}")
    result = await run_workflow(
        graph_config,
        sub_payload,
        trigger_type="sub_workflow",
        workflow_id=sub_id,
        execution_id=ctx.get("execution_id"),
        sub_workflow_depth=depth + 1,
    )
    status = result.get("status")
    log(nid, _INFO, f"sub_workflow 结束 status={status}")
    return {
        "sub_workflow_id": sub_id,
        "status": status,
        "ctx": result.get("ctx"),
        "traces": result.get("traces"),
    }


async def execute_intent_recognition(
    node_data: dict, input_data: dict, ctx: dict, log: Callable[[str, str, str], None]
) -> dict:
    nid = _node_id(node_data)
    intents = node_data.get("intents") or []
    fallback = str(node_data.get("fallback_intent") or "unknown")
    query = node_data.get("query")
    if isinstance(query, str) and query.strip():
        text = query
    elif query not in (None, ""):
        text = _text_from_input(query)
    else:
        text = _text_from_input(input_data)
        if not text.strip() and isinstance(ctx.get("payload"), dict):
            text = _text_from_input(ctx["payload"])

    matched = fallback
    lowered = text.lower()
    for item in intents:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        desc = str(item.get("description") or "").strip()
        if name and name.lower() in lowered:
            matched = name
            break
        if desc and desc.lower() in lowered:
            matched = name or desc
            break

    log(nid, _INFO, f"intent_recognition 命中意图: {matched}")
    ctx["_route"] = matched
    return {"intent": matched, "text": text, "_route": matched}


async def execute_json_parse(
    node_data: dict, input_data: dict, ctx: dict, log: Callable[[str, str, str], None]
) -> dict:
    import json

    nid = _node_id(node_data)
    raw = node_data.get("source") or ""
    if isinstance(raw, str):
        stripped = raw.strip()
        if stripped.startswith("${") and stripped.endswith("}"):
            raw = _resolve_variable(ctx, stripped[2:-1])
        elif stripped:
            from_ctx = _resolve_variable(ctx, stripped)
            if from_ctx is not None:
                raw = from_ctx
    if raw is None or raw == "":
        if isinstance(input_data, dict):
            raw = input_data.get("body") or input_data.get("text") or input_data
        else:
            raw = input_data

    if isinstance(raw, (dict, list)):
        parsed = raw
    else:
        try:
            parsed = json.loads(str(raw))
        except (TypeError, json.JSONDecodeError) as exc:
            log(nid, _ERROR, f"json_parse 失败: {exc}")
            return {"error": str(exc)}

    extracted: dict[str, Any] = {}
    for field in node_data.get("extract_fields") or []:
        if not isinstance(field, dict):
            continue
        path = str(field.get("path") or "").strip()
        alias = str(field.get("alias") or path or "value").strip()
        if not path:
            continue
        cur: Any = parsed
        for seg in path.split("."):
            if isinstance(cur, dict):
                cur = cur.get(seg)
            elif isinstance(cur, list) and seg.isdigit():
                idx = int(seg)
                cur = cur[idx] if 0 <= idx < len(cur) else None
            else:
                cur = None
                break
        extracted[alias] = cur

    log(nid, _INFO, f"json_parse 完成，提取 {len(extracted)} 个字段")
    return {"parsed": parsed, "extracted": extracted, **extracted}


async def execute_variable_assign(
    node_data: dict, input_data: dict, ctx: dict, log: Callable[[str, str, str], None]
) -> dict:
    nid = _node_id(node_data)
    variables = ctx.get("variables")
    if not isinstance(variables, dict):
        variables = {}
        ctx["variables"] = variables

    applied: dict[str, Any] = {}
    op_count: dict[str, int] = {}
    for item in node_data.get("assignments") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        operation = str(item.get("operation") or "set").strip().lower() or "set"
        value = item.get("value")
        # 值引用：${path} 与前端 {} 选择器插入的 {{path}} 都支持
        if isinstance(value, str):
            text = value.strip()
            if text.startswith("${") and text.endswith("}"):
                value = _resolve_variable(ctx, text[2:-1])
            elif text.startswith("{{") and text.endswith("}}"):
                value = _resolve_variable(ctx, text[2:-2].strip())

        cur = variables.get(name)
        if operation == "initialize":
            if name in variables and variables.get(name) is not None:
                log(nid, _WARN, f"变量 {name} 已存在，initialize 将覆盖旧值")
            variables[name] = value
        elif operation in ("increment", "decrement"):
            base = cur if isinstance(cur, (int, float)) and not isinstance(cur, bool) else 0
            if value is None or value == "":
                delta: Any = 1
            elif isinstance(value, (int, float)) and not isinstance(value, bool):
                delta = value
            else:
                try:
                    delta = float(str(value))
                except (TypeError, ValueError) as exc:
                    raise ValueError(
                        f"变量 {name} 的 {operation} 增量不是数字: {value!r}"
                    ) from exc
            result = base + delta if operation == "increment" else base - delta
            # 两边都是 int 时结果保持 int，否则是 float
            if isinstance(base, int) and isinstance(delta, int):
                result = int(result)
            variables[name] = result
        elif operation in ("multiply", "divide"):
            base = cur if isinstance(cur, (int, float)) and not isinstance(cur, bool) else 0
            if value is None or value == "":
                raise ValueError(f"变量 {name} 的 {operation} 需要数字")
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                delta = value
            else:
                try:
                    delta = float(str(value))
                except (TypeError, ValueError) as exc:
                    raise ValueError(
                        f"变量 {name} 的 {operation} 增量不是数字: {value!r}"
                    ) from exc
            if operation == "multiply":
                variables[name] = base * delta
            else:
                if delta == 0:
                    raise ValueError(f"变量 {name} 的 divide 除数不能为 0")
                r = base / delta
                # 整除结果存整数（12/4 → 3 而不是 3.0）
                variables[name] = int(r) if r == int(r) else r
        elif operation == "append":
            # Dify 语义：数组追加单个元素（value 是数组也整体当一个元素）
            if isinstance(cur, list):
                new_val: Any = list(cur)
                new_val.append(value)
            elif cur is None:
                new_val = [value]
            elif isinstance(cur, str):
                tail = "" if value is None else (
                    value if isinstance(value, str) else str(value)
                )
                new_val = cur + tail
            else:
                raise ValueError(
                    f"变量 {name} 当前是 {type(cur).__name__}，append 只能用于字符串或数组"
                )
            variables[name] = new_val
        elif operation == "extend":
            if not (cur is None or isinstance(cur, list)):
                raise ValueError(
                    f"变量 {name} 当前是 {type(cur).__name__}，extend 只能用于数组"
                )
            if not isinstance(value, list):
                raise ValueError(
                    f"变量 {name} 的 extend 值必须是数组，实际是 {type(value).__name__}"
                )
            new_val = (list(cur) if isinstance(cur, list) else []) + list(value)
            variables[name] = new_val
        elif operation in ("remove_first", "remove_last"):
            if not isinstance(cur, list):
                raise ValueError(
                    f"变量 {name} 当前是 {type(cur).__name__}，{operation} 只能用于数组"
                )
            if not cur:
                log(nid, _WARN, f"变量 {name} 是空数组，{operation} 跳过")
                variables[name] = []
            elif operation == "remove_first":
                variables[name] = list(cur)[1:]
            else:
                variables[name] = list(cur)[:-1]
        elif operation == "clear":
            if isinstance(cur, list):
                variables[name] = []
            elif isinstance(cur, dict):
                variables[name] = {}
            elif isinstance(cur, str):
                variables[name] = ""
            else:
                # None / 数字 / 布尔等一律清成 None
                variables[name] = None
        else:
            # set / 空 / 未知操作：保持原来的直接赋值行为
            variables[name] = value
        applied[name] = variables[name]
        op_count[operation] = op_count.get(operation, 0) + 1

    summary = ", ".join(f"{op}×{cnt}" for op, cnt in op_count.items())
    log(nid, _INFO, f"variable_assign 写入 {len(applied)} 个变量（操作: {summary}）")
    return {"assignments": applied, "variables": dict(variables)}


async def execute_ticket_create(
    node_data: dict, input_data: dict, ctx: dict, log: Callable[[str, str, str], None]
) -> dict:
    import uuid

    nid = _node_id(node_data)
    title = node_data.get("title") or node_data.get("label") or "工单"
    ticket_id = str(uuid.uuid4())
    log(nid, _INFO, f"ticket_create 已创建占位工单 ticket_id={ticket_id}")
    return {
        "ticket_id": ticket_id,
        "title": title,
        "priority": node_data.get("priority") or "medium",
        "assignee": node_data.get("assignee") or "",
        "description": node_data.get("description_content") or "",
        "status": "open",
    }


async def execute_annotation(
    node_data: dict, input_data: dict, ctx: dict, log: Callable[[str, str, str], None]
) -> dict:
    return {"skipped": True, "node_kind": "annotation"}


async def execute_group(
    node_data: dict, input_data: dict, ctx: dict, log: Callable[[str, str, str], None]
) -> dict:
    return {"skipped": True, "node_kind": "group"}


# 节点类型 -> 执行器映射表，供 workflow_runner 查找
NODE_EXECUTORS: dict[str, Callable] = {
    "webhook_trigger": execute_webhook_trigger,
    "manual_trigger": execute_manual_trigger,
    "schedule_trigger": execute_schedule_trigger,
    "event_trigger": execute_event_trigger,
    "wait": execute_wait,
    "parallel": execute_parallel,
    "sub_workflow": execute_sub_workflow,
    "intent_recognition": execute_intent_recognition,
    "json_parse": execute_json_parse,
    "variable_assign": execute_variable_assign,
    "ticket_create": execute_ticket_create,
    "annotation": execute_annotation,
    "group": execute_group,
    "http_request": execute_http_request,
    "knowledge_retrieval": execute_knowledge_retrieval,
    "ai_agent": execute_ai_agent,
    "llm": execute_llm,
    "condition_branch": execute_condition_branch,
    "block_ip": execute_block_ip,
    "send_notification": execute_send_notification,
    "tool": execute_tool_node,
    "human_review": execute_human_review_node,
    "device_action": execute_device_action,
    "end": execute_end_node,
    "code_execute": execute_code_execute,
    "loop": execute_loop,
    "iteration": execute_iteration,
}


# ============ 节点字段硬校验（宽松：只记警告，不阻断执行） ============
# 与前端 constants/nodeSchemas.js 的 REQUIRED_FIELDS 保持一致。
# 缺失这些字段会明显导致执行失败；校验只记 warning，绝不阻断执行（校验异常也不影响）。
HARD_REQUIRED_FIELDS: dict[str, list[str]] = {
    "http_request": ["url"],
    "send_notification": ["recipients"],
    "tool": ["tool_name"],
    "device_action": ["device_id", "action_id"],
    "webhook_trigger": ["method"],
    "block_ip": ["target_ip"],
    "llm": ["user_prompt"],
    "ai_agent": ["user_prompt"],
}


# ============ 节点输出类型 Schema（强类型变量底座） ============
# 记录每种节点实际输出的字段及类型，供前端变量选择器显示类型提示、
# 后端类型推断与后续静态校验使用。
# 类型枚举与前端 constants/nodeOutputs.js 保持一致：
#   string / number / boolean / object / array[string] / array[number] / array[object] / any
NODE_OUTPUT_SCHEMA: dict[str, list[dict[str, str]]] = {
    "webhook_trigger": [{"field": "payload", "type": "object"}],
    "http_request": [
        {"field": "status", "type": "number"},
        {"field": "headers", "type": "object"},
        {"field": "body", "type": "any"},
        {"field": "error", "type": "string"},
    ],
    "ai_agent": [
        {"field": "response", "type": "string"},
        {"field": "decision", "type": "string"},
        {"field": "messages", "type": "array[object]"},
        {"field": "target_ip", "type": "string"},
        {"field": "reason", "type": "string"},
        {"field": "duration", "type": "string"},
    ],
    "condition_branch": [
        {"field": "_route", "type": "string"},
        {"field": "_satisfied", "type": "boolean"},
        {"field": "_matched_label", "type": "string"},
    ],
    "block_ip": [
        {"field": "status", "type": "string"},
        {"field": "success", "type": "boolean"},
        {"field": "action", "type": "string"},
        {"field": "ip", "type": "string"},
        {"field": "reason", "type": "string"},
        {"field": "error", "type": "string"},
    ],
    "send_notification": [
        {"field": "sent", "type": "boolean"},
        {"field": "channel", "type": "string"},
        {"field": "subject", "type": "string"},
        {"field": "recipients", "type": "array[string]"},
        {"field": "status", "type": "number"},
        {"field": "error", "type": "string"},
    ],
    "tool": [
        {"field": "result", "type": "any"},
        {"field": "tool_name", "type": "string"},
        {"field": "error", "type": "string"},
    ],
    "human_review": [
        {"field": "status", "type": "string"},
        {"field": "message", "type": "string"},
        {"field": "title", "type": "string"},
        {"field": "instructions", "type": "string"},
        {"field": "execution_id", "type": "string"},
    ],
    "device_action": [
        {"field": "output", "type": "any"},
        {"field": "status_code", "type": "number"},
        {"field": "success", "type": "boolean"},
        {"field": "error", "type": "string"},
    ],
    "end": [
        {"field": "status", "type": "string"},
        {"field": "end_type", "type": "string"},
    ],
    "code_execute": [
        {"field": "output", "type": "any"},
        {"field": "error", "type": "string"},
    ],
    "loop": [
        {"field": "loop_mode", "type": "string"},
        {"field": "count", "type": "number"},
        {"field": "condition", "type": "string"},
        {"field": "max_iterations", "type": "number"},
    ],
    "iteration": [
        {"field": "iteration_count", "type": "number"},
        {"field": "items", "type": "array[any]"},
    ],
    "llm": [
        {"field": "text", "type": "string"},
        {"field": "error", "type": "string"},
    ],
}


def infer_type(value: Any) -> str:
    """根据 Python 值推断类型枚举，供运行时记录节点输出的实际类型。"""
    if value is None:
        return "any"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        if not value:
            return "array[any]"
        elem = infer_type(value[0])
        if elem in ("string", "number", "object"):
            return f"array[{elem}]"
        return "array[any]"
    if isinstance(value, dict):
        return "object"
    return "any"


def get_output_type(node_type: str, field: str) -> str:
    """查询节点输出字段的声明类型；未声明返回 ``any``。"""
    for f in NODE_OUTPUT_SCHEMA.get(node_type, []):
        if f["field"] == field:
            return f["type"]
    return "any"


def validate_node_fields(node_type: str, node_data: dict) -> list[str]:
    """硬校验：返回缺失的必填字段列表（宽松，仅用于日志提示，不阻断执行）。"""
    missing = []
    for f in HARD_REQUIRED_FIELDS.get(node_type, []):
        v = node_data.get(f)
        if v is None or (isinstance(v, str) and not v.strip()):
            missing.append(f)
    return missing


async def execute_node(
    node_type: str,
    node_data: dict,
    input_data: dict,
    ctx: dict,
    log: Callable[[str, str, str], None],
) -> dict:
    """根据节点类型分发到对应执行器；未知类型透传返回。"""
    # 宽松硬校验：缺失必填字段只记警告，绝不阻断执行（校验异常也不影响）
    try:
        missing = validate_node_fields(node_type, node_data)
        if missing:
            log(
                _node_id(node_data),
                _WARN,
                f"节点 {node_type} 缺少必填字段: {', '.join(missing)}（已按默认值继续执行）",
            )
    except Exception:  # noqa: BLE001
        pass
    executor = NODE_EXECUTORS.get(node_type)
    if executor is None:
        nid = _node_id(node_data)
        log(nid, _INFO, f"未知节点类型 {node_type}，透传执行")
        return {"executed": True, "node_type": node_type}
    return await executor(node_data, input_data, ctx, log)
