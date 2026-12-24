"""Run ClaimSupportJudge over a pilot items file. See ``docs/evaluation/pilot_tools.md``."""

from __future__ import annotations

import argparse
import email.utils
import hashlib
import json
import os
import re
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TextIO

from ai_eval_platform.evaluation.engines.claim_support_judge import (
    Claim,
    ClaimSupportJudge,
    ClaimSupportJudgeError,
)
from ai_eval_platform.evaluation.engines.openai_compatible import (
    ENV_BASE_URL,
    ENV_JUDGE_MODEL,
    chat_model_from_environment,
)
from ai_eval_platform.evaluation.engines.protocols import (
    EngineConfigurationError,
    EngineError,
    EngineTransportError,
)
from ai_eval_platform.evaluation.failures import MeasurementFailureKind

TOOL_VERSION = "pilot_run_claim_support/3"
MAX_ATTEMPTS = 3
RETRY_DELAY_SECONDS = 10.0
RATE_LIMIT_STATUS = 429
RATE_LIMIT_MAX_ATTEMPTS = 4
RATE_LIMIT_DEFAULT_WAIT_SECONDS = 60.0
RATE_LIMIT_MAX_WAIT_SECONDS = 120.0
RETRYABLE_FAILURE_KINDS = frozenset({MeasurementFailureKind.PROVIDER_ERROR, MeasurementFailureKind.TIMEOUT})
ITEM_FIELDS = frozenset({"item_id", "source_document", "question", "answer", "claims"})
CLAIM_FIELDS = frozenset({"claim_id", "text"})
PROJECT_ROOT = Path(__file__).resolve().parents[2]

EXIT_OK = 0
EXIT_RUNTIME = 1
EXIT_INVALID = 2
EXIT_STOPPED = 3

_SECONDS = re.compile(r"[0-9]+(?:\.[0-9]+)?")


class PilotRunError(ValueError):
    pass


class RunAborted(RuntimeError):
    pass


class StopCleanly(Exception):
    pass


class _ModelNotCalled(Exception):
    pass


class _ValidationModel:
    def generate(self, prompt, *, temperature=0.0, max_tokens=None):
        raise _ModelNotCalled()


@dataclass(frozen=True)
class PilotItem:
    line: int
    item_id: str
    question: str
    answer: str
    claims: tuple[Claim, ...]
    context: tuple[str, ...]


def text_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="surrogatepass")).hexdigest()


def _no_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise PilotRunError("duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(name: str) -> object:
    raise PilotRunError("non-JSON constant")


def strict_json(text: str) -> object:
    try:
        return json.loads(text, object_pairs_hook=_no_duplicates, parse_constant=_reject_constant)
    except PilotRunError:
        raise
    except (ValueError, RecursionError):
        raise PilotRunError("not readable JSON") from None


def jsonl_lines(data: bytes, what: str) -> list[str]:
    if data.startswith(b"\xef\xbb\xbf"):
        raise PilotRunError(f"{what} starts with a byte order mark.")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise PilotRunError(f"{what} is not UTF-8.") from None
    if not text:
        raise PilotRunError(f"{what} is empty.")
    if not text.endswith("\n"):
        raise PilotRunError(f"{what} does not end with a newline; the last record may be incomplete.")
    raw_lines = text[:-1].split("\n")
    crlf = raw_lines[0].endswith("\r")
    lines = []
    for number, line in enumerate(raw_lines, start=1):
        if line.endswith("\r") != crlf:
            raise PilotRunError(f"{what} line {number} mixes line endings with line 1.")
        if crlf:
            line = line[:-1]
        if "\r" in line:
            raise PilotRunError(f"{what} line {number} contains a carriage return inside the line.")
        if not line.strip():
            raise PilotRunError(f"{what} line {number} is empty.")
        lines.append(line)
    return lines


def _text_field(record: Mapping[str, object], name: str, number: int) -> str:
    value = record[name]
    if not isinstance(value, str):
        raise PilotRunError(f"items line {number}: {name} is not text.")
    return value


def load_items(path: Path) -> tuple[tuple[PilotItem, ...], str]:
    try:
        data = path.read_bytes()
    except OSError:
        raise PilotRunError("the input file cannot be read.") from None

    items: list[PilotItem] = []
    seen: set[str] = set()
    for number, line in enumerate(jsonl_lines(data, "the input file"), start=1):
        try:
            record = strict_json(line)
        except PilotRunError as exc:
            raise PilotRunError(f"items line {number}: {exc}.") from None
        if not isinstance(record, dict) or set(record) != ITEM_FIELDS:
            raise PilotRunError(
                f"items line {number} must be an object with exactly {', '.join(sorted(ITEM_FIELDS))}."
            )
        item_id = _text_field(record, "item_id", number)
        if not item_id or item_id != item_id.strip():
            raise PilotRunError(f"items line {number}: item_id is empty or padded.")
        if item_id in seen:
            raise PilotRunError(f"items line {number}: item_id repeats an earlier item.")
        seen.add(item_id)
        raw_claims = record["claims"]
        if not isinstance(raw_claims, list):
            raise PilotRunError(f"items line {number}: claims is not a list.")
        claims = []
        for position, raw in enumerate(raw_claims, start=1):
            if not isinstance(raw, dict) or set(raw) != CLAIM_FIELDS:
                raise PilotRunError(f"items line {number}: claim {position} must have exactly claim_id and text.")
            claims.append(Claim(raw["claim_id"], raw["text"]))
        items.append(
            PilotItem(
                line=number,
                item_id=item_id,
                question=_text_field(record, "question", number),
                answer=_text_field(record, "answer", number),
                claims=tuple(claims),
                context=(_text_field(record, "source_document", number),),
            )
        )

    return tuple(items), hashlib.sha256(data).hexdigest()


def validate_items(
    judge_settings: Mapping[str, object], items: Sequence[PilotItem], *, require_full_context: bool = False
) -> list[str]:
    try:
        judge = ClaimSupportJudge(_ValidationModel(), **judge_settings)
    except ValueError as exc:
        raise PilotRunError(
            f"the engine settings are invalid ({exc}); check --max-tokens-base, --max-tokens-per-claim, "
            "--max-tokens-limit, --max-context-chars, --max-context-items and --prompt-version."
        ) from None
    problems = []
    truncated = []
    for item in items:
        try:
            judge.judge(question=item.question, answer=item.answer, claims=item.claims, context=item.context)
        except _ModelNotCalled:
            if require_full_context and judge.truncation_for(answer=item.answer, context=item.context)[1].truncated:
                truncated.append(item.item_id)
            continue
        except ClaimSupportJudgeError as exc:
            problems.append(f"items line {item.line}: {exc}")
    if truncated:
        problems.append(
            f"--require-full-context: {len(truncated)} items would be truncated by the engine: {', '.join(truncated)}."
        )
    return problems


def check_output_path(output: Path, input_path: Path, *, resume: bool) -> None:
    resolved = output.resolve()
    if resolved == PROJECT_ROOT or PROJECT_ROOT in resolved.parents:
        raise PilotRunError("the output path must be outside the project.")
    if resolved == input_path.resolve():
        raise PilotRunError("the output path must not be the input file.")
    if not resolved.parent.is_dir():
        raise PilotRunError("the output directory does not exist.")
    if resume:
        if not resolved.is_file():
            raise PilotRunError("--resume needs an existing output file.")
    elif output.exists() or output.is_symlink():
        raise PilotRunError("the output file already exists; pass --resume to continue it.")


def claim_digests(item: PilotItem) -> list[dict[str, str]]:
    return [{"claim_id": claim.claim_id, "text_sha256": text_sha256(claim.text)} for claim in item.claims]


def is_terminal(record: Mapping[str, object]) -> bool:
    if record.get("status") == "judged":
        return True
    return record.get("status") == "error" and record.get("failure_kind") not in {
        kind.value for kind in RETRYABLE_FAILURE_KINDS
    }


def read_existing(output: Path, header: Mapping[str, object], items: Sequence[PilotItem]) -> set[str]:
    by_id = {item.item_id: item for item in items}
    try:
        data = output.read_bytes()
    except OSError:
        raise PilotRunError("the output file cannot be read.") from None
    lines = jsonl_lines(data, "the output file")
    records = []
    for number, line in enumerate(lines, start=1):
        try:
            record = strict_json(line)
        except PilotRunError as exc:
            raise PilotRunError(f"output line {number}: {exc}.") from None
        if not isinstance(record, dict):
            raise PilotRunError(f"output line {number} is not an object.")
        records.append(record)

    first = records[0]
    if first.get("record") != "header":
        raise PilotRunError("the output file does not start with a header.")
    for key, label in (("tool_version", "tool version"), ("input_sha256", "input hash"), ("manifest_hash", "manifest hash")):
        if first.get(key) != header[key]:
            raise PilotRunError(f"--resume refused: the output file has a different {label}.")

    done: set[str] = set()
    for number, record in enumerate(records[1:], start=2):
        kind = record.get("record")
        if kind == "resume":
            continue
        if kind != "item":
            raise PilotRunError(f"output line {number} is not an item record.")
        item_id = record.get("item_id")
        if item_id not in by_id:
            raise PilotRunError(f"output line {number} names an item that is not in the input.")
        if record.get("claims") != claim_digests(by_id[item_id]):
            raise PilotRunError(f"output line {number} has claims that differ from the input.")
        if item_id in done:
            raise PilotRunError(f"output line {number} repeats an item that is already finished.")
        if record.get("status") not in {"judged", "error"}:
            raise PilotRunError(f"output line {number} has an unknown status.")
        if is_terminal(record):
            done.add(item_id)
    return done


def _now(clock: Callable[[], datetime]) -> str:
    return clock().astimezone(timezone.utc).isoformat()


def retry_after_seconds(raw: object, now: datetime) -> float | None:
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if _SECONDS.fullmatch(text):
        return float(text)
    try:
        when = email.utils.parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        return None
    if when is None or when.tzinfo is None:
        return None
    return max(0.0, (when - now).total_seconds())


class RequestGate:
    def __init__(
        self,
        model: object,
        *,
        requests_per_minute: float | None,
        max_requests: int | None,
        sleep: Callable[[float], None],
        monotonic: Callable[[], float],
    ) -> None:
        self._model = model
        self._interval = None if requests_per_minute is None else 60.0 / requests_per_minute
        self._max_requests = max_requests
        self._sleep = sleep
        self._monotonic = monotonic
        self._last: float | None = None
        self.sent = 0

    @property
    def model(self) -> object:
        return getattr(self._model, "model", None)

    @property
    def provider_host(self) -> object:
        return getattr(self._model, "provider_host", None)

    @property
    def last_finish_reason(self) -> object:
        value = getattr(self._model, "last_finish_reason", None)
        return value if isinstance(value, str) else None

    def generate(self, prompt, *, temperature=0.0, max_tokens=None):
        if self._max_requests is not None and self.sent >= self._max_requests:
            raise StopCleanly(f"--max-requests {self._max_requests} reached")
        if self._interval is not None and self._last is not None:
            wait = self._last + self._interval - self._monotonic()
            if wait > 0:
                self._sleep(wait)
        self._last = self._monotonic()
        self.sent += 1
        return self._model.generate(prompt, temperature=temperature, max_tokens=max_tokens)


def judge_item(
    judge: ClaimSupportJudge,
    item: PilotItem,
    *,
    gate: RequestGate,
    sleep: Callable[[float], None],
    clock: Callable[[], datetime],
) -> dict[str, object]:
    attempts: list[dict[str, object]] = []
    record: dict[str, object] = {"record": "item", "item_id": item.item_id, "claims": claim_digests(item)}
    transport_failures = 0
    rate_limited = 0
    attempt = 0

    while True:
        attempt += 1
        try:
            result = judge.judge(question=item.question, answer=item.answer, claims=item.claims, context=item.context)
        except EngineTransportError as exc:
            kind = exc.failure_kind
            if kind not in RETRYABLE_FAILURE_KINDS:
                raise RunAborted(type(exc).__name__) from None
            if getattr(exc, "status_code", None) == RATE_LIMIT_STATUS:
                rate_limited += 1
                wait = retry_after_seconds(getattr(exc, "retry_after", None), clock())
                attempts.append(
                    {"attempt": attempt, "outcome": "rate_limited", "error_type": type(exc).__name__, "retry_after_seconds": wait}
                )
                if rate_limited >= RATE_LIMIT_MAX_ATTEMPTS:
                    raise StopCleanly(f"the host answered HTTP 429 {rate_limited} times for one item") from None
                if wait is None:
                    wait = RATE_LIMIT_DEFAULT_WAIT_SECONDS
                if wait > RATE_LIMIT_MAX_WAIT_SECONDS:
                    raise StopCleanly(
                        f"the host asked to wait longer than {RATE_LIMIT_MAX_WAIT_SECONDS:.0f} s"
                    ) from None
                sleep(wait)
                continue
            transport_failures += 1
            attempts.append({"attempt": attempt, "outcome": kind.value, "error_type": type(exc).__name__})
            if transport_failures < MAX_ATTEMPTS:
                sleep(RETRY_DELAY_SECONDS)
                continue
            record.update(status="error", failure_kind=kind.value, error_type=type(exc).__name__)
            break
        except ClaimSupportJudgeError as exc:
            attempts.append({"attempt": attempt, "outcome": exc.failure_kind.value, "error_type": type(exc).__name__})
            record.update(
                status="error",
                failure_kind=exc.failure_kind.value,
                error_type=type(exc).__name__,
                message=str(exc),
                raw_reply=exc.raw_reply,
                raw_reply_chars=exc.raw_reply_chars,
            )
            break
        except EngineConfigurationError as exc:
            raise RunAborted(type(exc).__name__) from None
        except EngineError as exc:
            if exc.failure_kind is not MeasurementFailureKind.INVALID_OUTPUT:
                raise RunAborted(type(exc).__name__) from None
            attempts.append({"attempt": attempt, "outcome": exc.failure_kind.value, "error_type": type(exc).__name__})
            record.update(status="error", failure_kind=exc.failure_kind.value, error_type=type(exc).__name__)
            break
        else:
            attempts.append({"attempt": attempt, "outcome": "ok"})
            record.update(
                status="judged",
                judgments=[
                    {
                        "claim_id": judgment.claim_id,
                        "verdict": judgment.verdict.value,
                        "quote": judgment.quote,
                        "quote_found": judgment.quote_found,
                        "reason": judgment.reason,
                        "verdict_last": judgment.verdict_last,
                    }
                    for judgment in result.judgments
                ],
                verdict_last=result.verdict_last,
                context_state=result.context_state.value,
                truncation=result.truncation.as_payload(),
                max_tokens=result.max_tokens,
                raw_reply=result.raw_reply,
            )
            break

    record["finish_reason"] = gate.last_finish_reason
    record["attempts"] = attempts
    record["recorded_at"] = _now(clock)
    return record


def _write(handle: TextIO, record: Mapping[str, object]) -> None:
    handle.write(json.dumps(record, ensure_ascii=True, allow_nan=False) + "\n")
    handle.flush()
    os.fsync(handle.fileno())


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tools.pilot.run_claim_support",
        description="Run the claim support judge over a pilot items file.",
    )
    parser.add_argument("input", type=Path, help="items.jsonl")
    parser.add_argument("output", type=Path, help="output JSONL, outside the project")
    parser.add_argument("--resume", action="store_true", help="continue an existing output file")
    parser.add_argument("--dry-run", action="store_true", help="validate everything without calling the model")
    parser.add_argument("--requests-per-minute", type=float, help="pace model requests to at most this rate")
    parser.add_argument("--max-requests", type=int, help="stop cleanly after this many model requests")
    parser.add_argument("--max-tokens-base", type=int, help="engine max_tokens base (default: engine default)")
    parser.add_argument("--max-tokens-per-claim", type=int, help="engine max_tokens per claim (default: engine default)")
    parser.add_argument("--max-tokens-limit", type=int, help="engine max_tokens upper limit (default: engine default)")
    parser.add_argument("--prompt-version", help="claim support prompt version, 3 or 4 (default: engine default 3)")
    parser.add_argument("--max-context-chars", type=int, help="engine max_context_chars (default: engine default)")
    parser.add_argument("--max-context-items", type=int, help="engine max_context_items (default: engine default)")
    parser.add_argument(
        "--require-full-context",
        action="store_true",
        help="refuse the run before any model call if the engine would truncate any item",
    )
    parser.add_argument("--limit-items", type=int, help="judge only the first N items of the input")
    return parser


def _checked_limits(args: argparse.Namespace) -> None:
    rpm = args.requests_per_minute
    if rpm is not None and not (rpm > 0 and rpm < float("inf")):
        raise PilotRunError("--requests-per-minute must be a positive number.")
    for name in ("max_requests", "limit_items"):
        value = getattr(args, name)
        if value is not None and value <= 0:
            raise PilotRunError(f"--{name.replace('_', '-')} must be a positive integer.")


def _judge_settings(args: argparse.Namespace) -> dict[str, object]:
    settings: dict[str, object] = {}
    for name in ("max_tokens_base", "max_tokens_per_claim", "max_tokens_limit", "max_context_chars", "max_context_items"):
        value = getattr(args, name)
        if value is not None:
            settings[name] = value
    if args.prompt_version is not None:
        settings["prompt_version"] = int(args.prompt_version) if args.prompt_version in ("3", "4") else args.prompt_version
    return settings


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    model_factory: Callable[[Mapping[str, str]], object] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    out: TextIO | None = None,
) -> int:
    stream = sys.stdout if out is None else out
    args = build_parser().parse_args(argv)
    source = os.environ if environ is None else environ
    factory = model_factory or (lambda env: chat_model_from_environment(env))
    judge_settings = _judge_settings(args)

    def say(text: str) -> None:
        print(text, file=stream, flush=True)

    try:
        _checked_limits(args)
        items, input_sha256 = load_items(args.input)
        check_output_path(args.output, args.input, resume=args.resume)
        problems = validate_items(judge_settings, items, require_full_context=args.require_full_context)
        if problems:
            for problem in problems:
                say(problem)
            raise PilotRunError(f"{len(problems)} items cannot be judged.")
        try:
            model = factory(source)
        except EngineConfigurationError:
            raise PilotRunError(
                f"the judge model configuration is invalid; check {ENV_BASE_URL}, {ENV_JUDGE_MODEL} "
                "and the other AI_EVAL_LLM_* variables."
            ) from None
    except PilotRunError as exc:
        say(f"refused: {exc}")
        if args.dry_run:
            say("dry-run: FAIL")
        return EXIT_INVALID

    if model is None:
        if args.dry_run:
            say(f"dry-run: {len(items)} items valid; the judge model is not configured ({ENV_BASE_URL}, {ENV_JUDGE_MODEL}).")
            say("dry-run: PASS")
            return EXIT_OK
        say(f"refused: the judge model is not configured; set {ENV_BASE_URL} and {ENV_JUDGE_MODEL}.")
        return EXIT_INVALID

    gate = RequestGate(
        model,
        requests_per_minute=args.requests_per_minute,
        max_requests=args.max_requests,
        sleep=sleep,
        monotonic=monotonic,
    )
    judge = ClaimSupportJudge(gate, **judge_settings)
    manifest = judge.manifest
    header = {
        "record": "header",
        "tool_version": TOOL_VERSION,
        "manifest": manifest.canonical_payload(),
        "manifest_hash": manifest.manifest_hash,
        "input_sha256": input_sha256,
        "item_count": len(items),
        "started_at": _now(clock),
        "max_attempts": MAX_ATTEMPTS,
        "retry_delay_seconds": RETRY_DELAY_SECONDS,
        "retryable_failure_kinds": sorted(kind.value for kind in RETRYABLE_FAILURE_KINDS),
        "rate_limit_max_attempts": RATE_LIMIT_MAX_ATTEMPTS,
        "rate_limit_default_wait_seconds": RATE_LIMIT_DEFAULT_WAIT_SECONDS,
        "rate_limit_max_wait_seconds": RATE_LIMIT_MAX_WAIT_SECONDS,
    }

    try:
        done = read_existing(args.output, header, items) if args.resume else set()
    except PilotRunError as exc:
        say(f"refused: {exc}")
        if args.dry_run:
            say("dry-run: FAIL")
        return EXIT_INVALID

    if args.dry_run:
        say(f"dry-run: {len(items)} items valid, {len(items) - len(done)} to judge; manifest {manifest.manifest_hash}.")
        say("dry-run: PASS")
        return EXIT_OK

    errors = 0
    finished = len(done)
    mode = "a" if args.resume else "x"
    try:
        with open(args.output, mode, encoding="utf-8", newline="\n") as handle:
            if args.resume:
                _write(handle, {"record": "resume", "resumed_at": _now(clock)})
            else:
                _write(handle, header)
            selected = items if args.limit_items is None else items[: args.limit_items]
            for item in selected:
                if item.item_id in done:
                    continue
                record = judge_item(judge, item, gate=gate, sleep=sleep, clock=clock)
                _write(handle, record)
                finished += 1
                if record["status"] == "error":
                    errors += 1
                say(f"progress {finished}/{len(items)} errors {errors}")
    except StopCleanly as exc:
        say(f"stopped cleanly: {exc}; finished records are kept, continue with --resume.")
        say(f"progress {finished}/{len(items)} errors {errors}")
        say(f"output: {args.output}")
        return EXIT_STOPPED
    except RunAborted as exc:
        say(f"stopped: the model raised {exc}; finished records are kept, continue with --resume.")
        say(f"output: {args.output}")
        return EXIT_RUNTIME
    except Exception as exc:
        say(f"stopped: runtime failure {type(exc).__name__}; finished records are kept, continue with --resume.")
        say(f"output: {args.output}")
        return EXIT_RUNTIME

    say(f"done: {finished}/{len(items)} items, errors in this run {errors}")
    say(f"output: {args.output}")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
