"""统一资产归集：来源记录匹配、去重、写入 link。"""
from __future__ import annotations

import logging
import time

try:
    import resource
except ImportError:  # Windows
    resource = None  # type: ignore[misc, assignment]
from datetime import timedelta
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.timezone import beijing_now
from app.core.unified_asset.constants import RECONCILE_RUNNING_MUTEX_HOURS
from app.core.unified_asset.sources import (
    SourceRecord,
    is_usable_host_ip,
    iter_source_records,
    normalize_hostname,
    normalize_mac,
    record_is_processable,
)
from app.models.unified_asset import UnifiedAsset, UnifiedAssetLink
from app.models.unified_asset_sync import UnifiedAssetReconcileRun

logger = logging.getLogger(__name__)


class ReconcileError(RuntimeError):
    """归集失败（供 API / Celery 感知）。"""


_FLUSH_SIZE = 500
_HOST_GROUP = frozenset({"host", "terminal"})
_AGENT_SOURCES = frozenset({"qingteng_host", "tianqing_endpoint", "jiaotu_host"})
_MATCH_CONFIDENCE = {
    "link": "high",
    "mac": "high",
    "ip": "medium",
    "name": "low",
    "create": "high",
}


def _match_confidence(method: str, conflict: bool) -> str:
    base = _MATCH_CONFIDENCE.get(method, "medium")
    if conflict and base == "high":
        return "medium"
    if conflict and base == "medium":
        return "low"
    return base

_STR_FIELDS = (
    "name",
    "primary_ip",
    "mac",
    "os_type",
    "os_name",
    "os_version",
    "arch",
    "status",
    "last_online_time",
    "department",
    "owner",
    "business_group",
    "location",
    "agent_version",
)


def _match_group(asset_kind: str) -> str:
    if asset_kind in _HOST_GROUP:
        return "host_terminal"
    if asset_kind == "network":
        return "network"
    return "elastic_ip"


def _pick_primary_ip(ips: list[str]) -> str:
    for ip in ips:
        if "/" in ip:
            continue
        if is_usable_host_ip(ip):
            return ip
    for ip in ips:
        if "/" not in ip and ip:
            return ip
    return ips[0] if ips else ""


def _merge_attrs(asset: UnifiedAsset, rec: SourceRecord) -> None:
    attrs = dict(asset.attributes or {})
    sources = dict(attrs.get("sources") or {})
    sources[rec.source_type] = {
        "device_id": rec.device_id,
        "device_name": rec.device_name,
        "source_key": rec.source_key,
        "status": rec.status,
        "ips": rec.ips[:8],
    }
    attrs["sources"] = sources
    asset.attributes = attrs


def _fill_empty(asset: UnifiedAsset, rec: SourceRecord) -> None:
    for col in _STR_FIELDS:
        cur = (getattr(asset, col, None) or "").strip() if isinstance(getattr(asset, col, None), str) else getattr(asset, col, None)
        if cur:
            continue
        val = getattr(rec, col, "")
        if isinstance(val, str) and val.strip():
            setattr(asset, col, val.strip())
    if not (asset.ips or []):
        asset.ips = list(rec.ips)
    elif rec.ips:
        merged = list(asset.ips or [])
        seen = set(merged)
        for ip in rec.ips:
            if ip not in seen:
                seen.add(ip)
                merged.append(ip)
        asset.ips = merged
    if not (asset.primary_ip or "").strip() and rec.ips:
        asset.primary_ip = _pick_primary_ip(rec.ips)
    if not (asset.name or "").strip() and rec.name:
        asset.name = rec.name
    _merge_attrs(asset, rec)


def _refresh_dynamic(asset: UnifiedAsset, rec: SourceRecord) -> None:
    """Agent 类来源覆盖在线状态、最后在线时间与 Agent 版本（未知不覆盖已知在线/离线）。"""
    if rec.source_type not in _AGENT_SOURCES:
        return
    cur_status = (asset.status or "unknown").lower()
    new_status = (rec.status or "unknown").lower()
    if new_status in ("online", "offline"):
        if cur_status not in ("online", "offline"):
            asset.status = new_status
        elif new_status != cur_status and rec.last_online_time:
            cur_lo = asset.last_online_time or ""
            if not cur_lo or rec.last_online_time >= cur_lo:
                asset.status = new_status
        elif new_status != cur_status and not asset.last_online_time:
            asset.status = new_status
    if rec.last_online_time:
        cur_lo = asset.last_online_time or ""
        if not cur_lo or rec.last_online_time >= cur_lo:
            asset.last_online_time = rec.last_online_time
    if (rec.agent_version or "").strip():
        asset.agent_version = rec.agent_version.strip()


@dataclass(frozen=True)
class _AmbiguousKeys:
    ips: set[tuple[str, str]]
    macs: set[tuple[str, str]]
    names: set[tuple[str, str]]


def _build_ambiguous_keys(
    db: Session,
    *,
    source_types: list[str] | None,
    device_ids: list[int] | None,
) -> _AmbiguousKeys:
    """同一来源类型下被多条记录共用的 IP/MAC/名称，不得作为匹配键。"""
    ip_counts: dict[tuple[str, str], int] = {}
    mac_counts: dict[tuple[str, str], int] = {}
    name_counts: dict[tuple[str, str], int] = {}
    for rec in iter_source_records(db, source_types=source_types, device_ids=device_ids):
        for ip in set(rec.ips):
            if not ip:
                continue
            key = (rec.source_type, ip)
            ip_counts[key] = ip_counts.get(key, 0) + 1
        mac = normalize_mac(rec.mac)
        if mac:
            key = (rec.source_type, mac)
            mac_counts[key] = mac_counts.get(key, 0) + 1
        name = normalize_hostname(rec.name)
        if name:
            key = (rec.source_type, name)
            name_counts[key] = name_counts.get(key, 0) + 1
    return _AmbiguousKeys(
        ips={key for key, n in ip_counts.items() if n > 1},
        macs={key for key, n in mac_counts.items() if n > 1},
        names={key for key, n in name_counts.items() if n > 1},
    )


def _snapshot(rec: SourceRecord) -> dict:
    return {
        "primary_ip": _pick_primary_ip(rec.ips),
        "hostname": rec.name,
        "mac": rec.mac,
        "source_key": rec.source_key,
        "source_type": rec.source_type,
        "device_id": rec.device_id,
    }


def _asset_rank(asset: UnifiedAsset) -> tuple[int, int, int]:
    status = (asset.status or "").lower()
    online = 0 if status == "online" else 1
    kind = 0 if (asset.asset_kind or "") == "host" else 1
    return (online, kind, int(asset.id or 0))


def _choose_asset(candidates: list[UnifiedAsset]) -> tuple[UnifiedAsset, bool]:
    """返回选中资产与是否冲突（多个候选）。"""
    if not candidates:
        raise ValueError("empty candidates")
    if len(candidates) == 1:
        return candidates[0], False
    ordered = sorted(candidates, key=_asset_rank)
    return ordered[0], True


class _MatchIndex:
    """内存匹配索引；新建资产后须及时 register。"""

    def __init__(self, assets: list[UnifiedAsset]) -> None:
        self.assets: dict[int, UnifiedAsset] = {a.id: a for a in assets}
        self.mac: dict[str, list[int]] = {}
        self.ip: dict[str, list[int]] = {}
        self.name: dict[str, list[int]] = {}
        for asset in assets:
            self.register(asset)

    def drop_id(self, asset_id: int) -> None:
        self.assets.pop(asset_id, None)
        for bucket in (self.mac, self.ip, self.name):
            for key, ids in list(bucket.items()):
                if asset_id in ids:
                    bucket[key] = [i for i in ids if i != asset_id]

    def register(self, asset: UnifiedAsset) -> None:
        if not asset.id:
            return
        self.assets[asset.id] = asset
        group = _match_group(asset.asset_kind or "host")
        mac = normalize_mac(asset.mac)
        if mac and group == "host_terminal":
            self.mac.setdefault(mac, []).append(asset.id)
        for ip in list(asset.ips or []) + ([asset.primary_ip] if asset.primary_ip else []):
            ip = (ip or "").strip()
            if not ip:
                continue
            bucket = self.ip.setdefault(f"{group}:{ip}", [])
            if asset.id not in bucket:
                bucket.append(asset.id)
        name = normalize_hostname(asset.name)
        if name:
            bucket = self.name.setdefault(f"{group}:{name}", [])
            if asset.id not in bucket:
                bucket.append(asset.id)

    def candidates_mac(
        self,
        rec: SourceRecord,
        ambiguous_macs: set[tuple[str, str]],
    ) -> list[UnifiedAsset]:
        mac = normalize_mac(rec.mac)
        if not mac or (rec.source_type, mac) in ambiguous_macs:
            return []
        return [self.assets[i] for i in self.mac.get(mac, []) if i in self.assets]

    def candidates_ip(
        self,
        rec: SourceRecord,
        ambiguous_ips: set[tuple[str, str]],
    ) -> list[UnifiedAsset]:
        group = _match_group(rec.asset_kind)
        out: list[UnifiedAsset] = []
        seen: set[int] = set()
        for ip in rec.ips:
            if (rec.source_type, ip) in ambiguous_ips:
                continue
            for aid in self.ip.get(f"{group}:{ip}", []):
                if aid in seen:
                    continue
                seen.add(aid)
                if aid in self.assets:
                    out.append(self.assets[aid])
        return out

    def candidates_name(
        self,
        rec: SourceRecord,
        ambiguous_names: set[tuple[str, str]],
    ) -> list[UnifiedAsset]:
        if rec.source_type == "elastic_ip":
            return []
        name = normalize_hostname(rec.name)
        if not name or (rec.source_type, name) in ambiguous_names:
            return []
        group = _match_group(rec.asset_kind)
        return [
            self.assets[i]
            for i in self.name.get(f"{group}:{name}", [])
            if i in self.assets
        ]


def _running_reconcile_blocks(db: Session) -> bool:
    cutoff = beijing_now() - timedelta(hours=RECONCILE_RUNNING_MUTEX_HOURS)
    row = (
        db.query(UnifiedAssetReconcileRun)
        .filter(
            UnifiedAssetReconcileRun.status == "running",
            UnifiedAssetReconcileRun.started_at >= cutoff,
        )
        .first()
    )
    return row is not None


def reconcile_unified_assets(
    db: Session,
    *,
    source_types: list[str] | None = None,
    device_ids: list[int] | None = None,
    trigger: str = "manual",
    dry_run: bool = False,
    deactivate_missing_links: bool = False,
    raise_on_error: bool = False,
    actor_user_id: int = 0,
    actor_username: str = "system",
) -> dict[str, Any]:
    """归集入口。``deactivate_missing_links`` 仅在全量主机清单对齐成功后开启。"""
    if not dry_run and _running_reconcile_blocks(db):
        return {"status": "skipped", "reason": "已有归集任务运行中"}

    from app.core.audit import log_audit  # 局部导入避免循环

    started = time.perf_counter()
    stats = {
        "hosts": 0,
        "terminals": 0,
        "networks": 0,
        "eips": 0,
        "matched": 0,
        "created": 0,
        "conflicts": 0,
        "links": 0,
        "skipped": 0,
        "ip_ambiguous_skipped": 0,
        "mac_ambiguous_skipped": 0,
        "name_ambiguous_skipped": 0,
        "duration_ms": 0,
        "dry_run": dry_run,
    }
    run: UnifiedAssetReconcileRun | None = None
    if not dry_run:
        run = UnifiedAssetReconcileRun(trigger=trigger, status="running", stats=stats)
        db.add(run)
        db.flush()

    try:
        assets = db.query(UnifiedAsset).all()
        index = _MatchIndex(assets)
        link_rows = db.query(UnifiedAssetLink).all()
        link_map = {(l.source_type, l.source_id): l for l in link_rows}
        ambiguous_keys = _build_ambiguous_keys(
            db,
            source_types=source_types,
            device_ids=device_ids,
        )

        pending_new: list[UnifiedAsset] = []
        pending_temp_ids: list[int] = []
        temp_id_map: dict[int, int] = {}
        link_upserts: list[dict] = []
        link_updates: list[UnifiedAssetLink] = []
        seen_scopes: dict[tuple[str, int], set[str]] = {}
        affected_asset_ids: set[int] = set()
        now = beijing_now()
        dry_run_temp_id = 0

        def _scope_key(rec: SourceRecord) -> tuple[str, int]:
            return (rec.source_type, int(rec.device_id or 0))

        def _flush_pending_new(*, force: bool = False) -> None:
            if dry_run or not pending_new:
                return
            if not force and len(pending_new) < _FLUSH_SIZE:
                return
            for a, temp_id in zip(pending_new, pending_temp_ids):
                a.id = None
                db.add(a)
            db.flush()
            for a, temp_id in zip(pending_new, pending_temp_ids):
                if temp_id < 0 and a.id is not None:
                    temp_id_map[temp_id] = int(a.id)
                index.drop_id(temp_id)
                index.register(a)
            pending_new.clear()
            pending_temp_ids.clear()

        def _resolve_asset_id(asset_id: int) -> int:
            if asset_id < 0:
                return temp_id_map.get(asset_id, asset_id)
            return asset_id

        def _flush_links_resolved(rows: list[dict]) -> None:
            if not rows:
                return
            needs = {int(r["asset_id"]) for r in rows if int(r["asset_id"]) < 0}
            if needs - set(temp_id_map.keys()):
                _flush_pending_new(force=True)
            resolved: list[dict] = []
            for row in rows:
                payload = dict(row)
                payload["asset_id"] = _resolve_asset_id(int(payload["asset_id"]))
                resolved.append(payload)
            _flush_links(db, resolved)

        for rec in iter_source_records(db, source_types=source_types, device_ids=device_ids):
            if not record_is_processable(rec):
                stats["skipped"] += 1
                continue
            sk = _scope_key(rec)
            seen_scopes.setdefault(sk, set()).add(rec.source_id)

            if rec.asset_kind == "host":
                stats["hosts"] += 1
            elif rec.asset_kind == "terminal":
                stats["terminals"] += 1
            elif rec.asset_kind == "network":
                stats["networks"] += 1
            elif rec.asset_kind == "elastic_ip":
                stats["eips"] += 1

            match_method = ""
            match_note = ""
            conflict = False
            asset: UnifiedAsset | None = None

            link = link_map.get((rec.source_type, rec.source_id))
            if link is not None and link.asset_id in index.assets:
                asset = index.assets[link.asset_id]
                match_method = "link"
                stats["matched"] += 1
            else:
                for method, getter in (
                    ("mac", lambda r: index.candidates_mac(r, ambiguous_keys.macs)),
                    ("ip", lambda r: index.candidates_ip(r, ambiguous_keys.ips)),
                    ("name", lambda r: index.candidates_name(r, ambiguous_keys.names)),
                ):
                    cands = getter(rec)
                    cands = [c for c in cands if _match_group(c.asset_kind or "") == _match_group(rec.asset_kind)]
                    if not cands:
                        if method == "mac":
                            mac = normalize_mac(rec.mac)
                            if mac and (rec.source_type, mac) in ambiguous_keys.macs:
                                stats["mac_ambiguous_skipped"] += 1
                        elif method == "ip" and any(
                            (rec.source_type, ip) in ambiguous_keys.ips for ip in rec.ips
                        ):
                            stats["ip_ambiguous_skipped"] += 1
                        elif method == "name":
                            name = normalize_hostname(rec.name)
                            if name and (
                                rec.source_type == "elastic_ip"
                                or (rec.source_type, name) in ambiguous_keys.names
                            ):
                                stats["name_ambiguous_skipped"] += 1
                        continue
                    if method in ("ip", "name") and len(cands) != 1:
                        if method == "ip":
                            stats["ip_ambiguous_skipped"] += 1
                        else:
                            stats["name_ambiguous_skipped"] += 1
                        stats["conflicts"] += 1
                        continue
                    if method == "mac" and len(cands) > 1:
                        asset, conflict = _choose_asset(cands)
                        if conflict:
                            stats["conflicts"] += 1
                            match_note = f"多候选命中，取 asset_id={asset.id}"
                    else:
                        asset = cands[0]
                        conflict = False
                    match_method = method
                    stats["matched"] += 1
                    break

            created = False
            if asset is None:
                created = True
                stats["created"] += 1
                match_method = "create"
                primary = _pick_primary_ip(rec.ips)
                asset = UnifiedAsset(
                    asset_kind=rec.asset_kind,
                    name=rec.name or primary or rec.source_key,
                    primary_ip=primary,
                    ips=list(rec.ips),
                    mac=rec.mac or "",
                    os_type=rec.os_type,
                    os_name=rec.os_name,
                    os_version=rec.os_version,
                    arch=rec.arch,
                    status=rec.status,
                    last_online_time=rec.last_online_time,
                    department=rec.department,
                    owner=rec.owner,
                    business_group=rec.business_group,
                    location=rec.location,
                    agent_version=rec.agent_version,
                    source_count=0,
                    first_seen_at=now,
                    last_seen_at=now,
                )
                _merge_attrs(asset, rec)
                if dry_run:
                    dry_run_temp_id -= 1
                    asset.id = dry_run_temp_id
                    index.register(asset)
                else:
                    dry_run_temp_id -= 1
                    asset.id = dry_run_temp_id
                    index.register(asset)
                    pending_new.append(asset)
                    pending_temp_ids.append(dry_run_temp_id)
                    if len(pending_new) >= _FLUSH_SIZE:
                        _flush_pending_new(force=True)
            else:
                if not dry_run:
                    if rec.asset_kind == "terminal" and (asset.asset_kind or "") == "host":
                        pass
                    elif rec.asset_kind == "host" and (asset.asset_kind or "") == "terminal":
                        asset.asset_kind = "host"
                    _fill_empty(asset, rec)
                    _refresh_dynamic(asset, rec)
                    asset.last_seen_at = now

            if dry_run:
                continue

            if asset.id is None:
                continue

            aid = int(asset.id)
            if aid < 0 and aid not in temp_id_map and asset in pending_new:
                _flush_pending_new(force=True)
            aid = _resolve_asset_id(aid)
            affected_asset_ids.add(aid)

            link_payload = {
                "asset_id": aid,
                "source_type": rec.source_type,
                "source_id": rec.source_id,
                "device_id": rec.device_id,
                "device_name": rec.device_name,
                "source_key": rec.source_key,
                "match_method": match_method,
                "match_confidence": _match_confidence(match_method, conflict),
                "match_note": match_note,
                "is_active": True,
                "last_seen_at": now,
                "last_synced_at": now,
                "raw_snapshot": _snapshot(rec),
                "updated_at": now,
            }
            if link is None:
                link_payload["first_seen_at"] = now
                link_upserts.append(link_payload)
                stats["links"] += 1
            else:
                for key, val in link_payload.items():
                    setattr(link, key, val)
                link_updates.append(link)

            if len(link_upserts) >= _FLUSH_SIZE:
                _flush_links_resolved(link_upserts)
                link_upserts.clear()

        if not dry_run:
            _flush_pending_new(force=True)
            if link_upserts:
                _flush_links_resolved(link_upserts)

            if deactivate_missing_links and seen_scopes:
                for (stype, did), seen_ids in seen_scopes.items():
                    q = db.query(UnifiedAssetLink).filter(
                        UnifiedAssetLink.source_type == stype,
                        UnifiedAssetLink.device_id == did,
                        UnifiedAssetLink.is_active.is_(True),
                    )
                    for link in q:
                        if link.source_id not in seen_ids:
                            link.is_active = False
                            affected_asset_ids.add(link.asset_id)

            if affected_asset_ids:
                real_ids = {_resolve_asset_id(int(aid)) for aid in affected_asset_ids}
                rows = (
                    db.query(
                        UnifiedAssetLink.asset_id,
                        func.count(UnifiedAssetLink.id),
                    )
                    .filter(
                        UnifiedAssetLink.asset_id.in_(real_ids),
                        UnifiedAssetLink.is_active.is_(True),
                    )
                    .group_by(UnifiedAssetLink.asset_id)
                    .all()
                )
                counts = {aid: int(cnt) for aid, cnt in rows}
                for aid in real_ids:
                    asset = index.assets.get(aid) or db.get(UnifiedAsset, aid)
                    if asset:
                        asset.source_count = counts.get(aid, 0)

            status = "success"
            if stats["skipped"] or stats["conflicts"]:
                status = "partial"
            stats["duration_ms"] = int((time.perf_counter() - started) * 1000)
            if run:
                run.status = status
                run.stats = stats
                run.finished_at = beijing_now()
            db.commit()
            try:
                log_audit(
                    db,
                    user_id=int(actor_user_id or 0),
                    username=(actor_username or "system"),
                    action="reconcile",
                    resource_type="unified_asset",
                    detail=f"trigger={trigger} status={status} stats={stats}",
                    ip_address=None,
                    result=status,
                )
                db.commit()
            except Exception as exc:  # noqa: BLE001
                logger.warning("归集审计写入失败: %s", exc)
        else:
            stats["duration_ms"] = int((time.perf_counter() - started) * 1000)
            db.rollback()

        if resource is not None:
            try:
                rss = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
                stats["peak_rss_mb"] = rss // (1024 * 1024) if rss > 10_000_000 else rss // 1024
            except Exception:  # noqa: BLE001
                pass

        out = {
            "status": run.status if run else "dry_run",
            "stats": stats,
            "run_id": run.id if run else None,
        }
        if out["status"] == "failed" and raise_on_error:
            raise ReconcileError(str(out.get("error", "failed")))
        return out
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        logger.exception("归集失败: %s", exc)
        if run:
            try:
                run.status = "failed"
                run.error = str(exc)[:2000]
                run.finished_at = beijing_now()
                run.stats = stats
                db.add(run)
                db.commit()
            except Exception:  # noqa: BLE001
                db.rollback()
        payload = {"status": "failed", "error": str(exc), "stats": stats, "run_id": run.id if run else None}
        if raise_on_error:
            raise ReconcileError(str(exc)) from exc
        return payload


def _flush_links(db: Session, rows: list[dict]) -> None:
    if not rows:
        return
    stmt = insert(UnifiedAssetLink).values(rows)
    excluded = stmt.excluded
    stmt = stmt.on_conflict_do_update(
        index_elements=["source_type", "source_id"],
        set_={
            "asset_id": excluded.asset_id,
            "device_id": excluded.device_id,
            "device_name": excluded.device_name,
            "source_key": excluded.source_key,
            "match_method": excluded.match_method,
            "match_confidence": excluded.match_confidence,
            "match_note": excluded.match_note,
            "is_active": excluded.is_active,
            "last_seen_at": excluded.last_seen_at,
            "last_synced_at": excluded.last_synced_at,
            "raw_snapshot": excluded.raw_snapshot,
            "updated_at": excluded.updated_at,
        },
    )
    db.execute(stmt)