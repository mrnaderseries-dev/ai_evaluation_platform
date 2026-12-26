from __future__ import annotations

import argparse
import json
import threading
import urllib.error
import urllib.request
import uuid
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import Any

from .checker import check_case, load_cases
from .models import load_scripts, scripted_model_factory
from .runs import last_finished_attempt
from .script_sets import DEFAULT_SET, SCRIPT_SETS
from .server import DEFAULT_RUNS_ROOT, AgentServer


def build_request(question: str, run_id: str) -> dict[str, Any]:
    return {
        "question": question,
        "context": {
            "agent_id": "shop-agent",
            "agent_version_id": "shop-agent-v1",
            "agent_version": "1.0.0",
        },
        "run": {
            "run_id": run_id,
            "started_event_id": f"{run_id}:started",
            "producer_id": "agent:shop-agent",
            "schema_version": "1.1",
        },
    }


def post(url: str, document: dict[str, Any], timeout: float = 30) -> dict[str, Any]:
    request = urllib.request.Request(
        url,
        data=json.dumps(document).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read())


@contextmanager
def _scripted_agent(runs_root: Path, scripts: Path) -> Iterator[str]:
    factory = scripted_model_factory(load_scripts(scripts))

    with AgentServer(port=0, runs_root=runs_root, model_factory=factory) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()

        try:
            yield server.url
        finally:
            server.shutdown()


def _failure(error: urllib.error.HTTPError) -> str:
    with error:
        body = error.read()

    try:
        return f"HTTP {error.code} {json.loads(body)['error']}"
    except (ValueError, KeyError, TypeError):
        return f"HTTP {error.code}"


def main() -> int:
    parser = argparse.ArgumentParser(prog="shop_agent.evaluate")
    parser.add_argument("--runs-root", type=Path, default=DEFAULT_RUNS_ROOT)
    parser.add_argument("--scripts", choices=SCRIPT_SETS, default=DEFAULT_SET)
    parser.add_argument("--url")
    parser.add_argument("--timeout", type=float, default=30)
    arguments = parser.parse_args()
    script_set = SCRIPT_SETS[arguments.scripts]
    recorded = script_set.recorded_verdicts()
    rejected = 0
    unexpected = 0
    failed = 0
    agent = (
        nullcontext(arguments.url)
        if arguments.url
        else _scripted_agent(arguments.runs_root, script_set.scripts)
    )

    with agent as url:
        for case in load_cases(script_set.cases):
            run_id = str(uuid.uuid4())

            try:
                response = post(
                    url, build_request(case["question"], run_id), arguments.timeout
                )
            except urllib.error.HTTPError as error:
                failed += 1
                print(f"FAILED {case['case_id']} {_failure(error)}")
                continue

            attempt = last_finished_attempt(arguments.runs_root, run_id)
            differences = check_case(case, attempt.database)
            verdict = "REJECTED" if differences else "ACCEPTED"
            rejected += verdict == "REJECTED"
            unexpected += verdict != recorded.get(case["case_id"], "ACCEPTED")
            errors = [
                event["payload"]["error_code"]
                for event in response["events"]
                if event["event_type"] == "tool_completed"
                and not event["payload"]["success"]
            ]
            print(
                f"{verdict} {case['case_id']} "
                f"events={len(response['events'])} tool_errors={errors}"
            )

            for difference in differences:
                print(f"  {difference}")

    print(f"{rejected} rejected")

    if failed:
        print(f"{failed} without a verdict")

    if recorded:
        print(f"{unexpected} different from the recorded verdicts")

    return 1 if unexpected or failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
