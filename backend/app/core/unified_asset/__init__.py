"""统一资产核心包。

层次约定（自底向上）：
- ``constants``：领域常量
- ``sources``：各发现来源 → ``SourceRecord``
- ``reconcile``：归集写库
- ``read``：查询（概览/列表/详情/运行历史）
- ``dispatch``：同步成功后派发 Celery
- ``trigger``：手动触发归集（dry_run / 同步 / 异步）

API 层（``app.api.v1.unified_*``）只做路由与权限；业务逻辑落在此包。
"""
from app.core.unified_asset.constants import (
    SOURCE_ITER_ORDER,
    SOURCE_TYPE_JIAOTU_HOST,
    SOURCE_TYPE_QINGTENG_HOST,
    SOURCE_TYPE_TIANQING_ENDPOINT,
    UNIFIED_ASSET_KIND_LABELS,
    UNIFIED_ASSET_KINDS,
    UNIFIED_LINK_SOURCE_TYPES,
)
from app.core.unified_asset.reconcile import reconcile_unified_assets
from app.core.unified_asset.read import (
    get_unified_asset_detail,
    links_for_assets,
    list_reconcile_runs,
    list_unified_assets,
    unified_overview,
)
from app.core.unified_asset.sources import (
    SourceRecord,
    iter_source_records,
    normalize_hostname,
    normalize_ip,
    normalize_mac,
    record_is_processable,
)

__all__ = [
    "SOURCE_ITER_ORDER",
    "SOURCE_TYPE_JIAOTU_HOST",
    "SOURCE_TYPE_QINGTENG_HOST",
    "SOURCE_TYPE_TIANQING_ENDPOINT",
    "UNIFIED_ASSET_KIND_LABELS",
    "UNIFIED_ASSET_KINDS",
    "UNIFIED_LINK_SOURCE_TYPES",
    "SourceRecord",
    "get_unified_asset_detail",
    "iter_source_records",
    "links_for_assets",
    "list_reconcile_runs",
    "list_unified_assets",
    "normalize_hostname",
    "normalize_ip",
    "normalize_mac",
    "reconcile_unified_assets",
    "record_is_processable",
    "unified_overview",
]