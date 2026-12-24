"""Evaluation worker runtime entry point.

Builds only the worker dependency tree: a database session factory, the HTTP
agent invoker, the same ``ApiTriggerService`` continuation the API prepared the
job with, and the claim loop. This process never constructs an HTTP server or a
Kafka consumer.

The API persists ``pending`` rows; this process is the only thing that runs
them. Shutdown (SIGTERM/SIGINT/SIGBREAK) finishes the job in flight and exits;
jobs that were not claimed stay ``pending`` in the database, and a claim whose
process died is recoverable once its lease lapses.

Exit codes: ``0`` clean shutdown, ``2`` configuration error, ``1`` runtime
failure.
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
from datetime import timedelta
from typing import Any
from uuid import uuid4

logger = logging.getLogger(__name__)

DEFAULT_POLL_SECONDS = 1.0
POLL_ENV = "AI_EVAL_WORKER_POLL_SECONDS"

_stop_requested = False
_active_worker: Any = None


def _signal_handler(signum: int, frame: Any) -> None:
    global _stop_requested
    _stop_requested = True
    worker = _active_worker
    if worker is not None:
        worker.stop()


def _bind_worker(worker: Any) -> None:
    global _active_worker
    _active_worker = worker
    if _stop_requested:
        worker.stop()


def _unbind_worker() -> None:
    global _active_worker
    _active_worker = None


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="ai-eval-platform-evaluation-worker",
        description="Claim and execute durable evaluation jobs.",
    )
    parser.add_argument(
        "--health",
        action="store_true",
        help="Check configuration, then exit.",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Claim and attempt one batch, then exit (useful for tests and cron).",
    )
    return parser.parse_args(argv)


def _poll_seconds() -> float:
    raw = os.getenv(POLL_ENV, "").strip()

    if not raw:
        return DEFAULT_POLL_SECONDS

    try:
        value = float(raw)
    except ValueError:
        logger.warning("%s=%r is not a number; using %s.", POLL_ENV, raw, DEFAULT_POLL_SECONDS)
        return DEFAULT_POLL_SECONDS

    if value <= 0:
        logger.warning("%s=%r must be positive; using %s.", POLL_ENV, raw, DEFAULT_POLL_SECONDS)
        return DEFAULT_POLL_SECONDS

    return value


def compose_evaluation_worker(
    *,
    session_factory: Any,
    invoker: Any,
    lease_seconds: float,
    lease_renew_seconds: float,
    idle_seconds: float,
    owner: str | None = None,
) -> Any:
    from ai_eval_platform.orchestration.api_trigger import ApiTriggerService
    from ai_eval_platform.worker.evaluation_worker import EvaluationWorker

    resolved_owner = owner or f"evaluation-worker:{uuid4().hex[:12]}"
    service = ApiTriggerService(
        session_factory=session_factory,
        invoker=invoker,
        lease_owner=resolved_owner,
        lease_ttl=timedelta(seconds=lease_seconds),
    )
    return EvaluationWorker(
        session_factory=session_factory,
        service=service,
        owner=resolved_owner,
        lease_seconds=lease_seconds,
        lease_renew_seconds=lease_renew_seconds,
        idle_seconds=idle_seconds,
    )


def main(argv: list[str] | None = None) -> int:
    """Console script entry point. Returns 0 on clean shutdown."""
    global _stop_requested
    _stop_requested = False

    arguments = _parse_args(argv)

    if arguments.health:
        from ai_eval_platform.entrypoints.health import run_one

        return run_one("evaluation-worker")

    signal.signal(signal.SIGTERM, _signal_handler)
    signal.signal(signal.SIGINT, _signal_handler)

    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, _signal_handler)

    from ai_eval_platform.entrypoints.composition import (
        RuntimeUnavailableError,
        build_http_agent_invoker,
        probe_engine,
    )
    from ai_eval_platform.infrastructure.config import (
        RuntimeConfigurationError,
        load_settings,
        load_worker_lease_settings,
    )
    from ai_eval_platform.observability.logging import setup_logging
    from ai_eval_platform.observability.metrics import (
        register_database_gauges,
        start_metrics_server,
    )
    from ai_eval_platform.observability.tracing import configure_tracing
    from ai_eval_platform.storage.postgres import (
        dispose_engine,
        get_engine,
        session_scope,
    )

    setup_logging("evaluation-worker")
    configure_tracing("ai-eval-platform-evaluation-worker")
    start_metrics_server(component="evaluation-worker")

    try:
        settings = load_settings(require_database=True)
        lease_settings = load_worker_lease_settings()
    except RuntimeConfigurationError as exc:
        print(
            f"ai-eval-platform-evaluation-worker: configuration error: {exc}",
            file=sys.stderr,
        )
        return 2

    try:
        invoker = build_http_agent_invoker()
    except RuntimeConfigurationError as exc:
        print(
            f"ai-eval-platform-evaluation-worker: configuration error: {exc}",
            file=sys.stderr,
        )
        return 2

    if invoker is None:
        print(
            "ai-eval-platform-evaluation-worker: configuration error: "
            "AI_EVAL_AGENT_URL is not set; a claimed job cannot invoke an agent.",
            file=sys.stderr,
        )
        return 2

    engine = get_engine()
    register_database_gauges(session_scope)

    try:
        probe_engine(engine)
    except RuntimeUnavailableError as exc:
        engine.dispose()
        print(
            f"ai-eval-platform-evaluation-worker: runtime unavailable: {exc}",
            file=sys.stderr,
        )
        return 1

    worker = compose_evaluation_worker(
        session_factory=session_scope,
        invoker=invoker,
        lease_seconds=lease_settings.lease_seconds,
        lease_renew_seconds=lease_settings.lease_renew_seconds,
        idle_seconds=_poll_seconds(),
    )
    _bind_worker(worker)
    exit_code = 0

    try:
        if arguments.once:
            report = worker.run_once()
            logger.info(
                "Worker pass: claimed=%s completed=%s retried=%s failed=%s "
                "skipped=%s",
                len(report.claimed),
                report.completed,
                report.retried,
                report.failed,
                report.skipped,
            )
        else:
            worker.run_forever()
    except KeyboardInterrupt:
        pass
    except Exception:  # noqa: BLE001 - report, then stop deterministically
        logger.exception("evaluation worker loop failed")
        exit_code = 1
    finally:
        worker.stop()
        _unbind_worker()
        dispose_engine()

    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
