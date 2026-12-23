"""部门资产模型（真资产台账，V7 唯一台账口径）。

区分：
- 本表 = **真资产**：由部门维护、完成入库确认（``lifecycle_status='IN_USE'``）的资产，
  是台账、统计卡、趋势、权责分析的唯一口径（V7 §1.2 / D-01）。
- ``assets`` 表 = 资产发现/参考数据，不进入真资产统计。

V7 按《资产模块开发需求说明书 V7.0》§8.3 扩展字段：
- 只新增列，不删除/重命名既有列；既有 15 行数据保留。
- 新增列先可空，回填后由迁移加 NOT NULL（见 security.py 轻量迁移）。
- 生命周期三态 ``PENDING_INBOUND / IN_USE / OUT_OF_USE``，审核子态
  ``PENDING / APPROVED / REJECTED``。
- 七个分层列本期只启用 ``layer_business`` / ``layer_database``，其余 5 列建列隐藏。
"""
from sqlalchemy import (
    Boolean,
    Column,
    Date,
    DateTime,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

from app.core.timezone import beijing_now
from app.database import Base


class DepartmentAsset(Base):
    """部门真资产台账。"""

    __tablename__ = "department_assets"

    id = Column(Integer, primary_key=True, autoincrement=True)
    # 对外编号 ZA-YYYY-6位流水（V7 新增，创建时生成不可改）
    asset_code = Column(String(24), nullable=True)
    # 归属组织节点（数据权限唯一字段）
    org_node_id = Column(Integer, nullable=True)
    # 系统 / 子系统（旧文本快照，由 system_id 回写）
    system_name = Column(String(128), nullable=True)
    subsystem_name = Column(String(128), nullable=True)
    # 主关联系统 / 子系统（权威外键）
    system_id = Column(Integer, nullable=True)
    subsystem_id = Column(Integer, nullable=True)
    # 部署环境：PROD / TEST / DR / RANGE
    deploy_env = Column(String(32), nullable=True)
    # 资产名称
    asset_name = Column(String(255), nullable=True)
    # 主 IP（IPv4；未退库记录内：非终端唯一，终端按 IP+MAC，终端 MAC 为空时同一 IP 只留一条）
    ip = Column(String(2048), nullable=True)
    # 外网 IP / 云内 IP（多个逗号分隔）
    ip_external = Column(String(256), nullable=True)
    ip_internal = Column(String(256), nullable=True)
    # MAC（统一大写冒号格式）
    mac = Column(String(32), nullable=True)
    # 资产分类（编码：VM/PHYSICAL/SECURITY/NETWORK/TERMINAL/STORAGE/PERIPHERAL/IOT/UNKNOWN）
    category_l1 = Column(String(64), nullable=True)
    category_l2 = Column(String(64), nullable=True)
    # 生命周期状态：PENDING_INBOUND / IN_USE / OUT_OF_USE
    lifecycle_status = Column(String(24), nullable=False, default="PENDING_INBOUND")
    # 入库审核子状态：PENDING / APPROVED / REJECTED
    review_status = Column(String(16), nullable=False, default="PENDING")
    # 入库方式：MANUAL / SYSTEM_ENTRY / BATCH_IMPORT / CLAIM
    inbound_mode = Column(String(16), nullable=True, default="MANUAL")
    inbound_at = Column(DateTime, nullable=True)
    outbound_at = Column(DateTime, nullable=True)
    # 应用运维单位 / 负责人
    app_ops_dept = Column(String(128), nullable=True)
    app_ops_org_id = Column(Integer, nullable=True)
    app_ops_owner = Column(String(128), nullable=True)
    app_ops_owner_phone = Column(String(24), nullable=True)
    # 业务负责人
    biz_owner = Column(String(32), nullable=True)
    biz_owner_phone = Column(String(24), nullable=True)
    # 网络资产安全责任单位 / 负责人
    network_security_dept = Column(String(128), nullable=True)
    net_sec_org_id = Column(Integer, nullable=True)
    security_owner = Column(String(32), nullable=True)
    security_owner_phone = Column(String(24), nullable=True)
    # 所属云 / 网段
    cloud = Column(String(64), nullable=True)
    network_segment = Column(String(255), nullable=True)
    network_segment_id = Column(Integer, nullable=True)
    # 运维责任组 / 运维单位与负责人
    ops_group = Column(String(64), nullable=True)
    ops_org_id = Column(Integer, nullable=True)
    ops_org_ext = Column(String(128), nullable=True)
    ops_owner = Column(String(32), nullable=True)
    ops_owner_phone = Column(String(24), nullable=True)
    # 资产信息维护单位 / 维护人
    maintain_org_id = Column(Integer, nullable=True)
    maintain_owner = Column(String(32), nullable=True)
    # 中间件 / 数据库 / 系统运维单位
    middleware_ops_dept = Column(String(128), nullable=True)
    db_ops_dept = Column(String(128), nullable=True)
    system_ops_dept = Column(String(128), nullable=True)
    # 中间件 / 数据库 / 系统运维负责人（业务方维护口径为「单位 + 负责人」两列）
    middleware_ops_owner = Column(String(64), nullable=True)
    db_ops_owner = Column(String(64), nullable=True)
    system_ops_owner = Column(String(64), nullable=True)
    # 终端属性
    terminal_group = Column(String(128), nullable=True)
    terminal_user_phone = Column(String(24), nullable=True)
    location = Column(String(255), nullable=True)
    # 开发商信息（选填，默认隐藏）
    developer_name = Column(String(128), nullable=True)
    developer_contact = Column(String(32), nullable=True)
    developer_phone = Column(String(24), nullable=True)
    # 硬件属性
    device_vendor = Column(String(64), nullable=True)
    device_model = Column(String(64), nullable=True)
    serial_no = Column(String(64), nullable=True)
    room_id = Column(Integer, nullable=True)
    cabinet = Column(String(32), nullable=True)
    u_position = Column(String(32), nullable=True)
    asset_level = Column(String(32), nullable=True)
    enable_date = Column(Date, nullable=True)
    # 技术属性
    database_name = Column(String(128), nullable=True)
    os_name = Column(String(128), nullable=True)
    app_name = Column(String(64), nullable=True)
    web_app = Column(String(64), nullable=True)
    domains = Column(ARRAY(Text), nullable=True)
    frontend_url = Column(String(256), nullable=True)
    backend_url = Column(String(256), nullable=True)
    # 七个分层（本期仅 business / database 启用筛选，其余建列隐藏）
    layer_business = Column(Boolean, nullable=True)
    layer_database = Column(Boolean, nullable=True)
    layer_system = Column(Boolean, nullable=True)
    layer_host = Column(Boolean, nullable=True)
    layer_network = Column(Boolean, nullable=True)
    layer_physical = Column(Boolean, nullable=True)
    layer_support = Column(Boolean, nullable=True)
    # 认领登记来源 / 导入批次
    claim_id = Column(Integer, nullable=True)
    batch_no = Column(String(24), nullable=True)
    remark = Column(Text, nullable=True)
    # 低频扩展字段（terminal_user / import_source / legacy_tags 等）
    extra_fields = Column(JSONB, nullable=True, default=dict)
    # 乐观锁
    version = Column(Integer, nullable=False, default=1)
    # 操作人
    created_by = Column(Integer, nullable=True)
    updated_by = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=beijing_now)
    updated_at = Column(DateTime, default=beijing_now, onupdate=beijing_now)

    __table_args__ = (
        Index("idx_department_assets_org_system", "org_node_id", "system_name"),
        Index("ux_asset_code", "asset_code", unique=True),
        Index("ix_asset_org_status", "org_node_id", "lifecycle_status", "updated_at"),
        Index("ix_asset_lifecycle", "lifecycle_status", "review_status"),
        Index("ix_asset_system", "system_id"),
        Index("ix_asset_inbound", "inbound_at"),
        Index("ix_asset_outbound", "outbound_at"),
        Index("ix_asset_layer_biz", "layer_business"),
        Index("ix_asset_layer_db", "layer_database"),
        Index("ix_asset_batch", "batch_no"),
        # 未退库资产的唯一键按是否终端分开（部分唯一索引，由迁移创建以处理历史冲突）
        # 终端判断同时认编码和历史中文类别：TERMINAL / 终端资产 / 终端设备（应用层 is_terminal_category 同口径）
        # 非终端：IP 唯一
        Index(
            "ux_asset_ip_nonterminal",
            "ip",
            unique=True,
            postgresql_where=(
                "lifecycle_status <> 'OUT_OF_USE' "
                "AND (category_l1 IS NULL OR btrim(category_l1) "
                "NOT IN ('TERMINAL', '终端资产', '终端设备'))"
            ),
        ),
        # 终端且 MAC 有值：IP+MAC 唯一
        Index(
            "ux_asset_terminal_ip_mac",
            "ip",
            "mac",
            unique=True,
            postgresql_where=(
                "lifecycle_status <> 'OUT_OF_USE' "
                "AND btrim(category_l1) IN ('TERMINAL', '终端资产', '终端设备') "
                "AND mac IS NOT NULL AND mac <> ''"
            ),
        ),
        # 终端且 MAC 为空：同一 IP 只留一条
        Index(
            "ux_asset_terminal_ip_nomac",
            "ip",
            unique=True,
            postgresql_where=(
                "lifecycle_status <> 'OUT_OF_USE' "
                "AND btrim(category_l1) IN ('TERMINAL', '终端资产', '终端设备') "
                "AND (mac IS NULL OR mac = '')"
            ),
        ),
        Index(
            "ux_asset_serial",
            "serial_no",
            unique=True,
            postgresql_where="serial_no IS NOT NULL",
        ),
    )

    def __repr__(self) -> str:
        return (
            f"<DepartmentAsset id={self.id} asset_code={self.asset_code!r} "
            f"asset_name={self.asset_name!r}>"
        )
