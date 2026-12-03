"""R5 归一化样本、回放门禁与证明 API。"""
import json
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.normalization_gate import proof_summary, replay_samples
from app.core.timezone import beijing_now
from app.database import get_db
from app.dependencies import get_current_user, require_permission
from app.models.normalization import NormalizationProof, NormalizationSample
from app.models.parse_strategy import ParseStrategy
from app.models.user import User

router = APIRouter(prefix="/ingest", tags=["normalization"])


class SampleBody(BaseModel):
    name: str = Field("", max_length=255)
    raw: str = Field(..., min_length=1, description="原始报文文本")
    expected_fields: list[str] = Field(default_factory=list)
    enabled: int = Field(1, ge=0, le=1)


class ReplayBody(BaseModel):
    use_draft: bool = Field(True, description="测试草稿副本（存在时）；False 测线上版本")
    threshold: Optional[float] = Field(None, ge=0, le=1)


def _get_strategy_or_404(db: Session, strategy_id: int) -> ParseStrategy:
    strat = db.query(ParseStrategy).filter(ParseStrategy.id == strategy_id).first()
    if not strat:
        raise HTTPException(status_code=404, detail="策略不存在")
    return strat


def _strategy_dict(strat: ParseStrategy, config: dict) -> dict:
    return {
        "id": strat.id,
        "strategy_name": strat.strategy_name,
        "device_type": strat.device_type,
        "version": strat.version,
        "config": config,
    }


def _load_config(strat: ParseStrategy, use_draft: bool) -> tuple[dict, str]:
    config = json.loads(strat.config) if strat.config else {}
    if use_draft and strat.draft_config:
        draft = json.loads(strat.draft_config)
        if isinstance(draft, dict):
            return draft, "draft"
    return config, "published"


def _sample_dict(row: NormalizationSample) -> dict:
    try:
        expected = json.loads(row.expected_fields or "[]")
    except (TypeError, ValueError):
        expected = []
    return {
        "id": row.id,
        "strategy_id": row.strategy_id,
        "name": row.name,
        "raw": row.raw,
        "expected_fields": expected if isinstance(expected, list) else [],
        "enabled": row.enabled,
        "created_by": row.created_by,
        "created_at": row.created_at.strftime("%Y-%m-%d %H:%M:%S") if row.created_at else None,
        "updated_at": row.updated_at.strftime("%Y-%m-%d %H:%M:%S") if row.updated_at else None,
    }


def _proof_dict(row: NormalizationProof) -> dict:
    def _load(text, default):
        try:
            return json.loads(text or "")
        except (TypeError, ValueError):
            return default

    return {
        "id": row.id,
        "strategy_id": row.strategy_id,
        "version_no": row.version_no,
        "sample_count": row.sample_count,
        "passed_count": row.passed_count,
        "failed_count": row.failed_count,
        "coverage": row.coverage,
        "min_coverage": row.min_coverage,
        "core_fields": _load(row.core_fields, []),
        "sample_hashes": _load(row.sample_hashes, []),
        "passed": bool(row.passed),
        "break_glass": bool(row.break_glass),
        "reason": row.reason,
        "created_by": row.created_by,
        "created_at": row.created_at.strftime("%Y-%m-%d %H:%M:%S") if row.created_at else None,
    }


@router.get(
    "/strategies/{strategy_id}/samples",
    dependencies=[Depends(require_permission("strategy", "view"))],
)
def list_samples(strategy_id: int, db: Session = Depends(get_db)) -> dict:
    _get_strategy_or_404(db, strategy_id)
    rows = (
        db.query(NormalizationSample)
        .filter(NormalizationSample.strategy_id == strategy_id)
        .order_by(NormalizationSample.id.asc())
        .all()
    )
    return {"items": [_sample_dict(r) for r in rows]}


@router.post(
    "/strategies/{strategy_id}/samples",
    dependencies=[Depends(require_permission("strategy", "edit"))],
    status_code=201,
)
def create_sample(
    strategy_id: int,
    body: SampleBody,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    _get_strategy_or_404(db, strategy_id)
    row = NormalizationSample(
        strategy_id=strategy_id,
        name=body.name.strip(),
        raw=body.raw,
        expected_fields=json.dumps(body.expected_fields, ensure_ascii=False),
        enabled=body.enabled,
        created_by=getattr(user, "username", "") or "",
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return _sample_dict(row)


@router.put(
    "/strategies/{strategy_id}/samples/{sample_id}",
    dependencies=[Depends(require_permission("strategy", "edit"))],
)
def update_sample(
    strategy_id: int,
    sample_id: int,
    body: SampleBody,
    db: Session = Depends(get_db),
) -> dict:
    row = (
        db.query(NormalizationSample)
        .filter(
            NormalizationSample.id == sample_id,
            NormalizationSample.strategy_id == strategy_id,
        )
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="样本不存在")
    row.name = body.name.strip()
    row.raw = body.raw
    row.expected_fields = json.dumps(body.expected_fields, ensure_ascii=False)
    row.enabled = body.enabled
    row.updated_at = beijing_now()
    db.commit()
    db.refresh(row)
    return _sample_dict(row)


@router.delete(
    "/strategies/{strategy_id}/samples/{sample_id}",
    dependencies=[Depends(require_permission("strategy", "edit"))],
    status_code=204,
)
def delete_sample(
    strategy_id: int,
    sample_id: int,
    db: Session = Depends(get_db),
) -> None:
    row = (
        db.query(NormalizationSample)
        .filter(
            NormalizationSample.id == sample_id,
            NormalizationSample.strategy_id == strategy_id,
        )
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="样本不存在")
    db.delete(row)
    db.commit()


@router.post(
    "/strategies/{strategy_id}/replay",
    dependencies=[Depends(require_permission("strategy", "edit"))],
)
def replay_strategy_samples(
    strategy_id: int,
    body: ReplayBody,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    """手动回放全部启用样本，记录一条证明（不发布）。"""
    strat = _get_strategy_or_404(db, strategy_id)
    config, using = _load_config(strat, body.use_draft)
    samples = (
        db.query(NormalizationSample)
        .filter(
            NormalizationSample.strategy_id == strategy_id,
            NormalizationSample.enabled == 1,
        )
        .order_by(NormalizationSample.id.asc())
        .all()
    )
    payload = [
        {
            "id": s.id,
            "name": s.name,
            "raw": s.raw,
            "expected_fields": s.expected_fields,
        }
        for s in samples
    ]
    verdict = replay_samples(
        _strategy_dict(strat, config),
        payload,
        threshold=body.threshold,
    )
    proof = NormalizationProof(
        **proof_summary(
            strategy_id,
            verdict,
            break_glass=False,
            created_by=getattr(user, "username", "") or "",
        )
    )
    db.add(proof)
    db.commit()
    db.refresh(proof)
    return {
        "using": using,
        "verdict": verdict,
        "proof": _proof_dict(proof),
    }


@router.get(
    "/strategies/{strategy_id}/proofs",
    dependencies=[Depends(require_permission("strategy", "view"))],
)
def list_proofs(
    strategy_id: int,
    limit: int = 50,
    db: Session = Depends(get_db),
) -> dict:
    _get_strategy_or_404(db, strategy_id)
    rows = (
        db.query(NormalizationProof)
        .filter(NormalizationProof.strategy_id == strategy_id)
        .order_by(NormalizationProof.id.desc())
        .limit(max(1, min(limit, 200)))
        .all()
    )
    return {"items": [_proof_dict(r) for r in rows]}
