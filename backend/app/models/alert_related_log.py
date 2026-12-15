"""告警关联日志（XDR 告警详情/原始日志证据）。

XDR 推送的 syslog 只带 logIds，日志正文需要联动 XDR OpenAPI
（``/api/xdr/v1/alerts/getAlertInfo``）主动拉取后落库，供告警详情、
智能体研判和事后取证使用。
"""
from sqlalchemy import BigInteger, Column, DateTime, ForeignKey, String, Text, UniqueConstraint

from app.core.timezone import beijing_now
from app.database import Base


class AlertRelatedLog(Base):
    __tablename__ = "alert_related_logs"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    alert_id = Column(
        BigInteger,
        ForeignKey("alert_events.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="告警 ID",
    )
    alert_uuid = Column(String(128), default="", index=True, comment="告警 uuid")
    log_id = Column(String(255), default="", index=True, comment="XDR 日志 ID（无日志时为空）")
    log_type = Column(String(32), default="xdr_alert_detail", comment="日志类型")
    payload = Column(Text, default="{}", comment="日志/告警详情 JSON")
    fetched_at = Column(DateTime, default=beijing_now, comment="拉取时间")

    __table_args__ = (
        UniqueConstraint("alert_id", "log_id", name="uq_alert_related_log"),
    )

    def __repr__(self) -> str:
        return f"<AlertRelatedLog alert={self.alert_id} log_id={self.log_id!r}>"
