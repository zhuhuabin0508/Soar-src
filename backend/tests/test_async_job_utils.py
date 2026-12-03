"""异步任务与上传公共工具单测。"""
import hashlib
import io

import pytest

from app.core import asset_upsert
from app.core.async_job_utils import (
    UploadTooLargeError,
    UploadValidationError,
    build_idempotency_key,
    idempotency_lock,
    is_retryable_exception,
    retry_countdown,
    save_upload_to_disk,
)


class _FakeRedis:
    """最小 Redis 替身：只实现幂等锁用到的 set(nx)/delete。"""

    def __init__(self):
        self.store = {}

    def set(self, key, value, nx=False, ex=None):
        if nx and key in self.store:
            return None
        self.store[key] = value
        return True

    def delete(self, key):
        self.store.pop(key, None)


def test_save_upload_to_disk_streams_and_hashes(tmp_path):
    data = b"CMDB ID,IP\ncmdb-1,10.0.0.1\n"
    saved = save_upload_to_disk(
        io.BytesIO(data), "资产.CSV", str(tmp_path), max_bytes=1024,
    )
    assert saved.filename == "资产.CSV"
    assert saved.size == len(data)
    assert saved.sha256 == hashlib.sha256(data).hexdigest()
    assert saved.path.endswith(".csv")
    with open(saved.path, "rb") as fh:
        assert fh.read() == data


def test_save_upload_rejects_too_large_without_residue(tmp_path):
    with pytest.raises(UploadTooLargeError) as exc:
        save_upload_to_disk(
            io.BytesIO(b"x" * 64), "a.csv", str(tmp_path), max_bytes=32,
        )
    assert exc.value.status_code == 413
    assert list(tmp_path.iterdir()) == []


def test_save_upload_rejects_empty(tmp_path):
    with pytest.raises(UploadValidationError) as exc:
        save_upload_to_disk(io.BytesIO(b""), "a.csv", str(tmp_path), max_bytes=32)
    assert exc.value.status_code == 400
    assert list(tmp_path.iterdir()) == []


def test_save_upload_rejects_suffix(tmp_path):
    with pytest.raises(UploadValidationError) as exc:
        save_upload_to_disk(
            io.BytesIO(b"x"), "a.txt", str(tmp_path), max_bytes=32,
            allowed_suffixes=(".csv", ".xlsx"),
        )
    assert exc.value.status_code == 400
    assert list(tmp_path.iterdir()) == []


def test_idempotency_lock_blocks_duplicate_and_keeps_ttl():
    client = _FakeRedis()
    key = build_idempotency_key("demo", "sync", 1)
    with idempotency_lock(key, redis_client=client) as acquired:
        assert acquired is True
        with idempotency_lock(key, redis_client=client) as nested:
            assert nested is False
    # 成功退出保留锁，交给 TTL 释放
    with idempotency_lock(key, redis_client=client) as again:
        assert again is False


def test_idempotency_lock_released_on_exception():
    client = _FakeRedis()
    key = build_idempotency_key("demo", "sync")
    with pytest.raises(RuntimeError):
        with idempotency_lock(key, redis_client=client):
            raise RuntimeError("dispatch failed")
    with idempotency_lock(key, redis_client=client) as again:
        assert again is True


def test_retry_policy_helpers():
    assert is_retryable_exception(ConnectionError("network")) is True
    assert is_retryable_exception(ValueError("bad file")) is False

    class HttpError(Exception):
        status_code = 400

    assert is_retryable_exception(HttpError("bad request")) is False
    assert [retry_countdown(i) for i in range(4)] == [5, 10, 20, 40]
    assert retry_countdown(10) == 60


def test_chunked_bulk_upsert_commits_and_checkpoints(monkeypatch):
    calls = []

    def fake_bulk_upsert(db, model, rows, **kwargs):
        calls.append([row["source_id"] for row in rows])
        return len(rows), 0

    monkeypatch.setattr(asset_upsert, "bulk_upsert", fake_bulk_upsert)

    class FakeDB:
        commits = 0

        def commit(self):
            self.commits += 1

    db = FakeDB()
    checkpoints = []
    inserted, updated = asset_upsert.chunked_bulk_upsert(
        db,
        object,
        [{"source_id": str(i)} for i in range(5)],
        update_cols=["name"],
        chunk_size=2,
        on_chunk=lambda processed, total, ins, upd: checkpoints.append(
            (processed, total, ins, upd)
        ),
    )
    assert calls == [["0", "1"], ["2", "3"], ["4"]]
    assert checkpoints == [(2, 5, 2, 0), (4, 5, 4, 0), (5, 5, 5, 0)]
    assert db.commits == 3
    assert (inserted, updated) == (5, 0)


def test_chunked_bulk_upsert_resume_without_commit(monkeypatch):
    calls = []

    def fake_bulk_upsert(db, model, rows, **kwargs):
        calls.append(len(rows))
        return 1, 0

    monkeypatch.setattr(asset_upsert, "bulk_upsert", fake_bulk_upsert)

    class FakeDB:
        commits = 0

        def commit(self):
            self.commits += 1

    db = FakeDB()
    inserted, updated = asset_upsert.chunked_bulk_upsert(
        db,
        object,
        [{"source_id": str(i)} for i in range(4)],
        update_cols=["name"],
        chunk_size=2,
        start_offset=2,
        initial_inserted=10,
        initial_updated=3,
        commit_per_chunk=False,
    )
    assert calls == [2]
    assert db.commits == 0
    assert (inserted, updated) == (11, 3)
