"""事件身份与去重指纹。

A2 最小实现：
- 优先使用 XDR 原始告警 ID 作为事件身份；
- 使用内容指纹识别“重复投递”（不同 uuid、同内容）；
- 同一 XDR 告警 ID 但内容变化时，由入库层走版本更新，不新增重复行。
"""
import hashlib
import json
from datetime import datetime, timedelta
from typing import Any

from app.core.timezone import beijing_now

# 指纹参与字段（顺序固定，便于稳定复现）
_FINGERPRINT_FIELDS = (
    "alert_rule_id",
    "alert_name",
    "device_type",
    "host_ip",
    "src_ip",
    "dst_ip",
    "user_name",
    "account_name",
    "threat_type",
)
_XDR_ID_KEYS = ("xdr_alert_id", "alert_uuid", "alert_id", "uuid")


def _as_dict(value: Any) -> dict:
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, dict) else {}
        except (ValueError, TypeError):
            return {}
    return {}


def extract_xdr_alert_id(fields: dict) -> str:
    """提取 XDR 原始告警 ID：显式 XDR 字段 → extensions → uuid 兜底。"""
    for key in ("xdr_alert_id", "alert_uuid"):
        val = fields.get(key)
        if val is not None and str(val).strip():
            return str(val).strip()
    ext = _as_dict(fields.get("extensions"))
    for key in _XDR_ID_KEYS:
        val = ext.get(key)
        if val is not None and str(val).strip():
            return str(val).strip()
    uuid_val = fields.get("uuid")
    return str(uuid_val).strip() if uuid_val is not None and str(uuid_val).strip() else ""


def _as_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return datetime.fromisoformat(value.strip().replace("Z", "+00:00")).replace(tzinfo=None)
        except ValueError:
            return None
    return None


def event_time_bucket(fields: dict, minutes: int = 5) -> str:
    """事件时间桶（默认 5 分钟），用于内容指纹。"""
    minutes = max(1, int(minutes or 5))
    dt = (
        _as_datetime(fields.get("occur_timestamp"))
        or _as_datetime(fields.get("upload_time"))
        or beijing_now()
    )
    bucket = dt.replace(second=0, microsecond=0)
    bucket = bucket - timedelta(minutes=bucket.minute % minutes)
    return bucket.isoformat(sep=" ")


def compute_dedup_fingerprint(fields: dict, minutes: int = 5) -> str:
    """计算内容指纹：同内容不同 uuid 视为重复投递。"""
    payload = {key: str(fields.get(key) or "") for key in _FINGERPRINT_FIELDS}
    payload["event_time_bucket"] = event_time_bucket(fields, minutes)
    # XDR 原始 ID 不参与内容指纹：同一 ID 内容变化应更新，而不是被判重复
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def prepare_event_fields(fields: dict, minutes: int = 5) -> dict:
    """补齐事件身份字段（返回新 dict，不修改调用方）。"""
    out = dict(fields or {})
    xdr_id = extract_xdr_alert_id(out)
    if xdr_id:
        out["xdr_alert_id"] = xdr_id
    # 上报时间展示兜底：部分厂商只给 uploadTimestamp，未给 uploadTime
    if not out.get("upload_time"):
        upload_ts = _as_datetime(out.get("upload_timestamp"))
        if upload_ts is not None:
            out["upload_time"] = upload_ts
            if not out.get("upload_time_raw"):
                out["upload_time_raw"] = upload_ts.isoformat(sep=" ")
    out["dedup_fingerprint"] = compute_dedup_fingerprint(out, minutes)
    out.setdefault("event_version", 1)
    return out
