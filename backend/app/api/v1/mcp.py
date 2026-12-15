"""MCP 工具查看接口：平台 MCP 暴露的工具状态 + 暴露开关。

供前端「MCP 工具」页面展示：
- GET /mcp/tools：MCP 端点鉴权状态、暴露的工具清单（含每个工具的 mcp_exposed 状态）
- POST /mcp/tools/{id}/expose：切换某工具的 MCP 暴露开关（framework 工具不可切换）
"""
import logging
import os

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import get_current_user, require_permission
from app.models import User
from app.models.tool import Tool
from app.models.open_api import OpenApiApp
from app.core.timezone import beijing_now

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/mcp",
    tags=["mcp"],
    dependencies=[Depends(get_current_user)],
)


class ExposeBody(BaseModel):
    exposed: bool


@router.get("/tools")
def list_mcp_tools(
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("tool", "view")),
) -> dict:
    """返回 MCP 工具口径拆解 + 鉴权状态（只读）。

    数字来自 app.core.tools.mcp_catalog.mcp_tool_catalog()：与 MCP 服务端
    实际暴露的工具、前端「MCP 暴露」状态卡共用同一口径，恒等式
    「对外可用 + Σ各排除原因 == 工具总数」由该函数自检（consistent）。
    """
    from app.core.tools.mcp_catalog import mcp_tool_catalog

    catalog = mcp_tool_catalog(db, user)
    # 开放平台密钥（外部接入真正用的凭证）：统计「活跃且未过期」的应用密钥数
    _now = beijing_now()
    _apps = db.query(OpenApiApp).filter(OpenApiApp.status == "active").all()
    app_key_count = sum(1 for a in _apps if not a.expires_at or a.expires_at > _now)
    return {
        "auth_enabled": bool(os.getenv("MCP_API_KEY", "")),
        "app_key_count": app_key_count,
        "endpoint": "/mcp",
        # 唯一口径：工具总数 / 对外可用 / 被排除 / 排除原因分项
        "total": catalog["total"],
        "available_count": catalog["available_count"],
        "excluded_count": catalog["excluded_count"],
        "consistent": catalog["consistent"],
        "reason_counts": catalog["reason_counts"],
        "reason_labels": catalog["reason_labels"],
        "available": catalog["available"],
        "excluded": catalog["excluded"],
        # 兼容字段：对外可用工具清单
        "tools": catalog["available"],
    }


@router.get(
    "/stats",
    dependencies=[Depends(require_permission("tool", "view"))],
)
def get_mcp_stats(days: int = 90, db: Session = Depends(get_db)) -> dict:
    """MCP 工具调用统计：调用次数 / 成功率 / 平均延迟 / P95 延迟 / 危险操作。

    数据源：executions 表 result 字段中的 tool_calls 数组（agent_run 每次
    执行时通过 SSE tool_start/tool_end 事件记录每个工具调用的耗时）。
    无调用数据时返回 0 值，前端显示占位。
    """
    from datetime import datetime, timedelta

    from sqlalchemy import text

    since = (datetime.now() - timedelta(days=days)).isoformat()
    rows = db.execute(
        text(
            "SELECT result FROM executions WHERE result IS NOT NULL "
            "AND created_at >= :since"
        ),
        {"since": since},
    ).fetchall()

    total_calls = 0
    failed_calls = 0
    durations: list[int] = []
    dangerous = 0
    # 危险操作：封禁/解封/遏制/隔离/删除等影响面大的工具。
    # 用前缀匹配，避免 query_banned_ip 这类含 "ban" 的查询工具被误判。
    DANGEROUS_PREFIXES = ("block_ip", "unblock_ip", "quarantine", "isolate",
                          "delete_ioc", "delete_", "ban_", "reboot", "shutdown")
    DANGEROUS_EXACT = {"block", "ban", "delete", "stop", "shutdown"}

    for (result,) in rows:
        if not result:
            continue
        try:
            tool_calls = result.get("tool_calls") or []
        except AttributeError:
            continue
        for tc in tool_calls:
            if not isinstance(tc, dict):
                continue
            total_calls += 1
            status = tc.get("status", "")
            _tc_result = tc.get("result")
            _tc_err = _tc_result.get("error") if isinstance(_tc_result, dict) else None
            if status in ("failed", "error") or _tc_err:
                failed_calls += 1
            dur = tc.get("duration_ms")
            if isinstance(dur, (int, float)) and dur > 0:
                durations.append(int(dur))
            name = (tc.get("name") or "").lower()
            if name in DANGEROUS_EXACT or name.startswith(DANGEROUS_PREFIXES):
                dangerous += 1

    avg_ms = round(sum(durations) / len(durations)) if durations else 0
    p95 = _p95(durations)

    # MCP 外部调用统计：mcp_call_logs 表记录外部平台通过 MCP 协议调用工具的次数
    from app.models.mcp_call_log import MCPCallLog

    since_dt = datetime.now() - timedelta(days=days)
    mcp_external_calls = db.query(MCPCallLog).filter(
        MCPCallLog.created_at >= since_dt
    ).count()
    mcp_external_failed = db.query(MCPCallLog).filter(
        MCPCallLog.created_at >= since_dt,
        MCPCallLog.status == "error",
    ).count()

    # 灰度发布中工具数（治理：gray_config.enabled=true）
    from app.models.tool import Tool

    gray_count = (
        db.query(Tool)
        .filter(
            Tool.gray_config.isnot(None),
            Tool.gray_config["enabled"].astext == "true",
        )
        .count()
    )

    # 熔断次数（治理：工具连续失败触发自动熔断）
    from app.models.tool_circuit_log import ToolCircuitLog

    circuit_count = db.query(ToolCircuitLog).filter(
        ToolCircuitLog.created_at >= since_dt
    ).count()

    return {
        "days": days,
        "total_calls": total_calls,
        "failed_calls": failed_calls,
        "success_rate": round((total_calls - failed_calls) / total_calls * 100, 1)
        if total_calls else 0,
        "avg_duration_ms": avg_ms,
        "p95_duration_ms": p95,
        "dangerous_ops": dangerous,
        "mcp_external_calls": mcp_external_calls,
        "mcp_external_failed": mcp_external_failed,
        "gray_count": gray_count,
        "circuit_count": circuit_count,
    }


@router.get(
    "/stats/mcp-external",
    dependencies=[Depends(require_permission("tool", "view"))],
)
def get_mcp_external(days: int = 90, db: Session = Depends(get_db)) -> dict:
    """MCP 外部调用明细：外部平台通过 MCP 协议调用工具的记录（mcp_call_logs 表）。"""
    from datetime import datetime, timedelta

    from app.models.mcp_call_log import MCPCallLog

    since_dt = datetime.now() - timedelta(days=days)
    rows = (
        db.query(MCPCallLog)
        .filter(MCPCallLog.created_at >= since_dt)
        .order_by(MCPCallLog.id.desc())
        .limit(200)
        .all()
    )
    return {
        "days": days,
        "total": len(rows),
        "calls": [
            {
                "tool": r.tool_name,
                "status": r.status,
                "error": r.error,
                "duration_ms": r.duration_ms,
                "client_ip": r.client_ip,
                "client_name": r.client_name,
                "caller": r.caller,
                "time": r.created_at.isoformat() + "Z" if r.created_at else None,
            }
            for r in rows
        ],
    }


@router.get(
    "/stats/gray",
    dependencies=[Depends(require_permission("tool", "view"))],
)
def get_gray_tools(db: Session = Depends(get_db)) -> dict:
    """灰度发布中的工具明细：工具名/放量比例/基线版本/当前版本。"""
    from sqlalchemy import func

    from app.models.tool import Tool
    from app.models.tool_version import ToolVersion

    tools = (
        db.query(Tool)
        .filter(
            Tool.gray_config.isnot(None),
            Tool.gray_config["enabled"].astext == "true",
        )
        .all()
    )
    items = []
    for t in tools:
        cfg = t.gray_config or {}
        latest = (
            db.query(func.max(ToolVersion.version))
            .filter(ToolVersion.tool_id == t.id)
            .scalar()
        ) or 0
        items.append(
            {
                "id": t.id,
                "name": t.name,
                "percent": cfg.get("percent", 0),
                "baseline_version": cfg.get("baseline_version"),
                "current_version": latest,
            }
        )
    return {"total": len(items), "tools": items}


@router.get(
    "/stats/circuit",
    dependencies=[Depends(require_permission("tool", "view"))],
)
def get_circuit_logs(days: int = 7, db: Session = Depends(get_db)) -> dict:
    """熔断记录明细：哪个工具/连续失败几次/熔断时长/何时触发。"""
    from datetime import datetime, timedelta

    from app.models.tool_circuit_log import ToolCircuitLog

    since = datetime.now() - timedelta(days=days)
    logs = (
        db.query(ToolCircuitLog)
        .filter(ToolCircuitLog.created_at >= since)
        .order_by(ToolCircuitLog.id.desc())
        .limit(200)
        .all()
    )
    items = [
        {
            "id": lg.id,
            "tool_name": lg.tool_name,
            "fail_count": lg.fail_count,
            "break_seconds": lg.break_seconds,
            "created_at": lg.created_at.isoformat() + "Z",
        }
        for lg in logs
    ]
    return {"total": len(items), "logs": items}


@router.get(
    "/stats/failures",
    dependencies=[Depends(require_permission("tool", "view"))],
)
def get_mcp_failures(days: int = 90, db: Session = Depends(get_db)) -> dict:
    """返回最近 N 天失败的工具调用明细（工具名/时间/错误信息），供前端点开查看。"""
    from datetime import datetime, timedelta

    from sqlalchemy import text

    since = (datetime.now() - timedelta(days=days)).isoformat()
    rows = db.execute(
        text(
            "SELECT id, created_at, result FROM executions "
            "WHERE result IS NOT NULL AND created_at >= :since"
        ),
        {"since": since},
    ).fetchall()

    failures: list[dict] = []
    for exec_id, created_at, result in rows:
        if not result:
            continue
        try:
            tool_calls = result.get("tool_calls") or []
        except AttributeError:
            continue
        for tc in tool_calls:
            if not isinstance(tc, dict):
                continue
            status = tc.get("status", "")
            _tc_result = tc.get("result")
            err = _tc_result.get("error") if isinstance(_tc_result, dict) else None
            if status not in ("failed", "error") and not err:
                continue
            failures.append({
                "tool": tc.get("name", ""),
                "exec_id": exec_id,
                "time": tc.get("started_at") or (created_at.isoformat() + "Z" if created_at else ""),
                "status": status,
                "error": err or (str(_tc_result)[:500] if _tc_result else "未知错误"),
            })

    failures.sort(key=lambda x: str(x["time"]), reverse=True)
    return {"total": len(failures), "failures": failures[:200]}


@router.get(
    "/stats/dangerous",
    dependencies=[Depends(require_permission("tool", "view"))],
)
def get_mcp_dangerous(days: int = 90, db: Session = Depends(get_db)) -> dict:
    """返回最近 N 天危险操作调用明细（工具名/时间/参数/状态），供前端点开查看。"""
    from datetime import datetime, timedelta

    from sqlalchemy import text

    since = (datetime.now() - timedelta(days=days)).isoformat()
    rows = db.execute(
        text(
            "SELECT id, created_at, result FROM executions "
            "WHERE result IS NOT NULL AND created_at >= :since"
        ),
        {"since": since},
    ).fetchall()

    DANGEROUS_PREFIXES = ("block_ip", "unblock_ip", "quarantine", "isolate",
                          "delete_ioc", "delete_", "ban_", "reboot", "shutdown")
    DANGEROUS_EXACT = {"block", "ban", "delete", "stop", "shutdown"}

    ops: list[dict] = []
    for exec_id, created_at, result in rows:
        if not result:
            continue
        try:
            tool_calls = result.get("tool_calls") or []
        except AttributeError:
            continue
        for tc in tool_calls:
            if not isinstance(tc, dict):
                continue
            name = (tc.get("name") or "").lower()
            if name in DANGEROUS_EXACT or name.startswith(DANGEROUS_PREFIXES):
                ops.append({
                    "tool": tc.get("name", ""),
                    "exec_id": exec_id,
                    "time": tc.get("started_at") or (created_at.isoformat() + "Z" if created_at else ""),
                    "args": tc.get("args") or {},
                    "status": tc.get("status", ""),
                })

    ops.sort(key=lambda x: str(x["time"]), reverse=True)
    return {"total": len(ops), "ops": ops[:200]}


def _p95(durations: list[int]) -> int:
    """计算 P95 延迟（毫秒）。无数据返回 0。"""
    if not durations:
        return 0
    s = sorted(durations)
    idx = max(0, min(len(s) - 1, int(len(s) * 0.95)))
    return s[idx]


@router.post(
    "/tools/{tool_id}/expose",
    dependencies=[Depends(require_permission("tool", "edit"))],
)
def toggle_mcp_expose(
    tool_id: int,
    body: ExposeBody,
    db: Session = Depends(get_db),
) -> dict:
    """切换某工具的 MCP 暴露开关。

    - framework 工具（系统内置）恒不暴露，不可切换，返回 400。
    - 切换后清除 MCP 引擎缓存，使下次 tools/list 生效。
    """
    from app.mcp.server import reset_engine

    tool = db.query(Tool).filter(Tool.id == tool_id).first()
    if tool is None:
        raise HTTPException(status_code=404, detail="Tool not found")
    if tool.tool_type == "framework":
        raise HTTPException(
            status_code=400,
            detail="系统内置工具（framework）不对外暴露，不可切换",
        )
    tool.mcp_exposed = body.exposed
    db.commit()
    db.refresh(tool)
    # 清除 MCP 引擎缓存，使下次 tools/list 反映最新状态
    reset_engine()
    logger.info(
        "MCP 暴露开关已切换: tool=%s exposed=%s", tool.name, tool.mcp_exposed
    )
    return {"id": tool.id, "name": tool.name, "exposed": tool.mcp_exposed}
