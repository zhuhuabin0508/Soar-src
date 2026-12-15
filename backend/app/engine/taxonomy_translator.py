"""层级分类字典翻译。

用于把厂商推送的数字分类编码翻译为中文名称（如深信服 XDR 的
威胁大类/威胁类型/威胁子类型）。字典文件位于 ``app/data/<dictionary>.json``，
键由策略 ``threat_taxonomy.key_sources`` 从原始报文取值后按分隔符拼接；
文件更新后按 mtime 自动重载，无需重启。
"""
import json
import logging
import threading
import time
from pathlib import Path
from typing import Any

from app.engine.strategy_loader import get_path

logger = logging.getLogger(__name__)

_DATA_DIR = Path(__file__).resolve().parent.parent / "data"
_cache: dict[str, tuple[float, dict]] = {}
_lock = threading.Lock()
# 字典文件缺失时限制告警频率，避免每条告警都刷 warning
_missing_warn_at: dict[str, float] = {}
_MISSING_WARN_INTERVAL = 60.0


def _load(dictionary: str) -> dict:
    """加载并缓存分类字典（按文件 mtime 失效）。"""
    path = _DATA_DIR / f"{dictionary}.json"
    try:
        mtime = path.stat().st_mtime
    except OSError:
        now = time.monotonic()
        if now - _missing_warn_at.get(dictionary, 0.0) >= _MISSING_WARN_INTERVAL:
            _missing_warn_at[dictionary] = now
            logger.warning("分类字典不存在: %s", path)
        return {}
    with _lock:
        cached = _cache.get(dictionary)
        if cached and cached[0] == mtime:
            return cached[1]
    try:
        with path.open(encoding="utf-8") as f:
            table = json.load(f)
    except (OSError, ValueError) as exc:
        # 按 mtime 缓存失败结果，避免同一坏文件被每条告警重复读取并刷日志
        with _lock:
            _cache[dictionary] = (mtime, {})
        logger.warning("分类字典加载失败: %s (%s)", path, exc)
        return {}
    if not isinstance(table, dict):
        with _lock:
            _cache[dictionary] = (mtime, {})
        logger.warning("分类字典格式错误（期望 object）: %s", path)
        return {}
    with _lock:
        _cache[dictionary] = (mtime, table)
    return table


def translate_threat_taxonomy(fields: dict[str, Any], spec: dict, context: dict) -> int:
    """按策略 ``threat_taxonomy`` 配置翻译分类字段。

    Args:
        fields: 已映射的目标字段 dict（就地修改）。
        spec: 策略配置，例如::

            {
              "dictionary": "xdr_alert_rule_taxonomy",
              "key_sources": ["data.alertRuleId", "data.name"],
              "key_separator": "|",
              "class_field": "threat_class",
              "type_field": "threat_type",
              "sub_type_field": "threat_sub_type"
            }

        context: 整条原始报文（用于按点分路径取值）。

    Returns:
        实际翻译的字段数；字典未命中返回 0（保留原始数字编码）。
    """
    if not spec:
        return 0
    dictionary = str(spec.get("dictionary") or "")
    key_sources = spec.get("key_sources") or []
    if not dictionary or not key_sources:
        return 0

    separator = str(spec.get("key_separator") or "|")
    parts = []
    for source in key_sources:
        value = get_path(context, source)
        parts.append("" if value is None else str(value))
    key = separator.join(parts)

    entry = _load(dictionary).get(key)
    if not isinstance(entry, dict):
        logger.debug("分类字典未命中: %s key=%r", dictionary, key)
        return 0

    translated = 0
    for name in ("class", "type", "sub_type"):
        target = str(spec.get(f"{name}_field") or "")
        value = entry.get(name)
        if target and value:
            fields[target] = value
            translated += 1
    return translated
