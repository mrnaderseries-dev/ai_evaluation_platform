"""Compare claim support judge output with final human labels. See ``docs/evaluation/pilot_tools.md``."""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import TextIO

from ai_eval_platform.evaluation.engines.claim_support_judge import ClaimSupportVerdict
from ai_eval_platform.statistics.confidence import wilson_interval
from tools.pilot.run_claim_support import (
    PROJECT_ROOT,
    RETRYABLE_FAILURE_KINDS,
    PilotRunError,
    is_terminal,
    jsonl_lines,
    strict_json,
    text_sha256,
)

TOOL_VERSION = "pilot_score_claim_support/1"
RULES_VERSION = "pilot-answer-rules/2026-12-22"
CONFIDENCE_LEVEL = 0.95
LABEL_COLUMNS = ("item_id", "claim_id", "claim_text", "label", "note", "late_note", "saved_at")
RISK_LEVELS = ("HIGH", "MEDIUM", "LOW")
LABEL_TO_VERDICT = {
    "supported": ClaimSupportVerdict.SUPPORTED.value,
    "contradicted": ClaimSupportVerdict.CONTRADICTED.value,
    "not_mentioned": ClaimSupportVerdict.NOT_SUPPORTED.value,
    "unclear": ClaimSupportVerdict.AMBIGUOUS.value,
}
BAD_ACCEPTED_LIMITS = {"HIGH": 0.05, "MEDIUM": 0.10, "LOW": 0.15}
GOOD_REJECTED_LIMITS = {"HIGH": 0.15, "MEDIUM": 0.15, "LOW": 0.15}
FAILS = "FAILS"
NOT_DECIDED = "NOT DECIDED"

EXIT_OK = 0
EXIT_RUNTIME = 1
EXIT_INVALID = 2

_VERDICTS = frozenset(item.value for item in ClaimSupportVerdict)
_TRANSPORT_KINDS = frozenset(kind.value for kind in RETRYABLE_FAILURE_KINDS)
UNREADABLE_KIND = "invalid_output"


class ScoreError(ValueError):
    pass


@dataclass(frozen=True)
class LabelRow:
    claim_text: str
    label: str
    note: str


@dataclass(frozen=True)
class JudgeOutcome:
    claim_digests: tuple[tuple[str, str], ...]
    verdicts: tuple[str, ...] | None

    @property
    def error(self) -> bool:
        return self.verdicts is None

    @property
    def accepted(self) -> bool:
        return self.verdicts is not None and all(v == ClaimSupportVerdict.SUPPORTED.value for v in self.verdicts)


def read_labels(path: Path, what: str) -> dict[str, dict[str, LabelRow]]:
    try:
        text = path.read_bytes().decode("utf-8-sig")
    except OSError:
        raise ScoreError(f"{what} cannot be read.") from None
    except UnicodeDecodeError:
        raise ScoreError(f"{what} is not UTF-8.") from None

    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    try:
        header = next(reader, None)
        if header is None or tuple(header) != LABEL_COLUMNS:
            raise ScoreError(f"{what} must have exactly the columns {', '.join(LABEL_COLUMNS)}.")
        labels: dict[str, dict[str, LabelRow]] = {}
        for number, row in enumerate(reader, start=2):
            if len(row) != len(LABEL_COLUMNS):
                raise ScoreError(f"{what} row {number} has {len(row)} fields, not {len(LABEL_COLUMNS)}.")
            values = dict(zip(LABEL_COLUMNS, row))
            item_id, claim_id = values["item_id"], values["claim_id"]
            if not item_id or not claim_id:
                raise ScoreError(f"{what} row {number} has an empty item_id or claim_id.")
            if not values["label"]:
                raise ScoreError(f"{what} row {number} has an empty label.")
            if values["label"] not in LABEL_TO_VERDICT:
                raise ScoreError(f"{what} row {number} has an unknown label.")
            claims = labels.setdefault(item_id, {})
            if claim_id in claims:
                raise ScoreError(f"{what} row {number} repeats an earlier claim.")
            claims[claim_id] = LabelRow(values["claim_text"], values["label"], values["note"])
    except csv.Error:
        raise ScoreError(f"{what} is not a readable CSV file.") from None

    if not labels:
        raise ScoreError(f"{what} has no rows.")
    return labels


def read_risk_map(path: Path) -> dict[str, str]:
    try:
        payload = strict_json(path.read_bytes().decode("utf-8-sig"))
    except (OSError, UnicodeDecodeError, PilotRunError):
        raise ScoreError("the risk map is not a readable JSON file.") from None
    if not isinstance(payload, dict) or not payload:
        raise ScoreError("the risk map must be a non-empty JSON object of item_id to risk level.")
    for value in payload.values():
        if value not in RISK_LEVELS:
            raise ScoreError(f"the risk map has a risk level that is not one of {', '.join(RISK_LEVELS)}.")
    return dict(payload)


def _judge_record(record: Mapping[str, object], number: int) -> JudgeOutcome:
    claims = record.get("claims")
    if not isinstance(claims, list) or not claims or not all(
        isinstance(c, dict) and set(c) == {"claim_id", "text_sha256"} for c in claims
    ):
        raise ScoreError(f"judge output line {number} has no valid claims list.")
    digests = tuple((c["claim_id"], c["text_sha256"]) for c in claims)
    status = record.get("status")
    if status == "error":
        kind = record.get("failure_kind")
        if kind != UNREADABLE_KIND and kind not in _TRANSPORT_KINDS:
            raise ScoreError(
                f"judge output line {number} is an error that is neither an unreadable reply nor a transport failure."
            )
        return JudgeOutcome(digests, None)
    if status != "judged":
        raise ScoreError(f"judge output line {number} has an unknown status.")
    judgments = record.get("judgments")
    if not isinstance(judgments, list) or [j.get("claim_id") if isinstance(j, dict) else None for j in judgments] != [
        claim_id for claim_id, _ in digests
    ]:
        raise ScoreError(f"judge output line {number}: the judgments do not match its claims.")
    verdicts = tuple(j.get("verdict") for j in judgments)
    if not all(isinstance(v, str) and v in _VERDICTS for v in verdicts):
        raise ScoreError(f"judge output line {number} has a verdict outside the vocabulary.")
    return JudgeOutcome(digests, verdicts)


def read_judge(path: Path) -> dict[str, JudgeOutcome]:
    try:
        lines = jsonl_lines(path.read_bytes(), "the judge output")
    except OSError:
        raise ScoreError("the judge output cannot be read.") from None
    except PilotRunError as exc:
        raise ScoreError(str(exc)) from None

    records = []
    for number, line in enumerate(lines, start=1):
        try:
            record = strict_json(line)
        except PilotRunError:
            raise ScoreError(f"judge output line {number} is not readable JSON.") from None
        if not isinstance(record, dict):
            raise ScoreError(f"judge output line {number} is not an object.")
        records.append(record)

    header = records[0]
    if header.get("record") != "header":
        raise ScoreError("the judge output does not start with a header.")

    final: dict[str, JudgeOutcome] = {}
    finished: set[str] = set()
    unresolved: set[str] = set()
    for number, record in enumerate(records[1:], start=2):
        kind = record.get("record")
        if kind == "resume":
            continue
        if kind != "item" or not isinstance(record.get("item_id"), str):
            raise ScoreError(f"judge output line {number} is not an item record.")
        item_id = record["item_id"]
        if item_id in finished:
            raise ScoreError(f"judge output line {number}: the item has more than one final record.")
        final[item_id] = _judge_record(record, number)
        if is_terminal(record):
            finished.add(item_id)
            unresolved.discard(item_id)
        else:
            unresolved.add(item_id)

    if unresolved:
        raise ScoreError(
            f"the judge run is incomplete: {len(unresolved)} items have an unresolved transport failure; "
            "continue the run with --resume."
        )
    item_count = header.get("item_count")
    if isinstance(item_count, int) and not isinstance(item_count, bool) and item_count > len(final):
        raise ScoreError(
            f"the judge run is incomplete: {item_count - len(final)} items have no result; "
            "continue the run with --resume."
        )
    if item_count != len(final):
        raise ScoreError("the judge output header item count does not match its item records.")
    return final


def _difference(name: str, sets: Mapping[str, set[str]]) -> None:
    union = set().union(*sets.values())
    for source, values in sets.items():
        if values != union:
            missing = sorted(union - values)
            raise ScoreError(f"{name}: {source} lacks {len(missing)} ({', '.join(missing[:5])}).")


def check_consistency(
    a: Mapping[str, Mapping[str, LabelRow]],
    b: Mapping[str, Mapping[str, LabelRow]],
    final: Mapping[str, Mapping[str, LabelRow]],
    judge: Mapping[str, JudgeOutcome],
    risk: Mapping[str, str],
) -> None:
    _difference(
        "items differ",
        {
            "annotation A": set(a),
            "annotation B": set(b),
            "the final labels": set(final),
            "the judge output": set(judge),
            "the risk map": set(risk),
        },
    )
    for item_id in sorted(a):
        judged_ids = [claim_id for claim_id, _ in judge[item_id].claim_digests]
        if len(set(judged_ids)) != len(judged_ids):
            raise ScoreError(f"claims differ: the judge output repeats a claim of item {item_id}.")
        _difference(
            f"claims differ for item {item_id}",
            {
                "annotation A": set(a[item_id]),
                "annotation B": set(b[item_id]),
                "the final labels": set(final[item_id]),
                "the judge output": set(judged_ids),
            },
        )
        digests = dict(judge[item_id].claim_digests)
        for claim_id in sorted(a[item_id]):
            texts = {a[item_id][claim_id].claim_text, b[item_id][claim_id].claim_text, final[item_id][claim_id].claim_text}
            if len(texts) != 1:
                raise ScoreError(f"claim text changed between the label files for {item_id}/{claim_id}.")
            if text_sha256(texts.pop()) != digests[claim_id]:
                raise ScoreError(f"claim text changed since the judge run for {item_id}/{claim_id}.")
            first, second, last = a[item_id][claim_id], b[item_id][claim_id], final[item_id][claim_id]
            if first.label == second.label and last.label != first.label and not last.note.strip():
                raise ScoreError(
                    f"the final label of {item_id}/{claim_id} differs from identical A and B labels without a note."
                )


def answer_class(labels: Sequence[str]) -> str:
    if any(label in {"contradicted", "not_mentioned"} for label in labels):
        return "bad"
    if all(label == "supported" for label in labels):
        return "good"
    return "unclear"


def rate_entry(count: int, total: int, limit: float) -> dict[str, object]:
    if total == 0:
        return {
            "count": 0,
            "total": 0,
            "rate": None,
            "wilson_lower": None,
            "wilson_upper": None,
            "limit": limit,
            "result": NOT_DECIDED,
        }
    interval = wilson_interval(count, total, CONFIDENCE_LEVEL)
    return {
        "count": count,
        "total": total,
        "rate": count / total,
        "wilson_lower": interval.lower_bound,
        "wilson_upper": interval.upper_bound,
        "limit": limit,
        "result": FAILS if interval.lower_bound > limit else NOT_DECIDED,
    }


def agreement(pairs: Sequence[tuple[str, str]]) -> dict[str, object]:
    total = len(pairs)
    if total == 0:
        return {
            "claims": 0,
            "agreements": 0,
            "percent": None,
            "expected_agreement": None,
            "kappa": None,
            "kappa_status": "undefined: no claims",
        }
    agreements = sum(1 for first, second in pairs if first == second)
    observed = Fraction(agreements, total)
    first_counts = Counter(first for first, _ in pairs)
    second_counts = Counter(second for _, second in pairs)
    expected = Fraction(sum(first_counts[k] * second_counts[k] for k in first_counts), total * total)
    result: dict[str, object] = {
        "claims": total,
        "agreements": agreements,
        "percent": float(observed * 100),
        "expected_agreement": float(expected),
    }
    if expected == 1:
        result.update(kappa=None, kappa_status="undefined: expected agreement is 1")
    else:
        result.update(kappa=float((observed - expected) / (1 - expected)), kappa_status="defined")
    return result


def _rates(answers: Sequence[tuple[str, JudgeOutcome]], level: str) -> dict[str, object]:
    bad = [outcome for cls, outcome in answers if cls == "bad"]
    good = [outcome for cls, outcome in answers if cls == "good"]
    return {
        "bad_accepted": rate_entry(sum(o.accepted for o in bad), len(bad), BAD_ACCEPTED_LIMITS[level]),
        "good_rejected": rate_entry(sum(not o.accepted for o in good), len(good), GOOD_REJECTED_LIMITS[level]),
    }


def build_report(
    a: Mapping[str, Mapping[str, LabelRow]],
    b: Mapping[str, Mapping[str, LabelRow]],
    final: Mapping[str, Mapping[str, LabelRow]],
    judge: Mapping[str, JudgeOutcome],
    risk: Mapping[str, str],
) -> dict[str, object]:
    levels: dict[str, object] = {}
    agreements: dict[str, object] = {}
    judge_claims: dict[str, object] = {}
    all_pairs: list[tuple[str, str]] = []
    all_matches = [0, 0]

    for level in RISK_LEVELS:
        item_ids = sorted(item_id for item_id, value in risk.items() if value == level)
        answers = []
        pairs = []
        matches = [0, 0]
        for item_id in item_ids:
            outcome = judge[item_id]
            order = [claim_id for claim_id, _ in outcome.claim_digests]
            answers.append((answer_class([final[item_id][c].label for c in order]), outcome))
            pairs.extend((a[item_id][c].label, b[item_id][c].label) for c in order)
            if outcome.verdicts is not None:
                for claim_id, verdict in zip(order, outcome.verdicts):
                    matches[0] += 1
                    matches[1] += LABEL_TO_VERDICT[final[item_id][claim_id].label] == verdict
        classes = Counter(cls for cls, _ in answers)
        errors = Counter(cls for cls, outcome in answers if outcome.error)
        scored = [(cls, outcome) for cls, outcome in answers if cls != "unclear"]
        levels[level] = {
            "answers": len(answers),
            "good": classes["good"],
            "bad": classes["bad"],
            "unclear_excluded": classes["unclear"],
            "judge_errors": {
                "good": errors["good"],
                "bad": errors["bad"],
                "unclear": errors["unclear"],
                "total": sum(errors.values()),
            },
            "main": _rates(scored, level),
            "without_judge_errors": _rates([(cls, o) for cls, o in scored if not o.error], level),
        }
        agreements[level] = agreement(pairs)
        judge_claims[level] = {"claims": matches[0], "matches": matches[1]}
        all_pairs.extend(pairs)
        all_matches[0] += matches[0]
        all_matches[1] += matches[1]

    agreements["overall"] = agreement(all_pairs)
    judge_claims["overall"] = {"claims": all_matches[0], "matches": all_matches[1]}
    return {
        "tool_version": TOOL_VERSION,
        "rules_version": RULES_VERSION,
        "confidence_level": CONFIDENCE_LEVEL,
        "label_to_verdict": dict(LABEL_TO_VERDICT),
        "bad_accepted_limits": dict(BAD_ACCEPTED_LIMITS),
        "good_rejected_limits": dict(GOOD_REJECTED_LIMITS),
        "levels": levels,
        "agreement": agreements,
        "judge_vs_final_claims": judge_claims,
    }


def _bound(value: object) -> str:
    return "-" if value is None else f"{value:.4f}"


def render(report: Mapping[str, object]) -> str:
    lines = [f"rules {report['rules_version']}; the only results are {FAILS} and {NOT_DECIDED}; there is no passing result."]
    for table, title in (("main", "main (a judge error counts as not accepted)"), ("without_judge_errors", "without answers that have a judge error")):
        lines.append("")
        lines.append(title)
        lines.append("level   measure        k/n      rate    wilson95          limit  result        judge_errors")
        for level in RISK_LEVELS:
            entry = report["levels"][level]
            for measure in ("bad_accepted", "good_rejected"):
                rate = entry[table][measure]
                lines.append(
                    f"{level:<7} {measure:<14} {rate['count']:>3}/{rate['total']:<4} {_bound(rate['rate']):>6}  "
                    f"[{_bound(rate['wilson_lower'])}, {_bound(rate['wilson_upper'])}]  {rate['limit']:.2f}   "
                    f"{rate['result']:<12}  {entry['judge_errors']['total']}"
                )
    lines.append("")
    lines.append("answers left out as unclear: " + ", ".join(f"{level} {report['levels'][level]['unclear_excluded']}" for level in RISK_LEVELS))
    lines.append("")
    lines.append("agreement A vs B before discussion, per claim")
    for key in (*RISK_LEVELS, "overall"):
        entry = report["agreement"][key]
        percent = "-" if entry["percent"] is None else f"{entry['percent']:.1f}%"
        kappa = entry["kappa_status"] if entry["kappa"] is None else f"{entry['kappa']:.4f}"
        lines.append(f"{key:<8} claims {entry['claims']:>4}  agreement {percent:>7}  kappa {kappa}")
    lines.append("")
    lines.append("judge verdict equals mapped final label, per judged claim")
    for key in (*RISK_LEVELS, "overall"):
        entry = report["judge_vs_final_claims"][key]
        lines.append(f"{key:<8} {entry['matches']}/{entry['claims']}")
    return "\n".join(lines)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_output_path(output: Path) -> None:
    resolved = output.resolve()
    if resolved == PROJECT_ROOT or PROJECT_ROOT in resolved.parents:
        raise ScoreError("the output path must be outside the project.")
    if not resolved.parent.is_dir():
        raise ScoreError("the output directory does not exist.")
    if output.exists() or output.is_symlink():
        raise ScoreError("the output file already exists.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tools.pilot.score_claim_support",
        description="Compare claim support judge output with final human labels.",
    )
    parser.add_argument("--annotation-a", type=Path, required=True)
    parser.add_argument("--annotation-b", type=Path, required=True)
    parser.add_argument("--final", type=Path, required=True)
    parser.add_argument("--judge", type=Path, required=True)
    parser.add_argument("--risk-map", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True, help="report JSON, outside the project")
    return parser


def main(argv: Sequence[str] | None = None, *, out: TextIO | None = None) -> int:
    stream = sys.stdout if out is None else out
    args = build_parser().parse_args(argv)
    try:
        check_output_path(args.output)
        a = read_labels(args.annotation_a, "annotation A")
        b = read_labels(args.annotation_b, "annotation B")
        final = read_labels(args.final, "the final labels")
        risk = read_risk_map(args.risk_map)
        judge = read_judge(args.judge)
        check_consistency(a, b, final, judge, risk)
        report = build_report(a, b, final, judge, risk)
        report["inputs_sha256"] = {
            name: _sha256(path)
            for name, path in (
                ("annotation_a", args.annotation_a),
                ("annotation_b", args.annotation_b),
                ("final", args.final),
                ("judge", args.judge),
                ("risk_map", args.risk_map),
            )
        }
    except ScoreError as exc:
        print(f"refused: {exc}", file=stream)
        return EXIT_INVALID

    try:
        with open(args.output, "x", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(report, indent=2, sort_keys=True) + "\n")
    except OSError as exc:
        print(f"stopped: the report cannot be written ({type(exc).__name__}).", file=stream)
        return EXIT_RUNTIME

    print(render(report), file=stream)
    print(f"output: {args.output}", file=stream)
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
