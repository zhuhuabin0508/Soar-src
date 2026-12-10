"""统一资产 API 请求体。"""
from __future__ import annotations

from pydantic import BaseModel, Field, field_validator

from app.core.unified_asset.constants import UNIFIED_LINK_SOURCE_TYPES


class ReconcileRequest(BaseModel):
    source_types: list[str] = Field(default_factory=list, description="限定来源类型，空=全部")
    device_ids: list[int] = Field(default_factory=list, description="限定设备，空=全部，最多 200")

    @field_validator("source_types")
    @classmethod
    def _valid_source_types(cls, values: list[str]) -> list[str]:
        allowed = frozenset(UNIFIED_LINK_SOURCE_TYPES)
        bad = [v for v in values if v.strip() not in allowed]
        if bad:
            raise ValueError(f"不支持的 source_types: {bad}")
        return [v.strip() for v in values if v.strip()]

    @field_validator("device_ids")
    @classmethod
    def _limit_device_ids(cls, values: list[int]) -> list[int]:
        if len(values) > 200:
            raise ValueError("device_ids 最多 200 个")
        return list(dict.fromkeys(values))
    dry_run: bool = Field(False, description="只统计不写库")
    deactivate_missing_links: bool = Field(
        False,
        description="仅全量主机清单/全量 Excel 成功后使用，否则勿开",
    )
    async_run: bool = Field(True, description="默认 Celery 异步；dry_run 时强制同步")