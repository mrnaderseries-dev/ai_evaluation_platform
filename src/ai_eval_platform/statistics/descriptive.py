from math import isfinite
from numbers import Real
from typing import Annotated

import numpy as np
from pydantic import BaseModel, ConfigDict, Field


FiniteFloat = Annotated[float, Field(allow_inf_nan=False)]


class StatisticalResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class DescriptiveStatistics(StatisticalResult):
    sample_size: int = Field(ge=1)
    mean: FiniteFloat
    median: FiniteFloat
    variance: FiniteFloat | None = None
    standard_deviation: FiniteFloat | None
    minimum: FiniteFloat
    maximum: FiniteFloat
    q1: FiniteFloat | None = None
    q3: FiniteFloat | None = None
    interquartile_range: FiniteFloat | None = None
    median_absolute_deviation: FiniteFloat | None = None
    p95: FiniteFloat


def validate_values(
    values: list[float] | tuple[float, ...],
    minimum_size: int,
) -> tuple[float, ...]:
    if not isinstance(values, (list, tuple)):
        raise TypeError("values must be a list or tuple")
    if len(values) < minimum_size:
        raise ValueError(f"At least {minimum_size} observations are required")

    validated: list[float] = []
    for value in values:
        if isinstance(value, bool) or not isinstance(value, Real):
            raise TypeError("All observations must be real numbers")
        try:
            numeric_value = float(value)
        except (ValueError, OverflowError) as exc:
            raise ValueError(
                "Observations must be representable as finite floats"
            ) from exc
        if not isfinite(numeric_value):
            raise ValueError("Observations must be finite")
        validated.append(numeric_value)
    return tuple(validated)


def finite_result(value: float, name: str) -> float:
    result = float(value)
    if not isfinite(result):
        raise ArithmeticError(f"{name} is not finite; inspect the input scale")
    return result


def describe(
    values: list[float] | tuple[float, ...],
) -> DescriptiveStatistics:
    data = validate_values(values, minimum_size=1)
    array = np.asarray(data, dtype=np.float64)

    with np.errstate(over="ignore", invalid="ignore"):
        mean = finite_result(np.mean(array), "mean")
        median = finite_result(np.median(array), "median")
        minimum = finite_result(np.min(array), "minimum")
        maximum = finite_result(np.max(array), "maximum")
        p95 = finite_result(np.percentile(array, 95, method="linear"), "p95")
        q1, q3 = np.percentile(array, [25, 75], method="linear")
        q1 = finite_result(q1, "q1")
        q3 = finite_result(q3, "q3")
        variance = (
            finite_result(np.var(array, ddof=1), "variance")
            if len(data) > 1
            else None
        )
        standard_deviation = (
            finite_result(np.std(array, ddof=1), "standard_deviation")
            if len(data) > 1
            else None
        )
        median_absolute_deviation = finite_result(
            np.median(np.abs(array - median)),
            "median_absolute_deviation",
        )

    return DescriptiveStatistics(
        sample_size=len(data),
        mean=mean,
        median=median,
        variance=variance,
        standard_deviation=standard_deviation,
        minimum=minimum,
        maximum=maximum,
        q1=q1,
        q3=q3,
        interquartile_range=finite_result(q3 - q1, "interquartile_range"),
        median_absolute_deviation=median_absolute_deviation,
        p95=p95,
    )