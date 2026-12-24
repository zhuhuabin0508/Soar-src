"""四张统一清洗公共表。

原始层仍保留各平台来源表。本模块只承接清洗后的公共层：
- std_asset_host：青藤主机、椒图主机、天擎终端
- std_asset_component：组件 / 软件
- std_asset_item：资产明细
- std_asset_surface：测绘 IP 与端口

唯一键一律 (source_code, source_id)。测绘 IP 不进主机表。
"""
from __future__ import annotations

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB

from app.core.timezone import beijing_now, to_beijing_iso
from app.database import Base


class StdAssetHost(Base):
    __tablename__ = "std_asset_host"
    __table_args__ = (
        UniqueConstraint("source_code", "source_id", name="uq_std_asset_host_source"),
        Index("ix_std_host_status", "status"),
        Index("ix_std_host_ip", "ip"),
        Index("ix_std_host_ip_mac", "ip", "mac"),
        Index("ix_std_host_os", "os_family"),
        Index("ix_std_host_type", "asset_type"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    source_code = Column(String(8), nullable=False)
    source_id = Column(String(160), nullable=False)
    device_id = Column(Integer, nullable=False)
    device_name = Column(String(255), nullable=False, default="")
    host_key = Column(String(128), nullable=False)
    asset_name = Column(String(512), nullable=False, default="")
    ip = Column(String(64), nullable=False, default="")
    ipv6 = Column(String(512), nullable=False, default="")
    ip_external = Column(String(64), nullable=False, default="")
    mac = Column(String(64), nullable=False, default="")
    os_family = Column(String(32), nullable=False, default="")
    os_version = Column(String(64), nullable=False, default="")
    os_raw = Column(Text, nullable=False, default="")
    biz_group = Column(String(255), nullable=False, default="")
    owner = Column(String(128), nullable=False, default="")
    status = Column(String(16), nullable=False, default="unknown")
    asset_type = Column(String(16), nullable=False)
    cpu_core = Column(Integer, nullable=True)
    cpu_model = Column(String(255), nullable=False, default="")
    memory_mb = Column(BigInteger, nullable=True)
    agent_version = Column(String(64), nullable=False, default="")
    extra = Column(JSONB, nullable=False, default=dict)
    batch_id = Column(BigInteger, nullable=True)
    updated_at = Column(DateTime, nullable=False, default=beijing_now, onupdate=beijing_now)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "source_code": self.source_code,
            "source_id": self.source_id,
            "device_id": self.device_id,
            "device_name": self.device_name or "",
            "host_key": self.host_key,
            "asset_name": self.asset_name or "",
            "ip": self.ip or "",
            "ipv6": self.ipv6 or "",
            "ip_external": self.ip_external or "",
            "mac": self.mac or "",
            "os_family": self.os_family or "",
            "os_version": self.os_version or "",
            "os_raw": self.os_raw or "",
            "biz_group": self.biz_group or "",
            "owner": self.owner or "",
            "status": self.status or "unknown",
            "asset_type": self.asset_type,
            "cpu_core": self.cpu_core,
            "cpu_model": self.cpu_model or "",
            "memory_mb": self.memory_mb,
            "agent_version": self.agent_version or "",
            "extra": self.extra or {},
            "batch_id": self.batch_id,
            "updated_at": to_beijing_iso(self.updated_at),
        }


class StdAssetComponent(Base):
    __tablename__ = "std_asset_component"
    __table_args__ = (
        UniqueConstraint("source_code", "source_id", name="uq_std_asset_component_source"),
        Index("ix_std_component_kind", "component_kind"),
        Index("ix_std_component_ip", "host_ip"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    source_code = Column(String(8), nullable=False)
    source_id = Column(String(160), nullable=False)
    device_id = Column(Integer, nullable=False)
    device_name = Column(String(255), nullable=False, default="")
    host_key = Column(String(128), nullable=False)
    host_ip = Column(String(64), nullable=False, default="")
    hostname = Column(String(255), nullable=False, default="")
    component_kind = Column(String(32), nullable=False)
    name = Column(String(512), nullable=False)
    name_norm = Column(String(512), nullable=False)
    version = Column(String(255), nullable=False, default="")
    version_norm = Column(String(255), nullable=False, default="")
    component_type = Column(String(64), nullable=False, default="")
    vendor = Column(String(255), nullable=False, default="")
    install_path = Column(String(1024), nullable=False, default="")
    port = Column(Integer, nullable=True)
    install_user = Column(String(128), nullable=False, default="")
    installed_at = Column(String(32), nullable=False, default="")
    extra = Column(JSONB, nullable=False, default=dict)
    batch_id = Column(BigInteger, nullable=True)
    updated_at = Column(DateTime, nullable=False, default=beijing_now, onupdate=beijing_now)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "source_code": self.source_code,
            "source_id": self.source_id,
            "device_id": self.device_id,
            "device_name": self.device_name or "",
            "host_key": self.host_key,
            "host_ip": self.host_ip or "",
            "hostname": self.hostname or "",
            "component_kind": self.component_kind,
            "name": self.name,
            "name_norm": self.name_norm,
            "version": self.version or "",
            "version_norm": self.version_norm or "",
            "component_type": self.component_type or "",
            "vendor": self.vendor or "",
            "install_path": self.install_path or "",
            "port": self.port,
            "install_user": self.install_user or "",
            "installed_at": self.installed_at or "",
            "extra": self.extra or {},
            "batch_id": self.batch_id,
            "updated_at": to_beijing_iso(self.updated_at),
        }


class StdAssetItem(Base):
    __tablename__ = "std_asset_item"
    __table_args__ = (
        UniqueConstraint("source_code", "source_id", name="uq_std_asset_item_source"),
        Index("ix_std_item_kind", "item_kind"),
        Index("ix_std_item_ip", "host_ip"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    source_code = Column(String(8), nullable=False)
    source_id = Column(String(160), nullable=False)
    device_id = Column(Integer, nullable=False)
    device_name = Column(String(255), nullable=False, default="")
    host_key = Column(String(128), nullable=False)
    host_ip = Column(String(64), nullable=False, default="")
    hostname = Column(String(255), nullable=False, default="")
    item_kind = Column(String(32), nullable=False)
    name = Column(String(512), nullable=False)
    name_norm = Column(String(512), nullable=False)
    version = Column(String(255), nullable=False, default="")
    version_norm = Column(String(255), nullable=False, default="")
    port = Column(Integer, nullable=True)
    protocol = Column(String(32), nullable=False, default="")
    path = Column(String(1024), nullable=False, default="")
    vendor = Column(String(255), nullable=False, default="")
    run_user = Column(String(128), nullable=False, default="")
    status = Column(String(128), nullable=False, default="")
    installed_at = Column(String(32), nullable=False, default="")
    payload = Column(JSONB, nullable=False, default=dict)
    batch_id = Column(BigInteger, nullable=True)
    updated_at = Column(DateTime, nullable=False, default=beijing_now, onupdate=beijing_now)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "source_code": self.source_code,
            "source_id": self.source_id,
            "device_id": self.device_id,
            "device_name": self.device_name or "",
            "host_key": self.host_key,
            "host_ip": self.host_ip or "",
            "hostname": self.hostname or "",
            "item_kind": self.item_kind,
            "name": self.name,
            "name_norm": self.name_norm,
            "version": self.version or "",
            "version_norm": self.version_norm or "",
            "port": self.port,
            "protocol": self.protocol or "",
            "path": self.path or "",
            "vendor": self.vendor or "",
            "run_user": self.run_user or "",
            "status": self.status or "",
            "installed_at": self.installed_at or "",
            "payload": self.payload or {},
            "batch_id": self.batch_id,
            "updated_at": to_beijing_iso(self.updated_at),
        }


class StdAssetSurface(Base):
    __tablename__ = "std_asset_surface"
    __table_args__ = (
        UniqueConstraint("source_code", "source_id", name="uq_std_asset_surface_source"),
        Index("ix_std_surface_ip", "ip"),
        Index("ix_std_surface_ip_mac", "ip", "mac"),
        Index("ix_std_surface_kind", "surface_kind"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    source_code = Column(String(8), nullable=False, default="FY")
    source_id = Column(String(200), nullable=False)
    device_id = Column(Integer, nullable=False)
    device_name = Column(String(255), nullable=False, default="")
    surface_kind = Column(String(16), nullable=False)
    ip = Column(String(64), nullable=False)
    ipv6 = Column(String(512), nullable=False, default="")
    mac = Column(String(64), nullable=False, default="")
    port = Column(Integer, nullable=True)
    protocol = Column(String(64), nullable=False, default="")
    domain = Column(String(255), nullable=False, default="")
    hostname = Column(String(255), nullable=False, default="")
    title = Column(Text, nullable=False, default="")
    server = Column(Text, nullable=False, default="")
    product = Column(JSONB, nullable=True)
    asset_name = Column(String(255), nullable=False, default="")
    company = Column(String(255), nullable=False, default="")
    business_app = Column(String(255), nullable=False, default="")
    owner = Column(String(128), nullable=False, default="")
    computer_room = Column(String(255), nullable=False, default="")
    state = Column(String(16), nullable=False, default="unknown")
    asset_level = Column(String(128), nullable=False, default="")
    is_honeypot = Column(Boolean, nullable=True)
    is_fraud = Column(Boolean, nullable=True)
    is_xc = Column(Integer, nullable=True)
    discover_way = Column(String(64), nullable=False, default="")
    last_seen_at = Column(String(32), nullable=False, default="")
    extra = Column(JSONB, nullable=False, default=dict)
    batch_id = Column(BigInteger, nullable=True)
    updated_at = Column(DateTime, nullable=False, default=beijing_now, onupdate=beijing_now)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "source_code": self.source_code,
            "source_id": self.source_id,
            "device_id": self.device_id,
            "device_name": self.device_name or "",
            "surface_kind": self.surface_kind,
            "ip": self.ip,
            "ipv6": self.ipv6 or "",
            "mac": self.mac or "",
            "port": self.port,
            "protocol": self.protocol or "",
            "domain": self.domain or "",
            "hostname": self.hostname or "",
            "title": self.title or "",
            "server": self.server or "",
            "product": self.product,
            "asset_name": self.asset_name or "",
            "company": self.company or "",
            "business_app": self.business_app or "",
            "owner": self.owner or "",
            "computer_room": self.computer_room or "",
            "state": self.state or "unknown",
            "asset_level": self.asset_level or "",
            "is_honeypot": self.is_honeypot,
            "is_fraud": self.is_fraud,
            "is_xc": self.is_xc,
            "discover_way": self.discover_way or "",
            "last_seen_at": self.last_seen_at or "",
            "extra": self.extra or {},
            "batch_id": self.batch_id,
            "updated_at": to_beijing_iso(self.updated_at),
        }
