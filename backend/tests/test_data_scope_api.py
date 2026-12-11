"""数据范围摘要 API 测试：范围提示数据与页面口径一致。"""
import os
import sys

sys.path.insert(
    0,
    "/app" if os.path.isdir("/app") else os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
)

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.v1.data_scope import router as data_scope_router
from app.database import Base, get_db
from app.dependencies import get_current_user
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

_app = FastAPI()
_app.include_router(data_scope_router)


def setup_function():
    Base.metadata.drop_all(_engine, tables=_TABLES)
    Base.metadata.create_all(_engine, tables=_TABLES)


def _node(db, name: str, parent_id: int | None = None) -> OrgNode:
    node = OrgNode(name=name, parent_id=parent_id, status="active")
    db.add(node)
    db.commit()
    db.refresh(node)
    db.expunge(node)
    return node


def _user(
    db,
    username: str,
    *,
    org_node_id: int | None = None,
    include_descendants: bool = False,
    admin: bool = False,
) -> User:
    user = User(
        username=username,
        password_hash="x",
        role="admin" if admin else "analyst",
        org_node_id=org_node_id,
        org_include_descendants=include_descendants,
        data_scope_all=admin,
        is_active=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    db.expunge(user)
    return user


def _client(current_user: User) -> TestClient:
    def _override_db():
        db = _SessionLocal()
        try:
            yield db
        finally:
            db.close()

    _app.dependency_overrides[get_db] = _override_db
    _app.dependency_overrides[get_current_user] = lambda: current_user
    return TestClient(_app)


def test_summary_lists_own_node_and_descendants():
    db = _SessionLocal()
    try:
        root = _node(db, "研发部")
        _node(db, "平台组", root.id)
        user = _user(db, "u1", org_node_id=root.id, include_descendants=True)
        client = _client(user)

        res = client.get("/data-scope/summary")
        assert res.status_code == 200
        body = res.json()
        assert body["all"] is False
        assert body["node_count"] == 2
        assert body["node_names"] == ["研发部", "平台组"]
        assert body["truncated"] is False
    finally:
        db.close()


def test_summary_admin_returns_all():
    db = _SessionLocal()
    try:
        root = _node(db, "研发部")
        user = _user(db, "admin", org_node_id=root.id, admin=True)
        client = _client(user)

        body = client.get("/data-scope/summary").json()
        assert body == {
            "all": True,
            "node_count": 0,
            "node_names": [],
            "truncated": False,
        }
    finally:
        db.close()


def test_summary_without_org_node_is_empty():
    db = _SessionLocal()
    try:
        user = _user(db, "newbie")
        client = _client(user)

        body = client.get("/data-scope/summary").json()
        assert body["all"] is False
        assert body["node_count"] == 0
        assert body["node_names"] == []
    finally:
        db.close()
