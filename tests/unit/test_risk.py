"""Read-only portfolio and trade scenario arithmetic."""

import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from onefinance.cache.manager import expected_sessions
from onefinance.core.client import OneFinanceClient
from onefinance.core.errors import InsufficientDataError, InvalidArgumentError
from onefinance.core.models import PriceBar
from onefinance.core.series import build_price_series
from tests.unit.test_cli_cache_metadata import invoke


def test_signed_contributions_and_incomplete_exposure(tmp_path: Path) -> None:
    packet = {
        "currency": "USD",
        "positions": [
            {
                "id": "stock",
                "sensitivities": {
                    "equity_pct": 100,
                    "rates_bp": 0,
                    "fx_pct": -5,
                    "volatility_pp": 0,
                },
            },
            {
                "id": "hedge",
                "sensitivities": {"equity_pct": -20, "rates_bp": -4, "volatility_pp": 30},
            },
        ],
        "shocks": [
            {
                "name": "selloff",
                "changes": {"equity_pct": -10, "rates_bp": 25, "volatility_pp": 5, "fx_pct": 0},
            },
            {"name": "fx", "changes": {"fx_pct": 2, "equity_pct": -1}},
        ],
    }
    path = tmp_path / "portfolio.json"
    path.write_text(json.dumps(packet))
    with OneFinanceClient(cache_dir=tmp_path / "cache", audit=False) as client:
        result = invoke(client, ["risk", "--input", str(path)])
    market, fx = result["data"]["scenarios"]
    assert market["pnl"] == -750
    assert market["contributions"][1]["by_factor"] == dict(
        equity_pct=200, rates_bp=-100, volatility_pp=150, fx_pct=0
    )
    assert fx["known_pnl"] == -90
    assert fx["pnl"] is None
    assert fx["contributions"][0]["pnl"] == -110
    assert fx["contributions"][1]["missing"] == ["fx_pct"]
    assert result["metadata"]["data_quality"] == "partial"


@pytest.mark.parametrize(
    "sensitivity,shock", [(True, 1), (1, -101), (1, float("nan")), (1e300, 1e300), (1, "-2")]
)
def test_invalid_stress_inputs(tmp_path: Path, sensitivity: Any, shock: Any) -> None:
    with (
        OneFinanceClient(cache_dir=tmp_path, audit=False) as client,
        pytest.raises(InvalidArgumentError),
    ):
        client.get_risk_scenarios(
            inputs={
                "currency": "USD",
                "positions": [{"id": "stock", "sensitivities": {"equity_pct": sensitivity}}],
                "shocks": [{"name": "shock", "changes": {"equity_pct": shock}}],
            }
        )


@pytest.fixture
def trade() -> dict[str, Any]:
    return dict(
        symbol="ABC",
        side="long",
        as_of="2025-01-30",
        through="2025-01-31",
        capital=10000,
        risk_budget=1200,
        entries=[dict(price=100, fraction=0.6), dict(price=80, fraction=0.4)],
        partial_shares=[20, 10],
        stop=75,
        gap_price=60,
        slippage_bps=100,
        targets=[dict(price=110, rationale="Prior high", horizon_sessions=20)],
    )


def test_trade_fills_stop_risk_and_portfolio_with_later_ambiguous_bar(
    tmp_path: Path, trade: dict[str, Any]
) -> None:
    start = date(2024, 12, 31)
    end = date(2025, 1, 31)
    days = expected_sessions("ABC", start, end)
    assert days
    bars = [
        PriceBar(
            symbol="ABC",
            date=d,
            open=100,
            high=101,
            low=99,
            close=100,
            adj_close=100,
            volume=1000,
            source="yfinance",
            provider_symbol="ABC",
            exchange="NYQ",
            exchange_timezone="America/New_York",
            quote_unit="USD",
            split_adjusted=True,
            fetched_at=datetime(2025, 2, 1, tzinfo=UTC),
        )
        for d in days
    ]
    bars[-1] = bars[-1].model_copy(update=dict(open=70, high=111, low=65))
    series = build_price_series("ABC", bars, start, end)
    inputs = dict(
        currency="USD",
        trade=trade,
        positions=[dict(id="prior", sensitivities={"equity_pct": 10})],
        shocks=[dict(name="drawdown", changes={"equity_pct": -5})],
    )
    with (
        OneFinanceClient(cache_dir=tmp_path, audit=False) as client,
        patch.object(client, "get_price_series", return_value=series),
    ):
        result = client.get_risk_scenarios(inputs=inputs)
    assert result.trade
    market = result.trade.market
    assert market.atr14 == 2 and market.reviewed_sessions == 1
    assert market.flags[0].ambiguous_order and market.flags[0].gap_through_stop
    assert market.flags[0].entry_indexes == [0, 1]
    no_fill, first, full, partial = result.trade.fills
    assert (no_fill.shares, no_fill.loss, no_fill.unallocated_cash) == (0, 0, 10000)
    assert (first.shares, first.loss, first.unallocated_cash) == (60, 1500, 4000)
    assert (partial.shares, partial.loss, partial.unallocated_cash) == (30, 550, 7200)
    planned, slip, gap = full.cases
    assert full.entry_shares == [60, 50]
    assert planned.weighted_cost == pytest.approx(10000 / 110)
    assert planned.stop_distance_atr == pytest.approx(1750 / 220)
    assert planned.loss == 1750 and planned.exceeds_budget
    assert planned.targets[0].reward_to_risk == pytest.approx(2100 / 1750)
    assert slip.cash_shortfall == 100 and slip.loss == pytest.approx(10100 - 110 * 74.25)
    assert gap.loss == 3400
    assert [r.combined_pnl for r in result.impact] == [-50, -350, -550, -190]


def test_short_trade_keeps_scenarios_when_history_fails(
    tmp_path: Path, trade: dict[str, Any]
) -> None:
    trade.update(
        side="short",
        stop=105,
        gap_price=120,
        targets=[dict(price=70, rationale="Low", horizon_sessions=5)],
    )
    with (
        OneFinanceClient(cache_dir=tmp_path, audit=False) as client,
        patch.object(client, "get_price_series", side_effect=InsufficientDataError("missing")),
    ):
        result = client.get_risk_scenarios(
            inputs=dict(
                currency="USD", trade=trade, shocks=[dict(name="up", changes={"equity_pct": 10})]
            )
        )
    assert result.trade and result.trade.market.error
    assert result.metadata()["data_quality"] == "partial"
    planned, slip, gap = result.trade.fills[2].cases
    assert planned.loss == 1550 and planned.stop_distance_atr is None
    assert planned.targets[0].pnl == 2300 and slip.loss > planned.loss
    assert gap.loss == 3200 and result.impact[2].trade_pnl == -1000


@pytest.mark.parametrize(
    "invalid",
    [
        dict(stop=85),
        dict(gap_price=76),
        dict(slippage_bps=10000),
        dict(through="2025-01-30"),
        dict(partial_shares=[61, 0]),
        dict(entries=[dict(price=100, fraction=0.8), dict(price=80, fraction=0.3)]),
    ],
)
def test_invalid_trade_plan(tmp_path: Path, trade: dict[str, Any], invalid: dict[str, Any]) -> None:
    with (
        OneFinanceClient(cache_dir=tmp_path, audit=False) as client,
        pytest.raises(InvalidArgumentError),
    ):
        client.get_risk_scenarios(inputs=dict(currency="USD", trade=trade | invalid))
