from __future__ import annotations

import logging
import time

from ai_eval_platform.observability.metrics import (
    record_evaluator_error,
    record_judge_call,
)
from ai_eval_platform.observability.tracing import span

from .domain import (
    EvaluationMeasurement,
    EvaluationStatus,
    EvaluationTarget,
)
from .errors import (
    EvaluationConfigurationError,
    EvaluationExecutionError,
    EvaluationInfrastructureError,
    InvalidEvaluationTargetError,
)
from .evaluator import Evaluator
from .failures import failure_kind_of
from .target_validator import EvaluationTargetValidator

logger = logging.getLogger(__name__)


class EvaluationRunner:

    def __init__(
        self,
        target_validator: EvaluationTargetValidator | None = None,
    ) -> None:
        self._target_validator = (
            target_validator
            or EvaluationTargetValidator()
        )

    def run(
        self,
        evaluator: Evaluator,
        target: EvaluationTarget,
    ) -> EvaluationMeasurement:

        try:
            self._target_validator.validate(target)

        except InvalidEvaluationTargetError:
            raise

        started = time.perf_counter()

        with span(
            "evaluation.judge_call",
            attributes={"component": "evaluation"},
        ):
            measurement = self._evaluate(evaluator, target)

        outcome = getattr(measurement.status, "value", measurement.status)
        record_judge_call(str(outcome), time.perf_counter() - started)

        if measurement.status is EvaluationStatus.ERROR:
            record_evaluator_error(evaluator.metric_name)

        return measurement

    def _evaluate(
        self,
        evaluator: Evaluator,
        target: EvaluationTarget,
    ) -> EvaluationMeasurement:

        try:
            return evaluator.evaluate(target)

        except EvaluationConfigurationError as exc:
            logger.exception(
                "Evaluation configuration failed: metric=%s",
                evaluator.metric_name,
            )

            return EvaluationMeasurement(
                metric_name=evaluator.metric_name,
                status=EvaluationStatus.ERROR,
                error_type=type(exc).__name__,
                feedback="Evaluator configuration is invalid.",
                failure_kind=failure_kind_of(exc),
            )

        except EvaluationInfrastructureError as exc:
            logger.exception(
                "Evaluation infrastructure failed: metric=%s",
                evaluator.metric_name,
            )

            return EvaluationMeasurement(
                metric_name=evaluator.metric_name,
                status=EvaluationStatus.ERROR,
                error_type=type(exc).__name__,
                feedback="Evaluation infrastructure failed.",
                failure_kind=failure_kind_of(exc),
            )

        except Exception as exc:
            logger.exception(
                "Evaluator execution failed: metric=%s",
                evaluator.metric_name,
            )

            return EvaluationMeasurement(
                metric_name=evaluator.metric_name,
                status=EvaluationStatus.ERROR,
                error_type=type(exc).__name__,
                feedback="Evaluator execution failed.",
                failure_kind=failure_kind_of(exc),
            )