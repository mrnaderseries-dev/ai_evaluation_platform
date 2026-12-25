from __future__ import annotations

from ai_eval_platform.schemas.events.lifecycle_events import StopReason


class EvaluationError(Exception):
    """Base exception for evaluation failures."""


class InvalidEvaluationTargetError(EvaluationError):
    """The evaluation target is structurally invalid."""


class MissingEvaluationDataError(EvaluationError):
    """Required evaluation data is unavailable."""


class EvaluationConfigurationError(EvaluationError):
    """Evaluator configuration is invalid."""


class EvaluationExecutionError(EvaluationError):
    """An evaluator failed while computing a measurement."""

    def __init__(
        self, *args: object, stop_reason: StopReason | str | None = None
    ) -> None:
        super().__init__(*args)
        self.stop_reason = None if stop_reason is None else StopReason(stop_reason)


class EvaluationInfrastructureError(EvaluationError):
    """An external dependency required by evaluation failed."""