"""资产模块 V7 数据模型（真资产台账配套表）。

对应《资产模块开发需求说明书 V7.0》第 8 章表清单：
- TB-02 ``asset_system_rel``           资产↔信息系统多对多
- TB-03 ``business_systems``           信息系统主数据
- TB-04 ``business_subsystems``        子系统
- TB-05 ``business_system_aliases``    系统别名（VDC 名称写法归一）
- TB-06 ``asset_discovery_marks``      发现记录标记/认领/登记
- TB-07 ``asset_discovery_links``      真资产↔发现记录弱关联
- TB-08 ``asset_tag_dict``             标签字典（风险、终端/物联网子类）
- TB-09 ``asset_tag_rel``              资产标签关联（每维唯一）
- TB-10 ``server_rooms``               机房台账
- TB-11 ``api_assets``                 API 资产
- TB-12 ``asset_lifecycle_orders``     入库单/退库单
- TB-13 ``asset_field_changes``        字段级变更流水
- TB-14 ``asset_entry_drafts``         录入草稿
- TB-17 ``asset_source_sync_state``    发现来源同步健康状态
- TB-18 ``network_segments``           网段（VDC 安全域 / 部门业务域）
- TB-19 ``network_segment_systems``    网段↔信息系统
- TB-20 ``asset_api_endpoints``        单资产 API 端点

TB-01 ``department_assets`` 的扩展列在 ``department_asset.py``；
TB-15/TB-16 导入批次表在批量导入中心落地时补充。

设计约束（V7 §8.1）：
- 原始同步表只读，本文件只新建表，不改原始表结构。
- 空值语义：缺失即 NULL，页面渲染「—」，不猜值。
- 房间/网段/系统的外键均为软关联（数据库层建 FK，删除动作由应用层拦截）。
"""
from sqlalchemy import (
    Boolean,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    SmallInteger,
    String,
    Text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

from app.core.timezone import beijing_now
from app.database import Base


class BusinessSystem(Base):
    """信息系统主数据（TB-03）。

    初始种子来自 VDC 网段的 882 个业务系统名称，种子仅名称有值，
    ``category_l1`` 允许为空并显示「待完善」。
    """

    __tablename__ = "business_systems"

    id = Column(Integer, primary_key=True, autoincrement=True)
    # 系统编码 SYS-YYYY-4位流水；创建后不可改
    system_code = Column(String(32), nullable=True)
    system_name = Column(String(128), nullable=False)
    category_l1 = Column(String(32), nullable=True, index=True)
    category_l2 = Column(String(64), nullable=True)
    project_year = Column(SmallInteger, nullable=True)
    system_type = Column(String(16), nullable=True)
    mlps_level = Column(String(8), nullable=True, index=True)
    is_critical_infra = Column(Boolean, nullable=False, default=False)
    mlps_record_no = Column(String(64), nullable=True)
    mlps_eval_year = Column(SmallInteger, nullable=True)
    access_urls = Column(ARRAY(Text), nullable=True)
    deploy_env = Column(String(16), nullable=True, default="PROD")
    net_sec_org_id = Column(Integer, nullable=True, index=True)
    net_sec_owner = Column(String(32), nullable=True)
    net_sec_phone = Column(String(24), nullable=True)
    net_sec_mobile = Column(String(24), nullable=True)
    net_sec_email = Column(String(64), nullable=True)
    biz_org_id = Column(Integer, nullable=True)
    biz_owner = Column(String(32), nullable=True)
    biz_owner_contact = Column(String(24), nullable=True)
    ops_org_id = Column(Integer, nullable=True)
    ops_org_ext = Column(String(128), nullable=True)
    ops_owner = Column(String(32), nullable=True)
    ops_owner_contact = Column(String(24), nullable=True)
    maintain_org_id = Column(Integer, nullable=True)
    maintain_owner = Column(String(32), nullable=True)
    developer_name = Column(String(128), nullable=True)
    developer_contact = Column(String(32), nullable=True)
    developer_phone = Column(String(24), nullable=True)
    # 业务方维护口径补充的字段
    system_status = Column(String(16), nullable=True)
    # 部署位置：政务网 / 互联网 / 公有云 / 自建机房等
    deploy_location = Column(String(64), nullable=True)
    # 等保名称
    mlps_name = Column(String(128), nullable=True)
    # 等保测评情况：已测评 / 未测评
    mlps_evaluated = Column(String(16), nullable=True)
    # 资产信息维护单位与维护人（最多 3 组）
    maintain_groups = Column(JSONB, nullable=True)
    # 来源：VDC_SEED / MANUAL / IMPORT
    source_type = Column(String(16), nullable=False, default="MANUAL", index=True)
    # 状态：ACTIVE / DISABLED / MERGED
    status = Column(String(16), nullable=False, default="ACTIVE", index=True)
    merged_into_id = Column(Integer, ForeignKey("business_systems.id"), nullable=True)
    remark = Column(String(500), nullable=True)
    version = Column(Integer, nullable=False, default=1)
    created_by = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=beijing_now)
    updated_by = Column(Integer, nullable=True)
    updated_at = Column(DateTime, default=beijing_now, onupdate=beijing_now)

    __table_args__ = (
        Index("ux_sys_code", "system_code", unique=True),
        # 有效系统内名称唯一（大小写与首尾空格归一后比较）
        Index(
            "ux_sys_name_active",
            "system_name",
            unique=True,
            postgresql_where="status <> 'MERGED'",
        ),
        Index(
            "ux_sys_mlps_no",
            "mlps_record_no",
            unique=True,
            postgresql_where="mlps_record_no IS NOT NULL AND status <> 'MERGED'",
        ),
        Index("ix_sys_updated", "updated_at"),
    )

    def __repr__(self) -> str:
        return f"<BusinessSystem id={self.id} name={self.system_name!r}>"


class BusinessSubsystem(Base):
    """子系统（TB-04）。"""

    __tablename__ = "business_subsystems"

    id = Column(Integer, primary_key=True, autoincrement=True)
    system_id = Column(
        Integer, ForeignKey("business_systems.id", ondelete="CASCADE"), nullable=False, index=True
    )
    subsystem_code = Column(String(32), nullable=True)
    subsystem_name = Column(String(64), nullable=False)
    owner_name = Column(String(32), nullable=True)
    owner_phone = Column(String(24), nullable=True)
    remark = Column(String(200), nullable=True)
    status = Column(String(16), nullable=False, default="ACTIVE")
    created_at = Column(DateTime, default=beijing_now)
    updated_at = Column(DateTime, default=beijing_now, onupdate=beijing_now)

    __table_args__ = (
        Index("ux_sub_system_name", "system_id", "subsystem_name", unique=True),
    )


class BusinessSystemAlias(Base):
    """系统别名（TB-05）。用于 VDC 名称写法差异归一与导入识别。"""

    __tablename__ = "business_system_aliases"

    id = Column(Integer, primary_key=True, autoincrement=True)
    system_id = Column(
        Integer, ForeignKey("business_systems.id", ondelete="CASCADE"), nullable=False, index=True
    )
    alias_name = Column(String(128), nullable=False)
    # 归一化别名（小写、去首尾空格含全角空格），全表唯一
    normalized_alias = Column(String(128), nullable=False, unique=True)
    source = Column(String(16), nullable=False, default="MANUAL")
    created_at = Column(DateTime, default=beijing_now)


class AssetSystemRel(Base):
    """资产↔信息系统多对多关系（TB-02）。"""

    __tablename__ = "asset_system_rel"

    id = Column(Integer, primary_key=True, autoincrement=True)
    asset_id = Column(
        Integer, ForeignKey("department_assets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    system_id = Column(
        Integer, ForeignKey("business_systems.id", ondelete="CASCADE"), nullable=False, index=True
    )
    subsystem_id = Column(Integer, ForeignKey("business_subsystems.id"), nullable=True)
    deploy_env = Column(String(16), nullable=True)
    port = Column(Integer, nullable=True)
    app_ops_org_id = Column(Integer, nullable=True)
    ops_owner = Column(String(32), nullable=True)
    # 每个资产至多一个主系统（部分唯一索引）
    is_primary = Column(Boolean, nullable=False, default=False)
    relation_source = Column(String(16), nullable=False, default="MANUAL")
    remark = Column(String(200), nullable=True)
    created_by = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=beijing_now)
    updated_at = Column(DateTime, default=beijing_now, onupdate=beijing_now)

    __table_args__ = (
        Index(
            "ux_rel_primary",
            "asset_id",
            unique=True,
            postgresql_where="is_primary",
        ),
    )


class AssetDiscoveryMark(Base):
    """发现记录的标记 / 认领 / 登记关联（TB-06）。

    ``discovery_key`` 形如 ``QT:12345``；认领不等于入库，登记才回填
    ``ledger_asset_id``。
    """

    __tablename__ = "asset_discovery_marks"

    id = Column(Integer, primary_key=True, autoincrement=True)
    discovery_key = Column(String(128), nullable=False, unique=True)
    source_code = Column(String(8), nullable=False, index=True)
    source_table = Column(String(64), nullable=False)
    source_record_id = Column(String(128), nullable=False)
    # 人工标记风险：HIGH / MEDIUM / LOW
    risk_level = Column(String(8), nullable=True)
    owner_org_id = Column(Integer, nullable=True, index=True)
    # NULL=仅标记；CLAIMED=已认领；CANCELLED=已取消
    claim_status = Column(String(16), nullable=True, index=True)
    claimed_by = Column(Integer, nullable=True)
    claimed_at = Column(DateTime, nullable=True)
    cancelled_by = Column(Integer, nullable=True)
    cancelled_at = Column(DateTime, nullable=True)
    # 对应的台账记录：一条发现记录只能对应一条台账记录；反过来一条台账记录可以对应多条来源记录
    # （不同来源报到同一个匹配身份时都显示已入库），因此不限制本列唯一
    ledger_asset_id = Column(Integer, ForeignKey("department_assets.id"), nullable=True)
    # 和总览的比较结果：NEW / MULTI_MAC / FILL_MAC / FILL_IPV6 / DONE / OTHER（见 asset_pool_status）
    match_kind = Column(String(16), nullable=True)
    # VDC 网段反查出的部门（组织节点 id）；查不到网段或给不出部门时为空
    match_org_node_id = Column(Integer, nullable=True)
    registered_by = Column(Integer, nullable=True)
    registered_at = Column(DateTime, nullable=True)
    remark = Column(String(200), nullable=True)
    version = Column(Integer, nullable=False, default=1)
    created_at = Column(DateTime, default=beijing_now)
    updated_at = Column(DateTime, default=beijing_now, onupdate=beijing_now)


class AssetDiscoveryLink(Base):
    """真资产↔发现记录弱关联（TB-07）。

    入库确认时按主 IP 自动写入 ``IP_MATCH``；认领登记写入 ``CLAIMED``；
    退库时活跃链接置 ``is_active=false``。
    """

    __tablename__ = "asset_discovery_links"

    id = Column(Integer, primary_key=True, autoincrement=True)
    asset_id = Column(
        Integer, ForeignKey("department_assets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    discovery_key = Column(String(128), nullable=False, index=True)
    source_code = Column(String(8), nullable=False)
    source_table = Column(String(64), nullable=False)
    source_record_id = Column(String(128), nullable=False)
    # CLAIMED / IMPORTED / IP_MATCH / MANUAL
    match_type = Column(String(16), nullable=False)
    matched_ip = Column(String(48), nullable=True)
    is_active = Column(Boolean, nullable=False, default=True)
    created_by = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=beijing_now)
    unlinked_at = Column(DateTime, nullable=True)

    __table_args__ = (
        # 活跃链接中一条发现记录只能挂一个真资产
        Index(
            "ux_link_active",
            "discovery_key",
            unique=True,
            postgresql_where="is_active",
        ),
    )


class AssetTagDict(Base):
    """标签字典（TB-08）。系统内置风险 3 个、子类 8 个。"""

    __tablename__ = "asset_tag_dict"

    id = Column(Integer, primary_key=True, autoincrement=True)
    # RISK / ASSET_SUBTYPE
    dimension_code = Column(String(16), nullable=False)
    tag_code = Column(String(32), nullable=False)
    tag_name = Column(String(32), nullable=False)
    # 子类标签适用类别：TERMINAL / IOT；风险为 NULL
    applicable_category = Column(String(32), nullable=True)
    sort_no = Column(SmallInteger, nullable=False, default=0)
    is_system = Column(Boolean, nullable=False, default=True)
    status = Column(String(16), nullable=False, default="ACTIVE")
    created_at = Column(DateTime, default=beijing_now)
    updated_at = Column(DateTime, default=beijing_now, onupdate=beijing_now)

    __table_args__ = (
        Index("ux_tag_dim_code", "dimension_code", "tag_code", unique=True),
        Index("ux_tag_dim_name", "dimension_code", "tag_name", unique=True),
    )


class AssetTagRel(Base):
    """资产标签关联（TB-09）。每个资产每个维度至多一个标签。"""

    __tablename__ = "asset_tag_rel"

    id = Column(Integer, primary_key=True, autoincrement=True)
    asset_id = Column(
        Integer, ForeignKey("department_assets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    tag_id = Column(Integer, ForeignKey("asset_tag_dict.id", ondelete="CASCADE"), nullable=False)
    dimension_code = Column(String(16), nullable=False)
    created_by = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=beijing_now)

    __table_args__ = (
        Index("ux_tag_rel_asset_dim", "asset_id", "dimension_code", unique=True),
    )


class AssetCategory(Base):
    """资产分类：一级是资产类型，二级是该类型下的细分类型。

    认领、录入和导入都读这张表。一级编码固定，细分类型可在分类标签页维护。
    """

    __tablename__ = "asset_categories"

    id = Column(Integer, primary_key=True, autoincrement=True)
    parent_id = Column(Integer, nullable=True, index=True)
    code = Column(String(32), nullable=True)
    name = Column(String(64), nullable=False)
    sort_no = Column(Integer, nullable=False, default=0)
    status = Column(String(16), nullable=False, default="ACTIVE")
    created_at = Column(DateTime, default=beijing_now)
    updated_at = Column(DateTime, default=beijing_now, onupdate=beijing_now)

    __table_args__ = (
        Index("ux_asset_categories_l1_code", "code", unique=True, postgresql_where="parent_id IS NULL AND code IS NOT NULL"),
        Index("ux_asset_categories_child_name", "parent_id", "name", unique=True, postgresql_where="parent_id IS NOT NULL"),
    )


class ServerRoom(Base):
    """机房台账（TB-10，D1 数据待导入）。"""

    __tablename__ = "server_rooms"

    id = Column(Integer, primary_key=True, autoincrement=True)
    room_code = Column(String(32), nullable=False, unique=True)
    room_name = Column(String(64), nullable=False, unique=True)
    location = Column(String(200), nullable=True)
    # CORE / DR / ACCESS / OTHER
    room_type = Column(String(16), nullable=True)
    status = Column(String(16), nullable=False, default="ACTIVE")
    remark = Column(String(500), nullable=True)
    source = Column(String(16), nullable=False, default="IMPORT")
    batch_no = Column(String(24), nullable=True)
    created_by = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=beijing_now)
    updated_by = Column(Integer, nullable=True)
    updated_at = Column(DateTime, default=beijing_now, onupdate=beijing_now)
    version = Column(Integer, nullable=False, default=1)


class ApiAsset(Base):
    """API 资产（TB-11，D2 数据待导入）。未知列落 ``extra_fields``。"""

    __tablename__ = "api_assets"

    id = Column(Integer, primary_key=True, autoincrement=True)
    api_code = Column(String(24), nullable=False, unique=True)
    api_name = Column(String(128), nullable=False, index=True)
    description = Column(String(500), nullable=True)
    system_id = Column(
        Integer, ForeignKey("business_systems.id"), nullable=True, index=True
    )
    api_url = Column(String(512), nullable=False)
    http_method = Column(String(8), nullable=False)
    transport_protocol = Column(String(8), nullable=True)
    exposure_scope = Column(String(16), nullable=True, index=True)
    call_targets = Column(String(200), nullable=True)
    caller_count = Column(Integer, nullable=True)
    daily_calls = Column(Integer, nullable=True)
    auth_method = Column(String(16), nullable=True)
    authz_granularity = Column(String(16), nullable=True)
    unauth_risk = Column(String(8), nullable=True, index=True)
    sensitive_data = Column(Boolean, nullable=True)
    sensitive_level = Column(String(16), nullable=True)
    desensitized = Column(String(8), nullable=True)
    waf_gateway = Column(Boolean, nullable=True)
    rate_limited = Column(Boolean, nullable=True)
    call_log_enabled = Column(Boolean, nullable=True)
    log_retention = Column(String(32), nullable=True)
    audit_alert = Column(Boolean, nullable=True)
    security_tested = Column(String(12), nullable=True)
    online_date = Column(Date, nullable=True, index=True)
    owner_name = Column(String(32), nullable=True)
    owner_phone = Column(String(24), nullable=True)
    remark = Column(String(500), nullable=True)
    extra_fields = Column(JSONB, nullable=True, default=dict)
    status = Column(String(16), nullable=False, default="ACTIVE")
    source = Column(String(16), nullable=False, default="IMPORT")
    batch_no = Column(String(24), nullable=True)
    version = Column(Integer, nullable=False, default=1)
    created_by = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=beijing_now)
    updated_by = Column(Integer, nullable=True)
    updated_at = Column(DateTime, default=beijing_now, onupdate=beijing_now)

    __table_args__ = (
        Index("ux_api_key", "system_id", "api_url", "http_method", unique=True),
    )


class AssetLifecycleOrder(Base):
    """入库单 / 退库单（TB-12）。

    单号格式：入库 ``RK-YYYYMMDD-0001``、退库 ``TK-YYYYMMDD-0001``。
    """

    __tablename__ = "asset_lifecycle_orders"

    id = Column(Integer, primary_key=True, autoincrement=True)
    order_no = Column(String(24), nullable=False, unique=True)
    # INBOUND / OUTBOUND
    order_type = Column(String(16), nullable=False)
    asset_id = Column(
        Integer, ForeignKey("department_assets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    batch_no = Column(String(24), nullable=True, index=True)
    # PENDING / APPROVED / REJECTED / CANCELLED
    status = Column(String(16), nullable=False, default="PENDING")
    # 退库原因类型：OFFLINE / RELOCATE / SCRAP / OTHER
    reason_type = Column(String(16), nullable=True)
    reason = Column(String(200), nullable=True)
    attachments = Column(JSONB, nullable=True)
    applicant_id = Column(Integer, nullable=False, index=True)
    applied_at = Column(DateTime, nullable=False, default=beijing_now)
    resubmitted_at = Column(DateTime, nullable=True)
    resubmit_count = Column(SmallInteger, nullable=False, default=0)
    reviewer_id = Column(Integer, nullable=True)
    reviewed_at = Column(DateTime, nullable=True)
    review_comment = Column(String(200), nullable=True)
    cancelled_by = Column(Integer, nullable=True)
    cancelled_at = Column(DateTime, nullable=True)
    version = Column(Integer, nullable=False, default=1)
    created_at = Column(DateTime, default=beijing_now)
    updated_at = Column(DateTime, default=beijing_now, onupdate=beijing_now)

    __table_args__ = (
        Index("ix_order_type_status", "order_type", "status", "applied_at"),
        Index("ix_order_reviewed", "order_type", "status", "reviewed_at"),
        # 每条资产只有一张入库单（退回后重开同一张）
        Index(
            "ux_order_inbound_one",
            "asset_id",
            unique=True,
            postgresql_where="order_type = 'INBOUND'",
        ),
        # 同资产至多一张待确认入库单
        Index(
            "ux_order_inbound_pending",
            "asset_id",
            unique=True,
            postgresql_where="order_type = 'INBOUND' AND status = 'PENDING'",
        ),
        # 同资产至多一张待审批退库单
        Index(
            "ux_outbound_pending",
            "asset_id",
            unique=True,
            postgresql_where="order_type = 'OUTBOUND' AND status = 'PENDING'",
        ),
    )


class AssetFieldChange(Base):
    """字段级变更流水（TB-13）。只插不改不删。"""

    __tablename__ = "asset_field_changes"

    id = Column(Integer, primary_key=True, autoincrement=True)
    # ASSET / SYSTEM / TAG / SEGMENT / ROOM / API / CLAIM
    entity_type = Column(String(16), nullable=False, index=True)
    entity_id = Column(Integer, nullable=False)
    asset_id = Column(Integer, nullable=True)
    # CREATE / UPDATE / STATUS / TAG_CHANGE / IMPORT / RELATION
    change_type = Column(String(16), nullable=False)
    field_name = Column(String(64), nullable=False)
    before_value = Column(Text, nullable=True)
    after_value = Column(Text, nullable=True)
    reason = Column(String(200), nullable=True)
    # UI / IMPORT / API / MIGRATION / SYSTEM
    source = Column(String(16), nullable=False, default="UI")
    request_id = Column(String(64), nullable=True)
    batch_no = Column(String(24), nullable=True, index=True)
    operator_id = Column(Integer, nullable=True)
    operator_name = Column(String(64), nullable=True)
    created_at = Column(DateTime, nullable=False, default=beijing_now)

    __table_args__ = (
        Index("ix_fc_asset_time", "asset_id", "created_at"),
        Index("ix_fc_entity", "entity_type", "entity_id"),
    )


class AssetEntryDraft(Base):
    """录入草稿（TB-14）。按「用户 + 表单类型 + 草稿键」唯一，30 天过期。"""

    __tablename__ = "asset_entry_drafts"

    id = Column(Integer, primary_key=True, autoincrement=True)
    owner_id = Column(Integer, nullable=False)
    # SYSTEM / SINGLE
    form_type = Column(String(16), nullable=False)
    draft_key = Column(String(128), nullable=False)
    current_step = Column(SmallInteger, nullable=False, default=1)
    payload = Column(JSONB, nullable=False, default=dict)
    # ACTIVE / SUBMITTED / ABANDONED
    status = Column(String(16), nullable=False, default="ACTIVE")
    expires_at = Column(DateTime, nullable=False)
    version = Column(Integer, nullable=False, default=1)
    created_at = Column(DateTime, default=beijing_now)
    updated_at = Column(DateTime, default=beijing_now, onupdate=beijing_now)

    __table_args__ = (
        Index("ux_draft_owner", "owner_id", "form_type", "draft_key", unique=True),
    )


class AssetSourceSyncState(Base):
    """发现来源同步健康状态（TB-17）。页面据此标注「数据不全」。"""

    __tablename__ = "asset_source_sync_state"

    source_code = Column(String(8), primary_key=True)
    source_name = Column(String(32), nullable=False)
    last_run_at = Column(DateTime, nullable=True)
    last_success_at = Column(DateTime, nullable=True)
    # SUCCESS / PARTIAL / FAILED / UNKNOWN
    last_status = Column(String(16), nullable=False, default="UNKNOWN")
    completeness = Column(Numeric(5, 2), nullable=True)
    affected_entity = Column(String(64), nullable=True)
    message = Column(String(500), nullable=True)
    updated_at = Column(DateTime, nullable=False, default=beijing_now, onupdate=beijing_now)


class NetworkSegment(Base):
    """网段（TB-18）：VDC 安全域 / 部门业务域。"""

    __tablename__ = "network_segments"

    id = Column(Integer, primary_key=True, autoincrement=True)
    segment_code = Column(String(32), nullable=True, unique=True)
    segment_name = Column(String(64), nullable=False)
    # VDC_SAFETY / DEPT_BUSINESS / OFFICE / PROD / DMZ / PUBLIC
    segment_type = Column(String(20), nullable=False, index=True)
    cidr = Column(String(64), nullable=False)
    org_node_id = Column(Integer, nullable=True, index=True)
    dept_node_id = Column(Integer, nullable=True)
    vlan = Column(String(16), nullable=True)
    gateway = Column(String(64), nullable=True)
    cross_conflict = Column(Boolean, nullable=False, default=False)
    status = Column(String(16), nullable=False, default="ACTIVE")
    # MANUAL / IMPORT / VDC_MIGRATION
    source = Column(String(16), nullable=False, default="MANUAL")
    legacy_asset_id = Column(Integer, nullable=True)
    remark = Column(String(500), nullable=True)
    created_by = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=beijing_now)
    updated_by = Column(Integer, nullable=True)
    updated_at = Column(DateTime, default=beijing_now, onupdate=beijing_now)
    version = Column(Integer, nullable=False, default=1)

    __table_args__ = (
        Index("ux_seg_type_cidr", "segment_type", "cidr", unique=True),
        Index("ix_seg_type_status", "segment_type", "status"),
    )


class NetworkSegmentSystem(Base):
    """网段↔信息系统（TB-19）。"""

    __tablename__ = "network_segment_systems"

    segment_id = Column(
        Integer,
        ForeignKey("network_segments.id", ondelete="CASCADE"),
        primary_key=True,
    )
    system_id = Column(
        Integer,
        ForeignKey("business_systems.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    )
    created_by = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=beijing_now)


class AssetApiEndpoint(Base):
    """单资产 API 端点（TB-20）。"""

    __tablename__ = "asset_api_endpoints"

    id = Column(Integer, primary_key=True, autoincrement=True)
    asset_id = Column(
        Integer, ForeignKey("department_assets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    api_name = Column(String(64), nullable=True)
    api_purpose = Column(String(128), nullable=True)
    api_address = Column(String(256), nullable=True)
    port = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=beijing_now)


class AssetImportBatch(Base):
    """导入批次（TB-15，V7 §8.8）。

    状态机：PARSING → VALIDATED → IMPORTING → COMPLETED / COMPLETED_WITH_ERRORS / FAILED。
    """

    __tablename__ = "asset_import_batches"

    id = Column(Integer, primary_key=True, autoincrement=True)
    batch_no = Column(String(24), nullable=False, unique=True)
    template_code = Column(String(8), nullable=False)
    template_version = Column(String(8), nullable=False, default="v1.0")
    file_name = Column(String(255), nullable=False)
    file_size = Column(Integer, nullable=False, default=0)
    file_hash = Column(String(64), nullable=False, index=True)
    total_rows = Column(Integer, nullable=False, default=0)
    valid_rows = Column(Integer, nullable=False, default=0)
    error_rows = Column(Integer, nullable=False, default=0)
    imported_rows = Column(Integer, nullable=False, default=0)
    skipped_rows = Column(Integer, nullable=False, default=0)
    # PARSING/VALIDATED/IMPORTING/COMPLETED/COMPLETED_WITH_ERRORS/FAILED/CANCELLED
    status = Column(String(24), nullable=False, default="PARSING", index=True)
    # ERROR / SKIP
    duplicate_strategy = Column(String(16), nullable=False, default="ERROR")
    corrects_batch_no = Column(String(24), nullable=True)
    error_summary = Column(JSONB, nullable=True)
    operator_id = Column(Integer, nullable=False, index=True)
    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=beijing_now)
    # 原文件内容：部门对应关系补齐后可不重新上传直接重新校验
    file_content = Column(LargeBinary, nullable=True)
    # 列名识别结果（取自哪张表、列名在第几行、列对应了什么字段）
    detection = Column(JSONB, nullable=True)

    __table_args__ = (
        Index("ix_batch_status", "status"),
    )


class AssetImportRow(Base):
    """导入行（TB-16）。保留原始值、归一值、校验结果与写入目标。"""

    __tablename__ = "asset_import_rows"

    id = Column(Integer, primary_key=True, autoincrement=True)
    batch_id = Column(
        Integer,
        ForeignKey("asset_import_batches.id", ondelete="CASCADE"),
        nullable=False,
    )
    sheet_name = Column(String(64), nullable=False, default="Sheet1")
    row_no = Column(Integer, nullable=False)
    row_key = Column(String(128), nullable=True)
    raw_data = Column(JSONB, nullable=False, default=dict)
    normalized_data = Column(JSONB, nullable=True)
    # VALID / ERROR / DUPLICATE / SKIPPED
    validation_status = Column(String(16), nullable=False, index=True)
    error_code = Column(String(24), nullable=True)
    error_message = Column(String(500), nullable=True)
    target_table = Column(String(64), nullable=True)
    target_id = Column(Integer, nullable=True)
    created_at = Column(DateTime, nullable=False, default=beijing_now)

    __table_args__ = (
        Index("ux_import_row", "batch_id", "sheet_name", "row_no", unique=True),
        Index("ix_import_rows_batch_status", "batch_id", "validation_status"),
    )


class AssetImportDeptBinding(Base):
    """导入时部门名称与组织节点的对应关系。

    业务方 Excel 中的「所属单位 / 部门」按名称填写。名称能直接对上组织节点的自动匹配；
    对不上的由管理员在这里指定一次组织节点，之后的导入自动沿用。不改动组织架构本身。
    """

    __tablename__ = "asset_import_dept_bindings"

    id = Column(Integer, primary_key=True, autoincrement=True)
    # 业务方填写的部门名称（去首尾空白后唯一）
    dept_name = Column(String(255), nullable=False, unique=True)
    org_node_id = Column(Integer, nullable=False, index=True)
    created_by = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=beijing_now)
    updated_at = Column(DateTime, default=beijing_now, onupdate=beijing_now)
