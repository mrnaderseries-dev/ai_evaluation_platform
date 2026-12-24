"""Signal shutdown and health checks for the evaluation worker entrypoint."""

from __future__ import annotations

import signal
from datetime import datetime, timezone

import pytest

from ai_eval_platform.entrypoints import evaluation_worker, health
from ai_eval_platform.worker.evaluation_worker import EvaluationWorker, WorkerReport


class _StubWorker:
    def __init__(self) -> None:
        self.stops = 0

    def stop(self) -> None:
        self.stops += 1


class _StoppingService:
    def renew_lease(self, execution_id: str) -> datetime:
        return datetime.now(timezone.utc)

    def execute(self, execution_id: str) -> None:
        return None


class _StoppingWorker(EvaluationWorker):
    def __init__(self) -> None:
        super().__init__(
            session_factory=lambda: None,
            service=_StoppingService(),
            idle_seconds=0.001,
        )
        self.passes = 0

    def run_once(self, limit=None) -> WorkerReport:
        self.passes += 1
        if self.passes == 1:
            evaluation_worker._signal_handler(signal.SIGTERM, None)
        return WorkerReport(claimed=(), completed=0, retried=0, failed=0, skipped=0)


@pytest.fixture(autouse=True)
def _reset_entrypoint_state(monkeypatch):
    monkeypatch.setattr(evaluation_worker, "_stop_requested", False)
    monkeypatch.setattr(evaluation_worker, "_active_worker", None)


def test_signal_stops_the_active_worker():
    worker = _StubWorker()
    evaluation_worker._bind_worker(worker)

    evaluation_worker._signal_handler(signal.SIGTERM, None)

    assert worker.stops == 1
    assert evaluation_worker._stop_requested is True


def test_signal_before_worker_binding_stops_it_when_bound():
    worker = _StubWorker()

    evaluation_worker._signal_handler(signal.SIGTERM, None)
    assert worker.stops == 0

    evaluation_worker._bind_worker(worker)

    assert worker.stops == 1


def test_signal_ends_the_loop_after_the_pass_in_flight():
    worker = _StoppingWorker()
    evaluation_worker._bind_worker(worker)

    passes = worker.run_forever(max_passes=5)

    assert passes == 1
    assert worker.passes == 1


def test_evaluation_worker_is_a_registered_health_runtime():
    assert "evaluation-worker" in health.RUNTIMES
    assert "evaluation-worker" in health.CHECKS


def test_health_fails_without_database_and_names_the_variable(monkeypatch, capsys):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("AI_EVAL_AGENT_URL", raising=False)

    code = health.run_one("evaluation-worker")

    output = capsys.readouterr().out
    assert code == 1
    assert "DATABASE_URL" in output


def test_health_fails_for_invalid_database_url_without_echoing_it(
    monkeypatch, capsys
):
    marker = "not-a-database-url-secret"
    monkeypatch.setenv("DATABASE_URL", marker)
    monkeypatch.setenv("AI_EVAL_AGENT_URL", "https://agent.example/evaluate")

    code = health.run_one("evaluation-worker")

    output = capsys.readouterr().out
    assert code == 1
    assert "DATABASE_URL" in output
    assert marker not in output


def test_health_fails_for_sqlite_database_url(monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", "sqlite:///tmp/worker.db")
    monkeypatch.setenv("AI_EVAL_AGENT_URL", "https://agent.example/evaluate")

    code = health.run_one("evaluation-worker")

    output = capsys.readouterr().out
    assert code == 1
    assert "DATABASE_URL" in output


def test_health_fails_without_agent_url_and_names_the_variable(monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", "postgresql://example.invalid/db")
    monkeypatch.delenv("AI_EVAL_AGENT_URL", raising=False)

    code = health.run_one("evaluation-worker")

    output = capsys.readouterr().out
    assert code == 1
    assert "AI_EVAL_AGENT_URL" in output


def test_health_fails_for_invalid_agent_url_without_echoing_it(
    monkeypatch, capsys
):
    marker = "ftp://secret-host.invalid/path"
    monkeypatch.setenv("DATABASE_URL", "postgresql://example.invalid/db")
    monkeypatch.setenv("AI_EVAL_AGENT_URL", marker)

    code = health.run_one("evaluation-worker")

    output = capsys.readouterr().out
    assert code == 1
    assert "AI_EVAL_AGENT_URL" in output
    assert marker not in output
    assert "secret-host" not in output


def test_health_fails_for_invalid_agent_timeout_without_echoing_it(
    monkeypatch, capsys
):
    monkeypatch.setenv("DATABASE_URL", "postgresql://example.invalid/db")
    monkeypatch.setenv("AI_EVAL_AGENT_URL", "https://agent.example/evaluate")
    monkeypatch.setenv("AI_EVAL_AGENT_TIMEOUT_SECONDS", "later")

    code = health.run_one("evaluation-worker")

    output = capsys.readouterr().out
    assert code == 1
    assert "AI_EVAL_AGENT_TIMEOUT_SECONDS" in output
    assert "later" not in output


def test_health_passes_with_valid_database_and_agent(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://example.invalid/db")
    monkeypatch.setenv("AI_EVAL_AGENT_URL", "https://agent.example/evaluate")
    monkeypatch.delenv("AI_EVAL_AGENT_TIMEOUT_SECONDS", raising=False)
    monkeypatch.delenv("AI_EVAL_AGENT_MAX_ATTEMPTS", raising=False)

    result = health.check_evaluation_worker()

    assert result.runtime == "evaluation-worker"
    assert result.healthy is True
