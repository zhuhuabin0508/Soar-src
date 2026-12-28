"""单据审批的组织范围校验。

覆盖：范围内用户可确认入库；范围外用户对入库确认、入库退回、重新提交、
退库通过、退库驳回、撤回退库均得到 404，单据与资产状态保持不变。
"""
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import JSON, Integer, create_engine, event, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api.v1 import asset_v7
from app.api.v1.asset_v7 import BatchApproveIn, OrderActionIn
from app.database import Base
from app.models.asset_v7 import (
    AssetApiEndpoint,
    AssetDiscoveryLink,
    AssetDiscoveryMark,
    AssetFieldChange,
    AssetLifecycleOrder,
    AssetSystemRel,
    AssetTagDict,
    AssetTagRel,
    NetworkSegment,
)
from app.models.audit_log import AuditLog
from app.models.department_asset import DepartmentAsset
from app.models.org_node import OrgNode, UserOrgGrant
from app.models.role import Role
from app.models.std_asset import StdAssetHost, StdAssetSurface
from app.models.user import User

_TABLES = [
    User.__table__, Role.__table__, UserOrgGrant.__table__,
    StdAssetHost.__table__, StdAssetSurface.__table__, DepartmentAsset.__table__,
    AssetDiscoveryMark.__table__, AssetDiscoveryLink.__table__, AssetLifecycleOrder.__table__,
    AssetFieldChange.__table__, AssetSystemRel.__table__, AssetTagDict.__table__, AssetTagRel.__table__,
    OrgNode.__table__, AuditLog.__table__, AssetApiEndpoint.__table__, NetworkSegment.__table__,
]

_DEPT = 1
_OTHER_DEPT = 2
_DB = None


@pytest.fixture(autouse=True)
def db():
    global _DB
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)

    @event.listens_for(engine, "connect")
    def _register_pg_functions(dbapi_connection, _record):
        dbapi_connection.create_function("concat", -1, lambda *parts: "".join(str(p) for p in parts if p is not None))
        dbapi_connection.create_function("btrim", 1, lambda value: value.strip() if isinstance(value, str) else value)

    swapped = []
    for table in _TABLES:
        for column in table.columns:
            if isinstance(column.type, (ARRAY, JSONB)):
                swapped.append((column, column.type))
                column.type = JSON()
            elif column.primary_key and column.table.name.startswith("std_asset_"):
                swapped.append((column, column.type))
                column.type = Integer()
    Base.metadata.create_all(engine, tables=_TABLES)
    with engine.begin() as conn:
        for name in ("ux_asset_org_ip_mac", "ux_asset_org_ip_nomac"):
            conn.execute(text(f"DROP INDEX {name}"))
    session = sessionmaker(bind=engine, autoflush=False, autocommit=False)()
    session.add(OrgNode(id=_DEPT, name="运维部", status="active"))
    session.add(OrgNode(id=_OTHER_DEPT, name="教育局", status="active"))
    session.commit()
    _DB = session
    yield session
    _DB = None
    session.close()
    engine.dispose()
    for column, original_type in swapped:
        column.type = original_type


APPLICANT = User(id=1, username="applicant", password_hash="x", role="admin", is_active=True, data_scope_all=True)
# 普通用户：只看运维部（节点 1）
SCOPED = User(id=4, username="scoped", password_hash="x", role="analyst", is_active=True,
              data_scope_all=False, org_node_id=_DEPT)


def _asset(org_node_id, *, lifecycle="PENDING_INBOUND", review="PENDING", claim_id=None):
    asset = DepartmentAsset(
        asset_code=f"ZA-TEST-{org_node_id}-{lifecycle}",
        asset_name="测试资产",
        ip=f"10.0.{org_node_id}.1",
        mac=None,
        ipv6="",
        org_node_id=org_node_id,
        lifecycle_status=lifecycle,
        review_status=review,
        inbound_mode="MANUAL",
        claim_id=claim_id,
        version=1,
    )
    _DB.add(asset)
    _DB.commit()
    return asset


def _order(asset, order_type, *, status="PENDING", applicant_id=APPLICANT.id, order_no=None):
    seq = _DB.query(AssetLifecycleOrder).count() + 1
    order = AssetLifecycleOrder(
        order_no=order_no or f"{'RK' if order_type == 'INBOUND' else 'TK'}-TEST-{seq:04d}",
        order_type=order_type,
        asset_id=asset.id,
        status=status,
        applicant_id=applicant_id,
        version=1,
    )
    _DB.add(order)
    _DB.commit()
    return order


def _status(order_no):
    return _DB.query(AssetLifecycleOrder).filter(AssetLifecycleOrder.order_no == order_no).first()


def _expect_404(func, *args, **kwargs):
    with pytest.raises(HTTPException) as exc:
        func(*args, **kwargs)
    assert exc.value.status_code == 404


def test_approve_inbound_in_scope():
    asset = _asset(_DEPT)
    order = _order(asset, "INBOUND")
    result = asset_v7.approve_inbound(
        order.order_no, OrderActionIn(version=None), db=_DB, current=SCOPED,
    )
    assert result["order_no"] == order.order_no
    _DB.refresh(asset)
    _DB.refresh(order)
    assert asset.lifecycle_status == "IN_USE"
    assert order.status == "APPROVED"


def test_approve_inbound_out_of_scope_keeps_state():
    asset = _asset(_OTHER_DEPT)
    order = _order(asset, "INBOUND")
    _expect_404(
        asset_v7.approve_inbound, order.order_no, OrderActionIn(version=None),
        db=_DB, current=SCOPED,
    )
    _DB.refresh(order)
    _DB.refresh(asset)
    assert order.status == "PENDING"
    assert asset.lifecycle_status == "PENDING_INBOUND"


def test_reject_inbound_out_of_scope_keeps_state():
    asset = _asset(_OTHER_DEPT)
    order = _order(asset, "INBOUND")
    _expect_404(
        asset_v7.reject_inbound,
        order.order_no,
        OrderActionIn(version=None, reason="资料不完整需要补充"),
        db=_DB, current=SCOPED,
    )
    _DB.refresh(order)
    _DB.refresh(asset)
    assert order.status == "PENDING"
    assert asset.review_status == "PENDING"


def test_resubmit_inbound_out_of_scope_keeps_state():
    asset = _asset(_OTHER_DEPT, review="REJECTED")
    order = _order(asset, "INBOUND", status="REJECTED", applicant_id=SCOPED.id)
    _expect_404(
        asset_v7.resubmit_inbound, order.order_no, OrderActionIn(version=None),
        db=_DB, current=SCOPED,
    )
    _DB.refresh(order)
    assert order.status == "REJECTED"


def test_approve_outbound_out_of_scope_keeps_state():
    asset = _asset(_OTHER_DEPT, lifecycle="IN_USE", review="APPROVED")
    order = _order(asset, "OUTBOUND")
    _expect_404(
        asset_v7.approve_outbound, order.order_no, OrderActionIn(version=None),
        db=_DB, current=SCOPED,
    )
    _DB.refresh(order)
    _DB.refresh(asset)
    assert order.status == "PENDING"
    assert asset.lifecycle_status == "IN_USE"


def test_reject_outbound_out_of_scope_keeps_state():
    asset = _asset(_OTHER_DEPT, lifecycle="IN_USE", review="APPROVED")
    order = _order(asset, "OUTBOUND")
    _expect_404(
        asset_v7.reject_outbound,
        order.order_no,
        OrderActionIn(version=None, reason="用途仍在使用中不能退库"),
        db=_DB, current=SCOPED,
    )
    _DB.refresh(order)
    assert order.status == "PENDING"


def _detail_404(func, *args, **kwargs):
    with pytest.raises(HTTPException) as exc:
        func(*args, **kwargs)
    assert exc.value.status_code == 404
    return exc.value.detail


def test_processed_order_out_of_scope_same_404_as_missing():
    # 已处理过的单据：范围外看到的提示必须与单号不存在完全一致，不能返回 409
    asset = _asset(_OTHER_DEPT, lifecycle="IN_USE", review="APPROVED")
    order = _order(asset, "INBOUND", status="APPROVED")
    missing = _detail_404(
        asset_v7.approve_inbound, "RK-TEST-NOT-EXIST", OrderActionIn(version=None),
        db=_DB, current=SCOPED,
    )
    processed = _detail_404(
        asset_v7.approve_inbound, order.order_no, OrderActionIn(version=None),
        db=_DB, current=SCOPED,
    )
    assert processed == missing
    _DB.refresh(order)
    assert order.status == "APPROVED"


def test_resubmit_by_non_applicant_out_of_scope_returns_404():
    # 非原提交人 + 范围外：返回 404，而不是 403「只有原提交人」
    asset = _asset(_OTHER_DEPT, review="REJECTED")
    order = _order(asset, "INBOUND", status="REJECTED")
    _detail_404(
        asset_v7.resubmit_inbound, order.order_no, OrderActionIn(version=None),
        db=_DB, current=SCOPED,
    )
    _DB.refresh(order)
    assert order.status == "REJECTED"


def test_batch_approve_out_of_scope_reports_not_found():
    asset = _asset(_OTHER_DEPT)
    order = _order(asset, "INBOUND")
    result = asset_v7.batch_approve_inbound(
        BatchApproveIn(orders=[{"order_no": order.order_no}]), db=_DB, current=SCOPED,
    )
    assert result["success"] == []
    assert len(result["failed"]) == 1
    assert "不存在" in result["failed"][0]["reason"]
    _DB.refresh(order)
    assert order.status == "PENDING"


def test_cancel_outbound_out_of_scope_keeps_state():
    # 申请人是范围受限用户，但资产已不在其范围内：应 404，而不是 403
    asset = _asset(_OTHER_DEPT, lifecycle="IN_USE", review="APPROVED")
    order = _order(asset, "OUTBOUND", applicant_id=SCOPED.id)
    _expect_404(
        asset_v7.cancel_outbound, order.order_no, OrderActionIn(version=None),
        db=_DB, current=SCOPED,
    )
    _DB.refresh(order)
    assert order.status == "PENDING"
