"""统一资产归集：动态字段与匹配置信度单测（无 DB）。"""
from app.core.unified_asset.reconcile import _match_confidence, _refresh_dynamic
from app.core.unified_asset.sources import SourceRecord
from app.models.unified_asset import UnifiedAsset


def _rec(**kwargs) -> SourceRecord:
    base = dict(
        source_type="qingteng_host",
        source_id="s1",
        device_id=1,
        device_name="dev",
        source_key="k1",
        asset_kind="host",
        name="h1",
    )
    base.update(kwargs)
    return SourceRecord(**base)


def test_refresh_dynamic_unknown_to_online():
    asset = UnifiedAsset(status="unknown")
    _refresh_dynamic(asset, _rec(status="online", last_online_time="2026-01-01 00:00:00"))
    assert asset.status == "online"
    assert asset.last_online_time == "2026-01-01 00:00:00"


def test_refresh_dynamic_online_to_offline_when_newer():
    asset = UnifiedAsset(
        status="online",
        last_online_time="2026-01-01 00:00:00",
    )
    _refresh_dynamic(asset, _rec(status="offline", last_online_time="2026-01-02 00:00:00"))
    assert asset.status == "offline"


def test_refresh_dynamic_ignores_unknown_override():
    asset = UnifiedAsset(status="online")
    _refresh_dynamic(asset, _rec(status="unknown"))
    assert asset.status == "online"


def test_match_confidence_levels():
    assert _match_confidence("mac", False) == "high"
    assert _match_confidence("ip", False) == "medium"
    assert _match_confidence("name", False) == "low"
    assert _match_confidence("mac", True) == "medium"
    assert _match_confidence("ip", True) == "low"


def test_refresh_dynamic_newer_online_wins():
    asset = UnifiedAsset(
        status="online",
        last_online_time="2026-01-05 00:00:00",
    )
    _refresh_dynamic(
        asset,
        _rec(status="offline", last_online_time="2026-01-04 00:00:00"),
    )
    assert asset.status == "online"


def test_pick_primary_ip_prefers_unicast():
    from app.core.unified_asset.reconcile import _pick_primary_ip

    assert _pick_primary_ip(["10.0.0.0/24", "10.0.0.5"]) == "10.0.0.5"
    assert _pick_primary_ip(["127.0.0.1", "192.168.1.1"]) == "192.168.1.1"


def test_candidates_name_skips_ambiguous_and_elastic_ip():
    from app.core.unified_asset.reconcile import _MatchIndex

    asset = UnifiedAsset(id=1, asset_kind="terminal", name="kylin-pc")
    index = _MatchIndex([asset])
    rec = _rec(source_type="tianqing_endpoint", asset_kind="terminal", name="kylin-pc", ips=["10.0.0.2"])
    assert index.candidates_name(rec, {("tianqing_endpoint", "kylin-pc")}) == []
    eip = _rec(source_type="elastic_ip", asset_kind="elastic_ip", name="eip-a", ips=["1.2.3.4"])
    assert index.candidates_name(eip, set()) == []


def test_candidates_mac_skips_ambiguous_mac():
    from app.core.unified_asset.reconcile import _MatchIndex

    asset = UnifiedAsset(id=1, asset_kind="host", mac="00:50:56:36:35:BB")
    index = _MatchIndex([asset])
    mac = "00:50:56:36:35:BB"
    rec = _rec(mac=mac, ips=["10.0.0.1"])
    assert index.candidates_mac(rec, {("qingteng_host", mac)}) == []
    assert index.candidates_mac(rec, set()) == [asset]