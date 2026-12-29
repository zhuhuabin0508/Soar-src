"""资产分类目录：一级资产类型 + 二级细分类型。

认领、录入、导入和分类标签页共用。表为空时按当前固定清单补种，之后以维护结果为准。
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from app.models.asset_v7 import AssetCategory

# 一级编码固定，名称可在维护页改。细分类型按认领页现有选项种子。
CATEGORY_SEED: list[tuple[str, str, list[str]]] = [
    ("VM", "虚拟服务器", ["应用服务器", "数据库服务器", "中间件服务器", "其他"]),
    ("PHYSICAL", "实体服务器", ["存储备份服务器", "数据库服务器", "中间件服务器", "其他"]),
    ("SECURITY", "安全设备", [
        "防火墙", "数据库审计", "IDS/IPS", "上网行为管理（AC）", "VPN", "防病毒", "WAF", "安全网关",
        "数据脱敏", "网闸", "网页防篡改", "流量采集分析", "终端准入", "零信任", "探针", "资产发现",
        "漏洞扫描", "其他",
    ]),
    ("NETWORK", "网络设备", ["交换机", "路由设备", "网关", "其他"]),
    ("TERMINAL", "终端资产", ["信创", "非信创", "其他"]),
    ("STORAGE", "存储设备", ["视频存储", "业务存储", "云存储", "其他"]),
    ("PERIPHERAL", "办公外设", ["多功能一体机", "打印机", "复印机", "扫描仪", "传真机", "其他"]),
    ("IOT", "物联网设备", ["视频监控", "智能家居", "语音视频", "门禁系统", "工业控制", "防盗报警", "其他"]),
    ("UNKNOWN", "未知", ["未知"]),
]


def ensure_categories(db: Session) -> None:
    if db.query(AssetCategory.id).first() is not None:
        return
    for index, (code, name, children) in enumerate(CATEGORY_SEED, start=1):
        parent = AssetCategory(parent_id=None, code=code, name=name, sort_no=index, status="ACTIVE")
        db.add(parent)
        db.flush()
        for child_index, child_name in enumerate(children, start=1):
            db.add(AssetCategory(
                parent_id=parent.id, code=None, name=child_name, sort_no=child_index, status="ACTIVE",
            ))
    db.flush()


def category_tree(db: Session, *, active_only: bool = True) -> list[dict]:
    ensure_categories(db)
    rows = db.query(AssetCategory).order_by(AssetCategory.sort_no, AssetCategory.id).all()
    parents = [row for row in rows if row.parent_id is None]
    children: dict[int, list[AssetCategory]] = {}
    for row in rows:
        if row.parent_id is not None:
            children.setdefault(row.parent_id, []).append(row)
    tree = []
    for parent in parents:
        if active_only and parent.status != "ACTIVE":
            continue
        items = []
        for child in children.get(parent.id, []):
            if active_only and child.status != "ACTIVE":
                continue
            items.append({
                "id": child.id,
                "name": child.name,
                "sort_no": child.sort_no,
                "status": child.status,
            })
        tree.append({
            "id": parent.id,
            "code": parent.code,
            "name": parent.name,
            "sort_no": parent.sort_no,
            "status": parent.status,
            "children": items,
        })
    return tree


def category_name_map(db: Session) -> dict[str, list[str]]:
    """一级中文名 → 启用中的细分类型。导入模板和校验用。"""
    return {
        item["name"]: [child["name"] for child in item["children"]]
        for item in category_tree(db, active_only=True)
    }


def category_label_map(db: Session) -> dict[str, str]:
    """一级编码 → 当前名称。改名后总览和导入都按这里显示、识别。"""
    return {
        item["code"]: item["name"]
        for item in category_tree(db, active_only=False)
        if item.get("code")
    }


def assert_category_pair(db: Session, category_l1: str, category_l2: str | None) -> None:
    """细分类型必须是该资产类型下启用中的一项。没填细分类型时不拦。"""
    if not category_l2:
        return
    try:
        ensure_categories(db)
    except Exception:
        db.rollback()
        allowed = next((children for code, _name, children in CATEGORY_SEED if code == category_l1), [])
        if category_l2 not in allowed:
            raise ValueError("细分类型不在该资产类型下，请到分类标签中维护")
        return
    parent = (
        db.query(AssetCategory)
        .filter(AssetCategory.parent_id.is_(None), AssetCategory.code == category_l1, AssetCategory.status == "ACTIVE")
        .first()
    )
    if parent is None:
        raise ValueError("资产类别不合法")
    child = (
        db.query(AssetCategory)
        .filter(
            AssetCategory.parent_id == parent.id,
            AssetCategory.name == category_l2,
            AssetCategory.status == "ACTIVE",
        )
        .first()
    )
    if child is None:
        raise ValueError("细分类型不在该资产类型下，请到分类标签中维护")
