from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from ai_eval_platform.monitoring.behavior import RULE_IDS, ReportStatus

from .inputs import LABELLED_SET, Label

SIGNAL = ReportStatus.SIGNAL.value
NO_FINDING = ReportStatus.NO_FINDING.value
UNMEASURED = ("NO_DATA", "NOT_OBSERVABLE", "NOT_APPLICABLE", "FAILED")


@dataclass(frozen=True)
class Outcome:
    script_set: str
    case_id: str
    database: str
    statuses: Mapping[str, str] = field(default_factory=dict)
    signals: Mapping[str, Any] = field(default_factory=dict)
    not_measured: str | None = None


def _ids(outcomes: Sequence[Outcome]) -> list[str]:
    return sorted(outcome.case_id for outcome in outcomes)


def _with_status(outcomes: Sequence[Outcome], rule_id: str, status: str) -> list[Outcome]:
    return [outcome for outcome in outcomes if outcome.statuses[rule_id] == status]


def _statuses(outcomes: Sequence[Outcome], rule_id: str) -> dict[str, list[str]]:
    return {status: _ids(_with_status(outcomes, rule_id, status)) for status in (SIGNAL, NO_FINDING, *UNMEASURED)}


def _rule(rule_id: str, kinds: frozenset[str], good, target, other, unlabelled) -> dict[str, Any]:
    signalled = _with_status([*good, *target, *other], rule_id, SIGNAL)
    return {
        "expected_kinds": sorted(kinds),
        "runs": {"good": len(good), "bad_of_expected_kinds": len(target), "bad_of_other_kinds": len(other)},
        "found": _ids(_with_status(target, rule_id, SIGNAL)),
        "missed": _ids(_with_status(target, rule_id, NO_FINDING)),
        "false_alarms": _ids(_with_status(good, rule_id, SIGNAL)),
        "correct_silence": _ids(_with_status(good, rule_id, NO_FINDING)),
        "signals_for_another_reason": _ids(_with_status(other, rule_id, SIGNAL)),
        "not_measured": {
            status: {
                "good": _ids(_with_status(good, rule_id, status)),
                "bad_of_expected_kinds": _ids(_with_status(target, rule_id, status)),
                "bad_of_other_kinds": _ids(_with_status(other, rule_id, status)),
            }
            for status in UNMEASURED
        },
        "signals_by_database_verdict": {
            verdict: _ids([outcome for outcome in signalled if outcome.database == verdict])
            for verdict in ("ACCEPTED", "REJECTED")
        },
        "unlabelled_default_runs": _statuses(unlabelled, rule_id),
    }


def _kind(kind: str, runs: Sequence[Outcome], expected: Mapping[str, frozenset[str]]) -> dict[str, Any]:
    intended = [rule_id for rule_id in RULE_IDS if kind in expected[rule_id]]
    others = [rule_id for rule_id in RULE_IDS if rule_id not in intended]

    def signalled(rule_ids: Sequence[str]) -> list[str]:
        return _ids([run for run in runs if any(run.statuses[rule_id] == SIGNAL for rule_id in rule_ids)])

    nothing = [
        run
        for run in runs
        if run.database == "ACCEPTED" and not any(run.statuses[rule_id] == SIGNAL for rule_id in RULE_IDS)
    ]
    return {
        "runs": _ids(runs),
        "intended_rules": intended,
        "signal_from_intended_rule": signalled(intended),
        "signal_from_another_rule": signalled(others),
        "database_rejected": _ids([run for run in runs if run.database == "REJECTED"]),
        "found_by_nothing": _ids(nothing),
    }


def _differences(outcomes: Sequence[Outcome], check: Mapping[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {}

    for script_set in sorted({outcome.script_set for outcome in outcomes} & set(check)):
        selected = [outcome for outcome in outcomes if outcome.script_set == script_set]

        for rule_id, expected in sorted(check[script_set].items()):
            measured = _ids(_with_status(selected, rule_id, SIGNAL))
            result.setdefault(script_set, {})[rule_id] = {
                "expected": sorted(expected),
                "measured": measured,
                "expected_only": sorted(set(expected) - set(measured)),
                "measured_only": sorted(set(measured) - set(expected)),
            }

    return result


def build_report(
    outcomes: Sequence[Outcome],
    labels: Mapping[str, Label],
    expected: Mapping[str, frozenset[str]],
    independent_check: Mapping[str, Any],
    labelled_set_name: str = LABELLED_SET,
) -> dict[str, Any]:
    measured = [outcome for outcome in outcomes if outcome.not_measured is None]
    labelled_set = [outcome for outcome in measured if outcome.script_set == labelled_set_name]
    unlabelled = [outcome for outcome in measured if outcome.script_set != labelled_set_name]
    labelled = [outcome for outcome in labelled_set if outcome.case_id in labels]
    good = [outcome for outcome in labelled if labels[outcome.case_id].label == "good"]
    bad = [outcome for outcome in labelled if labels[outcome.case_id].label == "bad"]
    known = {outcome.case_id for outcome in outcomes if outcome.script_set == labelled_set_name}

    rules = {}

    for rule_id in RULE_IDS:
        target = [run for run in bad if labels[run.case_id].kind in expected[rule_id]]
        other = [run for run in bad if labels[run.case_id].kind not in expected[rule_id]]
        rules[rule_id] = _rule(rule_id, expected[rule_id], good, target, other, unlabelled)

    kinds = {
        kind: _kind(kind, [run for run in bad if labels[run.case_id].kind == kind], expected)
        for kind in sorted({labels[run.case_id].kind for run in bad})
    }
    return {
        "runs": {
            "labelled_good": len(good),
            "labelled_bad": len(bad),
            "unlabelled_default": _ids(unlabelled),
            "missing_label": _ids([run for run in labelled_set if run.case_id not in labels]),
            "label_without_run": sorted(set(labels) - known),
            "not_measured": {
                f"{run.script_set}:{run.case_id}": run.not_measured for run in outcomes if run.not_measured is not None
            },
        },
        "rules": rules,
        "bad_kinds": kinds,
        "bad_kinds_found_by_nothing": [
            kind for kind, entry in kinds.items() if entry["found_by_nothing"] == entry["runs"]
        ],
        "independent_check": _differences(measured, independent_check),
    }


def summary(report: Mapping[str, Any]) -> str:
    lines = []

    for rule_id, rule in report["rules"].items():
        unmeasured = {status: sum(map(len, groups.values())) for status, groups in rule["not_measured"].items()}
        lines.append(
            f"{rule_id}: found {len(rule['found'])} of {rule['runs']['bad_of_expected_kinds']}, "
            f"missed {len(rule['missed'])}, "
            f"false alarms {len(rule['false_alarms'])} of {rule['runs']['good']}, "
            f"other reason {len(rule['signals_for_another_reason'])}, "
            + ", ".join(f"{status} {count}" for status, count in unmeasured.items())
        )

    lines.append("bad kinds found by nothing: " + (", ".join(report["bad_kinds_found_by_nothing"]) or "none"))

    for name in ("missing_label", "label_without_run", "not_measured"):
        if report["runs"][name]:
            lines.append(f"{name}: {report['runs'][name]}")

    for script_set, rules in report["independent_check"].items():
        for rule_id, entry in rules.items():
            same = not entry["expected_only"] and not entry["measured_only"]
            lines.append(
                f"independent check, {script_set}, {rule_id}: "
                + ("same" if same else f"only expected {entry['expected_only']}, only measured {entry['measured_only']}")
            )

    return "\n".join(lines)
