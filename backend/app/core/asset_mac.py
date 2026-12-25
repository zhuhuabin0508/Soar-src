"""台账 MAC 的人工选定。

查清洗主机表 ``std_asset_host`` 和测绘 IP 行 ``std_asset_surface``（一行一个来源，不按 IP 合并），不调平台 API。

台账的 MAC 不再由系统自动补：
- 导入确认后、入库确认通过后、清洗完成后都不会自动写 MAC。
- 总览里 MAC 空着的记录，等对应的待认领记录认领、审批通过后再补进去。
- 人在总览里仍然可以在这里选定 MAC（``select_ledger_mac``）；人工选定只是改台账自己的值，
  不能代替认领写入。
"""
from __future__ import annotations

import logging

from sqlalchemy.orm import Session

from app.models.department_asset import DepartmentAsset
from app.models.std_asset import StdAssetHost, StdAssetSurface

logger = logging.getLogger(__name__)

SOURCE_NAMES = {"QT": "青藤", "JT": "椒图", "TQ": "天擎", "FY": "测绘"}


class MacConflict(Exception):
    """选定的 IP+MAC 在台账里已经有了。"""


def _candidate_from_row(row) -> dict:
    from app.core.asset_cleaners import clean_mac

    return {
        "source_code": row.source_code,
        "source_name": SOURCE_NAMES.get(row.source_code, row.source_code),
        "source_id": row.source_id,
        "asset_name": row.asset_name or getattr(row, "hostname", "") or "",
        "mac": clean_mac(row.mac),
        "status": getattr(row, "status", None) or getattr(row, "state", None) or "unknown",
        "asset_type": getattr(row, "asset_type", None) or "ip",
    }


def mac_candidates(db: Session, ip: str) -> list[dict]:
    """清洗主机表和测绘 IP 行里这个 IP 下所有带真实 MAC 的记录（一行一个来源）。

    MAC 按统一格式比较（大小写、分隔符归一）。测绘端口行不算候选。
    """
    hosts = (
        db.query(StdAssetHost)
        .filter(StdAssetHost.ip == ip, StdAssetHost.mac != "")
        .order_by(StdAssetHost.id)
        .all()
    )
    surfaces = (
        db.query(StdAssetSurface)
        .filter(
            StdAssetSurface.ip == ip,
            StdAssetSurface.surface_kind == "ip",
            StdAssetSurface.mac != "",
        )
        .order_by(StdAssetSurface.id)
        .all()
    )
    items = []
    for row in list(hosts) + list(surfaces):
        item = _candidate_from_row(row)
        if item["mac"]:
            items.append(item)
    return items


def _source_of(candidates: list[dict], mac: str) -> dict:
    item = next((c for c in candidates if c["mac"] == mac), None)
    if item is None:
        return {}
    return {"source_code": item["source_code"], "source_id": item["source_id"], "asset_name": item["asset_name"]}


def select_ledger_mac(db: Session, asset: DepartmentAsset, mac: str, *, mode: str = "MANUAL") -> dict:
    """人工选定 MAC：候选必须来自清洗主机表或测绘 IP 行里同一 IP 的记录。返回写入选定值的依据来源。

    选定的 IP+MAC 不能和台账里同一部门下的另一条记录重复。
    """
    from app.core.asset_cleaners import clean_mac
    from app.api.v1.asset_v7 import find_ledger_conflict

    mac = clean_mac(mac)
    if not mac:
        raise ValueError("MAC 格式不合法")
    candidates = mac_candidates(db, asset.ip)
    if mac not in {c["mac"] for c in candidates}:
        raise ValueError("所选 MAC 不在该 IP 的候选记录里")
    conflict = find_ledger_conflict(db, ip=asset.ip, org_node_id=asset.org_node_id, mac=mac, exclude_id=asset.id)
    if conflict is not None:
        raise MacConflict(f"该所属部门下此 IP + MAC 已在台账中存在（{conflict.asset_code or conflict.id}）")
    asset.mac = mac
    extra = dict(asset.extra_fields or {})
    extra.pop("mac_pending", None)
    extra.pop("mac_candidate_count", None)
    extra["mac_status"] = "SELECTED"
    extra["mac_mode"] = mode
    extra["mac_source"] = _source_of(candidates, mac)
    asset.extra_fields = extra
    return _source_of(candidates, mac)
