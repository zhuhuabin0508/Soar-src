"""总览展示用的 IPv6。

匹配、唯一键、补 MAC 仍然只用 IPv4。这里只按台账 IPv4 从清洗表取出 IPv6 给人看。
抓不到就留空，不编造，也不把 IPv6 写回台账。
"""
from __future__ import annotations

from collections import defaultdict

from sqlalchemy.orm import Session

from app.core.asset_cleaners import clean_ipv6, clean_mac
from app.models.department_asset import DepartmentAsset
from app.models.std_asset import StdAssetHost, StdAssetSurface


def _is_terminal(asset: DepartmentAsset) -> bool:
    from app.api.v1.asset_v7 import is_terminal_category

    return is_terminal_category(asset.category_l1)


def _join_ipv6(values: list[str]) -> str:
    kept: list[str] = []
    seen: set[str] = set()
    for raw in values:
        for token in clean_ipv6(raw).split(","):
            if token and token not in seen:
                seen.add(token)
                kept.append(token)
    return ",".join(kept)[:512]


def ledger_ipv6_map(db: Session, assets: list[DepartmentAsset]) -> dict[int, str]:
    """台账资产 id → 展示用 IPv6。

    非终端、测绘对上的记录：按 IPv4 取清洗主机表和测绘 IP 行里的 IPv6。
    终端已经有 MAC：按 IPv4+MAC 取，避免同一 IP 下别的终端的 IPv6 串过来。
    终端 MAC 还空着：仍按 IPv4 取。
    """
    result = {int(asset.id): "" for asset in assets}
    ips = sorted({str(asset.ip).strip() for asset in assets if asset.ip})
    if not ips:
        return result

    by_ip: dict[str, list[tuple[str, str]]] = defaultdict(list)
    host_rows = (
        db.query(StdAssetHost.ip, StdAssetHost.mac, StdAssetHost.ipv6)
        .filter(StdAssetHost.ip.in_(ips), StdAssetHost.ipv6 != "")
        .all()
    )
    surface_rows = (
        db.query(StdAssetSurface.ip, StdAssetSurface.mac, StdAssetSurface.ipv6)
        .filter(
            StdAssetSurface.ip.in_(ips),
            StdAssetSurface.surface_kind == "ip",
            StdAssetSurface.ipv6 != "",
        )
        .all()
    )
    for ip, mac, ipv6 in list(host_rows) + list(surface_rows):
        by_ip[str(ip)].append((clean_mac(mac) or "", ipv6 or ""))

    for asset in assets:
        ip = str(asset.ip or "").strip()
        rows = by_ip.get(ip) or []
        mac = clean_mac(asset.mac) or ""
        if _is_terminal(asset) and mac:
            rows = [item for item in rows if item[0] == mac]
        result[int(asset.id)] = _join_ipv6([ipv6 for _, ipv6 in rows])
    return result
