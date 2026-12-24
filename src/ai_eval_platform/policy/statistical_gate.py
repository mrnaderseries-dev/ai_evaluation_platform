from __future__ import annotations

import json
from math import isfinite
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_serializer,
    model_validator,
)

from ai_eval_platform.evaluation.metric_semantics import semantics_for

ENV_STATISTICAL_GATE = "AI_EVAL_POLICY_STATISTICAL_GATE"

GATE_METHOD_VERSION = "paired-gate/2"

GATEABLE_SCALES = frozenset({"binary", "bounded_continuous"})

UNGATED_DEFAULT_POLICY_VERSIONS = frozenset({"1.7.0", "1.7.1"})


class StatisticalGateRules(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    gating_metrics: frozenset[str]
    margins: dict[str, float]
    alpha: float = Field(gt=0.0, lt=0.5)
    min_effective_pairs: int = Field(default=15, ge=10)
    min_pairs_continuous_noninferiority: int = Field(default=100, ge=100)
    max_unpaired_fraction: float = Field(default=0.0, ge=0.0, lt=1.0)
    permutation_resamples: int = Field(default=20000, ge=2000)
    exact_enumeration_max_pairs: int = Field(default=16, ge=1, le=20)
    seed: int = Field(default=0, ge=0)
    method_version: Literal["paired-gate/2"] = GATE_METHOD_VERSION
    statistically_ungated_metrics: frozenset[str] = frozenset()

    @model_validator(mode="after")
    def _validate_gate(self) -> "StatisticalGateRules":
        if not self.gating_metrics:
            raise ValueError("statistical_gate.gating_metrics must name at least one metric")

        for name in sorted(self.gating_metrics):
            semantics = semantics_for(name)
            if semantics is None:
                raise ValueError(f"statistical_gate: metric '{name}' has no registered semantics")
            if semantics.scale not in GATEABLE_SCALES or not semantics.is_score:
                raise ValueError(
                    f"statistical_gate: metric '{name}' has scale '{semantics.scale}' "
                    "and cannot be gated; only binary and bounded_continuous scores can"
                )
            if semantics.direction != "higher_is_better":
                raise ValueError(f"statistical_gate: metric '{name}' must be higher_is_better")

        missing = sorted(self.gating_metrics - set(self.margins))
        if missing:
            raise ValueError(
                "statistical_gate: every gating metric needs a margin; missing margin for "
                + ", ".join(missing)
            )
        extra = sorted(set(self.margins) - self.gating_metrics)
        if extra:
            raise ValueError(
                "statistical_gate: margin given for a metric that is not gated: "
                + ", ".join(extra)
            )

        overlap = sorted(self.statistically_ungated_metrics & self.gating_metrics)
        if overlap:
            raise ValueError(
                "statistical_gate: statistically_ungated_metrics must not name a gating metric: "
                + ", ".join(overlap)
            )
        for name in sorted(self.statistically_ungated_metrics):
            semantics = semantics_for(name)
            if semantics is None:
                raise ValueError(f"statistical_gate: metric '{name}' has no registered semantics")
            if not semantics.is_score:
                raise ValueError(
                    f"statistical_gate: metric '{name}' is not a score metric and cannot be "
                    "listed in statistically_ungated_metrics"
                )

        for name in sorted(self.margins):
            margin = self.margins[name]
            semantics = semantics_for(name)
            span = semantics.upper_bound - semantics.lower_bound
            if isinstance(margin, bool) or not isfinite(float(margin)) or not 0.0 < float(margin) < span:
                raise ValueError(
                    f"statistical_gate: margin for '{name}' must be finite and strictly "
                    f"between 0 and {span:g}"
                )
        return self

    @field_serializer("gating_metrics")
    def _serialize_gating_metrics(self, value: frozenset[str]) -> list[str]:
        return sorted(value)

    @field_serializer("statistically_ungated_metrics")
    def _serialize_statistically_ungated_metrics(self, value: frozenset[str]) -> list[str]:
        return sorted(value)

    @field_serializer("margins")
    def _serialize_margins(self, value: dict[str, float]) -> dict[str, float]:
        return {name: float(value[name]) for name in sorted(value)}


GateStatusName = Literal["NON_INFERIOR", "MEANINGFUL_REGRESSION", "UNDERPOWERED", "UNMEASURABLE"]


class StatisticalGateMetricEvidence(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    metric_name: str = Field(min_length=1)
    scale: Literal["binary", "bounded_continuous"]
    status: GateStatusName
    reasons: tuple[str, ...] = ()
    margin: float = Field(gt=0.0)
    n_pairs: int = Field(ge=0)
    estimate: float | None = None
    lower: float | None = None
    upper: float | None = None
    baseline_only: int | None = Field(default=None, ge=0)
    candidate_only: int | None = Field(default=None, ge=0)
    p_margin_regression_adjusted: float | None = Field(default=None, ge=0.0, le=1.0)
    p_zero_regression_adjusted: float | None = Field(default=None, ge=0.0, le=1.0)
    regression_detected: bool = False
    limitations: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _consistent(self) -> "StatisticalGateMetricEvidence":
        if self.status == "UNMEASURABLE":
            if not self.reasons:
                raise ValueError(f"metric '{self.metric_name}': an UNMEASURABLE result must carry a reason")
            if self.regression_detected:
                raise ValueError(f"metric '{self.metric_name}': an UNMEASURABLE result cannot report a regression")
            return self
        if self.p_margin_regression_adjusted is None or self.p_zero_regression_adjusted is None:
            raise ValueError(f"metric '{self.metric_name}': a measured result must carry its adjusted p-values")
        if self.status in {"NON_INFERIOR", "MEANINGFUL_REGRESSION"} and (
            self.estimate is None or self.lower is None or self.upper is None
        ):
            raise ValueError(f"metric '{self.metric_name}': a decisive result must carry its estimate and interval")
        return self


class StatisticalGateEvidence(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    method_version: Literal["paired-gate/2"]
    alpha: float = Field(gt=0.0, lt=0.5)
    metrics: tuple[StatisticalGateMetricEvidence, ...]
    metrics_without_evaluator: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _ordered(self) -> "StatisticalGateEvidence":
        names = [metric.metric_name for metric in self.metrics]
        if not names:
            raise ValueError("statistical gate evidence must report at least one metric")
        if names != sorted(set(names)):
            raise ValueError("statistical gate evidence metrics must be unique and sorted by name")
        if list(self.metrics_without_evaluator) != sorted(set(self.metrics_without_evaluator)):
            raise ValueError("metrics_without_evaluator must be unique and sorted")
        return self


def parse_statistical_gate(raw: str | None) -> StatisticalGateRules | None:
    if raw is None or not raw.strip():
        return None
    try:
        payload = json.loads(raw)
    except ValueError:
        raise ValueError(f"{ENV_STATISTICAL_GATE} is not valid JSON") from None
    if not isinstance(payload, dict):
        raise ValueError(f"{ENV_STATISTICAL_GATE} must be a JSON object")
    try:
        return StatisticalGateRules.model_validate(payload)
    except ValidationError as exc:
        problems = sorted(
            "/".join(str(part) for part in error.get("loc", ())) + ":" + str(error.get("type", "invalid"))
            for error in exc.errors(include_input=False, include_context=False, include_url=False)
        )
        raise ValueError(
            f"{ENV_STATISTICAL_GATE} is not a valid statistical gate ({'; '.join(problems)})"
        ) from None


__all__ = [
    "ENV_STATISTICAL_GATE",
    "GATEABLE_SCALES",
    "GATE_METHOD_VERSION",
    "GateStatusName",
    "StatisticalGateEvidence",
    "StatisticalGateMetricEvidence",
    "StatisticalGateRules",
    "UNGATED_DEFAULT_POLICY_VERSIONS",
    "parse_statistical_gate",
]
