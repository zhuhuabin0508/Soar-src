"""内网资产测绘（Foeye3）资产同步：IP 资产 + 端口服务。

凭据复用设备管理（devices 表 auth_type=foeye3）：
- ``api_url``：测绘平台地址，如 ``https://10.132.0.4``；
- ``api_key``：平台「修改密码」页面获取的 Api-Token（加密存储），
  请求时放入请求头 ``Api-Token``。

同步口径：
- 批次 ``GovCloudImportBatch``：``intranet_mapping_host:<设备ID>`` 与
  ``intranet_mapping_service:<设备ID>``；
- IP 资产：``GET /v3/assets?number=&size=``（每页 500，按 total 翻页）；
- 端口服务：``GET /v3/asset_search?number=&size=``；
- full 全量：删除本次未出现的行；分页不完整时中止并保留旧数据；
- incremental：仅新增/内容变化的行，不删除。
"""
from __future__ import annotations

import logging
import time
from functools import lru_cache
from typing import Any

import httpx
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.asset_upsert import chunked_bulk_upsert
from app.core.security import decrypt_device_secret, validate_outbound_url
from app.core.timezone import beijing_now
from app.models.device import Device
from app.models.foeye3_host import (
    FOEYE3_HOST_UPDATE_COLS,
    STATE_LABELS,
    Foeye3HostAsset,
)
from app.models.foeye3_service import (
    FOEYE3_SERVICE_UPDATE_COLS,
    Foeye3ServiceAsset,
)
from app.models.govcloud_asset import GovCloudImportBatch

logger = logging.getLogger(__name__)

# 分页大小（接口实测 500 可用，约 2 秒/页）
PAGE_SIZE = 500
MAX_PAGES = 1000
# 入库分块
UPSERT_CHUNK = 1000

ASSET_PATH = "/v3/assets"
SERVICE_PATH = "/v3/asset_search"
SYSTEM_INFO_PATH = "/v3/systems/info"

# 已消费的字段（不进入 extra）
_CONSUMED_ASSET_KEYS = frozenset({
    "uid", "id", "ip", "state", "asset_level", "name", "mac", "city", "province",
    "company", "business_app", "username", "computer_room", "custom_fields",
    "port_size", "add_way", "icon_background", "rdp_image", "rule_infos",
    "threat_status", "hostname", "website_image", "website_title",
    "is_honeypot", "is_fraud", "is_xc",
})
_CONSUMED_SERVICE_KEYS = frozenset({
    "ip", "domain", "subdomain", "isdomain", "host", "jump_link", "title",
    "body", "header", "banner", "server", "lastchecktime", "port", "protocol",
    "cert", "product", "geoip", "asn", "is_honeypot", "is_fraud", "is_xc",
    "certs", "dom", "rule_tags",
})


def get_foeye3_devices(db: Session) -> list[Device]:
    """纳入资产发现的测绘设备：已启用且地址 / Api-Token 已配置。"""
    rows = (
        db.query(Device)
        .filter(Device.auth_type == "foeye3", Device.enabled.is_(True))
        .order_by(Device.id)
        .all()
    )
    return [
        d for d in rows
        if (d.api_url or "").strip() and (d.api_key or "").strip()
    ]


def _normalize_base_url(device: Device) -> str:
    base = (device.api_url or "").strip().rstrip("/")
    if not base:
        raise ValueError("设备未配置 api_url（测绘平台地址，如 https://10.132.0.4）")
    if not base.startswith(("http://", "https://")):
        base = f"https://{base}"
    return base


@lru_cache(maxsize=256)
def _decrypt_secret_cached(ciphertext: str) -> str:
    return decrypt_device_secret(ciphertext)


def _token(device: Device) -> str:
    token = _decrypt_secret_cached(device.api_key or "").strip()
    if not token:
        raise ValueError("设备未配置测绘平台 Api-Token")
    return token


def _http_client(timeout: float, verify: bool) -> httpx.Client:
    # 测绘请求默认直连（忽略 HTTP_PROXY）；无法直连时通过 FOEYE3_PROXY 显式走代理
    from app.config import settings

    proxy = (settings.FOEYE3_PROXY or "").strip() or None
    return httpx.Client(timeout=timeout, verify=verify, trust_env=False, proxy=proxy)


def _get(
    device: Device,
    path: str,
    params: dict | None = None,
    *,
    timeout: float = 30,
    verify: bool = False,
    client: httpx.Client | None = None,
) -> dict:
    """执行 Foeye3 GET 接口，校验业务 code 并返回 ``data``。"""
    url = f"{_normalize_base_url(device)}{path}"
    validate_outbound_url(url, field="测绘平台 api_url")
    headers = {"Api-Token": _token(device), "Accept": "application/json"}
    params = params or {}

    def _do_request(http_client: httpx.Client) -> httpx.Response:
        return http_client.get(url, params=params, headers=headers)

    # 平台偶发单页响应较慢：超时/传输错误重试 3 次，避免整批同步中断
    resp: httpx.Response | None = None
    last_exc: Exception | None = None
    for attempt in range(3):
        try:
            if client is not None:
                resp = _do_request(client)
            else:
                with _http_client(timeout, verify) as own_client:
                    resp = _do_request(own_client)
            break
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            last_exc = exc
            if attempt >= 2:
                raise
            time.sleep(1.5 * (attempt + 1))
    if resp is None:
        raise RuntimeError(f"测绘平台请求失败: {last_exc}")
    if resp.status_code >= 400:
        raise RuntimeError(
            f"测绘平台请求失败 HTTP {resp.status_code}: {resp.text[:300]}"
        )
    try:
        payload = resp.json() or {}
    except Exception:  # noqa: BLE001
        raise RuntimeError(f"测绘平台返回非 JSON: {resp.text[:200]}") from None
    code = str(payload.get("code") or "")
    if code != "200":
        msg = payload.get("message") or payload.get("msg") or str(payload)[:200]
        raise RuntimeError(f"测绘平台接口错误 code={code or '-'}: {msg}")
    data = payload.get("data")
    return data if isinstance(data, dict) else {}


def test_foeye3_connection(
    device: Device,
    *,
    timeout: float | None = None,
    verify: bool | None = None,
) -> dict:
    """连接测试：校验 Api-Token，并返回 IP 资产 / 端口服务总数。"""
    timeout = float(timeout or device.timeout or 30)
    verify = bool(device.verify_tls if verify is None else verify)
    started = time.perf_counter()
    with _http_client(timeout, verify) as client:
        info = _get(device, SYSTEM_INFO_PATH, timeout=timeout, verify=verify, client=client)
        asset_data = _get(
            device, ASSET_PATH, {"number": 1, "size": 1},
            timeout=timeout, verify=verify, client=client,
        )
        service_data = _get(
            device, SERVICE_PATH, {"number": 1, "size": 1},
            timeout=timeout, verify=verify, client=client,
        )
    elapsed = int((time.perf_counter() - started) * 1000)
    sample = (asset_data.get("data") or {}).get("info") or []
    return {
        "success": True,
        "latency_ms": elapsed,
        "company": str(info.get("company_info") or "")[:255],
        "asset_total": int(asset_data.get("total") or 0),
        "service_total": int(service_data.get("total") or 0),
        "sample_ip": str(sample[0].get("ip") or "") if sample else "",
    }


def fetch_page(
    device: Device,
    path: str,
    page: int,
    *,
    size: int = PAGE_SIZE,
    timeout: float = 30,
    verify: bool = False,
    client: httpx.Client | None = None,
) -> tuple[list[dict], int]:
    """拉取一页数据，返回 (rows, 接口报告总数)。

    IP 资产 rows 在 ``data.data.info``，端口服务在 ``data.data.list``。
    """
    data = _get(
        device, path, {"number": page, "size": size},
        timeout=timeout, verify=verify, client=client,
    )
    total = int(data.get("total") or 0)
    body = data.get("data") or {}
    rows = body.get("info") if isinstance(body, dict) and "info" in body else None
    if rows is None and isinstance(body, dict):
        rows = body.get("list")
    return (rows or []), total


def _to_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _to_bool(value: Any) -> bool | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    try:
        return bool(int(value))
    except (TypeError, ValueError):
        text = str(value).strip().lower()
        if text in ("true", "yes", "1"):
            return True
        if text in ("false", "no", "0", ""):
            return False
        return None


def _text(value: Any, limit: int = 255) -> str:
    # PostgreSQL 文本/JSONB 不接受 \x00，接口 Banner/证书等字段可能携带
    return str(value or "").replace("\x00", "").strip()[:limit]


def _sanitize_json(value: Any) -> Any:
    """递归清理 JSON 中的 NUL 字符，避免 PostgreSQL JSONB 写入失败。"""
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, list):
        return [_sanitize_json(item) for item in value]
    if isinstance(value, dict):
        return {
            str(key).replace("\x00", ""): _sanitize_json(val)
            for key, val in value.items()
        }
    return value


def _json_safe(value: Any, fallback):
    if value is None:
        return fallback
    if isinstance(value, (dict, list, str, int, float, bool)):
        return _sanitize_json(value)
    return str(value).replace("\x00", "")


def _host_values(device: Device, row: dict, batch_id: int, now) -> dict | None:
    """IP 资产 row → 入库 values；缺 IP 跳过。"""
    ip = _text(row.get("ip") or row.get("uid") or row.get("id"), 64)
    if not ip:
        return None
    state = _to_int(row.get("state"))
    extra = {k: v for k, v in row.items() if k not in _CONSUMED_ASSET_KEYS}
    return {
        "source_id": f"{device.id}:{ip}"[:160],
        "foeye3_device_id": device.id,
        "foeye3_device_name": (device.name or "")[:255],
        "batch_id": batch_id,
        "ip": ip,
        "state": state,
        "state_label": STATE_LABELS.get(state, "") if state is not None else "",
        "asset_level": _text(row.get("asset_level"), 128),
        "name": _text(row.get("name")),
        "mac": _text(row.get("mac"), 64),
        "city": _text(row.get("city"), 64),
        "province": _text(row.get("province"), 64),
        "company": _text(row.get("company")),
        "business_app": _text(row.get("business_app")),
        "username": _text(row.get("username"), 128),
        "computer_room": _text(row.get("computer_room")),
        "hostname": _text(row.get("hostname")),
        "website_title": _text(row.get("website_title"), 1024),
        "port_size": _to_int(row.get("port_size")),
        "add_way": _text(row.get("add_way"), 64),
        "is_honeypot": _to_bool(row.get("is_honeypot")),
        "is_fraud": _to_bool(row.get("is_fraud")),
        "is_xc": _to_int(row.get("is_xc")),
        "custom_fields": _json_safe(row.get("custom_fields"), {}),
        "rule_infos": _json_safe(row.get("rule_infos"), []),
        "threat_status": _json_safe(row.get("threat_status"), {}),
        "extra": _sanitize_json(extra),
        "created_at": now,
        "updated_at": now,
    }


def _service_values(device: Device, row: dict, batch_id: int, now) -> dict | None:
    """端口服务 row → 入库 values；缺 IP 跳过。"""
    ip = _text(row.get("ip"), 64)
    if not ip:
        return None
    port = _to_int(row.get("port"))
    protocol = _text(row.get("protocol"), 64)
    extra = {k: v for k, v in row.items() if k not in _CONSUMED_SERVICE_KEYS}
    # body/header 体积不可控：清理 NUL 并截断后保留在 extra，避免字段静默丢失
    for key in ("body", "header"):
        val = row.get(key)
        if val:
            extra[key] = _text(val, 4096)
    return {
        "source_id": f"{device.id}:{ip}:{port if port is not None else ''}:{protocol}"[:200],
        "foeye3_device_id": device.id,
        "foeye3_device_name": (device.name or "")[:255],
        "batch_id": batch_id,
        "ip": ip,
        "port": port,
        "protocol": protocol,
        "domain": _text(row.get("domain")),
        "subdomain": _text(row.get("subdomain")),
        "isdomain": _to_bool(row.get("isdomain")),
        "host": _text(row.get("host")),
        "jump_link": _text(row.get("jump_link"), 1024),
        "title": _text(row.get("title"), 1024),
        "banner": _text(row.get("banner"), 4096),
        "server": _text(row.get("server"), 1024),
        "lastchecktime": _text(row.get("lastchecktime"), 32),
        "cert": _text(row.get("cert"), 4096),
        "product": _json_safe(row.get("product"), None),
        "geoip": _json_safe(row.get("geoip"), {}),
        "asn": _json_safe(row.get("asn"), {}),
        "certs": _json_safe(row.get("certs"), {}),
        "dom": _json_safe(row.get("dom"), {}),
        "rule_tags": _json_safe(row.get("rule_tags"), None),
        "is_honeypot": _to_bool(row.get("is_honeypot")),
        "is_fraud": _to_bool(row.get("is_fraud")),
        "is_xc": _to_int(row.get("is_xc")),
        "extra": _sanitize_json(extra),
        "created_at": now,
        "updated_at": now,
    }


def _get_batch(db: Session, batch_id: int, expected_type: str) -> GovCloudImportBatch:
    batch = db.query(GovCloudImportBatch).filter(GovCloudImportBatch.id == batch_id).first()
    if batch is None:
        raise ValueError(f"同步批次不存在: {batch_id}")
    if batch.resource_type != expected_type:
        raise ValueError(f"批次与设备不匹配: {batch.resource_type} != {expected_type}")
    return batch


def _set_batch(
    db: Session,
    batch: GovCloudImportBatch,
    *,
    status: str | None = None,
    phase: str | None = None,
    percent: int | None = None,
    stats: dict | None = None,
    note: str | None = None,
    live_count: int | None = None,
) -> None:
    if status is not None:
        batch.status = status
    if phase is not None:
        batch.phase = phase[:32]
    if percent is not None:
        batch.percent = max(0, min(100, int(percent)))
    if stats is not None:
        batch.stats = stats
    if note is not None:
        batch.note = note[:2000]
    if live_count is not None:
        batch.live_count = int(live_count)
    db.commit()


def _sync_pages(
    db: Session,
    device: Device,
    batch: GovCloudImportBatch,
    *,
    path: str,
    transform,
    model,
    update_cols,
    mode: str,
    limit: int,
    timeout: float,
    verify: bool,
    phase_label: str,
) -> dict[str, Any]:
    """通用分页同步：逐页拉取、upsert、更新进度。"""
    started = time.perf_counter()
    fetched = 0
    inserted = 0
    updated = 0
    deleted = 0
    skipped = 0
    total = 0
    completed = False
    page = 1
    stats: dict[str, Any] = {"rows": 0, "inserted": 0, "updated": 0, "skipped": 0, "deleted": 0}
    # 跨页唯一 source_id 集合：接口存在重复行，唯一数用于批次一致性判断
    seen_all: set[str] = set()
    duplicates = 0

    _set_batch(
        db, batch, status="running", phase=phase_label, percent=1,
        stats={**stats, "api_total": 0},
    )

    with _http_client(timeout, verify) as client:
        for _ in range(MAX_PAGES):
            rows, total = fetch_page(
                device, path, page, timeout=timeout, verify=verify, client=client,
            )
            if not rows:
                completed = True
                break
            # 调试模式严格截断到 limit 条
            if limit:
                remaining = limit - fetched
                if remaining <= 0:
                    completed = True
                    break
                if len(rows) > remaining:
                    rows = rows[:remaining]
            now = beijing_now()
            values = []
            for row in rows:
                item = transform(device, row, batch.id, now)
                if item is None:
                    skipped += 1
                    continue
                source_id = item["source_id"]
                if source_id in seen_all:
                    duplicates += 1
                    continue
                seen_all.add(source_id)
                values.append(item)
            if values:
                ins, upd = chunked_bulk_upsert(
                    db,
                    model,
                    values,
                    update_cols=update_cols,
                    chunk_size=UPSERT_CHUNK,
                    skip_unchanged=(mode == "incremental"),
                    commit_per_chunk=False,
                )
                inserted += ins
                updated += upd
            fetched += len(rows)
            stats = {
                "rows": fetched,
                "unique": len(seen_all),
                "duplicates": duplicates,
                "inserted": inserted,
                "updated": updated,
                "skipped": skipped,
                "deleted": deleted,
                "api_total": total,
            }
            percent = 99 if total <= 0 else min(99, int(fetched / total * 100))
            _set_batch(db, batch, phase=phase_label, percent=percent, stats=stats)
            if limit and fetched >= limit:
                completed = True
                break
            if total and fetched >= total:
                completed = True
                break
            page += 1

    limited = bool(limit)
    if not limited and total and fetched < total:
        raise RuntimeError(
            f"测绘数据拉取不完整：已拉取 {fetched}/{total} 条，已保留旧数据"
        )
    if not limited and not completed:
        raise RuntimeError("测绘数据分页达到上限仍未结束，已保留旧数据")

    # full：删除本轮未出现的行（limit 调试模式不删除）
    if mode == "full" and not limited:
        deleted = (
            db.query(model)
            .filter(
                model.foeye3_device_id == device.id,
                model.batch_id != batch.id,
            )
            .delete(synchronize_session=False)
        )
        db.commit()

    live_count = int(
        db.query(func.count(model.id))
        .filter(model.foeye3_device_id == device.id)
        .scalar() or 0
    )
    duration_ms = int((time.perf_counter() - started) * 1000)
    stats.update({"rows": fetched, "unique": len(seen_all), "duplicates": duplicates,
                  "inserted": inserted, "updated": updated,
                  "skipped": skipped, "deleted": deleted, "api_total": total})
    batch.excel_rows = fetched
    # 唯一 ID 数：去重后的 source_id 数量（不能直接用拉取行数）
    batch.unique_source_ids = len(seen_all)
    batch.inserted = inserted
    batch.updated = updated
    batch.deleted = deleted
    batch.skipped = skipped
    batch.live_count = live_count
    batch.consistent = 1
    batch.duration_ms = duration_ms
    _set_batch(
        db, batch, status="success", phase="完成", percent=100,
        stats=stats, live_count=live_count,
    )
    logger.info(
        "测绘同步完成: device=%s path=%s fetched=%d unique=%d duplicates=%d "
        "inserted=%d updated=%d deleted=%d",
        device.name, path, fetched, len(seen_all), duplicates,
        inserted, updated, deleted,
    )
    return {
        "status": "success",
        "rows": fetched,
        "unique": len(seen_all),
        "duplicates": duplicates,
        "inserted": inserted,
        "updated": updated,
        "deleted": deleted,
        "skipped": skipped,
        "api_total": total,
        "live_count": live_count,
        "duration_ms": duration_ms,
    }


def sync_device_assets(
    db: Session,
    device: Device,
    host_batch_id: int,
    service_batch_id: int,
    *,
    user_id: int = 0,
    mode: str = "full",
    limit: int = 0,
) -> dict[str, Any]:
    """同步单台测绘平台的 IP 资产与端口服务。"""
    import_mode = mode if mode in ("full", "incremental") else "full"
    limit = max(0, int(limit or 0))
    # 尊重设备管理里配置的超时；偶发慢页由 _get 的重试兜底
    timeout = float(device.timeout or 30)
    verify = bool(device.verify_tls)

    host_batch = _get_batch(db, host_batch_id, f"intranet_mapping_host:{device.id}")
    service_batch = _get_batch(db, service_batch_id, f"intranet_mapping_service:{device.id}")

    # 端口服务批次先挂起，等 IP 资产完成后再开始
    _set_batch(db, service_batch, status="pending", phase="等待 IP 资产", percent=0, stats={})

    try:
        host_result = _sync_pages(
            db, device, host_batch,
            path=ASSET_PATH,
            transform=_host_values,
            model=Foeye3HostAsset,
            update_cols=FOEYE3_HOST_UPDATE_COLS,
            mode=import_mode,
            limit=limit,
            timeout=timeout,
            verify=verify,
            phase_label="拉取 IP 资产",
        )
        service_result = _sync_pages(
            db, device, service_batch,
            path=SERVICE_PATH,
            transform=_service_values,
            model=Foeye3ServiceAsset,
            update_cols=FOEYE3_SERVICE_UPDATE_COLS,
            mode=import_mode,
            limit=limit,
            timeout=timeout,
            verify=verify,
            phase_label="拉取端口服务",
        )
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        for batch in (host_batch, service_batch):
            if (batch.status or "") in ("pending", "running"):
                _set_batch(
                    db, batch, status="failed", phase="失败", percent=100,
                    note=f"测绘资产同步失败: {exc}",
                )
        raise

    return {
        "device_id": device.id,
        "device_name": device.name,
        "status": "success",
        "host": host_result,
        "service": service_result,
    }
