"""L4 LookupList 加载器与匹配。

- 进程缓存 + TTL（``LOOKUP_LIST_CACHE_TTL``，默认 30s） + 写接口主动失效；
- 多进程部署时其他 worker 最迟一个 TTL 周期后生效；
- 名单缺失/停用时 in_list / not_in_list 均返回 False（fail-closed，避免误匹配）。
"""
from __future__ import annotations

import ipaddress
import json
import logging
import os
import threading
import time
from typing import Any, Optional

logger = logging.getLogger(__name__)

_cache_lock = threading.Lock()
_cache: dict = {"built_at": 0.0, "lists": {}}
_cache_generation = 0


def _ttl() -> float:
    try:
        return float(os.getenv("LOOKUP_LIST_CACHE_TTL", "30"))
    except (TypeError, ValueError):
        return 30.0


def invalidate_lookup_cache(name: Optional[str] = None) -> None:
    """主动失效（写接口调用）；name 为空时清空全部。"""
    global _cache_generation
    with _cache_lock:
        _cache_generation += 1
        if name:
            _cache["lists"].pop(name, None)
            _cache["built_at"] = 0.0
        else:
            _cache["lists"] = {}
            _cache["built_at"] = 0.0


def _parse_values(raw: str) -> list[str]:
    try:
        values = json.loads(raw or "[]")
    except (TypeError, ValueError):
        values = []
    if not isinstance(values, list):
        return []
    return [str(v).strip() for v in values if str(v).strip()]


def _build_cache() -> dict:
    from app.database import SessionLocal
    from app.models.lookup_list import LookupList

    lists: dict[str, dict] = {}
    db = SessionLocal()
    try:
        rows = db.query(LookupList).filter(LookupList.enabled == 1).all()
        for row in rows:
            values = _parse_values(row.values)
            spec = {
                "name": row.name,
                "type": row.list_type or "string",
                "values": values,
                "lower_set": {v.lower() for v in values},
                "version": row.version,
            }
            if spec["type"] == "ip":
                nets = []
                for v in values:
                    try:
                        nets.append(ipaddress.ip_network(v, strict=False))
                    except ValueError:
                        continue
                spec["nets"] = nets
            lists[row.name] = spec
    except Exception:  # noqa: BLE001
        logger.exception("LookupList 加载失败，沿用旧缓存（如有）")
        with _cache_lock:
            return dict(_cache.get("lists") or {})
    finally:
        db.close()
    return lists


def _ensure_cache() -> dict:
    now = time.monotonic()
    with _cache_lock:
        lists = _cache.get("lists") or {}
        built_at = _cache.get("built_at") or 0.0
        # 以加载时间戳判断有效性：没有启用名单时（lists 为空）也要命中缓存，
        # 否则每条事件都会重建缓存并查库
        fresh = built_at > 0 and (now - built_at < _ttl())
        if fresh:
            return lists
    built = _build_cache()
    with _cache_lock:
        _cache["lists"] = built
        _cache["built_at"] = time.monotonic()
    return built


def get_spec(name: str) -> Optional[dict]:
    if not name:
        return None
    return _ensure_cache().get(str(name))


def list_specs() -> dict[str, dict]:
    return dict(_ensure_cache())


def _candidates(actual: Any) -> list[str]:
    if actual is None:
        return []
    if isinstance(actual, (list, tuple, set)):
        return [str(v).strip() for v in actual if str(v).strip()]
    text = str(actual).strip()
    if not text:
        return []
    if text.startswith("["):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                return [str(v).strip() for v in parsed if str(v).strip()]
        except (TypeError, ValueError):
            pass
    return [text]


def _match_one(value: str, spec: dict) -> bool:
    list_type = spec.get("type") or "string"
    if list_type == "ip":
        try:
            addr = ipaddress.ip_address(value)
        except ValueError:
            return False
        for net in spec.get("nets") or []:
            if addr.version == net.version and addr in net:
                return True
        return False
    if list_type == "domain":
        return value.lower() in spec.get("lower_set", set())
    return value in spec.get("values", [])


def contains(name: str, actual: Any) -> bool:
    """actual（单值/多值/JSON 数组字符串）是否命中名单。"""
    spec = get_spec(name)
    if not spec:
        return False
    return any(_match_one(v, spec) for v in _candidates(actual))


def match(actual: Any, name: str, negate: bool = False) -> bool:
    """in_list / not_in_list 判定；名单/字段不可用时一律 False（fail-closed）。"""
    spec = get_spec(name)
    if not spec:
        return False
    candidates = _candidates(actual)
    if not candidates:
        return False
    hit = any(_match_one(v, spec) for v in candidates)
    return (not hit) if negate else hit
