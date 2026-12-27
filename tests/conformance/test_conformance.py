from __future__ import annotations

import json
import random
import subprocess
import sys
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures"
PYTHON = sys.executable


def _run_cli(
    events_path: Path,
    profile_path: Path,
    out_dir: Path,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            PYTHON,
            "-m",
            "tools.conformance",
            "--events",
            str(events_path),
            "--profile",
            str(profile_path),
            "--out",
            str(out_dir),
        ],
        capture_output=True,
        text=True,
    )


def _load_report(out_dir: Path) -> tuple[dict, str]:
    report_json = json.loads((out_dir / "report.json").read_text(encoding="utf-8"))
    report_md = (out_dir / "report.md").read_text(encoding="utf-8")
    return report_json, report_md


def test_clean_v3_run_is_ready_and_leaks_no_content(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    proc = _run_cli(FIXTURES / "v3_clean.jsonl", FIXTURES / "v3_profile.json", out_dir)
    assert proc.returncode == 0, proc.stderr
    report, md = _load_report(out_dir)

    assert report["verdict"] == "READY"
    assert report["verdict_reasons"] == []
    assert report["summary"]["run_count"] == 1
    assert report["summary"]["valid_event_count"] == 10
    assert report["summary"]["error_count"] == 0

    run = report["runs"][0]
    assert run["run_id"] == "run-v3"
    assert run["completeness"]["status"] == "COMPLETE"
    assert run["completeness"]["release_limit"] == "ANY"
    assert run["completeness"]["counts_as_passed"] is True
    assert run["lifecycle"]["stop_reason"] == "COMPLETED"
    assert run["payload"]["answering_model_named"] is True

    assert report["visibility"]["declared"] == "V3"
    assert report["visibility"]["observed"] == "V3"
    assert report["visibility"]["effective"] == "V3"
    assert report["visibility"]["mismatch"] is False

    signals = {item["signal"]: item["status"] for item in report["signals"]}
    assert signals == {
        "loop": "CAN_RUN",
        "continued_after_bad_result": "CAN_RUN",
        "premature_answer": "CAN_RUN",
        "used_weak_source": "CAN_RUN",
        "redundant_tools": "CAN_RUN",
        "hesitation": "CAN_RUN",
    }

    assert report["tools"]["undeclared_tools"] == []
    assert report["tools"]["tools_defaulted_to_write"] == []

    for kind in (
        "EVENT_REFUSED",
        "EVENT_UNREGISTERED",
        "FIELD_MISSING",
        "NOT_OBSERVABLE",
        "RUN_INCOMPLETE",
        "EVALUATION_REFUSED",
        "RUN_CONTRADICTORY",
        "UNEXPLAINED_FAILURE",
    ):
        assert report["gaps"]["counts_by_kind"][kind] == 0

    combined = json.dumps(report) + "\n" + md
    for secret in (
        "SECRET_PROMPT_DO_NOT_LEAK",
        "SECRET_ARGUMENT_DO_NOT_LEAK",
        "SECRET_RESULT_DO_NOT_LEAK",
        "SECRET_OUTPUT_DO_NOT_LEAK",
        "SECRET_ANSWER_DO_NOT_LEAK",
    ):
        assert secret not in combined


def test_v0_run_is_not_usable_and_marks_signals_not_observable(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    proc = _run_cli(FIXTURES / "v0_answer_only.jsonl", FIXTURES / "v0_profile.json", out_dir)
    assert proc.returncode == 2
    report, _ = _load_report(out_dir)

    assert report["verdict"] == "NOT_USABLE"
    assert report["visibility"]["declared"] == "V0"
    assert report["visibility"]["observed"] == "V0"
    assert report["visibility"]["effective"] == "V0"
    assert report["runs"][0]["payload"]["answering_model_named"] is False

    signals = {item["signal"]: item["status"] for item in report["signals"]}
    assert signals["hesitation"] == "NOT_OBSERVABLE"
    assert signals["loop"] == "NOT_APPLICABLE" or signals["loop"] == "NOT_OBSERVABLE"
    assert report["gaps"]["counts_by_kind"]["NOT_OBSERVABLE"] >= 1


def test_bad_envelope_lines_do_not_hide_other_errors_or_valid_lines(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    proc = _run_cli(FIXTURES / "defect_envelope.jsonl", FIXTURES / "v3_profile.json", out_dir)
    assert proc.returncode == 2
    report, md = _load_report(out_dir)

    assert report["verdict"] == "NOT_USABLE"
    assert report["summary"]["valid_event_count"] == 2
    assert report["gaps"]["counts_by_kind"]["EVENT_REFUSED"] == 4
    codes = {entry["code"] for entry in report["gaps"]["entries"]}
    assert "INVALID_JSON" in codes
    assert "INVALID_ENVELOPE" in codes
    assert "ENVELOPE_NAIVE_TIMESTAMP" not in codes
    assert "ENVELOPE_INVALID_EVIDENCE_BASIS" not in codes
    assert "ENVELOPE_MISSING_FIELD:producer_id" not in codes
    assert report["platform_validation"] == {
        "refused_line_count": 4,
        "blocking_refused_line_count": 4,
        "refused_lines": [
            {"line_number": 1, "code": "INVALID_JSON"},
            {"line_number": 2, "code": "INVALID_ENVELOPE"},
            {"line_number": 3, "code": "INVALID_ENVELOPE"},
            {"line_number": 4, "code": "INVALID_ENVELOPE"},
        ],
    }
    assert "SECRET_BAD_LINE" not in json.dumps(report)
    assert "SECRET_BAD_LINE" not in md
    assert "GUESSED" not in json.dumps(report)


def test_duplicate_event_id_equal_content_counts_once(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    proc = _run_cli(FIXTURES / "defect_duplicate_equal.jsonl", FIXTURES / "v3_profile.json", out_dir)
    assert proc.returncode == 0, proc.stderr
    report, _ = _load_report(out_dir)

    assert report["verdict"] == "READY"
    assert report["identity"]["duplicate_exact_count"] == 1
    assert report["identity"]["duplicate_conflict_count"] == 0
    assert report["summary"]["valid_event_count"] == 8


def test_duplicate_event_id_different_content_is_error(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    proc = _run_cli(FIXTURES / "defect_duplicate_conflict.jsonl", FIXTURES / "v3_profile.json", out_dir)
    assert proc.returncode == 2
    report, _ = _load_report(out_dir)

    assert report["verdict"] == "NOT_USABLE"
    assert report["identity"]["duplicate_conflict_count"] == 1
    assert "e2" in report["identity"]["conflicting_event_ids"]
    assert report["gaps"]["counts_by_kind"]["EVENT_REFUSED"] >= 1
    assert "DIFFERENT" not in json.dumps(report)


def test_sequence_gap_marks_run_incomplete_with_release_limit(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    proc = _run_cli(FIXTURES / "defect_sequence_gap.jsonl", FIXTURES / "v3_profile.json", out_dir)
    assert proc.returncode == 1
    report, _ = _load_report(out_dir)

    assert report["verdict"] == "USABLE_WITH_GAPS"
    run = report["runs"][0]
    assert run["completeness"]["status"] == "INCOMPLETE"
    assert run["completeness"]["release_limit"] == "NOT_ALLOWED"
    assert run["completeness"]["counts_as_passed"] is False
    assert 1 in run["sequence"]["gaps"]["agent:demo-agent"]
    assert report["gaps"]["counts_by_kind"]["RUN_INCOMPLETE"] >= 1


def test_sequence_collision_marks_contradictory_and_keeps_both_events(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    proc = _run_cli(FIXTURES / "defect_sequence_collision.jsonl", FIXTURES / "v3_profile.json", out_dir)
    assert proc.returncode == 2
    report, _ = _load_report(out_dir)

    assert report["verdict"] == "NOT_USABLE"
    run = report["runs"][0]
    assert run["completeness"]["status"] == "CONTRADICTORY"
    assert run["completeness"]["release_limit"] == "NOT_ALLOWED"
    assert run["completeness"]["counts_as_passed"] is False
    assert run["event_count"] == 6
    collisions = run["sequence"]["collisions"]["agent:demo-agent"]
    assert len(collisions) == 1
    assert collisions[0]["sequence_number"] == 0
    assert collisions[0]["event_ids"] == ["e2", "e3"]
    assert report["gaps"]["counts_by_kind"]["RUN_CONTRADICTORY"] >= 1


def test_two_producers_same_sequence_number_is_valid(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    proc = _run_cli(FIXTURES / "v3_clean.jsonl", FIXTURES / "v3_profile.json", out_dir)
    assert proc.returncode == 0
    report, _ = _load_report(out_dir)
    assert report["runs"][0]["sequence"]["collisions"] == {}


def test_lifecycle_missing_end_marks_incomplete(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    proc = _run_cli(FIXTURES / "defect_lifecycle_missing_end.jsonl", FIXTURES / "v3_profile.json", out_dir)
    assert proc.returncode == 1
    report, _ = _load_report(out_dir)

    assert report["verdict"] == "USABLE_WITH_GAPS"
    run = report["runs"][0]
    assert run["completeness"]["status"] == "INCOMPLETE"
    assert "MISSING_RUN_END" in run["lifecycle"]["issues"]
    assert report["gaps"]["counts_by_kind"]["RUN_INCOMPLETE"] >= 1


def test_lifecycle_tool_completed_without_call_is_contradictory(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    proc = _run_cli(
        FIXTURES / "defect_lifecycle_tool_without_call.jsonl",
        FIXTURES / "v3_profile.json",
        out_dir,
    )
    assert proc.returncode == 2
    report, _ = _load_report(out_dir)

    assert report["verdict"] == "NOT_USABLE"
    run = report["runs"][0]
    assert run["completeness"]["status"] == "CONTRADICTORY"
    assert "TOOL_COMPLETED_WITHOUT_CALL" in run["lifecycle"]["issues"]
    assert report["gaps"]["counts_by_kind"]["RUN_CONTRADICTORY"] >= 1


def test_lifecycle_agent_refused_on_run_failed_is_contradictory(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    proc = _run_cli(
        FIXTURES / "defect_lifecycle_invalid_stop_reason.jsonl",
        FIXTURES / "v3_profile.json",
        out_dir,
    )
    assert proc.returncode == 2
    report, _ = _load_report(out_dir)

    assert report["verdict"] == "NOT_USABLE"
    run = report["runs"][0]
    assert run["completeness"]["status"] == "CONTRADICTORY"
    assert "INVALID_STOP_REASON_FOR_END_TYPE" in run["lifecycle"]["issues"]


def test_lifecycle_duplicate_start_is_contradictory(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    proc = _run_cli(
        FIXTURES / "defect_lifecycle_duplicate_start.jsonl",
        FIXTURES / "v3_profile.json",
        out_dir,
    )
    assert proc.returncode == 2
    report, _ = _load_report(out_dir)

    assert report["verdict"] == "NOT_USABLE"
    run = report["runs"][0]
    assert run["completeness"]["status"] == "CONTRADICTORY"
    assert "DUPLICATE_RUN_STARTED" in run["lifecycle"]["issues"]


def test_completeness_unknown_caps_release_at_review(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    proc = _run_cli(
        FIXTURES / "defect_completeness_unknown.jsonl",
        FIXTURES / "v3_profile.json",
        out_dir,
    )
    assert proc.returncode == 1
    report, _ = _load_report(out_dir)

    assert report["verdict"] == "USABLE_WITH_GAPS"
    run = report["runs"][0]
    assert run["completeness"]["status"] == "UNKNOWN"
    assert run["completeness"]["release_limit"] == "REVIEW"
    assert run["completeness"]["analysis_mode"] == "NORMAL_WITH_LIMITATION"


def test_missing_required_payload_fields_are_reported(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    proc = _run_cli(
        FIXTURES / "defect_payload_missing_fields.jsonl",
        FIXTURES / "v3_profile.json",
        out_dir,
    )
    assert proc.returncode == 2
    report, _ = _load_report(out_dir)

    assert report["verdict"] == "NOT_USABLE"
    codes = {entry["code"] for entry in report["gaps"]["entries"]}
    assert "FIELD_MISSING:tool_completed.success" in codes
    assert "FIELD_MISSING:tool_completed.error_code" in codes
    assert "FIELD_MISSING:tool_completed.latency_ms" in codes
    assert "FIELD_MISSING:context_assembled.resource_count" in codes
    assert "FIELD_MISSING:context_assembled.token_count" in codes
    assert "FIELD_MISSING:model_output.model_id" in codes
    assert "FIELD_MISSING:model_output.model_version" in codes
    assert "FIELD_MISSING:model_output.provider" in codes
    assert "FIELD_MISSING:model_output.tokens" in codes
    assert report["runs"][0]["payload"]["answering_model_named"] is False
    assert report["platform_validation"] == {
        "refused_line_count": 3,
        "blocking_refused_line_count": 3,
        "refused_lines": [
            {"line_number": 3, "code": "SCHEMA_VALIDATION_ERROR"},
            {"line_number": 4, "code": "SCHEMA_VALIDATION_ERROR"},
            {"line_number": 5, "code": "SCHEMA_VALIDATION_ERROR"},
        ],
    }


def test_missing_answering_model_prevents_ready(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    proc = _run_cli(
        FIXTURES / "defect_missing_model_name.jsonl",
        FIXTURES / "v3_profile.json",
        out_dir,
    )
    assert proc.returncode == 1
    report, _ = _load_report(out_dir)

    assert report["verdict"] == "USABLE_WITH_GAPS"
    assert report["runs"][0]["payload"]["answering_model_named"] is False
    assert any("model" in reason.lower() for reason in report["verdict_reasons"])


def test_visibility_over_declared_uses_lower_level_and_reports_mismatch(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    proc = _run_cli(
        FIXTURES / "defect_visibility_over_declared.jsonl",
        FIXTURES / "v3_profile.json",
        out_dir,
    )
    assert proc.returncode == 1
    report, _ = _load_report(out_dir)

    assert report["verdict"] == "USABLE_WITH_GAPS"
    assert report["visibility"]["declared"] == "V3"
    assert report["visibility"]["observed"] == "V2"
    assert report["visibility"]["effective"] == "V2"
    assert report["visibility"]["mismatch"] is True
    assert report["visibility"]["mismatch_direction"] == "OVER_DECLARED"
    signals = {item["signal"]: item["status"] for item in report["signals"]}
    assert signals["redundant_tools"] == "NOT_OBSERVABLE"


def test_undeclared_tool_reported_and_treated_as_write(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    proc = _run_cli(
        FIXTURES / "defect_undeclared_tool.jsonl",
        FIXTURES / "v3_profile.json",
        out_dir,
    )
    assert proc.returncode == 1
    report, _ = _load_report(out_dir)

    assert report["verdict"] == "USABLE_WITH_GAPS"
    assert "delete_everything" in report["tools"]["undeclared_tools"]
    assert "delete_everything" in report["tools"]["write_tools_used"]
    assert report["tools"]["effective_effects"]["delete_everything"] == "WRITE"


def test_declared_tool_without_effect_treated_as_write(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    proc = _run_cli(
        FIXTURES / "v3_clean.jsonl",
        FIXTURES / "defect_tool_no_effect_profile.json",
        out_dir,
    )
    assert proc.returncode == 1
    report, _ = _load_report(out_dir)

    assert report["verdict"] == "USABLE_WITH_GAPS"
    assert "search_docs" in report["tools"]["tools_defaulted_to_write"]
    assert report["tools"]["effective_effects"]["search_docs"] == "WRITE"
    assert "search_docs" in report["tools"]["write_tools_used"]


def test_unknown_namespaced_event_type_does_not_fail_run(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    proc = _run_cli(
        FIXTURES / "defect_unknown_event_type.jsonl",
        FIXTURES / "v3_profile.json",
        out_dir,
    )
    assert proc.returncode == 0, proc.stderr
    report, _ = _load_report(out_dir)

    assert report["verdict"] == "READY"
    assert report["gaps"]["counts_by_kind"]["EVENT_UNREGISTERED"] == 1
    assert report["runs"][0]["completeness"]["status"] == "COMPLETE"
    assert report["envelope"]["unregistered_registrations"] == {
        "demo-agent.mystery_event": "UNREGISTERED"
    }
    assert report["platform_validation"] == {
        "refused_line_count": 0,
        "blocking_refused_line_count": 0,
        "refused_lines": [],
    }


def test_unnamespaced_custom_event_type_is_flagged(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    proc = _run_cli(
        FIXTURES / "defect_unnamespaced_event_type.jsonl",
        FIXTURES / "v3_profile.json",
        out_dir,
    )
    assert proc.returncode == 2
    report, _ = _load_report(out_dir)

    assert report["verdict"] == "NOT_USABLE"
    codes = {entry["code"] for entry in report["gaps"]["entries"]}
    assert "INVALID_ENVELOPE" in codes
    assert "ENVELOPE_UNNAMESPACED_EVENT_TYPE" not in codes
    assert report["gaps"]["counts_by_kind"]["EVENT_UNREGISTERED"] == 1
    assert report["platform_validation"] == {
        "refused_line_count": 1,
        "blocking_refused_line_count": 1,
        "refused_lines": [
            {"line_number": 2, "code": "INVALID_ENVELOPE"}
        ],
    }


def test_unexplained_failure_gap_recorded(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    proc = _run_cli(
        FIXTURES / "defect_unexplained_failure.jsonl",
        FIXTURES / "v3_profile.json",
        out_dir,
    )
    assert proc.returncode == 1
    report, _ = _load_report(out_dir)

    assert report["verdict"] == "USABLE_WITH_GAPS"
    assert report["gaps"]["counts_by_kind"]["UNEXPLAINED_FAILURE"] == 1


def test_empty_file_is_not_ready(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    proc = _run_cli(
        FIXTURES / "defect_empty.jsonl",
        FIXTURES / "v3_profile.json",
        out_dir,
    )
    assert proc.returncode == 2
    report, _ = _load_report(out_dir)

    assert report["verdict"] == "NOT_USABLE"
    assert report["summary"]["run_count"] == 0
    assert report["verdict_reasons"]


def test_shuffled_lines_produce_identical_reports(tmp_path: Path) -> None:
    lines = [
        line
        for line in (FIXTURES / "v3_clean.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    shuffled_path = tmp_path / "shuffled.jsonl"
    rng = random.Random(42)
    shuffled = list(lines)
    rng.shuffle(shuffled)
    shuffled_path.write_text("\n".join(shuffled) + "\n", encoding="utf-8")

    out_orig = tmp_path / "orig"
    out_shuf = tmp_path / "shuf"
    assert _run_cli(FIXTURES / "v3_clean.jsonl", FIXTURES / "v3_profile.json", out_orig).returncode == 0
    assert _run_cli(shuffled_path, FIXTURES / "v3_profile.json", out_shuf).returncode == 0

    assert (out_orig / "report.json").read_text(encoding="utf-8") == (
        out_shuf / "report.json"
    ).read_text(encoding="utf-8")
    assert (out_orig / "report.md").read_text(encoding="utf-8") == (
        out_shuf / "report.md"
    ).read_text(encoding="utf-8")


def test_unreadable_inputs_return_exit_3_and_no_verdict(tmp_path: Path) -> None:
    out_missing_events = tmp_path / "out1"
    proc1 = _run_cli(
        tmp_path / "does_not_exist.jsonl",
        FIXTURES / "v3_profile.json",
        out_missing_events,
    )
    assert proc1.returncode == 3
    assert not (out_missing_events / "report.json").exists()

    bad_profile = tmp_path / "bad_profile.json"
    bad_profile.write_text("{broken json", encoding="utf-8")
    out_bad_profile = tmp_path / "out2"
    proc2 = _run_cli(
        FIXTURES / "v3_clean.jsonl",
        bad_profile,
        out_bad_profile,
    )
    assert proc2.returncode == 3
    assert not (out_bad_profile / "report.json").exists()

    list_profile = tmp_path / "list_profile.json"
    list_profile.write_text("[]", encoding="utf-8")
    out_list_profile = tmp_path / "out3"
    proc3 = _run_cli(
        FIXTURES / "v3_clean.jsonl",
        list_profile,
        out_list_profile,
    )
    assert proc3.returncode == 3
    assert not (out_list_profile / "report.json").exists()


def test_deeply_nested_json_reported_as_invalid_line_without_crash(tmp_path: Path) -> None:
    deep_line = ("[" * 100000) + ("]" * 100000)
    clean_text = (FIXTURES / "v3_clean.jsonl").read_text(encoding="utf-8")
    events_path = tmp_path / "deep.jsonl"
    events_path.write_text(clean_text + deep_line + "\n", encoding="utf-8")
    out_dir = tmp_path / "out"

    proc = _run_cli(events_path, FIXTURES / "v3_profile.json", out_dir)
    assert proc.returncode == 2
    report, _ = _load_report(out_dir)

    assert report["verdict"] == "NOT_USABLE"
    assert report["summary"]["valid_event_count"] == 10
    assert report["gaps"]["counts_by_kind"]["EVENT_REFUSED"] == 1
    codes = {entry["code"]: entry["count"] for entry in report["gaps"]["entries"]}
    assert codes == {"INVALID_JSON": 1}


def test_internal_crash_returns_distinct_exit_code(tmp_path: Path, monkeypatch) -> None:
    from tools.conformance import cli

    def _boom(lines, profile):
        raise RuntimeError("synthetic internal crash")

    monkeypatch.setattr(cli, "evaluate_conformance", _boom)
    out_dir = tmp_path / "out"

    rc = cli.main(
        [
            "--events",
            str(FIXTURES / "v3_clean.jsonl"),
            "--profile",
            str(FIXTURES / "v3_profile.json"),
            "--out",
            str(out_dir),
        ]
    )
    assert rc not in {0, 1, 2, 3}
    assert rc == 4
    assert not (out_dir / "report.json").exists()


def test_utf8_bom_gives_same_verdict_as_without_bom(tmp_path: Path) -> None:
    bom = b"\xef\xbb\xbf"
    bom_events = tmp_path / "events_bom.jsonl"
    bom_profile = tmp_path / "profile_bom.json"
    bom_events.write_bytes(bom + (FIXTURES / "v3_clean.jsonl").read_bytes())
    bom_profile.write_bytes(bom + (FIXTURES / "v3_profile.json").read_bytes())

    out_plain = tmp_path / "plain"
    out_bom = tmp_path / "bom"
    proc_plain = _run_cli(FIXTURES / "v3_clean.jsonl", FIXTURES / "v3_profile.json", out_plain)
    proc_bom = _run_cli(bom_events, bom_profile, out_bom)

    assert proc_plain.returncode == 0
    assert proc_bom.returncode == 0
    assert (out_bom / "report.json").read_text(encoding="utf-8") == (
        out_plain / "report.json"
    ).read_text(encoding="utf-8")
    assert (out_bom / "report.md").read_text(encoding="utf-8") == (
        out_plain / "report.md"
    ).read_text(encoding="utf-8")


def test_unknown_envelope_field_reports_line_and_count_without_name(tmp_path: Path) -> None:
    secret_key = "SECRET_UNKNOWN_KEY_XYZ"
    clean_text = (FIXTURES / "v3_clean.jsonl").read_text(encoding="utf-8")
    extra_event = json.dumps(
        {
            "event_id": "e-extra-unk",
            "schema_version": "1.1",
            "system_id": "demo-agent",
            "system_version": "1.0.0",
            "run_id": "run-v3",
            "event_type": "demo-agent.cache_hit",
            "timestamp": "2026-12-25T10:00:08Z",
            "sequence_number": 0,
            "producer_id": "agent:extra",
            "evidence_basis": "OBSERVED",
            "payload": {},
            secret_key: "val",
        }
    )
    events_path = tmp_path / "unknown_field.jsonl"
    events_path.write_text(clean_text + extra_event + "\n", encoding="utf-8")
    out_dir = tmp_path / "out"

    proc = _run_cli(events_path, FIXTURES / "v3_profile.json", out_dir)
    assert proc.returncode == 2
    report, md = _load_report(out_dir)

    assert report["verdict"] == "NOT_USABLE"
    assert secret_key not in json.dumps(report)
    assert secret_key not in md
    codes = {entry["code"]: entry["count"] for entry in report["gaps"]["entries"]}
    assert codes == {"INVALID_ENVELOPE": 1}
    assert report["envelope"]["unknown_field_lines"] == [
        {"line_number": 11, "unknown_field_count": 1}
    ]


def test_unicode_line_separators_inside_json_strings_stay_ready(tmp_path: Path) -> None:
    clean_text = (FIXTURES / "v3_clean.jsonl").read_text(encoding="utf-8")
    for label, ch in (
        ("u2028", "\u2028"),
        ("u2029", "\u2029"),
        ("u0085", "\u0085"),
    ):
        modified = clean_text.replace("SECRET_ANSWER_DO_NOT_LEAK", f"before{ch}after")
        events_path = tmp_path / f"sep_{label}.jsonl"
        events_path.write_bytes(modified.encode("utf-8"))
        out_dir = tmp_path / f"out_{label}"
        proc = _run_cli(events_path, FIXTURES / "v3_profile.json", out_dir)
        assert proc.returncode == 0, f"{label} failed with rc={proc.returncode}"
        report, _ = _load_report(out_dir)
        assert report["verdict"] == "READY"
        assert report["summary"]["valid_event_count"] == 10
        assert report["gaps"]["counts_by_kind"]["EVENT_REFUSED"] == 0


def test_crlf_line_endings_stay_ready(tmp_path: Path) -> None:
    clean_lines = (FIXTURES / "v3_clean.jsonl").read_text(encoding="utf-8").split("\n")
    crlf_bytes = "\r\n".join(line.rstrip("\r") for line in clean_lines).encode("utf-8")
    events_path = tmp_path / "crlf.jsonl"
    events_path.write_bytes(crlf_bytes)
    out_dir = tmp_path / "out_crlf"
    proc = _run_cli(events_path, FIXTURES / "v3_profile.json", out_dir)
    assert proc.returncode == 0
    report, _ = _load_report(out_dir)
    assert report["verdict"] == "READY"
    assert report["summary"]["valid_event_count"] == 10
    assert report["gaps"]["counts_by_kind"]["EVENT_REFUSED"] == 0


def test_platform_refused_line_makes_verdict_not_usable_without_message_leak(
    tmp_path: Path,
) -> None:
    clean_lines = (FIXTURES / "v3_clean.jsonl").read_text(encoding="utf-8").splitlines()
    event = json.loads(clean_lines[0])
    event["payload"]["SECRET_PLATFORM_KEY"] = "SECRET_PLATFORM_VALUE"
    clean_lines[0] = json.dumps(event)
    events_path = tmp_path / "platform_refused.jsonl"
    events_path.write_text("\n".join(clean_lines) + "\n", encoding="utf-8")
    out_dir = tmp_path / "out"

    proc = _run_cli(events_path, FIXTURES / "v3_profile.json", out_dir)
    assert proc.returncode == 2
    report, md = _load_report(out_dir)

    assert report["verdict"] == "NOT_USABLE"
    assert report["platform_validation"] == {
        "refused_line_count": 1,
        "blocking_refused_line_count": 1,
        "refused_lines": [
            {"line_number": 1, "code": "SCHEMA_VALIDATION_ERROR"}
        ],
    }
    assert any("platform validator" in reason.lower() for reason in report["verdict_reasons"])
    combined = json.dumps(report) + "\n" + md
    for secret in (
        "SECRET_PLATFORM_KEY",
        "SECRET_PLATFORM_VALUE",
        "extra_forbidden",
        "Schema validation failed",
    ):
        assert secret not in combined


def test_custom_namespaced_type_with_second_fault_counts_as_refused(
    tmp_path: Path,
) -> None:
    lines = [
        line
        for line in (FIXTURES / "defect_unknown_event_type.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
        if line.strip()
    ]
    custom = json.loads(lines[3])
    custom["producer_id"] = "legacy"
    lines[3] = json.dumps(custom)
    events_path = tmp_path / "custom_second_fault.jsonl"
    events_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    out_dir = tmp_path / "out"

    proc = _run_cli(events_path, FIXTURES / "v3_profile.json", out_dir)
    assert proc.returncode == 2
    report, _ = _load_report(out_dir)

    assert report["verdict"] == "NOT_USABLE"
    assert report["platform_validation"] == {
        "refused_line_count": 1,
        "blocking_refused_line_count": 1,
        "refused_lines": [
            {"line_number": 4, "code": "INVALID_ENVELOPE"}
        ],
    }
    assert any("platform validator" in reason.lower() for reason in report["verdict_reasons"])

