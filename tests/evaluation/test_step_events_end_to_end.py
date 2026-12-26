"""A real HTTP agent returns interleaved steps; the stored run is observable at V3."""

from __future__ import annotations

import json
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from ai_eval_platform.evaluation.engines.http_invoker import HttpAgentInvoker
from ai_eval_platform.evaluation.target_builder import EvaluationTargetBuilder
from ai_eval_platform.monitoring.behavior import (
    Capabilities,
    Capability,
    ReportStatus,
    RunProfile,
    ToolEffect,
    ToolSpec,
    TrustLevel,
    Visibility,
    evaluate_run,
)
from ai_eval_platform.monitoring.behavior.from_events import from_events
from ai_eval_platform.monitoring_integration import load_run_monitoring_context
from ai_eval_platform.statistics.event_telemetry import EventTelemetryStatisticsService
from ai_eval_platform.storage.event_dependencies import event_dependencies

from tests.evaluation.step_support import AGENT, events, gap_rows, runs
from tests.evaluation.test_run_lifecycle import engine, make_executor, plan, seeded, session_factory  # noqa: F401


def profile():
    return RunProfile(
        capabilities=Capabilities(
            tools=Capability.YES, retrieval=Capability.NO, planning=Capability.NO, memory=Capability.NO,
            multi_turn=Capability.NO, multi_agent=Capability.NO,
        ),
        tools=tuple(
            ToolSpec(name=name, purpose_group="lookup", effect=ToolEffect.READ, trust_level=TrustLevel.HIGH)
            for name in ("search", "wiki")
        ),
    )


def reply(body, calls):
    run, items, number, parent = body["run"], [], 0, body["run"]["started_event_id"]
    prefix = run["run_id"][:20]

    def add(name, payload, parent, sources=None):
        nonlocal number
        number += 1
        items.append({
            "event_id": f"{prefix}-{number}", "event_type": name, "timestamp": datetime.now(timezone.utc).isoformat(),
            "sequence_number": number, "parent_event_id": parent, "derived_from": sources, "payload": payload,
        })
        return items[-1]["event_id"]

    sources = []
    for index, group in enumerate(calls):
        asked = add("model_output", {"model_id": "m", "model_version": "1", "provider": "p", "output_id": f"o{index}",
                                     "input_tokens": 10, "output_tokens": 2, "latency_ms": 7}, parent, sources)
        for offset, (tool, arguments, result) in enumerate(group):
            call = {"call_id": f"{index}-{offset}", "tool_id": tool, "tool_name": tool}
            add("tool_called", {**call, "arguments": arguments}, asked, [asked])
            parent = add("tool_completed", {**call, "result": result, "success": True, "error_code": None,
                                            "latency_ms": 5}, asked, [asked])
            sources = [parent]
    return {"content": "4", "events": items}


@contextmanager
def agent(calls):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(body)
            raw = json.dumps(reply(body, calls)).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/", requests
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


HEALTHY = [[("search", {"q": n}, f"r{n}")] for n in range(3)]
LOOP = [[("search", {"q": "same"}, "same")] for _ in range(3)]
TWICE = [[("search", {"q": "a"}, "r"), ("wiki", {"q": "a"}, "r")]]


@pytest.mark.parametrize(
    ("calls", "found"),
    [(HEALTHY, set()), (LOOP, {"behavior.loop"}), (TWICE, {"behavior.redundant_tools"})],
    ids=["healthy", "loop", "redundant"],
)
def test_the_six_signals_read_a_run_reported_over_http(session_factory, plan, calls, found):
    with agent(calls) as (url, requests):
        make_executor(plan, HttpAgentInvoker(url=url), clock=lambda: datetime.now(timezone.utc)).execute(
            plan=plan, execution_id="exec-1", session_factory=session_factory)
    assert len(requests) == 4
    tools = sum(len(group) for group in calls)
    count = len(calls) + 2 * tools

    for run in runs(session_factory):
        stored = events(session_factory, run.run_id)
        assert (run.status, run.completeness, len(stored)) == ("completed", "COMPLETE", count + 3)
        steps = events(session_factory, run.run_id, AGENT)
        assert [row.sequence_number for row in steps] == list(range(1, count + 1))
        assert [row.occurred_at for row in steps] == sorted(row.occurred_at for row in steps)
        links = event_dependencies(steps)
        assert len(links.links) == count - 1 and not links.not_found and not links.cycles

        mapped = from_events(stored, profile=profile(), visibility=Visibility.V3)
        assert mapped.limitations == [] and mapped.unmapped_event_ids == []
        shuffled = from_events(list(reversed(stored)), profile=profile(), visibility=Visibility.V3)
        assert shuffled.run_input == mapped.run_input
        reports = evaluate_run(mapped.run_input).by_rule_id()
        assert len(reports) == 6
        assert {name for name, report in reports.items() if report.status is ReportStatus.SIGNAL} == found
        assert reports["behavior.redundant_tools"].status is not ReportStatus.NOT_OBSERVABLE
        assert reports["behavior.loop"].status in (ReportStatus.SIGNAL, ReportStatus.NO_FINDING)

        with session_factory() as session:
            context = EvaluationTargetBuilder().build(run, stored).context
            monitored = load_run_monitoring_context(run.run_id, session)
            measured = EventTelemetryStatisticsService(session).summarize_run(run.run_id)
        assert [call.name for call in context.tool_calls] == [tool for group in calls for tool, _a, _r in group]
        assert [call.result for call in context.tool_calls] == [result for group in calls for _t, _a, result in group]
        assert (context.token_usage.input_tokens, context.model.name) == (10 * len(calls), "m")
        assert len(monitored.tool_calls) == tools
        totals = {(row.event_type, row.metric_name): row.observation_count for row in measured}
        assert totals[("tool_completed", "latency_ms")] == tools
    assert not [row for row in gap_rows(session_factory) if row[2] == "agent_output"]
