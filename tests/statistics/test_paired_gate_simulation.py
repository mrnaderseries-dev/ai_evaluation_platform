from __future__ import annotations

import numpy as np
import pytest
from scipy.special import gammaln
from scipy.stats import binom, norm

from ai_eval_platform.statistics.paired_gate import (
    newcombe_bounds_array,
    newcombe_margin_p_values_array,
    sign_matrix,
    signflip_p_values,
    tango_noninferiority_p_array,
)

ALPHA = 0.05
Z = norm.isf(ALPHA)
BINARY_REPS = 4000
BINARY_LIMIT = ALPHA + 3 * np.sqrt(ALPHA * (1 - ALPHA) / BINARY_REPS) + 0.01
CONTINUOUS_REPS = 2000
CONTINUOUS_RESAMPLES = 1000


def _paired_tables(rng, n, baseline_rate, delta, discordance, reps):
    candidate_only = (discordance + delta) / 2
    baseline_only = (discordance - delta) / 2
    probabilities = [
        baseline_rate - baseline_only,
        candidate_only,
        baseline_only,
        1 - baseline_rate - candidate_only,
    ]
    assert min(probabilities) >= 0
    return rng.multinomial(n, probabilities, size=reps)


def _binary_decisions(tables, margin):
    unique, inverse = np.unique(tables, axis=0, return_inverse=True)
    inverse = inverse.reshape(-1)
    both, cand, base, neither = (unique[:, i] for i in range(4))
    lower, upper = newcombe_bounds_array(both, cand, base, neither, Z)
    p_regression, _ = newcombe_margin_p_values_array(both, cand, base, neither, margin)
    return lower[inverse], upper[inverse], p_regression[inverse]


@pytest.mark.parametrize("n", [15, 30, 100, 400])
@pytest.mark.parametrize("delta", [0.0, -0.05])
@pytest.mark.parametrize("discordance", [0.05, 0.12, 0.2])
def test_binary_ninety_percent_interval_coverage_is_at_least_087(n, delta, discordance):
    rng = np.random.default_rng(1000 + n)
    tables = _paired_tables(rng, n, 0.8, delta, discordance, BINARY_REPS)
    lower, upper, _ = _binary_decisions(tables, 0.05)

    coverage = float(np.mean((lower <= delta) & (delta <= upper)))

    assert coverage >= 0.87, coverage


EXACT_TAIL = 1e-13


def _log_term(count, probability):
    if probability == 0.0:
        return np.where(count == 0, 0.0, -np.inf)
    return count * np.log(probability)


def exact_binary_tables(n, baseline_rate, true_delta, discordance):
    candidate_only = (discordance + true_delta) / 2
    baseline_only = (discordance - true_delta) / 2
    both = baseline_rate - baseline_only
    neither = 1 - baseline_rate - candidate_only
    assert min(candidate_only, baseline_only, both, neither) >= 0
    concordant = both + neither
    f_max = int(binom.isf(EXACT_TAIL, n, candidate_only)) + 1 if candidate_only > 0 else 0
    g_max = int(binom.isf(EXACT_TAIL, n, baseline_only)) + 1 if baseline_only > 0 else 0
    f, g = np.meshgrid(np.arange(0, min(f_max, n) + 1), np.arange(0, min(g_max, n) + 1), indexing="ij")
    f = f.ravel()
    g = g.ravel()
    rest = n - f - g
    keep = rest >= 0
    f, g, rest = f[keep], g[keep], rest[keep]
    log_fg = (
        gammaln(n + 1)
        - gammaln(f + 1)
        - gammaln(g + 1)
        - gammaln(rest + 1)
        + _log_term(f, candidate_only)
        + _log_term(g, baseline_only)
        + _log_term(rest, concordant)
    )
    keep = log_fg > np.log(EXACT_TAIL)
    f, g, rest, log_fg = f[keep], g[keep], rest[keep], log_fg[keep]
    share = both / concordant
    low = np.maximum(binom.ppf(EXACT_TAIL, rest, share), 0).astype(int)
    high = np.minimum(binom.isf(EXACT_TAIL, rest, share) + 1, rest).astype(int)
    counts = high - low + 1
    index = np.repeat(np.arange(f.size), counts)
    offsets = np.arange(index.size) - np.repeat(np.cumsum(counts) - counts, counts)
    e = low[index] + offsets
    m = rest[index]
    tables = np.column_stack([e, f[index], g[index], m - e])
    probability = np.exp(log_fg[index]) * binom.pmf(e, m, share)
    assert probability.sum() > 1 - 1e-9
    return tables, probability


def exact_error_rates(n, baseline_rate, true_delta, discordance, margin):
    tables, probability = exact_binary_tables(n, baseline_rate, true_delta, discordance)
    both, cand, base, neither = (tables[:, i].astype(float) for i in range(4))
    lower, _upper = newcombe_bounds_array(both, cand, base, neither, Z)
    tango = tango_noninferiority_p_array(base, cand, both + cand + base + neither, margin)
    noninferior = (lower > -margin) & (tango < ALPHA)
    regression = _upper < -margin
    return float(np.sum(probability * noninferior)), float(np.sum(probability * regression))


def test_the_inverted_margin_test_rejects_exactly_when_the_upper_bound_is_below_the_margin():
    tables, _probability = exact_binary_tables(60, 0.8, -0.05, 0.2)
    both, cand, base, neither = (tables[:, i].astype(float) for i in range(4))
    _lower, upper = newcombe_bounds_array(both, cand, base, neither, Z)
    for margin in (0.03, 0.05, 0.10):
        p_regression, _ = newcombe_margin_p_values_array(both, cand, base, neither, margin)
        assert np.array_equal(p_regression < ALPHA, upper < -margin)


@pytest.mark.parametrize("n", [15, 30, 100, 400])
@pytest.mark.parametrize("discordance", [0.05, 0.12, 0.2])
def test_binary_exact_error_rates_at_the_margin(n, discordance):
    false_noninferior, false_regression = exact_error_rates(n, 0.8, -0.05, discordance, 0.05)

    assert false_noninferior <= 0.055, false_noninferior
    assert false_regression <= 0.055, false_regression


@pytest.mark.parametrize(
    ("margin", "discordance"),
    [(0.03, 0.05), (0.03, 0.12), (0.03, 0.2), (0.10, 0.12), (0.10, 0.2)],
)
@pytest.mark.parametrize("n", [15, 30, 100, 400])
def test_binary_exact_error_rates_at_other_margins(margin, discordance, n):
    false_noninferior, false_regression = exact_error_rates(n, 0.8, -margin, discordance, margin)

    assert false_noninferior <= 0.065, false_noninferior
    assert false_regression <= 0.065, false_regression


@pytest.mark.parametrize("n", [20, 100])
def test_binary_no_true_change_rarely_blocks(n):
    rng = np.random.default_rng(3000 + n)
    tables = _paired_tables(rng, n, 0.8, 0.0, 0.2, BINARY_REPS)
    _lower, _upper, p_regression = _binary_decisions(tables, 0.05)

    assert float(np.mean(p_regression < ALPHA)) <= BINARY_LIMIT


def test_binary_detection_at_twice_the_margin():
    rng = np.random.default_rng(4000)
    tables = _paired_tables(rng, 830, 0.8, -0.10, 0.2, BINARY_REPS)
    _lower, _upper, p_regression = _binary_decisions(tables, 0.05)

    assert float(np.mean(p_regression < ALPHA)) >= 0.80


def _continuous_sample(kind, rng, n, margin):
    if kind == "symmetric":
        return -margin + rng.uniform(-0.3, 0.3, n)
    if kind == "skewed":
        return np.where(rng.random(n) < 0.1, -0.5, 0.0) + rng.normal(0.0, 0.01, n)
    return rng.choice([-0.25, 0.0, 0.25], size=n, p=[0.35, 0.5, 0.15])


def _continuous_error_rates(kind, n, seed):
    margin = 0.05
    rng = np.random.default_rng(seed)
    signs, exact = sign_matrix(n, resamples=CONTINUOUS_RESAMPLES, seed=seed, exact_max_pairs=16)
    false_noninferior = false_regression = 0
    for _ in range(CONTINUOUS_REPS):
        differences = _continuous_sample(kind, rng, n, margin)
        if np.all(differences == differences[0]):
            continue
        p_low, p_high = signflip_p_values(differences, -margin, signs, exact)
        false_noninferior += p_high < ALPHA
        false_regression += p_low < ALPHA
    return false_noninferior / CONTINUOUS_REPS, false_regression / CONTINUOUS_REPS


@pytest.mark.parametrize(
    ("kind", "noninferior_limit"),
    [("symmetric", 0.07), ("skewed", 0.12), ("coarse", 0.07)],
)
def test_continuous_error_rates_at_the_margin_with_one_hundred_pairs(kind, noninferior_limit):
    false_noninferior, false_regression = _continuous_error_rates(kind, 100, 5100)

    assert false_noninferior <= noninferior_limit, false_noninferior
    assert false_regression <= 0.07, false_regression
