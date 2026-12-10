"""异步任务与上传处理公共工具。

供项目内所有「异步派发 + 文件导入 + 防重复提交」场景复用：

- ``save_upload_to_disk``：流式落盘、大小限制、扩展名校验、SHA-256 指纹；
- ``idempotency_lock`` / ``try_acquire_idempotency_lock``：基于 Redis 的幂等锁，
  防止短时间重复派发同一后台任务；
- ``is_retryable_exception`` / ``retry_countdown``：统一 Celery 任务重试口径
  （业务校验异常不重试，网络/IO/未知异常按指数退避重试）。

示例::

    saved = save_upload_to_disk(
        file.file, file.filename, "uploads/imports",
        max_bytes=200 * 1024 * 1024, allowed_suffixes=(".csv", ".xlsx"),
    )
    with idempotency_lock(build_idempotency_key("sync", "hosts", mode)) as acquired:
        if not acquired:
            return {"deduplicated": True}
        task = sync_task.delay(saved.path)
"""
from __future__ import annotations

import hashlib
import logging
import os
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from typing import BinaryIO, Iterator, Sequence

logger = logging.getLogger(__name__)

LOCK_PREFIX = "soar:idempotent:"


class UploadValidationError(ValueError):
    """上传文件校验失败；``status_code`` 供 API 层直接映射 HTTP 状态码。"""

    status_code = 400


class UploadTooLargeError(UploadValidationError):
    """上传文件超过大小限制。"""

    status_code = 413


@dataclass(frozen=True)
class SavedUpload:
    """上传文件落盘结果。"""

    path: str
    filename: str
    size: int
    sha256: str


def _safe_remove(path: str) -> None:
    try:
        os.remove(path)
    except FileNotFoundError:
        return
    except OSError as exc:
        logger.warning("清理临时文件失败 path=%s err=%s", path, exc)


def save_upload_to_disk(
    source: BinaryIO,
    filename: str,
    dest_dir: str,
    *,
    max_bytes: int,
    allowed_suffixes: Sequence[str] | None = None,
    chunk_size: int = 1024 * 1024,
) -> SavedUpload:
    """把上传流式写入磁盘，同时计算大小与 SHA-256。

    Args:
        source: 可读二进制流（FastAPI 中为 ``UploadFile.file``）。
        filename: 原始文件名，用于扩展名校验与展示。
        dest_dir: 目标目录，不存在时自动创建。
        max_bytes: 允许的最大字节数，超出抛 ``UploadTooLargeError``。
        allowed_suffixes: 允许的扩展名（如 ``(".csv", ".xlsx")``），为空不限制。
        chunk_size: 单次读取大小，默认 1MB。

    Returns:
        ``SavedUpload(path, filename, size, sha256)``。

    Raises:
        UploadTooLargeError: 文件超过 ``max_bytes``。
        UploadValidationError: 文件为空或扩展名不允许。
        OSError: 磁盘写入失败（已自动清理不完整文件）。
    """
    display_name = (filename or "upload").strip() or "upload"
    suffix = os.path.splitext(display_name)[1].lower()
    if allowed_suffixes:
        allowed = tuple(item.lower() for item in allowed_suffixes)
        if suffix not in allowed:
            raise UploadValidationError(
                "仅支持 " + " / ".join(allowed) + " 文件"
            )
    if max_bytes <= 0:
        raise ValueError("max_bytes 必须大于 0")
    if chunk_size <= 0:
        raise ValueError("chunk_size 必须大于 0")

    os.makedirs(dest_dir, exist_ok=True)
    target = os.path.join(dest_dir, f"{uuid.uuid4().hex}{suffix}")
    hasher = hashlib.sha256()
    total = 0
    try:
        with open(target, "wb") as out:
            while True:
                chunk = source.read(chunk_size)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise UploadTooLargeError(
                        f"文件超过 {max_bytes // (1024 * 1024)}MB"
                    )
                hasher.update(chunk)
                out.write(chunk)
        if total == 0:
            raise UploadValidationError("文件为空")
    except Exception:
        _safe_remove(target)
        raise

    return SavedUpload(
        path=target,
        filename=display_name,
        size=total,
        sha256=hasher.hexdigest(),
    )


def build_idempotency_key(*parts: object) -> str:
    """拼接带命名空间的幂等锁 key，忽略空值。"""
    values = [str(part) for part in parts if part not in (None, "")]
    return LOCK_PREFIX + ":".join(values)


def _get_redis():
    # 延迟导入，避免 core 模块在 Redis 未配置时（如单元测试）产生副作用
    from app.core.redis_client import get_redis

    return get_redis()


def try_acquire_idempotency_lock(
    key: str,
    ttl_seconds: int = 120,
    *,
    redis_client=None,
) -> bool:
    """尝试获取幂等锁（``SET NX EX``）。

    Redis 不可用时降级为「获取成功」，保证业务可用性；重复派发仍由
    前端按钮状态与任务侧检查兜底。
    """
    try:
        client = redis_client or _get_redis()
        return bool(client.set(key, "1", nx=True, ex=max(1, int(ttl_seconds))))
    except Exception as exc:  # noqa: BLE001
        logger.warning("幂等锁不可用，降级放行 key=%s err=%s", key, exc)
        return True


def release_idempotency_lock(key: str, *, redis_client=None) -> None:
    """释放幂等锁；Redis 异常仅记录日志，不影响主流程。"""
    try:
        (redis_client or _get_redis()).delete(key)
    except Exception as exc:  # noqa: BLE001
        logger.warning("释放幂等锁失败 key=%s err=%s", key, exc)


@contextmanager
def idempotency_lock(
    key: str,
    ttl_seconds: int = 120,
    *,
    redis_client=None,
) -> Iterator[bool]:
    """幂等锁上下文：失败时自动释放，成功时保留至 TTL 到期。

    成功退出不释放锁，是为了让「任务派发成功但仍在排队/执行」的窗口内
    继续拦截重复提交；任务异常或派发失败时立即释放，允许用户重试。
    """
    acquired = try_acquire_idempotency_lock(
        key, ttl_seconds, redis_client=redis_client,
    )
    try:
        yield acquired
    except Exception:
        if acquired:
            release_idempotency_lock(key, redis_client=redis_client)
        raise


def is_retryable_exception(exc: BaseException) -> bool:
    """判断异步任务异常是否值得重试。

    业务校验类异常（``ValueError``）与带 HTTP 状态码的异常不重试，
    其余网络/IO/数据库/未知异常按可重试处理。
    """
    if isinstance(exc, ValueError):
        return False
    if getattr(exc, "status_code", None):
        return False
    return True


def retry_countdown(retries: int, *, base_seconds: int = 5, max_seconds: int = 60) -> int:
    """指数退避重试间隔（5s / 10s / 20s ...，上限 60s）。"""
    exponent = max(0, int(retries or 0))
    return min(int(max_seconds), int(base_seconds) * (2 ** exponent))
