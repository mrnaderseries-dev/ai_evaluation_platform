from __future__ import annotations

import json
from typing import Any

from .checks import (
    _platform_validation_summary,
    _refused_event_counts,
    _validate_lines,
    check_envelopes,
    check_identity,
    check_runs,
    check_signals,
    check_tools,
    check_visibility,
)
from .models import AgentProfile, GapAccumulator

VERDICT_EXIT_CODES: dict[str, int] = {
    "READY": 0,
    "USABLE_WITH_GAPS": 1,
    "NOT_USABLE": 2,
}


def _compute_verdict(
    runs: list[dict[str, Any]],
    envelope_summary: dict[str, Any],
    identity_summary: dict[str, Any],
    visibility: dict[str, Any],
    tools: dict[str, Any],
    signals: list[dict[str, Any]],
    gaps_export: dict[str, Any],
    platform_validation: dict[str, Any],
) -> tuple[str, list[str]]:
    counts = gaps_export["counts_by_kind"]
    not_usable_reasons: list[str] = []
    gap_reasons: list[str] = []

    if not runs:
        not_usable_reasons.append("no valid runs or events found")

    if visibility["effective"] in {"NONE", "V0"}:
        not_usable_reasons.append(f"effective visibility is {visibility['effective']} (below V1)")
    elif visibility["effective"] == "V1":
        gap_reasons.append("effective visibility is V1 (below required V2)")

    if counts["RUN_CONTRADICTORY"] > 0:
        not_usable_reasons.append(
            f"contradictory runs detected ({counts['RUN_CONTRADICTORY']} gap occurrences)"
        )
    if identity_summary["duplicate_conflict_count"] > 0:
        not_usable_reasons.append(
            f"conflicting duplicate event_ids detected ({identity_summary['duplicate_conflict_count']})"
        )
    if counts["EVENT_REFUSED"] > 0:
        refused_codes = sorted(
            {
                entry["code"]
                for entry in gaps_export["entries"]
                if entry["kind"] == "EVENT_REFUSED"
            }
        )
        suffix = f": {', '.join(refused_codes)}" if refused_codes else ""
        not_usable_reasons.append(
            f"invalid envelopes or lines refused ({counts['EVENT_REFUSED']}){suffix}"
        )
    if counts["EVALUATION_REFUSED"] > 0:
        not_usable_reasons.append(
            f"evaluation refused gaps recorded ({counts['EVALUATION_REFUSED']})"
        )

    if any(not run["payload"]["answering_model_named"] for run in runs):
        gap_reasons.append("answering model is not named in all runs")

    if counts["RUN_INCOMPLETE"] > 0:
        gap_reasons.append(f"incomplete runs detected ({counts['RUN_INCOMPLETE']} gap occurrences)")

    if any(run["completeness"]["status"] == "UNKNOWN" for run in runs):
        gap_reasons.append("one or more runs have UNKNOWN completeness (release capped at REVIEW)")

    if any(run["payload"]["missing_section5_fields"] for run in runs):
        gap_reasons.append("required section 5 payload fields are missing")

    if any(run["payload"]["missing_section41_fields"] for run in runs):
        gap_reasons.append("run_started section 4.1 input fields are missing")

    if any(
        "MISSING_STOP_REASON" in run["lifecycle"]["issues"]
        for run in runs
    ):
        gap_reasons.append("one or more runs are missing stop_reason")

    if visibility["mismatch"]:
        gap_reasons.append(
            f"visibility mismatch: declared {visibility['declared']}, observed {visibility['observed']}, using {visibility['effective']}"
        )

    if tools["undeclared_tools"]:
        gap_reasons.append(
            f"undeclared tools used (treated as WRITE): {', '.join(tools['undeclared_tools'])}"
        )

    if tools["tools_defaulted_to_write"]:
        gap_reasons.append(
            f"declared tools missing effect (treated as WRITE): {', '.join(tools['tools_defaulted_to_write'])}"
        )

    if counts["UNEXPLAINED_FAILURE"] > 0:
        gap_reasons.append(
            f"unexplained failures recorded ({counts['UNEXPLAINED_FAILURE']})"
        )

    not_obs_signals = sorted(
        item["signal"] for item in signals if item["status"] == "NOT_OBSERVABLE"
    )
    if not_obs_signals:
        gap_reasons.append(
            f"signals not observable at effective visibility: {', '.join(not_obs_signals)}"
        )

    if any(run["derived_measures"]["totals_mismatches"] for run in runs):
        gap_reasons.append("reported totals differ from derived event totals")

    if envelope_summary["refused_line_count"] > 0 and not not_usable_reasons:
        not_usable_reasons.append("refused lines present")
    if platform_validation["blocking_refused_line_count"] > 0:
        platform_codes = sorted(
            {item["code"] for item in platform_validation["refused_lines"]}
        )
        not_usable_reasons.append(
            "platform validator refused lines "
            f"({platform_validation['blocking_refused_line_count']}): "
            + ", ".join(platform_codes)
        )

    if not_usable_reasons:
        return "NOT_USABLE", sorted(set(not_usable_reasons + gap_reasons))
    if gap_reasons:
        return "USABLE_WITH_GAPS", sorted(set(gap_reasons))
    return "READY", []


def evaluate_conformance(lines: list[str], profile: AgentProfile) -> dict[str, Any]:
    gaps = GapAccumulator(
        agent_version=profile.agent_version,
        profile_version=profile.profile_version,
        adapter_version=profile.adapter_version,
    )
    validated = _validate_lines(lines)
    platform_validation = _platform_validation_summary(validated)
    valid_envelope_events, envelope_summary = check_envelopes(
        lines, profile, gaps, validated
    )
    deduped_events, identity_summary = check_identity(valid_envelope_events, gaps)
    runs = check_runs(
        deduped_events,
        profile,
        gaps,
        platform_events=valid_envelope_events,
        refused_counts_by_run=_refused_event_counts(validated),
    )
    visibility = check_visibility(runs, profile)
    tools = check_tools(deduped_events, profile)
    signals = check_signals(deduped_events, profile, visibility["effective"], gaps)
    gaps_export = gaps.export()

    verdict, verdict_reasons = _compute_verdict(
        runs=runs,
        envelope_summary=envelope_summary,
        identity_summary=identity_summary,
        visibility=visibility,
        tools=tools,
        signals=signals,
        gaps_export=gaps_export,
        platform_validation=platform_validation,
    )

    error_count = (
        gaps_export["counts_by_kind"]["EVENT_REFUSED"]
        + gaps_export["counts_by_kind"]["RUN_CONTRADICTORY"]
        + gaps_export["counts_by_kind"]["EVALUATION_REFUSED"]
        + gaps_export["counts_by_kind"]["RUN_INCOMPLETE"]
        + sum(len(run["payload"]["missing_section5_fields"]) for run in runs)
        + len(tools["undeclared_tools"])
    )

    completeness_counts: dict[str, int] = {
        "COMPLETE": 0,
        "INCOMPLETE": 0,
        "CONTRADICTORY": 0,
        "UNKNOWN": 0,
    }
    for run in runs:
        completeness_counts[run["completeness"]["status"]] += 1

    return {
        "contract_version": "v1-draft-7",
        "agent": {
            "agent_id": profile.agent_id,
            "agent_version": profile.agent_version,
            "profile_version": profile.profile_version,
            "adapter_version": profile.adapter_version,
        },
        "verdict": verdict,
        "exit_code": VERDICT_EXIT_CODES[verdict],
        "verdict_reasons": verdict_reasons,
        "summary": {
            "run_count": len(runs),
            "valid_event_count": sum(
                1 for event in deduped_events if event.platform_accepted
            ),
            "refused_line_count": envelope_summary["refused_line_count"],
            "error_count": error_count,
            "completeness_counts": completeness_counts,
        },
        "platform_validation": platform_validation,
        "envelope": envelope_summary,
        "identity": identity_summary,
        "visibility": visibility,
        "tools": tools,
        "signals": signals,
        "runs": runs,
        "gaps": gaps_export,
    }


def render_json_report(report: dict[str, Any]) -> str:
    return json.dumps(report, indent=2, sort_keys=True, ensure_ascii=True) + "\n"


def render_markdown_report(report: dict[str, Any]) -> str:
    lines: list[str] = [
        "# Adapter Conformance Report",
        "",
        f"- Agent: `{report['agent']['agent_id']}` (version `{report['agent']['agent_version']}`)",
        f"- Profile version: `{report['agent']['profile_version']}`",
        f"- Adapter version: `{report['agent']['adapter_version']}`",
        f"- Contract: `{report['contract_version']}`",
        f"- Verdict: **{report['verdict']}** (exit code `{report['exit_code']}`)",
        "",
        "## Summary",
        "",
        f"- Runs: {report['summary']['run_count']}",
        f"- Valid unique events: {report['summary']['valid_event_count']}",
        f"- Refused lines: {report['summary']['refused_line_count']}",
        f"- Platform validator refused lines: {report['platform_validation']['refused_line_count']}",
        f"- Platform validator blocking refused lines: {report['platform_validation']['blocking_refused_line_count']}",
        f"- Exact duplicate event_ids: {report['identity']['duplicate_exact_count']}",
        f"- Conflicting duplicate event_ids: {report['identity']['duplicate_conflict_count']}",
        f"- Declared visibility: `{report['visibility']['declared']}`",
        f"- Observed visibility: `{report['visibility']['observed']}`",
        f"- Effective visibility: `{report['visibility']['effective']}`",
        f"- Visibility mismatch: `{report['visibility']['mismatch']}`",
        "",
        "## Verdict Reasons",
        "",
    ]

    if report["verdict_reasons"]:
        for reason in report["verdict_reasons"]:
            lines.append(f"- {reason}")
    else:
        lines.append("- None")

    if report["envelope"].get("unknown_field_lines"):
        lines.extend(["", "## Unknown Envelope Fields", "", "| Line | Count |", "|---:|---:|"])
        for item in report["envelope"]["unknown_field_lines"]:
            lines.append(f"| {item['line_number']} | {item['unknown_field_count']} |")

    if report["platform_validation"]["refused_lines"]:
        lines.extend(
            [
                "",
                "## Platform Validator Refusals",
                "",
                "| Line | Code |",
                "|---:|---|",
            ]
        )
        for item in report["platform_validation"]["refused_lines"]:
            lines.append(f"| {item['line_number']} | `{item['code']}` |")

    lines.extend(["", "## Runs", ""])
    if report["runs"]:
        lines.append("| Run ID | Events | Completeness | Release Limit | Stop Reason | Model Named | Observed Visibility |")
        lines.append("|---|---:|---|---|---|---|---|")
        for run in report["runs"]:
            stop = run["lifecycle"]["stop_reason"] or "NONE"
            lines.append(
                f"| `{run['run_id']}` | {run['event_count']} | `{run['completeness']['status']}` | "
                f"`{run['completeness']['release_limit']}` | `{stop}` | "
                f"`{run['payload']['answering_model_named']}` | `{run['visibility']['observed']}` |"
            )
        claimed_runs = [
            run for run in report["runs"] if "claimed_stop_code" in run["lifecycle"]
        ]
        if claimed_runs:
            lines.extend(
                [
                    "",
                    "### Claimed Stop Codes",
                    "",
                    "| Run ID | Code | Supported By Events |",
                    "|---|---|---|",
                ]
            )
            for run in claimed_runs:
                supported = run["lifecycle"]["claimed_stop_supported"]
                support_text = (
                    "NOT APPLICABLE"
                    if supported is None
                    else ("YES" if supported else "NO")
                )
                lines.append(
                    f"| `{run['run_id']}` | `{run['lifecycle']['claimed_stop_code']}` | "
                    f"{support_text} |"
                )
    else:
        lines.append("No valid runs found.")

    lines.extend(
        [
            "",
            "## Signals (Section 10 Eligibility)",
            "",
            "| Signal | Needs | Effective | Status | Reason |",
            "|---|---|---|---|---|",
        ]
    )
    for item in report["signals"]:
        lines.append(
            f"| `{item['signal']}` | `{item['required_level']}` | `{item['effective_level']}` | "
            f"`{item['status']}` | {item['reason']} |"
        )

    lines.extend(["", "## Tools", ""])
    lines.append(f"- Declared: {', '.join(f'`{t}`' for t in report['tools']['declared_tools']) or 'none'}")
    lines.append(f"- Used: {', '.join(f'`{t}`' for t in report['tools']['used_tools']) or 'none'}")
    lines.append(
        f"- Undeclared (treated as WRITE): {', '.join(f'`{t}`' for t in report['tools']['undeclared_tools']) or 'none'}"
    )
    lines.append(
        f"- Missing effect (treated as WRITE): {', '.join(f'`{t}`' for t in report['tools']['tools_defaulted_to_write']) or 'none'}"
    )
    lines.append(
        f"- WRITE tools used (require stand-in): {', '.join(f'`{t}`' for t in report['tools']['write_tools_used']) or 'none'}"
    )

    lines.extend(
        [
            "",
            "## Coverage Gaps (Section 8)",
            "",
            "| Kind | Count |",
            "|---|---:|",
        ]
    )
    for kind, count in sorted(report["gaps"]["counts_by_kind"].items()):
        lines.append(f"| `{kind}` | {count} |")

    if report["gaps"]["entries"]:
        lines.extend(
            [
                "",
                "| Kind | Code | Stage | Count |",
                "|---|---|---|---:|",
            ]
        )
        for entry in report["gaps"]["entries"]:
            lines.append(
                f"| `{entry['kind']}` | `{entry['code']}` | `{entry['stage']}` | {entry['count']} |"
            )

    lines.append("")
    return "\n".join(lines)
