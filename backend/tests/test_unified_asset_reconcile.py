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