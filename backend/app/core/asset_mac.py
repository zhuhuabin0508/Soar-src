"""台账 MAC 候选与补全。

只查清洗主机表 ``std_asset_host``（一行一个来源，不按 IP 合并），不调平台 API。

规则：
- 一个 IP 下只有一个 MAC：直接补上。
- 有多个 MAC：先只看在线记录，在线记录里只有一个 MAC 就用这个。
- 在线仍有多个 MAC，或全部离线且 MAC 不同：不自动挑，标成「待选定」，由人在详情里选。
- 台账里已有 MAC 的记录不动（导入时人填的值优先）。

后续同步（清洗完成后）见 ``refresh_ledger_mac``：
- 人已经选定过，且当初那条来源还在：总览 MAC 跟着这条来源更新。
- 当初那条来源没了，或 MAC 又冲突了：标成待重选，不自动改成另一个 MAC。
- 这个 IP 后来只剩一个 MAC：按新的 MAC 更新总览。终端自动补上的 MAC 例外，不自动改。
"""
from __future__ import annotations

import logging
from collections import defaultdict

from sqlalchemy.orm import Session

from app.models.department_asset import DepartmentAsset
from app.models.std_asset import StdAssetHost

logger = logging.getLogger(__name__)

# 候选 MAC 的在线状态（清洗主机表 status 列的取值）
ONLINE = "online"

SOURCE_NAMES = {"QT": "青藤", "JT": "椒图", "TQ": "天擎", "FY": "测绘"}

# mac_status 取值：AUTO_FILLED 按规则补上、SELECTED 人已选定、PENDING_SELECT 待选定、RESELECT 待重选
RESELECT = "RESELECT"


class MacConflict(Exception):
    """终端选定的 IP+MAC 在台账里已经有了。"""


def is_terminal_asset(asset: DepartmentAsset) -> bool:
    from app.api.v1.asset_v7 import is_terminal_category

    return is_terminal_category(asset.category_l1)


def _candidate_from_row(row) -> dict:
    from app.core.asset_cleaners import clean_mac

    return {
        "source_code": row.source_code,
        "source_name": SOURCE_NAMES.get(row.source_code, row.source_code),
        "source_id": row.source_id,
        "asset_name": row.asset_name or "",
        "mac": clean_mac(row.mac),
        "status": row.status or "unknown",
        "asset_type": row.asset_type,
    }


def mac_candidates(db: Session, ip: str) -> list[dict]:
    """清洗主机表里这个 IP 下所有带 MAC 的记录（一行一个来源，不区分主机 / 终端）。

    MAC 按统一格式比较（大小写、分隔符归一）。
    """
    rows = (
        db.query(StdAssetHost)
        .filter(StdAssetHost.ip == ip, StdAssetHost.mac != "")
        .order_by(StdAssetHost.id)
        .all()
    )
    return [_candidate_from_row(row) for row in rows]


def decide_mac(candidates: list[dict]) -> tuple[str, str | None]:
    """返回 ``(结果, MAC)``：``none`` 没有候选，``single`` 可以直接用，``ambiguous`` 不能自动挑。"""
    macs = list(dict.fromkeys(item["mac"] for item in candidates if item["mac"]))
    if not macs:
        return "none", None
    if len(macs) == 1:
        return "single", macs[0]
    online = list(dict.fromkeys(item["mac"] for item in candidates if item["status"] == ONLINE and item["mac"]))
    if len(online) == 1:
        return "single", online[0]
    return "ambiguous", None


def _source_of(candidates: list[dict], mac: str) -> dict:
    item = next((c for c in candidates if c["mac"] == mac), None)
    if item is None:
        return {}
    return {"source_code": item["source_code"], "source_id": item["source_id"], "asset_name": item["asset_name"]}


def apply_mac(asset: DepartmentAsset, mac: str, source: dict, *, mode: str) -> None:
    """把选定的 MAC 写到台账记录上，并记下依据的来源编号。``mode`` 是 ``AUTO``（按规则补上）或 ``MANUAL``（人工选定）。"""
    asset.mac = mac
    extra = dict(asset.extra_fields or {})
    extra.pop("mac_pending", None)
    extra.pop("mac_candidate_count", None)
    extra["mac_status"] = "AUTO_FILLED" if mode == "AUTO" else "SELECTED"
    extra["mac_mode"] = mode
    extra["mac_source"] = source
    asset.extra_fields = extra


def backfill_ledger_mac(db: Session, assets: list[DepartmentAsset]) -> dict:
    """导入确认后按这一批资产批量补 MAC，返回统计。只处理台账里还没有 MAC 的记录。"""
    stats = {"auto_filled": 0, "pending_select": 0, "no_candidate": 0}
    for asset in assets:
        if asset.mac or not asset.ip:
            continue
        candidates = mac_candidates(db, asset.ip)
        result, mac = decide_mac(candidates)
        if result == "single":
            apply_mac(asset, mac, _source_of(candidates, mac), mode="AUTO")
            stats["auto_filled"] += 1
        elif result == "ambiguous":
            extra = dict(asset.extra_fields or {})
            extra["mac_status"] = "PENDING_SELECT"
            extra["mac_candidate_count"] = len(dict.fromkeys(c["mac"] for c in candidates))
            if is_terminal_asset(asset):
                extra["mac_pending"] = True
            asset.extra_fields = extra
            stats["pending_select"] += 1
        else:
            stats["no_candidate"] += 1
    return stats


def backfill_ledger_mac_safely(db: Session, assets: list[DepartmentAsset]) -> tuple[dict, str]:
    """在保存点里导入后补 MAC：失败只回滚补 MAC 本身，不影响同一事务里已经写入的资产。"""
    try:
        with db.begin_nested():
            stats = backfill_ledger_mac(db, assets)
        return stats, ""
    except Exception as exc:  # noqa: BLE001
        logger.warning("导入后补 MAC 失败: %s", exc)
        return {}, str(exc)[:500]


def select_ledger_mac(db: Session, asset: DepartmentAsset, mac: str, *, mode: str = "MANUAL") -> dict:
    """人工选定 MAC：候选必须来自清洗主机表里同一 IP 的记录。返回写入选定值的依据来源。

    终端选定的 IP+MAC 如果台账里已经有了，抛出 MacConflict。
    """
    from app.core.asset_cleaners import clean_mac
    from app.api.v1.asset_v7 import find_ledger_conflict

    mac = clean_mac(mac)
    if not mac:
        raise ValueError("MAC 格式不合法")
    candidates = mac_candidates(db, asset.ip)
    if mac not in {c["mac"] for c in candidates}:
        raise ValueError("所选 MAC 不在该 IP 的候选记录里")
    if is_terminal_asset(asset):
        conflict = find_ledger_conflict(db, ip=asset.ip, category_l1="TERMINAL", mac=mac, exclude_id=asset.id)
        if conflict is not None:
            raise MacConflict(f"该终端 IP+MAC 已在台账中存在（{conflict.asset_code or conflict.id}）")
    apply_mac(asset, mac, _source_of(candidates, mac), mode=mode)
    return _source_of(candidates, mac)


def _mark_reselect(asset: DepartmentAsset, reason: str) -> None:
    """标成待重选：保留当前 MAC，不自动改成另一个 MAC，等人工重新选定。"""
    extra = dict(asset.extra_fields or {})
    extra["mac_status"] = RESELECT
    extra["mac_reselect_reason"] = reason
    asset.extra_fields = extra


def _restore_status(asset: DepartmentAsset, status: str) -> None:
    """待重选解除后恢复状态（冲突消失或来源回来了）。"""
    extra = dict(asset.extra_fields or {})
    if extra.get("mac_status") == RESELECT:
        extra["mac_status"] = status
        extra.pop("mac_reselect_reason", None)
        asset.extra_fields = extra


def refresh_ledger_mac(db: Session, assets: list[DepartmentAsset] | None = None) -> dict:
    """后续同步：按清洗主机表的最新结果更新台账 MAC（第 8 步）。

    - 人已经选定过（``mac_mode=MANUAL``，记下依据的来源编号），当初那条来源还在：
      总览 MAC 跟着这条来源更新（含待重选记录：来源回来后自动恢复选定状态）。
    - 当初那条来源没了，或跟着更新会撞台账唯一键（MAC 又冲突）：
      标成待重选，不自动改成另一个 MAC。
    - 没有人工选定的记录（MAC 为空或按规则补上的），这个 IP 后来只剩一个 MAC：
      按新的 MAC 更新总览；终端例外：自动补上的 MAC 不再自动改，要改只能人工选定。
      又有多个 MAC 冲突时不自动挑，非终端已有值标待重选。
    - 导入 / 人工填写的 MAC（没有 ``mac_mode`` 标记）不动。

    ``assets`` 不传时处理全部未退库、有 IP 的台账记录；按 IP 批量查清洗主机表，
    不按行循环全表。返回统计。
    """
    from app.api.v1.asset_v7 import find_ledger_conflict
    from app.core.asset_cleaners import clean_mac

    stats = {"checked": 0, "followed": 0, "auto_updated": 0, "reselect": 0,
             "pending_select": 0, "kept": 0}
    if assets is None:
        assets = (
            db.query(DepartmentAsset)
            .filter(
                DepartmentAsset.lifecycle_status != "OUT_OF_USE",
                DepartmentAsset.ip.isnot(None),
                DepartmentAsset.ip != "",
            )
            .all()
        )
    ips = sorted({a.ip for a in assets if a.ip})
    rows = db.query(StdAssetHost).filter(StdAssetHost.ip.in_(ips)).all() if ips else []
    by_ip: dict[str, list] = defaultdict(list)
    by_key: dict[tuple, object] = {}
    for row in rows:
        by_ip[row.ip].append(row)
        by_key[(row.source_code, row.source_id)] = row
    candidates_by_ip = {
        ip: [_candidate_from_row(r) for r in rs if clean_mac(r.mac)]
        for ip, rs in by_ip.items()
    }

    for asset in assets:
        if not asset.ip:
            continue
        stats["checked"] += 1
        extra = dict(asset.extra_fields or {})
        mode = extra.get("mac_mode")
        source = extra.get("mac_source") or {}

        # 1) 人已经选定过：跟着当初那条来源更新；来源没了标待重选
        if mode == "MANUAL" and source.get("source_code") and source.get("source_id"):
            row = by_key.get((source["source_code"], source["source_id"]))
            if row is None or not clean_mac(row.mac):
                _mark_reselect(asset, "选定的来源记录已不在清洗主机表或没有 MAC")
                stats["reselect"] += 1
                continue
            new_mac = clean_mac(row.mac)
            if new_mac == clean_mac(asset.mac or ""):
                _restore_status(asset, "SELECTED")
                stats["kept"] += 1
                continue
            if is_terminal_asset(asset):
                conflict = find_ledger_conflict(
                    db, ip=asset.ip, category_l1="TERMINAL", mac=new_mac, exclude_id=asset.id,
                )
                if conflict is not None:
                    _mark_reselect(asset, "来源 MAC 又与台账里另一条终端记录冲突")
                    stats["reselect"] += 1
                    continue
            asset.mac = new_mac
            extra["mac_status"] = "SELECTED"
            extra.pop("mac_reselect_reason", None)
            extra["mac_source"] = {
                "source_code": row.source_code,
                "source_id": row.source_id,
                "asset_name": row.asset_name or "",
            }
            asset.extra_fields = extra
            stats["followed"] += 1
            continue

        # 导入 / 人工填写的 MAC（没有 mac_mode）不动；人工选定但没记来源的也不动
        if asset.mac and mode is None:
            stats["kept"] += 1
            continue
        if mode == "MANUAL":
            stats["kept"] += 1
            continue

        # 终端已经有 MAC（按规则补上的）：终端按 IP+MAC 识别，补上之后不跟着同步改成另一个 MAC，
        # 要换只能在详情里人工选定（选定后按上面第 1 条跟着来源）
        if is_terminal_asset(asset) and asset.mac:
            _restore_status(asset, "AUTO_FILLED")
            stats["kept"] += 1
            continue

        # 2) 没有人工选定：这个 IP 后来只剩一个 MAC 就按新的更新（终端仅限还没有 MAC 的）
        candidates = candidates_by_ip.get(asset.ip, [])
        result, mac = decide_mac(candidates)
        if result == "single":
            if clean_mac(asset.mac or "") == mac:
                _restore_status(asset, "AUTO_FILLED")
                stats["kept"] += 1
                continue
            if is_terminal_asset(asset):
                conflict = find_ledger_conflict(
                    db, ip=asset.ip, category_l1="TERMINAL", mac=mac, exclude_id=asset.id,
                )
                if conflict is not None:
                    _mark_reselect(asset, "按新 MAC 更新会与台账里另一条终端记录冲突")
                    stats["reselect"] += 1
                    continue
            apply_mac(asset, mac, _source_of(candidates, mac), mode="AUTO")
            stats["auto_updated"] += 1
            continue
        if result == "ambiguous":
            if not asset.mac:
                extra["mac_status"] = "PENDING_SELECT"
                extra["mac_candidate_count"] = len(dict.fromkeys(c["mac"] for c in candidates))
                if is_terminal_asset(asset):
                    extra["mac_pending"] = True
                asset.extra_fields = extra
                stats["pending_select"] += 1
            else:
                # MAC 又冲突了：已有值不自动改成另一个 MAC，标待重选
                _mark_reselect(asset, "该 IP 又出现多个 MAC 冲突")
                stats["reselect"] += 1
            continue
        # 没有候选：保持现状
        stats["kept"] += 1
    db.flush()
    return stats


def refresh_ledger_mac_safely(db: Session, assets: list[DepartmentAsset] | None = None) -> tuple[dict, str]:
    """在保存点里做后续同步的 MAC 更新：失败只回滚更新本身，不影响清洗或导入结果。"""
    try:
        with db.begin_nested():
            stats = refresh_ledger_mac(db, assets)
        return stats, ""
    except Exception as exc:  # noqa: BLE001
        logger.warning("台账 MAC 后续同步失败: %s", exc)
        return {}, str(exc)[:500]
