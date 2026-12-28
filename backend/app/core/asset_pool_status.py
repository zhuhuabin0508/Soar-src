"""待认领池记录和总览的比较结果（只决定「新增还是补充」，这一步不写总览）。

对每一条待认领池记录：
1. 用 IPv4 查 VDC，定匹配键：能取出部门用「部门 + IP」，查不到网段或给不出部门只比 IP。
2. 用匹配键找总览里已入库的记录；只比 IP 时命中不止一条不猜是哪一条，按未命中处理。
3. 定性（主机、终端、测绘 IP 同一套规则，不区分终端和非终端）：
   - ``NEW``        总览没有命中：新增
   - ``MULTI_MAC``  命中了 MAC 为空的原行，且这个 IP 在两张清洗表里有多个真实 MAC
   - ``FILL_MAC``   命中了 MAC 为空的原行，这个 IP 只有一个真实 MAC：补充 MAC
   - ``FILL_IPV6``  命中了 MAC 相同的记录，总览 IPv6 为空、清洗表有 IPv6：补充 IPv6
   - ``DONE``       MAC 相同，IPv6 也不需要补：已经齐了，已在总览
   - ``OTHER``      命中的记录 MAC 和本条不同：另一条

比较结果按批回写到认领标记表（``asset_discovery_marks.match_kind`` 等列），
触发时机：清洗完成后、导入确认后、入库确认后、人工选定 MAC 后、后端启动时。
打开页面时只读回写结果，不逐条现算。认领和审批时会重新现算一次，不依赖回写结果。
"""
from __future__ import annotations

import logging
from collections import Counter, defaultdict

from sqlalchemy import func, select, union_all
from sqlalchemy.orm import Session

from app.core.asset_cleaners import clean_mac
from app.core.vdc_segment_dept import load_vdc_index, lookup_vdc_dept
from app.models.asset_v7 import AssetDiscoveryMark
from app.models.department_asset import DepartmentAsset
from app.models.std_asset import StdAssetHost, StdAssetSurface

logger = logging.getLogger(__name__)

KIND_NEW = "NEW"
KIND_MULTI_MAC = "MULTI_MAC"
KIND_FILL_MAC = "FILL_MAC"
KIND_FILL_IPV6 = "FILL_IPV6"
KIND_DONE = "DONE"
KIND_OTHER = "OTHER"

# 写入或补全总览之前必须先认领的几类
NEED_CLAIM_KINDS = (KIND_NEW, KIND_MULTI_MAC, KIND_FILL_MAC, KIND_FILL_IPV6, KIND_OTHER)
MATCH_KIND_LABELS = {
    KIND_NEW: "新增",
    KIND_MULTI_MAC: "多 MAC",
    KIND_FILL_MAC: "补充 MAC",
    KIND_FILL_IPV6: "补充 IPv6",
    KIND_DONE: "已在总览",
    KIND_OTHER: "另一条",
}

# 待认领池记录的流转状态，只有四个
FLOW_PENDING_CLAIM = "PENDING_CLAIM"
FLOW_IN_FLOW = "IN_FLOW"
FLOW_IN_STORAGE = "IN_STORAGE"
FLOW_OUT_OF_USE = "OUT_OF_USE"
FLOW_LABELS = {
    FLOW_PENDING_CLAIM: "待认领",
    FLOW_IN_FLOW: "流转中",
    FLOW_IN_STORAGE: "入库",
    FLOW_OUT_OF_USE: "退库",
}


def flow_status(claim_status: str | None, ledger_lifecycle: str | None, match_kind: str | None) -> str:
    """按回写结果得出一条待认领池记录的流转状态（待认领清单和发现中心的判断必须是同一套）。

    - 对应的总览记录已退库：退库
    - 已认领，且对应的总览记录已入库：入库（认领审批通过并已写入或补全总览）
    - 已认领，还在审批中或被退回后未重新提交走完：流转中
    - 已命中总览，MAC、IPv6 都无需再补：入库
    - 其余：待认领
    """
    if ledger_lifecycle == "OUT_OF_USE":
        return FLOW_OUT_OF_USE
    if claim_status == "CLAIMED":
        return FLOW_IN_STORAGE if ledger_lifecycle == "IN_USE" else FLOW_IN_FLOW
    if match_kind == KIND_DONE:
        return FLOW_IN_STORAGE
    return FLOW_PENDING_CLAIM


def ledger_hits(db: Session, ip: str, dept_id: int | None, *, lock: bool = False) -> list[DepartmentAsset]:
    """按匹配键找总览里已入库（``IN_USE``）的记录。

    有部门：部门 + IP。没有部门：只比 IP，命中不止一条时不猜是哪一条，按未命中处理。
    ``lock=True`` 锁住命中的记录行，审批写入时用，避免两条认领同时补进同一行。
    """
    query = db.query(DepartmentAsset).filter(
        DepartmentAsset.ip == ip,
        DepartmentAsset.lifecycle_status == "IN_USE",
    )
    if dept_id is not None:
        query = query.filter(func.coalesce(DepartmentAsset.org_node_id, 0) == dept_id)
    if lock:
        query = query.with_for_update()
    hits = query.order_by(DepartmentAsset.id).all()
    if dept_id is None and len(hits) > 1:
        return []
    return hits


def classify_record(*, mac: str, ipv6: str, hits: list, real_mac_count: int) -> dict:
    """按比较规则给一条待认领池记录定性，返回 ``{"kind", "ledger"}``。

    ``hits`` 是按匹配键找到的总览记录（对象或含 ``id`` / ``mac`` / ``ipv6`` 的字典）。
    """
    def value(hit, name):
        return hit.get(name) if isinstance(hit, dict) else getattr(hit, name)

    if not hits:
        return {"kind": KIND_NEW, "ledger": None}
    mac_norm = clean_mac(mac or "")
    empty_hits = [hit for hit in hits if not clean_mac(value(hit, "mac") or "")]
    if empty_hits:
        # 总览该行 MAC 为空：补充 MAC；这个 IP 有多个真实 MAC 时，每一行单独认领
        kind = KIND_MULTI_MAC if real_mac_count > 1 else KIND_FILL_MAC
        return {"kind": kind, "ledger": empty_hits[0]}
    same_hits = [hit for hit in hits if clean_mac(value(hit, "mac") or "") == mac_norm]
    if same_hits:
        if not (value(same_hits[0], "ipv6") or "") and ipv6:
            return {"kind": KIND_FILL_IPV6, "ledger": same_hits[0]}
        return {"kind": KIND_DONE, "ledger": same_hits[0]}
    # 总览该行已有 MAC，且和本条不同：另一条
    return {"kind": KIND_OTHER, "ledger": None}


def _mac_digits(column):
    expr = func.coalesce(column, "")
    for sep in (":", "-", ".", " "):
        expr = func.replace(expr, sep, "")
    return func.upper(expr)


def _valid_mac_sql(digits):
    """「有真实 MAC」的 SQL 判断，与 ``clean_mac`` 一致：12 位十六进制，不是全零、广播、组播。"""
    return (
        func.length(digits) == 12,
        digits.notin_(("000000000000", "FFFFFFFFFFFF")),
        func.substr(digits, 2, 1).notin_(tuple("13579BDF")),
    )


def _real_mac_query(ips: list[str]):
    """清洗主机表和测绘 IP 行里，每个 IP 的真实 MAC（统一格式，按 IP + MAC 去重）。"""
    host_digits = _mac_digits(StdAssetHost.mac)
    surface_digits = _mac_digits(StdAssetSurface.mac)
    host = select(StdAssetHost.ip.label("ip"), host_digits.label("mac")).where(
        StdAssetHost.ip.in_(ips), *_valid_mac_sql(host_digits)
    )
    surface = select(StdAssetSurface.ip.label("ip"), surface_digits.label("mac")).where(
        StdAssetSurface.surface_kind == "ip",
        StdAssetSurface.ip.in_(ips),
        *_valid_mac_sql(surface_digits),
    )
    both = union_all(host, surface).subquery()
    return select(both.c.ip, both.c.mac).distinct()


def real_mac_counts(db: Session, ips: list[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    if not ips:
        return counts
    for ip, _ in db.execute(_real_mac_query(ips)).all():
        counts[ip] = counts.get(ip, 0) + 1
    return counts


def classify_pool_record(db: Session, *, ip: str, mac: str, ipv6: str, lock: bool = False) -> dict:
    """给一条待认领池记录现算一次比较结果（认领和审批时用）。"""
    dept_id = lookup_vdc_dept(db, ip)["org_node_id"]
    result = classify_record(
        mac=mac, ipv6=ipv6,
        hits=ledger_hits(db, ip, dept_id, lock=lock),
        real_mac_count=real_mac_counts(db, [ip]).get(ip, 0),
    )
    result["dept_id"] = dept_id
    return result


def _sync_pool_inbound_status(db: Session, ips: set[str] | None = None) -> dict:
    """比较待认领池和总览，把比较结果回写到认领标记表，返回统计。

    ``ips`` 为空表示全量回写；传入 IP 集合时只重算这些 IP 对应的池行与标记，
    同一 IP 的 MAC 计数仍按该 IP 在清洗表里的全部真实 MAC 计算。
    """
    from app.api.v1.asset_v7 import _discovery_pool_subquery

    # 先把本次事务里对台账的修改送到数据库，下面的查询才能读到最新值
    db.flush()
    pool = _discovery_pool_subquery()
    pool_stmt = select(
        pool.c.source_code, pool.c.source_table, pool.c.source_id, pool.c.ip, pool.c.mac, pool.c.ipv6,
    )
    if ips is not None:
        pool_stmt = pool_stmt.where(pool.c.ip.in_(sorted(ips)))
    pool_rows = db.execute(pool_stmt).all()
    vdc_index = load_vdc_index(db)
    ips_in_pool = sorted({row[3] for row in pool_rows if row[3]})
    dept_by_ip = {ip: lookup_vdc_dept(db, ip, index=vdc_index)["org_node_id"] for ip in ips_in_pool}
    real_macs = real_mac_counts(db, ips_in_pool)

    # 总览索引：有部门按 (部门, IP)，没有部门按 IP；只统计已入库的记录
    by_dept_ip: dict[tuple[int, str], list] = defaultdict(list)
    by_ip: dict[str, list] = defaultdict(list)
    lifecycle_by_id: dict[int, str] = {}
    ledger_query = db.query(
        DepartmentAsset.id, DepartmentAsset.ip, DepartmentAsset.mac,
        DepartmentAsset.ipv6, DepartmentAsset.org_node_id, DepartmentAsset.lifecycle_status,
    )
    if ips is not None:
        ledger_query = ledger_query.filter(DepartmentAsset.ip.in_(sorted(ips)))
    for asset_id, ip, mac, ipv6, org_id, lifecycle in ledger_query:
        lifecycle_by_id[asset_id] = lifecycle or ""
        if lifecycle != "IN_USE" or not ip:
            continue
        row = {"id": asset_id, "mac": mac or "", "ipv6": ipv6 or ""}
        by_ip[ip].append(row)
        by_dept_ip[(int(org_id or 0), ip)].append(row)

    results: dict[str, dict] = {}
    for source_code, _source_table, source_id, ip, mac, ipv6 in pool_rows:
        key = f"{source_code}:{source_id}"
        dept_id = dept_by_ip.get(ip)
        if dept_id is not None:
            hits = by_dept_ip.get((int(dept_id), ip), [])
        else:
            # 只比 IP：命中不止一条不猜是哪一条
            hits = by_ip.get(ip, [])
            hits = hits if len(hits) <= 1 else []
        result = classify_record(
            mac=mac or "", ipv6=ipv6 or "", hits=hits, real_mac_count=real_macs.get(ip, 0),
        )
        ledger = result["ledger"]
        results[key] = {
            "kind": result["kind"],
            "dept_id": dept_id,
            "ledger_asset_id": ledger["id"] if ledger else None,
        }

    stats = {
        "pool_rows": len(pool_rows), "linked": 0, "new_links": 0, "cleared_links": 0,
        "by_kind": dict(Counter(item["kind"] for item in results.values())),
    }
    keys = list(results.keys())
    existing = {
        mark.discovery_key: mark
        for mark in db.query(AssetDiscoveryMark).filter(AssetDiscoveryMark.discovery_key.in_(keys))
    } if keys else {}
    for key, item in results.items():
        mark = existing.get(key)
        if mark is None:
            source_code, source_id = key.split(":", 1)
            source_table = "std_asset_surface" if source_code == "FY" else "std_asset_host"
            mark = AssetDiscoveryMark(
                discovery_key=key,
                source_code=source_code,
                source_table=source_table,
                source_record_id=source_id,
                version=1,
            )
            db.add(mark)
            existing[key] = mark
            stats["new_links"] += 1
        current_lifecycle = lifecycle_by_id.get(mark.ledger_asset_id)
        if current_lifecycle == "PENDING_INBOUND" and mark.claim_status == "CLAIMED":
            # 认领后进入审批的记录：保留它和审批中那条记录的对应关系
            ledger_asset_id = mark.ledger_asset_id
        elif current_lifecycle == "OUT_OF_USE" and item["ledger_asset_id"] is None:
            # 已退库的原记录保留对应关系，页面继续显示「已退库」
            ledger_asset_id = mark.ledger_asset_id
        else:
            ledger_asset_id = item["ledger_asset_id"]

        changed = False
        if mark.ledger_asset_id != ledger_asset_id:
            mark.ledger_asset_id = ledger_asset_id
            if mark.id is None:
                pass
            elif ledger_asset_id is None:
                mark.registered_by = None
                mark.registered_at = None
                stats["cleared_links"] += 1
            else:
                stats["new_links"] += 1
            changed = True
        if mark.match_kind != item["kind"] or mark.match_org_node_id != item["dept_id"]:
            mark.match_kind = item["kind"]
            mark.match_org_node_id = item["dept_id"]
            changed = True
        if changed:
            mark.version = int(mark.version or 1) + 1
        if mark.ledger_asset_id is not None:
            stats["linked"] += 1
    db.flush()
    return stats


def sync_pool_inbound_status(db: Session) -> dict:
    """全量比较一次待认领池和总览（启动回写、清洗完成后使用）。"""
    return _sync_pool_inbound_status(db, None)


def sync_pool_inbound_status_for_ips(db: Session, ips) -> dict:
    """按 IP 集合增量回写：只重算这些 IP 的池行与标记。

    同一 IP 的 MAC 计数仍取该 IP 在清洗表里的全部真实 MAC，与全量回写口径一致；
    请求路径（选 MAC、入库审批、导入确认）用它避免全表扫描。
    """
    wanted = {str(ip).strip() for ip in (ips or ()) if str(ip or "").strip()}
    if not wanted:
        return {"pool_rows": 0, "linked": 0, "new_links": 0, "cleared_links": 0, "by_kind": {}}
    return _sync_pool_inbound_status(db, wanted)


def sync_pool_inbound_status_safely(db: Session, ips=None) -> tuple[dict, str]:
    """在保存点里回写：回写失败只回滚回写本身，不影响同一事务里已经完成的清洗或导入。

    ``ips`` 传入时按 IP 增量回写，不传则全量。返回 ``(统计, 失败原因)``；
    成功时失败原因为空字符串。
    """
    try:
        with db.begin_nested():
            stats = sync_pool_inbound_status_for_ips(db, ips) if ips else sync_pool_inbound_status(db)
        return stats, ""
    except Exception as exc:  # noqa: BLE001
        logger.warning("认领池比较结果回写失败: %s", exc)
        return {}, str(exc)[:500]
