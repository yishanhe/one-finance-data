"""Volatility window boundaries and independent price quality gates."""

from datetime import date, timedelta
from math import log, sqrt
from pathlib import Path
from unittest.mock import patch

import pytest

from onefinance._clock import use_clock
from onefinance.cache.manager import expected_sessions
from onefinance.core.client import OneFinanceClient
from onefinance.core.models import PriceBar
from tests.unit.test_cli_cache_metadata import invoke
from tests.unit.test_clock import FixedClock
from tests.unit.test_price_comparisons import history
from tests.unit.test_price_series import AFTER_CLOSE


def bars() -> list[PriceBar]:
    end = date(2026, 12, 16)
    days = expected_sessions("AAPL", end - timedelta(days=180), end)
    assert days
    template = history()[0]
    return [template.model_copy(update={"date": d}) for d in days[-91:]]


@use_clock(FixedClock(instant=AFTER_CLOSE))
def test_return_sample_and_adjustment(tmp_path: Path) -> None:
    prices = bars()
    # One price move on the final day. Adjusted closes stay flat.
    prices[-1] = prices[-1].model_copy(update=dict(close=98, low=98))
    with (
        OneFinanceClient(cache_dir=tmp_path, audit=False) as c,
        patch.object(c, "get_price_history", return_value=prices),
    ):
        result = invoke(c, ["volatility", "AAPL"])
        adjusted = c.get_volatility("AAPL", adjusted=True)
    assert result["metadata"]["data_quality"] == "complete"
    for n in (20, 60, 90):
        window = result["data"]["realized"][str(n)]
        assert window["sample_size"] == n
        assert window["annualized_pct"] == pytest.approx(-log(0.98) * 100 * sqrt(252 / n))
        assert adjusted.realized[str(n)].annualized_pct == 0


@pytest.mark.parametrize("problem", ["gap", "mixed", "split", "dividend"])
def test_older_defects_do_not_poison_short_window(tmp_path: Path, problem: str) -> None:
    prices = bars()
    affected = prices[-30]
    if problem == "gap":
        prices.remove(affected)
    else:
        changes: dict[str, dict[str, object]] = {
            "mixed": dict(source="other"),
            "split": dict(split_ratio=2, open=50, low=50),
            "dividend": dict(adj_close_basis="close_fallback"),
        }
        prices[-30] = affected.model_copy(update=changes[problem])
    with (
        OneFinanceClient(cache_dir=tmp_path, audit=False) as c,
        patch.object(c, "get_price_history", return_value=prices),
    ):
        report = c.get_volatility("AAPL", as_of="2026-12-16", adjusted=True)
    assert report.realized["20"].annualized_pct == 0
    for n in ("60", "90"):
        row = report.realized[n]
        assert row.issues and row.annualized_pct is None
        assert row.missing_sessions == ([affected.date] if problem == "gap" else [])
    assert report.metadata()["data_quality"] == "partial"
