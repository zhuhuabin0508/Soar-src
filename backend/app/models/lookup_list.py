"""L4 LookupList 模型：可复用的 IP/域名/字符串名单。"""
from sqlalchemy import Column, DateTime, Integer, String, Text, UniqueConstraint

from app.core.timezone import beijing_now
from app.database import Base


class LookupList(Base):
    """名单（CDB 思想的简化版）：策略/规则通过名称引用，避免大列表内联。"""

    __tablename__ = "lookup_lists"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(128), nullable=False, unique=True, index=True, comment="名单唯一名称（条件引用）")
    list_type = Column(String(16), nullable=False, default="ip", comment="ip / domain / string")
    description = Column(String(500), nullable=False, default="")
    values = Column(Text, nullable=False, default="[]", comment="名单值 JSON 数组")
    version = Column(Integer, nullable=False, default=1, comment="每次变更 +1，供缓存失效")
    source = Column(String(32), nullable=False, default="manual", comment="manual/import/api")
    enabled = Column(Integer, nullable=False, default=1)
    updated_by = Column(String(64), nullable=False, default="")
    created_at = Column(DateTime, default=beijing_now)
    updated_at = Column(DateTime, default=beijing_now, onupdate=beijing_now)

    def __repr__(self) -> str:
        return f"<LookupList id={self.id} name={self.name!r} type={self.list_type!r} v{self.version}>"


class LookupListVersion(Base):
    """名单版本快照（创建/更新/回滚时生成，用于审计与回滚）。"""

    __tablename__ = "lookup_list_versions"
    __table_args__ = (
        UniqueConstraint("list_id", "version_no", name="uq_lookup_list_version_no"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    list_id = Column(Integer, nullable=False, index=True)
    version_no = Column(Integer, nullable=False, comment="快照对应的名单版本号")
    name = Column(String(128), nullable=False, default="")
    list_type = Column(String(16), nullable=False, default="ip")
    description = Column(String(500), nullable=False, default="")
    values = Column(Text, nullable=False, default="[]")
    value_count = Column(Integer, nullable=False, default=0)
    remark = Column(String(500), nullable=False, default="")
    created_by = Column(String(64), nullable=False, default="")
    created_at = Column(DateTime, default=beijing_now, index=True)

    def __repr__(self) -> str:
        return (
            f"<LookupListVersion list={self.list_id} v{self.version_no} "
            f"count={self.value_count}>"
        )

