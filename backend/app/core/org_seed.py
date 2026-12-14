"""组织树初始化种子。

首次启动时创建默认根节点，并把已有 admin 用户挂到根节点、开启全量范围。
使用 ``SystemConfig`` 标记只执行一次，避免覆盖管理员后续手动调整。
"""
import logging

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.models.org_node import OrgNode
from app.models.role import Role
from app.models.system_config import SystemConfig
from app.models.user import User

logger = logging.getLogger(__name__)


def ensure_default_org_root(db: Session) -> OrgNode:
    """确保组织树存在唯一根节点，并完成一次性的 admin 归属初始化。"""
    root = (
        db.query(OrgNode)
        .filter(OrgNode.parent_id.is_(None))
        .order_by(OrgNode.id)
        .first()
    )
    if root is None:
        root = OrgNode(
            parent_id=None,
            name="根节点",
            code="ROOT",
            status="active",
            sort_order=0,
        )
        db.add(root)
        db.flush()
        logger.info("已创建组织树默认根节点: id=%s", root.id)

    seeded_key = "org.root_seeded"
    seeded = (
        db.query(SystemConfig)
        .filter(SystemConfig.key == seeded_key)
        .first()
    )
    if seeded is None:
        admin_role_ids = [
            role.id for role in db.query(Role).filter(Role.name == "admin").all()
        ]
        admin_filters = [User.role == "admin"]
        if admin_role_ids:
            admin_filters.append(User.role_id.in_(admin_role_ids))
        admins = db.query(User).filter(or_(*admin_filters)).all()
        for admin in admins:
            if admin.org_node_id is None:
                admin.org_node_id = root.id
            admin.data_scope_all = True
            db.add(admin)
        db.add(SystemConfig(
            key=seeded_key,
            value="1",
            description="组织树根节点与 admin 默认归属已完成一次性初始化",
        ))
        logger.info(
            "已初始化组织树根节点与 %d 个 admin 用户的默认归属", len(admins)
        )

    db.commit()
    return root
