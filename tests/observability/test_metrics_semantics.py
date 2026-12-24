"""Metric semantics, label safety and both-backend checks."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import uuid

import pytest

from ai_eval_platform.observability import metrics
from ai_eval_platform.observability.metrics import Counter, Histogram

from tests.observability.helpers import histogram, label_values, sample, samples, series_count


def _name(prefix: str) -> str:
    return f"test_{prefix}_{uuid.uuid4().hex[:10]}"


def test_counter_never_decreases():
    name = f"{_name('counter')}_total"
    metric = Counter(name, "counter for a test")

    metric.inc(2)
    first = sample(name)
    metric.inc(3)
    second = sample(name)
    metric.inc(0)

    assert first == 2
    assert second == 5
    assert sample(name) == 5


def test_histogram_buckets_are_cumulative_and_sum_count_agree():
    name = _name("histogram")
    metric = Histogram(name, "histogram for a test", buckets=(0.1, 1.0))
    observed = [0.05, 0.5, 2.0, 2.0]

    for value in observed:
        metric.observe(value)

    result = histogram(name)

    assert result["count"] == len(observed)
    assert result["sum"] == pytest.approx(sum(observed))
    finite = {
        float(bound): count
        for bound, count in result["buckets"].items()
        if bound != "+Inf"
    }
    assert finite[0.1] == 1
    assert finite[1.0] == 2
    assert result["buckets"]["+Inf"] == 4

    ordered = [
        finite[0.1],
        finite[1.0],
        result["buckets"]["+Inf"],
    ]
    assert ordered == sorted(ordered)


def test_label_values_are_capped_and_unknown_labels_are_rejected():
    metrics.record_job_failure("E" * 500)

    values = [
        labels["error_type"]
        for _, labels, _ in samples()
        if labels.get("error_type", "").startswith("EEE")
    ]

    assert values
    assert all(len(value) <= 60 for value in values)

    metric = Counter(_name("labels"), "labels", ("outcome",))

    with pytest.raises(ValueError):
        metric.labels(bogus="x")

    with pytest.raises(ValueError):
        metric.labels(outcome="ok", extra="x")


def test_a_broken_label_value_cannot_raise_through_a_record_helper():
    class Unprintable:
        def __str__(self):
            raise RuntimeError("cannot render label")

    metrics.record_job_failure(Unprintable())
    metrics.record_http_request(
        method="GET",
        route="/health/live",
        status=200,
        duration_seconds=0.001,
    )


def test_safe_route_labels_are_templates_and_never_identifiers():
    route = "/api/v1/release/executions/{" + "execution_id}"
    metrics.record_http_request(
        method="GET",
        route=route,
        status=200,
        duration_seconds=0.001,
    )

    assert sample("ai_eval_http_requests_total", route=route, method="GET", status="200")

    for path in (
        "/api/v1/release/executions/" + str(uuid.uuid4()),
        "/api/v1/things/0123456789abcdef0123",
        "/users/a@b.com",
        "/hosts/10.0.0.1",
    ):
        metrics.record_http_request(
            method="GET",
            route=path,
            status=404,
            duration_seconds=0.001,
        )

    assert not any(
        value.startswith("/api/v1/release/executions/")
        and "{" not in value
        for value in label_values()
    )


@pytest.mark.parametrize("backend", ["fallback", "prometheus"])
def test_the_same_assertions_hold_for_both_backends(backend):
    if backend == "prometheus" and importlib.util.find_spec("prometheus_client") is None:
        pytest.skip(
            "prometheus-client is not installed; network installs are disabled, "
            "so the real-client path cannot be exercised here."
        )

    script = """
from ai_eval_platform.observability import metrics
metrics.record_job_claimed()
print("BACKEND", metrics.HAS_PROMETHEUS_CLIENT)
print(metrics.render().decode("utf-8"))
"""

    environment = dict(os.environ)
    environment["AI_EVAL_METRICS_BACKEND"] = backend

    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        env=environment,
        timeout=60,
    )

    assert result.returncode == 0, result.stderr
    output = result.stdout
    expected = "True" if backend == "prometheus" else "False"
    assert f"BACKEND {expected}" in output
    assert "ai_eval_jobs_claimed_total" in output
    assert series_count(output) > 0
