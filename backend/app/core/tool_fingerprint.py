"""工具描述投毒扫描 + 指纹固定（防 Rug Pull）。

设计：
1. 工具每次「保存/审批」时，对 code / http_config / parameters_schema / description
   计算 SHA-256 指纹并存库（tool.fingerprint）。
2. 加载工具执行时（load_tool_function），重新计算当前指纹与库中比对：
   - 一致 → 正常执行
   - 不一致 → 工具被改动过（可能投毒），视为 poisoned：
     - 返回校验失败，由上层决定：拦截执行（安全模式）或告警降级
   - 库中无指纹（存量工具从未批准）→ 告警报「未批准」，不拦截（避免破坏存量）
"""
import hashlib
import json
import logging

logger = logging.getLogger(__name__)

# 指纹校验失败时是否拦截执行（默认拦截，防投毒）
# 存量工具（无指纹）不拦截，仅告警。
BLOCK_ON_POISON = True


def compute_fingerprint(tool) -> str:
    """计算工具指纹：内容（code/http_config/schema/description/tool_type）的 SHA-256。

    注意：enabled/status/mcp_exposed 等运营开关不参与指纹，
    避免反复开关暴露导致误报「投毒」。
    """
    payload = {
        "name": getattr(tool, "name", ""),
        "tool_type": getattr(tool, "tool_type", "code") or "code",
        "description": getattr(tool, "description", "") or "",
        "code": getattr(tool, "code", "") or "",
        "http_config": getattr(tool, "http_config", None),
        "parameters_schema": getattr(tool, "parameters_schema", None),
        "category": getattr(tool, "category", None),
        "tags": getattr(tool, "tags", None),
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def verify_fingerprint(tool) -> dict:
    """校验工具指纹。

    Returns:
        {
            "ok": bool,            # 是否可执行
            "stored": str|None,    # 库中指纹
            "current": str,        # 当前指纹
            "poisoned": bool,      # 是否被改动（指纹不一致）
            "approved": bool,      # 是否已批准（有指纹）
            "action": str,         # allow / block / warn
        }
    """
    current = compute_fingerprint(tool)
    stored = getattr(tool, "fingerprint", None) or None
    if not stored:
        # 存量工具从未批准：告警不拦截
        logger.warning("工具 %s 未批准（无指纹），首次运行，建议审批后固定指纹", getattr(tool, "name", ""))
        return {
            "ok": True, "stored": stored, "current": current,
            "poisoned": False, "approved": False, "action": "warn",
        }
    if stored == current:
        return {
            "ok": True, "stored": stored, "current": current,
            "poisoned": False, "approved": True, "action": "allow",
        }
    # 指纹不一致 → 投毒
    logger.error("工具 %s 指纹不一致（疑似投毒/被改动）：stored=%s current=%s",
                 getattr(tool, "name", ""), stored[:12], current[:12])
    return {
        "ok": not BLOCK_ON_POISON, "stored": stored, "current": current,
        "poisoned": True, "approved": True,
        "action": "block" if BLOCK_ON_POISON else "warn",
    }
