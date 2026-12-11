"""查询条件配置层：把硬编码的过滤列收敛为可复用配置。

业务模块与智能体工具共用同一份配置，新增/调整字段时只改这里，
避免 API 与工具各写一套条件导致口径漂移。
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

from sqlalchemy import or_


@dataclass(frozen=True)
class KeywordFilter:
    """多列模糊匹配配置（OR 关系）。"""

    columns: tuple

    def apply(self, query, keyword: str | None):
        text = (keyword or "").strip()
        if not text:
            return query
        like = f"%{text}%"
        return query.filter(or_(*[column.ilike(like) for column in self.columns]))


@dataclass(frozen=True)
class ExactFilter:
    """字段名 → 模型列的精确匹配配置。"""

    columns: dict

    def apply(self, query, values: dict | None):
        for key, column in self.columns.items():
            value = (values or {}).get(key)
            text = "" if value is None else str(value).strip()
            if text:
                query = query.filter(column == text)
        return query


@lru_cache(maxsize=1)
def department_asset_keyword_filter() -> KeywordFilter:
    """部门资产台账的关键字检索列（API 与智能体工具共用）。"""
    from app.models.department_asset import DepartmentAsset

    return KeywordFilter(columns=(
        DepartmentAsset.system_name,
        DepartmentAsset.subsystem_name,
        DepartmentAsset.asset_name,
        DepartmentAsset.ip,
        DepartmentAsset.app_ops_owner,
        DepartmentAsset.security_owner,
        DepartmentAsset.app_ops_dept,
        DepartmentAsset.network_security_dept,
    ))


@lru_cache(maxsize=1)
def department_asset_exact_filter() -> ExactFilter:
    """部门资产台账的精确筛选列（智能体工具按环境/分类/云筛选）。"""
    from app.models.department_asset import DepartmentAsset

    return ExactFilter(columns={
        "deploy_env": DepartmentAsset.deploy_env,
        "category_l1": DepartmentAsset.category_l1,
        "category_l2": DepartmentAsset.category_l2,
        "cloud": DepartmentAsset.cloud,
    })
