from __future__ import annotations

from collections import defaultdict
from typing import Any

from pydantic import ValidationError

from ai_eval_platform.ingestion.event_validator import (
    EventValidator,
    ValidationFailure,
    ValidationCode,
)
from ai_eval_platform.schemas.events.common import AIEvent

from .models import (
    ALLOWED_ENVELOPE_FIELDS,
    COMPLETENESS_PRECEDENCE,
    CORE_EVENT_TYPES,
    EVIDENCE_BASIS_VALUES,
    NAMESPACED_EVENT_TYPE_RE,
    RELEASE_LIMITS,
    REQUIRED_ENVELOPE_FIELDS,
    RUN_COMPLETED_STOP_REASONS,
    RUN_FAILED_STOP_REASONS,
    RUN_STARTED_REQUIRED_FIELDS,
    SCHEMA_VERSION_RE,
    SHA256_RE,
    STOP_REASONS,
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
    parse_tz_timestamp,
)
import json

UNREGISTERED_NOT_YET_SUPPORTED = "UNREGISTERED_NOT_YET_SUPPORTED"


def _is_type_only_namespaced_refusal(
    line: str,
    failure: ValidationFailure,
) -> bool:
    if failure.code not in {
        ValidationCode.INVALID_ENVELOPE,
        ValidationCode.UNKNOWN_EVENT_TYPE,
    }:
        return False
    try:
        raw = json.loads(line)
    except (json.JSONDecodeError, RecursionError):
        return False
    if not isinstance(raw, dict):
        return False
    event_type = raw.get("event_type")
    if not isinstance(event_type, str):
        return False
    event_type = event_type.strip()
    if not NAMESPACED_EVENT_TYPE_RE.match(event_type):
        return False
    if event_type in CORE_EVENT_TYPES:
        return False
    probe = dict(raw)
    probe["event_type"] = "run_completed"
    try:
        AIEvent.model_validate(probe)
    except (ValidationError, RecursionError):
        return False
    return True


def check_platform_validation(lines: list[str]) -> dict[str, Any]:
    validator = EventValidator()
    refused_lines: list[dict[str, Any]] = []
    blocking_refused_line_count = 0
    for line_number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        result = validator.validate(line)
        if not isinstance(result, ValidationFailure):
            continue
        if _is_type_only_namespaced_refusal(line, result):
            code = UNREGISTERED_NOT_YET_SUPPORTED
        else:
            code = result.code.value
            blocking_refused_line_count += 1
        refused_lines.append({"line_number": line_number, "code": code})
    return {
        "refused_line_count": len(refused_lines),
        "blocking_refused_line_count": blocking_refused_line_count,
        "refused_lines": refused_lines,
    }


def _classify_event_type(event_type: str, profile: AgentProfile) -> str:
    if event_type in CORE_EVENT_TYPES:
        return "CORE"
    if NAMESPACED_EVENT_TYPE_RE.match(event_type):
        if event_type in profile.registered_event_types:
            return "REGISTERED_CUSTOM"
        return "UNREGISTERED"
    return "UNNAMESPACED"


def check_envelopes(
    lines: list[str],
    profile: AgentProfile,
    gaps: GapAccumulator,
) -> tuple[list[ParsedEvent], dict[str, Any]]:
    valid_events: list[ParsedEvent] = []
    issue_counts: dict[str, int] = defaultdict(int)
    unregistered_types: set[str] = set()
    unknown_field_lines: list[dict[str, int]] = []
    refused_line_count = 0
    total_lines = 0

    for line_number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        total_lines += 1
        try:
            raw = json.loads(line)
        except (json.JSONDecodeError, RecursionError):
            gaps.add("EVENT_REFUSED", "INVALID_JSON", "envelope")
            issue_counts["INVALID_JSON"] += 1
            refused_line_count += 1
            continue

        if not isinstance(raw, dict):
            gaps.add("EVENT_REFUSED", "ENVELOPE_NOT_OBJECT", "envelope")
            issue_counts["ENVELOPE_NOT_OBJECT"] += 1
            refused_line_count += 1
            continue

        line_errors: list[str] = []
        raw_ts = raw.get("timestamp")
        parsed_ts, ts_error = parse_tz_timestamp(raw_ts)
        ts_utc = parsed_ts.isoformat() if parsed_ts is not None else None

        unknown_keys = sorted(key for key in raw if key not in ALLOWED_ENVELOPE_FIELDS)
        unknown_field_count = len(unknown_keys)
        if unknown_field_count > 0:
            unknown_field_lines.append(
                {
                    "line_number": line_number,
                    "unknown_field_count": unknown_field_count,
                }
            )

        for field_name in REQUIRED_ENVELOPE_FIELDS:
            if field_name not in raw or raw[field_name] is None:
                line_errors.append(f"ENVELOPE_MISSING_FIELD:{field_name}")

        for str_field in (
            "event_id",
            "system_id",
            "system_version",
            "run_id",
            "event_type",
            "producer_id",
        ):
            if str_field in raw and raw[str_field] is not None and not is_non_empty_str(raw[str_field]):
                line_errors.append(f"ENVELOPE_INVALID_FIELD:{str_field}")

        schema_version = raw.get("schema_version")
        if schema_version is not None and (
            not isinstance(schema_version, str) or not SCHEMA_VERSION_RE.match(schema_version)
        ):
            line_errors.append("ENVELOPE_INVALID_SCHEMA_VERSION")

        if "timestamp" in raw and raw["timestamp"] is not None and ts_error is not None:
            line_errors.append(ts_error)

        evidence_basis = raw.get("evidence_basis")
        if evidence_basis is not None and (
            not isinstance(evidence_basis, str) or evidence_basis not in EVIDENCE_BASIS_VALUES
        ):
            line_errors.append("ENVELOPE_INVALID_EVIDENCE_BASIS")

        payload = raw.get("payload")
        if "payload" in raw and raw["payload"] is not None and not isinstance(payload, dict):
            line_errors.append("ENVELOPE_INVALID_PAYLOAD_TYPE")

        seq = raw.get("sequence_number")
        if seq is not None and not is_non_negative_int(seq):
            line_errors.append("ENVELOPE_INVALID_SEQUENCE_NUMBER")

        for opt_str in (
            "parent_event_id",
            "correlation_id",
            "causation_id",
            "step_id",
            "trace_id",
            "session_id",
        ):
            opt_val = raw.get(opt_str)
            if opt_val is not None and not is_non_empty_str(opt_val):
                line_errors.append(f"ENVELOPE_INVALID_FIELD:{opt_str}")

        event_type_val = raw.get("event_type")
        event_type_class = "INVALID"
        if is_non_empty_str(event_type_val):
            event_type_class = _classify_event_type(event_type_val.strip(), profile)
            if event_type_class == "UNNAMESPACED":
                line_errors.append("ENVELOPE_UNNAMESPACED_EVENT_TYPE")
                gaps.add("EVENT_UNREGISTERED", "EVENT_UNREGISTERED:unnamespaced", "envelope", ts_utc)
                issue_counts["EVENT_UNREGISTERED"] += 1

        if line_errors or unknown_field_count > 0:
            refused_line_count += 1
            if unknown_field_count > 0:
                gaps.add(
                    "EVENT_REFUSED",
                    "ENVELOPE_UNKNOWN_FIELD",
                    "envelope",
                    ts_utc,
                    count=unknown_field_count,
                )
                issue_counts["ENVELOPE_UNKNOWN_FIELD"] += unknown_field_count
            for code in sorted(set(line_errors)):
                gaps.add("EVENT_REFUSED", code, "envelope", ts_utc)
                issue_counts[code] += 1
            continue

        assert parsed_ts is not None
        assert ts_utc is not None
        assert isinstance(payload, dict)

        event_type_clean = raw["event_type"].strip()
        if event_type_class == "UNREGISTERED":
            unregistered_types.add(event_type_clean)
            gaps.add(
                "EVENT_UNREGISTERED",
                f"EVENT_UNREGISTERED:{event_type_clean}",
                "envelope",
                ts_utc,
            )

        normalized = {
            "event_id": raw["event_id"].strip(),
            "schema_version": raw["schema_version"],
            "system_id": raw["system_id"].strip(),
            "system_version": raw["system_version"].strip(),
            "run_id": raw["run_id"].strip(),
            "event_type": event_type_clean,
            "timestamp": ts_utc,
            "producer_id": raw["producer_id"].strip(),
            "evidence_basis": raw["evidence_basis"],
            "payload": payload,
            "sequence_number": seq,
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
        }
        try:
            digest = canonical_json(normalized)
            payload_bytes = len(canonical_json(payload).encode("utf-8"))
        except RecursionError:
            gaps.add("EVENT_REFUSED", "INVALID_JSON", "envelope", ts_utc)
            issue_counts["INVALID_JSON"] += 1
            refused_line_count += 1
            continue

        valid_events.append(
            ParsedEvent(
                event_id=normalized["event_id"],
                schema_version=normalized["schema_version"],
                system_id=normalized["system_id"],
                system_version=normalized["system_version"],
                run_id=normalized["run_id"],
                event_type=normalized["event_type"],
                event_type_class=event_type_class,
                timestamp=parsed_ts,
                timestamp_utc=ts_utc,
                producer_id=normalized["producer_id"],
                evidence_basis=normalized["evidence_basis"],
                payload=payload,
                sequence_number=normalized["sequence_number"],
                parent_event_id=normalized["parent_event_id"],
                correlation_id=normalized["correlation_id"],
                causation_id=normalized["causation_id"],
                step_id=normalized["step_id"],
                trace_id=normalized["trace_id"],
                session_id=normalized["session_id"],
                canonical_digest=digest,
                payload_bytes=payload_bytes,
            )
        )

    summary = {
        "total_lines": total_lines,
        "valid_envelope_count": len(valid_events),
        "refused_line_count": refused_line_count,
        "issue_counts": {key: issue_counts[key] for key in sorted(issue_counts)},
        "unregistered_event_types": sorted(unregistered_types),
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
    if is_strict_int(max_events) and max_events >= 0 and len(run_events) > max_events:
        issues.add("MAX_EVENTS_EXCEEDED")
        incomplete = True
        gaps.add("RUN_INCOMPLETE", "MAX_EVENTS_EXCEEDED", "lifecycle")

    unexplained_failure = False
    if len(end_events) == 1 and end_events[0].event_type == "run_failed" and stop_reason != "AGENT_REFUSED":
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

    return (
        {
            "run_started_count": len(start_events),
            "run_completed_count": len(completed_events),
            "run_failed_count": len(failed_events),
            "end_event_type": end_event_type,
            "stop_reason": stop_reason,
            "unexplained_failure": unexplained_failure,
            "issues": sorted(issues),
        },
        contradictory,
        incomplete,
    )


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

    for ev in run_events:
        payload = ev.payload
        if (
            is_strict_int(max_payload_bytes)
            and max_payload_bytes >= 0
            and ev.payload_bytes > max_payload_bytes
        ):
            payload_limit_exceeded = True
            gaps.add("RUN_INCOMPLETE", "MAX_PAYLOAD_BYTES_EXCEEDED", "payload", ev.timestamp_utc)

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
            if not is_non_empty_str(payload.get("plan_id")):
                code = "FIELD_MISSING:plan_created.plan_id"
                missing_section5.add(code)
                gaps.add("FIELD_MISSING", code, "payload", ev.timestamp_utc)
            if not isinstance(payload.get("steps"), list):
                code = "FIELD_MISSING:plan_created.steps"
                missing_section5.add(code)
                gaps.add("FIELD_MISSING", code, "payload", ev.timestamp_utc)

        elif ev.event_type == "plan_changed":
            if not is_non_empty_str(payload.get("plan_id")):
                code = "FIELD_MISSING:plan_changed.plan_id"
                missing_section5.add(code)
                gaps.add("FIELD_MISSING", code, "payload", ev.timestamp_utc)
            has_diff = any(
                isinstance(payload.get(key), list)
                for key in (
                    "steps_added",
                    "steps_removed",
                    "steps_reordered",
                    "added",
                    "removed",
                    "reordered",
                )
            )
            if not has_diff:
                code = "FIELD_MISSING:plan_changed.step_changes"
                missing_section5.add(code)
                gaps.add("FIELD_MISSING", code, "payload", ev.timestamp_utc)
            if not is_known_str(payload.get("reason")):
                code = "FIELD_MISSING:plan_changed.reason"
                missing_section5.add(code)
                gaps.add("FIELD_MISSING", code, "payload", ev.timestamp_utc)

        elif ev.event_type == "memory_read":
            mem_key = payload.get("memory_key") if "memory_key" in payload else payload.get("key")
            if not is_non_empty_str(mem_key):
                code = "FIELD_MISSING:memory_read.key"
                missing_section5.add(code)
                gaps.add("FIELD_MISSING", code, "payload", ev.timestamp_utc)
            has_age = any(
                is_non_negative_number(payload.get(key))
                for key in ("age_seconds", "age", "entry_age")
            )
            if not has_age:
                code = "FIELD_MISSING:memory_read.age"
                missing_section5.add(code)
                gaps.add("FIELD_MISSING", code, "payload", ev.timestamp_utc)
            if not is_known_str(payload.get("source")):
                code = "FIELD_MISSING:memory_read.source"
                missing_section5.add(code)
                gaps.add("FIELD_MISSING", code, "payload", ev.timestamp_utc)
            if not isinstance(payload.get("found"), bool):
                code = "FIELD_MISSING:memory_read.found"
                missing_section5.add(code)
                gaps.add("FIELD_MISSING", code, "payload", ev.timestamp_utc)

        elif ev.event_type == "memory_written":
            mem_key = payload.get("memory_key") if "memory_key" in payload else payload.get("key")
            if not is_non_empty_str(mem_key):
                code = "FIELD_MISSING:memory_written.key"
                missing_section5.add(code)
                gaps.add("FIELD_MISSING", code, "payload", ev.timestamp_utc)
            if not is_known_str(payload.get("source")):
                code = "FIELD_MISSING:memory_written.source"
                missing_section5.add(code)
                gaps.add("FIELD_MISSING", code, "payload", ev.timestamp_utc)
            if not isinstance(payload.get("replaced"), bool):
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


def check_runs(
    events: list[ParsedEvent],
    profile: AgentProfile,
    gaps: GapAccumulator,
) -> list[dict[str, Any]]:
    by_run: dict[str, list[ParsedEvent]] = defaultdict(list)
    for event in events:
        by_run[event.run_id].append(event)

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

        flags = {
            "CONTRADICTORY": seq_contra or life_contra,
            "INCOMPLETE": seq_incomplete or life_incomplete or payload_incomplete,
            "UNKNOWN": seq_unknown,
            "COMPLETE": True,
        }
        completeness_status = next(
            status for status in COMPLETENESS_PRECEDENCE if flags[status]
        )
        release_info = RELEASE_LIMITS[completeness_status]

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
                    "counts_as_passed": release_info["counts_as_passed"],
                },
                "payload": payload_info,
                "visibility": {
                    "observed": observed_vis,
                    "reasons": vis_reasons,
                },
                "derived_measures": derived,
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
