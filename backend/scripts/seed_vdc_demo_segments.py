"""写入 IP 段配发联调用的 VDC 演示网段。

只处理 DEMO-VDC 标记的数据，可重复执行。CIDR 使用 10.255.250.0/24 起的空闲段，
不和现有 VDC 网段重叠。
"""
from __future__ import annotations

from app.database import SessionLocal
from app.models.asset import Asset
from app.models.asset_v7 import NetworkSegment
from app.models.org_node import OrgNode

DEMO_REMARK = "DEMO-VDC-20261225"
DEMO_ROWS = [
    {
        "cidr": "10.255.250.0/24",
        "name": "DEMO-VDC-BOUND",
        "org_name": "深圳市大数据资源管理中心",
        "level3": "深圳市大数据资源管理中心",
        "bind": True,
    },
    {
        "cidr": "10.255.251.0/24",
        "name": "DEMO-VDC-UNBOUND",
        "org_name": None,
        "level3": "办公室",
        "bind": False,
    },
    {
        "cidr": "10.255.252.0/24",
        "name": "DEMO-VDC-MANUAL",
        "org_name": None,
        "level3": "演示待维护单位",
        "bind": False,
    },
]


def _org_id(db, name: str) -> int:
    node = db.query(OrgNode).filter(OrgNode.status == "active", OrgNode.name == name).one()
    return int(node.id)


def seed() -> dict:
    db = SessionLocal()
    created = {"segments": 0, "vdc_rows": 0}
    try:
        for item in DEMO_ROWS:
            org_node_id = _org_id(db, item["org_name"]) if item["bind"] else None
            segment = (
                db.query(NetworkSegment)
                .filter(
                    NetworkSegment.segment_type == "VDC_SAFETY",
                    NetworkSegment.cidr == item["cidr"],
                )
                .first()
            )
            if segment is None:
                segment = NetworkSegment(
                    segment_name=item["name"],
                    segment_type="VDC_SAFETY",
                    cidr=item["cidr"],
                    status="ACTIVE",
                    source="MANUAL",
                    version=1,
                )
                db.add(segment)
                created["segments"] += 1
            segment.segment_name = item["name"]
            segment.org_node_id = org_node_id
            segment.status = "ACTIVE"
            segment.source = "MANUAL"
            segment.remark = DEMO_REMARK
            raw = (
                db.query(Asset)
                .filter(Asset.type_code == "vdc", Asset.identifier == item["cidr"])
                .first()
            )
            extra = {
                "level1_unit": "演示一级单位",
                "level2_unit": "演示二级单位",
                "level3_unit": item["level3"],
                "business_system": "演示业务系统",
                "cidr": item["cidr"],
                "demo": DEMO_REMARK,
            }
            if raw is None:
                db.add(Asset(
                    agent_id=0,
                    kb_id=0,
                    type_code="vdc",
                    identifier=item["cidr"],
                    identifier_type="custom",
                    name=item["name"],
                    extra_fields=extra,
                    source="manual",
                ))
                created["vdc_rows"] += 1
            else:
                raw.extra_fields = extra
                raw.name = item["name"]
        db.commit()
        return created
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


if __name__ == "__main__":
    print(seed())
