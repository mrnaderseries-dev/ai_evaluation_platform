"""The pilot scorer: fixed answer rules, Wilson limits, kappa, and every refusal. Invented data only."""

from __future__ import annotations

import csv
import hashlib
import io
import json

import pytest

from tools.pilot import score_claim_support as scorer

COLUMNS = ["item_id", "claim_id", "claim_text", "label", "note", "late_note", "saved_at"]
VERDICT_FOR = {"supported": "SUPPORTED", "contradicted": "CONTRADICTED", "not_mentioned": "NOT_SUPPORTED", "unclear": "AMBIGUOUS"}

S, C, N, U = "supported", "contradicted", "not_mentioned", "unclear"


def item(item_id, risk, labels, judge):
    claims = []
    for index, entry in enumerate(labels, start=1):
        a, b, final = entry[:3]
        note = entry[3] if len(entry) > 3 else ""
        claims.append(
            {"claim_id": f"{item_id}-c{index}", "text": f"Invented claim {index} of {item_id}.", "a": a, "b": b, "final": final, "note": note}
        )
    return {"item_id": item_id, "risk": risk, "claims": claims, "judge": judge}


def all_supported(item_id, risk, count=1):
    return item(item_id, risk, [(S, S, S)] * count, "accept")


def bad(item_id, risk, judge):
    return item(item_id, risk, [(S, S, S), (C, C, C)], judge)


def main_scenario():
    high = [
        bad("H1", "HIGH", "accept"),
        bad("H2", "HIGH", "accept"),
        bad("H3", "HIGH", "accept"),
        item("H4", "HIGH", [(U, U, U), (N, N, N)], "reject"),
        bad("H5", "HIGH", "error"),
    ]
    medium = [all_supported(f"M{n}", "MEDIUM") for n in range(1, 9)]
    medium.append(all_supported("M9", "MEDIUM") | {"judge": "reject"})
    medium.append(all_supported("M10", "MEDIUM") | {"judge": "error"})
    medium.append(item("M11", "MEDIUM", [(S, S, S), (U, U, U)], "accept"))
    return high + medium


def _row(item_id, claim, label, note=""):
    return {"item_id": item_id, "claim_id": claim["claim_id"], "claim_text": claim["text"], "label": label, "note": note, "late_note": "", "saved_at": "2026-12-22T10:00:00Z"}


def _write_csv(path, rows, *, bom=False, columns=COLUMNS):
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=columns, lineterminator="\r\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({key: row.get(key, "") for key in columns})
    path.write_bytes(("\ufeff" if bom else "").encode("utf-8") + buffer.getvalue().encode("utf-8"))


def _judge_record(entry):
    claims = [{"claim_id": c["claim_id"], "text_sha256": hashlib.sha256(c["text"].encode()).hexdigest()} for c in entry["claims"]]
    record = {"record": "item", "item_id": entry["item_id"], "claims": claims, "attempts": [{"attempt": 1, "outcome": "ok"}]}
    if entry["judge"] == "error":
        record.update(status="error", failure_kind="invalid_output", error_type="ClaimSupportJudgeError")
        return record
    if entry["judge"] == "accept":
        verdicts = ["SUPPORTED"] * len(claims)
    elif entry["judge"] == "reject":
        verdicts = ["SUPPORTED"] * (len(claims) - 1) + ["NOT_SUPPORTED"]
    else:
        verdicts = entry["judge"]
    record.update(
        status="judged",
        judgments=[{"claim_id": c["claim_id"], "verdict": v, "quote": "" if v == "NOT_SUPPORTED" else "q", "quote_found": None if v == "NOT_SUPPORTED" else True} for c, v in zip(claims, verdicts)],
        context_state="PRESENT",
        raw_reply="{}",
    )
    return record


def write_inputs(tmp_path, items, *, bom=False):
    a_rows, b_rows, final_rows = [], [], []
    for entry in items:
        for claim in entry["claims"]:
            a_rows.append(_row(entry["item_id"], claim, claim["a"]))
            b_rows.append(_row(entry["item_id"], claim, claim["b"]))
            final_rows.append(_row(entry["item_id"], claim, claim["final"], claim["note"]))
    paths = {name: tmp_path / f"{name}.csv" for name in ("a", "b", "final")}
    for name, rows in (("a", a_rows), ("b", b_rows), ("final", final_rows)):
        _write_csv(paths[name], rows, bom=bom)
    header = {"record": "header", "tool_version": "pilot_run_claim_support/1", "manifest_hash": "0" * 64, "input_sha256": "1" * 64, "item_count": len(items)}
    paths["judge"] = tmp_path / "judge.jsonl"
    paths["judge"].write_text("".join(json.dumps(r) + "\n" for r in [header] + [_judge_record(e) for e in items]), encoding="utf-8", newline="\n")
    paths["risk"] = tmp_path / "risk.json"
    paths["risk"].write_text(json.dumps({e["item_id"]: e["risk"] for e in items}), encoding="utf-8")
    return paths


def argv(paths, output):
    return [
        "--annotation-a", str(paths["a"]), "--annotation-b", str(paths["b"]), "--final", str(paths["final"]),
        "--judge", str(paths["judge"]), "--risk-map", str(paths["risk"]), "--output", str(output),
    ]


def score(tmp_path, items, **kwargs):
    paths = write_inputs(tmp_path, items, **kwargs)
    output = tmp_path / "report.json"
    out = io.StringIO()
    code = scorer.main(argv(paths, output), out=out)
    assert code == 0, out.getvalue()
    return json.loads(output.read_text(encoding="utf-8")), out.getvalue()


def refused(tmp_path, paths, fragment):
    output = tmp_path / "report.json"
    out = io.StringIO()
    code = scorer.main(argv(paths, output), out=out)
    assert code == 2
    assert fragment in out.getvalue(), out.getvalue()
    assert not output.exists()
    return out.getvalue()




@pytest.mark.parametrize(
    ("k", "n", "lower", "upper"),
    [(2, 10, 0.0567, 0.5098), (3, 4, 0.3006, 0.9544), (3, 5, 0.2307, 0.8824), (1, 9, 0.0199, 0.4350), (0, 5, 0.0, 0.4345)],
)
def test_wilson_bounds_match_hand_calculation(k, n, lower, upper):
    entry = scorer.rate_entry(k, n, 0.10)
    assert entry["rate"] == pytest.approx(k / n)
    assert entry["wilson_lower"] == pytest.approx(lower, abs=1e-4)
    assert entry["wilson_upper"] == pytest.approx(upper, abs=1e-4)


def test_fails_only_when_the_lower_bound_is_above_the_limit():
    assert scorer.rate_entry(3, 4, 0.05)["result"] == "FAILS"
    assert scorer.rate_entry(3, 4, 0.31)["result"] == "NOT DECIDED"
    assert scorer.rate_entry(2, 10, 0.15)["result"] == "NOT DECIDED"
    assert scorer.rate_entry(0, 0, 0.15) == {
        "count": 0, "total": 0, "rate": None, "wilson_lower": None, "wilson_upper": None, "limit": 0.15, "result": "NOT DECIDED"
    }
    assert {scorer.rate_entry(k, 20, 0.05)["result"] for k in range(21)} <= {"FAILS", "NOT DECIDED"}


def test_cohens_kappa_matches_hand_calculation():
    a = [S, S, S, S, S, C, C, N, N, U]
    b = [S, S, S, S, C, C, N, N, N, U]
    result = scorer.agreement(list(zip(a, b)))
    assert result["claims"] == 10
    assert result["agreements"] == 8
    assert result["percent"] == pytest.approx(80.0)
    assert result["expected_agreement"] == pytest.approx(0.31)
    assert result["kappa"] == pytest.approx(49 / 69)
    assert result["kappa_status"] == "defined"


def test_kappa_is_undefined_when_expected_agreement_is_one():
    result = scorer.agreement([(S, S)] * 6)
    assert result["percent"] == pytest.approx(100.0)
    assert result["kappa"] is None
    assert result["kappa_status"] == "undefined: expected agreement is 1"


def test_kappa_with_total_disagreement_is_defined_and_negative():
    result = scorer.agreement([(S, C), (C, S)])
    assert result["agreements"] == 0
    assert result["kappa"] == pytest.approx(-1.0)




@pytest.mark.parametrize(
    ("labels", "expected"),
    [
        ([S, S], "good"),
        ([S, C], "bad"),
        ([S, N], "bad"),
        ([U, N], "bad"),
        ([U, C, S], "bad"),
        ([S, U], "unclear"),
        ([U], "unclear"),
    ],
)
def test_the_answer_rule(labels, expected):
    assert scorer.answer_class(labels) == expected


def test_the_label_mapping_is_explicit():
    assert scorer.LABEL_TO_VERDICT == VERDICT_FOR


def test_the_limits_are_fixed():
    assert scorer.BAD_ACCEPTED_LIMITS == {"HIGH": 0.05, "MEDIUM": 0.10, "LOW": 0.15}
    assert scorer.GOOD_REJECTED_LIMITS == {"HIGH": 0.15, "MEDIUM": 0.15, "LOW": 0.15}




def test_the_main_and_the_error_free_tables(tmp_path):
    report, text = score(tmp_path, main_scenario())
    high, medium, low = (report["levels"][level] for level in ("HIGH", "MEDIUM", "LOW"))

    assert (high["answers"], high["good"], high["bad"], high["unclear_excluded"]) == (5, 0, 5, 0)
    assert high["judge_errors"] == {"good": 0, "bad": 1, "unclear": 0, "total": 1}
    bad_main = high["main"]["bad_accepted"]
    assert (bad_main["count"], bad_main["total"], bad_main["limit"], bad_main["result"]) == (3, 5, 0.05, "FAILS")
    assert bad_main["wilson_lower"] == pytest.approx(0.2307, abs=1e-4)
    bad_clean = high["without_judge_errors"]["bad_accepted"]
    assert (bad_clean["count"], bad_clean["total"], bad_clean["result"]) == (3, 4, "FAILS")
    assert bad_clean["wilson_lower"] == pytest.approx(0.3006, abs=1e-4)
    assert high["main"]["good_rejected"]["total"] == 0
    assert high["main"]["good_rejected"]["result"] == "NOT DECIDED"

    assert (medium["answers"], medium["good"], medium["bad"], medium["unclear_excluded"]) == (11, 10, 0, 1)
    assert medium["judge_errors"] == {"good": 1, "bad": 0, "unclear": 0, "total": 1}
    good_main = medium["main"]["good_rejected"]
    assert (good_main["count"], good_main["total"], good_main["result"]) == (2, 10, "NOT DECIDED")
    assert good_main["wilson_lower"] == pytest.approx(0.0567, abs=1e-4)
    assert good_main["wilson_upper"] == pytest.approx(0.5098, abs=1e-4)
    good_clean = medium["without_judge_errors"]["good_rejected"]
    assert (good_clean["count"], good_clean["total"]) == (1, 9)
    assert good_clean["wilson_upper"] == pytest.approx(0.4350, abs=1e-4)

    assert low["answers"] == 0
    assert low["main"]["bad_accepted"]["result"] == "NOT DECIDED"

    assert "VALIDATED" not in text.upper() and "validated" not in json.dumps(report).lower()
    assert "FAILS" in text and "NOT DECIDED" in text
    for forbidden in ("Invented claim", "SUPPORTED\n", "H1-c1"):
        assert forbidden not in text


def test_agreement_is_reported_before_discussion(tmp_path):
    a = [S, S, S, S, S, C, C, N, N, U]
    b = [S, S, S, S, C, C, N, N, N, U]
    labels = [(x, y, y) for x, y in zip(a, b)]
    report, _ = score(tmp_path, [item("K1", "LOW", labels, "accept")])
    overall = report["agreement"]["overall"]
    assert (overall["claims"], overall["agreements"]) == (10, 8)
    assert overall["kappa"] == pytest.approx(49 / 69)
    assert report["agreement"]["LOW"]["kappa"] == pytest.approx(49 / 69)
    assert report["agreement"]["HIGH"]["claims"] == 0
    assert report["agreement"]["HIGH"]["kappa_status"] == "undefined: no claims"


def test_judge_and_final_labels_are_compared_per_claim_through_the_mapping(tmp_path):
    entry = item("J1", "LOW", [(S, S, S), (C, C, C), (N, N, N), (U, U, U)], ["SUPPORTED", "CONTRADICTED", "AMBIGUOUS", "AMBIGUOUS"])
    report, _ = score(tmp_path, [entry])
    claims = report["judge_vs_final_claims"]["LOW"]
    assert (claims["claims"], claims["matches"]) == (4, 3)


def test_a_bom_is_accepted(tmp_path):
    report, _ = score(tmp_path, main_scenario(), bom=True)
    assert report["levels"]["HIGH"]["bad"] == 5


def test_a_final_label_may_differ_from_identical_a_and_b_only_with_a_note(tmp_path):
    first, second, third = (tmp_path / name for name in ("with_note", "without_note", "disagreement"))
    for directory in (first, second, third):
        directory.mkdir()

    with_note = item("F1", "LOW", [(S, S, C, "the context says 2004")], "accept")
    report, _ = score(first, [with_note])
    assert report["levels"]["LOW"]["bad"] == 1

    without = item("F1", "LOW", [(S, S, C, "")], "accept")
    refused(second, write_inputs(second, [without]), "differs from identical")

    disagreement = item("F1", "LOW", [(S, C, C, "")], "accept")
    report, _ = score(third, [disagreement])
    assert report["levels"]["LOW"]["bad"] == 1




def _edit_csv(path, edit):
    text = path.read_bytes().decode("utf-8-sig")
    rows = list(csv.DictReader(io.StringIO(text)))
    _write_csv(path, edit(rows))


def test_refuses_a_missing_item(tmp_path):
    paths = write_inputs(tmp_path, main_scenario())
    _edit_csv(paths["b"], lambda rows: [r for r in rows if r["item_id"] != "M3"])
    refused(tmp_path, paths, "items differ")


def test_refuses_an_extra_item_in_the_judge_output(tmp_path):
    paths = write_inputs(tmp_path, main_scenario())
    extra = _judge_record(all_supported("Z9", "LOW"))
    lines = paths["judge"].read_text(encoding="utf-8").splitlines()
    header = json.loads(lines[0]) | {"item_count": len(lines)}
    paths["judge"].write_text("\n".join([json.dumps(header)] + lines[1:] + [json.dumps(extra)]) + "\n", encoding="utf-8", newline="\n")
    refused(tmp_path, paths, "items differ")


def test_refuses_a_missing_item_in_the_risk_map(tmp_path):
    paths = write_inputs(tmp_path, main_scenario())
    risk = json.loads(paths["risk"].read_text(encoding="utf-8"))
    del risk["H2"]
    paths["risk"].write_text(json.dumps(risk), encoding="utf-8")
    refused(tmp_path, paths, "items differ")


def test_refuses_a_missing_claim(tmp_path):
    paths = write_inputs(tmp_path, main_scenario())
    _edit_csv(paths["a"], lambda rows: [r for r in rows if r["claim_id"] != "H1-c2"])
    refused(tmp_path, paths, "claims differ")


def test_refuses_an_extra_claim(tmp_path):
    paths = write_inputs(tmp_path, main_scenario())
    _edit_csv(paths["final"], lambda rows: rows + [dict(rows[0], claim_id="H1-c9")])
    refused(tmp_path, paths, "claims differ")


def test_refuses_a_judge_record_with_different_claims(tmp_path):
    paths = write_inputs(tmp_path, main_scenario())
    lines = paths["judge"].read_text(encoding="utf-8").splitlines()
    record = json.loads(lines[1])
    record["claims"] = record["claims"][:1]
    record["judgments"] = record["judgments"][:1]
    lines[1] = json.dumps(record)
    paths["judge"].write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    refused(tmp_path, paths, "claims differ")


@pytest.mark.parametrize("which", ["a", "b", "final"])
def test_refuses_an_empty_label(tmp_path, which):
    paths = write_inputs(tmp_path, main_scenario())
    _edit_csv(paths[which], lambda rows: [dict(rows[0], label="")] + rows[1:])
    refused(tmp_path, paths, "empty label")


@pytest.mark.parametrize("label", ["Supported", "yes", " supported", "SUPPORTED"])
def test_refuses_an_unknown_label(tmp_path, label):
    paths = write_inputs(tmp_path, main_scenario())
    _edit_csv(paths["b"], lambda rows: [dict(rows[0], label=label)] + rows[1:])
    refused(tmp_path, paths, "unknown label")


def test_refuses_changed_claim_text_between_annotations(tmp_path):
    paths = write_inputs(tmp_path, main_scenario())
    _edit_csv(paths["b"], lambda rows: [dict(rows[0], claim_text=rows[0]["claim_text"] + " ")] + rows[1:])
    refused(tmp_path, paths, "claim text changed")


def test_refuses_claim_text_that_differs_from_the_judged_claim(tmp_path):
    paths = write_inputs(tmp_path, main_scenario())
    for which in ("a", "b", "final"):
        _edit_csv(paths[which], lambda rows: [dict(rows[0], claim_text="Another text.")] + rows[1:])
    refused(tmp_path, paths, "claim text changed")


def test_refuses_a_duplicate_row(tmp_path):
    paths = write_inputs(tmp_path, main_scenario())
    _edit_csv(paths["a"], lambda rows: rows + [rows[0]])
    refused(tmp_path, paths, "repeats")


@pytest.mark.parametrize(
    "columns",
    [COLUMNS[:5], COLUMNS + ["extra"], ["item_id", "claim_id", "label", "claim_text", "note", "late_note", "saved_at"]],
)
def test_refuses_a_wrong_header(tmp_path, columns):
    paths = write_inputs(tmp_path, main_scenario())
    text = paths["a"].read_bytes().decode("utf-8")
    rows = list(csv.DictReader(io.StringIO(text)))
    _write_csv(paths["a"], rows, columns=columns)
    refused(tmp_path, paths, "columns")


def test_refuses_an_unknown_risk_level(tmp_path):
    paths = write_inputs(tmp_path, main_scenario())
    risk = json.loads(paths["risk"].read_text(encoding="utf-8")) | {"H1": "high"}
    paths["risk"].write_text(json.dumps(risk), encoding="utf-8")
    refused(tmp_path, paths, "risk level")


@pytest.mark.parametrize("verdict", ["supported", "UNSURE", None])
def test_refuses_a_judge_verdict_outside_the_vocabulary(tmp_path, verdict):
    entry = all_supported("V1", "LOW") | {"judge": [verdict]}
    refused(tmp_path, write_inputs(tmp_path, [entry]), "verdict")


def test_refuses_judge_output_without_a_header(tmp_path):
    paths = write_inputs(tmp_path, main_scenario())
    lines = paths["judge"].read_text(encoding="utf-8").splitlines()
    paths["judge"].write_text("\n".join(lines[1:]) + "\n", encoding="utf-8", newline="\n")
    refused(tmp_path, paths, "header")


def test_refuses_two_final_judge_records_for_one_item(tmp_path):
    paths = write_inputs(tmp_path, main_scenario())
    lines = paths["judge"].read_text(encoding="utf-8").splitlines()
    paths["judge"].write_text("\n".join(lines + [lines[1]]) + "\n", encoding="utf-8", newline="\n")
    refused(tmp_path, paths, "more than one final record")


def test_a_later_record_replaces_a_transport_failure(tmp_path):
    items = [all_supported("R1", "LOW")]
    paths = write_inputs(tmp_path, items)
    lines = paths["judge"].read_text(encoding="utf-8").splitlines()
    failed = json.loads(lines[1])
    for key in ("judgments", "context_state", "raw_reply"):
        failed.pop(key)
    failed.update(status="error", failure_kind="timeout", error_type="EngineTransportError")
    paths["judge"].write_text("\n".join([lines[0], json.dumps(failed), json.dumps({"record": "resume"}), lines[1]]) + "\n", encoding="utf-8", newline="\n")
    output = tmp_path / "report.json"
    assert scorer.main(argv(paths, output), out=io.StringIO()) == 0
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["levels"]["LOW"]["judge_errors"]["total"] == 0


@pytest.mark.parametrize("kind", ["provider_error", "timeout"])
def test_refuses_a_run_with_an_unresolved_transport_failure(tmp_path, kind):
    paths = write_inputs(tmp_path, [all_supported("R1", "LOW"), all_supported("R2", "LOW")])
    lines = paths["judge"].read_text(encoding="utf-8").splitlines()
    failed = {k: v for k, v in json.loads(lines[1]).items() if k not in ("judgments", "context_state", "raw_reply")}
    failed.update(status="error", failure_kind=kind, error_type="EngineTransportError")
    paths["judge"].write_text("\n".join([lines[0], json.dumps(failed), lines[2]]) + "\n", encoding="utf-8", newline="\n")
    refused(tmp_path, paths, "incomplete")


def test_refuses_a_run_that_stopped_before_every_item_had_a_result(tmp_path):
    paths = write_inputs(tmp_path, [all_supported("R1", "LOW"), all_supported("R2", "LOW")])
    lines = paths["judge"].read_text(encoding="utf-8").splitlines()
    paths["judge"].write_text("\n".join(lines[:2]) + "\n", encoding="utf-8", newline="\n")
    refused(tmp_path, paths, "incomplete")


@pytest.mark.parametrize("kind", ["missing_input", "unavailable_context", "rate_limited", None])
def test_refuses_an_error_record_that_is_not_an_unreadable_reply(tmp_path, kind):
    paths = write_inputs(tmp_path, [all_supported("R1", "LOW")])
    lines = paths["judge"].read_text(encoding="utf-8").splitlines()
    failed = {k: v for k, v in json.loads(lines[1]).items() if k not in ("judgments", "context_state", "raw_reply")}
    failed.update(status="error", failure_kind=kind)
    paths["judge"].write_text("\n".join([lines[0], json.dumps(failed)]) + "\n", encoding="utf-8", newline="\n")
    refused(tmp_path, paths, "unreadable")


def test_only_unreadable_replies_count_as_judge_errors(tmp_path):
    report, _ = score(tmp_path, [all_supported("R1", "LOW") | {"judge": "error"}, all_supported("R2", "LOW")])
    low = report["levels"]["LOW"]
    assert low["judge_errors"]["total"] == 1
    assert low["main"]["good_rejected"]["count"] == 1
    assert low["without_judge_errors"]["good_rejected"]["total"] == 1


def test_the_judge_output_may_use_crlf_line_endings(tmp_path):
    paths = write_inputs(tmp_path, main_scenario())
    paths["judge"].write_bytes(paths["judge"].read_bytes().replace(b"\n", b"\r\n"))
    output = tmp_path / "report.json"
    assert scorer.main(argv(paths, output), out=io.StringIO()) == 0


def test_refuses_an_output_inside_the_project_or_an_existing_output(tmp_path):
    paths = write_inputs(tmp_path, main_scenario())
    inside = scorer.PROJECT_ROOT / "pilot_report_must_not_exist.json"
    out = io.StringIO()
    assert scorer.main(argv(paths, inside), out=out) == 2 and "outside the project" in out.getvalue()
    assert not inside.exists()
    existing = tmp_path / "report.json"
    existing.write_text("keep", encoding="utf-8")
    out = io.StringIO()
    assert scorer.main(argv(paths, existing), out=out) == 2 and "already exists" in out.getvalue()
    assert existing.read_text(encoding="utf-8") == "keep"


def test_errors_name_rows_not_content(tmp_path):
    paths = write_inputs(tmp_path, main_scenario())
    _edit_csv(paths["b"], lambda rows: [dict(rows[0], label="maybe")] + rows[1:])
    text = refused(tmp_path, paths, "unknown label")
    assert "maybe" not in text and "Invented claim" not in text
