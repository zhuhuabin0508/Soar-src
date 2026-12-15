"""资产中心：来源批次汇总与认领筛选口径回归测试。"""
import os
import sys

sys.path.insert(
    0,
    "/app" if os.path.isdir("/app") else os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
)

from app.api.v1.asset_center import _summarize_freshness


def _fresh(resource_type: str, status: str, last_sync: str = "2026-12-14 10:00:00") -> dict:
    return {
        "resource_type": resource_type,
        "status": status,
        "last_sync": last_sync,
    }


def test_summarize_freshness_marks_failed_when_one_intranet_batch_fails():
    summary = _summarize_freshness([
        _fresh("intranet_mapping_host:19", "success", "2026-12-14 10:00:00"),
        _fresh("intranet_mapping_service:19", "failed", "2026-12-14 09:00:00"),
    ])

    assert summary["intranet_mapping"]["status"] == "failed"
    assert summary["intranet_mapping"]["data_complete"] is False


def test_summarize_freshness_marks_partial_and_success():
    partial = _summarize_freshness([
        _fresh("qingteng_host", "partial"),
    ])
    success = _summarize_freshness([
        _fresh("intranet_mapping_host:19", "success"),
        _fresh("intranet_mapping_service:19", "success"),
    ])

    assert partial["qingteng"]["status"] == "partial"
    assert partial["qingteng"]["data_complete"] is False
    assert success["intranet_mapping"]["status"] == "success"
    assert success["intranet_mapping"]["data_complete"] is True
