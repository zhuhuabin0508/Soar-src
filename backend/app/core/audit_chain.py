"""审计链防篡改：追加式日志 + SHA-256 链式 + 完整性校验。

设计：
- 每条审计日志写入时，取其前一条的 chain_hash 作为 prev_hash，
  计算当前 chain_hash = SHA-256(prev_hash + 规范化记录内容)。
- 任何一条被修改（内容/哈希被篡改），后续所有链校验失败。
- 关键操作（工具执行/审批/删除/权限变更）可额外做 Ed25519 签名（可选增强，
  本实现先做 SHA-256 链，签名层留接口）。
"""
import hashlib
import json
import logging

logger = logging.getLogger(__name__)


def _canonical_record(rec: dict) -> str:
    """规范化审计记录为待哈希字符串（字段顺序稳定，保证可复现）。"""
    return json.dumps(
        {
            "id": rec.get("id"),
            "user_id": rec.get("user_id"),
            "username": rec.get("username"),
            "action": rec.get("action"),
            "resource_type": rec.get("resource_type"),
            "resource_id": rec.get("resource_id"),
            "detail": rec.get("detail"),
            "ip_address": rec.get("ip_address"),
            "result": rec.get("result"),
            "created_at": rec.get("created_at"),
        },
        sort_keys=True,
        ensure_ascii=False,
        default=str,
    )


def compute_chain_hash(prev_hash: str | None, rec: dict) -> str:
    """计算当前记录的链哈希。"""
    payload = _canonical_record(rec)
    if prev_hash:
        payload = prev_hash + "\n" + payload
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def verify_chain(rows: list[dict]) -> dict:
    """校验整条审计链。

    Args:
        rows: 按 id 升序的审计记录列表（含 prev_hash/chain_hash 字段）。

    Returns:
        {"valid": bool, "broken_at": int|None, "checked": int, "total": int}
    """
    prev = None
    total = len(rows)
    for i, rec in enumerate(rows):
        expected = compute_chain_hash(prev, rec)
        actual = rec.get("chain_hash")
        if actual != expected:
            return {
                "valid": False,
                "broken_at": rec.get("id"),
                "checked": i + 1,
                "total": total,
            }
        prev = rec.get("chain_hash")
    return {"valid": True, "broken_at": None, "checked": total, "total": total}
