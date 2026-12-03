#!/usr/bin/env python3
"""命令行归集：在已接入发现的库上执行 dry-run 或正式归集。

示例（Docker 后端容器内）::

    python scripts/reconcile_unified_assets_cli.py --dry-run
    python scripts/reconcile_unified_assets_cli.py
    python scripts/reconcile_unified_assets_cli.py --source-types tianqing_endpoint --dry-run
"""
from __future__ import annotations

import argparse
import json
import sys

from sqlalchemy import text

from app.database import SessionLocal, engine
from app.core.security import run_lightweight_migrations
import app.models  # noqa: F401
from app.database import Base
from app.core.unified_asset.reconcile import reconcile_unified_assets


def _ensure_schema() -> None:
    with engine.begin() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
    Base.metadata.create_all(bind=engine)
    run_lightweight_migrations(engine)


def main() -> int:
    parser = argparse.ArgumentParser(description="统一资产归集 CLI")
    parser.add_argument("--dry-run", action="store_true", help="只统计不写库")
    parser.add_argument(
        "--source-types",
        nargs="*",
        default=None,
        help="限定来源类型，默认全部",
    )
    parser.add_argument("--device-ids", nargs="*", type=int, default=None)
    parser.add_argument(
        "--deactivate-missing-links",
        action="store_true",
        help="全量快照对齐后失效缺失 link（慎用）",
    )
    args = parser.parse_args()

    _ensure_schema()
    db = SessionLocal()
    try:
        result = reconcile_unified_assets(
            db,
            source_types=args.source_types or None,
            device_ids=args.device_ids or None,
            trigger="cli",
            dry_run=args.dry_run,
            deactivate_missing_links=args.deactivate_missing_links,
            raise_on_error=not args.dry_run,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result.get("status") in ("success", "partial", "dry_run") else 1
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())