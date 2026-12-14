# -*- coding: utf-8 -*-
"""紧急停止开关（kill switch）——自动化处置总闸。

- 开启后：新工作流/智能体不再执行，在途工作流在下一个节点检查点停止。
- 状态存 Redis（``soar:kill_switch`` = "1" 开 / "0" 关），带操作人/时间/原因。
- 开关操作写审计日志（action=kill_switch_on/off），可追溯。
"""
from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

_KEY = "soar:kill_switch"
_KEY_META = "soar:kill_switch:meta"


def _get_redis():
    try:
        from app.core.redis_client import get_redis

        return get_redis()
    except Exception as exc:  # noqa: BLE001
        logger.warning("紧急停止 Redis 不可用（降级放行）: %s", exc)
        return None


def is_kill_switch_on() -> bool:
    """返回开关是否开启。Redis 不可用时返回 False（放行，不阻断），但打 ERROR 日志。"""
    r = _get_redis()
    if r is None:
        logger.error("紧急停止状态不可用（Redis 不可用），按未开启放行（fail-open）")
        return False
    try:
        return r.get(_KEY) == "1"
    except Exception as exc:  # noqa: BLE001
        logger.error("紧急停止状态检查失败，按未开启放行（fail-open）: %s", exc)
        return False


def get_kill_switch_state() -> dict:
    """返回开关状态 + 元信息（供管理 API 展示）。degraded=True 表示 Redis 不可用/状态未知。"""
    r = _get_redis()
    on = False
    meta = {}
    degraded = False
    if r is None:
        degraded = True
    else:
        try:
            on = r.get(_KEY) == "1"
            raw = r.get(_KEY_META)
            if raw:
                import json

                meta = json.loads(raw)
        except Exception as exc:  # noqa: BLE001
            logger.error("紧急停止状态读取失败: %s", exc)
            degraded = True
    return {
        "enabled": on,
        "operator": meta.get("operator"),
        "operated_at": meta.get("at"),
        "reason": meta.get("reason"),
        "source": "redis",
        "degraded": degraded,
    }


def set_kill_switch(enabled: bool, operator: str, reason: str = "") -> dict:
    """开/关紧急停止。写 Redis + 元信息。"""
    r = _get_redis()
    if r is None:
        return {"ok": False, "error": "Redis 不可用"}
    try:
        import json

        from app.core.timezone import beijing_now_iso

        if enabled:
            r.set(_KEY, "1")
        else:
            r.delete(_KEY)
        meta = {
            "operator": operator,
            "at": beijing_now_iso(),
            "reason": reason or "",
        }
        r.set(_KEY_META, json.dumps(meta, ensure_ascii=False))
        return {"ok": True, "enabled": enabled}
    except Exception as exc:  # noqa: BLE001
        logger.error("紧急停止开关设置失败: %s", exc)
        return {"ok": False, "error": str(exc)}
