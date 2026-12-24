"""Kafka retry consumer runtime entry point.

Builds only the retry-topic consumer dependency tree. The process must never
construct an HTTP server or the main-topic consumer.

Shutdown contract: identical to the main consumer -- finish the record in
flight, close, and leave polled-but-unconsumed records uncommitted. No drain.

Exit codes: ``0`` clean shutdown, ``2`` configuration error, ``1`` runtime
failure.
"""

from __future__ import annotations

import argparse
import sys
from typing import Any

_shutdown = False


def _signal_handler(signum: int, frame: Any) -> None:
    global _shutdown
    _shutdown = True


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="ai-eval-platform-kafka-retry-consumer",
        description="Consume retried AI events from Kafka.",
    )
    parser.add_argument(
        "--health",
        action="store_true",
        help="Check configuration, then exit.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Console script entry point."""
    global _shutdown
    _shutdown = False

    import signal

    from ai_eval_platform.entrypoints.composition import (
        RuntimeConfigurationError,
        RuntimeUnavailableError,
        build_retry_consumer,
    )
    from ai_eval_platform.infrastructure.kafka import (
        KafkaConfigurationError,
        KafkaUnavailableError,
        load_settings,
    )
    from ai_eval_platform.observability.logging import setup_logging
    from ai_eval_platform.observability.metrics import (
        register_database_gauges,
        start_metrics_server,
    )
    from ai_eval_platform.observability.tracing import configure_tracing
    from ai_eval_platform.storage.postgres import session_scope

    setup_logging("kafka-retry-consumer")
    configure_tracing("ai-eval-platform-kafka-retry-consumer")
    start_metrics_server(component="kafka-retry-consumer")

    arguments = _parse_args(argv)

    if arguments.health:
        from ai_eval_platform.entrypoints.health import run_one

        return run_one("kafka-retry-consumer")

    signal.signal(signal.SIGTERM, _signal_handler)
    signal.signal(signal.SIGINT, _signal_handler)

    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, _signal_handler)

    try:
        settings = load_settings()
    except KafkaConfigurationError as exc:
        print(
            "ai-eval-platform-kafka-retry-consumer: configuration error: "
            f"{exc}",
            file=sys.stderr,
        )
        return 2

    try:
        runtime = build_retry_consumer(settings)
        register_database_gauges(session_scope)
    except (
        RuntimeConfigurationError,
        KafkaConfigurationError,
        KafkaUnavailableError,
    ) as exc:
        print(
            "ai-eval-platform-kafka-retry-consumer: configuration error: "
            f"{exc}",
            file=sys.stderr,
        )
        return 2
    except RuntimeUnavailableError as exc:
        print(
            "ai-eval-platform-kafka-retry-consumer: runtime unavailable: "
            f"{exc}",
            file=sys.stderr,
        )
        return 1
    except Exception as exc:  # noqa: BLE001 - surface the error to the operator
        print(
            "ai-eval-platform-kafka-retry-consumer: failed to construct "
            f"consumer: {exc}",
            file=sys.stderr,
        )
        return 1

    try:
        runtime.run(should_stop=lambda: _shutdown)
    except KeyboardInterrupt:
        return 0
    except Exception as exc:  # noqa: BLE001 - surface the error to the operator
        print(
            f"ai-eval-platform-kafka-retry-consumer: runtime failure: {exc}",
            file=sys.stderr,
        )
        return 1
    finally:
        runtime.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
