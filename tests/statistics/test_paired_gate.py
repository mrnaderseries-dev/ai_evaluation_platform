from __future__ import annotations

import itertools

import numpy as np
import pytest
from scipy.stats import norm

from ai_eval_platform.statistics.confidence import wilson_interval
from ai_eval_platform.statistics.paired_gate import (
    INDEPENDENCE_LIMITATION,
    METHOD_VERSION,
    BinaryPairedEstimate,
    ContinuousPairedEstimate,
    GateMetricInput,
    binary_paired_estimate,
    classify_gate,
    continuous_paired_estimate,
    mcnemar_mid_p,
    newcombe_bounds_array,
    newcombe_margin_p_values,
    newcombe_margin_p_values_array,
    newcombe_paired_interval,
    sign_matrix,
    signflip_p_values,
    tango_noninferiority_p,
    tango_restricted_baseline_only_probability,
)
from ai_eval_platform.statistics.paired_gate import _wilson_bounds

ALPHA = 0.05


def _vectors(both, baseline_only, candidate_only, neither):
    baseline = [1.0] * both + [1.0] * baseline_only + [0.0] * candidate_only + [0.0] * neither
    candidate = [1.0] * both + [0.0] * baseline_only + [1.0] * candidate_only + [0.0] * neither
    return baseline, candidate


def _classify(*inputs, min_pairs=15, min_continuous=100):
    return {
        r.metric_name: r
        for r in classify_gate(
            inputs,
            alpha=ALPHA,
            min_effective_pairs=min_pairs,
            min_pairs_continuous_noninferiority=min_continuous,
        )
    }


def test_method_version_is_pinned():
    assert METHOD_VERSION == "paired-gate/2"


@pytest.mark.parametrize(
    ("baseline_only", "candidate_only", "n", "margin", "expected"),
    [(10, 2, 100, 0.03, 0.0628), (10, 2, 100, 0.01, 0.0193)],
)
def test_tango_reproduces_the_reviewer_lower_tail_values(baseline_only, candidate_only, n, margin, expected):
    assert round(1.0 - tango_noninferiority_p(baseline_only, candidate_only, n, margin=margin), 4) == expected


@pytest.mark.parametrize(("n", "expected"), [(50, 0.0524), (52, 0.0490)])
def test_tango_without_discordance_reproduces_the_reviewer_values(n, expected):
    assert round(tango_noninferiority_p(0, 0, n, margin=0.05), 4) == expected


@pytest.mark.parametrize(
    ("baseline_only", "candidate_only", "n", "margin"),
    [(10, 2, 100, 0.03), (7, 3, 60, 0.05), (0, 5, 40, 0.1), (20, 15, 300, 0.03), (0, 0, 50, 0.05)],
)
def test_tango_restricted_estimate_is_the_constrained_maximum_likelihood(baseline_only, candidate_only, n, margin):
    from scipy.optimize import minimize_scalar

    shift = -margin
    concordant = n - baseline_only - candidate_only

    def negative_log_likelihood(p):
        terms = [(baseline_only, p), (candidate_only, p + shift), (concordant, 1 - 2 * p - shift)]
        total = 0.0
        for count, probability in terms:
            if count:
                if probability <= 0:
                    return 1e300
                total -= count * np.log(probability)
        return total

    lower = max(0.0, -shift)
    upper = (1 - shift) / 2
    numeric = minimize_scalar(negative_log_likelihood, bounds=(lower, upper), method="bounded", options={"xatol": 1e-13}).x

    assert tango_restricted_baseline_only_probability(baseline_only, candidate_only, n, margin=margin) == pytest.approx(numeric, abs=1e-6)


def test_the_binary_estimate_stores_the_tango_p_value():
    baseline, candidate = _vectors(70, 10, 2, 18)
    estimate = binary_paired_estimate(baseline, candidate, margin=0.03, alpha=ALPHA)

    assert estimate.p_noninferiority_tango == pytest.approx(tango_noninferiority_p(10, 2, 100, margin=0.03))
    assert estimate.noninferiority_test_method == "tango_score"


def test_binary_noninferiority_needs_newcombe_and_tango():
    small_b, small_c = _vectors(40, 0, 0, 10)
    large_b, large_c = _vectors(42, 0, 0, 10)
    small = binary_paired_estimate(small_b, small_c, margin=0.05, alpha=ALPHA)
    large = binary_paired_estimate(large_b, large_c, margin=0.05, alpha=ALPHA)

    assert small.lower > -0.05 and small.p_noninferiority_tango >= ALPHA
    assert large.lower > -0.05 and large.p_noninferiority_tango < ALPHA

    results = _classify(
        GateMetricInput(metric_name="exact_match", scale="binary", margin=0.05, estimate=small),
        GateMetricInput(metric_name="tool_usage", scale="binary", margin=0.05, estimate=large),
    )

    assert results["exact_match"].status == "UNDERPOWERED"
    assert results["exact_match"].reasons == ("noninferiority_not_shown",)
    assert results["tool_usage"].status == "NON_INFERIOR"


def test_classify_refuses_an_estimate_computed_with_another_margin():
    baseline, candidate = _vectors(400, 0, 0, 100)
    estimate = binary_paired_estimate(baseline, candidate, margin=0.05, alpha=ALPHA)

    with pytest.raises(ValueError, match="margin"):
        _classify(GateMetricInput(metric_name="exact_match", scale="binary", margin=0.03, estimate=estimate))


def test_classify_refuses_an_estimate_computed_with_another_alpha():
    baseline, candidate = _vectors(400, 0, 0, 100)
    binary = binary_paired_estimate(baseline, candidate, margin=0.05, alpha=0.025)
    continuous = continuous_paired_estimate(np.linspace(-0.02, 0.04, 30), margin=0.05, alpha=0.025, difference_range=1.0, resamples=2000, seed=0, exact_max_pairs=16)

    with pytest.raises(ValueError, match="alpha"):
        _classify(GateMetricInput(metric_name="exact_match", scale="binary", margin=0.05, estimate=binary))
    with pytest.raises(ValueError, match="alpha"):
        _classify(GateMetricInput(metric_name="retrieval", scale="bounded_continuous", margin=0.05, estimate=continuous))


def test_mcnemar_mid_p_reference_values():
    result = mcnemar_mid_p(10, 2)

    assert round(result.two_sided_mid_p, 4) == 0.0225
    assert round(result.one_sided_regression_mid_p, 4) == 0.0112
    assert round(result.two_sided_exact_p, 4) == 0.0386


def test_mcnemar_without_discordant_pairs_is_uninformative():
    result = mcnemar_mid_p(0, 0)

    assert result.two_sided_mid_p == 1.0
    assert result.one_sided_regression_mid_p == 1.0


def test_mcnemar_balanced_discordance_has_two_sided_p_of_one():
    assert mcnemar_mid_p(7, 7).two_sided_mid_p == pytest.approx(1.0)


def test_mcnemar_one_sided_points_at_regressions_only():
    assert mcnemar_mid_p(2, 10).one_sided_regression_mid_p > 0.9


@pytest.mark.parametrize(
    ("cells", "lower", "upper"),
    [
        ((36, 12, 2, 0), 0.0569, 0.3404),
        ((20, 12, 2, 16), 0.0562, 0.3292),
        ((54, 0, 0, 0), -0.0664, 0.0664),
        ((0, 30, 0, 0), 0.8395, 1.0),
    ],
)
def test_newcombe_method_10_matches_newcombe_1998_table_iii(cells, lower, upper):
    low, high = newcombe_paired_interval(*cells, confidence_level=0.95)

    assert round(low, 4) == lower
    assert round(high, 4) == upper


def test_newcombe_matches_the_ratesci_vignette_cross_check():
    low, high = newcombe_paired_interval(1, 1, 7, 12, confidence_level=0.95)

    assert round(low, 3) == -0.507
    assert round(high, 4) == -0.0256


def test_wilson_bounds_agree_with_the_existing_wilson_interval():
    for total in (1, 5, 15, 30, 100):
        for successes in range(0, total + 1, max(1, total // 7)):
            for level in (0.9, 0.95):
                reference = wilson_interval(successes, total, level)
                low, high = _wilson_bounds(successes, total, norm.isf((1 - level) / 2))
                assert float(low) == pytest.approx(reference.lower_bound, abs=1e-12)
                assert float(high) == pytest.approx(reference.upper_bound, abs=1e-12)


def test_the_newcombe_upper_bound_is_monotone_in_z():
    z = np.linspace(0.0, 6.0, 121)
    for cells in itertools.product(range(0, 9, 2), range(0, 6), range(0, 6), range(0, 6)):
        if sum(cells) == 0:
            continue
        _low, upper = newcombe_bounds_array(*(np.full_like(z, c) for c in cells), z)
        assert np.all(np.diff(upper) >= -1e-12), cells


def test_the_worked_example_interval_and_margin_p_values():
    baseline, candidate = _vectors(70, 10, 2, 18)
    estimate = binary_paired_estimate(baseline, candidate, margin=0.03, alpha=ALPHA)

    assert estimate.estimate == pytest.approx(-0.08)
    assert round(estimate.lower, 4) == -0.1393
    assert round(estimate.upper, 4) == -0.0220
    assert round(estimate.p_margin_regression, 4) == 0.0777
    assert round(estimate.p_zero_two_sided, 4) == 0.0225
    assert (estimate.baseline_only_pass, estimate.candidate_only_pass) == (10, 2)


def test_the_worked_example_is_underpowered_at_three_points_with_the_regression_recorded():
    baseline, candidate = _vectors(70, 10, 2, 18)
    estimate = binary_paired_estimate(baseline, candidate, margin=0.03, alpha=ALPHA)

    result = _classify(GateMetricInput(metric_name="exact_match", scale="binary", margin=0.03, estimate=estimate))["exact_match"]

    assert result.status == "UNDERPOWERED"
    assert result.regression_detected is True
    assert "noninferiority_not_shown" in result.reasons


def test_the_worked_example_is_a_meaningful_regression_at_one_point():
    baseline, candidate = _vectors(70, 10, 2, 18)
    estimate = binary_paired_estimate(baseline, candidate, margin=0.01, alpha=ALPHA)

    result = _classify(GateMetricInput(metric_name="exact_match", scale="binary", margin=0.01, estimate=estimate))["exact_match"]

    assert round(estimate.p_margin_regression, 4) == 0.0241
    assert result.status == "MEANINGFUL_REGRESSION"


def test_identical_binary_behaviour_on_many_cases_can_show_noninferiority():
    baseline, candidate = _vectors(400, 0, 0, 100)
    estimate = binary_paired_estimate(baseline, candidate, margin=0.05, alpha=ALPHA)

    result = _classify(GateMetricInput(metric_name="exact_match", scale="binary", margin=0.05, estimate=estimate))["exact_match"]

    assert result.status == "NON_INFERIOR"
    assert result.regression_detected is False


def test_a_binary_metric_never_is_both_noninferior_and_a_meaningful_regression():
    tables = np.array(list(itertools.product((5, 20), (0, 3, 9), (0, 3, 9), (0, 10))), dtype=float)
    both, b, c, d = (tables[:, i] for i in range(4))
    low, high = newcombe_bounds_array(both, c, b, d, norm.isf(ALPHA))
    for margin in (0.02, 0.1, 0.3):
        p_regression, p_noninferior = newcombe_margin_p_values_array(both, c, b, d, margin)
        assert not np.any((low > -margin) & (high < -margin))
        assert not np.any((p_regression < ALPHA) & (low > -margin))
        assert np.allclose(p_regression + p_noninferior, 1.0)
    single = newcombe_margin_p_values(20, 3, 9, 10, margin=0.1)
    vector, _ = newcombe_margin_p_values_array(20, 3, 9, 10, 0.1)
    assert single[0] == pytest.approx(float(vector[0]))


def test_a_non_binary_value_is_a_scale_violation():
    with pytest.raises(ValueError, match="scale_violation"):
        binary_paired_estimate([1.0, 0.5], [1.0, 1.0], margin=0.05, alpha=ALPHA)


def _brute_force_signflip(differences, d0):
    shifted = np.asarray(differences, dtype=float) - d0
    n = shifted.size

    def t(x):
        return x.mean() / (x.std(ddof=1) / np.sqrt(n))

    observed = t(shifted)
    stats = [t(shifted * np.array(signs)) for signs in itertools.product((1, -1), repeat=n)]
    low = sum(s <= observed + 1e-12 for s in stats) / len(stats)
    high = sum(s >= observed - 1e-12 for s in stats) / len(stats)
    return low, high


@pytest.mark.parametrize(
    ("differences", "d0"),
    [
        ([0.1, 0.2, 0.3, 0.4], 0.0),
        ([0.1, -0.2, 0.3, -0.05, 0.25], 0.0),
        ([0.1, -0.2, 0.3, -0.05, 0.25], -0.1),
        ([-0.3, -0.1, 0.0, 0.2, -0.4], 0.05),
    ],
)
def test_exact_signflip_p_values_match_brute_force_enumeration(differences, d0):
    signs, exact = sign_matrix(len(differences), resamples=1000, seed=0, exact_max_pairs=16)

    assert exact is True
    assert signflip_p_values(differences, d0, signs, exact) == pytest.approx(_brute_force_signflip(differences, d0))


def test_monte_carlo_signflip_p_value_is_within_three_standard_errors_of_exact():
    rng = np.random.default_rng(3)
    differences = rng.normal(-0.05, 0.2, size=14)
    exact_signs, _ = sign_matrix(14, resamples=1, seed=0, exact_max_pairs=16)
    mc_signs, exact = sign_matrix(14, resamples=20000, seed=5, exact_max_pairs=10)

    assert exact is False
    exact_low, _ = signflip_p_values(differences, 0.0, exact_signs, True)
    mc_low, _ = signflip_p_values(differences, 0.0, mc_signs, False)
    se = np.sqrt(exact_low * (1 - exact_low) / 20000)
    assert abs(mc_low - exact_low) <= 3 * se + 1 / 20001


def test_the_continuous_estimate_is_deterministic_for_a_seed():
    rng = np.random.default_rng(9)
    differences = rng.normal(0.0, 0.1, size=40)

    first = continuous_paired_estimate(differences, margin=0.05, alpha=ALPHA, difference_range=1.0, resamples=2000, seed=7, exact_max_pairs=16)
    second = continuous_paired_estimate(differences, margin=0.05, alpha=ALPHA, difference_range=1.0, resamples=2000, seed=7, exact_max_pairs=16)

    assert first == second
    assert first.exact_enumeration is False
    assert first.lower < first.estimate < first.upper


def test_the_continuous_interval_is_consistent_with_the_margin_test():
    rng = np.random.default_rng(21)
    differences = rng.normal(0.01, 0.1, size=120)
    estimate = continuous_paired_estimate(differences, margin=0.05, alpha=ALPHA, difference_range=1.0, resamples=4000, seed=1, exact_max_pairs=16)

    assert (estimate.p_noninferiority < ALPHA) == (estimate.lower > -0.05)


def test_zero_variance_is_underpowered_and_never_noninferior():
    estimate = continuous_paired_estimate([0.0] * 150, margin=0.05, alpha=ALPHA, difference_range=1.0, resamples=2000, seed=0, exact_max_pairs=16)
    result = _classify(GateMetricInput(metric_name="groundedness", scale="bounded_continuous", margin=0.05, estimate=estimate))["groundedness"]

    assert estimate.zero_variance is True
    assert estimate.lower is None
    assert result.status == "UNDERPOWERED"
    assert result.reasons == ("no_variation_in_paired_differences",)


def test_a_small_continuous_sample_cannot_be_noninferior_but_can_regress():
    good = continuous_paired_estimate(np.linspace(-0.01, 0.03, 40), margin=0.05, alpha=ALPHA, difference_range=1.0, resamples=4000, seed=0, exact_max_pairs=16)
    bad = continuous_paired_estimate(np.linspace(-0.5, -0.2, 20), margin=0.05, alpha=ALPHA, difference_range=1.0, resamples=4000, seed=0, exact_max_pairs=16)
    results = _classify(
        GateMetricInput(metric_name="retrieval", scale="bounded_continuous", margin=0.05, estimate=good),
        GateMetricInput(metric_name="citation", scale="bounded_continuous", margin=0.05, estimate=bad),
    )

    assert good.p_noninferiority < ALPHA
    assert results["retrieval"].status == "UNDERPOWERED"
    assert results["retrieval"].reasons == ("continuous_sample_too_small_for_noninferiority",)
    assert results["citation"].status == "MEANINGFUL_REGRESSION"


def test_a_large_continuous_sample_can_be_noninferior():
    estimate = continuous_paired_estimate(np.linspace(-0.02, 0.04, 120), margin=0.05, alpha=ALPHA, difference_range=1.0, resamples=4000, seed=0, exact_max_pairs=16)
    result = _classify(GateMetricInput(metric_name="retrieval", scale="bounded_continuous", margin=0.05, estimate=estimate))["retrieval"]

    assert result.status == "NON_INFERIOR"


def test_too_few_pairs_is_unmeasurable():
    baseline, candidate = _vectors(10, 0, 0, 4)
    estimate = binary_paired_estimate(baseline, candidate, margin=0.05, alpha=ALPHA)
    result = _classify(GateMetricInput(metric_name="exact_match", scale="binary", margin=0.05, estimate=estimate))["exact_match"]

    assert result.status == "UNMEASURABLE"
    assert result.reasons == ("effective_pairs_below_minimum",)
    assert result.regression_detected is False


def test_unmeasurable_reasons_win_over_any_estimate():
    baseline, candidate = _vectors(400, 0, 0, 100)
    estimate = binary_paired_estimate(baseline, candidate, margin=0.05, alpha=ALPHA)
    result = _classify(
        GateMetricInput(metric_name="exact_match", scale="binary", margin=0.05, estimate=estimate, unmeasurable_reasons=("judge_not_validated",))
    )["exact_match"]

    assert result.status == "UNMEASURABLE"
    assert result.reasons == ("judge_not_validated",)


def test_a_scale_mismatch_between_declaration_and_estimate_is_unmeasurable():
    estimate = continuous_paired_estimate(np.linspace(-0.02, 0.04, 120), margin=0.05, alpha=ALPHA, difference_range=1.0, resamples=2000, seed=0, exact_max_pairs=16)
    result = _classify(GateMetricInput(metric_name="exact_match", scale="binary", margin=0.05, estimate=estimate))["exact_match"]

    assert result.status == "UNMEASURABLE"
    assert "scale_violation" in result.reasons


def test_holm_counts_every_planned_metric_including_unmeasurable_ones():
    baseline, candidate = _vectors(150, 14, 4, 32)
    estimate = binary_paired_estimate(baseline, candidate, margin=0.01, alpha=ALPHA)
    assert 0.025 < estimate.p_margin_regression < 0.05

    alone = _classify(GateMetricInput(metric_name="exact_match", scale="binary", margin=0.01, estimate=estimate))
    with_unmeasurable = _classify(
        GateMetricInput(metric_name="exact_match", scale="binary", margin=0.01, estimate=estimate),
        GateMetricInput(metric_name="tool_usage", scale="binary", margin=0.05, unmeasurable_reasons=("no_baseline",)),
    )

    assert alone["exact_match"].status == "MEANINGFUL_REGRESSION"
    assert with_unmeasurable["exact_match"].status == "UNDERPOWERED"
    assert with_unmeasurable["exact_match"].p_margin_regression_adjusted == pytest.approx(2 * estimate.p_margin_regression)
    assert with_unmeasurable["tool_usage"].status == "UNMEASURABLE"


def test_every_result_carries_the_independence_limitation_and_is_sorted():
    baseline, candidate = _vectors(400, 0, 0, 100)
    estimate = binary_paired_estimate(baseline, candidate, margin=0.05, alpha=ALPHA)
    results = classify_gate(
        (
            GateMetricInput(metric_name="tool_usage", scale="binary", margin=0.05, estimate=estimate),
            GateMetricInput(metric_name="exact_match", scale="binary", margin=0.05, estimate=estimate),
        ),
        alpha=ALPHA,
        min_effective_pairs=15,
        min_pairs_continuous_noninferiority=100,
    )

    assert [r.metric_name for r in results] == ["exact_match", "tool_usage"]
    assert all(INDEPENDENCE_LIMITATION in r.limitations for r in results)


def test_duplicate_gating_metrics_are_refused():
    with pytest.raises(ValueError):
        classify_gate(
            (
                GateMetricInput(metric_name="exact_match", scale="binary", margin=0.05, unmeasurable_reasons=("x",)),
                GateMetricInput(metric_name="exact_match", scale="binary", margin=0.05, unmeasurable_reasons=("x",)),
            ),
            alpha=ALPHA,
            min_effective_pairs=15,
            min_pairs_continuous_noninferiority=100,
        )


def test_estimates_serialize_to_plain_json():
    baseline, candidate = _vectors(70, 10, 2, 18)
    binary = binary_paired_estimate(baseline, candidate, margin=0.03, alpha=ALPHA)
    continuous = continuous_paired_estimate(np.linspace(-0.02, 0.04, 30), margin=0.05, alpha=ALPHA, difference_range=1.0, resamples=2000, seed=0, exact_max_pairs=16)

    assert BinaryPairedEstimate.model_validate(binary.model_dump(mode="json")) == binary
    assert ContinuousPairedEstimate.model_validate(continuous.model_dump(mode="json")) == continuous
