"""工具级限流/配额/熔断。

设计：
- 限流：Redis 滑动窗口计数（INCR + EXPIRE），每工具每分钟 N 次、超限拒绝。
- 熔断：连续失败达阈值（默认 5）→ 熔断 60 秒，期间直接拒绝；恢复后自动解锁。
- 全局限流（表级）与默认值：limit_per_minute=0 表示不限。
"""
import logging
import time

logger = logging.getLogger(__name__)

# 熔断阈值与窗口
CIRCUIT_BREAK_THRESHOLD = 5
_CIRCUIT_WINDOW_SEC = 60

# Redis key 前缀
_KEY_RATE = "tool:rate:"
_KEY_CIRCUIT = "tool:circuit:"


def _get_redis():
    try:
        from app.core.redis_client import get_redis

        return get_redis()
    except Exception as exc:  # noqa: BLE001
        logger.warning("限流 Redis 不可用（放行）: %s", exc)
        return None


def check_rate_limit(tool_name: str, user_id: int | None, limit_per_minute: int = 0) -> tuple[bool, str]:
    """检查限流。返回 (allow, reason)。limit_per_minute<=0 不限。"""
    if not limit_per_minute or limit_per_minute <= 0:
        return True, ""
    r = _get_redis()
    if r is None:
        return True, ""
    try:
        key = f"{_KEY_RATE}{tool_name}:{user_id or 0}:{int(time.time()) // 60}"
        count = r.incr(key)
        if count == 1:
            r.expire(key, 120)
        if count > limit_per_minute:
            logger.warning("工具 %s 触发限流: user=%s count=%s limit=%s",
                           tool_name, user_id, count, limit_per_minute)
            return False, f"工具 {tool_name} 已触发限流（每分钟 {limit_per_minute} 次），请稍后再试"
        return True, ""
    except Exception as exc:  # noqa: BLE001
        logger.warning("限流检查异常（放行）: %s", exc)
        return True, ""


def check_circuit_breaker(tool_name: str) -> tuple[bool, str]:
    """检查熔断。返回 (allow, reason)。"""
    r = _get_redis()
    if r is None:
        return True, ""
    try:
        key = f"{_KEY_CIRCUIT}{tool_name}"
        if r.get(key):
            return False, f"工具 {tool_name} 处于熔断状态（连续失败），请稍后再试"
        return True, ""
    except Exception as exc:  # noqa: BLE001
        logger.warning("熔断检查异常（放行）: %s", exc)
        return True, ""


def record_circuit_failure(tool_name: str) -> None:
    """记录一次失败；达到阈值开启熔断。"""
    r = _get_redis()
    if r is None:
        return
    try:
        key = f"{_KEY_CIRCUIT}{tool_name}"
        cur = r.get(key)
        if cur:
            return  # 已熔断
        pipe = r.pipeline()
        pipe.incr(f"{_KEY_CIRCUIT}{tool_name}:fail")
        pipe.expire(f"{_KEY_CIRCUIT}{tool_name}:fail", _CIRCUIT_WINDOW_SEC)
        cnt = pipe.execute()[0]
        if cnt >= CIRCUIT_BREAK_THRESHOLD:
            r.setex(key, _CIRCUIT_WINDOW_SEC, "1")
            logger.warning("工具 %s 连续失败 %d 次，触发熔断 %ss", tool_name, cnt, _CIRCUIT_WINDOW_SEC)
            _write_circuit_log(tool_name, cnt, _CIRCUIT_WINDOW_SEC)
    except Exception as exc:  # noqa: BLE001
        logger.warning("熔断记录异常: %s", exc)


def record_circuit_success(tool_name: str) -> None:
    """成功调用：清零失败计数（若未熔断）。"""
    r = _get_redis()
    if r is None:
        return
    try:
        key = f"{_KEY_CIRCUIT}{tool_name}"
        if r.get(key):
            return  # 已熔断，不自动清零（等窗口过期）
        r.delete(f"{_KEY_CIRCUIT}{tool_name}:fail")
    except Exception as exc:  # noqa: BLE001
        logger.warning("熔断清零异常: %s", exc)


def _write_circuit_log(tool_name: str, fail_count: int, break_seconds: int) -> None:
    """熔断触发时落库一条记录（供顶部状态卡展示明细）。"""
    try:
        from app.database import SessionLocal
        from app.models.tool_circuit_log import ToolCircuitLog

        db = SessionLocal()
        try:
            db.add(ToolCircuitLog(tool_name=tool_name, fail_count=fail_count,
                                  break_seconds=break_seconds))
            db.commit()
        finally:
            db.close()
    except Exception as exc:  # noqa: BLE001
        logger.warning("熔断日志落库失败: %s", exc)
