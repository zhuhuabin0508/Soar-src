"""部门资产模型（部门自维护的资产台账）。

与 ``assets``（资产清单/资产发现）区分：本表由各业务部门按自己的口径维护，
字段面向系统、运维与安全责任人。本期为演示版字段，后续按部门反馈调整。
数据权限与其他资产一致，按 ``org_node_id`` 走组织范围。
"""
from sqlalchemy import Column, DateTime, Index, Integer, String, Text

from app.core.timezone import beijing_now
from app.database import Base


class DepartmentAsset(Base):
    """部门资产台账。"""

    __tablename__ = "department_assets"

    id = Column(Integer, primary_key=True, autoincrement=True)
    # 归属组织节点（数据权限唯一字段）
    org_node_id = Column(Integer, index=True, nullable=True)
    # 系统 / 子系统
    system_name = Column(String(128), nullable=True)
    subsystem_name = Column(String(128), nullable=True)
    # 部署环境：生产 / 测试 / 开发等，自由文本
    deploy_env = Column(String(32), nullable=True)
    # 资产名称
    asset_name = Column(String(255), nullable=True)
    # IP（兼容多 IP / 网段，逗号分隔）
    ip = Column(String(2048), nullable=True)
    # 资产分类
    category_l1 = Column(String(64), nullable=True)
    category_l2 = Column(String(64), nullable=True)
    # 应用运维单位 / 负责人
    app_ops_dept = Column(String(128), nullable=True)
    app_ops_owner = Column(String(128), nullable=True)
    # 网络资产安全责任单位 / 负责人
    network_security_dept = Column(String(128), nullable=True)
    security_owner = Column(String(128), nullable=True)
    # 所属云 / 网段
    cloud = Column(String(64), nullable=True)
    network_segment = Column(String(255), nullable=True)
    remark = Column(Text, nullable=True)
    # 操作人
    created_by = Column(Integer, nullable=True)
    updated_by = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=beijing_now)
    updated_at = Column(DateTime, default=beijing_now, onupdate=beijing_now)

    __table_args__ = (
        Index("idx_department_assets_org_system", "org_node_id", "system_name"),
    )

    def __repr__(self) -> str:
        return (
            f"<DepartmentAsset id={self.id} org_node_id={self.org_node_id} "
            f"asset_name={self.asset_name!r}>"
        )
