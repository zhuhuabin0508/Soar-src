"""统一资产：设备同步策略与归集运行历史。"""
from __future__ import annotations

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint

from sqlalchemy.dialects.postgresql import JSONB

from app.core.timezone import beijing_now, to_beijing_iso
from app.database import Base


class UnifiedAssetSyncPolicy(Base):
    """按设备 + 同步范围维护定时同步开关与周期。"""

    __tablename__ = "unified_asset_sync_policies"
    __table_args__ = (
        UniqueConstraint("device_id", "scope", name="uq_unified_asset_sync_device_scope"),
        Index("ix_unified_asset_sync_due", "enabled", "next_run_at"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    device_id = Column(Integer, ForeignKey("devices.id", ondelete="CASCADE"), nullable=False)
    scope = Column(String(32), nullable=False, default="")
    enabled = Column(Boolean, nullable=False, default=True)
    interval_minutes = Column(Integer, nullable=False, default=360)

    last_run_at = Column(DateTime, nullable=True)
    next_run_at = Column(DateTime, nullable=True)
    last_status = Column(String(32), nullable=False, default="")
    last_batch_id = Column(Integer, nullable=True)
    last_error = Column(Text, nullable=False, default="")

    created_at = Column(DateTime, default=beijing_now)
    updated_at = Column(DateTime, default=beijing_now, onupdate=beijing_now)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "device_id": self.device_id,
            "scope": self.scope or "",
            "enabled": bool(self.enabled),
            "interval_minutes": int(self.interval_minutes or 0),
            "last_run_at": to_beijing_iso(self.last_run_at),
            "next_run_at": to_beijing_iso(self.next_run_at),
            "last_status": self.last_status or "",
            "last_batch_id": self.last_batch_id,
            "last_error": self.last_error or "",
            "created_at": to_beijing_iso(self.created_at),
            "updated_at": to_beijing_iso(self.updated_at),
        }


class UnifiedAssetReconcileRun(Base):
    """一次归集任务的执行记录与统计。"""

    __tablename__ = "unified_asset_reconcile_runs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    trigger = Column(String(32), nullable=False, default="manual")
    status = Column(String(16), nullable=False, default="running")
    stats = Column(JSONB, nullable=False, default=dict)
    error = Column(Text, nullable=False, default="")
    started_at = Column(DateTime, default=beijing_now)
    finished_at = Column(DateTime, nullable=True)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "trigger": self.trigger or "",
            "status": self.status or "",
            "stats": dict(self.stats or {}),
            "error": self.error or "",
            "started_at": to_beijing_iso(self.started_at),
            "finished_at": to_beijing_iso(self.finished_at),
        }