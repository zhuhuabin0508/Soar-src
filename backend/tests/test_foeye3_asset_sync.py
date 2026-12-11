"""内网资产测绘（Foeye3）同步的单元测试。

覆盖：
- _resolve_type / _columns：设备维度解析与列表列
- _normalize_base_url：协议补全与尾部斜杠
- _host_values：IP 资产字段映射、状态标签、未知字段兜底
- _service_values：端口服务映射、body/header 截断保留
- fetch_page：info / list 两种响应结构解析
- to_dict：列表口径不返回重字段，详情口径返回

运行：python -m pytest tests/test_foeye3_asset_sync.py -v
"""
import os
import sys

sys.path.insert(0, "/app" if os.path.isdir("/app") else os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

from app.api.v1.govcloud import _columns, _resolve_type  # noqa: E402
from app.core import foeye3_asset_sync as sync_mod  # noqa: E402
from app.core.foeye3_asset_sync import (  # noqa: E402
    _host_values,
    _normalize_base_url,
    _service_values,
    _to_bool,
    _to_int,
    fetch_page,
)
from app.core.timezone import beijing_now  # noqa: E402
from app.models.device import Device  # noqa: E402
from app.models.foeye3_host import Foeye3HostAsset  # noqa: E402


def _device() -> Device:
    dev = Device(name="测绘测试", auth_type="foeye3", api_key="test-token")
    dev.id = 19
    dev.api_url = "https://10.132.0.4/"
    return dev


def test_resolve_type_and_columns():
    base, meta, dev = _resolve_type("intranet_mapping_host:19")
    assert base == "intranet_mapping_host" and dev == 19
    assert meta["source_group"] == "intranet_mapping"

    base, meta, dev = _resolve_type("intranet_mapping_service")
    assert base == "intranet_mapping_service" and dev is None

    host_keys = [c["key"] for c in _columns("intranet_mapping_host:19")]
    assert host_keys[0] == "ip" and "state_label" in host_keys

    service_keys = [c["key"] for c in _columns("intranet_mapping_service:19")]
    assert "port" in service_keys and "protocol" in service_keys


def test_normalize_base_url():
    assert _normalize_base_url(_device()) == "https://10.132.0.4"
    dev = _device()
    dev.api_url = "10.132.0.4"
    assert _normalize_base_url(dev) == "https://10.132.0.4"


def test_to_int_and_bool():
    assert _to_int("443") == 443
    assert _to_int(None) is None
    assert _to_int("abc") is None
    assert _to_bool(1) is True
    assert _to_bool("0") is False
    assert _to_bool(None) is None


def test_host_values_mapping_and_fallback():
    row = {
        "ip": "10.0.0.1",
        "state": 1,
        "asset_level": "核心",
        "name": "host-1",
        "mac": "00:11:22:33:44:55",
        "city": "深圳",
        "province": "广东",
        "company": "某单位",
        "business_app": "业务A",
        "username": "张三",
        "computer_room": "机房1",
        "hostname": "h1",
        "website_title": "首页",
        "port_size": 12,
        "add_way": "self_defined",
        "is_honeypot": False,
        "is_fraud": 0,
        "is_xc": 1,
        "custom_fields": {"flag": "x"},
        "rule_infos": [{"key": "business"}],
        "threat_status": {"threat_ip": []},
        "unknown_field": "keep-in-extra",
    }
    now = beijing_now()
    values = _host_values(_device(), row, 100, now)
    assert values is not None
    assert values["source_id"] == "19:10.0.0.1"
    assert values["state_label"] == "在线"
    assert values["port_size"] == 12
    assert values["rule_infos"] == [{"key": "business"}]
    assert values["extra"] == {"unknown_field": "keep-in-extra"}

    assert _host_values(_device(), {"state": 1}, 100, now) is None


def test_service_values_and_body_header_kept():
    row = {
        "ip": "10.0.0.2",
        "port": "443",
        "protocol": "https",
        "domain": "example.com",
        "subdomain": "",
        "isdomain": False,
        "host": "web",
        "title": "登录",
        "banner": "HTTP/1.1 200",
        "server": "nginx",
        "lastchecktime": "2026-12-01 10:00:00",
        "cert": "CN=example",
        "product": {"name": "nginx", "version": "1.24"},
        "geoip": {"city_name": "深圳"},
        "asn": {"as_number": 1},
        "certs": {"is_valid": True},
        "dom": {"foid": "x"},
        "rule_tags": {"product": "nginx"},
        "body": "\x00" + "x" * 5000,
        "header": "y" * 5000,
        "is_honeypot": 0,
        "is_fraud": 0,
        "is_xc": 0,
        "unknown_field": "keep",
    }
    now = beijing_now()
    values = _service_values(_device(), row, 101, now)
    assert values is not None
    assert values["source_id"] == "19:10.0.0.2:443:https"
    assert values["port"] == 443
    assert values["product"] == {"name": "nginx", "version": "1.24"}
    # body/header 不再静默丢失：清理 NUL 并截断后保留在 extra
    assert len(values["extra"]["body"]) == 4096
    assert "\x00" not in values["extra"]["body"]
    assert len(values["extra"]["header"]) == 4096
    assert values["extra"]["unknown_field"] == "keep"

    assert _service_values(_device(), {"port": 1}, 101, now) is None


def test_fetch_page_parses_info_and_list(monkeypatch):
    captured = {}

    def fake_get(device, path, params=None, **kwargs):
        captured["path"] = path
        captured["params"] = params
        if path == sync_mod.ASSET_PATH:
            return {"total": 2, "data": {"info": [{"ip": "10.0.0.1"}]}}
        return {"total": 3, "data": {"list": [{"ip": "10.0.0.2", "port": 80}]}}

    monkeypatch.setattr(sync_mod, "_get", fake_get)
    rows, total = fetch_page(_device(), sync_mod.ASSET_PATH, 1)
    assert total == 2 and rows[0]["ip"] == "10.0.0.1"
    assert captured["params"] == {"number": 1, "size": sync_mod.PAGE_SIZE}

    rows, total = fetch_page(_device(), sync_mod.SERVICE_PATH, 2)
    assert total == 3 and rows[0]["port"] == 80


def test_host_to_dict_omits_heavy_fields_by_default():
    host = Foeye3HostAsset(
        ip="10.0.0.3",
        rule_infos=[{"key": "business"}],
        threat_status={"threat_ip": [{"name": "漏洞A"}]},
    )
    light = host.to_dict()
    assert "rule_infos" not in light and "threat_status" not in light

    detail = host.to_dict_with_details()
    assert detail["rule_infos"] == '[{"key": "business"}]'
    assert "threat_ip" in detail["threat_status"]
