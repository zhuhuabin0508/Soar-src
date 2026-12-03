"""统一资产来源适配：归一化与字段映射单测。"""
from app.core.unified_asset_sources import (
    extract_mac_from_raw,
    extract_ips_from_raw,
    is_usable_host_ip,
    normalize_cidr,
    normalize_hostname,
    normalize_ip,
    normalize_mac,
)


def test_normalize_ip_strip_port():
    assert normalize_ip("192.168.1.1:8080") == "192.168.1.1"


def test_normalize_hostname_short():
    assert normalize_hostname("HOST.EXAMPLE.COM.") == "host"


def test_normalize_mac_colon():
    assert normalize_mac("00:50:56:36:35:BB") == "00:50:56:36:35:BB"


def test_normalize_mac_rejects_zero_broadcast_multicast():
    assert normalize_mac("00:00:00:00:00:00") == ""
    assert normalize_mac("FF:FF:FF:FF:FF:FF") == ""
    assert normalize_mac("EE:EE:EE:EE:EE:EE") == ""
    assert normalize_mac("01:00:5E:00:00:01") == ""


def test_extract_mac_qingteng_network_cards():
    raw = {"network_cards": [{"mac": "00:50:56:36:35:bb"}]}
    assert extract_mac_from_raw(raw, "qingteng_host") == "00:50:56:36:35:BB"


def test_extract_mac_qingteng_skips_lo_zero_mac():
    raw = {
        "network_cards": [
            {"mac": "00:00:00:00:00:00"},
            {"mac": "00:11:22:33:44:55"},
        ]
    }
    assert extract_mac_from_raw(raw, "qingteng_host") == "00:11:22:33:44:55"


def test_extract_mac_qingteng_all_unusable_returns_empty():
    raw = {"network_cards": [{"mac": "00:00:00:00:00:00"}, {"mac": "FF:FF:FF:FF:FF:FF"}]}
    assert extract_mac_from_raw(raw, "qingteng_host") == ""


def test_extract_mac_qingteng_network_cards_json_string():
    import json

    raw = {"network_cards": json.dumps([{"mac": "00:11:22:33:44:55"}])}
    assert extract_mac_from_raw(raw, "qingteng_host") == "00:11:22:33:44:55"


def test_extract_mac_qingteng_network_cards_invalid_json():
    assert extract_mac_from_raw({"network_cards": "not-json"}, "qingteng_host") == ""


def test_normalize_ip_rejects_loopback():
    assert normalize_ip("127.0.0.1") == ""
    assert is_usable_host_ip("127.0.0.1") is False


def test_normalize_cidr_slash():
    assert normalize_cidr("10.0.0.0/24") == "10.0.0.0/24"


def test_extract_ips_gov_network_cidr():
    raw = {"ip_address": "10.0.0.1", "cidr": "10.0.0.0/24"}
    ips = extract_ips_from_raw(raw, "e_government_network")
    assert "10.0.0.1" in ips
    assert "10.0.0.0/24" in ips