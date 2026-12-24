"""Backend-agnostic parsing of Prometheus text exposition."""

from __future__ import annotations

import re

from ai_eval_platform.observability import metrics

_LABEL = re.compile(r'([A-Za-z_][A-Za-z0-9_]*)="((?:[^"\\]|\\.)*)"')


def exposition() -> str:
    return metrics.render().decode("utf-8")


def samples(text: str | None = None) -> list[tuple[str, dict[str, str], float]]:
    parsed: list[tuple[str, dict[str, str], float]] = []

    for line in (text or exposition()).splitlines():
        if not line or line.startswith("#"):
            continue

        name, _, rest = line.partition("{")
        labels: dict[str, str] = {}

        if rest:
            label_text, _, value_text = rest.rpartition("}")
            labels = {key: value for key, value in _LABEL.findall(label_text)}
        else:
            name, _, value_text = name.partition(" ")

        try:
            parsed.append((name.strip(), labels, float(value_text.strip())))
        except ValueError:
            continue

    return parsed


def sample(name: str, text: str | None = None, **labels: str) -> float | None:
    for metric_name, metric_labels, value in samples(text):
        if metric_name != name:
            continue

        if all(metric_labels.get(key) == expected for key, expected in labels.items()):
            return value

    return None


def value(name: str, **labels: str) -> float:
    found = sample(name, **labels)
    return 0.0 if found is None else found


def series_count(text: str | None = None) -> int:
    return sum(1 for _ in samples(text))


def label_values(text: str | None = None) -> list[str]:
    found: list[str] = []

    for _, labels, _ in samples(text):
        found.extend(labels.values())

    return found


def histogram(name: str, text: str | None = None, **labels: str) -> dict[str, float]:
    buckets: dict[str, float] = {}
    total_count = 0.0
    total_sum = 0.0

    for metric_name, metric_labels, value in samples(text):
        if any(metric_labels.get(key) != expected for key, expected in labels.items()):
            continue

        if metric_name == f"{name}_bucket":
            buckets[metric_labels.get("le", "")] = value
        elif metric_name == f"{name}_sum":
            total_sum = value
        elif metric_name == f"{name}_count":
            total_count = value

    return {"buckets": buckets, "sum": total_sum, "count": total_count}
