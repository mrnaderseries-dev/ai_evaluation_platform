"""Evaluation worker runtime: durable jobs, claimed and executed out of process.

The API accepts an evaluation by persisting a ``pending`` row in
``plan_executions``; this package is the only thing that runs it. The worker
claims with a lease, executes through the same ``ReleaseEvaluationService``
continuation path the API used to call from a background task, and records a
bounded retry or a terminal failure.
"""

from .evaluation_worker import (
    DEFAULT_LEASE_SECONDS,
    DEFAULT_RETRY_DELAY_SECONDS,
    EvaluationWorker,
    WorkerReport,
)

__all__ = [
    "DEFAULT_LEASE_SECONDS",
    "DEFAULT_RETRY_DELAY_SECONDS",
    "EvaluationWorker",
    "WorkerReport",
]
