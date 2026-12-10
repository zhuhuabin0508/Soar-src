"""资产发现接入公共层：HTTP 请求、Excel 批处理与统一调度。

- ``ApiExecutor``：统一处理 URL 校验、签名、超时、重试、异常与响应解析；
- ``iter_excel_rows``：统一解析 Excel 表头与数据行；
- ``run_asset_ingest``：同一套处理函数兼容 HTTP 任务与 Excel 行数据。

HTTP 并发由 ``ManagedThreadPool`` 控制；Excel 默认在主线程按批处理，
也可以通过 ``pool`` 复用同一套线程池。
"""
from __future__ import annotations

import io
import random
import time
from contextlib import nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO, Callable, Iterable, Iterator, Mapping

import httpx
from openpyxl import load_workbook
from openpyxl.worksheet.worksheet import Worksheet

from app.core.api_thread_pool import ManagedThreadPool
from app.core.security import validate_outbound_url

Signer = Callable[["ApiRequest"], None]
Parser = Callable[[httpx.Response], Any]


class ApiIntegrationError(RuntimeError):
    """API 对接异常，保留状态码、尝试次数与响应片段。"""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 0,
        attempts: int = 0,
        response_text: str = "",
    ):
        super().__init__(message)
        self.status_code = int(status_code or 0)
        self.attempts = int(attempts or 0)
        self.response_text = response_text or ""


@dataclass
class ApiRequest:
    """一次 HTTP 请求的声明。"""

    method: str = "POST"
    path: str = ""
    params: dict[str, Any] | None = None
    json_body: dict[str, Any] | None = None
    headers: dict[str, str] | None = None
    timeout: float = 30.0
    verify: bool = False
    retries: int | None = None

    def __post_init__(self) -> None:
        if not (self.method or "").strip():
            raise ValueError("HTTP method 不能为空")
        if not (self.path or "").strip():
            raise ValueError("请求 path 不能为空")
        if self.timeout <= 0:
            raise ValueError("timeout 必须大于 0")
        if self.retries is not None and self.retries < 0:
            raise ValueError("retries 不能为负数")


@dataclass
class ApiResponse:
    """统一响应结果；``ok=False`` 时通过 ``error`` 查看原因。"""

    ok: bool
    status_code: int = 0
    data: Any = None
    text: str = ""
    attempts: int = 0
    elapsed_ms: int = 0
    error: str = ""


class ApiExecutor:
    """可复用的 HTTP 执行器。"""

    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 30.0,
        verify: bool = False,
        retries: int = 2,
        backoff: float = 0.5,
        max_backoff: float = 5.0,
        jitter: float = 0.1,
        trust_env: bool = False,
        transport: httpx.BaseTransport | None = None,
    ):
        self.base_url = (base_url or "").strip()
        if not self.base_url:
            raise ValueError("API base_url 不能为空")
        self.timeout = float(timeout)
        self.verify = bool(verify)
        self.retries = max(0, int(retries))
        self.backoff = max(0.0, float(backoff))
        self.max_backoff = max(self.backoff, float(max_backoff))
        self.jitter = max(0.0, float(jitter))
        self.trust_env = bool(trust_env)
        self.transport = transport

    def request(
        self,
        request: ApiRequest,
        *,
        signer: Signer | None = None,
        parser: Parser | None = None,
        client: httpx.Client | None = None,
    ) -> Any:
        """执行请求并返回解析后的数据；失败抛 ``ApiIntegrationError``。"""
        result = self.safe_request(
            request, signer=signer, parser=parser, client=client,
        )
        if not result.ok:
            raise ApiIntegrationError(
                result.error or "API 请求失败",
                status_code=result.status_code,
                attempts=result.attempts,
                response_text=result.text,
            )
        return result.data

    def safe_request(
        self,
        request: ApiRequest,
        *,
        signer: Signer | None = None,
        parser: Parser | None = None,
        client: httpx.Client | None = None,
    ) -> ApiResponse:
        """执行请求并返回统一结果，不抛业务异常。"""
        retries = self.retries if request.retries is None else max(0, int(request.retries))
        attempts = 0
        started = time.perf_counter()
        last_status = 0
        last_text = ""
        for attempt in range(retries + 1):
            attempts = attempt + 1
            attempt_req = self._clone_request(request)
            try:
                if signer is not None:
                    signer(attempt_req)
                url = self._build_url(attempt_req.path)
                kwargs: dict[str, Any] = {
                    "headers": dict(attempt_req.headers or {}),
                }
                if attempt_req.params:
                    kwargs["params"] = attempt_req.params
                if attempt_req.json_body is not None:
                    kwargs["json"] = attempt_req.json_body
                with self._client(
                    timeout=attempt_req.timeout,
                    verify=attempt_req.verify,
                    client=client,
                ) as active:
                    response = active.request(
                        attempt_req.method.upper(), url, **kwargs,
                    )
            except httpx.RequestError as exc:
                if attempt < retries:
                    self._sleep(attempt)
                    continue
                return ApiResponse(
                    ok=False,
                    status_code=last_status,
                    text=last_text,
                    attempts=attempts,
                    elapsed_ms=self._elapsed_ms(started),
                    error=f"请求异常: {exc}",
                )
            except ApiIntegrationError as exc:
                return ApiResponse(
                    ok=False,
                    status_code=exc.status_code,
                    text=last_text,
                    attempts=attempts,
                    elapsed_ms=self._elapsed_ms(started),
                    error=str(exc),
                )
            except Exception as exc:  # noqa: BLE001
                return ApiResponse(
                    ok=False,
                    status_code=last_status,
                    text=last_text,
                    attempts=attempts,
                    elapsed_ms=self._elapsed_ms(started),
                    error=f"请求准备失败: {exc}",
                )

            last_status = response.status_code
            last_text = (response.text or "")[:500]
            if response.status_code == 429 or 500 <= response.status_code < 600:
                if attempt < retries:
                    self._sleep(attempt, response)
                    continue
            if response.status_code >= 400:
                return ApiResponse(
                    ok=False,
                    status_code=response.status_code,
                    text=last_text,
                    attempts=attempts,
                    elapsed_ms=self._elapsed_ms(started),
                    error=(
                        f"HTTP {response.status_code}: "
                        f"{(response.text or '')[:300]}"
                    ),
                )

            try:
                data = parser(response) if parser is not None else response.json()
            except ApiIntegrationError as exc:
                return ApiResponse(
                    ok=False,
                    status_code=exc.status_code or response.status_code,
                    text=last_text,
                    attempts=attempts,
                    elapsed_ms=self._elapsed_ms(started),
                    error=str(exc),
                )
            except Exception as exc:  # noqa: BLE001
                return ApiResponse(
                    ok=False,
                    status_code=response.status_code,
                    text=last_text,
                    attempts=attempts,
                    elapsed_ms=self._elapsed_ms(started),
                    error=f"响应解析失败: {exc}",
                )
            return ApiResponse(
                ok=True,
                status_code=response.status_code,
                data=data,
                text=last_text,
                attempts=attempts,
                elapsed_ms=self._elapsed_ms(started),
            )

        return ApiResponse(
            ok=False,
            status_code=last_status,
            text=last_text,
            attempts=attempts,
            elapsed_ms=self._elapsed_ms(started),
            error="API 请求失败",
        )

    def _build_url(self, path: str) -> str:
        base = self.base_url.rstrip("/")
        suffix = path if path.startswith("/") else f"/{path}"
        url = f"{base}{suffix}"
        try:
            validate_outbound_url(url, field="API 地址")
        except ValueError as exc:
            raise ApiIntegrationError(str(exc)) from exc
        return url

    def _client(
        self,
        *,
        timeout: float,
        verify: bool,
        client: httpx.Client | None,
    ):
        if client is not None:
            return nullcontext(client)
        return httpx.Client(
            timeout=timeout,
            verify=verify,
            trust_env=self.trust_env,
            transport=self.transport,
        )

    def _sleep(self, attempt: int, response: httpx.Response | None = None) -> None:
        delay = min(self.max_backoff, self.backoff * (2 ** attempt))
        if response is not None:
            retry_after = response.headers.get("Retry-After", "").strip()
            if retry_after.isdigit():
                delay = max(delay, float(retry_after))
        if self.jitter:
            delay += random.uniform(0, self.jitter)
        if delay > 0:
            time.sleep(delay)

    @staticmethod
    def _clone_request(request: ApiRequest) -> ApiRequest:
        return ApiRequest(
            method=request.method,
            path=request.path,
            params=dict(request.params) if request.params else None,
            json_body=dict(request.json_body) if request.json_body is not None else None,
            headers=dict(request.headers) if request.headers else None,
            timeout=request.timeout,
            verify=request.verify,
            retries=request.retries,
        )

    @staticmethod
    def _elapsed_ms(started: float) -> int:
        return int((time.perf_counter() - started) * 1000)


def _open_workbook(source: str | Path | bytes | bytearray | BinaryIO):
    if isinstance(source, (bytes, bytearray)):
        return load_workbook(io.BytesIO(source), read_only=True, data_only=True)
    if isinstance(source, (str, Path)):
        return load_workbook(source, read_only=True, data_only=True)
    if hasattr(source, "read"):
        try:
            source.seek(0)
        except Exception:  # noqa: BLE001
            pass
        return load_workbook(source, read_only=True, data_only=True)
    raise TypeError("Excel 来源必须是路径、bytes 或可读文件对象")


def _select_sheet(workbook, sheet_name: str | int | None) -> Worksheet:
    if sheet_name is None:
        sheet = workbook.active
    elif isinstance(sheet_name, int):
        sheet = workbook.worksheets[sheet_name]
    else:
        sheet = workbook[sheet_name]
    if sheet is None:
        raise ValueError("Excel 中找不到指定工作表")
    return sheet


def iter_excel_rows(
    source: str | Path | bytes | bytearray | BinaryIO,
    *,
    sheet_name: str | int | None = None,
    header_row: int = 1,
    field_map: Mapping[str, str] | None = None,
    max_rows: int | None = None,
) -> Iterator[dict[str, Any]]:
    """逐行读取 Excel，返回以表头为键的字典。"""
    if header_row < 1:
        raise ValueError("header_row 必须从 1 开始")
    workbook = _open_workbook(source)
    try:
        sheet = _select_sheet(workbook, sheet_name)
        rows = sheet.iter_rows(min_row=header_row, values_only=True)
        header_values = next(rows, None)
        if header_values is None:
            raise ValueError("Excel 为空，缺少表头")
        headers = [str(v).strip() if v is not None else "" for v in header_values]
        non_empty = [h for h in headers if h]
        if not non_empty:
            raise ValueError("Excel 表头为空")
        if len(non_empty) != len(set(non_empty)):
            raise ValueError("Excel 表头存在重复列")
        emitted = 0
        for row in rows:
            if all(v is None or str(v).strip() == "" for v in row):
                continue
            item: dict[str, Any] = {}
            for header, value in zip(headers, row):
                if not header:
                    continue
                key = field_map.get(header, header) if field_map else header
                item[key] = value
            if item:
                yield item
                emitted += 1
                if max_rows is not None and emitted >= max_rows:
                    return
    finally:
        workbook.close()


def read_excel_rows(
    source: str | Path | bytes | bytearray | BinaryIO,
    **kwargs: Any,
) -> list[dict[str, Any]]:
    return list(iter_excel_rows(source, **kwargs))


@dataclass
class IngestStats:
    """统一批处理统计。"""

    total: int = 0
    succeeded: int = 0
    failed: int = 0
    skipped: int = 0
    errors: list[str] = field(default_factory=list)

    def add_error(self, message: str, *, max_errors: int = 20) -> None:
        if len(self.errors) < max_errors:
            self.errors.append(message)


def run_http_batch(
    items: Iterable[Any],
    worker: Callable[[Any], Any],
    *,
    pool: ManagedThreadPool,
    timeout: float | None = None,
    max_errors: int = 20,
) -> tuple[list[Any], IngestStats]:
    """把 HTTP 对接任务提交到线程池，按提交顺序返回成功结果。"""
    stats = IngestStats()
    pending: list[tuple[Any, Any]] = []
    for item in items:
        stats.total += 1
        try:
            future = pool.submit(worker, item)
        except Exception as exc:  # noqa: BLE001
            stats.failed += 1
            stats.add_error(str(exc), max_errors=max_errors)
            continue
        pending.append((item, future))

    results: list[Any] = []
    for item, future in pending:
        try:
            results.append(pool.result(future, timeout=timeout))
            stats.succeeded += 1
        except Exception as exc:  # noqa: BLE001
            stats.failed += 1
            stats.add_error(str(exc), max_errors=max_errors)
    return results, stats


def run_excel_batch(
    rows: Iterable[dict[str, Any]],
    worker: Callable[[dict[str, Any]], Any],
    *,
    pool: ManagedThreadPool | None = None,
    batch_size: int = 500,
    timeout: float | None = None,
    max_errors: int = 20,
) -> tuple[list[Any], IngestStats]:
    """按批处理 Excel 行；传入线程池时复用同一套并发控制。"""
    stats = IngestStats()
    results: list[Any] = []
    if batch_size < 1:
        raise ValueError("batch_size 必须大于 0")

    batch: list[dict[str, Any]] = []
    for row in rows:
        batch.append(row)
        if len(batch) >= batch_size:
            _run_excel_chunk(
                batch, worker, pool, timeout, max_errors, results, stats,
            )
            batch = []
    if batch:
        _run_excel_chunk(
            batch, worker, pool, timeout, max_errors, results, stats,
        )
    return results, stats


def _run_excel_chunk(
    rows: list[dict[str, Any]],
    worker: Callable[[dict[str, Any]], Any],
    pool: ManagedThreadPool | None,
    timeout: float | None,
    max_errors: int,
    results: list[Any],
    stats: IngestStats,
) -> None:
    if pool is None:
        for row in rows:
            stats.total += 1
            try:
                results.append(worker(row))
                stats.succeeded += 1
            except Exception as exc:  # noqa: BLE001
                stats.failed += 1
                stats.add_error(str(exc), max_errors=max_errors)
        return
    chunk_results, chunk_stats = run_http_batch(
        rows, worker, pool=pool, timeout=timeout, max_errors=max_errors,
    )
    results.extend(chunk_results)
    stats.total += chunk_stats.total
    stats.succeeded += chunk_stats.succeeded
    stats.failed += chunk_stats.failed
    stats.skipped += chunk_stats.skipped
    stats.errors.extend(chunk_stats.errors[: max(0, max_errors - len(stats.errors))])


def run_asset_ingest(
    mode: str,
    source: Iterable[Any] | str | Path | bytes | bytearray | BinaryIO,
    worker: Callable[[Any], Any],
    *,
    pool: ManagedThreadPool | None = None,
    excel_options: dict[str, Any] | None = None,
    batch_size: int = 500,
    timeout: float | None = None,
    max_errors: int = 20,
) -> tuple[list[Any], IngestStats]:
    """统一入口：``mode=http`` 处理 HTTP 任务，``mode=excel`` 处理 Excel。"""
    normalized = (mode or "").strip().lower()
    if normalized in ("http", "api"):
        if pool is None:
            raise ValueError("HTTP 模式必须传入线程池")
        if isinstance(source, (str, Path, bytes, bytearray)) or hasattr(source, "read"):
            raise TypeError("HTTP 模式的 source 必须是可迭代任务列表")
        return run_http_batch(
            source, worker, pool=pool, timeout=timeout, max_errors=max_errors,
        )
    if normalized == "excel":
        options = dict(excel_options or {})
        rows = (
            iter_excel_rows(source, **options)
            if isinstance(source, (str, Path, bytes, bytearray)) or hasattr(source, "read")
            else source
        )
        return run_excel_batch(
            rows,
            worker,
            pool=pool,
            batch_size=batch_size,
            timeout=timeout,
            max_errors=max_errors,
        )
    raise ValueError(f"不支持的接入模式: {mode}")
