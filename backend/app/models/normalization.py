"""R5 归一化真实样本与回放证明模型。"""
from sqlalchemy import Column, DateTime, Float, Integer, String, Text

from app.core.timezone import beijing_now
from app.database import Base


class NormalizationSample(Base):
    """解析模板的真实样本（脱敏后的原始报文）。"""

    __tablename__ = "normalization_samples"

    id = Column(Integer, primary_key=True, autoincrement=True)
    strategy_id = Column(Integer, nullable=False, index=True, comment="所属解析模板 ID")
    name = Column(String(255), nullable=False, default="", comment="样本名称/说明")
    raw = Column(Text, nullable=False, comment="原始报文文本（JSON 或纯文本）")
    expected_fields = Column(Text, nullable=False, default="[]", comment="期望非空字段 JSON 数组")
    enabled = Column(Integer, nullable=False, default=1)
    created_by = Column(String(64), nullable=False, default="")
    created_at = Column(DateTime, default=beijing_now)
    updated_at = Column(DateTime, default=beijing_now, onupdate=beijing_now)

    def __repr__(self) -> str:
        return f"<NormalizationSample id={self.id} strategy={self.strategy_id} name={self.name!r}>"


class NormalizationProof(Base):
    """一次样本回放的门禁证明（发布前/手动回放均记录）。"""

    __tablename__ = "normalization_proofs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    strategy_id = Column(Integer, nullable=False, index=True)
    version_no = Column(Integer, nullable=True, comment="发布版本号（手动回放时为空）")
    sample_count = Column(Integer, nullable=False, default=0)
    passed_count = Column(Integer, nullable=False, default=0)
    failed_count = Column(Integer, nullable=False, default=0)
    coverage = Column(Float, nullable=False, default=0.0, comment="核心字段平均覆盖率 0~1")
    min_coverage = Column(Float, nullable=False, default=0.9, comment="门禁阈值")
    core_fields = Column(Text, nullable=False, default="[]", comment="核心字段清单 JSON")
    sample_hashes = Column(Text, nullable=False, default="[]", comment="样本 SHA-256 列表 JSON")
    details = Column(Text, nullable=False, default="[]", comment="逐样本回放明细 JSON")
    passed = Column(Integer, nullable=False, default=0)
    break_glass = Column(Integer, nullable=False, default=0, comment="是否破例放行")
    reason = Column(String(500), nullable=False, default="")
    created_by = Column(String(64), nullable=False, default="")
    created_at = Column(DateTime, default=beijing_now)

    def __repr__(self) -> str:
        return (
            f"<NormalizationProof id={self.id} strategy={self.strategy_id} "
            f"passed={bool(self.passed)} coverage={self.coverage:.2f}>"
        )
