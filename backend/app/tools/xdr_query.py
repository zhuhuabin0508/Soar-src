"""D3 XDR 查询游标与单轮预算。

在 ``call_xdr_openapi`` 之上提供：
- 单轮预算：max_rows / max_bytes / max_seconds / max_pages；
- 分页续查：识别 nextPageToken / lastId 等通用分页字段，游标落库后可从断点继续；
- 限流与退避：进程级最小调用间隔，429/超时/5xx 指数退避重试；
- 查询指纹：``query_hash`` / ``filters_hash`` 供 P4 证据去重。

模块永不抛出异常（DB 故障只记日志），返回结构保持 ``call_xdr_openapi`` 的形状，
额外增加 ``query_meta``。
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import os
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional

from app.tools.xdr_openapi import call_xdr_openapi

logger = logging.getLogger(__name__)

# 通用分页字段（不同 XDR 接口命名不同，按顺序识别）
_PAGE_TOKEN_KEYS = (
    "nextPageToken", "next_page_token", "nextToken", "next_token",
    "pageToken", "page_token",
)
_LAST_ID_KEYS = ("lastId", "last_id", "searchAfter", "search_after")
_PAGE_NUM_KEYS = ("pageNum", "page_num", "pageNo", "page_no", "page")
_PAGE_SIZE_KEYS = ("pageSize", "page_size", "size", "limit")
_ROW_CONTAINER_KEYS = ("list", "items", "rows", "records", "data")


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


@dataclass
class QueryBudget:
    """单轮查询预算。"""

    max_rows: int = 500
    max_bytes: int = 2 * 1024 * 1024
    max_seconds: float = 30.0
    max_pages: int = 3
    page_size: int = 100

    @classmethod
    def resolve(
        cls,
        *,
        max_rows: Optional[int] = None,
        max_pages: Optional[int] = None,
        max_seconds: Optional[float] = None,
    ) -> "QueryBudget":
        base = cls(
            max_rows=_env_int("XDR_QUERY_MAX_ROWS", 500),
            max_bytes=_env_int("XDR_QUERY_MAX_BYTES", 2 * 1024 * 1024),
            max_seconds=_env_float("XDR_QUERY_MAX_SECONDS", 30.0),
            max_pages=_env_int("XDR_QUERY_MAX_PAGES", 3),
            page_size=_env_int("XDR_QUERY_PAGE_SIZE", 100),
        )
        # 调用方只能收紧预算，不能放大到超过平台默认值，避免拖垮上游
        if max_rows and max_rows > 0:
            base.max_rows = min(base.max_rows, int(max_rows))
        if max_pages and max_pages > 0:
            base.max_pages = min(base.max_pages, int(max_pages))
        if max_seconds and max_seconds > 0:
            base.max_seconds = min(base.max_seconds, float(max_seconds))
        return base


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="ignore")).hexdigest()


def query_hash(method: str, path: str, query: Any, body: Any) -> str:
    """查询指纹：同一查询在游标/证据中可稳定识别。"""
    payload = json.dumps(
        {
            "method": str(method or "").upper(),
            "path": str(path or ""),
            "query": query or {},
            "body": body if body is not None else {},
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return _sha256(payload)


def filters_hash(query: Any, body: Any) -> str:
    """过滤条件指纹：剔除分页字段后计算，翻页不改变指纹。"""
    def _strip(obj: Any) -> Any:
        if isinstance(obj, list):
            return [_strip(v) for v in obj]
        if not isinstance(obj, dict):
            return obj
        out = {}
        for k, v in obj.items():
            low = str(k).lower()
            if low in {x.lower() for x in _PAGE_TOKEN_KEYS + _LAST_ID_KEYS + _PAGE_NUM_KEYS + _PAGE_SIZE_KEYS}:
                continue
            out[k] = _strip(v)
        return out

    return _sha256(json.dumps(
        {"query": _strip(query or {}), "body": _strip(body or {})},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str,
    ))


def time_range_of(query: Any, body: Any) -> dict:
    """提取查询中的时间字段（*Timestamp / startTime / endTime），供审计与游标展示。"""
    found: dict[str, Any] = {}

    def _walk(obj: Any) -> None:
        if isinstance(obj, dict):
            for k, v in obj.items():
                if isinstance(v, (dict, list)):
                    _walk(v)
                elif any(tok in str(k).lower() for tok in ("timestamp", "starttime", "endtime", "start_time", "end_time")):
                    found[str(k)] = v
        elif isinstance(obj, list):
            for v in obj:
                _walk(v)

    _walk({"query": query or {}, "body": body or {}})
    return found


# ---------------------------------------------------------------------------
# 行提取 / 回填
# ---------------------------------------------------------------------------

def find_rows(data: Any) -> tuple[Optional[list], tuple]:
    """从响应中定位行数组，返回 (rows, 容器路径)。"""
    if isinstance(data, list):
        return data, ()
    if isinstance(data, dict):
        for key in _ROW_CONTAINER_KEYS:
            if key not in data:
                continue
            value = data[key]
            if isinstance(value, list):
                return value, (key,)
            if isinstance(value, dict):
                rows, sub = find_rows(value)
                if rows is not None:
                    return rows, (key,) + sub
    return None, ()


def set_rows(data: Any, path: tuple, rows: list) -> Any:
    """按容器路径回填行数组（返回新对象，不修改入参）。"""
    if not path:
        return rows
    out = copy.deepcopy(data)
    cur = out
    for key in path[:-1]:
        cur = cur[key]
    cur[path[-1]] = rows
    return out


def _find_first(data: Any, keys: tuple[str, ...]) -> str:
    """递归查找第一个非空字段值。"""
    if isinstance(data, dict):
        for key in keys:
            value = data.get(key)
            if value not in (None, "", 0, "0"):
                return str(value)
        for value in data.values():
            if isinstance(value, (dict, list)):
                found = _find_first(value, keys)
                if found:
                    return found
    elif isinstance(data, list):
        for item in data:
            if isinstance(item, (dict, list)):
                found = _find_first(item, keys)
                if found:
                    return found
    return ""


def _has_any_key(obj: Any, keys: tuple[str, ...]) -> bool:
    if isinstance(obj, dict):
        low = {str(k).lower() for k in obj.keys()}
        return any(k.lower() in low for k in keys)
    return False


def _inject_pagination(query: Any, body: Any, token: str, last_id: str) -> tuple[Any, Any, bool]:
    """把 next token / last_id / 页码写入请求；返回 (query, body, changed)。"""
    query2 = copy.deepcopy(query)
    body2 = copy.deepcopy(body)
    target = None
    if isinstance(body2, dict):
        target = body2
    elif isinstance(query2, dict):
        target = query2
    if target is None:
        return query2, body2, False

    changed = False
    if token:
        for key in _PAGE_TOKEN_KEYS:
            if key in target:
                target[key] = token
                changed = True
                break
        if not changed:
            # 常见驼峰/下划线都可接受，统一写入 pageToken
            target["pageToken"] = token
            changed = True
    if last_id:
        for key in _LAST_ID_KEYS:
            if key in target:
                target[key] = last_id
                changed = True
                break
    if not token and not last_id:
        for key in _PAGE_NUM_KEYS:
            if key in target and isinstance(target[key], (int, float)):
                target[key] = int(target[key]) + 1
                changed = True
                break
    return query2, body2, changed


def _apply_page_offset(query: Any, body: Any, offset: int) -> tuple[Any, Any, bool]:
    """页码类分页续查：把起始页码前移已翻页数，避免从头重拉。"""
    if offset <= 0:
        return query, body, False
    query2 = copy.deepcopy(query)
    body2 = copy.deepcopy(body)
    target = (
        body2 if isinstance(body2, dict)
        else query2 if isinstance(query2, dict)
        else None
    )
    if target is None:
        return query2, body2, False
    for key in _PAGE_NUM_KEYS:
        if key in target and isinstance(target[key], (int, float)):
            target[key] = int(target[key]) + int(offset)
            return query2, body2, True
    return query2, body2, False


# ---------------------------------------------------------------------------
# 限流（进程级最小调用间隔）
# ---------------------------------------------------------------------------
_rate_lock = asyncio.Lock()
_last_call_at = 0.0


async def _acquire_rate_slot() -> None:
    global _last_call_at
    rate = _env_float("XDR_QUERY_RATE_PER_SEC", 10.0)
    if rate <= 0:
        return
    interval = 1.0 / rate
    async with _rate_lock:
        now = time.monotonic()
        wait = _last_call_at + interval - now
        if wait > 0:
            await asyncio.sleep(wait)
        _last_call_at = time.monotonic()


# ---------------------------------------------------------------------------
# 游标持久化
# ---------------------------------------------------------------------------
def _load_cursor(cursor_id: Optional[int], run_id: Optional[str], qh: str):
    if cursor_id:
        from app.database import SessionLocal
        from app.models.xdr_query import XdrQueryCursor

        db = SessionLocal()
        try:
            return db.query(XdrQueryCursor).filter(XdrQueryCursor.id == cursor_id).first()
        except Exception:  # noqa: BLE001
            return None
        finally:
            db.close()
    if not run_id:
        return None
    from app.database import SessionLocal
    from app.models.xdr_query import XdrQueryCursor

    db = SessionLocal()
    try:
        return (
            db.query(XdrQueryCursor)
            .filter(
                XdrQueryCursor.run_id == str(run_id),
                XdrQueryCursor.query_hash == qh,
                XdrQueryCursor.status == "active",
            )
            .order_by(XdrQueryCursor.id.desc())
            .first()
        )
    except Exception:  # noqa: BLE001
        return None
    finally:
        db.close()


def save_cursor_state(
    *,
    cursor_id: Optional[int],
    run_id: Optional[str],
    agent_id: Optional[int],
    device_id: Optional[int],
    method: str,
    path: str,
    qh: str,
    fh: str,
    time_range: dict,
    page_token: str,
    last_id: str,
    pages_done: int,
    rows_retrieved: int,
    status: str,
    error: Optional[str] = None,
) -> Optional[int]:
    """写入/更新游标；DB 故障返回 None 且不影响查询。"""
    from app.database import SessionLocal
    from app.models.xdr_query import XdrQueryCursor

    db = SessionLocal()
    try:
        row = None
        if cursor_id:
            row = db.query(XdrQueryCursor).filter(XdrQueryCursor.id == cursor_id).first()
        if row is None:
            row = XdrQueryCursor(
                query_hash=qh,
                run_id=str(run_id) if run_id else None,
                agent_id=agent_id,
                device_id=device_id,
                method=str(method or "").upper(),
                path=str(path or ""),
                time_range=json.dumps(time_range or {}, ensure_ascii=False),
                filters_hash=fh,
            )
            db.add(row)
        row.page_token = (page_token or "")[:1024]
        row.last_id = (last_id or "")[:255]
        row.pages_done = int(pages_done)
        row.rows_retrieved = int(rows_retrieved)
        row.status = status
        row.error = (error or "")[:4000] if error else None
        db.commit()
        db.refresh(row)
        return row.id
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.exception("XDR 查询游标写入失败（不影响查询）")
        return None
    finally:
        db.close()


def list_cursors(
    *,
    run_id: Optional[str] = None,
    status: Optional[str] = None,
    limit: int = 50,
) -> list[dict]:
    from app.database import SessionLocal
    from app.models.xdr_query import XdrQueryCursor

    db = SessionLocal()
    try:
        q = db.query(XdrQueryCursor)
        if run_id:
            q = q.filter(XdrQueryCursor.run_id == str(run_id))
        if status:
            q = q.filter(XdrQueryCursor.status == status)
        rows = q.order_by(XdrQueryCursor.id.desc()).limit(limit).all()
        return [
            {
                "id": r.id,
                "query_hash": r.query_hash,
                "run_id": r.run_id,
                "agent_id": r.agent_id,
                "device_id": r.device_id,
                "method": r.method,
                "path": r.path,
                "filters_hash": r.filters_hash,
                "time_range": r.time_range,
                "page_token": r.page_token,
                "last_id": r.last_id,
                "pages_done": r.pages_done,
                "rows_retrieved": r.rows_retrieved,
                "status": r.status,
                "error": r.error,
                "created_at": r.created_at.strftime("%Y-%m-%d %H:%M:%S") if r.created_at else None,
                "updated_at": r.updated_at.strftime("%Y-%m-%d %H:%M:%S") if r.updated_at else None,
            }
            for r in rows
        ]
    finally:
        db.close()


def cursor_stats() -> dict:
    from sqlalchemy import func

    from app.database import SessionLocal
    from app.models.xdr_query import XdrQueryCursor

    db = SessionLocal()
    try:
        rows = db.query(XdrQueryCursor.status, func.count(XdrQueryCursor.id)).group_by(XdrQueryCursor.status).all()
        stats = {status: count for status, count in rows}
        stats["total"] = sum(stats.values())
        stats["rows_retrieved"] = (
            db.query(func.coalesce(func.sum(XdrQueryCursor.rows_retrieved), 0)).scalar() or 0
        )
        return stats
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 有界查询
# ---------------------------------------------------------------------------
async def budgeted_call_xdr_openapi(
    method: str,
    path: str,
    query: Optional[dict] = None,
    body: Any = None,
    headers: Optional[dict] = None,
) -> dict:
    """``call_xdr_openapi`` 的预算化包装（注入工具命名空间使用）。

    已部署的 ``query_xdr_openapi`` 工具代码无需改动即可获得单轮预算、
    限流退避与“同 run 同查询自动续查游标”的能力。
    """
    from app.core.analysis_ledger import current_run_id

    run_id = current_run_id()
    return await run_bounded_query(
        method=method, path=path, query=query, body=body, headers=headers,
        run_id=run_id,
        # 无分析 run 的单次查询不落游标，避免无主游标堆积
        persist_cursor=bool(run_id),
    )


def _fail(error_type: str, message: str, **extra) -> dict:
    return {
        "ok": False,
        "error_type": error_type,
        "error": message,
        "retryable": bool(extra.pop("retryable", False)),
        "method": extra.pop("method", ""),
        "path": extra.pop("path", ""),
        **extra,
    }


async def _call_with_retry(
    *,
    method: str,
    path: str,
    query: Any,
    body: Any,
    headers: Any,
    deadline: float,
):
    attempts = 0
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return _fail("BUDGET_EXCEEDED", "查询超过单轮 max_seconds 预算", method=method, path=path)
        await _acquire_rate_slot()
        try:
            result = await asyncio.wait_for(
                call_xdr_openapi(method=method, path=path, query=query, body=body, headers=headers),
                timeout=max(0.5, min(remaining, 60.0)),
            )
        except asyncio.TimeoutError:
            result = _fail("TIMEOUT", "查询超过单轮时间预算", retryable=True, method=method, path=path)
        if result.get("ok"):
            return result
        if not result.get("retryable") or attempts >= 2:
            return result
        attempts += 1
        await asyncio.sleep(min(0.5 * (2 ** (attempts - 1)), 2.0))


async def run_bounded_query(
    *,
    method: str,
    path: str,
    query: Optional[dict] = None,
    body: Any = None,
    headers: Optional[dict] = None,
    run_id: Optional[str] = None,
    cursor_id: Optional[int] = None,
    agent_id: Optional[int] = None,
    device_id: Optional[int] = None,
    max_rows: Optional[int] = None,
    max_pages: Optional[int] = None,
    max_seconds: Optional[float] = None,
    persist_cursor: bool = True,
) -> dict:
    """带预算/游标/限流重试的 XDR 查询；多页结果合并返回。"""
    budget = QueryBudget.resolve(max_rows=max_rows, max_pages=max_pages, max_seconds=max_seconds)
    qh = query_hash(method, path, query, body)
    fh = filters_hash(query, body)
    trange = time_range_of(query, body)

    cursor = _load_cursor(cursor_id, run_id, qh) if persist_cursor else None
    current_cursor_id = cursor.id if cursor else cursor_id
    token = cursor.page_token if cursor else ""
    last_id = cursor.last_id if cursor else ""
    pages_before = cursor.pages_done if cursor else 0
    rows_before = cursor.rows_retrieved if cursor else 0

    deadline = time.monotonic() + max(1.0, budget.max_seconds)
    page_query = copy.deepcopy(query) if query else {}
    page_body = copy.deepcopy(body) if body is not None else None
    # 页码型分页：游标只存 token/last_id，续查需按已翻页数前移页码
    if cursor is not None and not token and not last_id and pages_before > 0:
        page_query, page_body, page_offset_applied = _apply_page_offset(
            page_query, page_body, pages_before
        )
        if page_offset_applied:
            logger.debug(
                "XDR 查询续查：页码前移 %s 页（cursor_id=%s）", pages_before, current_cursor_id
            )
    merged_rows: list = []
    rows_path: tuple = ()
    last_result: Optional[dict] = None
    pages = 0
    truncated_mid_page = False

    while pages < budget.max_pages:
        result = await _call_with_retry(
            method=method, path=path, query=page_query,
            body=page_body, headers=headers, deadline=deadline,
        )
        last_result = result
        if not result.get("ok"):
            if persist_cursor:
                current_cursor_id = save_cursor_state(
                    cursor_id=current_cursor_id, run_id=run_id,
                    agent_id=agent_id, device_id=device_id,
                    method=method, path=path, qh=qh, fh=fh, time_range=trange,
                    page_token=token, last_id=last_id,
                    pages_done=pages_before + pages,
                    rows_retrieved=rows_before + len(merged_rows),
                    status="failed", error=str(result.get("error") or "")[:4000],
                )
            return _with_meta(result, budget, qh, current_cursor_id, pages + 1,
                              len(merged_rows), "", False, bool(last_result.get("retryable")))
        pages += 1
        data = result.get("data")
        rows, found_path = find_rows(data)
        if rows is not None:
            rows_path = found_path
            room = max(0, budget.max_rows - len(merged_rows))
            if len(rows) > room:
                merged_rows.extend(rows[:room])
                truncated_mid_page = room > 0
            else:
                merged_rows.extend(rows)
        token = _find_first(data, _PAGE_TOKEN_KEYS) if not truncated_mid_page else ""
        last_id = _find_first(data, _LAST_ID_KEYS) or last_id

        if truncated_mid_page or len(merged_rows) >= budget.max_rows:
            break
        if not token and not last_id:
            # 无 token 时尝试页码翻页（pageNum/page 等）
            next_query, next_body, changed = _inject_pagination(page_query, page_body, "", "")
            if not changed:
                break
            page_query, page_body = next_query, next_body
            # 若下一页返回与上一页相同数据，由指纹/证据去重兜底；此处最多 max_pages 轮
            continue
        next_query, next_body, changed = _inject_pagination(page_query, page_body, token, last_id)
        if not changed:
            break
        page_query, page_body = next_query, next_body

    if last_result is None:
        last_result = _fail("BUDGET_EXCEEDED", "查询未执行：时间预算不足", method=method, path=path)

    final = dict(last_result)
    if merged_rows and final.get("ok"):
        try:
            final["data"] = set_rows(final.get("data"), rows_path, merged_rows)
        except (KeyError, TypeError):
            pass

    # 响应体预算：超出时退化为截断预览
    try:
        serialized = json.dumps(final.get("data"), ensure_ascii=False, default=str)
    except Exception:  # noqa: BLE001
        serialized = ""
    if len(serialized.encode("utf-8", errors="ignore")) > budget.max_bytes:
        final["preview"] = serialized[:4000]
        final["truncated"] = True
        final["data"] = None

    has_more = bool(token or last_id or truncated_mid_page)
    if persist_cursor:
        current_cursor_id = save_cursor_state(
            cursor_id=current_cursor_id, run_id=run_id,
            agent_id=agent_id, device_id=device_id,
            method=method, path=path, qh=qh, fh=fh, time_range=trange,
            page_token=token, last_id=last_id,
            pages_done=pages_before + pages,
            rows_retrieved=rows_before + len(merged_rows),
            status="active" if has_more else "completed",
            error=None,
        )
    return _with_meta(final, budget, qh, current_cursor_id, pages,
                      len(merged_rows), token, has_more, False,
                      last_id=last_id)


def _with_meta(
    result: dict,
    budget: QueryBudget,
    qh: str,
    cursor_id: Optional[int],
    pages: int,
    rows: int,
    next_page_token: str,
    has_more: bool,
    retryable: bool,
    *,
    last_id: str = "",
) -> dict:
    out = dict(result)
    out["query_meta"] = {
        "query_hash": qh,
        "cursor_id": cursor_id,
        "pages": pages,
        "returned": rows,
        "has_more": bool(has_more),
        "next_page_token": next_page_token or "",
        "last_id": last_id or "",
        "budget": {
            "max_rows": budget.max_rows,
            "max_bytes": budget.max_bytes,
            "max_seconds": budget.max_seconds,
            "max_pages": budget.max_pages,
        },
        "retryable": bool(retryable),
        "retrieved_at": datetime.now(timezone.utc).isoformat(),
    }
    return out
