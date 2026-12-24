"""四张公共表清洗映射（纯函数，不依赖数据库）。"""
from types import SimpleNamespace

from app.core.asset_std_clean import (
    JT_COMPONENT_MODULES,
    JT_ITEM_MODULES,
    map_foeye_host,
    map_foeye_service,
    map_jiaotu_component,
    map_jiaotu_host,
    map_jiaotu_item,
    map_qingteng_component,
    map_qingteng_host,
    map_qingteng_item,
    map_tianqing_component,
    map_tianqing_host,
    std_os_family,
    std_os_version,
    version_norm,
)


def test_os_family_and_version_follow_spec_examples():
    assert std_os_family("NeoKylin Linux Advanced Server release V7.0 (Chromium)") == "银河麒麟"
    assert std_os_version("NeoKylin Linux Advanced Server release V7.0 (Chromium)") == "7.0"
    assert std_os_family("CentOS Linux release 7.5.1804 (Core)") == "CentOS"
    assert std_os_version("CentOS Linux release 7.5.1804 (Core)") == "7.5"
    assert std_os_family("") == "未知"
    assert std_os_version("银河麒麟桌面操作系统 v10 (sp1)") == "10 SP1"
    assert version_norm("unknown") == ""


def test_os_family_unknown_for_unrecognized_and_placeholder():
    assert std_os_family("Oracle Linux Server release 7.4") == "未知"
    assert std_os_family("other") == "未知"
    assert std_os_family("TencentOS Server 3.1 (Final)") == "未知"
    assert std_os_family("Huawei Cloud EulerOS release 2.0 (West Lake)") == "openEuler"
    assert std_os_family("Microsoft Windows Server 2016 Standard (build 14393)") == "Windows"
    assert std_os_version("无法提取版本") == ""
    assert std_os_version("V10SP1") == "10 SP1"


def _qt_host(network_cards, display_ip="10.0.0.1", hostname="web-01"):
    return SimpleNamespace(
        source_id="1:abc",
        qingteng_device_id=1,
        qingteng_device_name="青藤",
        agent_id="abc",
        hostname=hostname,
        display_ip=display_ip,
        internal_ip=display_ip,
        external_ip="",
        network_cards=network_cards,
        platform="CentOS Linux release 7.5.1804 (Core)",
        biz_group="组A",
        charge_name="张三",
        agent_status=0,
        cpu_core=4,
        cpu_brand="Xeon",
        memory_size=1024,
        agent_version="1.0",
        manufacturer="Dell",
        product_name="R740",
        serial_number="SN1",
        os_type="linux",
        extra={},
        batch_id=9,
    )


QT_CARDS = [
    {"name": "lo", "mac": "00:00:00:00:00:00", "ipv4": "127.0.0.1"},
    {"name": "lo:0", "mac": "00:00:00:00:00:00", "ipv4": "10.0.0.1"},
    {"name": "tunl0", "mac": "00:00:00:00:00:00", "ipv4": "10.244.97.128"},
    {"name": "kube-ipvs0", "mac": "8a:6a:9c:cd:97:36", "ipv4": "100.88.51.57"},
    {"name": "eth1", "mac": "fa:16:3e:41:34:50", "ipv4": "10.0.0.99"},
    {"name": "eth0", "mac": "fa:16:3e:41:34:51", "ipv4": "10.0.0.1"},
]


def test_qingteng_host_keeps_mac_and_falls_back_localhost():
    mapped = map_qingteng_host(_qt_host(QT_CARDS, hostname="localhost.localdomain"))
    assert mapped["asset_name"] == "10.0.0.1"
    # 只取 ipv4 等于 display_ip 的网卡，跳过 lo / lo:0 / 全零 MAC / 虚拟网卡
    assert mapped["mac"] == "fa:16:3e:41:34:51"
    assert mapped["ipv6"] == ""
    assert mapped["owner"] == "张三"
    assert mapped["biz_group"] == "组A"
    assert mapped["status"] == "online"
    assert mapped["asset_type"] == "server"
    assert mapped["memory_mb"] == 1024
    assert mapped["extra"]["manufacturer"] == "Dell"


def test_qingteng_mac_follows_display_ip_not_card_order_or_internal_ip():
    # 审核对账用的真实样：display_ip 在 bond0，internal_ip 在排在前面的 eth0，
    # 必须取 display_ip 所在的 bond0，不能按网卡顺序取 eth0
    row = _qt_host([
        {"name": "eth0", "mac": "dc:ef:80:00:c3:4e", "ipv4": "10.0.0.1"},
        {"name": "bond0", "mac": "8c:2a:8e:26:a2:97", "ipv4": "10.223.132.156"},
    ], display_ip="10.223.132.156")
    row.internal_ip = "10.0.0.1"
    assert map_qingteng_host(row)["mac"] == "8c:2a:8e:26:a2:97"


def test_qingteng_mac_empty_when_display_ip_matches_no_card():
    # display_ip 对不上任何网卡：留空，不回退到其他网卡（含虚拟网卡），不用 internal_ip 匹配
    row = _qt_host(QT_CARDS, display_ip="10.9.9.9")
    row.internal_ip = "10.0.0.1"
    assert map_qingteng_host(row)["mac"] == ""
    # display_ip 所在网卡 MAC 全零：同样留空，不编造
    assert map_qingteng_host(_qt_host([{"name": "eth0", "mac": "00:00:00:00:00:00", "ipv4": "10.0.0.1"}]))["mac"] == ""
    # 没有网卡数据：留空
    assert map_qingteng_host(_qt_host([]))["mac"] == ""
    assert map_qingteng_host(_qt_host(None))["mac"] == ""


def test_qingteng_ipv6_follows_display_ip_card():
    row = _qt_host([
        {"name": "eth0", "mac": "dc:ef:80:00:c3:4e", "ipv4": "10.0.0.1", "ipv6": "fe80::aaaa/64"},
        {"name": "bond0", "mac": "8c:2a:8e:26:a2:97", "ipv4": "10.223.132.156", "ipv6": "fe80::bbbb/64"},
    ], display_ip="10.223.132.156")
    mapped = map_qingteng_host(row)
    assert mapped["ip"] == "10.223.132.156"
    assert mapped["mac"] == "8c:2a:8e:26:a2:97"
    assert mapped["ipv6"] == "fe80::bbbb"
    # display_ip 对不上网卡：IPv6 也留空，不拿其他网卡的地址
    assert map_qingteng_host(_qt_host([
        {"name": "eth0", "mac": "fa:16:3e:41:34:51", "ipv4": "10.0.0.1", "ipv6": "fe80::1/64"},
    ], display_ip="10.9.9.9"))["ipv6"] == ""


def test_jiaotu_memory_bytes_to_mb_and_empty_owner():
    row = SimpleNamespace(
        source_id="2:uuid",
        jiaotu_device_id=2,
        jiaotu_device_name="椒图",
        machine_uuid="uuid",
        machine_name="host-a",
        intranet_ip="10.0.0.2",
        extranet_ip="10.0.0.2",
        mac="fa:16:3e:41:34:52",
        os_name="Kylin Linux Advanced Server V10 (Tercel)",
        online_status=True,
        cpu="Kunpeng 920",
        memory_size=67108864,
        agent_version="linux_8",
        manufacturer="Huawei",
        serial="S2",
        os_type="Linux",
        adv_version="增强版",
        extra={},
        batch_id=None,
    )
    mapped = map_jiaotu_host(row)
    assert mapped["memory_mb"] == 65536
    assert mapped["owner"] == ""
    assert mapped["biz_group"] == ""
    assert mapped["os_family"] == "银河麒麟"
    assert mapped["ipv6"] == ""


def test_jiaotu_ipv6_comes_from_extra():
    row = SimpleNamespace(
        source_id="2:uuid",
        jiaotu_device_id=2,
        jiaotu_device_name="椒图",
        machine_uuid="uuid",
        machine_name="host-a",
        intranet_ip="10.0.0.2",
        extranet_ip="",
        mac="fa:16:3e:41:34:52",
        os_name="Kylin Linux Advanced Server V10 (Tercel)",
        online_status=True,
        cpu="Kunpeng 920",
        memory_size=67108864,
        agent_version="linux_8",
        manufacturer="Huawei",
        serial="S2",
        os_type="Linux",
        adv_version="增强版",
        extra={"ipv6": "fe80::b970:3872:65b6:5333,fe80::4d08:fcc7:6d9:8e47"},
        batch_id=None,
    )
    mapped = map_jiaotu_host(row)
    assert mapped["ip"] == "10.0.0.2"
    assert mapped["mac"] == "fa:16:3e:41:34:52"
    assert mapped["ipv6"] == "fe80::b970:3872:65b6:5333,fe80::4d08:fcc7:6d9:8e47"
    assert "ipv6" not in mapped["extra"]


def test_tianqing_login_account_stays_in_extra():
    row = SimpleNamespace(
        source_id="3:cid",
        tianqing_device_id=3,
        tianqing_device_name="天擎",
        client_id="cid",
        computer_name="pc-1",
        ip="192.168.1.8",
        report_ip="192.168.1.8",
        mac="14-DE-39-D8-41-E5",
        os_name="银河麒麟桌面操作系统 v10 (sp1)",
        os_version="V10SP1",
        os_type="Linux",
        login_account="zhangsan",
        group_name="运营中心",
        computer_working_group="工作组",
        online_status=False,
        main_program_version="10.8.0",
        extra={},
        batch_id=None,
    )
    mapped = map_tianqing_host(row)
    assert mapped["owner"] == ""
    assert mapped["biz_group"] == ""
    assert mapped["asset_type"] == "terminal"
    assert mapped["extra"]["login_account"] == "zhangsan"
    assert mapped["extra"]["group_name"] == "运营中心"
    assert mapped["extra"]["computer_working_group"] == "工作组"
    assert mapped["mac"] == "14-DE-39-D8-41-E5"
    assert mapped["ipv6"] == ""
    # 版本从 os_name 提取；os_name 为空时回退 os_version
    assert mapped["os_version"] == "10 SP1"


def test_tianqing_ipv6_comes_from_report_ipv6():
    row = SimpleNamespace(
        source_id="3:cid",
        tianqing_device_id=3,
        tianqing_device_name="天擎",
        client_id="cid",
        computer_name="pc-1",
        ip="192.168.1.8",
        report_ip="192.168.1.8",
        report_ipv6="fe80::1234",
        mac="14-DE-39-D8-41-E5",
        os_name="银河麒麟桌面操作系统 v10 (sp1)",
        os_version="V10SP1",
        os_type="Linux",
        login_account="zhangsan",
        group_name="运营中心",
        computer_working_group="工作组",
        online_status=False,
        main_program_version="10.8.0",
        extra={},
        batch_id=None,
    )
    mapped = map_tianqing_host(row)
    assert mapped["ip"] == "192.168.1.8"
    assert mapped["mac"] == "14-DE-39-D8-41-E5"
    assert mapped["ipv6"] == "fe80::1234"


def test_tianqing_os_version_falls_back_to_os_version_column():
    base = SimpleNamespace(
        source_id="3:cid", tianqing_device_id=3, tianqing_device_name="天擎", client_id="cid",
        computer_name="pc-1", ip="192.168.1.8", report_ip="", mac="", os_name="", os_version="V10SP1-2303",
        os_type="Linux", login_account="", group_name="", computer_working_group="", online_status=None,
        main_program_version="", extra={}, batch_id=None,
    )
    assert map_tianqing_host(base)["os_version"] == "10 SP1"
    assert map_tianqing_host(base)["os_family"] == "未知"
    assert map_tianqing_host(base)["status"] == "unknown"


def test_qingteng_account_status_not_copied_to_std_status():
    row = SimpleNamespace(
        source_id="1:acc",
        qingteng_device_id=1,
        qingteng_device_name="青藤",
        module="account",
        agent_id="abc",
        hostname="h1",
        display_ip="10.0.0.1",
        name="root",
        version="",
        port=None,
        path="/root",
        status="1",
        payload={"uid": 0},
        batch_id=None,
    )
    mapped = map_qingteng_item(row)
    assert mapped["item_kind"] == "account"
    assert mapped["status"] == ""
    assert mapped["payload"]["status_raw"] == "1"


def test_jiaotu_database_goes_to_component_and_account_status():
    db_row = SimpleNamespace(
        source_id="2:db",
        jiaotu_device_id=2,
        jiaotu_device_name="椒图",
        module="database",
        machine_uuid="uuid",
        machine_name="host-a",
        intranet_ip="10.0.0.2",
        name="MySQL",
        version="5.7",
        port=3306,
        path="0.0.0.0",
        publisher="",
        start_user="mysql",
        install_time="",
        os_type="Linux",
        payload={"bindIp": "0.0.0.0"},
        batch_id=None,
    )
    mapped = map_jiaotu_component(db_row)
    assert mapped["component_kind"] == "database"
    assert mapped["install_path"] == ""
    acc = SimpleNamespace(
        source_id="2:acc",
        jiaotu_device_id=2,
        jiaotu_device_name="椒图",
        module="account",
        machine_uuid="uuid",
        machine_name="host-a",
        intranet_ip="10.0.0.2",
        name="root",
        version="",
        port=None,
        protocol="",
        path="",
        publisher="",
        start_user="",
        status="",
        install_time="",
        payload={"isAdmin": 1},
        batch_id=None,
    )
    item = map_jiaotu_item(acc)
    assert item["status"] == "管理员"
    # 椒图组件不填 component_type，类型字段留在 extra
    assert mapped["component_type"] == ""
    assert mapped["extra"]["bindIp"] == "0.0.0.0"


def _jt_item(module, **overrides):
    row = SimpleNamespace(
        source_id=f"2:{module}", jiaotu_device_id=2, jiaotu_device_name="椒图", module=module,
        machine_uuid="uuid", machine_name="host-a", intranet_ip="10.0.0.2", name="x", version="",
        port=None, protocol="", path="", publisher="", start_user="", status="", install_time="",
        os_type="Linux", payload={}, batch_id=None,
    )
    for key, value in overrides.items():
        setattr(row, key, value)
    return row


def test_jiaotu_item_table_splits_into_component_and_item_routes():
    # 九个模块拆成两路：组件类进组件表，明细类进明细表，两路不重不漏
    assert set(JT_COMPONENT_MODULES) == {"install_package", "database", "web_server", "web_frame"}
    assert set(JT_ITEM_MODULES) == {"account", "process", "port", "network_connection", "start_service"}
    assert not set(JT_COMPONENT_MODULES) & set(JT_ITEM_MODULES)
    for module in JT_COMPONENT_MODULES:
        assert map_jiaotu_component(_jt_item(module))["component_kind"] in {
            "package", "database", "web_server", "web_framework"}
        assert map_jiaotu_item(_jt_item(module)) is None
    for module in JT_ITEM_MODULES:
        assert map_jiaotu_item(_jt_item(module))["item_kind"] == module
        assert map_jiaotu_component(_jt_item(module)) is None
    web_server = map_jiaotu_component(_jt_item(
        "web_server", status="nginx", payload={"webServerType": "nginx"}))
    assert web_server["component_kind"] == "web_server"
    assert web_server["component_type"] == ""
    assert web_server["extra"]["webServerType"] == "nginx"


def test_empty_name_or_empty_mapping_ip_rows_are_skipped():
    # 名称为空、无法识别模块、测绘 IP 为空：返回 None，由清洗流程计入 skipped
    assert map_jiaotu_component(_jt_item("database", name="")) is None
    assert map_jiaotu_item(_jt_item("account", name="")) is None
    assert map_jiaotu_item(_jt_item("port", name="", port=22))["name"] == "22"
    qt_item = SimpleNamespace(
        source_id="1:x", qingteng_device_id=1, qingteng_device_name="青藤", module="account",
        agent_id="abc", hostname="h1", display_ip="10.0.0.1", name="", version="", port=None, path="",
        status="", payload={}, batch_id=None,
    )
    assert map_qingteng_item(qt_item) is None
    qt_component = SimpleNamespace(
        source_id="1:c", qingteng_device_id=1, qingteng_device_name="青藤", source_type="pkg",
        agent_id="abc", hostname="h1", display_ip="10.0.0.1", name="", version="", component_type="",
        path="", port=None, publisher="", uname="", install_time="", os_type="", biz_group="组A",
        extra={}, batch_id=None,
    )
    assert map_qingteng_component(qt_component) is None
    tq_software = SimpleNamespace(
        source_id="3:s", tianqing_device_id=3, tianqing_device_name="天擎", client_id="cid",
        computer_name="pc", ip="192.168.1.8", soft_name="", version="", corp="", install_time="",
        soft_id="", install_source="", license="", newest_ver="", size="", is_update=None,
        group_name="", os_type="", extra={}, batch_id=None,
    )
    assert map_tianqing_component(tq_software) is None
    assert map_foeye_host(_foeye_host(ip="")) is None
    assert map_foeye_service(_foeye_service(ip=""), {}) is None


def _foeye_host(**overrides):
    row = SimpleNamespace(
        source_id="4:10.0.0.9", foeye3_device_id=4, foeye3_device_name="测绘", ip="10.0.0.9",
        state=1, name="节点", mac="fa:16:3e:50:00:01", city="", province="", company="单位",
        business_app="系统", username="陈工", computer_room="机房A", hostname="h", website_title="",
        port_size=2, add_way="主动扫描", asset_level="核心", is_honeypot=False, is_fraud=False,
        is_xc=None, extra={}, batch_id=None,
    )
    for key, value in overrides.items():
        setattr(row, key, value)
    return row


def _foeye_service(**overrides):
    row = SimpleNamespace(
        source_id="4:10.0.0.9:443:tcp", foeye3_device_id=4, foeye3_device_name="测绘", ip="10.0.0.9",
        port=443, protocol="TCP", domain="Gov.SZ.gov.cn", host="h", title="t", server="nginx",
        product={"name": "nginx"}, lastchecktime="2026-12-17 02:10:11", is_honeypot=False,
        is_fraud=False, is_xc=None, subdomain="", banner="", jump_link="", extra={}, batch_id=None,
    )
    for key, value in overrides.items():
        setattr(row, key, value)
    return row


def test_foeye_service_inherits_ip_state_and_normalizes():
    mapped = map_foeye_service(_foeye_service(), {(4, "10.0.0.9"): "offline"})
    assert mapped["surface_kind"] == "service"
    assert mapped["state"] == "offline"
    assert mapped["protocol"] == "tcp"
    assert mapped["domain"] == "gov.sz.gov.cn"
    assert mapped["last_seen_at"] == "2026-12-17 02:10:11"
    assert map_foeye_service(_foeye_service(), {})["state"] == "unknown"


def test_qingteng_component_follows_spec_example():
    row = SimpleNamespace(
        source_id="1:db", qingteng_device_id=1, qingteng_device_name="青藤", source_type="dbinfo",
        agent_id="a4a6b8074259377e", hostname="ubuntu", display_ip="192.168.199.200", name="mysql",
        version="5.7.19-0ubuntu0.16.04.1", component_type="tcp", path="/etc/mysql/my.cnf", port=3306,
        publisher="", uname="", install_time="", os_type="linux", biz_group="组A", extra={}, batch_id=None,
    )
    mapped = map_qingteng_component(row)
    assert mapped["component_kind"] == "database"
    assert mapped["component_type"] == "tcp"
    assert mapped["port"] == 3306
    assert mapped["install_path"] == "/etc/mysql/my.cnf"
    assert mapped["version_norm"] == "5.7.19-0ubuntu0.16.04.1"
    # 主机上下文字段已是独立列，不重复进 extra
    assert "biz_group" not in mapped["extra"]
    assert map_qingteng_component(
        SimpleNamespace(**{**vars(row), "source_type": "webframe", "component_type": "java"})
    )["component_kind"] == "web_framework"


def test_tianqing_software_maps_spec_example():
    row = SimpleNamespace(
        source_id="3:soft", tianqing_device_id=3, tianqing_device_name="天擎", client_id="cid",
        computer_name="pc-1", ip="192.168.3.221", soft_name="WPS Office", version="11.8.2.11718",
        corp="金山办公", install_time="1698796800", soft_id="100210001", install_source="手动安装",
        license="已授权", newest_ver="12.1.0.15374", size="512.3MB", is_update=True, group_name="",
        os_type="", extra={}, batch_id=None,
    )
    mapped = map_tianqing_component(row)
    assert mapped["component_kind"] == "software"
    assert mapped["vendor"] == "金山办公"
    # Unix 秒转北京时间
    assert mapped["installed_at"] == "2023-11-01 08:00:00"
    assert mapped["extra"]["newest_ver"] == "12.1.0.15374"


def test_qingteng_website_item_follows_spec_example():
    row = SimpleNamespace(
        source_id="1:site", qingteng_device_id=1, qingteng_device_name="青藤", module="website",
        agent_id="abc", hostname="h1", display_ip="192.168.202.147", name="http:80", version="",
        port=80, path="/var/www/html", status="httpd", payload={"proto": "http", "type": "httpd"},
        batch_id=None,
    )
    mapped = map_qingteng_item(row)
    assert mapped["item_kind"] == "web_site"
    assert mapped["protocol"] == "http"
    assert mapped["port"] == 80
    assert mapped["status"] == "httpd"


def test_foeye_mac_kept_in_extra():
    mapped = map_foeye_host(_foeye_host())
    assert mapped["surface_kind"] == "ip"
    assert mapped["mac"] == "fa:16:3e:50:00:01"
    assert mapped["extra"]["mac"] == "fa:16:3e:50:00:01"
    assert mapped["state"] == "online"
    assert mapped["ipv6"] == ""
    assert map_foeye_host(_foeye_host(mac=""))["mac"] == ""
    assert map_foeye_service(_foeye_service(), {})["ipv6"] == ""
    assert map_foeye_service(_foeye_service(), {})["mac"] == ""


def test_foeye_ipv6_kept_when_source_has_it():
    host = map_foeye_host(_foeye_host(extra={"ipv6": "fe80::abcd/64"}))
    assert host["ipv6"] == "fe80::abcd"
    assert "ipv6" not in host["extra"]
    service = map_foeye_service(_foeye_service(extra={"ipv6": "fe80::abcd"}), {})
    assert service["ipv6"] == "fe80::abcd"
