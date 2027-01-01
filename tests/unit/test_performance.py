"""Return alignment, downside statistics and ordinary least squares."""

from datetime import date
from math import prod, sqrt
from pathlib import Path
from statistics import fmean, stdev
from typing import Any
from unittest.mock import patch

import pytest

from onefinance._clock import use_clock
from onefinance.cache.manager import expected_sessions
from onefinance.core.client import OneFinanceClient
from onefinance.core.errors import InsufficientDataError, InvalidArgumentError
from onefinance.core.models import PriceBar
from tests.unit.test_cli_cache_metadata import invoke
from tests.unit.test_clock import FixedClock
from tests.unit.test_price_comparisons import history
from tests.unit.test_price_series import AFTER_CLOSE

MARKET = [-0.02, -0.01, 0.01, 0.03] * 5
ASSET = [2 * r + 0.001 for r in MARKET]


def prices(symbol: str, start: date, end: date, **kwargs: Any) -> list[PriceBar]:
    days = expected_sessions(symbol, start, end)
    assert days and len(days) == 21
    template = history(symbol)[0]
    changes = {"SPY": MARKET, "FLAT": [0.0] * 20, "DOWN": [-0.01] * 20}.get(symbol, ASSET)
    levels = [100.0]
    for r in changes:
        levels.append(levels[-1] * (1 + r))
    bars = [
        template.model_copy(update=dict(date=d, adj_close=level))
        for d, level in zip(days, levels, strict=True)
    ]
    if symbol == "GAP":
        bars.pop(8)
    if symbol == "SHORT":
        bars.pop(0)
    if symbol == "MIX":
        bars[-1] = bars[-1].model_copy(update=dict(source="nasdaq"))
    return bars


@use_clock(FixedClock(instant=AFTER_CLOSE))
def test_aligned_returns_and_rolling_risk(tmp_path: Path) -> None:
    with (
        OneFinanceClient(cache_dir=tmp_path, audit=False) as client,
        patch.object(client, "get_price_history", side_effect=prices),
    ):
        result = invoke(
            client,
            [
                "performance",
                "AAPL",
                "SHORT",
                "GAP",
                "MIX",
                "--sessions",
                "20",
                "--beta-window",
                "4",
                "--rolling",
                "--risk-free-rate",
                "0.04",
            ],
        )
    data = result["data"]
    assert result["metadata"]["data_quality"] == "partial"
    assert set(data["rows"]) == set(data["correlation"]) == {"SPY", "AAPL"}
    assert set(data["excluded"]) == {"GAP", "SHORT", "MIX"}
    assert "mixed_sources" in data["excluded"]["MIX"]
    assert data["correlation"]["SPY"]["AAPL"] == pytest.approx(1)
    row = data["rows"]["AAPL"]
    rf = 1.04 ** (1 / 252) - 1
    assert row["total_return_pct"] == pytest.approx(100 * (prod(1 + r for r in ASSET) - 1))
    assert row["annualized_volatility_pct"] == pytest.approx(100 * sqrt(252) * stdev(ASSET))
    assert row["sharpe"] == pytest.approx(sqrt(252) * (fmean(ASSET) - rf) / stdev(ASSET))
    assert row["sortino"] == pytest.approx(
        sqrt(252) * (fmean(ASSET) - rf) / sqrt(fmean(min(0, r - rf) ** 2 for r in ASSET))
    )
    assert row["annual_tracking_error_pct"] == pytest.approx(100 * sqrt(252) * stdev(MARKET))
    assert row["information_ratio"] == pytest.approx(
        sqrt(252) * (fmean(MARKET) + 0.001) / stdev(MARKET)
    )
    assert row["downside_capture_pct"] == pytest.approx(
        100 * (sqrt(0.961 * 0.981) - 1) / (sqrt(0.98 * 0.99) - 1)
    )
    assert row["drawdown"]["depth_pct"] == pytest.approx(100 * (1 - 0.961 * 0.981))
    assert row["drawdown"]["trough_to_recovery_sessions"] == 2
    assert row["calmar"] == pytest.approx(
        row["annualized_return_pct"] / row["drawdown"]["depth_pct"]
    )
    assert len(row["rolling"]) == 17 and row["rolling"][-1]["end"] == data["as_of"]
    for fit in [row["regression"], *row["rolling"]]:
        assert fit["beta"] == pytest.approx(2)
        assert fit["beta_se"] == pytest.approx(0, abs=1e-12)
        assert fit["annual_alpha_pct"] == pytest.approx(25200 * (0.001 + rf))
        assert fit["r_squared"] == pytest.approx(1)


@use_clock(FixedClock(instant=AFTER_CLOSE))
def test_undefined_denominators_and_rejected_benchmark(tmp_path: Path) -> None:
    with (
        OneFinanceClient(cache_dir=tmp_path, audit=False) as client,
        patch.object(client, "get_price_history", side_effect=prices),
    ):
        result = client.get_performance(["DOWN"], benchmark="FLAT", sessions=20)
        with pytest.raises(InsufficientDataError, match="benchmark"):
            client.get_performance(["AAPL"], benchmark="GAP", sessions=20)
    flat = result.rows["FLAT"]
    assert flat.calmar is flat.sharpe is flat.information_ratio is flat.sortino is None
    down = result.rows["DOWN"]
    assert (
        down.regression.beta
        is down.downside_capture_pct
        is result.correlation["DOWN"]["FLAT"]
        is None
    )
    assert down.drawdown.recovered is None and down.drawdown.trough == result.as_of


@use_clock(FixedClock(instant=AFTER_CLOSE))
@pytest.mark.parametrize(("confidence", "var", "es"), [(0.95, 5, 10), (0.925, 5, 25 / 3)])
def test_empirical_loss_tail(tmp_path: Path, confidence: float, var: float, es: float) -> None:
    with (
        OneFinanceClient(cache_dir=tmp_path, audit=False) as client,
        patch.object(client, "get_price_history", side_effect=prices),
        patch(f"{__name__}.ASSET", [-0.1, -0.05] + [0] * 18),
    ):
        result = client.get_performance(["AAPL"], sessions=20, confidence=confidence)
    row = result.rows["AAPL"]
    assert row.var_loss_pct == pytest.approx(var)
    assert row.expected_shortfall_loss_pct == pytest.approx(es)
    assert row.regression.beta_se is not None and row.regression.beta_se > 0


@pytest.mark.parametrize(
    "options",
    [dict(confidence=1), dict(risk_free_rate=-1), dict(sessions=19), dict(beta_window=253)],
)
def test_bad_inputs(tmp_path: Path, options: dict[str, Any]) -> None:
    with (
        OneFinanceClient(cache_dir=tmp_path, audit=False) as client,
        pytest.raises(InvalidArgumentError),
    ):
        client.get_performance(["QQQ"], **options)
