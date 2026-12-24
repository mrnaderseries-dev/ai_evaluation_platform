from __future__ import annotations

from collections.abc import Sequence
from math import isfinite
from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field
from scipy.stats import binom, norm

from .comparison import holm_adjust

METHOD_VERSION = "paired-gate/2"

GateStatus = Literal[
    "NON_INFERIOR",
    "MEANINGFUL_REGRESSION",
    "UNDERPOWERED",
    "UNMEASURABLE",
]
MetricScale = Literal["binary", "bounded_continuous"]

INDEPENDENCE_LIMITATION = (
    "Cases are assumed independent; clustering of cases (shared source "
    "documents, templates) is not modelled, so intervals may be too narrow."
)
SYMMETRY_LIMITATION = (
    "The studentized sign-flip test at a non-zero margin is exact only for "
    "paired differences symmetric about the margin; for skewed differences "
    "its error rates are approximate."
)

_BISECTION_STEPS = 80
_Z_UPPER = 40.0


def _validate_count(value: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, np.integer)):
        raise TypeError(f"{name} must be an integer")
    if value < 0:
        raise ValueError(f"{name} must be non-negative")
    return int(value)


def _validate_probability(value: float, name: str, *, upper: float = 1.0) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a real number")
    number = float(value)
    if not isfinite(number) or not 0.0 < number < upper:
        raise ValueError(f"{name} must be finite and between 0 and {upper:g}")
    return number


def _validate_margin(value: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError("margin must be a real number")
    number = float(value)
    if not isfinite(number) or number <= 0.0:
        raise ValueError("margin must be finite and positive")
    return number


def one_sided_z(alpha: float) -> float:
    return float(norm.isf(_validate_probability(alpha, "alpha", upper=0.5)))


class McNemarResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    regressions: int = Field(ge=0)
    improvements: int = Field(ge=0)
    two_sided_mid_p: float = Field(ge=0, le=1)
    one_sided_regression_mid_p: float = Field(ge=0, le=1)
    two_sided_exact_p: float = Field(ge=0, le=1)


def mcnemar_mid_p(regressions: int, improvements: int) -> McNemarResult:
    b = _validate_count(regressions, "regressions")
    c = _validate_count(improvements, "improvements")
    discordant = b + c

    if discordant == 0:
        return McNemarResult(
            regressions=0,
            improvements=0,
            two_sided_mid_p=1.0,
            one_sided_regression_mid_p=1.0,
            two_sided_exact_p=1.0,
        )

    smaller = min(b, c)
    lower_tail = float(binom.cdf(smaller, discordant, 0.5))
    point = float(binom.pmf(smaller, discordant, 0.5))
    two_sided_exact = min(1.0, 2.0 * lower_tail)
    two_sided_mid = min(1.0, 2.0 * lower_tail - point)
    below = float(binom.cdf(c - 1, discordant, 0.5)) if c > 0 else 0.0
    at = float(binom.pmf(c, discordant, 0.5))
    one_sided = min(1.0, below + 0.5 * at)

    return McNemarResult(
        regressions=b,
        improvements=c,
        two_sided_mid_p=max(0.0, two_sided_mid),
        one_sided_regression_mid_p=max(0.0, one_sided),
        two_sided_exact_p=two_sided_exact,
    )


def _wilson_bounds(successes, total, z):
    successes = np.asarray(successes, dtype=float)
    total = np.asarray(total, dtype=float)
    z = np.asarray(z, dtype=float)
    proportion = successes / total
    z_squared = z * z
    denominator = 1.0 + z_squared / total
    center = (proportion + z_squared / (2.0 * total)) / denominator
    half_width = (
        z
        * np.sqrt(
            proportion * (1.0 - proportion) / total
            + z_squared / (4.0 * total * total)
        )
        / denominator
    )
    lower = np.minimum(np.maximum(0.0, center - half_width), proportion)
    upper = np.maximum(np.minimum(1.0, center + half_width), proportion)
    return lower, upper


def _phi(both, first_only, second_only, neither):
    both = np.asarray(both, dtype=float)
    first_only = np.asarray(first_only, dtype=float)
    second_only = np.asarray(second_only, dtype=float)
    neither = np.asarray(neither, dtype=float)
    total = both + first_only + second_only + neither
    marginal_product = (
        (both + first_only)
        * (second_only + neither)
        * (both + second_only)
        * (first_only + neither)
    )
    numerator = both * neither - first_only * second_only
    numerator = np.where(
        numerator > 0.0,
        np.maximum(numerator - total / 2.0, 0.0),
        numerator,
    )
    with np.errstate(divide="ignore", invalid="ignore"):
        phi = np.where(
            marginal_product > 0.0,
            numerator / np.sqrt(np.where(marginal_product > 0.0, marginal_product, 1.0)),
            0.0,
        )
    return phi


def newcombe_bounds_array(both, first_only, second_only, neither, z):
    both = np.asarray(both, dtype=float)
    first_only = np.asarray(first_only, dtype=float)
    second_only = np.asarray(second_only, dtype=float)
    neither = np.asarray(neither, dtype=float)
    total = both + first_only + second_only + neither
    first = (both + first_only) / total
    second = (both + second_only) / total
    first_lower, first_upper = _wilson_bounds(both + first_only, total, z)
    second_lower, second_upper = _wilson_bounds(both + second_only, total, z)
    phi = _phi(both, first_only, second_only, neither)
    difference = first - second
    lower_term = (
        (first - first_lower) ** 2
        - 2.0 * phi * (first - first_lower) * (second_upper - second)
        + (second_upper - second) ** 2
    )
    upper_term = (
        (first_upper - first) ** 2
        - 2.0 * phi * (first_upper - first) * (second - second_lower)
        + (second - second_lower) ** 2
    )
    lower = difference - np.sqrt(np.maximum(lower_term, 0.0))
    upper = difference + np.sqrt(np.maximum(upper_term, 0.0))
    return np.maximum(lower, -1.0), np.minimum(upper, 1.0)


def _validate_table(both, first_only, second_only, neither) -> tuple[int, int, int, int]:
    cells = (
        _validate_count(both, "both"),
        _validate_count(first_only, "first_only"),
        _validate_count(second_only, "second_only"),
        _validate_count(neither, "neither"),
    )
    if sum(cells) == 0:
        raise ValueError("a paired table needs at least one pair")
    return cells


def newcombe_paired_interval(
    both: int,
    first_only: int,
    second_only: int,
    neither: int,
    *,
    confidence_level: float,
) -> tuple[float, float]:
    cells = _validate_table(both, first_only, second_only, neither)
    level = _validate_probability(confidence_level, "confidence_level")
    z = float(norm.isf((1.0 - level) / 2.0))
    lower, upper = newcombe_bounds_array(*cells, z)
    return float(lower), float(upper)


def _bisect_z(evaluate, target, count):
    low = np.zeros(count)
    high = np.full(count, _Z_UPPER)
    for _ in range(_BISECTION_STEPS):
        middle = (low + high) / 2.0
        below = evaluate(middle) < target
        low = np.where(below, middle, low)
        high = np.where(below, high, middle)
    return (low + high) / 2.0


def newcombe_margin_p_values_array(both, first_only, second_only, neither, margin):
    both = np.atleast_1d(np.asarray(both, dtype=float))
    first_only = np.atleast_1d(np.asarray(first_only, dtype=float))
    second_only = np.atleast_1d(np.asarray(second_only, dtype=float))
    neither = np.atleast_1d(np.asarray(neither, dtype=float))
    total = both + first_only + second_only + neither
    difference = (first_only - second_only) / total
    count = difference.shape[0]
    target = -float(margin)

    z_upper = _bisect_z(
        lambda z: newcombe_bounds_array(both, first_only, second_only, neither, z)[1],
        target,
        count,
    )
    z_lower = _bisect_z(
        lambda z: -newcombe_bounds_array(both, first_only, second_only, neither, z)[0],
        -target,
        count,
    )
    regression = np.where(
        difference < target,
        norm.sf(z_upper),
        np.where(difference > target, norm.cdf(z_lower), 0.5),
    )
    return regression, 1.0 - regression


def newcombe_margin_p_values(
    both: int,
    first_only: int,
    second_only: int,
    neither: int,
    *,
    margin: float,
) -> tuple[float, float]:
    cells = _validate_table(both, first_only, second_only, neither)
    regression, noninferiority = newcombe_margin_p_values_array(
        *cells, _validate_margin(margin)
    )
    return float(regression[0]), float(noninferiority[0])


def _tango_terms(baseline_only, candidate_only, n, margin):
    b = np.asarray(baseline_only, dtype=float)
    c = np.asarray(candidate_only, dtype=float)
    total = np.asarray(n, dtype=float)
    shift = -float(margin)
    a_term = 2.0 * total
    b_term = -c - b + (2.0 * total - c + b) * shift
    c_term = -b * shift * (1.0 - shift)
    restricted = (np.sqrt(np.maximum(b_term * b_term - 4.0 * a_term * c_term, 0.0)) - b_term) / (2.0 * a_term)
    variance = total * (2.0 * restricted + shift * (1.0 - shift))
    statistic = (c - b - total * shift) / np.sqrt(variance)
    return restricted, statistic


def tango_noninferiority_p_array(baseline_only, candidate_only, n, margin):
    _restricted, statistic = _tango_terms(baseline_only, candidate_only, n, _validate_margin(margin))
    return norm.sf(statistic)


def _validate_tango_counts(baseline_only, candidate_only, n):
    b = _validate_count(baseline_only, "baseline_only")
    c = _validate_count(candidate_only, "candidate_only")
    total = _validate_count(n, "n")
    if total < 1 or b + c > total:
        raise ValueError("n must be positive and at least baseline_only + candidate_only")
    return b, c, total


def tango_noninferiority_p(baseline_only: int, candidate_only: int, n: int, *, margin: float) -> float:
    b, c, total = _validate_tango_counts(baseline_only, candidate_only, n)
    return float(tango_noninferiority_p_array(b, c, total, margin))


def tango_restricted_baseline_only_probability(baseline_only: int, candidate_only: int, n: int, *, margin: float) -> float:
    b, c, total = _validate_tango_counts(baseline_only, candidate_only, n)
    restricted, _statistic = _tango_terms(b, c, total, _validate_margin(margin))
    return float(restricted)


class BinaryPairedEstimate(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    scale: Literal["binary"] = "binary"
    n_pairs: int = Field(ge=1)
    both_pass: int = Field(ge=0)
    candidate_only_pass: int = Field(ge=0)
    baseline_only_pass: int = Field(ge=0)
    neither_pass: int = Field(ge=0)
    estimate: float = Field(ge=-1, le=1)
    lower: float = Field(ge=-1, le=1)
    upper: float = Field(ge=-1, le=1)
    confidence_level: float = Field(gt=0, lt=1)
    margin: float = Field(gt=0)
    p_margin_regression: float = Field(ge=0, le=1)
    p_noninferiority: float = Field(ge=0, le=1)
    p_noninferiority_tango: float = Field(ge=0, le=1)
    p_zero_regression: float = Field(ge=0, le=1)
    p_zero_two_sided: float = Field(ge=0, le=1)
    interval_method: Literal["newcombe_hybrid_score_method10"] = (
        "newcombe_hybrid_score_method10"
    )
    margin_test_method: Literal["newcombe_interval_inversion"] = (
        "newcombe_interval_inversion"
    )
    zero_test_method: Literal["mcnemar_mid_p"] = "mcnemar_mid_p"
    noninferiority_test_method: Literal["tango_score"] = "tango_score"


def _binary_value(value: float) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("scale_violation: binary values must be 0.0 or 1.0")
    number = float(value)
    if number == 1.0:
        return 1
    if number == 0.0:
        return 0
    raise ValueError("scale_violation: binary values must be 0.0 or 1.0")


def binary_paired_estimate(
    baseline: Sequence[float],
    candidate: Sequence[float],
    *,
    margin: float,
    alpha: float,
) -> BinaryPairedEstimate:
    if len(baseline) != len(candidate):
        raise ValueError("baseline and candidate must have the same number of pairs")
    if not baseline:
        raise ValueError("a paired estimate needs at least one pair")
    delta = _validate_margin(margin)
    z = one_sided_z(alpha)
    both = candidate_only = baseline_only = neither = 0
    for base_value, cand_value in zip(baseline, candidate):
        base = _binary_value(base_value)
        cand = _binary_value(cand_value)
        if base and cand:
            both += 1
        elif cand:
            candidate_only += 1
        elif base:
            baseline_only += 1
        else:
            neither += 1
    total = both + candidate_only + baseline_only + neither
    lower, upper = newcombe_bounds_array(both, candidate_only, baseline_only, neither, z)
    regression, noninferiority = newcombe_margin_p_values_array(
        both, candidate_only, baseline_only, neither, delta
    )
    zero = mcnemar_mid_p(baseline_only, candidate_only)
    return BinaryPairedEstimate(
        n_pairs=total,
        both_pass=both,
        candidate_only_pass=candidate_only,
        baseline_only_pass=baseline_only,
        neither_pass=neither,
        estimate=(candidate_only - baseline_only) / total,
        lower=float(lower),
        upper=float(upper),
        confidence_level=1.0 - 2.0 * float(alpha),
        margin=delta,
        p_margin_regression=float(regression[0]),
        p_noninferiority=float(noninferiority[0]),
        p_noninferiority_tango=float(
            tango_noninferiority_p_array(baseline_only, candidate_only, total, delta)
        ),
        p_zero_regression=zero.one_sided_regression_mid_p,
        p_zero_two_sided=zero.two_sided_mid_p,
    )


def sign_matrix(n: int, *, resamples: int, seed: int, exact_max_pairs: int):
    n = _validate_count(n, "n")
    if n < 1:
        raise ValueError("a sign matrix needs at least one pair")
    if n <= exact_max_pairs:
        patterns = np.arange(2**n, dtype=np.int64)[:, None]
        bits = (patterns >> np.arange(n, dtype=np.int64)[None, :]) & 1
        return (1 - 2 * bits).astype(np.int8), True
    generator = np.random.Generator(np.random.PCG64(seed))
    draws = generator.integers(0, 2, size=(resamples, n), dtype=np.int8)
    return (1 - 2 * draws).astype(np.int8), False


def _studentized(values):
    count = values.shape[-1]
    mean = values.mean(axis=-1)
    spread = values.std(axis=-1, ddof=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        statistic = mean / (spread / np.sqrt(count))
    return np.where(np.isnan(statistic), 0.0, statistic)


_CHUNK = 4096


def signflip_p_values(differences, d0: float, signs, exact: bool) -> tuple[float, float]:
    shifted = np.asarray(differences, dtype=float) - float(d0)
    observed = float(_studentized(shifted[None, :])[0])
    at_or_below = 0
    at_or_above = 0
    tolerance = 1e-12 * max(1.0, abs(observed))
    for start in range(0, signs.shape[0], _CHUNK):
        block = signs[start : start + _CHUNK].astype(float) * shifted[None, :]
        statistics = _studentized(block)
        at_or_below += int(np.sum(statistics <= observed + tolerance))
        at_or_above += int(np.sum(statistics >= observed - tolerance))
    if exact:
        total = signs.shape[0]
        return at_or_below / total, at_or_above / total
    total = signs.shape[0] + 1
    return (1 + at_or_below) / total, (1 + at_or_above) / total


class ContinuousPairedEstimate(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    scale: Literal["bounded_continuous"] = "bounded_continuous"
    n_pairs: int = Field(ge=1)
    estimate: float
    standard_deviation: float = Field(ge=0)
    zero_variance: bool
    lower: float | None = None
    upper: float | None = None
    confidence_level: float = Field(gt=0, lt=1)
    margin: float = Field(gt=0)
    p_margin_regression: float | None = Field(default=None, ge=0, le=1)
    p_noninferiority: float | None = Field(default=None, ge=0, le=1)
    p_zero_regression: float | None = Field(default=None, ge=0, le=1)
    exact_enumeration: bool
    resamples: int = Field(ge=1)
    seed: int = Field(ge=0)
    test_method: Literal["studentized_sign_flip"] = "studentized_sign_flip"
    interval_method: Literal["studentized_sign_flip_inversion"] = (
        "studentized_sign_flip_inversion"
    )


def _invert(differences, signs, exact, alpha, low, high, side):
    for _ in range(_BISECTION_STEPS // 2):
        middle = (low + high) / 2.0
        p_low, p_high = signflip_p_values(differences, middle, signs, exact)
        if side == "lower":
            if p_high <= alpha:
                low = middle
            else:
                high = middle
        else:
            if p_low <= alpha:
                high = middle
            else:
                low = middle
    return (low + high) / 2.0


def continuous_paired_estimate(
    differences: Sequence[float],
    *,
    margin: float,
    alpha: float,
    difference_range: float,
    resamples: int,
    seed: int,
    exact_max_pairs: int,
) -> ContinuousPairedEstimate:
    values = np.asarray([float(value) for value in differences], dtype=float)
    if values.size == 0:
        raise ValueError("a paired estimate needs at least one pair")
    if not np.all(np.isfinite(values)):
        raise ValueError("paired differences must be finite")
    delta = _validate_margin(margin)
    level_alpha = _validate_probability(alpha, "alpha", upper=0.5)
    span = float(difference_range)
    if not isfinite(span) or span <= 0.0:
        raise ValueError("difference_range must be finite and positive")
    if np.any(np.abs(values) > span):
        raise ValueError("a paired difference lies outside difference_range")
    estimate = float(values.mean())
    deviation = float(values.std(ddof=1)) if values.size > 1 else 0.0
    zero_variance = bool(np.all(values == values[0]))
    signs, exact = sign_matrix(
        values.size,
        resamples=resamples,
        seed=seed,
        exact_max_pairs=exact_max_pairs,
    )
    common = dict(
        n_pairs=int(values.size),
        estimate=estimate,
        standard_deviation=deviation,
        zero_variance=zero_variance,
        confidence_level=1.0 - 2.0 * level_alpha,
        margin=delta,
        exact_enumeration=exact,
        resamples=int(signs.shape[0]),
        seed=int(seed),
    )
    if zero_variance or values.size < 2:
        return ContinuousPairedEstimate(**common)
    margin_low, margin_high = signflip_p_values(values, -delta, signs, exact)
    zero_low, _zero_high = signflip_p_values(values, 0.0, signs, exact)
    lower = _invert(values, signs, exact, level_alpha, -span, estimate, "lower")
    upper = _invert(values, signs, exact, level_alpha, estimate, span, "upper")
    return ContinuousPairedEstimate(
        **common,
        lower=lower,
        upper=upper,
        p_margin_regression=margin_low,
        p_noninferiority=margin_high,
        p_zero_regression=zero_low,
    )


class GateMetricInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    metric_name: str = Field(min_length=1)
    scale: MetricScale
    margin: float = Field(gt=0)
    unmeasurable_reasons: tuple[str, ...] = ()
    estimate: BinaryPairedEstimate | ContinuousPairedEstimate | None = None


class GateMetricResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    metric_name: str
    scale: MetricScale
    status: GateStatus
    reasons: tuple[str, ...] = ()
    margin: float
    n_pairs: int = Field(ge=0)
    estimate: BinaryPairedEstimate | ContinuousPairedEstimate | None = None
    p_margin_regression_adjusted: float = Field(ge=0, le=1)
    p_zero_regression_adjusted: float = Field(ge=0, le=1)
    regression_detected: bool
    limitations: tuple[str, ...] = ()


def classify_gate(
    metrics: Sequence[GateMetricInput],
    *,
    alpha: float,
    min_effective_pairs: int,
    min_pairs_continuous_noninferiority: int,
) -> tuple[GateMetricResult, ...]:
    level_alpha = _validate_probability(alpha, "alpha", upper=0.5)
    names = [item.metric_name for item in metrics]
    if len(set(names)) != len(names):
        raise ValueError("gating metrics must be unique")
    ordered = sorted(metrics, key=lambda item: item.metric_name)
    expected_level = 1.0 - 2.0 * level_alpha
    for item in ordered:
        if item.estimate is None:
            continue
        if abs(item.estimate.margin - item.margin) > 1e-12:
            raise ValueError(
                f"metric '{item.metric_name}': the estimate was computed with margin "
                f"{item.estimate.margin!r} but the gate declares margin {item.margin!r}"
            )
        if abs(item.estimate.confidence_level - expected_level) > 1e-12:
            raise ValueError(
                f"metric '{item.metric_name}': the estimate was computed with alpha "
                f"{(1.0 - item.estimate.confidence_level) / 2.0!r} but the gate uses alpha {level_alpha!r}"
            )

    unmeasurable: dict[str, tuple[str, ...]] = {}
    for item in ordered:
        reasons = list(item.unmeasurable_reasons)
        if item.estimate is None and not reasons:
            reasons.append("no_estimate")
        if item.estimate is not None:
            if item.estimate.scale != item.scale:
                reasons.append("scale_violation")
            if item.estimate.n_pairs < min_effective_pairs:
                reasons.append("effective_pairs_below_minimum")
        unmeasurable[item.metric_name] = tuple(sorted(set(reasons)))

    margin_p: list[float] = []
    zero_p: list[float] = []
    for item in ordered:
        estimate = item.estimate
        usable = not unmeasurable[item.metric_name] and estimate is not None
        if usable and estimate.p_margin_regression is not None:
            margin_p.append(float(estimate.p_margin_regression))
            zero_p.append(float(estimate.p_zero_regression))
        else:
            margin_p.append(1.0)
            zero_p.append(1.0)
    margin_adjusted = holm_adjust(margin_p)
    zero_adjusted = holm_adjust(zero_p)

    results: list[GateMetricResult] = []
    for index, item in enumerate(ordered):
        estimate = item.estimate
        reasons = list(unmeasurable[item.metric_name])
        limitations = [INDEPENDENCE_LIMITATION]
        if item.scale == "bounded_continuous":
            limitations.append(SYMMETRY_LIMITATION)
        if reasons:
            status: GateStatus = "UNMEASURABLE"
        elif isinstance(estimate, ContinuousPairedEstimate) and estimate.zero_variance:
            status = "UNDERPOWERED"
            reasons.append("no_variation_in_paired_differences")
        elif _non_inferior(item, estimate, level_alpha, min_pairs_continuous_noninferiority):
            status = "NON_INFERIOR"
        elif margin_adjusted[index] < level_alpha:
            status = "MEANINGFUL_REGRESSION"
        else:
            status = "UNDERPOWERED"
            if (
                isinstance(estimate, ContinuousPairedEstimate)
                and estimate.n_pairs < min_pairs_continuous_noninferiority
            ):
                reasons.append("continuous_sample_too_small_for_noninferiority")
            else:
                reasons.append("noninferiority_not_shown")
        detected = status != "UNMEASURABLE" and zero_adjusted[index] < level_alpha
        results.append(
            GateMetricResult(
                metric_name=item.metric_name,
                scale=item.scale,
                status=status,
                reasons=tuple(reasons),
                margin=item.margin,
                n_pairs=estimate.n_pairs if estimate is not None else 0,
                estimate=estimate,
                p_margin_regression_adjusted=float(margin_adjusted[index]),
                p_zero_regression_adjusted=float(zero_adjusted[index]),
                regression_detected=detected,
                limitations=tuple(limitations),
            )
        )
    return tuple(results)


def _non_inferior(item, estimate, alpha, min_pairs_continuous) -> bool:
    if isinstance(estimate, BinaryPairedEstimate):
        return estimate.lower > -item.margin and estimate.p_noninferiority_tango < alpha
    if isinstance(estimate, ContinuousPairedEstimate):
        if estimate.n_pairs < min_pairs_continuous:
            return False
        return estimate.p_noninferiority is not None and estimate.p_noninferiority < alpha
    return False


__all__ = [
    "BinaryPairedEstimate",
    "ContinuousPairedEstimate",
    "GateMetricInput",
    "GateMetricResult",
    "GateStatus",
    "INDEPENDENCE_LIMITATION",
    "METHOD_VERSION",
    "McNemarResult",
    "MetricScale",
    "SYMMETRY_LIMITATION",
    "binary_paired_estimate",
    "classify_gate",
    "continuous_paired_estimate",
    "mcnemar_mid_p",
    "newcombe_bounds_array",
    "newcombe_margin_p_values",
    "newcombe_margin_p_values_array",
    "newcombe_paired_interval",
    "one_sided_z",
    "sign_matrix",
    "signflip_p_values",
    "tango_noninferiority_p",
    "tango_noninferiority_p_array",
    "tango_restricted_baseline_only_probability",
]
