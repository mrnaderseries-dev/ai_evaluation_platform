import math

import pytest

from ai_eval_platform.statistics.descriptive import describe


def test_descriptive_statistics_expose_sample_variance_quartiles_and_mad():
    result = describe([1.0, 2.0, 3.0, 4.0, 5.0])

    assert result.sample_size == 5
    assert result.mean == pytest.approx(3.0)
    assert result.median == pytest.approx(3.0)
    assert result.variance == pytest.approx(2.5)
    assert result.standard_deviation == pytest.approx(math.sqrt(2.5))
    assert result.q1 == pytest.approx(2.0)
    assert result.q3 == pytest.approx(4.0)
    assert result.interquartile_range == pytest.approx(2.0)
    assert result.median_absolute_deviation == pytest.approx(1.0)
    assert result.p95 == pytest.approx(4.8)


def test_one_observation_has_undefined_variance_but_defined_quartiles():
    result = describe([7.0])

    assert result.sample_size == 1
    assert result.variance is None
    assert result.standard_deviation is None
    assert result.q1 == pytest.approx(7.0)
    assert result.q3 == pytest.approx(7.0)
    assert result.interquartile_range == pytest.approx(0.0)
    assert result.median_absolute_deviation == pytest.approx(0.0)


def test_sample_variance_is_not_population_variance():
    result = describe([1.0, 2.0, 3.0])

    assert result.variance == pytest.approx(1.0)
    assert result.variance != pytest.approx(2.0 / 3.0)


def test_non_finite_and_boolean_values_are_rejected():
    with pytest.raises(ValueError, match="finite"):
        describe([1.0, float("nan")])
    with pytest.raises(TypeError, match="real numbers"):
        describe([1.0, True])
