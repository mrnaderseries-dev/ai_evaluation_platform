"""Prometheus metrics with a dependency-free fallback.

The module exposes a small, typed facade (``Counter``, ``Gauge``,
``Histogram``) and a text exposition function. When ``prometheus-client`` is
installed the facade delegates to it; when it is not, an internal registry
renders the same ``text/plain; version=0.0.4`` format. Call sites are identical
either way, and importing this module performs no I/O.

Cardinality
-----------
Only bounded values are used as label values: a route template (never the raw
path), an HTTP status, a delivery outcome, a decision, an error class name, a
component or a topic. Execution, run, agent-version, event and owner identifiers
are deliberately absent from every label set.

Failure isolation
-----------------
Every ``record_*`` helper swallows its own exceptions, and rendering catches a
broken collector. Observability can therefore be down without taking a request,
a job, a record or a relay pass with it.

Database-backed gauges
----------------------
``register_database_gauges`` installs one refresher that runs at most once per
interval (five seconds by default) while a scrape is being rendered. Each
refresh is a grouped count and a ``MIN(created_at)``, never a table scan of row
data, and a failed refresh leaves the previous values in place.
"""

from __future__ import annotations

import os
import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
from typing import Any, Callable

METRICS_BACKEND_ENV = "AI_EVAL_METRICS_BACKEND"
_REQUESTED_BACKEND = os.getenv(METRICS_BACKEND_ENV, "auto").strip().lower()

try:
    from prometheus_client import (
        Counter as _PrometheusCounter,
        Gauge as _PrometheusGauge,
        Histogram as _PrometheusHistogram,
        generate_latest as _prometheus_generate_latest,
    )

    _PROMETHEUS_IMPORTED = True
except Exception:
    _PROMETHEUS_IMPORTED = False

HAS_PROMETHEUS_CLIENT = (
    _PROMETHEUS_IMPORTED and _REQUESTED_BACKEND != "fallback"
)

PREFIX = "ai_eval_"
CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"
DEFAULT_BUCKETS = (
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    2.5,
    5.0,
    10.0,
)
DEFAULT_REFRESH_SECONDS = 5.0
METRICS_PORT_ENV = "AI_EVAL_METRICS_PORT"
METRICS_HOST_ENV = "AI_EVAL_METRICS_HOST"
DEFAULT_METRICS_HOST = "127.0.0.1"


def _escape_label(value: Any) -> str:
    return (
        str(value)
        .replace("\\", "\\\\")
        .replace("\n", "\\n")
        .replace('"', '\\"')
    )


def _format_value(value: float) -> str:
    if value != value or value in (float("inf"), float("-inf")):
        return "0"

    if float(value).is_integer():
        return str(int(value))

    return repr(float(value))


def _render_labels(names: tuple[str, ...], values: tuple[str, ...], extra: str = "") -> str:
    parts = [f'{name}="{_escape_label(value)}"' for name, value in zip(names, values)]

    if extra:
        parts.append(extra)

    return "{" + ",".join(parts) + "}" if parts else ""


class _HistogramState:
    __slots__ = ("counts", "total", "count")

    def __init__(self, buckets: int) -> None:
        self.counts = [0] * buckets
        self.total = 0.0
        self.count = 0


class _FallbackMetric:
    """A minimal counter/gauge/histogram with Prometheus text rendering."""

    def __init__(
        self,
        name: str,
        documentation: str,
        labelnames: tuple[str, ...],
        kind: str,
        buckets: tuple[float, ...] = (),
    ) -> None:
        self.name = name
        self.documentation = documentation
        self.labelnames = tuple(labelnames)
        self.kind = kind
        self.buckets = tuple(buckets)
        self._values: dict[tuple[str, ...], Any] = {}
        self._series_locks: dict[tuple[str, ...], threading.Lock] = {}
        self._lock = threading.Lock()
        _FALLBACK_METRICS.append(self)

    def _series_lock(self, key: tuple[str, ...]) -> threading.Lock:
        lock = self._series_locks.get(key)

        if lock is not None:
            return lock

        with self._lock:
            lock = self._series_locks.get(key)

            if lock is None:
                lock = threading.Lock()
                self._series_locks[key] = lock

        return lock

    def _key(self, labels: dict[str, Any]) -> tuple[str, ...]:
        if set(labels) != set(self.labelnames):
            raise ValueError(
                f"{self.name} expects labels {self.labelnames}, got "
                f"{tuple(sorted(labels))}"
            )

        return tuple(str(labels[name]) for name in self.labelnames)

    def inc(self, labels: dict[str, Any], amount: float = 1.0) -> None:
        self.inc_key(self._key(labels), amount)

    def set(self, labels: dict[str, Any], value: float) -> None:
        self.set_key(self._key(labels), value)

    def observe(self, labels: dict[str, Any], value: float) -> None:
        self.observe_key(self._key(labels), value)

    def inc_key(self, key: tuple[str, ...], amount: float = 1.0) -> None:
        with self._series_lock(key):
            self._values[key] = self._values.get(key, 0.0) + float(amount)

    def set_key(self, key: tuple[str, ...], value: float) -> None:
        with self._series_lock(key):
            self._values[key] = float(value)

    def observe_key(self, key: tuple[str, ...], value: float) -> None:
        numeric = float(value)

        with self._series_lock(key):
            state = self._values.get(key)

            if state is None:
                state = _HistogramState(len(self.buckets))
                self._values[key] = state

            for index, bound in enumerate(self.buckets):
                if numeric <= bound:
                    state.counts[index] += 1
                    break

            state.total += numeric
            state.count += 1

    def render(self, lines: list[str]) -> None:
        with self._lock:
            items = sorted(self._values.items())

        lines.append(f"# HELP {self.name} {self.documentation}")
        lines.append(f"# TYPE {self.name} {self.kind}")

        for key, state in items:
            with self._series_lock(key):
                self._render_series(lines, key, state)

    def _render_series(
        self,
        lines: list[str],
        key: tuple[str, ...],
        state: Any,
    ) -> None:
        if self.kind != "histogram":
            lines.append(
                f"{self.name}{_render_labels(self.labelnames, key)} "
                f"{_format_value(state)}"
            )
            return

        cumulative = 0

        for bound, count in zip(self.buckets, state.counts):
            cumulative += count
            lines.append(
                f"{self.name}_bucket"
                f"{_render_labels(self.labelnames, key, f'le=\"{_format_value(bound)}\"')}"
                f" {cumulative}"
            )

        lines.append(
            f"{self.name}_bucket"
            f"{_render_labels(self.labelnames, key, 'le=\"+Inf\"')} "
            f"{state.count}"
        )
        lines.append(
            f"{self.name}_sum{_render_labels(self.labelnames, key)} "
            f"{_format_value(state.total)}"
        )
        lines.append(
            f"{self.name}_count{_render_labels(self.labelnames, key)} "
            f"{state.count}"
        )


_FALLBACK_METRICS: list[_FallbackMetric] = []


class _Handle:
    __slots__ = ("_impl", "_key", "_kind")

    def __init__(
        self,
        impl: Any,
        key: tuple[str, ...] | None,
        kind: str,
    ) -> None:
        self._impl = impl
        self._key = key
        self._kind = kind

    def inc(self, amount: float = 1.0) -> None:
        if HAS_PROMETHEUS_CLIENT:
            self._impl.inc(amount)
        else:
            self._impl.inc_key(self._key, amount)

    def set(self, value: float) -> None:
        if HAS_PROMETHEUS_CLIENT:
            self._impl.set(value)
        else:
            self._impl.set_key(self._key, value)

    def observe(self, value: float) -> None:
        if HAS_PROMETHEUS_CLIENT:
            self._impl.observe(value)
        else:
            self._impl.observe_key(self._key, value)


class _Metric:
    def __init__(
        self,
        name: str,
        documentation: str,
        labelnames: tuple[str, ...],
        kind: str,
        buckets: tuple[float, ...] = (),
    ) -> None:
        self.name = name
        self.labelnames = tuple(labelnames)
        self._handles: dict[tuple[str, ...], _Handle] = {}
        self._default_handle: _Handle | None = None

        if HAS_PROMETHEUS_CLIENT:
            factory = {
                "counter": _PrometheusCounter,
                "gauge": _PrometheusGauge,
                "histogram": _PrometheusHistogram,
            }[kind]

            if kind == "histogram":
                self._metric = factory(
                    name, documentation, self.labelnames, buckets=list(buckets)
                )
            else:
                self._metric = factory(name, documentation, self.labelnames)
        else:
            self._metric = _FallbackMetric(
                name, documentation, self.labelnames, kind, buckets
            )

    def _new_handle(
        self,
        labels: dict[str, Any],
        key: tuple[str, ...] | None = None,
    ) -> _Handle:
        if HAS_PROMETHEUS_CLIENT:
            if not self.labelnames:
                return _Handle(self._metric, None, "prometheus")

            return _Handle(self._metric.labels(**labels), None, "prometheus")

        return _Handle(self._metric, key, "fallback")

    def labels(self, **labels: Any) -> _Handle:
        if not labels:
            handle = self._default_handle

            if handle is None:
                handle = self._new_handle({}, () if not HAS_PROMETHEUS_CLIENT else None)
                self._default_handle = handle

            return handle

        names = self.labelnames

        if len(labels) != len(names) or any(name not in labels for name in names):
            raise ValueError(
                f"{self.name} expects labels {names}, got "
                f"{tuple(sorted(labels))}"
            )

        if len(names) == 1:
            key = (str(labels[names[0]]),)
        elif len(names) == 2:
            key = (str(labels[names[0]]), str(labels[names[1]]))
        else:
            key = tuple(str(labels[name]) for name in names)
        handle = self._handles.get(key)

        if handle is None:
            handle = self._new_handle(
                {name: labels[name] for name in self.labelnames},
                key if not HAS_PROMETHEUS_CLIENT else None,
            )
            self._handles[key] = handle

        return handle

    def inc(self, amount: float = 1.0) -> None:
        self.labels().inc(amount)

    def set(self, value: float) -> None:
        self.labels().set(value)

    def observe(self, value: float) -> None:
        self.labels().observe(value)


class Counter(_Metric):
    def __init__(
        self,
        name: str,
        documentation: str,
        labelnames: tuple[str, ...] = (),
    ) -> None:
        super().__init__(name, documentation, labelnames, "counter")


class Gauge(_Metric):
    def __init__(
        self,
        name: str,
        documentation: str,
        labelnames: tuple[str, ...] = (),
    ) -> None:
        super().__init__(name, documentation, labelnames, "gauge")


class Histogram(_Metric):
    def __init__(
        self,
        name: str,
        documentation: str,
        labelnames: tuple[str, ...] = (),
        buckets: tuple[float, ...] = DEFAULT_BUCKETS,
    ) -> None:
        super().__init__(
            name,
            documentation,
            labelnames,
            "histogram",
            buckets,
        )


JOBS_CLAIMED = Counter(
    f"{PREFIX}jobs_claimed_total",
    "Evaluation jobs claimed by a worker.",
)
JOBS_COMPLETED = Counter(
    f"{PREFIX}jobs_completed_total",
    "Evaluation job attempts that reached a terminal outcome.",
    ("outcome",),
)
JOB_RETRIES = Counter(
    f"{PREFIX}job_retries_total",
    "Evaluation job attempts rescheduled for another attempt.",
)
JOB_FAILURES = Counter(
    f"{PREFIX}job_failures_total",
    "Evaluation job attempts that failed permanently.",
    ("error_type",),
)
JOB_DURATION = Histogram(
    f"{PREFIX}job_duration_seconds",
    "Wall-clock seconds spent executing one claimed evaluation job.",
    ("outcome",),
)
LEASE_EXPIRATIONS = Counter(
    f"{PREFIX}lease_expirations_total",
    "Running attempts whose lease had lapsed when they were reclaimed.",
    ("component",),
)
LEASE_RECLAIMS = Counter(
    f"{PREFIX}lease_reclaims_total",
    "Claims recovered from a lapsed or abandoned lease.",
    ("component",),
)
LEASE_LOST = Counter(
    f"{PREFIX}lease_lost_total",
    "Jobs or outbox rows whose claim was found to belong to another owner.",
    ("component",),
)
JOBS_PENDING = Gauge(
    f"{PREFIX}jobs_pending",
    "Persisted evaluation jobs by queue status.",
    ("status",),
)
OLDEST_PENDING_JOB_AGE = Gauge(
    f"{PREFIX}oldest_pending_job_age_seconds",
    "Age in seconds of the oldest queued evaluation job.",
)
OUTBOX_BACKLOG = Gauge(
    f"{PREFIX}outbox_backlog",
    "Outbox rows still awaiting publication.",
)
OUTBOX_OLDEST_PENDING_AGE = Gauge(
    f"{PREFIX}outbox_oldest_pending_age_seconds",
    "Age in seconds of the oldest unpublished outbox row.",
)
OUTBOX_PUBLISHED = Counter(
    f"{PREFIX}outbox_published_total",
    "Outbox rows the broker confirmed.",
)
OUTBOX_PUBLISH_FAILURES = Counter(
    f"{PREFIX}outbox_publish_failures_total",
    "Outbox delivery attempts that did not succeed.",
    ("error_type",),
)
OUTBOX_CLAIMS_RECLAIMED = Counter(
    f"{PREFIX}outbox_claims_reclaimed_total",
    "Outbox claims returned to pending after a relay stopped or its lease lapsed.",
)
EVENTS_PROCESSED = Counter(
    f"{PREFIX}events_processed_total",
    "Kafka records handled, by delivery decision.",
    ("outcome",),
)
EVENT_PROCESSING_DURATION = Histogram(
    f"{PREFIX}event_processing_duration_seconds",
    "Wall-clock seconds spent handling one Kafka record.",
)
HTTP_REQUESTS = Counter(
    f"{PREFIX}http_requests_total",
    "HTTP requests handled by the API.",
    ("method", "route", "status"),
)
HTTP_REQUEST_DURATION = Histogram(
    f"{PREFIX}http_request_duration_seconds",
    "Wall-clock seconds spent handling one HTTP request.",
    ("route",),
)
HTTP_ERRORS = Counter(
    f"{PREFIX}http_errors_total",
    "HTTP responses with a 4xx or 5xx status.",
    ("route", "status"),
)
JUDGE_CALLS = Counter(
    f"{PREFIX}judge_calls_total",
    "Evaluator invocations, by outcome.",
    ("outcome",),
)
JUDGE_CALL_DURATION = Histogram(
    f"{PREFIX}judge_call_duration_seconds",
    "Wall-clock seconds spent in one evaluator invocation.",
    ("outcome",),
)
EVALUATOR_ERRORS = Counter(
    f"{PREFIX}evaluator_errors_total",
    "Evaluator invocations that ended in an error measurement.",
    ("evaluator",),
)
POLICY_DECISIONS = Counter(
    f"{PREFIX}policy_decisions_total",
    "Release policy decisions recorded, by outcome.",
    ("decision",),
)


def _label(value: Any, *, fallback: str = "unknown", limit: int = 80) -> str:
    if value is None or value == "":
        return fallback

    rendered = str(value)

    return rendered if len(rendered) <= limit else rendered[:limit]


_RAW_ID_SEGMENT = re.compile(
    r"(?i)(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
    r"|[0-9a-f]{16,}"
    r"|[^/@\s]+@[^/@\s]+\.[a-z]{2,}"
    r"|\b\d{1,3}(?:\.\d{1,3}){3}\b"
    r"|/\d+(?:/|$))"
)


@lru_cache(maxsize=512)
def _safe_route_cached(candidate: str) -> str:
    if not candidate.startswith("/"):
        return "unmatched"

    if "{" not in candidate and _RAW_ID_SEGMENT.search(candidate):
        return "unmatched"

    return candidate[:200]


def safe_route_template(route: Any) -> str:
    """A bounded route template, never a raw path with an identifier in it."""
    if not route:
        return "unmatched"

    return _safe_route_cached(str(route))


@lru_cache(maxsize=16)
def _method_label(method: Any) -> str:
    return _label(method, limit=10)


def _error_type(error: Any) -> str:
    if error is None:
        return "unknown"

    if isinstance(error, str):
        return _label(error, fallback="unknown", limit=60)

    return _label(type(error).__name__, fallback="unknown", limit=60)


def _guard(action: Callable[[], None]) -> None:
    try:
        action()
    except Exception:
        pass


def record_http_request(
    *,
    method: str,
    route: Any,
    status: int,
    duration_seconds: float,
) -> None:
    def action() -> None:
        template = safe_route_template(route)
        numeric_status = int(status)
        code = str(numeric_status)
        HTTP_REQUESTS.labels(
            method=_method_label(method), route=template, status=code
        ).inc()
        HTTP_REQUEST_DURATION.labels(route=template).observe(
            max(duration_seconds, 0.0)
        )

        if numeric_status >= 400:
            HTTP_ERRORS.labels(route=template, status=code).inc()

    _guard(action)


def record_job_claimed(count: int = 1) -> None:
    _guard(lambda: JOBS_CLAIMED.inc(count))


def record_job_outcome(outcome: str, duration_seconds: float) -> None:
    def action() -> None:
        label = _label(outcome, limit=20)
        JOBS_COMPLETED.labels(outcome=label).inc()
        JOB_DURATION.labels(outcome=label).observe(max(duration_seconds, 0.0))

    _guard(action)


def record_job_retry() -> None:
    _guard(lambda: JOB_RETRIES.inc())


def record_job_failure(error_type: Any) -> None:
    _guard(lambda: JOB_FAILURES.labels(error_type=_error_type(error_type)).inc())


def record_lease_expiration(component: str = "worker", count: int = 1) -> None:
    _guard(
        lambda: LEASE_EXPIRATIONS.labels(component=_label(component)).inc(count)
    )


def record_lease_reclaim(component: str = "worker", count: int = 1) -> None:
    _guard(lambda: LEASE_RECLAIMS.labels(component=_label(component)).inc(count))


def record_lease_lost(component: str = "worker", count: int = 1) -> None:
    _guard(lambda: LEASE_LOST.labels(component=_label(component)).inc(count))


def record_outbox_published(count: int = 1) -> None:
    _guard(lambda: OUTBOX_PUBLISHED.inc(count))


def record_outbox_failure(error_type: Any) -> None:
    _guard(
        lambda: OUTBOX_PUBLISH_FAILURES.labels(
            error_type=_error_type(error_type)
        ).inc()
    )


def record_outbox_claims_reclaimed(count: int) -> None:
    if count <= 0:
        return

    _guard(lambda: OUTBOX_CLAIMS_RECLAIMED.inc(count))


def record_event_processed(outcome: str, duration_seconds: float) -> None:
    def action() -> None:
        label = _label(outcome, limit=20)
        EVENTS_PROCESSED.labels(outcome=label).inc()
        EVENT_PROCESSING_DURATION.observe(max(duration_seconds, 0.0))

    _guard(action)


def record_judge_call(outcome: str, duration_seconds: float) -> None:
    def action() -> None:
        label = _label(outcome, limit=20)
        JUDGE_CALLS.labels(outcome=label).inc()
        JUDGE_CALL_DURATION.labels(outcome=label).observe(
            max(duration_seconds, 0.0)
        )

    _guard(action)


def record_evaluator_error(evaluator: Any) -> None:
    _guard(
        lambda: EVALUATOR_ERRORS.labels(
            evaluator=_label(evaluator, fallback="unknown", limit=60)
        ).inc()
    )


def _bounded_decision_label(decision: Any) -> str:
    value = str(decision) if decision is not None else ""
    return value if value in {"allowed", "blocked", "review", "inconclusive"} else "unknown"


def record_policy_decision(decision: Any) -> None:
    _guard(
        lambda: POLICY_DECISIONS.labels(decision=_bounded_decision_label(decision)).inc()
    )


class _Refresher:
    __slots__ = ("callback", "interval_seconds", "last_run")

    def __init__(self, callback: Callable[[], None], interval_seconds: float) -> None:
        self.callback = callback
        self.interval_seconds = interval_seconds
        self.last_run: float | None = None


_refreshers: list[_Refresher] = []
_refreshers_lock = threading.Lock()


def register_refresher(
    callback: Callable[[], None],
    interval_seconds: float = DEFAULT_REFRESH_SECONDS,
) -> None:
    with _refreshers_lock:
        if any(item.callback is callback for item in _refreshers):
            return

        _refreshers.append(
            _Refresher(callback, max(interval_seconds, 0.0))
        )


def _run_refreshers() -> None:
    now = time.monotonic()
    due: list[_Refresher] = []

    with _refreshers_lock:
        for item in _refreshers:
            if (
                item.last_run is None
                or now - item.last_run >= item.interval_seconds
            ):
                item.last_run = now
                due.append(item)

    for item in due:
        try:
            item.callback()
        except Exception:
            pass


def _age_seconds(timestamp: Any, now: datetime) -> float:
    if timestamp is None:
        return 0.0

    if not isinstance(timestamp, datetime):
        return 0.0

    reference = timestamp if timestamp.tzinfo is not None else timestamp.replace(
        tzinfo=timezone.utc
    )

    return max((now - reference).total_seconds(), 0.0)


_registered_database_gauges: set[int] = set()
_database_gauges_lock = threading.Lock()


def register_database_gauges(
    session_factory: Callable[[], Any],
    interval_seconds: float = DEFAULT_REFRESH_SECONDS,
) -> None:
    """Publish queue and outbox depth without scanning row data.

    One grouped count, one ``MIN(created_at)`` per table, throttled to
    ``interval_seconds`` between scrapes. Calling this twice for the same
    factory is a no-op.
    """
    key = id(session_factory)

    with _database_gauges_lock:
        if key in _registered_database_gauges:
            return

        _registered_database_gauges.add(key)

    known_statuses: set[str] = set()

    def refresh() -> None:
        from sqlalchemy import func, select

        from ai_eval_platform.storage.models import (
            OutboxEvent,
            PersistedPlanExecution,
        )
        from ai_eval_platform.storage.repositories import (
            JOB_STATUS_PENDING,
            JOB_STATUS_RETRY_PENDING,
        )

        now = datetime.now(timezone.utc)

        with session_factory() as session:
            statuses = session.execute(
                select(PersistedPlanExecution.status, func.count()).group_by(
                    PersistedPlanExecution.status
                )
            ).all()

            seen_statuses: set[str] = set()

            for status, count in statuses:
                label = _label(status)
                seen_statuses.add(label)
                JOBS_PENDING.labels(status=label).set(int(count or 0))

            for stale in known_statuses - seen_statuses:
                JOBS_PENDING.labels(status=stale).set(0)

            known_statuses.clear()
            known_statuses.update(seen_statuses)

            oldest_job = session.scalar(
                select(func.min(PersistedPlanExecution.created_at)).where(
                    PersistedPlanExecution.status.in_(
                        (JOB_STATUS_PENDING, JOB_STATUS_RETRY_PENDING)
                    )
                )
            )
            OLDEST_PENDING_JOB_AGE.set(_age_seconds(oldest_job, now))

            outbox_states = ("pending", "claimed")
            outbox_pending = session.scalar(
                select(func.count())
                .select_from(OutboxEvent)
                .where(OutboxEvent.status.in_(outbox_states))
            )
            OUTBOX_BACKLOG.set(int(outbox_pending or 0))

            oldest_outbox = session.scalar(
                select(func.min(OutboxEvent.created_at)).where(
                    OutboxEvent.status.in_(outbox_states)
                )
            )
            OUTBOX_OLDEST_PENDING_AGE.set(_age_seconds(oldest_outbox, now))

    register_refresher(refresh, interval_seconds)


def render() -> bytes:
    """Render the current registry in Prometheus text exposition format."""
    _run_refreshers()

    try:
        if HAS_PROMETHEUS_CLIENT:
            return _prometheus_generate_latest()

        lines: list[str] = []

        for metric in list(_FALLBACK_METRICS):
            metric.render(lines)

        return ("\n".join(lines) + "\n").encode("utf-8")
    except Exception:
        return b"# ai_eval metrics rendering failed\n"


@dataclass
class MetricsServer:
    """A running metrics HTTP server, stoppable by its owner."""

    host: str
    port: int
    _server: Any
    _thread: threading.Thread

    def shutdown(self) -> None:
        try:
            self._server.shutdown()
        finally:
            self._server.server_close()
            self._thread.join(timeout=2.0)


def start_metrics_server(
    *,
    port: int | None = None,
    host: str | None = None,
    component: str = "app",
) -> MetricsServer | None:
    """Serve ``GET /metrics`` on a small daemon HTTP server.

    Off unless a port is supplied or ``AI_EVAL_METRICS_PORT`` is set. Returns
    the running server (with its bound port, useful when ``port=0``) or
    ``None`` when disabled or when the socket could not be bound: metrics must
    never prevent startup.
    """
    resolved_port = port

    if resolved_port is None:
        raw = os.getenv(METRICS_PORT_ENV, "").strip()

        if not raw:
            return None

        try:
            resolved_port = int(raw)
        except ValueError:
            return None

    if resolved_port < 0:
        return None

    resolved_host = host or os.getenv(METRICS_HOST_ENV, "").strip() or DEFAULT_METRICS_HOST

    try:
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        class _Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if self.path.split("?", 1)[0] != "/metrics":
                    self.send_error(404)
                    return

                try:
                    body = render()
                except Exception:
                    body = b"# metrics unavailable\n"

                self.send_response(200)
                self.send_header("Content-Type", CONTENT_TYPE)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: Any) -> None:
                return

        server = ThreadingHTTPServer((resolved_host, resolved_port), _Handler)
        thread = threading.Thread(
            target=server.serve_forever,
            name=f"metrics-server-{component}",
            daemon=True,
        )
        thread.start()

        return MetricsServer(
            host=resolved_host,
            port=int(server.server_address[1]),
            _server=server,
            _thread=thread,
        )
    except Exception:
        return None


__all__ = [
    "CONTENT_TYPE",
    "Counter",
    "DEFAULT_BUCKETS",
    "EVENTS_PROCESSED",
    "Gauge",
    "HAS_PROMETHEUS_CLIENT",
    "Histogram",
    "HTTP_ERRORS",
    "HTTP_REQUESTS",
    "HTTP_REQUEST_DURATION",
    "JOB_DURATION",
    "JOB_FAILURES",
    "JOB_RETRIES",
    "JOBS_CLAIMED",
    "JOBS_COMPLETED",
    "JOBS_PENDING",
    "JUDGE_CALLS",
    "JUDGE_CALL_DURATION",
    "METRICS_BACKEND_ENV",
    "METRICS_PORT_ENV",
    "MetricsServer",
    "OLDEST_PENDING_JOB_AGE",
    "OUTBOX_BACKLOG",
    "OUTBOX_CLAIMS_RECLAIMED",
    "OUTBOX_OLDEST_PENDING_AGE",
    "OUTBOX_PUBLISH_FAILURES",
    "OUTBOX_PUBLISHED",
    "POLICY_DECISIONS",
    "PREFIX",
    "record_evaluator_error",
    "record_event_processed",
    "record_http_request",
    "record_job_claimed",
    "record_job_failure",
    "record_job_outcome",
    "record_job_retry",
    "record_judge_call",
    "record_lease_expiration",
    "record_lease_lost",
    "record_lease_reclaim",
    "record_outbox_claims_reclaimed",
    "record_outbox_failure",
    "record_outbox_published",
    "record_policy_decision",
    "register_database_gauges",
    "register_refresher",
    "render",
    "safe_route_template",
    "start_metrics_server",
]

SECURITY_AUDIT_WRITE_FAILURES = Counter(
    f"{PREFIX}security_audit_write_failures_total",
    "Security audit writes that could not be persisted on their fallback path.",
    ("outcome",),
)
