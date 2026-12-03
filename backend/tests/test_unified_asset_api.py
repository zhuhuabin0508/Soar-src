"""统一资产 API：契约与权限（schema 层；集成测在 PostgreSQL/Docker 跑）。"""
import os
import sys

sys.path.insert(
    0,
    "/app" if os.path.isdir("/app") else os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
)

import pytest
from pydantic import ValidationError

from app.schemas.unified_asset import ReconcileRequest


def test_reconcile_request_rejects_bad_source_types():
    with pytest.raises(ValidationError):
        ReconcileRequest(source_types=["not_a_source"])


def test_reconcile_request_truncates_device_ids():
    body = ReconcileRequest(device_ids=[1, 1, 2, 3])
    assert body.device_ids == [1, 2, 3]


def test_reconcile_request_device_ids_limit():
    with pytest.raises(ValidationError):
        ReconcileRequest(device_ids=list(range(201)))