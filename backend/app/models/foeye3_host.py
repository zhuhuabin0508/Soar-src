"""内网资产测绘（Foeye3）IP 资产。

数据来源：``GET /v3/assets``（number/size 分页）。
- 每台测绘平台对应资产发现「内网资产测绘」下的一张数据表卡片；
- ``source_id = "{device_id}:{ip}"``，多台测绘平台数据同表唯一；
- 组件指纹、风险摘要等复杂结构存 JSONB，接口新增未知字段落入 extra。
"""
from __future__ import annotations

import json

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB

from app.core.timezone import beijing_now, to_beijing_iso
from app.database import Base

# 列表页展示字段（顺序即列顺序）
FOEYE3_HOST_LIST_FIELDS = [
    "ip",
    "state_label",
    "asset_level",
    "name",
    "mac",
    "city",
    "province",
    "company",
    "business_app",
    "username",
    "computer_room",
    "hostname",
    "website_title",
    "port_size",
    "add_way",
]

# 全量字段（导出口径）；列表接口不返回下面的重字段
FOEYE3_HOST_FIELDS = [
    "ip",
    "state",
    "state_label",
    "asset_level",
    "name",
    "mac",
    "city",
    "province",
    "company",
    "business_app",
    "username",
    "computer_room",
    "hostname",
    "website_title",
    "port_size",
    "add_way",
    "is_honeypot",
    "is_fraud",
    "is_xc",
    "custom_fields",
]

# 重字段：组件指纹与风险摘要体积较大，仅详情与导出返回
FOEYE3_HOST_HEAVY_FIELDS = ["rule_infos", "threat_status"]

# 导出字段：列表字段 + 重字段
FOEYE3_HOST_EXPORT_FIELDS = [*FOEYE3_HOST_FIELDS, *FOEYE3_HOST_HEAVY_FIELDS]

FOEYE3_HOST_FIELD_LABELS = {
    "ip": "IP 地址",
    "state": "在线状态值",
    "state_label": "在线状态",
    "asset_level": "资产等级",
    "name": "资产名称",
    "mac": "MAC 地址",
    "city": "城市",
    "province": "省份",
    "company": "管理单元",
    "business_app": "业务系统",
    "username": "负责人",
    "computer_room": "机房",
    "hostname": "主机名",
    "website_title": "网站标题",
    "port_size": "端口数",
    "add_way": "发现方式",
    "is_honeypot": "蜜罐",
    "is_fraud": "欺诈",
    "is_xc": "信创",
    "custom_fields": "自定义字段",
    "rule_infos": "组件指纹",
    "threat_status": "风险摘要",
}

FOEYE3_HOST_UPDATE_COLS = [
    *FOEYE3_HOST_FIELDS,
    *FOEYE3_HOST_HEAVY_FIELDS,
    "foeye3_device_name",
    "extra",
    "batch_id",
    "updated_at",
]

STATE_LABELS = {1: "在线", 0: "离线"}


class Foeye3HostAsset(Base):
    """测绘 IP 资产（一个 IP 一行，来源平台用 foeye3_device_id 区分）。"""

    __tablename__ = "foeye3_hosts"
    __table_args__ = (UniqueConstraint("source_id", name="uq_foeye3_hosts_source"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    source_id = Column(String(160), nullable=False)
    foeye3_device_id = Column(Integer, nullable=False, default=0, index=True)
    foeye3_device_name = Column(String(255), nullable=False, default="")
    batch_id = Column(Integer, ForeignKey("govcloud_import_batches.id"), nullable=True, index=True)

    ip = Column(String(64), nullable=False, default="", index=True)
    state = Column(Integer, nullable=True)
    state_label = Column(String(16), nullable=False, default="")
    asset_level = Column(String(128), nullable=False, default="")
    name = Column(String(255), nullable=False, default="")
    mac = Column(String(64), nullable=False, default="")
    city = Column(String(64), nullable=False, default="")
    province = Column(String(64), nullable=False, default="")
    company = Column(String(255), nullable=False, default="")
    business_app = Column(String(255), nullable=False, default="")
    username = Column(String(128), nullable=False, default="")
    computer_room = Column(String(255), nullable=False, default="")
    hostname = Column(String(255), nullable=False, default="")
    website_title = Column(Text, nullable=False, default="")
    port_size = Column(Integer, nullable=True)
    add_way = Column(String(64), nullable=False, default="")
    is_honeypot = Column(Boolean, nullable=True)
    is_fraud = Column(Boolean, nullable=True)
    is_xc = Column(Integer, nullable=True)

    # 复杂结构：组件指纹 / 风险摘要 / 自定义字段
    custom_fields = Column(JSONB, nullable=False, default=dict)
    rule_infos = Column(JSONB, nullable=False, default=list)
    threat_status = Column(JSONB, nullable=False, default=dict)
    # 接口未知字段兜底
    extra = Column(JSONB, nullable=False, default=dict)

    # 内容指纹：增量同步跳过未变化行
    row_hash = Column(String(40), nullable=False, default="")

    created_at = Column(DateTime, default=beijing_now)
    updated_at = Column(DateTime, default=beijing_now, onupdate=beijing_now)

    def __repr__(self):
        return f"<Foeye3HostAsset id={self.id} ip={self.ip!r} device={self.foeye3_device_id}>"

    def to_dict(self, include_heavy: bool = False) -> dict:
        data = {
            "id": self.id,
            "source_id": self.source_id,
            "foeye3_device_id": self.foeye3_device_id,
            "foeye3_device_name": self.foeye3_device_name or "",
            "batch_id": self.batch_id,
            "created_at": to_beijing_iso(self.created_at),
            "updated_at": to_beijing_iso(self.updated_at),
        }
        fields = [*FOEYE3_HOST_FIELDS, *FOEYE3_HOST_HEAVY_FIELDS] if include_heavy else FOEYE3_HOST_FIELDS
        for attr in fields:
            val = getattr(self, attr, None)
            if isinstance(val, (dict, list)):
                val = json.dumps(val, ensure_ascii=False)
            data[attr] = "" if val is None else val
        extra = dict(self.extra or {})
        for key, val in extra.items():
            if key not in data:
                data[key] = val
        return data

    def to_dict_with_details(self) -> dict:
        """详情口径：包含组件指纹与风险摘要。"""
        return self.to_dict(include_heavy=True)
