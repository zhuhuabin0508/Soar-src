"""统一资产 API 请求体。"""
from __future__ import annotations

from pydantic import BaseModel, Field


class ReconcileRequest(BaseModel):
    source_types: list[str] = Field(default_factory=list, description="限定来源类型，空=全部")
    device_ids: list[int] = Field(default_factory=list, description="限定设备，空=全部")
    dry_run: bool = Field(False, description="只统计不写库")
    deactivate_missing_links: bool = Field(
        False,
        description="仅全量主机清单/全量 Excel 成功后使用，否则勿开",
    )
    async_run: bool = Field(True, description="默认 Celery 异步；dry_run 时强制同步")