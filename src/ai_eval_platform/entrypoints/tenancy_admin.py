"""Operator CLI for tenant setup and legacy ownership attestation.

Two facts cannot be derived from the database, so they are asked for
explicitly: who owns an existing record, and what evidence supports that
statement. This command records the answer and nothing else; it never assigns a
default tenant and never rewrites an existing attestation.

Usage::

    ai-eval-platform-tenancy-admin create-tenant --slug acme --name ACME \
        --owner-user-id <user-id>
    ai-eval-platform-tenancy-admin attest --tenant-id <tenant-id> \
        --entity-type agent --entity-id <agent-id> --approved-by "Jane Doe" \
        --evidence "ticket OPS-1234"
    ai-eval-platform-tenancy-admin attestations
"""

from __future__ import annotations

import argparse
import sys

from ai_eval_platform.infrastructure.config import (
    RuntimeConfigurationError,
    load_settings,
)
from ai_eval_platform.storage.postgres import session_scope
from ai_eval_platform.tenancy.attestation import AttestationError, AttestationService
from ai_eval_platform.tenancy.service import TenancyError, TenancyService


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="ai-eval-platform-tenancy-admin",
        description="Create tenants and record legacy ownership attestations.",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    create = commands.add_parser("create-tenant", help="Create a tenant and its first Owner.")
    create.add_argument("--slug", required=True)
    create.add_argument("--name", required=True)
    create.add_argument("--owner-user-id", required=True)

    attest = commands.add_parser("attest", help="Record one ownership attestation.")
    attest.add_argument("--tenant-id", required=True)
    attest.add_argument("--entity-type", required=True)
    attest.add_argument("--entity-id", required=True)
    attest.add_argument("--approved-by", required=True)
    attest.add_argument("--evidence", required=True)
    attest.add_argument("--note", default=None)

    commands.add_parser("attestations", help="List every recorded attestation.")
    commands.add_parser("summary", help="Count attestations by entity type.")

    return parser.parse_args(argv)


def _run(arguments: argparse.Namespace) -> int:
    if arguments.command == "create-tenant":
        with session_scope() as session:
            tenant = TenancyService(session).create_tenant(
                slug=arguments.slug,
                name=arguments.name,
                owner_user_id=arguments.owner_user_id,
            )
            print(f"tenant_id={tenant.tenant_id} slug={tenant.slug}")

        return 0

    if arguments.command == "attest":
        with session_scope() as session:
            attestation = AttestationService(session).attest(
                tenant_id=arguments.tenant_id,
                entity_type=arguments.entity_type,
                entity_id=arguments.entity_id,
                approved_by=arguments.approved_by,
                evidence_reference=arguments.evidence,
                note=arguments.note,
            )
            print(
                f"attestation_id={attestation.attestation_id} "
                f"entity={attestation.entity_type}:{attestation.entity_id} "
                f"tenant_id={attestation.tenant_id}"
            )

        return 0

    if arguments.command == "attestations":
        with session_scope() as session:
            for attestation in AttestationService(session).list_all():
                print(
                    f"{attestation.entity_type}:{attestation.entity_id} "
                    f"tenant_id={attestation.tenant_id} "
                    f"approved_by={attestation.approved_by!r} "
                    f"evidence={attestation.evidence_reference!r}"
                )

        return 0

    with session_scope() as session:
        for entity_type, count in AttestationService(session).summary().items():
            print(f"{entity_type}={count}")

    return 0


def main(argv: list[str] | None = None) -> int:
    arguments = _parse_args(argv)

    try:
        load_settings(require_database=True)
    except RuntimeConfigurationError as exc:
        print(
            f"ai-eval-platform-tenancy-admin: configuration error: {exc}",
            file=sys.stderr,
        )
        return 2

    try:
        return _run(arguments)
    except (TenancyError, AttestationError) as exc:
        print(f"ai-eval-platform-tenancy-admin: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - report the failure, not a traceback
        print(
            f"ai-eval-platform-tenancy-admin: operation failed: {type(exc).__name__}",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
