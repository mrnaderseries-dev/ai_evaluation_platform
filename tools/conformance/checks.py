from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
import json
from types import SimpleNamespace
from typing import Any

from ai_eval_platform.evaluation.agent_stop import agent_stop
from ai_eval_platform.ingestion.event_validator import (
    EventValidator,
    ValidationCode,
    ValidationFailure,
)
from ai_eval_platform.schemas.events.common import AIEvent
from ai_eval_platform.schemas.events.lifecycle_events import ClaimedStopCode
from ai_eval_platform.schemas.events.plan_memory_events import (
    MemoryReadPayload,
    MemoryWrittenPayload,
    PlanChangedPayload,
    PlanCreatedPayload,
)
from ai_eval_platform.storage.completeness import assess_completeness
from ai_eval_platform.storage.event_dependencies import event_dependencies
from ai_eval_platform.storage.event_limits import is_worker_lifecycle

from .models import (
    COMPLETENESS_PRECEDENCE,
    CORE_EVENT_TYPES,
    EVENT_LIMIT_CODE,
    NAMESPACED_EVENT_TYPE_RE,
    PAYLOAD_LIMIT_CODE,
    RELEASE_LIMITS,
    RUN_COMPLETED_STOP_REASONS,
    RUN_FAILED_STOP_REASONS,
    RUN_STARTED_REQUIRED_FIELDS,
    SHA256_RE,
    STOP_REASONS,
    UNREGISTERED_REGISTRATION,
    VISIBILITY_ORDER,
    AgentProfile,
    GapAccumulator,
    ParsedEvent,
    canonical_json,
    is_known_str,
    is_non_empty_str,
    is_non_negative_int,
    is_non_negative_number,
    is_strict_int,
    names_unregistered_type,
    parse_tz_timestamp,
    payload_size,
)

_ENVELOPE_FIELDS = frozenset(AIEvent.model_fields)
_CLAIMED_STOP_CODES = frozenset(code.value for code in ClaimedStopCode)
_DIAGNOSTIC_REQUIRED_FIELDS = (
    "event_id",
    "schema_version",
    "system_id",
    "system_version",
    "run_id",
    "event_type",
    "producer_id",
    "evidence_basis",
)


def _validate_lines(lines: list[str]) -> list[tuple[int, str, Any]]:
    validator = EventValidator()
    results: list[tuple[int, str, Any]] = []
    for line_number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        results.append((line_number, line, validator.validate(line)))
    return results


def _platform_validation_summary(
    validated: list[tuple[int, str, Any]],
) -> dict[str, Any]:
    refused_lines = [
        {"line_number": line_number, "code": result.code.value}
        for line_number, _, result in validated
        if isinstance(result, ValidationFailure)
    ]
    return {
        "refused_line_count": len(refused_lines),
        "blocking_refused_line_count": len(refused_lines),
        "refused_lines": refused_lines,
    }


def _refused_event_counts(
    validated: list[tuple[int, str, Any]],
) -> dict[str, int]:
    counts: dict[str, int] = defaultdict(int)
    for _, line, result in validated:
        if not isinstance(result, ValidationFailure):
            continue
        try:
            raw = json.loads(line)
        except (json.JSONDecodeError, RecursionError):
            continue
        if not isinstance(raw, dict):
            continue
        run_id = raw.get("run_id")
        if isinstance(run_id, str) and run_id.strip():
            counts[run_id.strip()] += 1
    return dict(counts)


def check_platform_validation(lines: list[str]) -> dict[str, Any]:
    return _platform_validation_summary(_validate_lines(lines))


def _classify_event_type(event_type: str, profile: AgentProfile) -> str:
    if event_type in CORE_EVENT_TYPES:
        return "CORE"
    if NAMESPACED_EVENT_TYPE_RE.match(event_type):
        if event_type in profile.registered_event_types:
            return "REGISTERED_CUSTOM"
        return "UNREGISTERED"
    return "UNNAMESPACED"


def _diagnostic_event(
    raw: dict[str, Any],
    profile: AgentProfile,
) -> tuple[dict[str, Any], ParsedEvent] | None:
    if not all(is_non_empty_str(raw.get(name)) for name in _DIAGNOSTIC_REQUIRED_FIELDS):
        return None
    payload = raw.get("payload")
    if not isinstance(payload, dict):
        return None
    parsed_ts, _ = parse_tz_timestamp(raw.get("timestamp"))
    if parsed_ts is None:
        return None
    ts_utc = parsed_ts.isoformat()
    event_type = raw["event_type"].strip()
    schema_version = raw["schema_version"]
    event_type_class = _classify_event_type(event_type, profile)
    sequence_number = raw.get("sequence_number")
    if sequence_number is not None and not is_non_negative_int(sequence_number):
        sequence_number = None
    derived_raw = raw.get("derived_from")
    if isinstance(derived_raw, list) and all(isinstance(item, str) for item in derived_raw):
        derived_from: tuple[str, ...] | None = tuple(derived_raw)
    elif derived_raw is None:
        derived_from = None
    else:
        derived_from = None
    normalized = {
        "event_id": raw["event_id"].strip(),
        "schema_version": schema_version,
        "system_id": raw["system_id"].strip(),
        "system_version": raw["system_version"].strip(),
        "run_id": raw["run_id"].strip(),
        "event_type": event_type,
        "timestamp": ts_utc,
        "producer_id": raw["producer_id"].strip(),
        "evidence_basis": raw["evidence_basis"],
        "payload": payload,
        "sequence_number": sequence_number,
        "parent_event_id": raw["parent_event_id"].strip()
        if isinstance(raw.get("parent_event_id"), str)
        else None,
        "correlation_id": raw["correlation_id"].strip()
        if isinstance(raw.get("correlation_id"), str)
        else None,
        "causation_id": raw["causation_id"].strip()
        if isinstance(raw.get("causation_id"), str)
        else None,
        "step_id": raw["step_id"].strip() if isinstance(raw.get("step_id"), str) else None,
        "trace_id": raw["trace_id"].strip() if isinstance(raw.get("trace_id"), str) else None,
        "session_id": raw["session_id"].strip()
        if isinstance(raw.get("session_id"), str)
        else None,
        "derived_from": list(derived_from) if derived_from is not None else None,
    }
    try:
        digest = canonical_json(normalized)
        payload_bytes = payload_size(payload)
    except (TypeError, ValueError, RecursionError):
        return None
    registration = (
        UNREGISTERED_REGISTRATION
        if event_type_class == "UNREGISTERED"
        and names_unregistered_type(event_type, schema_version)
        else None
    )
    parsed = ParsedEvent(
        event_id=normalized["event_id"],
        schema_version=schema_version,
        system_id=normalized["system_id"],
        system_version=normalized["system_version"],
        run_id=normalized["run_id"],
        event_type=event_type,
        event_type_class=event_type_class,
        timestamp=parsed_ts,
        timestamp_utc=ts_utc,
        producer_id=normalized["producer_id"],
        evidence_basis=normalized["evidence_basis"],
        payload=payload,
        sequence_number=sequence_number,
        parent_event_id=normalized["parent_event_id"],
        correlation_id=normalized["correlation_id"],
        causation_id=normalized["causation_id"],
        step_id=normalized["step_id"],
        trace_id=normalized["trace_id"],
        session_id=normalized["session_id"],
        canonical_digest=digest,
        payload_bytes=payload_bytes,
        derived_from=derived_from,
        registration=registration,
    )
    return (normalized, parsed)


def check_envelopes(
    lines: list[str],
    profile: AgentProfile,
    gaps: GapAccumulator,
    validated: list[tuple[int, str, Any]] | None = None,
) -> tuple[list[ParsedEvent], dict[str, Any]]:
    if validated is None:
        validated = _validate_lines(lines)
    valid_events: list[ParsedEvent] = []
    issue_counts: dict[str, int] = defaultdict(int)
    unregistered_types: set[str] = set()
    unknown_field_lines: list[dict[str, int]] = []
    refused_line_count = 0
    total_lines = len(validated)

    for line_number, line, result in validated:
        refused = isinstance(result, ValidationFailure)
        refusal_code = result.code.value if refused else None
        try:
            raw = json.loads(line)
        except (json.JSONDecodeError, RecursionError):
            raw = None
        ts_utc: str | None = None
        if isinstance(raw, dict):
            parsed_ts_for_gap, _ = parse_tz_timestamp(raw.get("timestamp"))
            if parsed_ts_for_gap is not None:
                ts_utc = parsed_ts_for_gap.isoformat()
        if refused:
            refused_line_count += 1
            assert refusal_code is not None
            gaps.add("EVENT_REFUSED", refusal_code, "platform_validation", ts_utc)
            issue_counts[refusal_code] += 1

        if not isinstance(raw, dict):
            continue

        unknown_keys = sorted(key for key in raw if key not in _ENVELOPE_FIELDS)
        if unknown_keys:
            unknown_field_lines.append(
                {
                    "line_number": line_number,
                    "unknown_field_count": len(unknown_keys),
                }
            )

        event_type_val = raw.get("event_type")
        event_type_class = "INVALID"
        if is_non_empty_str(event_type_val):
            event_type_clean = event_type_val.strip()
            event_type_class = _classify_event_type(event_type_clean, profile)
            if event_type_class == "UNNAMESPACED":
                gaps.add(
                    "EVENT_UNREGISTERED",
                    "EVENT_UNREGISTERED:unnamespaced",
                    "envelope",
                    ts_utc,
                )
                issue_counts["EVENT_UNREGISTERED"] += 1
            elif (
                event_type_class == "UNREGISTERED"
                and not refused
                and names_unregistered_type(event_type_clean, raw.get("schema_version"))
            ):
                unregistered_types.add(event_type_clean)
                gaps.add(
                    "EVENT_UNREGISTERED",
                    f"EVENT_UNREGISTERED:{event_type_clean}",
                    "envelope",
                    ts_utc,
                )

        if refused and result.code is not ValidationCode.SCHEMA_VALIDATION_ERROR:
            continue

        built = _diagnostic_event(raw, profile)
        if built is None:
            continue
        _, parsed = built
        parsed = ParsedEvent(
            event_id=parsed.event_id,
            schema_version=parsed.schema_version,
            system_id=parsed.system_id,
            system_version=parsed.system_version,
            run_id=parsed.run_id,
            event_type=parsed.event_type,
            event_type_class=parsed.event_type_class,
            timestamp=parsed.timestamp,
            timestamp_utc=parsed.timestamp_utc,
            producer_id=parsed.producer_id,
            evidence_basis=parsed.evidence_basis,
            payload=parsed.payload,
            sequence_number=parsed.sequence_number,
            parent_event_id=parsed.parent_event_id,
            correlation_id=parsed.correlation_id,
            causation_id=parsed.causation_id,
            step_id=parsed.step_id,
            trace_id=parsed.trace_id,
            session_id=parsed.session_id,
            canonical_digest=parsed.canonical_digest,
            payload_bytes=parsed.payload_bytes,
            derived_from=parsed.derived_from,
            platform_accepted=not refused,
            registration=parsed.registration,
        )
        valid_events.append(parsed)

    summary = {
        "total_lines": total_lines,
        "valid_envelope_count": len(valid_events),
        "refused_line_count": refused_line_count,
        "issue_counts": {key: issue_counts[key] for key in sorted(issue_counts)},
        "unregistered_event_types": sorted(unregistered_types),
        "unregistered_registrations": {
            event_type: UNREGISTERED_REGISTRATION
            for event_type in sorted(unregistered_types)
        },
        "unknown_field_lines": unknown_field_lines,
    }
    return valid_events, summary


def check_identity(
    events: list[ParsedEvent],
    gaps: GapAccumulator,
) -> tuple[list[ParsedEvent], dict[str, Any]]:
    grouped: dict[str, list[ParsedEvent]] = defaultdict(list)
    for event in events:
        grouped[event.event_id].append(event)

    deduped: list[ParsedEvent] = []
    duplicate_exact_count = 0
    duplicate_conflict_count = 0
    conflicting_event_ids: list[str] = []

    for event_id in sorted(grouped):
        group = sorted(grouped[event_id], key=lambda item: item.canonical_digest)
        unique_digests = {item.canonical_digest for item in group}
        if len(unique_digests) == 1:
            if len(group) > 1:
                duplicate_exact_count += len(group) - 1
            deduped.append(group[0])
        else:
            duplicate_conflict_count += 1
            conflicting_event_ids.append(event_id)
            for item in group:
                gaps.add("EVENT_REFUSED", "EVENT_ID_CONFLICT", "identity", item.timestamp_utc)
            deduped.append(group[0])

    deduped.sort(key=lambda item: (item.run_id, item.producer_id, item.timestamp_utc, item.event_id))
    summary = {
        "unique_event_count": len(deduped),
        "duplicate_exact_count": duplicate_exact_count,
        "duplicate_conflict_count": duplicate_conflict_count,
        "conflicting_event_ids": conflicting_event_ids,
    }
    return deduped, summary


def _check_sequence_for_run(
    run_events: list[ParsedEvent],
    end_events: list[ParsedEvent],
    gaps: GapAccumulator,
) -> tuple[dict[str, Any], bool, bool, bool]:
    by_producer: dict[str, list[ParsedEvent]] = defaultdict(list)
    for event in run_events:
        by_producer[event.producer_id].append(event)

    declared_last_by_producer: dict[str, int] = {}
    contradictory = False
    incomplete = False
    missing_last_sequence: set[str] = set()

    for end_event in end_events:
        raw_last = end_event.payload.get("last_sequence")
        if raw_last is None:
            continue
        if not isinstance(raw_last, dict):
            contradictory = True
            gaps.add(
                "RUN_CONTRADICTORY",
                "INVALID_LAST_SEQUENCE",
                "sequence",
                end_event.timestamp_utc,
            )
            continue
        for producer_id in sorted(raw_last):
            seq_val = raw_last[producer_id]
            if not is_non_negative_int(seq_val):
                contradictory = True
                gaps.add(
                    "RUN_CONTRADICTORY",
                    "INVALID_LAST_SEQUENCE",
                    "sequence",
                    end_event.timestamp_utc,
                )
                continue
            if (
                producer_id in declared_last_by_producer
                and declared_last_by_producer[producer_id] != seq_val
            ):
                contradictory = True
                gaps.add(
                    "RUN_CONTRADICTORY",
                    "CONFLICTING_LAST_SEQUENCE",
                    "sequence",
                    end_event.timestamp_utc,
                )
            else:
                declared_last_by_producer[producer_id] = seq_val

    all_producers = sorted(set(by_producer) | set(declared_last_by_producer))
    collisions_out: dict[str, list[dict[str, Any]]] = {}
    gaps_out: dict[str, list[int]] = {}
    exceeds_out: dict[str, list[int]] = {}
    unsequenced_counts: dict[str, int] = {}

    for producer_id in all_producers:
        prod_events = by_producer.get(producer_id, [])
        seq_to_events: dict[int, list[ParsedEvent]] = defaultdict(list)
        unseq_count = 0
        for event in prod_events:
            if event.sequence_number is None:
                unseq_count += 1
            else:
                seq_to_events[event.sequence_number].append(event)
        if unseq_count > 0:
            unsequenced_counts[producer_id] = unseq_count

        prod_collisions: list[dict[str, Any]] = []
        for seq_num in sorted(seq_to_events):
            ev_list = seq_to_events[seq_num]
            event_ids = sorted({ev.event_id for ev in ev_list})
            if len(event_ids) > 1:
                contradictory = True
                prod_collisions.append(
                    {
                        "sequence_number": seq_num,
                        "event_ids": event_ids,
                    }
                )
                for ev in ev_list:
                    gaps.add(
                        "RUN_CONTRADICTORY",
                        "SEQUENCE_COLLISION",
                        "sequence",
                        ev.timestamp_utc,
                    )
        if prod_collisions:
            collisions_out[producer_id] = prod_collisions

        observed_seqs = sorted(seq_to_events)
        if producer_id in declared_last_by_producer:
            last_seq = declared_last_by_producer[producer_id]
            exceeding = [seq for seq in observed_seqs if seq > last_seq]
            if exceeding:
                contradictory = True
                exceeds_out[producer_id] = exceeding
                gaps.add(
                    "RUN_CONTRADICTORY",
                    "SEQUENCE_EXCEEDS_LAST_SEQUENCE",
                    "sequence",
                )
            if not observed_seqs:
                expected_start = 0
            elif 0 in seq_to_events:
                expected_start = 0
            else:
                expected_start = 1
            missing = [
                seq for seq in range(expected_start, last_seq + 1) if seq not in seq_to_events
            ]
            if missing:
                incomplete = True
                gaps_out[producer_id] = missing
                gaps.add("RUN_INCOMPLETE", "SEQUENCE_GAP", "sequence", count=len(missing))
        else:
            missing_last_sequence.add(producer_id)
            if len(observed_seqs) >= 2:
                internal_missing = [
                    seq
                    for seq in range(observed_seqs[0], observed_seqs[-1] + 1)
                    if seq not in seq_to_events
                ]
                if internal_missing:
                    incomplete = True
                    gaps_out[producer_id] = internal_missing
                    gaps.add(
                        "RUN_INCOMPLETE",
                        "SEQUENCE_GAP",
                        "sequence",
                        count=len(internal_missing),
                    )

    unknown = len(missing_last_sequence) > 0
    return (
        {
            "declared_last_sequence": {
                key: declared_last_by_producer[key] for key in sorted(declared_last_by_producer)
            },
            "missing_last_sequence_producers": sorted(missing_last_sequence),
            "collisions": collisions_out,
            "gaps": gaps_out,
            "exceeds_last_sequence": exceeds_out,
            "unsequenced_counts": unsequenced_counts,
        },
        contradictory,
        incomplete,
        unknown,
    )


def _detect_parent_cycle(run_events: list[ParsedEvent]) -> bool:
    parent_map = {event.event_id: event.parent_event_id for event in run_events}
    for event_id in sorted(parent_map):
        visited: set[str] = set()
        current: str | None = event_id
        while current is not None and current in parent_map:
            if current in visited:
                return True
            visited.add(current)
            current = parent_map[current]
    return False


def _claimed_stop_supported(
    run_events: list[ParsedEvent],
    code: str,
) -> bool | None:
    stop = agent_stop(
        SimpleNamespace(
            event_id=ev.event_id,
            event_type=ev.event_type,
            payload=ev.payload,
            producer_id=ev.producer_id,
            sequence_number=ev.sequence_number,
            parent_event_id=ev.parent_event_id,
            occurred_at=ev.timestamp,
        )
        for ev in run_events
        if ev.platform_accepted
    )
    return stop.supported if stop is not None and stop.code == code else None


def _check_lifecycle_for_run(
    run_events: list[ParsedEvent],
    profile: AgentProfile,
    gaps: GapAccumulator,
) -> tuple[dict[str, Any], bool, bool]:
    start_events = [ev for ev in run_events if ev.event_type == "run_started"]
    completed_events = [ev for ev in run_events if ev.event_type == "run_completed"]
    failed_events = [ev for ev in run_events if ev.event_type == "run_failed"]
    end_events = completed_events + failed_events

    issues: set[str] = set()
    contradictory = False
    incomplete = False
    stop_reason: str | None = None
    end_event_type: str | None = None
    claimed_stop_code: str | None = None
    claimed_stop_supported: bool | None = None

    if len(start_events) == 0:
        issues.add("MISSING_RUN_STARTED")
        incomplete = True
        gaps.add("RUN_INCOMPLETE", "MISSING_RUN_STARTED", "lifecycle")
    elif len(start_events) > 1:
        issues.add("DUPLICATE_RUN_STARTED")
        contradictory = True
        for ev in start_events:
            gaps.add("RUN_CONTRADICTORY", "DUPLICATE_RUN_STARTED", "lifecycle", ev.timestamp_utc)

    if len(end_events) == 0:
        issues.add("MISSING_RUN_END")
        incomplete = True
        gaps.add("RUN_INCOMPLETE", "MISSING_RUN_END", "lifecycle")
    elif len(end_events) > 1:
        issues.add("MULTIPLE_RUN_ENDS")
        contradictory = True
        for ev in end_events:
            gaps.add("RUN_CONTRADICTORY", "MULTIPLE_RUN_ENDS", "lifecycle", ev.timestamp_utc)
    else:
        end_ev = end_events[0]
        end_event_type = end_ev.event_type
        raw_stop = end_ev.payload.get("stop_reason")
        if not is_non_empty_str(raw_stop):
            issues.add("MISSING_STOP_REASON")
            gaps.add("FIELD_MISSING", "FIELD_MISSING:run_end.stop_reason", "lifecycle", end_ev.timestamp_utc)
        elif raw_stop not in STOP_REASONS:
            issues.add("INVALID_STOP_REASON")
            contradictory = True
            gaps.add("RUN_CONTRADICTORY", "INVALID_STOP_REASON", "lifecycle", end_ev.timestamp_utc)
        else:
            stop_reason = raw_stop
            if end_ev.event_type == "run_completed" and stop_reason not in RUN_COMPLETED_STOP_REASONS:
                issues.add("INVALID_STOP_REASON_FOR_END_TYPE")
                contradictory = True
                gaps.add(
                    "RUN_CONTRADICTORY",
                    "INVALID_STOP_REASON_FOR_END_TYPE",
                    "lifecycle",
                    end_ev.timestamp_utc,
                )
            elif end_ev.event_type == "run_failed" and stop_reason not in RUN_FAILED_STOP_REASONS:
                issues.add("INVALID_STOP_REASON_FOR_END_TYPE")
                contradictory = True
                gaps.add(
                    "RUN_CONTRADICTORY",
                    "INVALID_STOP_REASON_FOR_END_TYPE",
                    "lifecycle",
                    end_ev.timestamp_utc,
                )

        claimed_raw = end_ev.payload.get("claimed_stop_code")
        if claimed_raw is not None:
            if end_ev.event_type == "run_completed":
                issues.add("CLAIMED_STOP_CODE_ON_RUN_COMPLETED")
                contradictory = True
                gaps.add(
                    "RUN_CONTRADICTORY",
                    "CLAIMED_STOP_CODE_ON_RUN_COMPLETED",
                    "lifecycle",
                    end_ev.timestamp_utc,
                )
            elif end_ev.event_type == "run_failed" and stop_reason != "AGENT_ERROR":
                issues.add("CLAIMED_STOP_CODE_WITH_OTHER_STOP_REASON")
                contradictory = True
                gaps.add(
                    "RUN_CONTRADICTORY",
                    "CLAIMED_STOP_CODE_WITH_OTHER_STOP_REASON",
                    "lifecycle",
                    end_ev.timestamp_utc,
                )
            elif end_ev.event_type == "run_failed" and stop_reason == "AGENT_ERROR":
                if (
                    not isinstance(claimed_raw, str)
                    or claimed_raw not in _CLAIMED_STOP_CODES
                ):
                    issues.add("INVALID_CLAIMED_STOP_CODE")
                    contradictory = True
                    gaps.add(
                        "RUN_CONTRADICTORY",
                        "INVALID_CLAIMED_STOP_CODE",
                        "lifecycle",
                        end_ev.timestamp_utc,
                    )
                else:
                    claimed_stop_code = claimed_raw
                    claimed_stop_supported = _claimed_stop_supported(
                        run_events, claimed_raw
                    )

    if len(start_events) == 1 and start_events[0].sequence_number is not None:
        start_ev = start_events[0]
        for ev in run_events:
            if (
                ev.producer_id == start_ev.producer_id
                and ev.sequence_number is not None
                and ev.sequence_number < start_ev.sequence_number
            ):
                issues.add("LIFECYCLE_ORDER_CONTRADICTION")
                contradictory = True
                gaps.add(
                    "RUN_CONTRADICTORY",
                    "LIFECYCLE_ORDER_CONTRADICTION",
                    "lifecycle",
                    ev.timestamp_utc,
                )

    if len(end_events) == 1 and end_events[0].sequence_number is not None:
        end_ev = end_events[0]
        for ev in run_events:
            if (
                ev.producer_id == end_ev.producer_id
                and ev.sequence_number is not None
                and ev.sequence_number > end_ev.sequence_number
            ):
                issues.add("LIFECYCLE_ORDER_CONTRADICTION")
                contradictory = True
                gaps.add(
                    "RUN_CONTRADICTORY",
                    "LIFECYCLE_ORDER_CONTRADICTION",
                    "lifecycle",
                    ev.timestamp_utc,
                )

    tool_called_by_id: dict[str, list[ParsedEvent]] = defaultdict(list)
    tool_completed_by_id: dict[str, list[ParsedEvent]] = defaultdict(list)
    retrieval_started_ids: set[str] = set()
    recovery_attempted_ids: set[str] = set()
    review_requested_ids: set[str] = set()

    for ev in run_events:
        if ev.event_type == "tool_called" and is_non_empty_str(ev.payload.get("call_id")):
            tool_called_by_id[ev.payload["call_id"]].append(ev)
        elif ev.event_type == "tool_completed":
            call_id = ev.payload.get("call_id")
            if is_non_empty_str(call_id):
                tool_completed_by_id[call_id].append(ev)
            else:
                issues.add("TOOL_COMPLETED_WITHOUT_CALL")
                contradictory = True
                gaps.add(
                    "RUN_CONTRADICTORY",
                    "TOOL_COMPLETED_WITHOUT_CALL",
                    "lifecycle",
                    ev.timestamp_utc,
                )
        elif ev.event_type == "retrieval_started" and is_non_empty_str(
            ev.payload.get("retrieval_id")
        ):
            retrieval_started_ids.add(ev.payload["retrieval_id"])
        elif ev.event_type == "recovery_attempted" and is_non_empty_str(
            ev.payload.get("recovery_id")
        ):
            recovery_attempted_ids.add(ev.payload["recovery_id"])
        elif ev.event_type == "human_review_requested" and is_non_empty_str(
            ev.payload.get("review_id")
        ):
            review_requested_ids.add(ev.payload["review_id"])

    for call_id in sorted(tool_completed_by_id):
        completions = tool_completed_by_id[call_id]
        if len(completions) > 1:
            issues.add("DUPLICATE_TOOL_COMPLETION")
            contradictory = True
            for ev in completions:
                gaps.add(
                    "RUN_CONTRADICTORY",
                    "DUPLICATE_TOOL_COMPLETION",
                    "lifecycle",
                    ev.timestamp_utc,
                )
        calls = tool_called_by_id.get(call_id, [])
        if not calls:
            issues.add("TOOL_COMPLETED_WITHOUT_CALL")
            contradictory = True
            for ev in completions:
                gaps.add(
                    "RUN_CONTRADICTORY",
                    "TOOL_COMPLETED_WITHOUT_CALL",
                    "lifecycle",
                    ev.timestamp_utc,
                )
        else:
            for comp in completions:
                for call in calls:
                    if (
                        comp.producer_id == call.producer_id
                        and comp.sequence_number is not None
                        and call.sequence_number is not None
                        and comp.sequence_number < call.sequence_number
                    ):
                        issues.add("IMPOSSIBLE_ORDER")
                        contradictory = True
                        gaps.add(
                            "RUN_CONTRADICTORY",
                            "IMPOSSIBLE_ORDER",
                            "lifecycle",
                            comp.timestamp_utc,
                        )

    for ev in run_events:
        if ev.event_type == "retrieval_completed":
            rid = ev.payload.get("retrieval_id")
            if not is_non_empty_str(rid) or rid not in retrieval_started_ids:
                issues.add("RETRIEVAL_COMPLETED_WITHOUT_START")
                contradictory = True
                gaps.add(
                    "RUN_CONTRADICTORY",
                    "RETRIEVAL_COMPLETED_WITHOUT_START",
                    "lifecycle",
                    ev.timestamp_utc,
                )
        elif ev.event_type == "recovery_completed":
            rid = ev.payload.get("recovery_id")
            if not is_non_empty_str(rid) or rid not in recovery_attempted_ids:
                issues.add("RECOVERY_COMPLETED_WITHOUT_ATTEMPT")
                contradictory = True
                gaps.add(
                    "RUN_CONTRADICTORY",
                    "RECOVERY_COMPLETED_WITHOUT_ATTEMPT",
                    "lifecycle",
                    ev.timestamp_utc,
                )
        elif ev.event_type == "human_review_completed":
            rid = ev.payload.get("review_id")
            if not is_non_empty_str(rid) or rid not in review_requested_ids:
                issues.add("HUMAN_REVIEW_COMPLETED_WITHOUT_REQUEST")
                contradictory = True
                gaps.add(
                    "RUN_CONTRADICTORY",
                    "HUMAN_REVIEW_COMPLETED_WITHOUT_REQUEST",
                    "lifecycle",
                    ev.timestamp_utc,
                )

    if _detect_parent_cycle(run_events):
        issues.add("PARENT_CYCLE")
        contradictory = True
        gaps.add("RUN_CONTRADICTORY", "PARENT_CYCLE", "lifecycle")

    max_events = profile.limits.get("max_events")
    if is_strict_int(max_events) and max_events >= 0:
        counted_events = [ev for ev in run_events if not is_worker_lifecycle(ev)]
        if len(counted_events) > max_events:
            issues.add(EVENT_LIMIT_CODE)
            incomplete = True
            gaps.add("RUN_INCOMPLETE", EVENT_LIMIT_CODE, "lifecycle")

    unexplained_failure = False
    if (
        len(end_events) == 1
        and end_events[0].event_type == "run_failed"
        and stop_reason != "AGENT_REFUSED"
    ):
        has_error = any(ev.event_type == "error" for ev in run_events)
        has_failed_tool = any(
            ev.event_type == "tool_completed" and ev.payload.get("success") is False
            for ev in run_events
        )
        if not has_error and not has_failed_tool:
            unexplained_failure = True
            gaps.add(
                "UNEXPLAINED_FAILURE",
                "UNEXPLAINED_FAILURE",
                "lifecycle",
                end_events[0].timestamp_utc,
            )

    lifecycle = {
        "run_started_count": len(start_events),
        "run_completed_count": len(completed_events),
        "run_failed_count": len(failed_events),
        "end_event_type": end_event_type,
        "stop_reason": stop_reason,
        "unexplained_failure": unexplained_failure,
        "issues": sorted(issues),
    }
    if claimed_stop_code is not None:
        lifecycle["claimed_stop_code"] = claimed_stop_code
        lifecycle["claimed_stop_supported"] = claimed_stop_supported
    return lifecycle, contradictory, incomplete


def _check_payload_for_run(
    run_events: list[ParsedEvent],
    profile: AgentProfile,
    gaps: GapAccumulator,
) -> tuple[dict[str, Any], bool]:
    missing_section5: set[str] = set()
    missing_section41: set[str] = set()
    model_outputs = [ev for ev in run_events if ev.event_type == "model_output"]
    answering_model_named = len(model_outputs) > 0
    payload_limit_exceeded = False

    max_payload_bytes = profile.limits.get("max_payload_bytes")
    if max_payload_bytes is None:
        max_payload_bytes = profile.limits.get("max_payload_size")

    plan_created_fields = tuple(
        name
        for name in PlanCreatedPayload.model_fields
        if name not in {"unknown_fields", "time_basis"}
    )
    plan_changed_fields = tuple(
        name
        for name in PlanChangedPayload.model_fields
        if name not in {"unknown_fields", "time_basis"}
    )
    memory_read_fields = tuple(
        name
        for name in MemoryReadPayload.model_fields
        if name not in {"unknown_fields", "time_basis"}
    )
    memory_written_fields = tuple(
        name
        for name in MemoryWrittenPayload.model_fields
        if name not in {"unknown_fields", "time_basis"}
    )

    for ev in run_events:
        payload = ev.payload
        if (
            is_strict_int(max_payload_bytes)
            and max_payload_bytes >= 0
            and not is_worker_lifecycle(ev)
            and ev.payload_bytes > max_payload_bytes
        ):
            payload_limit_exceeded = True
            gaps.add("RUN_INCOMPLETE", PAYLOAD_LIMIT_CODE, "payload", ev.timestamp_utc)

        if ev.event_type == "tool_completed":
            if not isinstance(payload.get("success"), bool):
                code = "FIELD_MISSING:tool_completed.success"
                missing_section5.add(code)
                gaps.add("FIELD_MISSING", code, "payload", ev.timestamp_utc)
            if "error_code" not in payload:
                code = "FIELD_MISSING:tool_completed.error_code"
                missing_section5.add(code)
                gaps.add("FIELD_MISSING", code, "payload", ev.timestamp_utc)
            elif payload["error_code"] is not None and not is_non_empty_str(payload["error_code"]):
                code = "FIELD_MISSING:tool_completed.error_code"
                missing_section5.add(code)
                gaps.add("FIELD_MISSING", code, "payload", ev.timestamp_utc)
            if not is_non_negative_number(payload.get("latency_ms")):
                code = "FIELD_MISSING:tool_completed.latency_ms"
                missing_section5.add(code)
                gaps.add("FIELD_MISSING", code, "payload", ev.timestamp_utc)

        elif ev.event_type == "context_assembled":
            if not is_non_negative_int(payload.get("resource_count")):
                code = "FIELD_MISSING:context_assembled.resource_count"
                missing_section5.add(code)
                gaps.add("FIELD_MISSING", code, "payload", ev.timestamp_utc)
            if not is_non_negative_int(payload.get("token_count")):
                code = "FIELD_MISSING:context_assembled.token_count"
                missing_section5.add(code)
                gaps.add("FIELD_MISSING", code, "payload", ev.timestamp_utc)

        elif ev.event_type == "model_output":
            if not is_known_str(payload.get("model_id")):
                answering_model_named = False
                code = "FIELD_MISSING:model_output.model_id"
                missing_section5.add(code)
                gaps.add("FIELD_MISSING", code, "payload", ev.timestamp_utc)
            if not is_known_str(payload.get("model_version")):
                code = "FIELD_MISSING:model_output.model_version"
                missing_section5.add(code)
                gaps.add("FIELD_MISSING", code, "payload", ev.timestamp_utc)
            if not is_known_str(payload.get("provider")):
                code = "FIELD_MISSING:model_output.provider"
                missing_section5.add(code)
                gaps.add("FIELD_MISSING", code, "payload", ev.timestamp_utc)
            has_total = is_non_negative_int(payload.get("total_tokens"))
            has_split = is_non_negative_int(payload.get("input_tokens")) and is_non_negative_int(
                payload.get("output_tokens")
            )
            if not has_total and not has_split:
                code = "FIELD_MISSING:model_output.tokens"
                missing_section5.add(code)
                gaps.add("FIELD_MISSING", code, "payload", ev.timestamp_utc)

        elif ev.event_type == "plan_created":
            declared_unknown = payload.get("unknown_fields")
            if not isinstance(declared_unknown, list):
                declared_unknown = []
            for field_name in plan_created_fields:
                if field_name not in payload:
                    code = f"FIELD_MISSING:plan_created.{field_name}"
                    missing_section5.add(code)
                    gaps.add("FIELD_MISSING", code, "payload", ev.timestamp_utc)
                    continue
                value = payload.get(field_name)
                if field_name == "plan_id" and not is_non_empty_str(value):
                    code = "FIELD_MISSING:plan_created.plan_id"
                    missing_section5.add(code)
                    gaps.add("FIELD_MISSING", code, "payload", ev.timestamp_utc)
                elif field_name == "steps":
                    if value is None and "steps" in declared_unknown:
                        continue
                    if value is None or not isinstance(value, list):
                        code = "FIELD_MISSING:plan_created.steps"
                        missing_section5.add(code)
                        gaps.add("FIELD_MISSING", code, "payload", ev.timestamp_utc)

        elif ev.event_type == "plan_changed":
            declared_unknown = payload.get("unknown_fields")
            if not isinstance(declared_unknown, list):
                declared_unknown = []
            for field_name in plan_changed_fields:
                if field_name not in payload:
                    code = f"FIELD_MISSING:plan_changed.{field_name}"
                    missing_section5.add(code)
                    gaps.add("FIELD_MISSING", code, "payload", ev.timestamp_utc)
                    continue
                value = payload.get(field_name)
                if field_name == "plan_id":
                    if not is_non_empty_str(value):
                        code = "FIELD_MISSING:plan_changed.plan_id"
                        missing_section5.add(code)
                        gaps.add("FIELD_MISSING", code, "payload", ev.timestamp_utc)
                elif field_name == "reason":
                    if value is not None and not is_known_str(value):
                        code = "FIELD_MISSING:plan_changed.reason"
                        missing_section5.add(code)
                        gaps.add("FIELD_MISSING", code, "payload", ev.timestamp_utc)
                    elif value is None and field_name not in declared_unknown:
                        code = "FIELD_MISSING:plan_changed.reason"
                        missing_section5.add(code)
                        gaps.add("FIELD_MISSING", code, "payload", ev.timestamp_utc)
                elif value is None:
                    if field_name not in declared_unknown:
                        code = f"FIELD_MISSING:plan_changed.{field_name}"
                        missing_section5.add(code)
                        gaps.add("FIELD_MISSING", code, "payload", ev.timestamp_utc)
                elif not isinstance(value, list):
                    code = f"FIELD_MISSING:plan_changed.{field_name}"
                    missing_section5.add(code)
                    gaps.add("FIELD_MISSING", code, "payload", ev.timestamp_utc)

        elif ev.event_type == "memory_read":
            declared_unknown = payload.get("unknown_fields")
            if not isinstance(declared_unknown, list):
                declared_unknown = []
            for field_name in memory_read_fields:
                if field_name not in payload:
                    code = f"FIELD_MISSING:memory_read.{field_name}"
                    missing_section5.add(code)
                    gaps.add("FIELD_MISSING", code, "payload", ev.timestamp_utc)
            raw_found = payload.get("found")
            found = raw_found if isinstance(raw_found, bool) else None
            if "memory_key" in payload:
                value = payload.get("memory_key")
                if value is None and "memory_key" in declared_unknown:
                    pass
                elif not is_non_empty_str(value):
                    code = "FIELD_MISSING:memory_read.memory_key"
                    missing_section5.add(code)
                    gaps.add("FIELD_MISSING", code, "payload", ev.timestamp_utc)
            if "found" in payload:
                if raw_found is None and "found" in declared_unknown:
                    pass
                elif not isinstance(raw_found, bool):
                    code = "FIELD_MISSING:memory_read.found"
                    missing_section5.add(code)
                    gaps.add("FIELD_MISSING", code, "payload", ev.timestamp_utc)
            if found is not False:
                if "source" in payload:
                    source = payload.get("source")
                    if source is None and "source" in declared_unknown:
                        pass
                    elif not is_known_str(source):
                        code = "FIELD_MISSING:memory_read.source"
                        missing_section5.add(code)
                        gaps.add("FIELD_MISSING", code, "payload", ev.timestamp_utc)
                if "age_seconds" in payload:
                    age = payload.get("age_seconds")
                    if age is None and "age_seconds" in declared_unknown:
                        pass
                    elif not is_non_negative_number(age):
                        code = "FIELD_MISSING:memory_read.age_seconds"
                        missing_section5.add(code)
                        gaps.add("FIELD_MISSING", code, "payload", ev.timestamp_utc)
            elif found is False:
                source = payload.get("source")
                age = payload.get("age_seconds")
                if source is not None and not is_known_str(source):
                    code = "FIELD_MISSING:memory_read.source"
                    missing_section5.add(code)
                    gaps.add("FIELD_MISSING", code, "payload", ev.timestamp_utc)
                if age is not None and not is_non_negative_number(age):
                    code = "FIELD_MISSING:memory_read.age_seconds"
                    missing_section5.add(code)
                    gaps.add("FIELD_MISSING", code, "payload", ev.timestamp_utc)

        elif ev.event_type == "memory_written":
            declared_unknown = payload.get("unknown_fields")
            if not isinstance(declared_unknown, list):
                declared_unknown = []
            for field_name in memory_written_fields:
                if field_name not in payload:
                    code = f"FIELD_MISSING:memory_written.{field_name}"
                    missing_section5.add(code)
                    gaps.add("FIELD_MISSING", code, "payload", ev.timestamp_utc)
            if "memory_key" in payload:
                value = payload.get("memory_key")
                if value is None and "memory_key" in declared_unknown:
                    pass
                elif not is_non_empty_str(value):
                    code = "FIELD_MISSING:memory_written.memory_key"
                    missing_section5.add(code)
                    gaps.add("FIELD_MISSING", code, "payload", ev.timestamp_utc)
            if "source" in payload:
                value = payload.get("source")
                if value is None and "source" in declared_unknown:
                    pass
                elif not is_known_str(value):
                    code = "FIELD_MISSING:memory_written.source"
                    missing_section5.add(code)
                    gaps.add("FIELD_MISSING", code, "payload", ev.timestamp_utc)
            if "replaced" in payload:
                value = payload.get("replaced")
                if value is None and "replaced" in declared_unknown:
                    pass
                elif not isinstance(value, bool):
                    code = "FIELD_MISSING:memory_written.replaced"
                    missing_section5.add(code)
                    gaps.add("FIELD_MISSING", code, "payload", ev.timestamp_utc)

        elif ev.event_type == "run_started":
            sha = payload.get("input_sha256")
            if not isinstance(sha, str) or not SHA256_RE.match(sha):
                code = "FIELD_MISSING:run_started.input_sha256"
                missing_section41.add(code)
                gaps.add("FIELD_MISSING", code, "payload", ev.timestamp_utc)
            for field_name in RUN_STARTED_REQUIRED_FIELDS:
                value = payload.get(field_name)
                if field_name in {"run_settings", "tool_versions"}:
                    present = isinstance(value, dict)
                else:
                    present = is_known_str(value)
                if not present:
                    code = f"FIELD_MISSING:run_started.{field_name}"
                    missing_section41.add(code)
                    gaps.add("FIELD_MISSING", code, "payload", ev.timestamp_utc)

    return (
        {
            "model_output_count": len(model_outputs),
            "answering_model_named": answering_model_named,
            "missing_section5_fields": sorted(missing_section5),
            "missing_section41_fields": sorted(missing_section41),
            "payload_limit_exceeded": payload_limit_exceeded,
        },
        payload_limit_exceeded,
    )


def _compute_derived_measures(run_events: list[ParsedEvent], stop_reason: str | None) -> dict[str, Any]:
    tool_calls = [ev for ev in run_events if ev.event_type == "tool_called"]
    tool_completions = [ev for ev in run_events if ev.event_type == "tool_completed"]
    distinct_tools = sorted(
        {
            ev.payload["tool_name"]
            for ev in tool_calls + tool_completions
            if is_non_empty_str(ev.payload.get("tool_name"))
        }
    )
    signatures: dict[str, int] = defaultdict(int)
    for ev in tool_calls:
        sig = canonical_json(
            {
                "tool_name": ev.payload.get("tool_name"),
                "arguments": ev.payload.get("arguments"),
            }
        )
        signatures[sig] += 1
    repeated_identical_calls = sum(count - 1 for count in signatures.values() if count > 1)
    tool_errors = sum(1 for ev in tool_completions if ev.payload.get("success") is False)
    model_outputs = [ev for ev in run_events if ev.event_type == "model_output"]
    total_tokens = 0
    for ev in model_outputs:
        if is_non_negative_int(ev.payload.get("total_tokens")):
            total_tokens += ev.payload["total_tokens"]
        else:
            inp = ev.payload.get("input_tokens")
            out = ev.payload.get("output_tokens")
            if is_non_negative_int(inp):
                total_tokens += inp
            if is_non_negative_int(out):
                total_tokens += out
    context_resources = sum(
        ev.payload["resource_count"]
        for ev in run_events
        if ev.event_type == "context_assembled"
        and is_non_negative_int(ev.payload.get("resource_count"))
    )
    derived = {
        "tool_calls": len(tool_calls),
        "distinct_tools": len(distinct_tools),
        "repeated_identical_calls": repeated_identical_calls,
        "tool_errors": tool_errors,
        "model_calls": len(model_outputs),
        "tokens": total_tokens,
        "context_resources": context_resources,
        "stop_reason": stop_reason,
    }
    mismatches: list[str] = []
    for ev in run_events:
        if ev.event_type in {"run_completed", "run_failed"}:
            reported = ev.payload.get("reported_totals")
            if isinstance(reported, dict):
                for key in sorted(reported):
                    if key in derived and reported[key] != derived[key]:
                        mismatches.append(key)
    derived["totals_mismatches"] = sorted(set(mismatches))
    return derived


def _assess_run_visibility(run_events: list[ParsedEvent], profile: AgentProfile) -> tuple[str, list[str]]:
    reasons: list[str] = []
    has_answer = any(
        ev.event_type in {"answer_generated", "model_output"} for ev in run_events
    ) or any(
        ev.event_type == "run_completed"
        and ev.payload.get("stop_reason") in RUN_COMPLETED_STOP_REASONS
        for ev in run_events
    )
    if not has_answer:
        return "NONE", ["no final answer or completed run observed"]

    tool_calls = [ev for ev in run_events if ev.event_type == "tool_called"]
    tool_completions = [ev for ev in run_events if ev.event_type == "tool_completed"]
    model_outputs = [ev for ev in run_events if ev.event_type == "model_output"]
    step_events = [
        ev
        for ev in run_events
        if ev.event_type
        not in {"run_started", "run_completed", "run_failed"}
    ]

    has_named_tools = bool(tool_calls or tool_completions) and all(
        is_non_empty_str(ev.payload.get("tool_name")) or is_non_empty_str(ev.payload.get("tool_id"))
        for ev in tool_calls + tool_completions
    )
    supports_v1 = has_named_tools or bool(model_outputs)
    if not supports_v1:
        reasons.append("only final answer observed without tool calls or model step events")
        return "V0", reasons

    all_steps_ordered = bool(step_events) and all(
        ev.sequence_number is not None or is_non_empty_str(ev.parent_event_id)
        for ev in step_events
    )
    tool_inputs_present = all(isinstance(ev.payload.get("arguments"), dict) for ev in tool_calls)
    tool_results_present = all(
        isinstance(ev.payload.get("success"), bool)
        and "error_code" in ev.payload
        and ("result" in ev.payload or ev.payload.get("success") is False)
        for ev in tool_completions
    )
    model_details_present = all(
        is_known_str(ev.payload.get("model_id"))
        and (
            "output_text" in ev.payload
            or is_non_negative_int(ev.payload.get("output_tokens"))
            or is_non_negative_int(ev.payload.get("total_tokens"))
        )
        for ev in model_outputs
    )
    if not (all_steps_ordered and tool_inputs_present and tool_results_present and model_details_present):
        if not all_steps_ordered:
            reasons.append("step events lack ordering fields")
        if not tool_inputs_present:
            reasons.append("tool_called events lack structured arguments")
        if not tool_results_present:
            reasons.append("tool_completed events lack result or error fields")
        if not model_details_present:
            reasons.append("model_output events lack model identity or output details")
        return "V1", reasons

    unknown_time_basis = any(ev.payload.get("time_basis") == "UNKNOWN" for ev in run_events)
    distinct_step_times = {ev.timestamp_utc for ev in step_events}
    real_times_ok = not unknown_time_basis and (
        len(step_events) < 2 or len(distinct_step_times) >= 2
    )
    event_ids = {ev.event_id for ev in run_events}
    parents_ok = len(step_events) == 0 or all(
        is_non_empty_str(ev.parent_event_id) and ev.parent_event_id in event_ids
        for ev in step_events
    )
    has_plan = any(ev.event_type in {"plan_created", "plan_changed"} for ev in run_events)
    has_memory = any(ev.event_type in {"memory_read", "memory_written"} for ev in run_events)
    planning_cap = profile.capabilities.get("planning", "UNKNOWN")
    memory_cap = profile.capabilities.get("memory", "UNKNOWN")
    plan_ok = (planning_cap != "YES") or has_plan
    memory_ok = (memory_cap != "YES") or has_memory
    plan_or_memory_ok = plan_ok and memory_ok and (
        has_plan or has_memory or (planning_cap == "NO" and memory_cap == "NO")
    )

    if not (real_times_ok and parents_ok and plan_or_memory_ok):
        if unknown_time_basis:
            reasons.append("time_basis is UNKNOWN on at least one event")
        elif len(step_events) >= 2 and len(distinct_step_times) < 2:
            reasons.append("all step events share one timestamp")
        if not parents_ok:
            reasons.append("step events lack valid parent_event_id links")
        if not plan_or_memory_ok:
            reasons.append("expected plan or memory events are absent")
        return "V2", reasons

    return "V3", []


def _platform_events(events: list[ParsedEvent]) -> list[ParsedEvent]:
    accepted: dict[str, ParsedEvent] = {}
    for event in events:
        if event.platform_accepted and event.event_id not in accepted:
            accepted[event.event_id] = event

    next_number: dict[tuple[str, str | None], int] = {}
    normalized: list[ParsedEvent] = []
    for event in accepted.values():
        key = (event.run_id, event.producer_id)
        sequence_number = event.sequence_number
        if sequence_number is None:
            sequence_number = next_number.get(key, 0) + 1
        next_number[key] = max(next_number.get(key, 0), int(sequence_number))
        normalized.append(replace(event, sequence_number=int(sequence_number)))
    return normalized


def _platform_assessments(
    events: list[ParsedEvent],
) -> dict[str, Any]:
    by_run: dict[str, list[ParsedEvent]] = defaultdict(list)
    for event in _platform_events(events):
        by_run[event.run_id].append(event)
    return {
        run_id: assess_completeness(run_events)
        for run_id, run_events in by_run.items()
    }


def check_runs(
    events: list[ParsedEvent],
    profile: AgentProfile,
    gaps: GapAccumulator,
    *,
    platform_events: list[ParsedEvent] | None = None,
    refused_counts_by_run: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    by_run: dict[str, list[ParsedEvent]] = defaultdict(list)
    for event in events:
        by_run[event.run_id].append(event)
    platform_assessments = _platform_assessments(
        events if platform_events is None else platform_events
    )
    refused_counts = refused_counts_by_run or {}

    runs_out: list[dict[str, Any]] = []
    for run_id in sorted(by_run):
        run_events = by_run[run_id]
        end_events = [
            ev for ev in run_events if ev.event_type in {"run_completed", "run_failed"}
        ]
        seq_info, seq_contra, seq_incomplete, seq_unknown = _check_sequence_for_run(
            run_events, end_events, gaps
        )
        life_info, life_contra, life_incomplete = _check_lifecycle_for_run(
            run_events, profile, gaps
        )
        payload_info, payload_incomplete = _check_payload_for_run(run_events, profile, gaps)
        observed_vis, vis_reasons = _assess_run_visibility(run_events, profile)
        derived = _compute_derived_measures(run_events, life_info["stop_reason"])
        deps = event_dependencies(run_events)
        dependencies = {
            "links": [
                {"event_id": link.event_id, "source_event_id": link.source_event_id}
                for link in deps.links
            ],
            "not_found": [
                {"event_id": link.event_id, "source_event_id": link.source_event_id}
                for link in deps.not_found
            ],
            "cycles": [list(cycle) for cycle in deps.cycles],
            "not_reported": list(deps.not_reported),
            "used_nothing": list(deps.used_nothing),
        }

        flags = {
            "CONTRADICTORY": seq_contra or life_contra,
            "INCOMPLETE": seq_incomplete or life_incomplete or payload_incomplete,
            "UNKNOWN": seq_unknown,
            "COMPLETE": True,
        }
        completeness_status = next(
            status for status in COMPLETENESS_PRECEDENCE if flags[status]
        )
        refused_event_count = refused_counts.get(run_id, 0)
        if refused_event_count > 0 and completeness_status in {"COMPLETE", "UNKNOWN"}:
            completeness_status = "INCOMPLETE"
        release_info = RELEASE_LIMITS[completeness_status]
        counts_as_passed = release_info["counts_as_passed"] and refused_event_count == 0
        assessment = platform_assessments.get(run_id)

        runs_out.append(
            {
                "run_id": run_id,
                "event_count": len(run_events),
                "producers": sorted({ev.producer_id for ev in run_events}),
                "sequence": seq_info,
                "lifecycle": life_info,
                "completeness": {
                    "status": completeness_status,
                    "analysis_mode": release_info["analysis_mode"],
                    "release_limit": release_info["release_limit"],
                    "counts_as_passed": counts_as_passed,
                },
                "platform_completeness": {
                    "value": (
                        assessment.value.value
                        if assessment is not None and assessment.value is not None
                        else None
                    ),
                    "causes": (
                        sorted(assessment.causes) if assessment is not None else []
                    ),
                },
                "refused_event_count": refused_event_count,
                "payload": payload_info,
                "visibility": {
                    "observed": observed_vis,
                    "reasons": vis_reasons,
                },
                "derived_measures": derived,
                "dependencies": dependencies,
            }
        )
    return runs_out


def check_visibility(
    runs: list[dict[str, Any]],
    profile: AgentProfile,
) -> dict[str, Any]:
    declared = profile.visibility_level
    if not runs:
        return {
            "declared": declared,
            "observed": "NONE",
            "effective": "NONE",
            "mismatch": declared != "NONE",
            "mismatch_direction": "OVER_DECLARED",
            "reasons": ["no valid runs observed"],
        }
    observed = min(
        (run["visibility"]["observed"] for run in runs),
        key=lambda level: VISIBILITY_ORDER[level],
    )
    effective = min(
        (declared, observed),
        key=lambda level: VISIBILITY_ORDER[level],
    )
    mismatch = declared != observed
    if VISIBILITY_ORDER[declared] > VISIBILITY_ORDER[observed]:
        direction = "OVER_DECLARED"
    elif VISIBILITY_ORDER[declared] < VISIBILITY_ORDER[observed]:
        direction = "UNDER_DECLARED"
    else:
        direction = None
    reasons = sorted(
        {reason for run in runs for reason in run["visibility"]["reasons"]}
    )
    return {
        "declared": declared,
        "observed": observed,
        "effective": effective,
        "mismatch": mismatch,
        "mismatch_direction": direction,
        "reasons": reasons,
    }


def check_tools(
    events: list[ParsedEvent],
    profile: AgentProfile,
) -> dict[str, Any]:
    used_tools: set[str] = set()
    for ev in events:
        if ev.event_type in {"tool_called", "tool_completed"}:
            name = ev.payload.get("tool_name")
            if not is_non_empty_str(name):
                name = ev.payload.get("tool_id")
            if is_non_empty_str(name):
                used_tools.add(name.strip())

    undeclared = sorted(name for name in used_tools if name not in profile.tools)
    defaulted = sorted(
        name for name, tool in profile.tools.items() if tool.defaulted_to_write
    )
    invalid_effects = sorted(
        name for name, tool in profile.tools.items() if tool.invalid_effect
    )
    effective_effects: dict[str, str] = {}
    for name in sorted(set(profile.tools) | used_tools):
        if name in profile.tools:
            effective_effects[name] = profile.tools[name].effective_effect
        else:
            effective_effects[name] = "WRITE"

    write_tools_used = sorted(
        name for name in used_tools if effective_effects.get(name) == "WRITE"
    )
    required_missing = sorted(
        name for name in profile.required_tools if name not in used_tools
    )
    return {
        "declared_tools": sorted(profile.tools),
        "used_tools": sorted(used_tools),
        "undeclared_tools": undeclared,
        "tools_defaulted_to_write": defaulted,
        "tools_with_invalid_effect": invalid_effects,
        "effective_effects": effective_effects,
        "write_tools_used": write_tools_used,
        "required_tools_not_seen": required_missing,
    }


def check_signals(
    events: list[ParsedEvent],
    profile: AgentProfile,
    effective_visibility: str,
    gaps: GapAccumulator,
) -> list[dict[str, Any]]:
    eff_order = VISIBILITY_ORDER[effective_visibility]
    tools_cap = profile.capabilities.get("tools", "UNKNOWN")
    retrieval_cap = profile.capabilities.get("retrieval", "UNKNOWN")
    has_tool_called = any(ev.event_type == "tool_called" for ev in events)
    has_tool_completed = any(ev.event_type == "tool_completed" for ev in events)
    has_answer = any(ev.event_type in {"answer_generated", "model_output"} for ev in events)
    has_source_event = any(
        ev.event_type in {"tool_completed", "retrieval_completed", "context_resource_used"}
        for ev in events
    )
    has_trust_or_age_rule = any(
        tool.trust_level is not None or tool.max_age_seconds is not None
        for tool in profile.tools.values()
    )
    has_purpose_group = any(tool.purpose_group is not None for tool in profile.tools.values())
    has_hesitation_event = any(
        ev.event_type
        in {
            "verification_attempted",
            "counter_evidence_requested",
            "answer_revised",
            "abstention",
            "answer_generated",
            "model_output",
        }
        for ev in events
    )

    specs: list[tuple[str, str, str, str]] = []

    if tools_cap == "NO":
        specs.append(("loop", "V2", "NOT_APPLICABLE", "profile declares tools=NO"))
    elif eff_order < VISIBILITY_ORDER["V2"]:
        specs.append(("loop", "V2", "NOT_OBSERVABLE", "requires visibility V2"))
    elif not has_tool_called:
        specs.append(("loop", "V2", "NO_DATA", "no tool_called events present"))
    else:
        specs.append(("loop", "V2", "CAN_RUN", "visibility V2 and tool_called events present"))

    if tools_cap == "NO":
        specs.append(
            ("continued_after_bad_result", "V2", "NOT_APPLICABLE", "profile declares tools=NO")
        )
    elif eff_order < VISIBILITY_ORDER["V2"]:
        specs.append(
            ("continued_after_bad_result", "V2", "NOT_OBSERVABLE", "requires visibility V2")
        )
    elif not has_tool_completed:
        specs.append(
            ("continued_after_bad_result", "V2", "NO_DATA", "no tool_completed events present")
        )
    else:
        specs.append(
            (
                "continued_after_bad_result",
                "V2",
                "CAN_RUN",
                "visibility V2 and tool_completed events present",
            )
        )

    if tools_cap == "NO" or not profile.required_tools:
        specs.append(
            (
                "premature_answer",
                "V1",
                "NOT_APPLICABLE",
                "no required tools declared or profile declares tools=NO",
            )
        )
    elif eff_order < VISIBILITY_ORDER["V1"]:
        specs.append(("premature_answer", "V1", "NOT_OBSERVABLE", "requires visibility V1"))
    elif not has_answer:
        specs.append(("premature_answer", "V1", "NO_DATA", "no answer events present"))
    else:
        specs.append(
            ("premature_answer", "V1", "CAN_RUN", "visibility V1, required tools, and answer present")
        )

    if tools_cap == "NO" and retrieval_cap == "NO":
        specs.append(
            (
                "used_weak_source",
                "V2",
                "NOT_APPLICABLE",
                "profile declares tools=NO and retrieval=NO",
            )
        )
    elif eff_order < VISIBILITY_ORDER["V2"]:
        specs.append(("used_weak_source", "V2", "NOT_OBSERVABLE", "requires visibility V2"))
    elif not has_trust_or_age_rule:
        specs.append(
            (
                "used_weak_source",
                "V2",
                "NO_DATA",
                "no tool trust_level or max_age declared in profile",
            )
        )
    elif not has_source_event:
        specs.append(
            ("used_weak_source", "V2", "NO_DATA", "no source-bearing events present")
        )
    else:
        specs.append(
            ("used_weak_source", "V2", "CAN_RUN", "visibility V2 and source metadata present")
        )

    if tools_cap == "NO":
        specs.append(("redundant_tools", "V3", "NOT_APPLICABLE", "profile declares tools=NO"))
    elif eff_order < VISIBILITY_ORDER["V3"]:
        specs.append(("redundant_tools", "V3", "NOT_OBSERVABLE", "requires visibility V3"))
    elif not has_purpose_group:
        specs.append(
            ("redundant_tools", "V3", "NO_DATA", "no tool purpose_group declared in profile")
        )
    elif not has_tool_completed:
        specs.append(("redundant_tools", "V3", "NO_DATA", "no tool_completed events present"))
    else:
        specs.append(
            (
                "redundant_tools",
                "V3",
                "CAN_RUN",
                "visibility V3, purpose_group, and tool_completed events present",
            )
        )

    if eff_order < VISIBILITY_ORDER["V2"]:
        specs.append(("hesitation", "V2", "NOT_OBSERVABLE", "requires visibility V2"))
    elif not has_hesitation_event:
        specs.append(("hesitation", "V2", "NO_DATA", "no answer or verification events present"))
    else:
        specs.append(("hesitation", "V2", "CAN_RUN", "visibility V2 and relevant events present"))

    results: list[dict[str, Any]] = []
    for signal_name, required_level, status, reason in specs:
        if status == "NOT_OBSERVABLE":
            gaps.add("NOT_OBSERVABLE", f"SIGNAL_NOT_OBSERVABLE:{signal_name}", "signals")
        results.append(
            {
                "signal": signal_name,
                "required_level": required_level,
                "effective_level": effective_visibility,
                "status": status,
                "reason": reason,
            }
        )
    return results
