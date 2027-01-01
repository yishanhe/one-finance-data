"""Normalize per-metric contributor counts and reported ranges."""

from typing import Any

from onefinance.core.models import ConsensusMetric
from onefinance.providers._utils import _safe_float


def breadth(mean: Any, low: Any, high: Any, count: Any, median: Any = None) -> ConsensusMetric:
    avg, lo, hi, n, mid = (
        _safe_float(x) if not isinstance(x, bool) else None
        for x in (mean, low, high, count, median)
    )
    contributors = int(n) if n is not None and n >= 0 and n.is_integer() else None
    width = None
    issue = None
    if lo is not None and hi is not None:
        if lo > hi:
            issue = "inverted_range"
        else:
            width = hi - lo
            if any(x is not None and not lo <= x <= hi for x in [avg, mid]):
                issue = "center_outside_range"
    return ConsensusMetric(
        mean=avg,
        low=lo,
        high=hi,
        median=mid,
        contributors=contributors,
        dispersion=width,
        issue=issue,
    )


def covered(**metrics: ConsensusMetric) -> dict[str, ConsensusMetric]:
    return {
        name: m
        for name, m in metrics.items()
        if any(x is not None for x in (m.mean, m.median, m.low, m.high))
    }


def fmp_consensus(item: dict[str, Any]) -> dict[str, ConsensusMetric]:
    result = {}
    for name in ("eps", "revenue", "ebitda", "ebit", "netIncome"):

        def number(suffix: str, key: str = name) -> float | None:
            for prefix in (key, "estimated" + key[0].upper() + key[1:]):
                value = _safe_float(item.get(prefix + suffix))
                if value is not None:
                    return value
            return None

        count = item.get("numAnalysts" + name.capitalize())
        if count is None and name in {"eps", "revenue"}:
            count = item.get("numberAnalystEstimated" + ("EPS" if name == "eps" else "Revenue"))
        result["net_income" if name == "netIncome" else name] = breadth(
            number("Avg"), number("Low"), number("High"), count, number("Median")
        )
    return covered(**result)
