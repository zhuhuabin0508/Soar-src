"""清洗规则库与来源映射的单元测试（纯函数，不依赖数据库）。

覆盖：
- 与 asset_center 既有实现的行为一致性（迁移不改变结果）
- 标准口径的 os_family / os_version / memory_gb / hostname_placeholder
- 三个已有来源的字段映射
- 新来源注册后即可映射（扩展性验收）
"""
import pytest

from app.api.v1.asset_center import _normalize_ip, _normalize_mac, _normalize_os
from app.core.asset_cleaners import (
    apply_rule,
    apply_rules,
    clean_ip,
    clean_ipv6,
    clean_mac,
    hostname_placeholder,
    list_rules,
    memory_gb,
    os_family,
    os_legacy,
    os_version,
    register_enum,
    register_rule,
)
from app.core.asset_sources import (
    SOURCES,
    get_mapping,
    map_record,
    register_source,
)

IP_SAMPLES = [
    "10.223.132.214", "10.76.250.161,10.132.250.161", "10.0.0.0/24",
    " 10.1.1.1 ; 10.1.1.2 ", "10.226.59.*", "", "not-an-ip",
]
MAC_SAMPLES = [
    "fa:16:3e:41:34:51", "FA-16-3E-41-34-51", "14-DE-39-D8-41-E5",
    "00:00:00:00:00:00", "ff:ff:ff:ff:ff:ff", "bad-mac", "",
]
OS_SAMPLES = [
    "NeoKylin Linux Advanced Server release V7.0 (Chromium)",
    "CentOS Linux release 7.5.1804 (AltArch)",
    "Kylin Linux Advanced Server release V10 (Tercel)",
    "Huawei Cloud EulerOS release 2.0 (West Lake)",
    "银河麒麟桌面操作系统v10 (sp1)",
    "Windows 10 Professional",
    "unknown", "",
]


@pytest.mark.parametrize("raw", IP_SAMPLES)
def test_clean_ip_matches_legacy(raw):
    assert clean_ip(raw) == _normalize_ip(raw)


@pytest.mark.parametrize("raw", MAC_SAMPLES)
def test_clean_mac_matches_legacy(raw):
    assert clean_mac(raw) == _normalize_mac(raw)


def test_clean_ipv6_keeps_real_addresses_and_drops_invalid():
    assert clean_ipv6("fe80::4d08:fcc7:6d9:8e47/64") == "fe80::4d08:fcc7:6d9:8e47"
    assert clean_ipv6("fe80::1,fe80::2,fe80::1") == "fe80::1,fe80::2"
    assert clean_ipv6("::1") == "::1"
    assert clean_ipv6("10.0.0.1") == ""
    assert clean_ipv6("not-an-ip") == ""
    assert clean_ipv6("") == ""


@pytest.mark.parametrize("raw", OS_SAMPLES)
def test_os_legacy_matches_legacy(raw):
    assert os_legacy(raw) == _normalize_os(raw)


@pytest.mark.parametrize("raw,expected", [
    ("NeoKylin Linux Advanced Server release V7.0 (Chromium)", "银河麒麟"),
    ("Kylin Linux Advanced Server release V10 (Tercel)", "银河麒麟"),
    ("银河麒麟桌面操作系统v10 (sp1)", "银河麒麟"),
    ("CentOS Linux release 7.5.1804 (AltArch)", "CentOS"),
    ("openEuler release 22.03 LTS", "openEuler"),
    ("Ubuntu 22.04.5 LTS (Jammy Jellyfish)", "Ubuntu"),
    ("Windows 10 Professional", "Windows"),
    ("", "未采集"),
])
def test_os_family(raw, expected):
    assert os_family(raw) == expected


@pytest.mark.parametrize("raw,expected", [
    ("Kylin Linux Advanced Server release V10 (Tercel)", "10"),
    ("NeoKylin Linux Advanced Server release V7.0 (Chromium)", "7.0"),
    ("CentOS Linux release 7.5.1804 (AltArch)", "7.5.1804"),
    ("", ""),
])
def test_os_version(raw, expected):
    assert os_version(raw) == expected


@pytest.mark.parametrize("raw,expected", [
    (65372, "63.8"), (261469, "255.3"), ("98110", "95.8"), (0, ""), ("", ""), (None, ""),
])
def test_memory_gb(raw, expected):
    assert memory_gb(raw) == expected


def test_hostname_placeholder():
    assert hostname_placeholder("localhost.localdomain", "10.0.0.1") == "10.0.0.1"
    assert hostname_placeholder("#localhost.localdomain", "10.0.0.2") == "10.0.0.2"
    assert hostname_placeholder("", "10.0.0.3") == "10.0.0.3"
    assert hostname_placeholder("sztg-udap179", "10.0.0.4") == "sztg-udap179"


def test_apply_rule_enum():
    assert apply_rule("0", "qt_status") == "在线"
    assert apply_rule("1", "qt_status") == "离线"
    assert apply_rule("true", "bool_status") == "在线"
    assert apply_rule("f", "bool_status") == "离线"
    assert apply_rule("x", "enum:ONLINE") == "x"


def test_apply_rules_chain():
    assert apply_rules("localhost.localdomain", ["hostname_placeholder"], {"ip": "10.0.0.9"}) == "10.0.0.9"


def test_list_rules_contains_builtin():
    names = list_rules()
    for rule in ("ip_norm", "mac_norm", "os_family", "os_version", "memory_gb", "qt_status", "bool_status"):
        assert rule in names


# ============================================================================
# 三个已有来源的映射
# ============================================================================

def test_map_qingteng_host():
    row = {
        "agentId": "68ad4dbcce8b17fb",
        "hostname": "localhost.localdomain",
        "displayIp": "10.223.132.214",
        "internalIp": "10.223.132.214",
        "platform": "NeoKylin Linux Advanced Server release V7.0 (Chromium)",
        "agentStatus": "0",
        "bizGroup": "信息安全管理中心",
        "memorySize": 65372,
        "cpu": 24,
        "cpuBrand": "QEMU 1.0",
        "serialNumber": "",
    }
    out = map_record("QT", "host", row)
    assert out["source"] == "QT"
    assert out["source_id"] == "68ad4dbcce8b17fb"
    assert out["asset_name"] == "10.223.132.214"
    assert out["ip"] == "10.223.132.214"
    assert out["os_family"] == "银河麒麟"
    assert out["os_version"] == "7.0"
    assert out["status"] == "在线"
    assert out["memory_gb"] == "63.8"
    assert out["cpu_core"] == 24
    assert out["asset_type"] == "服务器"
    assert "raw_serialNumber" in out["extra"]


def test_map_jiaotu_host():
    row = {
        "uuid": "9ee7a1d261faee930b661249002c2a87",
        "machineName": "host-10-76-250-161",
        "intranetIp": "10.76.250.161",
        "extranetIp": "10.132.250.161",
        "mac": "fa:16:3e:41:34:51",
        "osName": "Kylin Linux Advanced Server V10 (Tercel)",
        "onlineStatus": True,
        "softwareVersion": "linux_8.0.8.1612",
    }
    out = map_record("JT", "host", row)
    assert out["asset_name"] == "host-10-76-250-161"
    assert out["ip"] == "10.76.250.161"
    assert out["ip_external"] == "10.132.250.161"
    assert out["mac"] == "FA:16:3E:41:34:51"
    assert out["os_family"] == "银河麒麟"
    assert out["status"] == "在线"
    assert out["asset_type"] == "服务器"


def test_map_tianqing_terminal():
    row = {
        "client_id": "0000203-6cb488878132ed20c822bd56a9ea8d83",
        "computer_name": "szbby2-W515-PGUV-WBY0",
        "ip": "192.168.3.221",
        "mac": "14-DE-39-D8-41-E5",
        "os_name": "银河麒麟桌面操作系统 v10 (sp1)",
        "os_version": "V10SP1",
        "group_name": "市委党史文献研究室",
        "login_account": "szbby2",
        "online_status": False,
    }
    out = map_record("TQ", "terminal", row)
    assert out["asset_name"] == "szbby2-W515-PGUV-WBY0"
    assert out["mac"] == "14:DE:39:D8:41:E5"
    assert out["os_family"] == "银河麒麟"
    assert out["biz_group"] == "市委党史文献研究室"
    assert out["owner"] == "szbby2"
    assert out["status"] == "离线"
    assert out["asset_type"] == "终端"


# ============================================================================
# 扩展性验收：注册一个新来源即可映射，不改任何已有代码
# ============================================================================

def test_new_source_can_be_registered():
    assert "NS" not in SOURCES
    register_source(
        "NS",
        "新来源示例",
        {
            "host": {
                "key": "device_id",
                "fields": {
                    "source_id": {"from": "device_id"},
                    "asset_name": {"from": "name", "fallback": "ip"},
                    "ip": {"from": "ip", "clean": ["ip_norm"]},
                    "os_family": {"from": "os", "clean": ["os_family"]},
                    "status": {"from": "online", "clean": ["bool_status"]},
                    "asset_type": {"const": "服务器"},
                },
            }
        },
    )
    out = map_record("NS", "host", {
        "device_id": "d-1", "name": "", "ip": "10.9.9.9",
        "os": "openEuler release 22.03 LTS", "online": True,
    })
    assert out["asset_name"] == "10.9.9.9"
    assert out["os_family"] == "openEuler"
    assert out["status"] == "在线"
    assert get_mapping("NS", "host")["key"] == "device_id"
    SOURCES.pop("NS", None)


def test_unknown_source_raises():
    with pytest.raises(KeyError):
        map_record("XX", "host", {})


def test_register_custom_rule_and_enum():
    register_rule("upper_name", lambda v: str(v or "").upper())
    register_enum("CUSTOM", {"/": "未知"})
    assert apply_rule("abc", "upper_name") == "ABC"
    assert apply_rule("/", "enum:CUSTOM") == "未知"
