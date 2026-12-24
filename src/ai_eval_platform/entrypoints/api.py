"""API runtime entry point.

Builds only the API dependency tree. The API process must never construct a
Kafka consumer, outbox relay, or change trigger at import time.
"""

from __future__ import annotations

import argparse
import sys


def compose_api(app: object | None = None) -> object:
    """Build the FastAPI application (no I/O at construction time)."""
    from ai_eval_platform.api.main import create_app

    if app is None:
        app = create_app()

    return app


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="ai-eval-platform-api",
        description="Run the AI Evaluation Platform HTTP API.",
    )
    parser.add_argument(
        "--health",
        action="store_true",
        help="Check configuration and application import, then exit.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Console script entry point. Returns 0 on success."""
    from ai_eval_platform.infrastructure.config import (
        RuntimeConfigurationError,
        load_identity_settings,
        load_settings,
    )
    from ai_eval_platform.observability.logging import setup_logging
    from ai_eval_platform.observability.tracing import configure_tracing

    setup_logging("api")
    configure_tracing("ai-eval-platform-api")

    arguments = _parse_args(argv)

    if arguments.health:
        from ai_eval_platform.entrypoints.health import run_one

        return run_one("api")

    try:
        settings = load_settings(require_database=False)
    except RuntimeConfigurationError as exc:
        print(f"ai-eval-platform-api: configuration error: {exc}", file=sys.stderr)
        return 2

    try:
        identity_config = load_identity_settings()
    except RuntimeConfigurationError as exc:
        print(f"ai-eval-platform-api: configuration error: {exc}", file=sys.stderr)
        return 2

    if identity_config is not None:
        from ai_eval_platform.security.oidc import oidc_dependencies_available

        if not oidc_dependencies_available():
            print(
                "ai-eval-platform-api: OIDC is configured but the optional "
                "'oidc' extra is not installed.",
                file=sys.stderr,
            )
            return 2

    from ai_eval_platform.api.security import (
        APIKeyConfigurationError,
        refuse_unauthenticated_bind,
    )

    try:
        refuse_unauthenticated_bind(settings.api_host)
    except APIKeyConfigurationError as exc:
        print(f"ai-eval-platform-api: configuration error: {exc}", file=sys.stderr)
        return 2

    try:
        app = compose_api()
    except Exception as exc:  # noqa: BLE001 - surface the error to the operator
        print(
            f"ai-eval-platform-api: failed to build application: {exc}",
            file=sys.stderr,
        )
        return 2

    try:
        import uvicorn
    except ImportError:
        print(
            "ai-eval-platform-api: uvicorn is not installed; "
            "install the 'api' extra.",
            file=sys.stderr,
        )
        return 2

    try:
        uvicorn.run(app, host=settings.api_host, port=settings.api_port)
    except KeyboardInterrupt:
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
