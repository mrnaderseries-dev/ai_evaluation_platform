"""The optional metrics server on a real loopback socket."""

from __future__ import annotations

import urllib.error
import urllib.request

import pytest

from ai_eval_platform.observability.metrics import (
    DEFAULT_METRICS_HOST,
    start_metrics_server,
)


def test_server_binds_loopback_serves_metrics_and_stops_cleanly():
    server = start_metrics_server(port=0)

    if server is None:
        pytest.skip("the metrics server could not bind port 0 on this host")

    try:
        assert server.host == DEFAULT_METRICS_HOST
        assert server.port > 0

        with urllib.request.urlopen(
            f"http://{server.host}:{server.port}/metrics", timeout=5
        ) as response:
            body = response.read().decode("utf-8")
            content_type = response.headers.get("Content-Type", "")

            assert response.status == 200
            assert "text/plain" in content_type
            assert "ai_eval_" in body
    finally:
        server.shutdown()

    with pytest.raises((urllib.error.URLError, ConnectionError, OSError)):
        urllib.request.urlopen(
            f"http://{server.host}:{server.port}/metrics", timeout=1
        )
