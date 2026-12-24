"""The pilot runner: output safety, retries, resume, dry-run. Fake models only."""

from __future__ import annotations

import hashlib
import io
import json
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest

from ai_eval_platform.evaluation.engines.claim_support_judge import ClaimSupportJudge
from ai_eval_platform.evaluation.engines.openai_compatible import OpenAICompatibleChatModel
from ai_eval_platform.evaluation.engines.protocols import EngineResponseError, EngineTransportError
from ai_eval_platform.evaluation.failures import MeasurementFailureKind
from tools.pilot import run_claim_support as runner

FIXTURE = Path(__file__).parent / "fixtures" / "items.jsonl"


def CLOCK():
    return datetime(2026, 12, 23, 9, 0, tzinfo=timezone.utc)


def _claim_ids(prompt):
    data = re.search(r"<<<DATA>>>\n(.*)\n<<<END DATA>>>", prompt, re.S).group(1)
    payload = json.loads(data)
    return [claim["claim_id"] for claim in payload["claims"]], payload


def supported_reply(prompt):
    ids, payload = _claim_ids(prompt)
    quote = payload["context"][0][:12]
    return json.dumps(
        {claim_id: {"reason": "The context states it.", "quote": quote, "verdict": "SUPPORTED"} for claim_id in ids}
    )


class ScriptedModel:
    def __init__(self, script=None, *, model="fake-judge"):
        self.script = dict(script or {})
        self.model = model
        self.provider_host = "judge.invalid:1"
        self.calls = []

    def generate(self, prompt, *, temperature=0.0, max_tokens=None):
        ids, _ = _claim_ids(prompt)
        item = ids[0].split("-")[0]
        self.calls.append(item)
        steps = self.script.get(item)
        if steps:
            step = steps.pop(0)
            if isinstance(step, BaseException):
                raise step
            if isinstance(step, str):
                return step
        return supported_reply(prompt)


def run(args, model=None, sleeps=None, environ=None):
    out = io.StringIO()
    code = runner.main(
        [str(a) for a in args],
        environ=environ or {},
        model_factory=(lambda env: model) if model is not None or environ is None else None,
        sleep=(sleeps.append if sleeps is not None else (lambda s: None)),
        clock=CLOCK,
        out=out,
    )
    return code, out.getvalue()


def records(path):
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines()]


def copy_items(tmp_path, mutate=None):
    lines = FIXTURE.read_text(encoding="utf-8").splitlines()
    if mutate is not None:
        lines = mutate(lines)
    target = tmp_path / "items.jsonl"
    target.write_text("".join(line + "\n" for line in lines), encoding="utf-8", newline="\n")
    return target


def test_a_full_run_writes_a_header_and_one_record_per_item(tmp_path):
    output = tmp_path / "out.jsonl"
    model = ScriptedModel()
    code, text = run([FIXTURE, output], model)

    assert code == 0
    header, *items = records(output)
    manifest = ClaimSupportJudge(model).manifest
    assert header["record"] == "header"
    assert header["manifest"] == manifest.canonical_payload()
    assert header["manifest_hash"] == manifest.manifest_hash
    assert header["input_sha256"] == hashlib.sha256(FIXTURE.read_bytes()).hexdigest()
    assert header["item_count"] == 3
    assert header["started_at"] == "2026-12-23T09:00:00+00:00"
    assert header["max_attempts"] == runner.MAX_ATTEMPTS
    assert [r["item_id"] for r in items] == ["T1", "T2", "T3"]
    first = items[0]
    assert first["status"] == "judged"
    assert [j["claim_id"] for j in first["judgments"]] == ["T1-c1", "T1-c2"]
    assert {j["verdict"] for j in first["judgments"]} == {"SUPPORTED"}
    assert all(j["quote_found"] is True for j in first["judgments"])
    assert first["context_state"] == "PRESENT"
    assert first["truncation"]["truncated"] is False
    assert json.loads(first["raw_reply"])["T1-c1"]["verdict"] == "SUPPORTED"
    assert first["attempts"] == [{"attempt": 1, "outcome": "ok"}]
    assert first["claims"][0] == {
        "claim_id": "T1-c1",
        "text_sha256": hashlib.sha256("The Lumen Tower opened in 2003.".encode()).hexdigest(),
    }
    assert items[2]["judgments"][0]["quote_found"] is True


def test_the_terminal_shows_only_progress_errors_and_the_output_path(tmp_path):
    output = tmp_path / "out.jsonl"
    model = ScriptedModel({"T2": ["not json"]})
    _, text = run([FIXTURE, output], model)

    lines = text.splitlines()
    assert lines[:3] == ["progress 1/3 errors 0", "progress 2/3 errors 1", "progress 3/3 errors 1"]
    assert lines[3:] == ["done: 3/3 items, errors in this run 1", f"output: {output}"]
    for forbidden in ("Lumen", "Orel", "SUPPORTED", "T1", "T2", "\u0645"):
        assert forbidden not in text


def test_an_output_inside_the_project_is_refused():
    target = runner.PROJECT_ROOT / "pilot_output_must_not_exist.jsonl"
    code, text = run([FIXTURE, target], ScriptedModel())
    assert code == 2
    assert "outside the project" in text
    assert not target.exists()


def test_an_existing_output_without_resume_is_refused_and_left_untouched(tmp_path):
    output = tmp_path / "out.jsonl"
    output.write_text("keep\n", encoding="utf-8")
    model = ScriptedModel()
    code, text = run([FIXTURE, output], model)
    assert code == 2 and "already exists" in text
    assert output.read_text(encoding="utf-8") == "keep\n"
    assert model.calls == []


def test_resume_needs_an_existing_output(tmp_path):
    code, text = run([FIXTURE, tmp_path / "missing.jsonl", "--resume"], ScriptedModel())
    assert code == 2 and "existing output" in text


def test_transport_failures_are_retried_a_fixed_number_of_times_and_recorded(tmp_path):
    output = tmp_path / "out.jsonl"
    sleeps = []
    model = ScriptedModel({"T1": [EngineTransportError("down"), EngineTransportError("slow", failure_kind=MeasurementFailureKind.TIMEOUT)]})
    run([FIXTURE, output], model, sleeps)

    first = records(output)[1]
    assert first["status"] == "judged"
    assert first["attempts"] == [
        {"attempt": 1, "outcome": "provider_error", "error_type": "EngineTransportError"},
        {"attempt": 2, "outcome": "timeout", "error_type": "EngineTransportError"},
        {"attempt": 3, "outcome": "ok"},
    ]
    assert sleeps == [runner.RETRY_DELAY_SECONDS, runner.RETRY_DELAY_SECONDS]
    assert model.calls.count("T1") == 3


def test_exhausted_retries_are_an_error_record(tmp_path):
    output = tmp_path / "out.jsonl"
    model = ScriptedModel(
        {"T2": [EngineTransportError("slow", failure_kind=MeasurementFailureKind.TIMEOUT) for _ in range(runner.MAX_ATTEMPTS)]}
    )
    _, text = run([FIXTURE, output], model)

    second = records(output)[2]
    assert second["status"] == "error"
    assert second["failure_kind"] == "timeout"
    assert len(second["attempts"]) == runner.MAX_ATTEMPTS
    assert model.calls.count("T2") == runner.MAX_ATTEMPTS
    assert "message" not in second


@pytest.mark.parametrize(
    "step",
    ['{"T1-c1": {"verdict": "supported", "quote": "x"}}', "Sure! SUPPORTED", EngineResponseError("empty message")],
)
def test_an_unreadable_reply_is_never_retried(tmp_path, step):
    output = tmp_path / "out.jsonl"
    model = ScriptedModel({"T1": [step]})
    run([FIXTURE, output], model)

    first = records(output)[1]
    assert model.calls.count("T1") == 1
    assert first["status"] == "error"
    assert first["failure_kind"] == "invalid_output"
    assert len(first["attempts"]) == 1
    if isinstance(step, str):
        assert first["raw_reply"] == step
        assert first["error_type"] == "ClaimSupportJudgeError"


def test_resume_repeats_only_items_without_a_verdict_or_unreadable_reply(tmp_path):
    output = tmp_path / "out.jsonl"
    transport = [EngineTransportError("down") for _ in range(runner.MAX_ATTEMPTS)]
    run([FIXTURE, output], ScriptedModel({"T1": ["garbage"], "T2": transport}))

    model = ScriptedModel()
    code, text = run([FIXTURE, output, "--resume"], model)

    assert code == 0
    assert model.calls == ["T2"]
    lines = records(output)
    assert [r["record"] for r in lines] == ["header", "item", "item", "item", "resume", "item"]
    assert lines[-1]["item_id"] == "T2" and lines[-1]["status"] == "judged"

    again = ScriptedModel()
    run([FIXTURE, output, "--resume"], again)
    assert again.calls == []


def test_resume_refuses_a_different_input(tmp_path):
    output = tmp_path / "out.jsonl"
    items = copy_items(tmp_path)
    run([items, output], ScriptedModel())
    before = output.read_bytes()
    changed = copy_items(tmp_path, lambda lines: lines[:2])
    model = ScriptedModel()
    code, text = run([changed, output, "--resume"], model)
    assert code == 2 and "different input hash" in text
    assert model.calls == [] and output.read_bytes() == before


def test_resume_refuses_a_different_manifest(tmp_path):
    output = tmp_path / "out.jsonl"
    run([FIXTURE, output], ScriptedModel())
    before = output.read_bytes()
    model = ScriptedModel(model="other-judge")
    code, text = run([FIXTURE, output, "--resume"], model)
    assert code == 2 and "different manifest hash" in text
    assert model.calls == [] and output.read_bytes() == before


def test_resume_refuses_an_incomplete_last_record(tmp_path):
    output = tmp_path / "out.jsonl"
    run([FIXTURE, output], ScriptedModel({"T3": [EngineTransportError("x")] * runner.MAX_ATTEMPTS}))
    output.write_bytes(output.read_bytes()[:-5])
    code, text = run([FIXTURE, output, "--resume"], ScriptedModel())
    assert code == 2 and "incomplete" in text


def test_an_unexpected_model_failure_stops_the_run_and_keeps_finished_records(tmp_path):
    output = tmp_path / "out.jsonl"
    code, text = run([FIXTURE, output], ScriptedModel({"T2": [RuntimeError("secret detail")]}))
    assert code == 1
    assert "secret detail" not in text
    assert [r.get("item_id") for r in records(output)] == [None, "T1"]

    model = ScriptedModel()
    assert run([FIXTURE, output, "--resume"], model)[0] == 0
    assert model.calls == ["T2", "T3"]


def test_dry_run_validates_without_calling_the_model_or_writing(tmp_path):
    output = tmp_path / "out.jsonl"
    model = ScriptedModel()
    code, text = run([FIXTURE, output, "--dry-run"], model)
    assert code == 0 and text.splitlines()[-1] == "dry-run: PASS"
    assert model.calls == [] and not output.exists()


def test_dry_run_passes_without_a_configured_model(tmp_path):
    code, text = run([FIXTURE, tmp_path / "out.jsonl", "--dry-run"], environ={})
    assert code == 0 and "not configured" in text and text.splitlines()[-1] == "dry-run: PASS"


def test_a_real_run_needs_a_configured_model(tmp_path):
    output = tmp_path / "out.jsonl"
    code, text = run([FIXTURE, output], environ={})
    assert code == 2 and "not configured" in text and not output.exists()


def _empty_claims(lines):
    record = json.loads(lines[1])
    record["claims"] = []
    return [lines[0], json.dumps(record), lines[2]]


def _extra_field(lines):
    record = json.loads(lines[0])
    record["context"] = "x"
    return [json.dumps(record)] + lines[1:]


INVALID_INPUTS = {
    "duplicate item": lambda lines: lines + [lines[0]],
    "no claims": _empty_claims,
    "extra field": _extra_field,
    "blank line": lambda lines: [lines[0], "", lines[1]],
    "not json": lambda lines: lines + ["{"],
}


@pytest.mark.parametrize("mutate", INVALID_INPUTS.values(), ids=INVALID_INPUTS.keys())
def test_dry_run_fails_on_invalid_input_and_never_calls_the_model(tmp_path, mutate):
    model = ScriptedModel()
    code, text = run([copy_items(tmp_path, mutate), tmp_path / "out.jsonl", "--dry-run"], model)
    assert code == 2 and text.splitlines()[-1] == "dry-run: FAIL"
    assert model.calls == []
    assert "Lumen" not in text and "Orel" not in text


def test_an_input_without_a_final_newline_or_with_a_bom_is_refused(tmp_path):
    raw = FIXTURE.read_bytes()
    for data in (raw[:-1], b"\xef\xbb\xbf" + raw):
        target = tmp_path / "items.jsonl"
        target.write_bytes(data)
        assert run([target, tmp_path / "out.jsonl", "--dry-run"], ScriptedModel())[0] == 2


def test_the_api_key_is_never_printed_or_stored(tmp_path, monkeypatch):
    secret = "sk-pilot-test-0123456789"
    environ = {
        "AI_EVAL_LLM_BASE_URL": "http://judge.invalid:9/v1",
        "AI_EVAL_JUDGE_MODEL": "fake-judge",
        "AI_EVAL_LLM_API_KEY": secret,
    }
    monkeypatch.setattr(OpenAICompatibleChatModel, "generate", lambda self, prompt, **kw: supported_reply(prompt))
    output = tmp_path / "out.jsonl"

    dry = io.StringIO()
    assert runner.main([str(FIXTURE), str(output), "--dry-run"], environ=environ, out=dry) == 0
    real = io.StringIO()
    assert runner.main([str(FIXTURE), str(output)], environ=environ, out=real, clock=CLOCK) == 0

    assert secret not in dry.getvalue() + real.getvalue()
    assert secret not in output.read_text(encoding="utf-8")
    assert records(output)[0]["manifest"]["provider_host"] == "judge.invalid:9"


class FakeClock:
    def __init__(self):
        self.now = 1000.0
        self.sleeps = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def rate_limited(retry_after=None):
    error = EngineTransportError("HTTP 429")
    error.status_code = 429
    error.retry_after = retry_after
    return error


class FinishModel(ScriptedModel):
    def __init__(self, script=None, finish=None, **kwargs):
        super().__init__(script, **kwargs)
        self.finish = dict(finish or {})
        self.last_finish_reason = None

    def generate(self, prompt, *, temperature=0.0, max_tokens=None):
        ids, _ = _claim_ids(prompt)
        self.last_finish_reason = self.finish.get(ids[0].split("-")[0])
        self.max_tokens_seen = max_tokens
        return super().generate(prompt, temperature=temperature, max_tokens=max_tokens)


def run_paced(args, model, clock):
    out = io.StringIO()
    code = runner.main(
        [str(a) for a in args],
        environ={},
        model_factory=lambda env: model,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        clock=CLOCK,
        out=out,
    )
    return code, out.getvalue()


def test_crlf_line_endings_are_accepted_and_the_hash_is_of_the_raw_bytes(tmp_path):
    crlf = tmp_path / "items_crlf.jsonl"
    crlf.write_bytes(FIXTURE.read_bytes().replace(b"\n", b"\r\n"))
    output = tmp_path / "out.jsonl"
    code, _ = run([crlf, output], ScriptedModel())

    assert code == 0
    header, *items = records(output)
    assert header["input_sha256"] == hashlib.sha256(crlf.read_bytes()).hexdigest()
    assert header["input_sha256"] != hashlib.sha256(FIXTURE.read_bytes()).hexdigest()
    assert [r["item_id"] for r in items] == ["T1", "T2", "T3"]
    assert run([crlf, tmp_path / "dry.jsonl", "--dry-run"], ScriptedModel())[1].splitlines()[-1] == "dry-run: PASS"


def test_a_carriage_return_inside_a_line_is_refused(tmp_path):
    lines = FIXTURE.read_bytes().split(b"\n")
    lines[0] = lines[0][:20] + b"\r" + lines[0][20:]
    for data in (b"\n".join(lines), b"\r\n".join(lines[:-1]) + b"\r\n"):
        target = tmp_path / "items.jsonl"
        target.write_bytes(data)
        code, text = run([target, tmp_path / "out.jsonl", "--dry-run"], ScriptedModel())
        assert code == 2 and "carriage return" in text


def test_mixed_line_endings_are_refused(tmp_path):
    lines = FIXTURE.read_bytes().split(b"\n")
    target = tmp_path / "items.jsonl"
    target.write_bytes(lines[0] + b"\r\n" + lines[1] + b"\n" + lines[2] + b"\r\n")
    code, text = run([target, tmp_path / "out.jsonl", "--dry-run"], ScriptedModel())
    assert code == 2 and "line endings" in text


def test_requests_are_paced_by_requests_per_minute(tmp_path):
    clock = FakeClock()
    model = ScriptedModel()
    code, _ = run_paced([FIXTURE, tmp_path / "out.jsonl", "--requests-per-minute", "30"], model, clock)
    assert code == 0
    assert model.calls == ["T1", "T2", "T3"]
    assert clock.sleeps == [pytest.approx(2.0), pytest.approx(2.0)]


def test_max_requests_stops_cleanly_and_resume_continues(tmp_path):
    output = tmp_path / "out.jsonl"
    clock = FakeClock()
    model = ScriptedModel()
    code, text = run_paced([FIXTURE, output, "--max-requests", "2"], model, clock)

    assert code == runner.EXIT_STOPPED
    assert model.calls == ["T1", "T2"]
    assert [r.get("item_id") for r in records(output)] == [None, "T1", "T2"]
    assert "--resume" in text and f"output: {output}" in text

    again = ScriptedModel()
    code, _ = run_paced([FIXTURE, output, "--resume", "--max-requests", "5"], again, FakeClock())
    assert code == 0 and again.calls == ["T3"]


def test_every_attempt_counts_against_max_requests(tmp_path):
    output = tmp_path / "out.jsonl"
    model = ScriptedModel({"T1": [EngineTransportError("down")]})
    code, _ = run_paced([FIXTURE, output, "--max-requests", "2"], model, FakeClock())
    assert code == runner.EXIT_STOPPED
    assert model.calls == ["T1", "T1"]
    assert [r.get("item_id") for r in records(output)] == [None, "T1"]


def test_a_429_respects_retry_after_and_records_the_attempt(tmp_path):
    output = tmp_path / "out.jsonl"
    clock = FakeClock()
    model = ScriptedModel({"T1": [rate_limited("3")]})
    code, _ = run_paced([FIXTURE, output], model, clock)

    assert code == 0
    first = records(output)[1]
    assert first["status"] == "judged"
    assert first["attempts"][0] == {"attempt": 1, "outcome": "rate_limited", "error_type": "EngineTransportError", "retry_after_seconds": 3.0}
    assert clock.sleeps == [3.0]


def test_a_429_without_retry_after_waits_the_fixed_default(tmp_path):
    clock = FakeClock()
    run_paced([FIXTURE, tmp_path / "out.jsonl"], ScriptedModel({"T1": [rate_limited(None)]}), clock)
    assert clock.sleeps == [runner.RATE_LIMIT_DEFAULT_WAIT_SECONDS]


def test_a_429_with_an_http_date_retry_after_is_respected(tmp_path):
    clock = FakeClock()
    run_paced([FIXTURE, tmp_path / "out.jsonl"], ScriptedModel({"T1": [rate_limited("Wed, 23 Dec 2026 09:00:45 GMT")]}), clock)
    assert clock.sleeps == [45.0]


def test_a_429_asking_for_more_than_the_maximum_wait_stops_cleanly(tmp_path):
    output = tmp_path / "out.jsonl"
    clock = FakeClock()
    too_long = str(int(runner.RATE_LIMIT_MAX_WAIT_SECONDS) + 1)
    code, text = run_paced([FIXTURE, output], ScriptedModel({"T2": [rate_limited(too_long)]}), clock)

    assert code == runner.EXIT_STOPPED
    assert [r.get("item_id") for r in records(output)] == [None, "T1"]
    assert clock.sleeps == []
    assert "--resume" in text


def test_repeated_429_stops_cleanly_and_leaves_the_item_without_a_result(tmp_path):
    output = tmp_path / "out.jsonl"
    clock = FakeClock()
    script = {"T2": [rate_limited("1") for _ in range(runner.RATE_LIMIT_MAX_ATTEMPTS)]}
    model = ScriptedModel(script)
    code, _ = run_paced([FIXTURE, output], model, clock)

    assert code == runner.EXIT_STOPPED
    assert model.calls.count("T2") == runner.RATE_LIMIT_MAX_ATTEMPTS
    assert [r.get("item_id") for r in records(output)] == [None, "T1"]
    assert clock.sleeps == [1.0] * (runner.RATE_LIMIT_MAX_ATTEMPTS - 1)

    again = ScriptedModel()
    assert run_paced([FIXTURE, output, "--resume"], again, FakeClock())[0] == 0
    assert again.calls == ["T2", "T3"]


@pytest.mark.parametrize(
    "value",
    ["Mon, 23 Dec 2026 08:59:00 GMT", "-5", "soon", ""],
)
def test_retry_after_parsing(value):
    expected = {"Mon, 23 Dec 2026 08:59:00 GMT": 0.0}.get(value)
    assert runner.retry_after_seconds(value, CLOCK()) == expected


def test_the_max_token_settings_are_passed_to_the_engine_and_the_manifest(tmp_path):
    output = tmp_path / "out.jsonl"
    model = FinishModel()
    args = [FIXTURE, output, "--max-tokens-base", "16", "--max-tokens-per-claim", "100", "--max-tokens-limit", "4000"]
    assert run(args, model)[0] == 0

    header = records(output)[0]
    decoding = header["manifest"]["decoding"]
    assert (decoding["max_tokens_base"], decoding["max_tokens_per_claim"], decoding["max_tokens_limit"]) == (16, 100, 4000)
    assert header["manifest_hash"] == ClaimSupportJudge(model, max_tokens_base=16, max_tokens_per_claim=100, max_tokens_limit=4000).manifest.manifest_hash
    assert model.max_tokens_seen == 16 + 100 * 2

    code, text = run([FIXTURE, output, "--resume"], ScriptedModel())
    assert code == 2 and "different manifest hash" in text


def test_the_engine_defaults_are_kept_without_flags(tmp_path):
    output = tmp_path / "out.jsonl"
    run([FIXTURE, output], ScriptedModel())
    decoding = records(output)[0]["manifest"]["decoding"]
    assert decoding["max_tokens_base"] == 32 and decoding["max_tokens_per_claim"] == 256 and decoding["max_tokens_limit"] == 8192


@pytest.mark.parametrize(
    "flags",
    [
        ["--max-tokens-per-claim", "500"],
        ["--max-tokens-limit", "0"],
        ["--max-tokens-base", "-1"],
        ["--requests-per-minute", "0"],
        ["--max-requests", "0"],
        ["--limit-items", "0"],
    ],
)
def test_invalid_limits_are_refused_before_any_call(tmp_path, flags):
    model = ScriptedModel()
    code, _ = run([FIXTURE, tmp_path / "out.jsonl", *flags], model)
    assert code == 2 and model.calls == []
    assert not (tmp_path / "out.jsonl").exists()


def test_finish_reason_length_is_recorded_with_the_item(tmp_path):
    output = tmp_path / "out.jsonl"
    model = FinishModel({"T2": ['{"T2-c1": {"verdict": "SUPP']}, finish={"T1": "stop", "T2": "length"})
    run([FIXTURE, output], model)
    _, first, second, third = records(output)
    assert first["finish_reason"] == "stop"
    assert (second["status"], second["failure_kind"], second["finish_reason"]) == ("error", "invalid_output", "length")
    assert third["finish_reason"] is None


def test_limit_items_judges_only_the_first_items(tmp_path):
    output = tmp_path / "out.jsonl"
    model = ScriptedModel()
    code, text = run([FIXTURE, output, "--limit-items", "1"], model)
    assert code == 0 and model.calls == ["T1"]
    header, *items = records(output)
    assert header["item_count"] == 3 and [r["item_id"] for r in items] == ["T1"]

    again = ScriptedModel()
    run([FIXTURE, output, "--resume"], again)
    assert again.calls == ["T2", "T3"]


def test_the_reason_and_the_verdict_position_are_stored(tmp_path):
    output = tmp_path / "out.jsonl"
    verdict_first = json.dumps(
        {
            "T1-c1": {"verdict": "SUPPORTED", "reason": "Stated directly.", "quote": "The Lumen"},
            "T1-c2": {"reason": "41 floors are stated.", "quote": "41 floors", "verdict": "SUPPORTED"},
        }
    )
    run([FIXTURE, output], ScriptedModel({"T1": [verdict_first]}))
    _, first, second, _ = records(output)

    assert [j["reason"] for j in first["judgments"]] == ["Stated directly.", "41 floors are stated."]
    assert [j["verdict_last"] for j in first["judgments"]] == [False, True]
    assert first["verdict_last"] is False
    assert second["verdict_last"] is True
    assert second["judgments"][0]["reason"] == "The context states it."


def test_the_context_flags_are_passed_to_the_engine_and_the_manifest(tmp_path):
    output = tmp_path / "out.jsonl"
    assert run([FIXTURE, output, "--max-context-chars", "24000", "--max-context-items", "3"], ScriptedModel())[0] == 0
    header = records(output)[0]
    preprocessing = header["manifest"]["preprocessing"]
    assert (preprocessing["max_context_chars"], preprocessing["max_context_items"]) == (24000, 3)
    assert header["manifest_hash"] == ClaimSupportJudge(ScriptedModel(), max_context_chars=24000, max_context_items=3).manifest.manifest_hash
    code, text = run([FIXTURE, output, "--resume"], ScriptedModel())
    assert code == 2 and "different manifest hash" in text


@pytest.mark.parametrize("flags", [["--max-context-chars", "0"], ["--max-context-items", "-1"]])
def test_invalid_context_limits_are_refused(tmp_path, flags):
    model = ScriptedModel()
    assert run([FIXTURE, tmp_path / "out.jsonl", *flags], model)[0] == 2
    assert model.calls == []


def test_require_full_context_refuses_truncation_naming_the_items(tmp_path):
    output = tmp_path / "out.jsonl"
    model = ScriptedModel()
    code, text = run([FIXTURE, output, "--require-full-context", "--max-context-chars", "55"], model)
    assert code == 2
    assert model.calls == [] and not output.exists()
    assert "T1" in text and "T2" not in text and "T3" not in text
    assert "Lumen" not in text


def test_require_full_context_passes_when_nothing_is_cut(tmp_path):
    model = ScriptedModel()
    assert run([FIXTURE, tmp_path / "out.jsonl", "--require-full-context"], model)[0] == 0
    assert model.calls == ["T1", "T2", "T3"]
    code, text = run([FIXTURE, tmp_path / "dry.jsonl", "--require-full-context", "--max-context-chars", "55", "--dry-run"], ScriptedModel())
    assert code == 2 and text.splitlines()[-1] == "dry-run: FAIL"


def test_require_full_context_uses_the_engines_own_rule(tmp_path, monkeypatch):
    real = ClaimSupportJudge.truncation_for

    def pretend_t2_is_cut(self, *, answer, context):
        state, report = real(self, answer=answer, context=context)
        if answer == "Three times a day.":
            from dataclasses import replace

            report = replace(report, truncated=True)
        return state, report

    monkeypatch.setattr(ClaimSupportJudge, "truncation_for", pretend_t2_is_cut)
    code, text = run([FIXTURE, tmp_path / "out.jsonl", "--require-full-context"], ScriptedModel())
    assert code == 2 and "T2" in text and "T1" not in text


class PromptRecorder(ScriptedModel):
    def __init__(self):
        super().__init__()
        self.prompts = []

    def generate(self, prompt, *, temperature=0.0, max_tokens=None):
        self.prompts.append(prompt)
        return super().generate(prompt, temperature=temperature, max_tokens=max_tokens)


def test_the_runner_defaults_to_prompt_version_three(tmp_path):
    output = tmp_path / "out.jsonl"
    model = PromptRecorder()
    assert run([FIXTURE, output], model)[0] == 0
    header = records(output)[0]
    assert header["manifest"]["implementation_version"] == "claim_support/3"
    assert all("Closed lists:" not in prompt for prompt in model.prompts)


def test_prompt_version_four_is_passed_to_the_engine(tmp_path):
    output = tmp_path / "out.jsonl"
    model = PromptRecorder()
    assert run([FIXTURE, output, "--prompt-version", "4"], model)[0] == 0
    header = records(output)[0]
    assert header["manifest"]["implementation_version"] == "claim_support/4"
    assert header["manifest_hash"] == ClaimSupportJudge(ScriptedModel(), prompt_version=4).manifest.manifest_hash
    assert all("Closed lists:" in prompt for prompt in model.prompts)
    code, text = run([FIXTURE, output, "--resume"], ScriptedModel())
    assert code == 2 and "different manifest hash" in text


@pytest.mark.parametrize("value", ["5", "2", "three"])
def test_an_unknown_prompt_version_is_refused_before_any_call(tmp_path, value):
    model = ScriptedModel()
    code, text = run([FIXTURE, tmp_path / "out.jsonl", "--prompt-version", value], model)
    assert code == 2 and model.calls == []
    assert "prompt-version" in text
