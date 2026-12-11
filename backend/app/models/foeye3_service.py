"""内网资产测绘（Foeye3）端口服务资产。

数据来源：``GET /v3/asset_search``（number/size 分页）。
- ``source_id = "{device_id}:{ip}:{port}:{protocol}"``；
- 产品指纹、地理信息、证书等复杂结构存 JSONB，未知字段落入 extra。
"""
from __future__ import annotations

import json

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB

from app.core.timezone import beijing_now, to_beijing_iso
from app.database import Base

# 列表页展示字段（顺序即列顺序）
FOEYE3_SERVICE_LIST_FIELDS = [
    "ip",
    "port",
    "protocol",
    "domain",
    "host",
    "title",
    "server",
    "product",
    "lastchecktime",
    "is_honeypot",
    "is_fraud",
]

# 全量字段（详情 / 导出口径）
FOEYE3_SERVICE_FIELDS = [
    "ip",
    "port",
    "protocol",
    "domain",
    "subdomain",
    "isdomain",
    "host",
    "jump_link",
    "title",
    "banner",
    "server",
    "lastchecktime",
    "cert",
    "product",
    "geoip",
    "asn",
    "certs",
    "dom",
    "rule_tags",
    "is_honeypot",
    "is_fraud",
    "is_xc",
]

FOEYE3_SERVICE_FIELD_LABELS = {
    "ip": "IP 地址",
    "port": "端口",
    "protocol": "协议",
    "domain": "域名",
    "subdomain": "子域名",
    "isdomain": "是否域名",
    "host": "主机名",
    "jump_link": "跳转链接",
    "title": "标题",
    "banner": "Banner",
    "server": "服务",
    "lastchecktime": "最后探测时间",
    "cert": "证书",
    "product": "产品指纹",
    "geoip": "地理信息",
    "asn": "ASN",
    "certs": "证书信息",
    "dom": "DOM 信息",
    "rule_tags": "规则标签",
    "is_honeypot": "蜜罐",
    "is_fraud": "欺诈",
    "is_xc": "信创",
}

FOEYE3_SERVICE_UPDATE_COLS = [
    *FOEYE3_SERVICE_FIELDS,
    "foeye3_device_name",
    "extra",
    "batch_id",
    "updated_at",
]


class Foeye3ServiceAsset(Base):
    """测绘端口服务（IP + 端口 + 协议唯一，来源平台用 foeye3_device_id 区分）。"""

    __tablename__ = "foeye3_services"
    __table_args__ = (UniqueConstraint("source_id", name="uq_foeye3_services_source"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    source_id = Column(String(200), nullable=False)
    foeye3_device_id = Column(Integer, nullable=False, default=0, index=True)
    foeye3_device_name = Column(String(255), nullable=False, default="")
    batch_id = Column(Integer, ForeignKey("govcloud_import_batches.id"), nullable=True, index=True)

    ip = Column(String(64), nullable=False, default="", index=True)
    port = Column(Integer, nullable=True, index=True)
    protocol = Column(String(64), nullable=False, default="")
    domain = Column(String(255), nullable=False, default="")
    subdomain = Column(String(255), nullable=False, default="")
    isdomain = Column(Boolean, nullable=True)
    host = Column(String(255), nullable=False, default="")
    jump_link = Column(Text, nullable=False, default="")
    title = Column(Text, nullable=False, default="")
    banner = Column(Text, nullable=False, default="")
    server = Column(Text, nullable=False, default="")
    lastchecktime = Column(String(32), nullable=False, default="")
    cert = Column(Text, nullable=False, default="")

    product = Column(JSONB, nullable=True)
    geoip = Column(JSONB, nullable=False, default=dict)
    asn = Column(JSONB, nullable=False, default=dict)
    certs = Column(JSONB, nullable=False, default=dict)
    dom = Column(JSONB, nullable=False, default=dict)
    rule_tags = Column(JSONB, nullable=True)

    is_honeypot = Column(Boolean, nullable=True)
    is_fraud = Column(Boolean, nullable=True)
    is_xc = Column(Integer, nullable=True)

    extra = Column(JSONB, nullable=False, default=dict)
    row_hash = Column(String(40), nullable=False, default="")

    created_at = Column(DateTime, default=beijing_now)
    updated_at = Column(DateTime, default=beijing_now, onupdate=beijing_now)

    def __repr__(self):
        return (
            f"<Foeye3ServiceAsset id={self.id} ip={self.ip!r} "
            f"port={self.port} proto={self.protocol!r}>"
        )

    def to_dict(self) -> dict:
        data = {
            "id": self.id,
            "source_id": self.source_id,
            "foeye3_device_id": self.foeye3_device_id,
            "foeye3_device_name": self.foeye3_device_name or "",
            "batch_id": self.batch_id,
            "created_at": to_beijing_iso(self.created_at),
            "updated_at": to_beijing_iso(self.updated_at),
        }
        for attr in FOEYE3_SERVICE_FIELDS:
            val = getattr(self, attr, None)
            if isinstance(val, (dict, list)):
                val = json.dumps(val, ensure_ascii=False)
            data[attr] = "" if val is None else val
        extra = dict(self.extra or {})
        for key, val in extra.items():
            if key not in data:
                data[key] = val
        return data
