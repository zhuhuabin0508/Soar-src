"""兼容导入：实现已迁至 ``app.core.unified_asset.sources``。"""
from app.core.unified_asset.constants import SOURCE_ITER_ORDER
from app.core.unified_asset.sources import (
    SourceRecord,
    extract_ips_from_raw,
    extract_mac_from_raw,
    is_usable_host_ip,
    iter_source_records,
    normalize_cidr,
    normalize_hostname,
    normalize_ip,
    normalize_mac,
    record_is_processable,
)

__all__ = [
    "SOURCE_ITER_ORDER",
    "SourceRecord",
    "extract_ips_from_raw",
    "extract_mac_from_raw",
    "is_usable_host_ip",
    "iter_source_records",
    "normalize_cidr",
    "normalize_hostname",
    "normalize_ip",
    "normalize_mac",
    "record_is_processable",
]