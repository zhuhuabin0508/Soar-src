"""P4 分析台账基础单测。"""
import os
import sys

sys.path.insert(0, "/app" if os.path.isdir("/app") else os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core import analysis_ledger


def test_record_without_run_context_is_noop():
    assert analysis_ledger.current_run_id() is None
    analysis_ledger.record_tool_evidence(
        tool_name="query_xdr_openapi",
        arguments={"path": "/api/xdr/v1/alerts"},
        result={"ok": True, "data": [{"id": 1}]},
    )
    assert analysis_ledger.current_run_id() is None


def test_extract_log_ids_dedup_and_limit():
    ids: set[str] = set()
    payload = {
        "data": {
            "list": [
                {"alertId": "a-1", "uuid": "u-1"},
                {"alertId": "a-1", "log_id": "l-1"},
                {"other": "ignored"},
            ]
        }
    }
    analysis_ledger._extract_log_ids(payload, ids)
    assert ids == {"a-1", "u-1", "l-1"}


def test_strip_untrusted_markers():
    text = "<<<UNTRUSTED_XDR_DATA\n{\"a\":1}\nUNTRUSTED_XDR_DATA>>>"
    assert analysis_ledger._strip_untrusted(text).strip() == '{"a":1}'
