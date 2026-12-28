"""组织架构模型。

组织树是平台主数据，业务表只保存 ``org_node_id``，不冗余组织名称。
``user_org_grants`` 保存超级管理员给用户的额外节点授权。
"""
from sqlalchemy import Boolean, Column, DateTime, Index, Integer, String, UniqueConstraint

from app.core.timezone import beijing_now
from app.database import Base


class OrgNode(Base):
    """组织节点：全平台一棵树，根节点 ``parent_id`` 为空。"""

    __tablename__ = "org_nodes"

    id = Column(Integer, primary_key=True, autoincrement=True)
    # 上级节点；根节点为空。不使用数据库外键，避免老库迁移与 SQLite 测试差异。
    parent_id = Column(Integer, index=True, nullable=True)
    # 当前显示名；改名后所有引用处立即生效
    name = Column(String(128), nullable=False)
    # 稳定编码，导入时优先按 code 匹配；新建时必填，空则自动生成
    code = Column(String(64), unique=True, nullable=True, index=True)
    # active / disabled；停用后存量数据仍可见，新导入不可选
    status = Column(String(16), nullable=False, default="active", index=True)
    # 同级排序，越小越靠前
    sort_order = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, default=beijing_now)
    updated_at = Column(DateTime, default=beijing_now, onupdate=beijing_now)

    __table_args__ = (
        UniqueConstraint("parent_id", "name", name="uq_org_nodes_parent_name"),
        Index("idx_org_nodes_parent_sort", "parent_id", "sort_order"),
    )

    def __repr__(self) -> str:
        return f"<OrgNode id={self.id} name={self.name!r} parent_id={self.parent_id}>"


class UserOrgGrant(Base):
    """用户节点授权。

    每条授权显式声明两种能力，二者可独立勾选：
    - ``can_view``：查看该节点上的数据；
    - ``can_maintain``：维护该节点（新增子节点、改名、排序、启停）。

    ``include_descendants`` 为真时，查询按当前组织树实时展开全部下级，
    两种能力同时作用于下级；不把当时的子节点抄成多行。
    ``expires_at`` 为空表示长期有效。
    """

    __tablename__ = "user_org_grants"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, nullable=False, index=True)
    org_node_id = Column(Integer, nullable=False, index=True)
    include_descendants = Column(Boolean, nullable=False, default=False, server_default="false")
    # 是否允许查看该节点数据（默认允许，兼容旧授权）
    can_view = Column(Boolean, nullable=False, default=True, server_default="true")
    # 是否允许维护该节点（默认不允许，按需勾选）
    can_maintain = Column(Boolean, nullable=False, default=False, server_default="false")
    granted_by = Column(Integer, nullable=True)
    reason = Column(String(255), nullable=True)
    expires_at = Column(DateTime, nullable=True, index=True)
    created_at = Column(DateTime, default=beijing_now)

    __table_args__ = (
        UniqueConstraint("user_id", "org_node_id", name="uq_user_org_grants_user_node"),
    )

    def __repr__(self) -> str:
        return (
            f"<UserOrgGrant user_id={self.user_id} org_node_id={self.org_node_id} "
            f"can_view={self.can_view} can_maintain={self.can_maintain} "
            f"include_descendants={self.include_descendants}>"
        )
