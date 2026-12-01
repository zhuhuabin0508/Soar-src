"""统一资产领域常量：类型、来源、归集遍历顺序。

模型、来源适配、API 与 Celery 均从此模块引用，避免散落魔法字符串。
"""

from __future__ import annotations

# 统一资产主表 asset_kind
UNIFIED_ASSET_KINDS = ("host", "terminal", "network", "elastic_ip")

UNIFIED_ASSET_KIND_LABELS: dict[str, str] = {
    "host": "主机",
    "terminal": "终端",
    "network": "网络资源",
    "elastic_ip": "弹性 IP",
}

# UnifiedAssetLink.source_type
UNIFIED_LINK_SOURCE_TYPES = (
    "cloud_host",
    "bare_metal",
    "e_government_network",
    "elastic_ip",
    "qingteng_host",
    "tianqing_endpoint",
    "jiaotu_host",
)

SOURCE_TYPE_CLOUD_HOST = "cloud_host"
SOURCE_TYPE_BARE_METAL = "bare_metal"
SOURCE_TYPE_E_GOV_NETWORK = "e_government_network"
SOURCE_TYPE_ELASTIC_IP = "elastic_ip"
SOURCE_TYPE_QINGTENG_HOST = "qingteng_host"
SOURCE_TYPE_TIANQING_ENDPOINT = "tianqing_endpoint"
SOURCE_TYPE_JIAOTU_HOST = "jiaotu_host"

# 归集遍历顺序（主机类优先，网络/EIP 最后）
SOURCE_ITER_ORDER: tuple[str, ...] = (
    SOURCE_TYPE_CLOUD_HOST,
    SOURCE_TYPE_BARE_METAL,
    SOURCE_TYPE_QINGTENG_HOST,
    SOURCE_TYPE_JIAOTU_HOST,
    SOURCE_TYPE_TIANQING_ENDPOINT,
    SOURCE_TYPE_E_GOV_NETWORK,
    SOURCE_TYPE_ELASTIC_IP,
)

HOST_LIKE_SOURCE_TYPES = frozenset({
    SOURCE_TYPE_CLOUD_HOST,
    SOURCE_TYPE_BARE_METAL,
    SOURCE_TYPE_QINGTENG_HOST,
    SOURCE_TYPE_JIAOTU_HOST,
    SOURCE_TYPE_TIANQING_ENDPOINT,
})

# 归集互斥：running 状态超过该时长视为僵死，可再次触发
RECONCILE_RUNNING_MUTEX_HOURS = 2

# 归集 Celery 超时（秒）
RECONCILE_TASK_SOFT_TIME_LIMIT = 1800
RECONCILE_TASK_TIME_LIMIT = 2100