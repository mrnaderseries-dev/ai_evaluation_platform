"""Phase 3 slice 1: per-rate trichotomy, minimum sizes and the plan's worked examples (section 5)."""

from __future__ import annotations

import inspect
import math

import pytest

from ai_eval_platform.statistics.confidence import wilson_interval
from ai_eval_platform.validation import rates
from ai_eval_platform.validation.rates import (
    FALSE_ACCEPT_LIMITS,
    FALSE_REJECT_LIMITS,
    RateClass,
    RateStage,
    classify_rate,
    minimum_zero_error_denominator,
    stratum_rates,
)
from ai_eval_platform.validation.judge_outcomes import StratumCounts

C = 0.95
Z_SQUARED = 3.8414588206941236


def counts(bad, false_accept, good, false_reject, *, bad_unreadable=0, bad_abstain=0, excluded=0):
    return StratumCounts(
        bad=bad,
        good=good,
        excluded_unclear=excluded,
        false_accept=false_accept,
        false_reject=false_reject,
        bad_unreadable=bad_unreadable,
        bad_abstain=bad_abstain,
        ambiguous_verdict_count=0,
        outcome_counts_by_label={},
    )


def test_confidence_is_an_explicit_keyword_argument_without_default():
    for function in (classify_rate, minimum_zero_error_denominator, stratum_rates):
        parameter = inspect.signature(function).parameters["confidence_level"]
        assert parameter.kind is inspect.Parameter.KEYWORD_ONLY
        assert parameter.default is inspect.Parameter.empty
    with pytest.raises(TypeError):
        classify_rate(1, 10, 0.1)


def test_the_limits_are_the_approved_requirement_limits():
    assert FALSE_ACCEPT_LIMITS == {"HIGH": 0.05, "MEDIUM": 0.10, "LOW": 0.15}
    assert FALSE_REJECT_LIMITS == {"HIGH": 0.15, "MEDIUM": 0.15, "LOW": 0.15}


def test_the_risk_levels_match_the_case_classification_vocabulary():
    from ai_eval_platform.cases.classification import Risk

    assert set(FALSE_ACCEPT_LIMITS) == {risk.value for risk in Risk}


@pytest.mark.parametrize(
    ("k", "n"), [(0, 1), (1, 1), (0, 5), (5, 5), (1, 3), (2, 10), (17, 100), (99, 100), (1, 1000)]
)
def test_the_bounds_are_those_of_the_existing_wilson_helper(k, n):
    result = classify_rate(k, n, 0.5, confidence_level=C)
    reference = wilson_interval(k, n, C)
    assert (result.lower, result.upper) == (reference.lower_bound, reference.upper_bound)
    assert result.confidence_level == C


def test_changing_the_confidence_changes_the_interval():
    assert classify_rate(2, 10, 0.5, confidence_level=0.90).upper < classify_rate(2, 10, 0.5, confidence_level=C).upper


def test_pass_breach_and_undecided():
    assert classify_rate(0, 100, 0.05, confidence_level=C).classification is RateClass.PASS
    assert classify_rate(17, 100, 0.05, confidence_level=C).classification is RateClass.BREACH
    assert classify_rate(2, 100, 0.05, confidence_level=C).classification is RateClass.UNDECIDED


def test_zero_errors_on_ten_bad_answers_is_undecided_not_rejected():
    result = classify_rate(0, 10, FALSE_ACCEPT_LIMITS["HIGH"], confidence_level=C)
    assert result.lower == 0.0
    assert result.upper == pytest.approx(Z_SQUARED / (10 + Z_SQUARED))
    assert result.classification is RateClass.UNDECIDED


def test_a_zero_denominator_is_undecided_with_no_interval():
    result = classify_rate(0, 0, 0.15, confidence_level=C)
    assert (result.lower, result.upper, result.classification) == (None, None, RateClass.UNDECIDED)


def test_an_upper_bound_equal_to_the_limit_passes():
    upper = wilson_interval(3, 60, C).upper_bound
    assert classify_rate(3, 60, upper, confidence_level=C).classification is RateClass.PASS
    assert classify_rate(3, 60, math.nextafter(upper, 0.0), confidence_level=C).classification is RateClass.UNDECIDED


def test_a_lower_bound_equal_to_the_limit_is_not_a_breach():
    lower = wilson_interval(20, 60, C).lower_bound
    assert classify_rate(20, 60, lower, confidence_level=C).classification is RateClass.UNDECIDED
    assert classify_rate(20, 60, math.nextafter(lower, 0.0), confidence_level=C).classification is RateClass.BREACH


@pytest.mark.parametrize(
    ("arguments", "error"),
    [
        ((-1, 10, 0.1), ValueError),
        ((11, 10, 0.1), ValueError),
        ((1, -1, 0.1), ValueError),
        ((1, 10, 0.0), ValueError),
        ((1, 10, 1.0), ValueError),
        ((1, 10, float("nan")), ValueError),
        ((True, 10, 0.1), TypeError),
        ((1.0, 10, 0.1), TypeError),
    ],
)
def test_invalid_rate_arguments_are_refused(arguments, error):
    with pytest.raises(error):
        classify_rate(*arguments, confidence_level=C)


@pytest.mark.parametrize("confidence", [0.0, 1.0, float("nan"), True])
def test_an_invalid_confidence_is_refused(confidence):
    with pytest.raises((TypeError, ValueError)):
        classify_rate(1, 10, 0.1, confidence_level=confidence)


MINIMA = [
    (0.05, 72.987717593188, 73, 0.049992007956, 0.050651172596),
    (0.10, 34.573129386247, 35, 0.098900992324, 0.101514554153),
    (0.15, 21.768266650600, 22, 0.148654874609, 0.154639018925),
]


@pytest.mark.parametrize(("limit", "raw", "n_min", "upper_at", "upper_before"), MINIMA)
def test_minimum_zero_error_denominators_follow_the_formula(limit, raw, n_min, upper_at, upper_before):
    assert Z_SQUARED * (1 - limit) / limit == pytest.approx(raw, abs=1e-9)
    assert minimum_zero_error_denominator(limit, confidence_level=C) == n_min
    assert wilson_interval(0, n_min, C).upper_bound == pytest.approx(upper_at, abs=1e-12)
    assert wilson_interval(0, n_min - 1, C).upper_bound == pytest.approx(upper_before, abs=1e-12)
    assert classify_rate(0, n_min, limit, confidence_level=C).classification is RateClass.PASS
    assert classify_rate(0, n_min - 1, limit, confidence_level=C).classification is RateClass.UNDECIDED


def test_the_minimum_sizes_per_risk_level():
    assert {level: minimum_zero_error_denominator(limit, confidence_level=C) for level, limit in FALSE_ACCEPT_LIMITS.items()} == {
        "HIGH": 73,
        "MEDIUM": 35,
        "LOW": 22,
    }
    assert {minimum_zero_error_denominator(limit, confidence_level=C) for limit in FALSE_REJECT_LIMITS.values()} == {22}


def test_the_minimum_sizes_are_not_written_as_constants():
    source = inspect.getsource(rates)
    for value in ("73", "35", "22"):
        assert value not in source


@pytest.mark.parametrize("n", range(1, 200))
def test_no_denominator_below_the_minimum_can_pass(n):
    for limit in (0.05, 0.10, 0.15):
        n_min = minimum_zero_error_denominator(limit, confidence_level=C)
        passing = any(classify_rate(k, n, limit, confidence_level=C).classification is RateClass.PASS for k in range(n + 1))
        assert passing == (n >= n_min)


WORKED = {
    2: (0.005502, 0.070012),
    4: (0.015663, 0.098371),
    5: (0.021544, 0.111750),
    7: (0.034319, 0.137495),
    10: (0.055229, 0.174366),
    16: (0.100953, 0.244203),
    17: (0.108936, 0.255480),
    25: (0.175452, 0.343045),
}


@pytest.mark.parametrize(("k", "bounds"), WORKED.items())
def test_worked_example_bounds(k, bounds):
    result = classify_rate(k, 100, 0.5, confidence_level=C)
    assert result.lower == pytest.approx(bounds[0], abs=5e-7)
    assert result.upper == pytest.approx(bounds[1], abs=5e-7)


@pytest.mark.parametrize(
    ("level", "fa", "fr", "fa_class", "fr_class", "stage"),
    [
        ("HIGH", 2, 5, RateClass.UNDECIDED, RateClass.PASS, RateStage.INCONCLUSIVE),
        ("MEDIUM", 4, 10, RateClass.PASS, RateClass.UNDECIDED, RateStage.INCONCLUSIVE),
        ("LOW", 7, 5, RateClass.PASS, RateClass.PASS, RateStage.ALL_PASS),
        ("HIGH", 17, 5, RateClass.BREACH, RateClass.PASS, RateStage.BREACH),
        ("MEDIUM", 16, 5, RateClass.BREACH, RateClass.PASS, RateStage.BREACH),
        ("LOW", 25, 5, RateClass.BREACH, RateClass.PASS, RateStage.BREACH),
    ],
)
def test_worked_examples_of_section_5_7(level, fa, fr, fa_class, fr_class, stage):
    result = stratum_rates(counts(100, fa, 100, fr), level, confidence_level=C)
    assert result.false_accept_all.classification is fa_class
    assert result.false_accept_sensitivity.classification is fa_class
    assert result.false_reject.classification is fr_class
    assert result.stage is stage
    assert result.false_accept_all.limit == FALSE_ACCEPT_LIMITS[level]
    assert result.false_reject.limit == 0.15


def test_the_sensitivity_calculation_excludes_unreadable_and_abstain_bad_answers():
    result = stratum_rates(counts(40, 1, 30, 0, bad_unreadable=8, bad_abstain=2), "MEDIUM", confidence_level=C)
    assert (result.false_accept_all.count, result.false_accept_all.denominator) == (1, 40)
    assert (result.false_accept_sensitivity.count, result.false_accept_sensitivity.denominator) == (1, 30)


def test_a_breach_in_the_sensitivity_calculation_alone_rejects():
    data = counts(100, 9, 100, 5, bad_unreadable=60)
    result = stratum_rates(data, "MEDIUM", confidence_level=C)
    assert result.false_accept_all.classification is not RateClass.BREACH
    assert result.false_accept_sensitivity.classification is RateClass.BREACH
    assert result.stage is RateStage.BREACH


def test_all_pass_needs_every_denominator_at_its_minimum():
    passing = stratum_rates(counts(73, 0, 22, 0), "HIGH", confidence_level=C)
    assert passing.stage is RateStage.ALL_PASS
    short_sensitivity = stratum_rates(counts(73, 0, 22, 0, bad_unreadable=1), "HIGH", confidence_level=C)
    assert short_sensitivity.false_accept_all.classification is RateClass.PASS
    assert short_sensitivity.false_accept_sensitivity.classification is RateClass.UNDECIDED
    assert short_sensitivity.stage is RateStage.INCONCLUSIVE
    assert stratum_rates(counts(73, 0, 21, 0), "HIGH", confidence_level=C).stage is RateStage.INCONCLUSIVE


def test_zero_denominators_are_inconclusive_never_pass():
    result = stratum_rates(counts(0, 0, 0, 0, excluded=5), "LOW", confidence_level=C)
    assert result.stage is RateStage.INCONCLUSIVE
    assert result.false_accept_all.classification is RateClass.UNDECIDED


def test_an_unknown_risk_level_is_refused():
    with pytest.raises(ValueError):
        stratum_rates(counts(10, 0, 10, 0), "high", confidence_level=C)


def test_the_pilot_scorer_and_the_registry_agree_on_fails_versus_breach():
    from tools.pilot import score_claim_support as scorer

    for limit in (0.05, 0.10, 0.15):
        for n in range(1, 61):
            for k in range(n + 1):
                pilot = scorer.rate_entry(k, n, limit)["result"]
                registry = classify_rate(k, n, limit, confidence_level=scorer.CONFIDENCE_LEVEL).classification
                assert (pilot == scorer.FAILS) == (registry is RateClass.BREACH), (k, n, limit)
                assert pilot in {scorer.FAILS, scorer.NOT_DECIDED}
