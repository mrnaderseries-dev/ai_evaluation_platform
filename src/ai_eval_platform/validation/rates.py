"""Per-rate PASS / BREACH / UNDECIDED rule and minimum denominators (plan 5.4 to 5.7, amendment E1)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import StrEnum
from numbers import Integral, Real

from ..statistics.confidence import validate_confidence_level, wilson_interval
from .judge_outcomes import StratumCounts

FALSE_ACCEPT_LIMITS = {"HIGH": 0.05, "MEDIUM": 0.10, "LOW": 0.15}
FALSE_REJECT_LIMITS = {"HIGH": 0.15, "MEDIUM": 0.15, "LOW": 0.15}


class RateClass(StrEnum):
    PASS = "PASS"
    BREACH = "BREACH"
    UNDECIDED = "UNDECIDED"


class RateStage(StrEnum):
    BREACH = "BREACH"
    ALL_PASS = "ALL_PASS"
    INCONCLUSIVE = "INCONCLUSIVE"


@dataclass(frozen=True)
class RateResult:
    count: int
    denominator: int
    limit: float
    confidence_level: float
    lower: float | None
    upper: float | None
    classification: RateClass


def _count(name: str, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, Integral):
        raise TypeError(f"{name} must be an integer.")
    if value < 0:
        raise ValueError(f"{name} must not be negative.")
    return int(value)


def _limit(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, Real):
        raise TypeError("limit must be a real number.")
    limit = float(value)
    if not math.isfinite(limit) or not 0.0 < limit < 1.0:
        raise ValueError("limit must be finite and strictly between 0 and 1.")
    return limit


def classify_rate(count: int, denominator: int, limit: float, *, confidence_level: float) -> RateResult:
    k = _count("count", count)
    n = _count("denominator", denominator)
    if k > n:
        raise ValueError("count must not exceed denominator.")
    bound = _limit(limit)
    confidence = validate_confidence_level(confidence_level)

    if n == 0:
        return RateResult(k, n, bound, confidence, None, None, RateClass.UNDECIDED)

    interval = wilson_interval(k, n, confidence)
    if interval.upper_bound <= bound:
        classification = RateClass.PASS
    elif interval.lower_bound > bound:
        classification = RateClass.BREACH
    else:
        classification = RateClass.UNDECIDED
    return RateResult(k, n, bound, confidence, interval.lower_bound, interval.upper_bound, classification)


def minimum_zero_error_denominator(limit: float, *, confidence_level: float) -> int:
    bound = _limit(limit)
    confidence = validate_confidence_level(confidence_level)
    z_squared = _z_squared(confidence)
    n = max(1, math.ceil(z_squared * (1.0 - bound) / bound))
    while wilson_interval(0, n, confidence).upper_bound > bound:
        n += 1
    while n > 1 and wilson_interval(0, n - 1, confidence).upper_bound <= bound:
        n -= 1
    return n


def _z_squared(confidence: float) -> float:
    upper = wilson_interval(0, 1, confidence).upper_bound
    return upper / (1.0 - upper)


@dataclass(frozen=True)
class StratumRates:
    risk_level: str
    false_accept_all: RateResult
    false_accept_sensitivity: RateResult
    false_reject: RateResult
    minimum_false_accept_denominator: int
    minimum_false_reject_denominator: int

    @property
    def rates(self) -> tuple[RateResult, RateResult, RateResult]:
        return (self.false_accept_all, self.false_accept_sensitivity, self.false_reject)

    @property
    def minima_met(self) -> bool:
        return (
            self.false_accept_all.denominator >= self.minimum_false_accept_denominator
            and self.false_accept_sensitivity.denominator >= self.minimum_false_accept_denominator
            and self.false_reject.denominator >= self.minimum_false_reject_denominator
        )

    @property
    def stage(self) -> RateStage:
        if any(rate.classification is RateClass.BREACH for rate in self.rates):
            return RateStage.BREACH
        if all(rate.classification is RateClass.PASS for rate in self.rates) and self.minima_met:
            return RateStage.ALL_PASS
        return RateStage.INCONCLUSIVE


def stratum_rates(counts: StratumCounts, risk_level: str, *, confidence_level: float) -> StratumRates:
    if risk_level not in FALSE_ACCEPT_LIMITS:
        raise ValueError(f"risk_level must be one of {', '.join(FALSE_ACCEPT_LIMITS)}.")
    if not isinstance(counts, StratumCounts):
        raise TypeError("counts must be StratumCounts.")
    fa_limit = FALSE_ACCEPT_LIMITS[risk_level]
    fr_limit = FALSE_REJECT_LIMITS[risk_level]
    return StratumRates(
        risk_level=risk_level,
        false_accept_all=classify_rate(counts.false_accept, counts.d_fa_all, fa_limit, confidence_level=confidence_level),
        false_accept_sensitivity=classify_rate(
            counts.false_accept, counts.d_fa_sens, fa_limit, confidence_level=confidence_level
        ),
        false_reject=classify_rate(counts.false_reject, counts.d_fr, fr_limit, confidence_level=confidence_level),
        minimum_false_accept_denominator=minimum_zero_error_denominator(fa_limit, confidence_level=confidence_level),
        minimum_false_reject_denominator=minimum_zero_error_denominator(fr_limit, confidence_level=confidence_level),
    )


__all__ = [
    "FALSE_ACCEPT_LIMITS",
    "FALSE_REJECT_LIMITS",
    "RateClass",
    "RateResult",
    "RateStage",
    "StratumRates",
    "classify_rate",
    "minimum_zero_error_denominator",
    "stratum_rates",
]
