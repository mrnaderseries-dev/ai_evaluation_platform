"""The smoke comparison tool: confusion table, differing claims, refusal of pilot-input outputs."""

from __future__ import annotations

import csv
import io
import json
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest

from tools.pilot import compare_smoke
from tools.pilot import run_claim_support as runner

FIXTURE = Path(__file__).parent / "fixtures" / "items.jsonl"
COLUMNS = ["item_id", "claim_id", "expected_label", "reason"]


class VerdictModel:
    def __init__(self, verdicts, unreadable=()):
        self.verdicts = verdicts
        self.unreadable = set(unreadable)
        self.model = "fake"

    def generate(self, prompt, *, temperature=0.0, max_tokens=None):
        payload = json.loads(re.search(r"<<<DATA>>>\n(.*)\n<<<END DATA>>>", prompt, re.S).group(1))
        ids = [claim["claim_id"] for claim in payload["claims"]]
        if ids[0].split("-")[0] in self.unreadable:
            return "not json"
        reply = {}
        for claim_id in ids:
            verdict = self.verdicts[claim_id]
            quote = "" if verdict == "NOT_SUPPORTED" else payload["context"][0][:8]
            reply[claim_id] = {"reason": "Checked.", "quote": quote, "verdict": verdict}
        return json.dumps(reply)


JUDGED = {"T1-c1": "SUPPORTED", "T1-c2": "NOT_SUPPORTED", "T2-c1": "CONTRADICTED", "T3-c1": "SUPPORTED", "T3-c2": "AMBIGUOUS"}
EXPECTED = {"T1-c1": "SUPPORTED", "T1-c2": "SUPPORTED", "T2-c1": "CONTRADICTED", "T3-c1": "SUPPORTED", "T3-c2": "NOT_SUPPORTED"}


def runner_output(tmp_path, items=FIXTURE, unreadable=()):
    output = tmp_path / "smoke_out.jsonl"
    code = runner.main(
        [str(items), str(output)],
        environ={},
        model_factory=lambda env: VerdictModel(JUDGED, unreadable),
        sleep=lambda s: None,
        clock=lambda: datetime(2026, 12, 23, tzinfo=timezone.utc),
        out=io.StringIO(),
    )
    assert code == 0
    return output


def expected_file(tmp_path, expected=EXPECTED, *, columns=COLUMNS, bom=False, extra_rows=()):
    rows = [
        {"item_id": key.split("-")[0], "claim_id": key, "expected_label": label, "reason": "Invented expectation."}
        for key, label in expected.items()
    ]
    rows.extend(extra_rows)
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=columns, lineterminator="\n", extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow(row)
    path = tmp_path / "expected.csv"
    path.write_bytes(("\ufeff" if bom else "").encode() + buffer.getvalue().encode("utf-8"))
    return path


def pilot_stand_in(tmp_path, content=b"not the smoke input\n"):
    path = tmp_path / "pilot_items_stand_in.jsonl"
    path.write_bytes(content)
    return path


def eval_stand_in(tmp_path, content=b"not the smoke input either\n"):
    path = tmp_path / "items_eval_stand_in.jsonl"
    path.write_bytes(content)
    return path


def compare(output, expected, pilot, eval_items=None):
    out = io.StringIO()
    eval_path = eval_items if eval_items is not None else eval_stand_in(Path(pilot).parent)
    code = compare_smoke.main(
        [str(output), str(expected), "--pilot-items", str(pilot), "--eval-items", str(eval_path)], out=out
    )
    return code, out.getvalue()


def test_the_confusion_table_and_the_differing_claims(tmp_path):
    code, text = compare(runner_output(tmp_path), expected_file(tmp_path), pilot_stand_in(tmp_path))
    assert code == 0
    table = compare_smoke.confusion(
        {key: label for key, label in EXPECTED.items()}, {key: verdict for key, verdict in JUDGED.items()}
    )
    assert table[("SUPPORTED", "SUPPORTED")] == 2
    assert table[("SUPPORTED", "NOT_SUPPORTED")] == 1
    assert table[("CONTRADICTED", "CONTRADICTED")] == 1
    assert table[("NOT_SUPPORTED", "AMBIGUOUS")] == 1
    assert "claims 5, equal 3, different 2" in text
    assert "T1/T1-c2: expected SUPPORTED, judge NOT_SUPPORTED" in text
    assert "T3/T3-c2: expected NOT_SUPPORTED, judge AMBIGUOUS" in text
    assert "T1/T1-c1" not in text
    assert "never counts as validation" in text


def test_an_unreadable_reply_is_its_own_column(tmp_path):
    code, text = compare(runner_output(tmp_path, unreadable={"T2"}), expected_file(tmp_path), pilot_stand_in(tmp_path))
    assert code == 0
    assert "T2/T2-c1: expected CONTRADICTED, judge UNREADABLE" in text


def test_a_bom_is_accepted(tmp_path):
    assert compare(runner_output(tmp_path), expected_file(tmp_path, bom=True), pilot_stand_in(tmp_path))[0] == 0


def test_an_output_of_the_pilot_items_is_refused(tmp_path):
    output = runner_output(tmp_path)
    same_as_input = pilot_stand_in(tmp_path, FIXTURE.read_bytes())
    code, text = compare(output, expected_file(tmp_path), same_as_input)
    assert code == 2
    assert "pilot items" in text
    assert "T1" not in text


def test_a_missing_pilot_items_file_is_refused(tmp_path):
    code, text = compare(runner_output(tmp_path), expected_file(tmp_path), tmp_path / "absent.jsonl")
    assert code == 2 and "cannot be read" in text


def test_the_default_pilot_items_path_is_the_live_pilot_file():
    assert compare_smoke.DEFAULT_PILOT_ITEMS.as_posix().endswith("Users/user/r10-pilot/items.jsonl")


@pytest.mark.parametrize(
    ("expected", "fragment"),
    [
        ({k: v for k, v in EXPECTED.items() if k != "T3-c2"}, "claims differ"),
        (dict(EXPECTED, **{"T3-c9": "SUPPORTED"}), "claims differ"),
        (dict(EXPECTED, **{"T1-c1": "supported"}), "mixes the judge and the human vocabulary"),
        (dict(EXPECTED, **{"T1-c1": ""}), "unknown expected_label"),
    ],
)
def test_refusals_on_the_expected_file(tmp_path, expected, fragment):
    code, text = compare(runner_output(tmp_path), expected_file(tmp_path, expected), pilot_stand_in(tmp_path))
    assert code == 2 and fragment in text


def test_refuses_a_wrong_header_a_duplicate_row_or_an_empty_reason(tmp_path):
    output = runner_output(tmp_path)
    pilot = pilot_stand_in(tmp_path)
    assert compare(output, expected_file(tmp_path, columns=["item_id", "claim_id", "expected_label"]), pilot)[0] == 2
    duplicate = {"item_id": "T1", "claim_id": "T1-c1", "expected_label": "SUPPORTED", "reason": "again"}
    assert "repeats" in compare(output, expected_file(tmp_path, extra_rows=[duplicate]), pilot)[1]
    path = expected_file(tmp_path)
    path.write_text(path.read_text(encoding="utf-8").replace("Invented expectation.", "", 1), encoding="utf-8")
    assert "empty reason" in compare(output, path, pilot)[1]


def test_refuses_an_incomplete_runner_output(tmp_path):
    output = runner_output(tmp_path)
    lines = output.read_text(encoding="utf-8").splitlines()
    output.write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8", newline="\n")
    code, text = compare(output, expected_file(tmp_path), pilot_stand_in(tmp_path))
    assert code == 2 and "claims differ" in text


def test_refuses_an_unresolved_transport_failure(tmp_path):
    output = runner_output(tmp_path)
    lines = output.read_text(encoding="utf-8").splitlines()
    record = json.loads(lines[1])
    for key in ("judgments", "context_state", "raw_reply"):
        record.pop(key)
    record.update(status="error", failure_kind="timeout")
    lines[1] = json.dumps(record)
    output.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    code, text = compare(output, expected_file(tmp_path), pilot_stand_in(tmp_path))
    assert code == 2 and "transport failure" in text


def test_an_output_of_the_external_evaluation_set_is_refused(tmp_path):
    output = runner_output(tmp_path)
    same_as_input = eval_stand_in(tmp_path, FIXTURE.read_bytes())
    code, text = compare(output, expected_file(tmp_path), pilot_stand_in(tmp_path), same_as_input)
    assert code == 2
    assert "evaluation set" in text
    assert "T1" not in text


def test_a_missing_evaluation_set_file_is_refused(tmp_path):
    code, text = compare(runner_output(tmp_path), expected_file(tmp_path), pilot_stand_in(tmp_path), tmp_path / "absent.jsonl")
    assert code == 2 and "cannot be read" in text


def test_the_default_evaluation_set_path():
    assert compare_smoke.DEFAULT_EVAL_ITEMS.as_posix().endswith("Users/user/r10-external/items_eval.jsonl")


def test_a_tuning_set_output_is_compared(tmp_path):
    tune = tmp_path / "items_tune.jsonl"
    tune.write_bytes(FIXTURE.read_bytes())
    code, _ = compare(runner_output(tmp_path, items=tune), expected_file(tmp_path), pilot_stand_in(tmp_path))
    assert code == 0


HUMAN_TO_JUDGE = {
    "supported": "SUPPORTED",
    "contradicted": "CONTRADICTED",
    "not_mentioned": "NOT_SUPPORTED",
    "unclear": "AMBIGUOUS",
    "ambiguous": "AMBIGUOUS",
}


def test_the_human_vocabulary_is_mapped_explicitly():
    assert compare_smoke.HUMAN_LABELS == HUMAN_TO_JUDGE


def test_an_expected_file_in_the_human_vocabulary_is_compared(tmp_path):
    human = {"T1-c1": "supported", "T1-c2": "supported", "T2-c1": "contradicted", "T3-c1": "supported", "T3-c2": "not_mentioned"}
    code, text = compare(runner_output(tmp_path), expected_file(tmp_path, human), pilot_stand_in(tmp_path))
    assert code == 0
    assert "expected labels: human vocabulary" in text
    assert "T1/T1-c2: expected SUPPORTED, judge NOT_SUPPORTED" in text
    assert "T3/T3-c2: expected NOT_SUPPORTED, judge AMBIGUOUS" in text
    assert "claims 5, equal 3, different 2" in text


@pytest.mark.parametrize("label", ["unclear", "ambiguous"])
def test_unclear_and_ambiguous_both_map_to_ambiguous(tmp_path, label):
    human = {"T1-c1": "supported", "T1-c2": "not_mentioned", "T2-c1": "contradicted", "T3-c1": "supported", "T3-c2": label}
    code, text = compare(runner_output(tmp_path), expected_file(tmp_path, human), pilot_stand_in(tmp_path))
    assert code == 0
    assert "claims 5, equal 5, different 0" in text


def test_the_judge_vocabulary_is_reported_as_such(tmp_path):
    code, text = compare(runner_output(tmp_path), expected_file(tmp_path), pilot_stand_in(tmp_path))
    assert code == 0 and "expected labels: judge vocabulary" in text


def test_a_file_mixing_both_vocabularies_is_refused(tmp_path):
    mixed = dict(EXPECTED, **{"T1-c2": "supported"})
    code, text = compare(runner_output(tmp_path), expected_file(tmp_path, mixed), pilot_stand_in(tmp_path))
    assert code == 2 and "mixes the judge and the human vocabulary" in text


@pytest.mark.parametrize("label", ["Supported", "NOT_MENTIONED", "not mentioned", "unsure"])
def test_labels_outside_both_vocabularies_are_refused(tmp_path, label):
    bad = dict(EXPECTED, **{"T1-c1": label})
    code, text = compare(runner_output(tmp_path), expected_file(tmp_path, bad), pilot_stand_in(tmp_path))
    assert code == 2 and "unknown expected_label" in text


def test_the_default_evaluation_files_include_the_conditionalqa_eval_items():
    paths = [path.as_posix() for path in compare_smoke.DEFAULT_EVAL_FILES]
    assert len(paths) == 2
    assert paths[0].endswith("Users/user/r10-external/items_eval.jsonl")
    assert paths[1].endswith("Users/user/r10-external/cqa_items_eval.jsonl")
    assert compare_smoke.DEFAULT_CQA_EVAL_ITEMS == compare_smoke.DEFAULT_EVAL_FILES[1]


def compare_with_eval_files(output, expected, pilot, eval_files):
    out = io.StringIO()
    argv = [str(output), str(expected), "--pilot-items", str(pilot)]
    for path in eval_files:
        argv += ["--eval-items", str(path)]
    return compare_smoke.main(argv, out=out), out.getvalue()


def test_an_output_of_the_conditionalqa_evaluation_set_is_refused(tmp_path):
    output = runner_output(tmp_path)
    first = eval_stand_in(tmp_path)
    cqa = tmp_path / "cqa_items_eval_stand_in.jsonl"
    cqa.write_bytes(FIXTURE.read_bytes())
    code, text = compare_with_eval_files(output, expected_file(tmp_path), pilot_stand_in(tmp_path), [cqa, first])
    assert code == 2 and "evaluation set" in text and "T1" not in text


def test_every_evaluation_file_must_be_readable(tmp_path):
    output = runner_output(tmp_path)
    code, text = compare_with_eval_files(
        output, expected_file(tmp_path), pilot_stand_in(tmp_path), [tmp_path / "absent_cqa.jsonl", eval_stand_in(tmp_path)]
    )
    assert code == 2 and "cannot be read" in text


def test_an_output_matching_no_evaluation_file_is_compared(tmp_path):
    output = runner_output(tmp_path)
    cqa = tmp_path / "cqa_items_eval_stand_in.jsonl"
    cqa.write_bytes(b"another invented eval file\n")
    code, _ = compare_with_eval_files(output, expected_file(tmp_path), pilot_stand_in(tmp_path), [eval_stand_in(tmp_path), cqa])
    assert code == 0
