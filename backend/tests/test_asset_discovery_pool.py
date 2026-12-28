"""认领池读清洗结果的测试。

覆盖：只收有 IP+MAC 的主机、终端、测绘 IP 行；缺 MAC 的、测绘端口行、组件、明细不进认领池；
一行一个来源不按 IP 合并；综合运管不在来源列表里；分页；发现键回到清洗表。
"""
import re
import sys
from pathlib import Path

import pytest
from sqlalchemy import JSON, Integer, create_engine, event, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api.v1 import asset_v7
from app.database import Base
from app.models.asset_v7 import AssetDiscoveryMark, AssetLifecycleOrder, AssetSourceSyncState
from app.models.department_asset import DepartmentAsset
from app.models.org_node import OrgNode
from app.models.std_asset import StdAssetComponent, StdAssetHost, StdAssetItem, StdAssetSurface
from app.models.user import User

_TABLES = [
    StdAssetHost.__table__, StdAssetSurface.__table__, StdAssetComponent.__table__, StdAssetItem.__table__,
    DepartmentAsset.__table__, AssetDiscoveryMark.__table__, OrgNode.__table__, AssetLifecycleOrder.__table__,
    AssetSourceSyncState.__table__,
]


def _admin():
    return User(username="admin", password_hash="x", role="admin", is_active=True, data_scope_all=True)


# clean_mac 归一后的正常地址：大写冒号格式
NORMAL_MAC = re.compile(r"^[0-9A-F]{2}(:[0-9A-F]{2}){5}$")


def _pool_page(session, *, page=1, page_size=20):
    """按接口默认参数调用认领池列表。"""
    return asset_v7.list_discovery_pool(
        keyword="", source=None, claim_status="unclaimed", risk=None, asset_type=None, online_status=None,
        page=page, page_size=page_size, db=session, current=_admin(),
    )


@pytest.fixture()
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)

    @event.listens_for(engine, "connect")
    def _register_pg_functions(dbapi_connection, _record):
        # 认领池用了 PostgreSQL 的 concat / split_part，SQLite 里补同名函数
        dbapi_connection.create_function("concat", -1, lambda *parts: "".join(str(p) for p in parts if p is not None))
        dbapi_connection.create_function(
            "split_part", 3,
            lambda value, delimiter, index: (
                str(value).split(delimiter)[int(index) - 1]
                if value is not None and 0 <= int(index) - 1 < len(str(value).split(delimiter))
                else ""
            ),
        )
    swapped = []
    for table in _TABLES:
        for column in table.columns:
            if isinstance(column.type, (ARRAY, JSONB)):
                swapped.append((column, column.type))
                column.type = JSON()
            elif column.primary_key and column.table.name.startswith("std_asset_"):
                swapped.append((column, column.type))
                column.type = Integer()
    Base.metadata.create_all(engine, tables=_TABLES)
    with engine.begin() as conn:
        for name in ("ux_asset_org_ip_mac", "ux_asset_org_ip_nomac"):
            conn.execute(text(f"DROP INDEX {name}"))
    session = sessionmaker(bind=engine, autoflush=False, autocommit=False)()
    yield session
    session.close()
    engine.dispose()
    for column, original_type in swapped:
        column.type = original_type


def _host(source, source_id, ip, mac, asset_type="server", ipv6=""):
    return StdAssetHost(source_code=source, source_id=source_id, device_id=1, host_key=source_id,
                        ip=ip, ipv6=ipv6, mac=mac, status="online", asset_type=asset_type, os_raw="CentOS 7")


def _surface(source_id, ip, kind, mac):
    return StdAssetSurface(source_code="FY", source_id=source_id, device_id=2, surface_kind=kind, ip=ip,
                           mac=mac or "", extra={"mac": mac} if mac else {}, state="online")


def _pool_rows(session, **params):
    """直接查询认领池视图，返回 (来源编码, 来源编号) 列表。"""
    pool = asset_v7._discovery_pool_subquery()
    stmt = asset_v7.select(pool.c.source_code, pool.c.source_id, pool.c.ip, pool.c.mac, pool.c.asset_type)
    return session.execute(stmt).all()

def test_pool_only_takes_hosts_and_terminals_with_ip_and_mac(db):
    db.add_all([
        _host("QT", "qt-1", "10.0.0.1", "AA:BB:CC:DD:EE:01"),
        _host("JT", "jt-1", "10.0.0.2", "aa:bb:cc:dd:ee:02"),
        _host("TQ", "tq-1", "10.0.0.3", "AA:BB:CC:DD:EE:03", asset_type="terminal"),
        # 缺 MAC 的主机、终端不进认领池
        _host("QT", "qt-nomac", "10.0.0.4", ""),
        _host("TQ", "tq-nomac", "10.0.0.5", "", asset_type="terminal"),
        # 缺 IP 的也不进
        _host("QT", "qt-noip", "", "AA:BB:CC:DD:EE:06"),
    ])
    db.commit()
    rows = sorted(_pool_rows(db))
    assert [(r[0], r[1]) for r in rows] == [("JT", "jt-1"), ("QT", "qt-1"), ("TQ", "tq-1")]
    assert rows[0][3] == "aa:bb:cc:dd:ee:02" and rows[0][4] == "server"
    assert rows[2][4] == "terminal"


def test_pool_takes_surface_ip_rows_with_mac_only(db):
    db.add_all([
        _surface("fy-ip-1", "10.0.1.1", "ip", "C8:5B:76:CE:FD:5F"),
        # 测绘 IP 行缺 MAC、测绘端口行都不进认领池
        _surface("fy-ip-nomac", "10.0.1.2", "ip", ""),
        _surface("fy-port", "10.0.1.3", "service", "AA:BB:CC:DD:EE:09"),
    ])
    db.commit()
    rows = _pool_rows(db)
    assert [(r[0], r[1], r[2], r[3], r[4]) for r in rows] == [("FY", "fy-ip-1", "10.0.1.1", "C8:5B:76:CE:FD:5F", "ip")]


def test_pool_treats_zero_broadcast_multicast_and_malformed_mac_as_no_mac(db):
    """全零、广播、组播、写不成单个地址的 MAC 按没有 MAC 处理，不进认领池；空 MAC 仍然不进；正常 IP+MAC 仍然进。"""
    db.add_all([
        # 天擎上报的全零 MAC：按没有 MAC 处理
        _host("TQ", "tq-zero-dash", "10.0.3.1", "00-00-00-00-00-00", asset_type="terminal"),
        _host("TQ", "tq-zero-colon", "10.0.3.2", "00:00:00:00:00:00", asset_type="terminal"),
        _host("QT", "qt-broadcast", "10.0.3.3", "FF-FF-FF-FF-FF-FF"),
        _host("JT", "jt-multicast", "10.0.3.4", "01:00:5E:00:00:01"),
        _host("TQ", "tq-spliced", "10.0.3.5", "62:85:20:52:41:53,62:85:20:52:41:53", asset_type="terminal"),
        _host("QT", "qt-bad", "10.0.3.6", "not-a-mac"),
        # 空 MAC 仍然不进
        _host("TQ", "tq-empty", "10.0.3.7", "", asset_type="terminal"),
        # 正常的仍然进
        _host("TQ", "tq-ok", "10.0.3.8", "14-DE-39-D8-41-E5", asset_type="terminal"),
        _host("QT", "qt-ok", "10.0.3.9", "fa:16:3e:3b:ba:ac"),
        _surface("fy-ok", "10.0.3.10", "ip", "28:6e:d4:88:c6:ad"),
        _surface("fy-spliced", "10.0.3.11", "ip", "62:85:20:52:41:53,62:85:20:52:41:53"),
    ])
    db.commit()
    keys = sorted(f"{r[0]}:{r[1]}" for r in _pool_rows(db))
    assert keys == ["FY:fy-ok", "QT:qt-ok", "TQ:tq-ok"]
    assert sorted(item["discovery_key"] for item in _pool_page(db)["items"]) == keys


def test_pool_excludes_surface_rows_whose_ip_is_not_a_single_address(db):
    db.add_all([
        _surface("fy-wildcard", "10.210.191.*", "ip", "28:6e:d4:88:c6:9a"),
        _surface("fy-list", "10.0.4.1,10.0.4.2", "ip", "28:6e:d4:88:c6:9b"),
        _surface("fy-ok", "10.0.4.3", "ip", "28:6e:d4:88:c6:9c"),
    ])
    db.commit()
    assert [f"{r[0]}:{r[1]}" for r in _pool_rows(db)] == ["FY:fy-ok"]


def test_pool_mac_rule_agrees_with_ledger_mac_rule(db):
    """认领池判断「有真实 MAC」的 SQL 规则，与台账补 MAC 用的 clean_mac 在同一批取值上结论一致。"""
    from app.core.asset_cleaners import clean_mac

    samples = [        "AA:BB:CC:DD:EE:01", "aa-bb-cc-dd-ee-02", "14-DE-39-D8-41-E5", "AABBCCDDEE03",
        "00-00-00-00-00-00", "00:00:00:00:00:00", "FF-FF-FF-FF-FF-FF", "01:00:5E:00:00:01",
        "33:33:00:00:00:01", "", "not-a-mac", "62:85:20:52:41:53,62:85:20:52:41:53",
    ]
    db.add_all([_host("QT", f"qt-{index}", f"10.0.5.{index}", sample) for index, sample in enumerate(samples)])
    db.commit()
    kept = [row.ip for row in _pool_rows(db) if row[0] == "QT"]
    assert kept == [f"10.0.5.{index}" for index, sample in enumerate(samples) if NORMAL_MAC.fullmatch(clean_mac(sample))]


def test_pool_is_one_row_per_source_without_merging_ip(db):
    db.add_all([
        _host("QT", "qt-a", "10.0.0.7", "AA:BB:CC:DD:EE:01"),
        _host("JT", "jt-a", "10.0.0.7", "AA:BB:CC:DD:EE:01"),
        _host("QT", "qt-b", "10.0.0.7", "AA:BB:CC:DD:EE:02"),
    ])
    db.commit()
    rows = [f"{r[0]}:{r[1]}" for r in _pool_rows(db)]
    assert sorted(rows) == ["JT:jt-a", "QT:qt-a", "QT:qt-b"]


def test_pool_excludes_components_and_items(db):
    db.add(StdAssetComponent(source_code="JT", source_id="pkg-1", device_id=1, host_key="h",
                             component_kind="database", name="mysql", name_norm="mysql", host_ip="10.0.0.8"))
    db.add(StdAssetItem(source_code="JT", source_id="acc-1", device_id=1, host_key="h",
                        item_kind="account", name="root", name_norm="root", host_ip="10.0.0.8"))
    db.commit()
    assert _pool_rows(db) == []


def test_pool_rows_trace_back_to_cleaned_table(db):
    """发现键 = 来源编码:来源编号，用它能回到清洗表的那条记录。"""
    db.add(_host("TQ", "tq-trace", "10.0.0.9", "AA:BB:CC:DD:EE:09", asset_type="terminal"))
    db.add(_surface("fy-trace", "10.0.1.9", "ip", "AA:BB:CC:DD:EE:10"))
    db.commit()
    for code, source_id in (("TQ", "tq-trace"), ("FY", "fy-trace")):
        key = f"{code}:{source_id}"
        prefix, sid = key.split(":", 1)
        if prefix == "FY":
            row = db.query(StdAssetSurface).filter_by(source_code=prefix, source_id=sid).one()
            assert row.mac == "AA:BB:CC:DD:EE:10"
        else:
            row = db.query(StdAssetHost).filter_by(source_code=prefix, source_id=sid).one()
            assert row.ip == "10.0.0.9" and row.mac == "AA:BB:CC:DD:EE:09"


def test_sources_endpoint_lists_only_pool_sources(db):
    db.add_all([_host("QT", "qt-1", "10.0.0.1", "AA:BB:CC:DD:EE:01"),
                _surface("fy-1", "10.0.1.1", "ip", "AA:BB:CC:DD:EE:02")])
    db.commit()
    result = asset_v7.list_discovery_sources(db=db)
    codes = sorted(item["source_code"] for item in result["items"])
    assert codes == ["FY", "QT"]
    assert "GC" not in codes
    assert {item["source_code"]: item["record_count"] for item in result["items"]} == {"QT": 1, "FY": 1}


def test_pool_endpoint_paginates(db):
    for index in range(25):
        db.add(_host("QT", f"qt-{index:02d}", f"10.0.2.{index}", f"AA:BB:CC:DD:EE:{index:02X}"))
    db.commit()
    page1 = _pool_page(db, page=1, page_size=10)
    page3 = _pool_page(db, page=3, page_size=10)
    assert page1["total"] == 25 and len(page1["items"]) == 10 and len(page3["items"]) == 5
    assert all(item["discovery_key"].startswith("QT:qt-") and item["mac"] for item in page1["items"])


def test_pool_endpoint_hides_rows_without_mac(db):
    db.add_all([
        _host("QT", "qt-1", "10.0.0.1", "aa:bb:cc:dd:ee:01"),
        _host("QT", "qt-nomac", "10.0.0.2", ""),
        _surface("fy-nomac", "10.0.1.1", "ip", ""),
        _surface("fy-1", "10.0.1.2", "ip", "c8:5b:76:ce:fd:5f"),
    ])
    db.commit()
    result = _pool_page(db)
    assert sorted(item["discovery_key"] for item in result["items"]) == ["FY:fy-1", "QT:qt-1"]
    assert next(i["mac"] for i in result["items"] if i["source_code"] == "FY") == "C8:5B:76:CE:FD:5F"
    # 清洗表里是小写写法，接口统一成大写冒号格式返回
    assert next(i["mac"] for i in result["items"] if i["source_code"] == "QT") == "AA:BB:CC:DD:EE:01"
    assert {i["source_code"]: i["source_table"] for i in result["items"]} == {
        "QT": "std_asset_host", "FY": "std_asset_surface",
    }


def test_pool_returns_ipv6_without_using_it_for_entry(db):
    db.add_all([
        _host("QT", "qt-1", "10.0.0.1", "aa:bb:cc:dd:ee:01", ipv6="fe80::1"),
        # 只有 IPv6、没有 MAC 的主机仍不进认领池
        _host("QT", "qt-nomac", "10.0.0.2", "", ipv6="fe80::2"),
        _surface("fy-1", "10.0.1.2", "ip", "c8:5b:76:ce:fd:5f"),
    ])
    db.commit()
    result = _pool_page(db)
    assert sorted(item["discovery_key"] for item in result["items"]) == ["FY:fy-1", "QT:qt-1"]
    assert next(i["ipv6"] for i in result["items"] if i["source_code"] == "QT") == "fe80::1"
    assert next(i["ipv6"] for i in result["items"] if i["source_code"] == "FY") == ""
