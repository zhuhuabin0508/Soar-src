"""总览 IPv6 的读取规则。

匹配、唯一键、补 MAC 仍然只用 IPv4。这里按台账 IPv4 从清洗主机表、测绘 IP 行取出 IPv6。
抓不到就留空，不编造。

总览页面的 IPv6 读台账自己的 ``ipv6`` 字段，不在打开页面时现查清洗表；
这个规则只在启动迁移里回填一次时使用。
"""
from __future__ import annotations

from collections import defaultdict

from sqlalchemy.orm import Session

from app.core.asset_cleaners import clean_ipv6, clean_mac
from app.models.department_asset import DepartmentAsset
from app.models.std_asset import StdAssetHost, StdAssetSurface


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

    台账已有 MAC：按 IPv4+MAC 取，避免同一 IP 下别的 MAC 的 IPv6 串过来。
    台账 MAC 还空着：这个 IP 在清洗表里只有一种 IPv6 时才取，多种就留空，不编造。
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
        if mac:
            rows = [item for item in rows if item[0] == mac]
        else:
            distinct = {clean_ipv6(ipv6) for _, ipv6 in rows if clean_ipv6(ipv6)}
            if len(distinct) != 1:
                rows = []
        result[int(asset.id)] = _join_ipv6([ipv6 for _, ipv6 in rows])
    return result
