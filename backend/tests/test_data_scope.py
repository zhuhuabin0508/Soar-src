"""组织数据范围函数单元测试。

覆盖：所属节点（含下级开关）、节点授权（查看/维护）、含下级实时展开、
空范围、全量、停用用户、过期授权，以及组织树维护范围。
"""
import os
import sys
from datetime import timedelta

sys.path.insert(
    0,
    "/app" if os.path.isdir("/app") else os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
)

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.data_scope import (
    assert_in_scope,
    resolve_org_maintain_scope,
    resolve_org_scope,
)
from app.core.timezone import beijing_now
from app.database import Base
from app.models.org_node import OrgNode, UserOrgGrant
from app.models.role import Role
from app.models.user import User

_engine = create_engine(
    "sqlite://",
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
_SessionLocal = sessionmaker(bind=_engine, autoflush=False, autocommit=False)
_TABLES = [User.__table__, Role.__table__, OrgNode.__table__, UserOrgGrant.__table__]


def setup_function():
    Base.metadata.drop_all(_engine, tables=_TABLES)
    Base.metadata.create_all(_engine, tables=_TABLES)


def _node(db, name: str, parent_id: int | None = None, status: str = "active") -> OrgNode:
    node = OrgNode(name=name, parent_id=parent_id, status=status)
    db.add(node)
    db.commit()
    db.refresh(node)
    return node


def _user(
    db,
    username: str,
    org_node_id: int | None = None,
    *,
    role: str = "analyst",
    role_id: int | None = None,
    data_scope_all: bool = False,
    org_include_descendants: bool = False,
    is_active: bool = True,
) -> User:
    user = User(
        username=username,
        password_hash="x",
        role=role,
        role_id=role_id,
        org_node_id=org_node_id,
        data_scope_all=data_scope_all,
        org_include_descendants=org_include_descendants,
        is_active=is_active,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def test_user_sees_own_node_only():
    db = _SessionLocal()
    try:
        node_a = _node(db, "A")
        node_b = _node(db, "B")
        user = _user(db, "u1", node_a.id)

        scope = resolve_org_scope(db, user)
        assert scope.all is False
        assert scope.node_ids == frozenset({node_a.id})
        assert assert_in_scope(node_a.id, scope) is True
        assert assert_in_scope(node_b.id, scope) is False
        assert assert_in_scope(None, scope) is False
    finally:
        db.close()


def test_include_descendants_expands_new_child():
    db = _SessionLocal()
    try:
        node_a = _node(db, "A")
        user = _user(db, "u1", node_a.id)
        db.add(UserOrgGrant(
            user_id=user.id,
            org_node_id=node_a.id,
            include_descendants=True,
        ))
        db.commit()

        scope = resolve_org_scope(db, user)
        assert scope.node_ids == frozenset({node_a.id})

        child = _node(db, "A-1", parent_id=node_a.id)
        scope = resolve_org_scope(db, user)
        assert scope.node_ids == frozenset({node_a.id, child.id})
    finally:
        db.close()


def test_empty_scope_for_user_without_node():
    db = _SessionLocal()
    try:
        user = _user(db, "u1", None)
        scope = resolve_org_scope(db, user)
        assert scope.all is False
        assert scope.node_ids == frozenset()
        assert scope.is_empty is True
    finally:
        db.close()


def test_admin_data_scope_all():
    db = _SessionLocal()
    try:
        root = _node(db, "ROOT")
        user = _user(
            db, "admin1", root.id, role="admin", data_scope_all=True
        )
        scope = resolve_org_scope(db, user)
        assert scope.all is True
    finally:
        db.close()


def test_non_admin_data_scope_all_ignored():
    db = _SessionLocal()
    try:
        node_a = _node(db, "A")
        user = _user(
            db, "u1", node_a.id, role="analyst", data_scope_all=True
        )
        scope = resolve_org_scope(db, user)
        assert scope.all is False
        assert scope.node_ids == frozenset({node_a.id})
    finally:
        db.close()


def test_inactive_user_empty():
    db = _SessionLocal()
    try:
        node_a = _node(db, "A")
        user = _user(db, "u1", node_a.id, is_active=False)
        scope = resolve_org_scope(db, user)
        assert scope.all is False
        assert scope.node_ids == frozenset()
    finally:
        db.close()


def test_expired_grant_ignored():
    db = _SessionLocal()
    try:
        node_a = _node(db, "A")
        node_b = _node(db, "B")
        user = _user(db, "u1", node_a.id)
        db.add(UserOrgGrant(
            user_id=user.id,
            org_node_id=node_b.id,
            expires_at=beijing_now() - timedelta(days=1),
        ))
        db.commit()

        scope = resolve_org_scope(db, user)
        assert node_b.id not in scope.node_ids
        assert scope.node_ids == frozenset({node_a.id})
    finally:
        db.close()


def test_maintain_scope_admin_all():
    db = _SessionLocal()
    try:
        user = _user(db, "admin1", None, role="admin")
        scope = resolve_org_maintain_scope(db, user)
        assert scope.all is True
    finally:
        db.close()


def test_own_node_include_descendants():
    db = _SessionLocal()
    try:
        node_a = _node(db, "A")
        child = _node(db, "A-1", parent_id=node_a.id)
        node_b = _node(db, "B")
        user = _user(
            db, "u1", node_a.id, role="analyst", org_include_descendants=True
        )

        scope = resolve_org_scope(db, user)
        assert scope.node_ids == frozenset({node_a.id, child.id})
        assert node_b.id not in scope.node_ids
    finally:
        db.close()


def test_view_disabled_grant_ignored():
    db = _SessionLocal()
    try:
        node_a = _node(db, "A")
        node_b = _node(db, "B")
        user = _user(db, "u1", node_a.id)
        db.add(UserOrgGrant(
            user_id=user.id,
            org_node_id=node_b.id,
            can_view=False,
            can_maintain=True,
        ))
        db.commit()

        scope = resolve_org_scope(db, user)
        assert scope.node_ids == frozenset({node_a.id})
    finally:
        db.close()


def test_maintain_scope_by_node_grants():
    db = _SessionLocal()
    try:
        node_a = _node(db, "A")
        child = _node(db, "A-1", parent_id=node_a.id)
        node_b = _node(db, "B")
        role = Role(
            name="org_viewer",
            permissions={"org": ["view"]},
            is_system=False,
        )
        db.add(role)
        db.commit()
        db.refresh(role)
        user = _user(db, "u1", None, role_id=role.id)
        db.add(UserOrgGrant(
            user_id=user.id,
            org_node_id=node_a.id,
            include_descendants=True,
            can_view=True,
            can_maintain=True,
        ))
        db.add(UserOrgGrant(
            user_id=user.id,
            org_node_id=node_b.id,
            can_view=True,
            can_maintain=False,
        ))
        db.commit()

        scope = resolve_org_maintain_scope(db, user)
        assert scope.all is False
        assert scope.node_ids == frozenset({node_a.id, child.id})
        assert node_b.id not in scope.node_ids
    finally:
        db.close()


def test_maintain_scope_global_edit():
    db = _SessionLocal()
    try:
        node_a = _node(db, "A")
        role = Role(
            name="org_admin",
            permissions={"org": ["view", "edit"]},
            is_system=False,
        )
        db.add(role)
        db.commit()
        db.refresh(role)
        user = _user(db, "u1", node_a.id, role_id=role.id)

        scope = resolve_org_maintain_scope(db, user)
        assert scope.all is True
    finally:
        db.close()
