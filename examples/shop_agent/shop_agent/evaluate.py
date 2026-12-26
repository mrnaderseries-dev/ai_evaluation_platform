from __future__ import annotations

import argparse
import json
import threading
import urllib.request
import uuid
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


def post(url: str, document: dict[str, Any]) -> dict[str, Any]:
    request = urllib.request.Request(
        url,
        data=json.dumps(document).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read())


def main() -> int:
    parser = argparse.ArgumentParser(prog="shop_agent.evaluate")
    parser.add_argument("--runs-root", type=Path, default=DEFAULT_RUNS_ROOT)
    parser.add_argument("--scripts", choices=SCRIPT_SETS, default=DEFAULT_SET)
    arguments = parser.parse_args()
    script_set = SCRIPT_SETS[arguments.scripts]
    recorded = script_set.recorded_verdicts()
    factory = scripted_model_factory(load_scripts(script_set.scripts))
    rejected = 0
    unexpected = 0

    with AgentServer(
        port=0, runs_root=arguments.runs_root, model_factory=factory
    ) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()

        for case in load_cases(script_set.cases):
            run_id = str(uuid.uuid4())
            response = post(server.url, build_request(case["question"], run_id))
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

        server.shutdown()

    print(f"{rejected} rejected")

    if recorded:
        print(f"{unexpected} different from the recorded verdicts")

    return 1 if unexpected else 0


if __name__ == "__main__":
    raise SystemExit(main())
