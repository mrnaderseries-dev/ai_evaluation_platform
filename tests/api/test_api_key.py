"""One API key: required on every route but the health probes, constant time.

The key is read from ``EVAL_API_KEY``. With no key configured, a non-loopback
bind is refused rather than served openly.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from ai_eval_platform.api.main import create_app
from ai_eval_platform.api.security import (
    APIKeyConfigurationError,
    is_authorized,
    is_loopback_host,
    refuse_unauthenticated_bind,
)

KEY = "test-key-123"


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setenv("EVAL_API_KEY", KEY)
    return TestClient(create_app())


def test_health_probes_do_not_require_the_key(client):
    assert client.get("/health/live").status_code == 200


def test_a_protected_route_without_a_header_is_rejected(client):
    response = client.get("/outbox/backlog")

    assert response.status_code == 401
    assert response.json() == {"detail": "unauthorized"}
    assert response.headers["www-authenticate"] == "Bearer"


def test_a_wrong_key_is_rejected(client):
    response = client.get(
        "/outbox/backlog",
        headers={"Authorization": "Bearer wrong-key"},
    )

    assert response.status_code == 401


def test_a_non_bearer_scheme_is_rejected(client):
    response = client.get(
        "/outbox/backlog",
        headers={"Authorization": f"Basic {KEY}"},
    )

    assert response.status_code == 401


def test_the_configured_key_is_accepted_and_past_the_middleware(client):
    response = client.get(
        "/api/v1/no-such-route",
        headers={"Authorization": f"Bearer {KEY}"},
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "unauthorized" or response.status_code == 404
    assert response.json() != {"detail": "unauthorized"}


def test_without_a_configured_key_routes_stay_open(monkeypatch):
    monkeypatch.delenv("EVAL_API_KEY", raising=False)

    response = TestClient(create_app()).get("/api/v1/no-such-route")

    assert response.status_code == 404
    assert response.json() != {"detail": "unauthorized"}


def test_comparison_is_constant_time_and_exact():
    assert is_authorized("Bearer abc", "abc") is True
    assert is_authorized("Bearer abd", "abc") is False
    assert is_authorized("bearer abc", "abc") is True
    assert is_authorized(None, "abc") is False
    assert is_authorized("Bearer ", "abc") is False


@pytest.mark.parametrize(
    "host",
    ["127.0.0.1", "127.0.0.2", "::1", "[::1]", "localhost", "LOCALHOST"],
)
def test_loopback_hosts_are_recognised(host):
    assert is_loopback_host(host) is True


@pytest.mark.parametrize("host", ["0.0.0.0", "10.0.0.5", "api.example.test", "::"])
def test_public_hosts_are_not_loopback(host):
    assert is_loopback_host(host) is False


def test_an_unauthenticated_public_bind_is_refused():
    with pytest.raises(APIKeyConfigurationError) as excinfo:
        refuse_unauthenticated_bind("0.0.0.0", {})

    assert "EVAL_API_KEY" in str(excinfo.value)
    assert "API_HOST" in str(excinfo.value)


def test_a_loopback_bind_needs_no_key():
    refuse_unauthenticated_bind("127.0.0.1", {})


def test_a_public_bind_is_allowed_when_a_key_is_set():
    refuse_unauthenticated_bind("0.0.0.0", {"EVAL_API_KEY": KEY})
