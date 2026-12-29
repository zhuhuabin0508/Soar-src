"""安全防护状态：资产信息总览按 IP 对照主机/终端清洗表。

虚拟服务器、实体服务器算主机；终端资产、存储设备、办公外设、物联网设备算终端。
总览 IP 能在对应清洗记录里找到，记已安装；总览有、清洗表没有，记未安装。
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from app.models.department_asset import DepartmentAsset
from app.models.std_asset import StdAssetHost

HOST_CATEGORIES = ("VM", "PHYSICAL", "虚拟服务器", "实体服务器")
TERMINAL_CATEGORIES = (
    "TERMINAL", "STORAGE", "PERIPHERAL", "IOT",
    "终端资产", "存储设备", "办公外设", "物联网设备",
)


def split_asset_ips(raw: str | None) -> list[str]:
    text = str(raw or "").replace(";", ",")
    return [part.strip() for part in text.split(",") if part.strip()]


def cleaned_ip_set(db: Session, asset_type: str) -> set[str]:
    rows = (
        db.query(StdAssetHost.ip)
        .filter(StdAssetHost.asset_type == asset_type, StdAssetHost.ip != "")
        .all()
    )
    return {str(ip).strip() for (ip,) in rows if ip and str(ip).strip()}


def ip_matched(raw_ip: str | None, cleaned: set[str]) -> bool:
    return any(ip in cleaned for ip in split_asset_ips(raw_ip))


def protection_pair(raw_ip: str | None, host_ips: set[str], terminal_ips: set[str]) -> tuple[str, str, str, str]:
    host_on = ip_matched(raw_ip, host_ips)
    terminal_on = ip_matched(raw_ip, terminal_ips)
    return (
        "installed" if host_on else "uninstalled",
        "已安装" if host_on else "未安装",
        "installed" if terminal_on else "uninstalled",
        "已安装" if terminal_on else "未安装",
    )


def matched_asset_ids(db: Session, asset_type: str) -> list[int]:
    cleaned = cleaned_ip_set(db, asset_type)
    if not cleaned:
        return []
    rows = db.query(DepartmentAsset.id, DepartmentAsset.ip).all()
    return [int(asset_id) for asset_id, ip in rows if ip_matched(ip, cleaned)]
