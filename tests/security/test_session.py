"""Session tokens are random, stored as digests, and expire."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from ai_eval_platform.security.session import (
    DEFAULT_SESSION_TTL_SECONDS,
    MAXIMUM_SESSION_TTL_SECONDS,
    MINIMUM_SESSION_TTL_SECONDS,
    SessionError,
    SessionPolicy,
    cookie_parameters,
    expires_at,
    hash_token,
    is_active,
    issue_token,
)


def test_tokens_are_unique_and_not_stored_verbatim():
    first = issue_token()
    second = issue_token()

    assert first != second
    assert len(first) >= 32
    digest = hash_token(first)
    assert digest != first
    assert len(digest) == 64


def test_hash_token_rejects_empty_values():
    with pytest.raises(SessionError):
        hash_token("")

    with pytest.raises(SessionError):
        hash_token("   ")


def test_active_only_before_expiry_and_after_revocation():
    now = datetime.now(timezone.utc)

    assert is_active(expires_at=now + timedelta(minutes=1), revoked_at=None, now=now)
    assert not is_active(expires_at=now - timedelta(seconds=1), revoked_at=None, now=now)
    assert not is_active(
        expires_at=now + timedelta(minutes=1),
        revoked_at=now,
        now=now,
    )
    assert not is_active(expires_at=None, revoked_at=None, now=now)


def test_naive_expiry_is_compared_as_utc():
    now = datetime.now(timezone.utc)
    naive = (now + timedelta(minutes=5)).replace(tzinfo=None)

    assert is_active(expires_at=naive, revoked_at=None, now=now)


def test_policy_bounds_are_enforced():
    with pytest.raises(SessionError):
        SessionPolicy(ttl_seconds=MINIMUM_SESSION_TTL_SECONDS - 1)

    with pytest.raises(SessionError):
        SessionPolicy(ttl_seconds=MAXIMUM_SESSION_TTL_SECONDS + 1)

    assert SessionPolicy().ttl_seconds == DEFAULT_SESSION_TTL_SECONDS


def test_cookie_parameters_are_hardened():
    parameters = cookie_parameters(SessionPolicy(ttl_seconds=600, cookie_secure=True))

    assert parameters["httponly"] is True
    assert parameters["secure"] is True
    assert parameters["samesite"] == "lax"
    assert parameters["path"] == "/"


def test_expiry_uses_the_policy_lifetime():
    issued = datetime.now(timezone.utc)
    policy = SessionPolicy(ttl_seconds=120)

    assert expires_at(issued, policy) == issued + timedelta(seconds=120)
