"""统一资产：资产发现多来源归集后的业务主数据与来源关联。

与 Excel 台账 ``assets`` 隔离，仅反映云主机/裸金属/网络/EIP 与各安全平台同步数据。
"""
from __future__ import annotations

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import relationship

from app.core.timezone import beijing_now, to_beijing_iso
from app.core.unified_asset.constants import (
    UNIFIED_ASSET_KIND_LABELS,
    UNIFIED_ASSET_KINDS,
    UNIFIED_LINK_SOURCE_TYPES,
)
from app.database import Base

# 兼容旧代码：仍可从 models 引用常量
__all__ = (
    "UNIFIED_ASSET_KINDS",
    "UNIFIED_ASSET_KIND_LABELS",
    "UNIFIED_LINK_SOURCE_TYPES",
    "UnifiedAsset",
    "UnifiedAssetLink",
    "UnifiedAssetObservation",
)


class UnifiedAsset(Base):
    """跨来源去重后的统一资产主表。"""

    __tablename__ = "unified_assets"
    __table_args__ = (
        Index("ix_unified_assets_kind", "asset_kind"),
        Index("ix_unified_assets_ip", "primary_ip"),
        Index("ix_unified_assets_mac", "mac"),
        Index("ix_unified_assets_hostname", "name"),
        Index("ix_unified_assets_department", "department"),
        Index("ix_unified_assets_last_seen", "last_seen_at"),
        Index("ix_unified_assets_kind_ip", "asset_kind", "primary_ip"),
        Index("ix_unified_assets_kind_name", "asset_kind", "name"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    asset_kind = Column(String(32), nullable=False, default="host")
    name = Column(String(255), nullable=False, default="")
    primary_ip = Column(String(64), nullable=False, default="")
    ips = Column(JSONB, nullable=False, default=list)
    mac = Column(String(64), nullable=False, default="")

    os_type = Column(String(32), nullable=False, default="")
    os_name = Column(Text, nullable=False, default="")
    os_version = Column(String(255), nullable=False, default="")
    arch = Column(String(32), nullable=False, default="")

    status = Column(String(32), nullable=False, default="unknown")
    last_online_time = Column(String(32), nullable=False, default="")

    department = Column(String(255), nullable=False, default="")
    owner = Column(String(128), nullable=False, default="")
    business_group = Column(String(255), nullable=False, default="")
    location = Column(String(128), nullable=False, default="")
    agent_version = Column(String(255), nullable=False, default="")

    source_count = Column(Integer, nullable=False, default=0)

    first_seen_at = Column(DateTime, default=beijing_now)
    last_seen_at = Column(DateTime, default=beijing_now)
    attributes = Column(JSONB, nullable=False, default=dict)

    created_at = Column(DateTime, default=beijing_now)
    updated_at = Column(DateTime, default=beijing_now, onupdate=beijing_now)

    links = relationship(
        "UnifiedAssetLink",
        back_populates="asset",
        cascade="all, delete-orphan",
    )
    observations = relationship(
        "UnifiedAssetObservation",
        back_populates="asset",
        cascade="all, delete-orphan",
    )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "asset_kind": self.asset_kind or "",
            "asset_kind_label": UNIFIED_ASSET_KIND_LABELS.get(self.asset_kind or "", self.asset_kind or ""),
            "name": self.name or "",
            "primary_ip": self.primary_ip or "",
            "ips": list(self.ips or []),
            "mac": self.mac or "",
            "os_type": self.os_type or "",
            "os_name": self.os_name or "",
            "os_version": self.os_version or "",
            "arch": self.arch or "",
            "status": self.status or "unknown",
            "last_online_time": self.last_online_time or "",
            "department": self.department or "",
            "owner": self.owner or "",
            "business_group": self.business_group or "",
            "location": self.location or "",
            "agent_version": self.agent_version or "",
            "source_count": int(self.source_count or 0),
            "first_seen_at": to_beijing_iso(self.first_seen_at),
            "last_seen_at": to_beijing_iso(self.last_seen_at),
            "attributes": dict(self.attributes or {}),
            "created_at": to_beijing_iso(self.created_at),
            "updated_at": to_beijing_iso(self.updated_at),
        }


class UnifiedAssetLink(Base):
    """原始发现记录与统一资产的映射（一条原始行一条 link）。"""

    __tablename__ = "unified_asset_links"
    __table_args__ = (
        UniqueConstraint("source_type", "source_id", name="uq_unified_asset_links_source"),
        Index("ix_unified_asset_links_asset", "asset_id"),
        Index("ix_unified_asset_links_source_key", "source_key"),
        Index("ix_unified_asset_links_source_type", "source_type"),
        Index("ix_unified_asset_links_device", "device_id", "source_type"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    asset_id = Column(
        Integer,
        ForeignKey("unified_assets.id", ondelete="CASCADE"),
        nullable=False,
    )
    source_type = Column(String(32), nullable=False, default="")
    source_id = Column(String(160), nullable=False, default="")
    device_id = Column(Integer, nullable=False, default=0)
    device_name = Column(String(255), nullable=False, default="")
    source_key = Column(String(128), nullable=False, default="")

    match_method = Column(String(32), nullable=False, default="")
    match_confidence = Column(String(16), nullable=False, default="")
    match_note = Column(Text, nullable=False, default="")

    is_active = Column(Boolean, nullable=False, default=True)

    first_seen_at = Column(DateTime, default=beijing_now)
    last_seen_at = Column(DateTime, default=beijing_now)
    last_synced_at = Column(DateTime, nullable=True)

    raw_snapshot = Column(JSONB, nullable=False, default=dict)

    created_at = Column(DateTime, default=beijing_now)
    updated_at = Column(DateTime, default=beijing_now, onupdate=beijing_now)

    asset = relationship("UnifiedAsset", back_populates="links")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "asset_id": self.asset_id,
            "source_type": self.source_type or "",
            "source_id": self.source_id or "",
            "device_id": int(self.device_id or 0),
            "device_name": self.device_name or "",
            "source_key": self.source_key or "",
            "match_method": self.match_method or "",
            "match_confidence": self.match_confidence or "",
            "match_note": self.match_note or "",
            "is_active": bool(self.is_active),
            "first_seen_at": to_beijing_iso(self.first_seen_at),
            "last_seen_at": to_beijing_iso(self.last_seen_at),
            "last_synced_at": to_beijing_iso(self.last_synced_at),
            "raw_snapshot": dict(self.raw_snapshot or {}),
            "created_at": to_beijing_iso(self.created_at),
            "updated_at": to_beijing_iso(self.updated_at),
        }


class UnifiedAssetObservation(Base):
    """实时查询观测记录：留痕与缓存校验，不作为资产主数据。"""

    __tablename__ = "unified_asset_observations"
    __table_args__ = (
        Index(
            "ix_unified_asset_observations_asset",
            "asset_id",
            "module",
            "observed_at",
        ),
        Index("ix_unified_asset_observations_expires", "expires_at"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    asset_id = Column(
        Integer,
        ForeignKey("unified_assets.id", ondelete="CASCADE"),
        nullable=False,
    )
    module = Column(String(32), nullable=False, default="")
    source_type = Column(String(32), nullable=False, default="")
    device_id = Column(Integer, nullable=False, default=0)
    query_key = Column(String(255), nullable=False, default="")
    query_params = Column(JSONB, nullable=False, default=dict)
    observed_at = Column(DateTime, default=beijing_now)
    expires_at = Column(DateTime, nullable=True)
    item_count = Column(Integer, nullable=False, default=0)
    payload = Column(JSONB, nullable=False, default=dict)
    error = Column(Text, nullable=False, default="")
    created_at = Column(DateTime, default=beijing_now)

    asset = relationship("UnifiedAsset", back_populates="observations")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "asset_id": self.asset_id,
            "module": self.module or "",
            "source_type": self.source_type or "",
            "device_id": int(self.device_id or 0),
            "query_key": self.query_key or "",
            "query_params": dict(self.query_params or {}),
            "observed_at": to_beijing_iso(self.observed_at),
            "expires_at": to_beijing_iso(self.expires_at),
            "item_count": int(self.item_count or 0),
            "payload": dict(self.payload or {}),
            "error": self.error or "",
            "created_at": to_beijing_iso(self.created_at),
        }