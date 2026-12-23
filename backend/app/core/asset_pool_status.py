"""认领池「已入库 / 未入库」状态的按批回写。

匹配口径（与台账唯一键同一套规则）：
- 非终端（主机、测绘 IP）：按 IP 对未退库台账。
- 终端：按 IP+MAC 对未退库台账；总览里已有同一 IP、MAC 还空着的待补全记录时，
  这条认领池记录对应到那条待补全记录，不另开一条认领。MAC 补全后按 IP+MAC 对上，显示已入库。
- 不同来源报到同一个匹配身份，算一条已入库：多条来源记录对应同一条台账记录。

状态在清洗或同步完成、导入确认、人工选定 MAC 之后按批回写到认领标记表
（``asset_discovery_marks.ledger_asset_id``）；打开页面时只读这张表，不逐条现算。
"""
from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.asset_cleaners import clean_mac
from app.models.asset_v7 import AssetDiscoveryMark
from app.models.department_asset import DepartmentAsset

logger = logging.getLogger(__name__)


def sync_pool_inbound_status(db: Session) -> dict:
    """按批回写认领池与台账的对应关系，返回统计。"""
    from app.api.v1.asset_v7 import _discovery_pool_subquery, is_terminal_category

    # 先把本次事务里对台账的修改（导入、选定 MAC 等）送到数据库，下面的查询才能读到最新值
    db.flush()
    pool = _discovery_pool_subquery()
    pool_rows = db.execute(
        select(
            pool.c.source_code, pool.c.source_table, pool.c.source_id,
            pool.c.ip, pool.c.mac, pool.c.asset_type,
        )
    ).all()

    # 台账索引：非终端按 IP；终端有 MAC 按 IP+MAC；终端 MAC 为空按 IP
    nonterminal_by_ip: dict[str, int] = {}
    terminal_by_ip_mac: dict[tuple[str, str], int] = {}
    terminal_empty_by_ip: dict[str, int] = {}
    lifecycle_by_id: dict[int, str] = {}
    for asset_id, ip, mac, category, lifecycle in db.query(
        DepartmentAsset.id, DepartmentAsset.ip, DepartmentAsset.mac,
        DepartmentAsset.category_l1, DepartmentAsset.lifecycle_status,
    ):
        lifecycle_by_id[asset_id] = lifecycle or ""
        # 只有已入库的台账记录才算「对上了」；还在审批中的记录保留认领登记时建立的对应关系，不参与自动匹配
        if lifecycle != "IN_USE" or not ip:
            continue
        if is_terminal_category(category):
            mac_norm = clean_mac(mac or "")
            if mac_norm:
                terminal_by_ip_mac.setdefault((ip, mac_norm), asset_id)
            else:
                terminal_empty_by_ip.setdefault(ip, asset_id)
        else:
            nonterminal_by_ip.setdefault(ip, asset_id)

    # 每条认领池记录应对应的台账记录
    targets: dict[str, tuple[int, str, str, str]] = {}
    for source_code, source_table, source_id, ip, mac, asset_type in pool_rows:
        if asset_type == "terminal":
            asset_id = terminal_by_ip_mac.get((ip, clean_mac(mac or "")))
            if asset_id is None:
                asset_id = terminal_empty_by_ip.get(ip)
        else:
            asset_id = nonterminal_by_ip.get(ip)
        if asset_id is not None:
            targets[f"{source_code}:{source_id}"] = (asset_id, source_code, source_table, source_id)

    stats = {"pool_rows": len(pool_rows), "linked": len(targets), "new_links": 0, "cleared_links": 0}
    existing = {mark.discovery_key: mark for mark in db.query(AssetDiscoveryMark).all()}
    for key, (asset_id, source_code, source_table, source_id) in targets.items():
        mark = existing.get(key)
        if mark is None:
            db.add(AssetDiscoveryMark(
                discovery_key=key,
                source_code=source_code,
                source_table=source_table,
                source_record_id=source_id,
                ledger_asset_id=asset_id,
                version=1,
            ))
            stats["new_links"] += 1
        elif mark.ledger_asset_id != asset_id:
            mark.ledger_asset_id = asset_id
            mark.version = int(mark.version or 1) + 1
            stats["new_links"] += 1
    # 已对应、但现在对不上的记录（台账记录被改了 IP / MAC，或已被删除）解除对应；
    # 台账记录已退库的保留对应关系，页面继续显示「已退库」；还在审批中的记录是认领登记时人工建立的对应，也保留
    for key, mark in existing.items():
        if mark.ledger_asset_id is None or key in targets:
            continue
        if lifecycle_by_id.get(mark.ledger_asset_id, "") not in ("OUT_OF_USE", "PENDING_INBOUND", "REJECTED"):
            mark.ledger_asset_id = None
            mark.registered_by = None
            mark.registered_at = None
            mark.version = int(mark.version or 1) + 1
            stats["cleared_links"] += 1
    db.flush()
    return stats


def sync_pool_inbound_status_safely(db: Session) -> tuple[dict, str]:
    """在保存点里回写：回写失败只回滚回写本身，不影响同一事务里已经完成的清洗或导入。

    返回 ``(统计, 失败原因)``；成功时失败原因为空字符串。
    """
    try:
        with db.begin_nested():
            stats = sync_pool_inbound_status(db)
        return stats, ""
    except Exception as exc:  # noqa: BLE001
        logger.warning("认领池已入库状态回写失败: %s", exc)
        return {}, str(exc)[:500]
