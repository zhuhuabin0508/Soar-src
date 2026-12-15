"""D3 XDR 查询游标模型。

按 ``run_id + query_hash`` 记录分页查询进度：即使 Agent 单轮被预算截断、
多次调用工具，也能从上次的 page_token / last_id 继续，不重复拉取。
"""
from sqlalchemy import Column, DateTime, Integer, String, Text

from app.core.timezone import beijing_now
from app.database import Base


class XdrQueryCursor(Base):
    """一次 XDR 查询的分页游标与预算消耗记录。"""

    __tablename__ = "xdr_query_cursors"

    id = Column(Integer, primary_key=True, autoincrement=True)
    query_hash = Column(String(64), nullable=False, index=True, comment="method+path+query+body 归一化 SHA-256")
    run_id = Column(String(64), nullable=True, index=True, comment="分析运行/会话标识")
    agent_id = Column(Integer, nullable=True, index=True)
    device_id = Column(Integer, nullable=True, index=True)
    method = Column(String(8), nullable=False, default="POST")
    path = Column(String(512), nullable=False, default="")
    time_range = Column(Text, nullable=False, default="{}", comment="时间范围 JSON（便于审计）")
    filters_hash = Column(String(64), nullable=False, default="", index=True, comment="过滤条件 SHA-256")
    page_token = Column(String(1024), nullable=False, default="")
    last_id = Column(String(255), nullable=False, default="")
    pages_done = Column(Integer, nullable=False, default=0)
    rows_retrieved = Column(Integer, nullable=False, default=0)
    status = Column(String(16), nullable=False, default="active", index=True, comment="active/completed/failed")
    error = Column(Text, nullable=True, comment="最近一次失败原因（截断）")
    created_at = Column(DateTime, default=beijing_now)
    updated_at = Column(DateTime, default=beijing_now, onupdate=beijing_now)

    def __repr__(self) -> str:
        return (
            f"<XdrQueryCursor id={self.id} run={self.run_id!r} "
            f"path={self.path!r} status={self.status!r}>"
        )
