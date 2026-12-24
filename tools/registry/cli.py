"""Operator-only judge validation registry CLI. See ``docs/evaluation/judge_validation_registry.md``."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TextIO

from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from ai_eval_platform.storage.validation_registry import JudgeValidationRegistry, JudgeValidationRegistryError
from ai_eval_platform.validation.item_set import ItemSetError, item_set_from_payload, risk_assignment_from_payload
from ai_eval_platform.validation.judge_outcomes import JudgeOutcome
from ai_eval_platform.validation.labels import LabelSetError, label_set_from_payload
from ai_eval_platform.validation.strata import JudgeReceipt, StratumEvidenceError

REGISTRATION_SCHEMA_VERSION = "judge-validation-registration/1"
SCORED_RUN_SCHEMA_VERSION = "judge-validation-scored-run/1"
DATABASE_URL_VARIABLE = "DATABASE_URL"
EXIT_OK = 0
EXIT_FAILURE = 1
EXIT_CONFIGURATION = 2

REGISTRATION_FIELDS = frozenset(
    {
        "schema_version", "tenant_id", "study_kind", "manifest_hash", "metric_name", "items", "risk_assignment",
        "model_binding_kind", "model_binding_reference", "tuning_content_hashes", "provenance_attestation",
        "registered_by", "registered_at",
    }
)
SCORED_RUN_FIELDS = frozenset(
    {
        "schema_version", "tenant_id", "study_id", "record_type", "labels", "receipts", "judge_outputs_content_hash",
        "unresolved_error_count", "resolved_judge_error_count", "seen_at", "valid_from", "valid_until", "recorded_by",
        "reason",
    }
)
RECEIPT_FIELDS = frozenset({"item_id", "outcome", "ambiguous_verdict_count"})


class RegistryCliError(ValueError):
    pass


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise RegistryCliError("the file repeats a JSON key.")
        result[key] = value
    return result


def _no_constants(name: str) -> Any:
    raise RegistryCliError("the file contains a non-JSON number constant.")


def read_strict(path: Path, fields: frozenset[str], schema_version: str, what: str) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise RegistryCliError(f"the {what} file cannot be read as UTF-8.") from None
    try:
        payload = json.loads(text, object_pairs_hook=_no_duplicates, parse_constant=_no_constants)
    except json.JSONDecodeError:
        raise RegistryCliError(f"the {what} file is not valid JSON.") from None
    if not isinstance(payload, dict) or set(payload) != fields:
        raise RegistryCliError(f"the {what} file must have exactly the fields {', '.join(sorted(fields))}.")
    if payload["schema_version"] != schema_version:
        raise RegistryCliError(f"the {what} schema_version must be {schema_version}.")
    return payload


def _moment(value: object, name: str, *, optional: bool = False) -> datetime | None:
    if value is None and optional:
        return None
    if not isinstance(value, str):
        raise RegistryCliError(f"{name} must be an ISO-8601 timestamp with a UTC offset.")
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        raise RegistryCliError(f"{name} must be an ISO-8601 timestamp with a UTC offset.") from None
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise RegistryCliError(f"{name} must carry a UTC offset.")
    return moment


def _receipts(entries: object) -> tuple[JudgeReceipt, ...]:
    if not isinstance(entries, list):
        raise RegistryCliError("receipts must be a list.")
    receipts = []
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != RECEIPT_FIELDS:
            raise RegistryCliError(f"every receipt must have exactly the fields {', '.join(sorted(RECEIPT_FIELDS))}.")
        if entry["outcome"] not in {outcome.value for outcome in JudgeOutcome}:
            raise RegistryCliError("a receipt outcome is not a judge outcome.")
        receipts.append(JudgeReceipt(entry["item_id"], JudgeOutcome(entry["outcome"]), entry["ambiguous_verdict_count"]))
    return tuple(receipts)


def register_study(registry: JudgeValidationRegistry, payload: dict[str, Any], *, now: datetime) -> str:
    item_set = item_set_from_payload(payload["items"])
    risk = risk_assignment_from_payload(item_set, payload["risk_assignment"])
    registered_at = _moment(payload["registered_at"], "registered_at")
    tenant_id = payload["tenant_id"]
    registry.add_item_set(item_set, tenant_id=tenant_id, created_at=now)
    tuning = payload["tuning_content_hashes"]
    if not isinstance(tuning, list):
        raise RegistryCliError("tuning_content_hashes must be a list.")
    study = registry.register_study(
        tenant_id=tenant_id,
        study_kind=payload["study_kind"],
        manifest_hash=payload["manifest_hash"],
        metric_name=payload["metric_name"],
        item_set=item_set,
        risk_assignment=risk,
        model_binding_kind=payload["model_binding_kind"],
        model_binding_reference=payload["model_binding_reference"],
        tuning_content_hashes=tuning,
        provenance_attestation=payload["provenance_attestation"],
        registered_by=payload["registered_by"],
        registered_at=registered_at,
    )
    return study.study_id


def record_scored_run(registry: JudgeValidationRegistry, payload: dict[str, Any], *, now: datetime) -> list[tuple[str, str, str]]:
    tenant_id = payload["tenant_id"]
    study_id = payload["study_id"]
    receipts = _receipts(payload["receipts"])
    registry.record_exposure(
        study_id=study_id,
        tenant_id=tenant_id,
        judge_outputs_content_hash=payload["judge_outputs_content_hash"],
        unresolved_error_count=payload["unresolved_error_count"],
        seen_at=_moment(payload["seen_at"], "seen_at"),
    )
    if payload["unresolved_error_count"] != 0:
        return []
    item_set, risk = registry.study_inputs(study_id, tenant_id=tenant_id)
    label_set = label_set_from_payload(item_set, payload["labels"])
    label_row = registry.add_label_set(label_set, tenant_id=tenant_id, created_at=now)
    results = []
    for level in ("HIGH", "MEDIUM", "LOW"):
        if not risk.items_at(level):
            continue
        record = registry.append_record(
            study_id=study_id,
            tenant_id=tenant_id,
            record_type=payload["record_type"],
            risk_level=level,
            label_set_id=label_row.label_set_id,
            receipts=receipts,
            resolved_judge_error_count=payload["resolved_judge_error_count"],
            valid_from=_moment(payload["valid_from"], "valid_from"),
            valid_until=_moment(payload["valid_until"], "valid_until", optional=True),
            recorded_by=payload["recorded_by"],
            created_at=now,
            reason=payload["reason"],
        )
        results.append((record.record_id, level, record.status))
    return results


def open_engine(url: str) -> Any:
    engine = create_engine(url, future=True)
    if engine.dialect.name == "sqlite":

        @event.listens_for(engine, "connect")
        def _disable_driver_transactions(dbapi_connection: Any, connection_record: Any) -> None:
            dbapi_connection.isolation_level = None

        @event.listens_for(engine, "begin")
        def _begin(connection: Any) -> None:
            connection.exec_driver_sql("BEGIN")

    return engine


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m tools.registry.cli", description="Operator-only judge validation registry writer.")
    commands = parser.add_subparsers(dest="command", required=True)
    study = commands.add_parser("register-study", help="register a study before any judge results exist")
    study.add_argument("--file", type=Path, required=True)
    record = commands.add_parser("record", help="record a scored run for a registered study")
    record.add_argument("--file", type=Path, required=True)
    return parser


_FAILURES = (RegistryCliError, JudgeValidationRegistryError, ItemSetError, LabelSetError, StratumEvidenceError)


def main(argv: Sequence[str] | None = None, *, out: TextIO | None = None, now: datetime | None = None) -> int:
    out = out if out is not None else sys.stdout
    arguments = build_parser().parse_args(argv)
    url = os.environ.get(DATABASE_URL_VARIABLE, "").strip()
    if not url:
        print(f"{DATABASE_URL_VARIABLE} is not set.", file=out)
        return EXIT_CONFIGURATION
    moment = now if now is not None else datetime.now(timezone.utc)
    try:
        if arguments.command == "register-study":
            payload = read_strict(arguments.file, REGISTRATION_FIELDS, REGISTRATION_SCHEMA_VERSION, "registration")
        else:
            payload = read_strict(arguments.file, SCORED_RUN_FIELDS, SCORED_RUN_SCHEMA_VERSION, "scored run")
    except RegistryCliError as exc:
        print(f"refused: {exc}", file=out)
        return EXIT_FAILURE
    try:
        engine = open_engine(url)
    except Exception:
        print(f"{DATABASE_URL_VARIABLE} is not a usable database URL.", file=out)
        return EXIT_CONFIGURATION
    try:
        with Session(engine) as session:
            registry = JudgeValidationRegistry(session)
            try:
                if arguments.command == "register-study":
                    study_id = register_study(registry, payload, now=moment)
                    session.commit()
                    print(f"study {study_id}", file=out)
                    return EXIT_OK
                results = record_scored_run(registry, payload, now=moment)
                session.commit()
            except _FAILURES as exc:
                session.rollback()
                print(f"refused: {exc}", file=out)
                return EXIT_FAILURE
            if not results:
                print("incomplete: the judge run has unresolved errors; the exposure is recorded and no record was created.", file=out)
                return EXIT_FAILURE
            for record_id, level, status in results:
                print(f"record {record_id} risk={level} status={status}", file=out)
            return EXIT_OK
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
