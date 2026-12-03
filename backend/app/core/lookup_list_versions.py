"""L4 LookupList 版本快照与回滚。

- 创建/更新/回滚都会生成版本快照；
- 存量名单首次变更前自动补一条基线快照；
- 回滚只恢复类型/描述/名单值，保留当前名称（避免引用该名单的规则失效）。
"""
from __future__ import annotations

import json
import logging
from typing import Optional

from app.core.timezone import beijing_now
from app.models.lookup_list import LookupList, LookupListVersion

logger = logging.getLogger(__name__)

MAX_VERSIONS = 100


def _value_count(values: str) -> int:
    try:
        parsed = json.loads(values or "[]")
    except (TypeError, ValueError):
        return 0
    return len(parsed) if isinstance(parsed, list) else 0


def snapshot(
    db,
    row: LookupList,
    *,
    created_by: str = "",
    remark: str = "",
) -> Optional[LookupListVersion]:
    """为当前版本生成快照；同版本已存在时跳过。"""
    exists = (
        db.query(LookupListVersion.id)
        .filter(
            LookupListVersion.list_id == row.id,
            LookupListVersion.version_no == int(row.version or 1),
        )
        .first()
    )
    if exists is not None:
        return None
    version = LookupListVersion(
        list_id=row.id,
        version_no=int(row.version or 1),
        name=row.name,
        list_type=row.list_type,
        description=row.description,
        values=row.values,
        value_count=_value_count(row.values),
        remark=(remark or "")[:500],
        created_by=created_by or "",
    )
    db.add(version)
    _prune_old_versions(db, row.id)
    return version


def ensure_baseline(db, row: LookupList, *, created_by: str = "") -> None:
    """存量名单无任何快照时，为当前状态补一条基线。"""
    exists = (
        db.query(LookupListVersion.id)
        .filter(LookupListVersion.list_id == row.id)
        .first()
    )
    if exists is None:
        snapshot(db, row, created_by=created_by, remark="基线快照（存量名单自动补录）")


def rollback(
    db,
    row: LookupList,
    version_no: int,
    *,
    created_by: str = "",
    remark: str = "",
) -> Optional[LookupListVersion]:
    """回滚到指定版本：恢复值/类型/描述并生成新版本快照。"""
    ensure_baseline(db, row, created_by=created_by)
    target = (
        db.query(LookupListVersion)
        .filter(
            LookupListVersion.list_id == row.id,
            LookupListVersion.version_no == int(version_no),
        )
        .first()
    )
    if target is None:
        return None
    row.list_type = target.list_type
    row.description = target.description
    row.values = target.values
    row.version = int(row.version or 1) + 1
    row.updated_by = created_by or ""
    row.updated_at = beijing_now()
    db.flush()
    snapshot(
        db,
        row,
        created_by=created_by,
        remark=(remark or f"回滚至 v{version_no}")[:500],
    )
    return target


def _prune_old_versions(db, list_id: int) -> None:
    """只保留最近 MAX_VERSIONS 个版本，避免快照无限增长。"""
    total = (
        db.query(LookupListVersion.id)
        .filter(LookupListVersion.list_id == list_id)
        .count()
    )
    if total <= MAX_VERSIONS:
        return
    obsolete = (
        db.query(LookupListVersion.id)
        .filter(LookupListVersion.list_id == list_id)
        .order_by(LookupListVersion.version_no.asc())
        .limit(total - MAX_VERSIONS)
        .all()
    )
    for (vid,) in obsolete:
        db.query(LookupListVersion).filter(LookupListVersion.id == vid).delete(
            synchronize_session=False
        )
