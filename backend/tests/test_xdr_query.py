"""D3 XDR 查询预算/游标单测。"""
import asyncio
import os
import sys

sys.path.insert(0, "/app" if os.path.isdir("/app") else os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.tools import xdr_query
from app.tools.xdr_query import (
    QueryBudget,
    filters_hash,
    find_rows,
    query_hash,
    run_bounded_query,
    set_rows,
)


def test_query_hash_stable_and_filter_sensitive():
    a = query_hash("POST", "/api/xdr/v1/alerts", {"page": 1}, {"limit": 10, "level": 1})
    b = query_hash("POST", "/api/xdr/v1/alerts", {"page": 1}, {"level": 1, "limit": 10})
    assert a == b  # 键顺序不影响指纹
    c = query_hash("POST", "/api/xdr/v1/alerts", {"page": 1}, {"limit": 10, "level": 2})
    assert a != c


def test_filters_hash_ignores_pagination():
    base = {"startTimestamp": 1}
    body1 = {"pageNum": 1, "pageSize": 100, "status": "open"}
    body2 = {"pageNum": 9, "pageSize": 20, "status": "open"}
    assert filters_hash(base, body1) == filters_hash(base, body2)


def test_find_and_set_rows():
    data = {"code": 0, "data": {"list": [{"id": 1}, {"id": 2}], "total": 2}}
    rows, path = find_rows(data)
    assert rows == [{"id": 1}, {"id": 2}]
    assert path == ("data", "list")
    updated = set_rows(data, path, [{"id": 3}])
    assert updated["data"]["list"] == [{"id": 3}]
    assert data["data"]["list"] == [{"id": 1}, {"id": 2}]  # 原对象不被修改


def test_budget_can_only_tighten(monkeypatch):
    monkeypatch.setenv("XDR_QUERY_MAX_ROWS", "300")
    monkeypatch.setenv("XDR_QUERY_MAX_PAGES", "2")
    budget = QueryBudget.resolve(max_rows=900, max_pages=9, max_seconds=999)
    assert budget.max_rows == 300
    assert budget.max_pages == 2
    assert budget.max_seconds <= 30


def _fake_pages(calls: list):
    async def fake(method, path, query, body, headers):
        calls.append({"query": query, "body": body})
        if len(calls) == 1:
            return {
                "ok": True, "http_status": 200, "code": "Success",
                "data": {"list": [{"id": 1}, {"id": 2}, {"id": 3}], "nextPageToken": "t1"},
            }
        return {
            "ok": True, "http_status": 200, "code": "Success",
            "data": {"list": [{"id": 4}, {"id": 5}]},
        }

    return fake


def test_bounded_query_merges_pages(monkeypatch):
    calls = []
    monkeypatch.setattr(xdr_query, "call_xdr_openapi", _fake_pages(calls))
    result = asyncio.run(run_bounded_query(
        method="POST", path="/api/xdr/v1/alerts",
        query={}, body={"pageToken": ""},
        max_rows=10, max_pages=3, persist_cursor=False,
    ))
    assert result["ok"] is True
    assert [r["id"] for r in result["data"]["list"]] == [1, 2, 3, 4, 5]
    meta = result["query_meta"]
    assert meta["pages"] == 2
    assert meta["returned"] == 5
    assert meta["has_more"] is False
    assert meta["cursor_id"] is None
    assert calls[1]["body"]["pageToken"] == "t1"


def test_bounded_query_truncates_at_max_rows(monkeypatch):
    calls = []
    monkeypatch.setattr(xdr_query, "call_xdr_openapi", _fake_pages(calls))
    result = asyncio.run(run_bounded_query(
        method="POST", path="/api/xdr/v1/alerts",
        query={}, body={},
        max_rows=2, max_pages=3, persist_cursor=False,
    ))
    assert [r["id"] for r in result["data"]["list"]] == [1, 2]
    assert result["query_meta"]["returned"] == 2
    assert result["query_meta"]["has_more"] is True


def test_bounded_query_retries_retryable(monkeypatch):
    calls = []

    async def fake(method, path, query, body, headers):
        calls.append(1)
        if len(calls) == 1:
            return {"ok": False, "error_type": "RATE_LIMITED", "error": "429", "retryable": True}
        return {"ok": True, "data": {"list": [{"id": 1}]}}

    monkeypatch.setattr(xdr_query, "call_xdr_openapi", fake)
    result = asyncio.run(run_bounded_query(
        method="POST", path="/api/xdr/v1/alerts", body={},
        max_rows=10, max_pages=1, persist_cursor=False,
    ))
    assert result["ok"] is True
    assert len(calls) == 2
