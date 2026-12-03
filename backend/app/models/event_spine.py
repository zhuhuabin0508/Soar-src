"""L2 事件脊柱：原始事件持久化、状态、DLQ 与重放。"""
from sqlalchemy import Column, DateTime, Integer, String, Text

from app.core.timezone import beijing_now
from app.database import Base


class EventSpine(Base):
    __tablename__ = "event_spine"

    id = Column(Integer, primary_key=True, index=True)
    event_id = Column(String(64), unique=True, index=True, nullable=False, comment="原始事件稳定指纹")
    receiver_id = Column(Integer, nullable=True, index=True, comment="接收器 ID")
    device_id = Column(Integer, nullable=True, index=True, comment="设备 ID")
    source_type = Column(String(32), nullable=False, default="", comment="来源类型")
    source_ip = Column(String(64), nullable=False, default="", comment="来源 IP")
    transport = Column(String(32), nullable=False, default="", comment="传输方式")
    received_at = Column(DateTime, nullable=True, comment="接收时间")
    raw = Column(Text, nullable=False, default="", comment="原始 payload")
    meta = Column(Text, nullable=False, default="{}", comment="meta JSON")
    receiver = Column(Text, nullable=False, default="{}", comment="receiver JSON")
    # pending / processing / done / failed
    status = Column(String(16), nullable=False, default="pending", index=True)
    attempts = Column(Integer, nullable=False, default=0)
    error = Column(Text, nullable=True)
    # 与 app.core.timezone 约定一致：统一写北京时间 naive，避免 DB 时区（默认 UTC）
    # 与恢复线程 beijing_now() 超时比较产生 8 小时偏差
    created_at = Column(DateTime, default=beijing_now, index=True)
    updated_at = Column(DateTime, default=beijing_now, onupdate=beijing_now)
    processed_at = Column(DateTime, nullable=True)

    def __repr__(self) -> str:
        return f"<EventSpine id={self.id} status={self.status!r}>"
