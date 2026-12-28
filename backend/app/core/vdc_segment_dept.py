"""VDC 网段反查部门。

- 绑定：把 VDC 安全域网段（``network_segments.segment_type='VDC_SAFETY'``）对到组织架构节点。
  部门名称来自 VDC 原始行（``assets.type_code='vdc'`` 的 ``extra_fields`` 里的
  ``level3_unit`` / ``level2_unit``），和 ``org_nodes.name`` 精确相等才绑定。
- 反查：输入一个 IPv4，找出包含它的 VDC 安全域网段，取掩码最长的一条，给出它的部门。

不做模糊匹配，不猜部门：名称对不上、同名节点不止一个、同一网段对出多个部门，都不绑定。
"""
from __future__ import annotations

import ipaddress
from collections import defaultdict

from sqlalchemy.orm import Session

from app.core.data_scope import org_name_map
from app.models.asset import Asset
from app.models.asset_v7 import NetworkSegment
from app.models.org_node import OrgNode

VDC_SEGMENT_TYPE = "VDC_SAFETY"
# 部门写在 network_segments 的哪一列：VDC 网段只写 org_node_id，dept_node_id 留空
DEPT_COLUMN = "org_node_id"


def _active_name_index(db: Session, names: set[str]) -> dict[str, list[int]]:
    """启用节点里 name → 节点 id 列表；同名节点会出现多次。"""
    names = {name for name in names if name}
    if not names:
        return {}
    index: dict[str, list[int]] = defaultdict(list)
    for node_id, name in db.query(OrgNode.id, OrgNode.name).filter(
        OrgNode.status == "active", OrgNode.name.in_(names)
    ):
        index[name].append(int(node_id))
    return index


def _unit(row_extra: dict | None, key: str) -> str:
    value = (row_extra or {}).get(key)
    return str(value).strip() if value is not None and str(value).strip() else ""


def _row_dept(row_extra: dict | None, name_index: dict[str, list[int]]) -> int | None:
    """一行 VDC 原始数据的部门：先看三级单位，再看二级单位；一级单位不参与。

    三级单位名称在启用节点里一个都没有时，才去看二级单位；
    同名节点不止一个时不绑定，也不退到二级单位。
    """
    level3_ids = name_index.get(_unit(row_extra, "level3_unit"))
    if level3_ids:
        return level3_ids[0] if len(level3_ids) == 1 else None
    level2_ids = name_index.get(_unit(row_extra, "level2_unit"))
    if len(level2_ids or []) == 1:
        return level2_ids[0]
    return None


def bind_vdc_segments_to_org(db: Session) -> dict:
    """把还没有部门的 VDC 网段对到组织架构节点，写入 ``org_node_id``。

    - 只处理 ``org_node_id`` 为空的网段，已有绑定（含人工绑定）不覆盖；可以重复执行。
    - 一个网段的部门看这个 CIDR 下全部 VDC 原始行，不只是迁移时留下的那一行。
    - 同一 CIDR 的行只要出现多个不同三级单位，就不绑定（不管这些单位能不能对上组织架构）。
    - 同一 CIDR 对出多个不同部门时不绑定。
    返回统计，调用方负责提交事务。
    """
    all_count = db.query(NetworkSegment).filter(NetworkSegment.segment_type == VDC_SEGMENT_TYPE).count()
    segments = (
        db.query(NetworkSegment)
        .filter(
            NetworkSegment.segment_type == VDC_SEGMENT_TYPE,
            NetworkSegment.org_node_id.is_(None),
        )
        .order_by(NetworkSegment.id)
        .all()
    )
    stats = {
        "total": all_count,
        "already_bound": all_count - len(segments),
        "bound": 0,
        # 同一 CIDR 下出现了多个不同的三级单位
        "multi_unit": 0,
        # 三级单位相同、按二级单位对出来的部门不一致
        "multi_dept": 0,
        # 单位名称在启用节点里对不上，或同名节点不止一个
        "name_unmatched": 0,
        # VDC 原始数据里找不到这个 CIDR 的行
        "no_vdc_rows": 0,
    }
    if not segments:
        return stats

    vdc_rows = (
        db.query(Asset.identifier, Asset.extra_fields)
        .filter(Asset.type_code == "vdc", Asset.identifier.in_([segment.cidr for segment in segments]))
        .all()
    )
    rows_by_cidr: dict[str, list[dict | None]] = defaultdict(list)
    names: set[str] = set()
    for identifier, extra in vdc_rows:
        rows_by_cidr[identifier].append(extra)
        names.update({_unit(extra, "level3_unit"), _unit(extra, "level2_unit")})
    name_index = _active_name_index(db, names)

    for segment in segments:
        rows = rows_by_cidr.get(segment.cidr)
        if not rows:
            stats["no_vdc_rows"] += 1
            continue
        level3_units = {unit for unit in (_unit(extra, "level3_unit") for extra in rows) if unit}
        if len(level3_units) > 1:
            stats["multi_unit"] += 1
            continue
        dept_ids = {
            dept_id for dept_id in (_row_dept(extra, name_index) for extra in rows) if dept_id is not None
        }
        if not dept_ids:
            stats["name_unmatched"] += 1
        elif len(dept_ids) > 1:
            stats["multi_dept"] += 1
        else:
            setattr(segment, DEPT_COLUMN, dept_ids.pop())
            stats["bound"] += 1
    db.flush()
    return stats


def _parse_cidr(cidr: str) -> ipaddress.IPv4Network | None:
    try:
        network = ipaddress.ip_network(str(cidr).strip(), strict=False)
    except ValueError:
        return None
    return network if network.version == 4 else None


def load_vdc_index(db: Session) -> list[tuple[ipaddress.IPv4Network, NetworkSegment]]:
    """启用（``ACTIVE``）的 VDC 安全域网段，解析好后供批量反查重复使用。"""
    index = []
    for segment in db.query(NetworkSegment).filter(
        NetworkSegment.segment_type == VDC_SEGMENT_TYPE,
        NetworkSegment.status == "ACTIVE",
    ):
        network = _parse_cidr(segment.cidr)
        if network is not None:
            index.append((network, segment))
    return index


def _longest_segments(
    index: list[tuple[ipaddress.IPv4Network, NetworkSegment]], address: ipaddress.IPv4Address,
) -> list[NetworkSegment]:
    """包含这个 IP 的网段里掩码最长的一组；没有则返回空列表。"""
    best: list[NetworkSegment] = []
    best_prefix = -1
    for network, segment in index:
        if address not in network:
            continue
        if network.prefixlen > best_prefix:
            best, best_prefix = [segment], network.prefixlen
        elif network.prefixlen == best_prefix:
            best.append(segment)
    return best


def vdc_dept_id(db: Session, ip: str, index=None) -> int | None:
    """按 IPv4 反查 VDC 给出的部门（组织节点 id）；查不到网段或给不出唯一部门时返回 None。"""
    if index is None:
        index = load_vdc_index(db)
    return lookup_vdc_dept(db, ip, index=index)["org_node_id"]


def lookup_vdc_dept(db: Session, ip: str, *, index=None) -> dict:
    """按 IPv4 反查 VDC 网段和部门。

    只查启用（``ACTIVE``）的 VDC 安全域网段，IP 落在 CIDR 内才算命中。
    多条网段同时包含这个 IP 时取掩码最长的一组：
    - 这一组绑定的部门只有一个：返回这个部门。
    - 这一组都没有绑定部门：返回网段，部门为空。
    - 这一组绑定了不止一个部门：给不出部门，部门为空（``dept_status='multi_dept'``）。

    ``index`` 是 ``load_vdc_index`` 的结果，批量查询时传入可以避免重复加载网段。
    非法 IPv4 按未命中返回，不向调用方抛异常。
    """
    try:
        address = ipaddress.IPv4Address(str(ip).strip())
    except ValueError:
        return {
            "ip": str(ip or "").strip(),
            "matched": False,
            "segments": [],
            "org_node_id": None,
            "org_name": None,
            "dept_status": "miss",
        }
    best = _longest_segments(load_vdc_index(db) if index is None else index, address)
    result = {
        "ip": str(address),
        "matched": bool(best),
        "segments": [],
        "org_node_id": None,
        "org_name": None,
        "dept_status": "miss",
    }
    if not best:
        return result
    org_names = org_name_map(db, [segment.org_node_id for segment in best])
    result["segments"] = [
        {
            "id": segment.id,
            "cidr": segment.cidr,
            "segment_name": segment.segment_name,
            "org_node_id": segment.org_node_id,
            "org_name": org_names.get(int(segment.org_node_id)) if segment.org_node_id else None,
        }
        for segment in best
    ]
    dept_ids = {int(segment.org_node_id) for segment in best if segment.org_node_id is not None}
    if len(dept_ids) > 1:
        result["dept_status"] = "multi_dept"
    elif not dept_ids:
        result["dept_status"] = "empty"
    else:
        result["dept_status"] = "ok"
        result["org_node_id"] = dept_ids.pop()
        result["org_name"] = org_names.get(result["org_node_id"])
    return result
