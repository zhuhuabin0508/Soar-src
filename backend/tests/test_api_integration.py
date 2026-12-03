"""API/Excel 公共接入：签名、重试、解析、批处理兼容性测试。"""
import json
import os
import sys

sys.path.insert(0, "/app" if os.path.isdir("/app") else os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import httpx  # noqa: E402
import pytest  # noqa: E402
from openpyxl import Workbook  # noqa: E402

from app.core.api_integration import (  # noqa: E402
    ApiExecutor,
    ApiIntegrationError,
    ApiRequest,
    iter_excel_rows,
    run_asset_ingest,
    run_excel_batch,
)
from app.core.api_thread_pool import ManagedThreadPool, ThreadPoolConfig  # noqa: E402


def test_api_request_validation():
    with pytest.raises(ValueError):
        ApiRequest(method="", path="/x")
    with pytest.raises(ValueError):
        ApiRequest(method="GET", path="")
    with pytest.raises(ValueError):
        ApiRequest(method="GET", path="/x", timeout=0)
    with pytest.raises(ValueError):
        ApiRequest(method="GET", path="/x", retries=-1)


def test_api_executor_signs_and_parses():
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json={"code": "1", "data": {"ok": True}})

    def signer(request: ApiRequest) -> None:
        request.json_body = {**(request.json_body or {}), "token": "signed"}
        request.headers = {**(request.headers or {}), "X-Test": "1"}

    def parser(response: httpx.Response) -> dict:
        body = response.json()
        if str(body.get("code")) != "1":
            raise ApiIntegrationError("业务失败", status_code=response.status_code)
        return body["data"]

    executor = ApiExecutor(
        "https://example.com",
        transport=httpx.MockTransport(handler),
        retries=0,
    )
    data = executor.request(
        ApiRequest(method="POST", path="/api/test", json_body={"value": 1}),
        signer=signer,
        parser=parser,
    )
    assert data == {"ok": True}
    assert len(captured) == 1
    assert captured[0].headers["X-Test"] == "1"
    assert json.loads(captured[0].content) == {"value": 1, "token": "signed"}


def test_api_executor_retries_500_then_success():
    statuses = [500, 200]
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        status = statuses.pop(0)
        return httpx.Response(status, json={"ok": status == 200})

    executor = ApiExecutor(
        "https://example.com",
        transport=httpx.MockTransport(handler),
        retries=1,
        backoff=0,
        max_backoff=0,
        jitter=0,
    )
    result = executor.safe_request(ApiRequest(method="GET", path="/retry"))
    assert result.ok is True
    assert result.attempts == 2
    assert calls == 2


def test_api_executor_does_not_retry_400():
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(400, text="bad request")

    executor = ApiExecutor(
        "https://example.com",
        transport=httpx.MockTransport(handler),
        retries=3,
        backoff=0,
        jitter=0,
    )
    result = executor.safe_request(ApiRequest(method="POST", path="/bad"))
    assert result.ok is False
    assert result.status_code == 400
    assert result.attempts == 1
    assert calls == 1


def test_api_executor_business_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": "10", "msg": "身份认证非法"})

    def parser(response: httpx.Response) -> dict:
        body = response.json()
        if str(body.get("code")) != "1":
            raise ApiIntegrationError(
                f"code={body.get('code')}: {body.get('msg')}",
                status_code=response.status_code,
            )
        return body

    executor = ApiExecutor(
        "https://example.com",
        transport=httpx.MockTransport(handler),
        retries=0,
    )
    result = executor.safe_request(
        ApiRequest(method="POST", path="/business"), parser=parser,
    )
    assert result.ok is False
    assert "身份认证非法" in result.error


def _make_excel(path, headers, rows):
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(headers)
    for row in rows:
        sheet.append(row)
    workbook.save(path)
    workbook.close()


def test_iter_excel_rows_with_field_map(tmp_path):
    path = tmp_path / "assets.xlsx"
    _make_excel(
        path,
        ["source_id", "name", "ip"],
        [["1", "host-a", "10.0.0.1"], ["2", "host-b", "10.0.0.2"]],
    )
    rows = list(iter_excel_rows(path, field_map={"source_id": "id"}))
    assert rows == [
        {"id": "1", "name": "host-a", "ip": "10.0.0.1"},
        {"id": "2", "name": "host-b", "ip": "10.0.0.2"},
    ]


def test_iter_excel_rows_from_upload_bytes(tmp_path):
    path = tmp_path / "upload.xlsx"
    _make_excel(path, ["source_id", "name"], [["1", "host-a"]])
    rows = list(iter_excel_rows(path.read_bytes()))
    assert rows == [{"source_id": "1", "name": "host-a"}]


def test_iter_excel_rows_rejects_duplicate_headers(tmp_path):
    path = tmp_path / "duplicate.xlsx"
    _make_excel(path, ["id", "id"], [["1", "2"]])
    with pytest.raises(ValueError, match="重复"):
        list(iter_excel_rows(path))


def test_run_excel_batch_collects_row_errors():
    rows = [{"source_id": "1"}, {"source_id": "2"}]

    def worker(row):
        if row["source_id"] == "2":
            raise ValueError("bad row")
        return row

    results, stats = run_excel_batch(rows, worker)
    assert results == [{"source_id": "1"}]
    assert stats.total == 2
    assert stats.failed == 1
    assert "bad row" in stats.errors[0]


def test_run_asset_ingest_http_and_excel_compatible(tmp_path):
    def worker(row):
        return {"id": str(row["source_id"]), "name": row["name"]}

    http_rows = [
        {"source_id": "1", "name": "host-a"},
        {"source_id": "2", "name": "host-b"},
    ]
    path = tmp_path / "assets.xlsx"
    _make_excel(
        path,
        ["source_id", "name"],
        [["1", "host-a"], ["2", "host-b"]],
    )

    pool = ManagedThreadPool(ThreadPoolConfig(
        name="ingest-test",
        core_threads=1,
        max_threads=2,
        queue_capacity=10,
        task_timeout=2,
        submit_timeout=1,
        idle_timeout=0.2,
    ))
    with pool:
        http_results, http_stats = run_asset_ingest(
            "http", http_rows, worker, pool=pool,
        )
        excel_results, excel_stats = run_asset_ingest(
            "excel", path, worker, pool=pool,
        )

    assert http_results == excel_results == [
        {"id": "1", "name": "host-a"},
        {"id": "2", "name": "host-b"},
    ]
    assert http_stats.succeeded == excel_stats.succeeded == 2
    assert http_stats.failed == excel_stats.failed == 0
