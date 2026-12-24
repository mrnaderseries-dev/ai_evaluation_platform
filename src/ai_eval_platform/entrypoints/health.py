"""Per-runtime health checks.

Exit code 0 means every selected runtime is healthy; 1 means at least one is
not. Checks are configuration/readiness probes only: they never call an LLM and
never print a secret. Errors name environment variables, never their values.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass

RUNTIMES = (
    "api",
    "kafka-consumer",
    "kafka-retry-consumer",
    "outbox-relay",
    "migrate",
    "evaluation-worker",
)


@dataclass(frozen=True)
class CheckResult:
    runtime: str
    healthy: bool
    detail: str


def _runtime_config(*, require_database: bool) -> str | None:
    from ai_eval_platform.infrastructure.config import (
        RuntimeConfigurationError,
        load_settings,
    )

    try:
        load_settings(require_database=require_database)
    except RuntimeConfigurationError as exc:
        return str(exc)

    return None


def _kafka_config() -> str | None:
    from ai_eval_platform.infrastructure.kafka.config import (
        KafkaConfigurationError,
        load_settings,
    )

    try:
        load_settings()
    except KafkaConfigurationError as exc:
        return str(exc)

    return None


def check_api() -> CheckResult:
    problem = _runtime_config(require_database=False)

    if problem:
        return CheckResult("api", False, problem)

    try:
        from ai_eval_platform.api.main import app  # noqa: F401
    except Exception as exc:  # noqa: BLE001 - health must report, not raise
        return CheckResult("api", False, f"api application failed to import: {exc}")

    return CheckResult("api", True, "application imports; configuration valid")


def check_kafka_consumer() -> CheckResult:
    problem = _kafka_config()

    if problem:
        return CheckResult("kafka-consumer", False, problem)

    return CheckResult("kafka-consumer", True, "Kafka settings valid")


def check_kafka_retry_consumer() -> CheckResult:
    problem = _kafka_config()

    if problem:
        return CheckResult("kafka-retry-consumer", False, problem)

    return CheckResult("kafka-retry-consumer", True, "Kafka settings valid")


def check_outbox_relay() -> CheckResult:
    from ai_eval_platform.ingestion.outbox import relay_enabled_from_environment

    problem = _runtime_config(require_database=True)

    if problem:
        return CheckResult("outbox-relay", False, problem)

    if not relay_enabled_from_environment():
        return CheckResult(
            "outbox-relay",
            True,
            "AI_EVAL_OUTBOX_RELAY is not enabled; relay inactive by configuration",
        )

    return CheckResult("outbox-relay", True, "relay enabled; configuration valid")


def check_migrate() -> CheckResult:
    problem = _runtime_config(require_database=True)

    if problem:
        return CheckResult("migrate", False, problem)

    return CheckResult("migrate", True, "DATABASE_URL configured")


def check_evaluation_worker() -> CheckResult:
    problem = _runtime_config(require_database=True)

    if problem:
        return CheckResult("evaluation-worker", False, problem)

    from ai_eval_platform.infrastructure.config import (
        RuntimeConfigurationError,
        load_settings,
        load_worker_lease_settings,
    )
    from sqlalchemy.engine import make_url

    settings = load_settings(require_database=True)

    try:
        load_worker_lease_settings()
    except RuntimeConfigurationError as exc:
        return CheckResult("evaluation-worker", False, str(exc))

    try:
        backend = make_url(settings.database_url).get_backend_name()
    except Exception:  # noqa: BLE001 - health must report, not raise
        return CheckResult(
            "evaluation-worker",
            False,
            "DATABASE_URL is invalid.",
        )

    if backend != "postgresql":
        return CheckResult(
            "evaluation-worker",
            False,
            "DATABASE_URL must be a PostgreSQL URL.",
        )

    from ai_eval_platform.entrypoints.composition import (
        RuntimeConfigurationError,
        build_http_agent_invoker,
    )

    try:
        invoker = build_http_agent_invoker()
    except RuntimeConfigurationError as exc:
        detail = str(exc)
        if "AI_EVAL_AGENT" not in detail:
            detail = f"AI_EVAL_AGENT_URL is invalid: {detail}"
        return CheckResult("evaluation-worker", False, detail)
    except Exception as exc:  # noqa: BLE001 - health must report, not raise
        return CheckResult(
            "evaluation-worker",
            False,
            f"AI_EVAL_AGENT_URL check failed: {type(exc).__name__}",
        )

    if invoker is None:
        return CheckResult(
            "evaluation-worker",
            False,
            "AI_EVAL_AGENT_URL is not set.",
        )

    return CheckResult(
        "evaluation-worker",
        True,
        "configuration valid; agent endpoint configured",
    )


CHECKS = {
    "api": check_api,
    "kafka-consumer": check_kafka_consumer,
    "kafka-retry-consumer": check_kafka_retry_consumer,
    "outbox-relay": check_outbox_relay,
    "migrate": check_migrate,
    "evaluation-worker": check_evaluation_worker,
}


def run_checks(runtimes: tuple[str, ...]) -> tuple[CheckResult, ...]:
    return tuple(CHECKS[name]() for name in runtimes)


def report(results: tuple[CheckResult, ...]) -> int:
    for result in results:
        status = "ok" if result.healthy else "fail"
        print(f"{result.runtime}: {status} - {result.detail}")

    return 0 if all(result.healthy for result in results) else 1


def run_one(runtime: str) -> int:
    """Run one runtime's check and return an exit code."""
    return report(run_checks((runtime,)))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ai-eval-platform-health",
        description="Health-check the configured runtime(s). Exit 0 healthy, 1 unhealthy.",
    )
    parser.add_argument(
        "--runtime",
        choices=RUNTIMES + ("all",),
        default="all",
        help="Runtime to check (default: all).",
    )
    arguments = parser.parse_args(argv)

    selected = RUNTIMES if arguments.runtime == "all" else (arguments.runtime,)
    return report(run_checks(selected))


if __name__ == "__main__":
    raise SystemExit(main())
