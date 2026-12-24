"""A SQLite database with four users and a denied-attempt audit factory."""

from __future__ import annotations

from contextlib import contextmanager

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ai_eval_platform.security.audit import DeniedAttemptAuditWriter
from ai_eval_platform.storage.models import Base, OIDCIdentity, User

ISSUER = "https://idp.example.test"

USER_IDS = {
    "owner": "user-owner",
    "admin": "user-admin",
    "editor": "user-editor",
    "viewer": "user-viewer",
    "stranger": "user-stranger",
}


@pytest.fixture()
def engine():
    eng = create_engine(
        "sqlite+pysqlite:///:memory:",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(eng)

    try:
        yield eng
    finally:
        eng.dispose()


@pytest.fixture()
def session(engine):
    with Session(engine, expire_on_commit=False, autoflush=False) as db:
        yield db


@pytest.fixture()
def denied_writer(engine):
    @contextmanager
    def factory():
        with Session(engine, expire_on_commit=False, autoflush=False) as db:
            try:
                yield db
                db.commit()
            except Exception:
                db.rollback()
                raise

    return DeniedAttemptAuditWriter(factory)


@pytest.fixture()
def users(session):
    for key, user_id in USER_IDS.items():
        session.add(User(user_id=user_id, display_name=key.title(), status="active"))
        session.add(
            OIDCIdentity(
                identity_id=f"identity-{key}",
                user_id=user_id,
                issuer=ISSUER,
                subject=f"subject-{key}",
                email=f"{key}@example.test",
                email_verified=True,
                display_name=key.title(),
            )
        )

    session.commit()
    return dict(USER_IDS)
