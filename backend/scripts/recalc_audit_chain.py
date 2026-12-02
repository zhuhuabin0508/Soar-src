# -*- coding: utf-8 -*-
"""本地 dev 库：强制全量重算 audit_logs 审计链（含旧格式记录）"""
from app.database import SessionLocal
from app.models.audit_log import AuditLog
from app.core.audit_chain import compute_chain_hash, verify_chain

db = SessionLocal()
rows = db.query(AuditLog).order_by(AuditLog.id.asc()).all()
print(f"审计总数: {len(rows)}")

prev = None
updated = 0
for r in rows:
    rec = {
        "id": r.id, "user_id": r.user_id, "username": r.username,
        "action": r.action, "resource_type": r.resource_type,
        "resource_id": r.resource_id, "detail": r.detail,
        "ip_address": r.ip_address, "result": r.result,
        "created_at": r.created_at,
    }
    new_hash = compute_chain_hash(prev, rec)
    r.prev_hash = prev
    r.chain_hash = new_hash
    updated += 1
    prev = new_hash

db.commit()
print(f"强制重算更新: {updated} 条")

# 验证
rows2 = db.query(AuditLog).order_by(AuditLog.id.asc()).all()
recs = [
    {
        "id": r.id, "user_id": r.user_id, "username": r.username,
        "action": r.action, "resource_type": r.resource_type,
        "resource_id": r.resource_id, "detail": r.detail,
        "ip_address": r.ip_address, "result": r.result,
        "created_at": r.created_at,
    }
    for r in rows2
]
v = verify_chain(recs)
print(f"verify_chain: {v}")
if v["valid"]:
    print("[OK] 审计链完整（重算后 verify_chain 通过）")
else:
    print(f"[FAIL] 链仍断于 {v['broken_at']}")
