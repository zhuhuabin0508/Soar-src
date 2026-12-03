"""L4 LookupList 名单匹配与条件操作符单测（不依赖 DB）。"""
import os
import sys

sys.path.insert(0, "/app" if os.path.isdir("/app") else os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core import lookup_list
from app.core.log_receiver_manager.pipeline.filter_stage import _match_op


def _specs():
    return {
        "bad_ips": {
            "name": "bad_ips", "type": "ip", "values": ["1.2.3.4", "10.0.0.0/8"],
            "lower_set": set(), "version": 1,
            "nets": [
                __import__("ipaddress").ip_network("1.2.3.4"),
                __import__("ipaddress").ip_network("10.0.0.0/8", strict=False),
            ],
        },
        "bad_domains": {
            "name": "bad_domains", "type": "domain",
            "values": ["Evil.COM"], "lower_set": {"evil.com"}, "version": 1,
        },
    }


def test_match_ip_and_cidr(monkeypatch):
    monkeypatch.setattr(lookup_list, "_ensure_cache", lambda: _specs())
    assert lookup_list.match("1.2.3.4", "bad_ips") is True
    assert lookup_list.match("10.1.2.3", "bad_ips") is True
    assert lookup_list.match("8.8.8.8", "bad_ips") is False
    assert lookup_list.match("8.8.8.8", "bad_ips", negate=True) is True
    assert lookup_list.match("not-an-ip", "bad_ips") is False


def test_match_domain_case_insensitive(monkeypatch):
    monkeypatch.setattr(lookup_list, "_ensure_cache", lambda: _specs())
    assert lookup_list.match("evil.com", "bad_domains") is True
    assert lookup_list.match("EVIL.COM", "bad_domains") is True
    assert lookup_list.match("good.com", "bad_domains") is False


def test_missing_list_fail_closed(monkeypatch):
    monkeypatch.setattr(lookup_list, "_ensure_cache", lambda: _specs())
    assert lookup_list.match("1.2.3.4", "missing") is False
    assert lookup_list.match("1.2.3.4", "missing", negate=True) is False


def test_missing_actual_fail_closed(monkeypatch):
    monkeypatch.setattr(lookup_list, "_ensure_cache", lambda: _specs())
    assert lookup_list.match(None, "bad_ips") is False
    assert lookup_list.match("", "bad_ips", negate=True) is False


def test_filter_operator_in_list(monkeypatch):
    monkeypatch.setattr(lookup_list, "_ensure_cache", lambda: _specs())
    assert _match_op("1.2.3.4", "in_list", "bad_ips") is True
    assert _match_op("8.8.8.8", "in_list", "bad_ips") is False
    assert _match_op("8.8.8.8", "not_in_list", "bad_ips") is True
    assert _match_op("1.2.3.4", "not_in_list", "bad_ips") is False
    assert _match_op("1.2.3.4", "in_list", "") is False


def test_rule_matcher_operator(monkeypatch):
    from app.engine.rule_matcher import _match_condition

    monkeypatch.setattr(lookup_list, "_ensure_cache", lambda: _specs())
    assert _match_condition({"src_ip": "10.9.9.9"}, {"field": "src_ip", "op": "in_list", "value": "bad_ips"})
    assert _match_condition({"src_ip": "1.1.1.1"}, {"field": "src_ip", "op": "not_in_list", "value": "bad_ips"})
    assert not _match_condition({"src_ip": "10.9.9.9"}, {"field": "src_ip", "op": "not_in_list", "value": "bad_ips"})
    assert not _match_condition({}, {"field": "src_ip", "op": "not_in_list", "value": "bad_ips"})
