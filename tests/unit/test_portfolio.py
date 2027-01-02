"""Portfolio return, flow, attribution and risk identities."""

import json
from datetime import date
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from onefinance._clock import use_clock
from onefinance.cache.manager import expected_sessions
from onefinance.core.client import OneFinanceClient
from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import PriceBar
from onefinance.core.portfolio import PortfolioReport
from tests.unit.test_cli_cache_metadata import invoke
from tests.unit.test_clock import FixedClock
from tests.unit.test_price_comparisons import history
from tests.unit.test_price_series import AFTER_CLOSE

END = date(2026, 8, 31)
DAYS = expected_sessions("SPY", date(2026, 6, 1), END) or []
N = len(DAYS) - 1
RETURNS = {
    "SPY": [0.01, -0.005, 0.002],
    "AAA": [0.03, -0.01, 0.0],
    "BBB": [-0.01, 0.01, 0.004],
    "XLK": [0.015, -0.01, 0.005],
    "XLF": [0.0, 0.004, -0.002],
    "FLAT": [0.0],
}


def prices(symbol: str, start: date, end: date, **_: Any) -> list[PriceBar]:
    template = history(symbol)[0]
    pattern = RETURNS.get(symbol, [0.0])
    level, bars = 100.0, []
    for i, day in enumerate(DAYS):
        if i:
            level *= 1 + pattern[i % len(pattern)]
        bars.append(template.model_copy(update=dict(date=day, adj_close=level)))
    if symbol == "GAP":
        bars.pop(8)
    return bars


def run(tmp_path: Path, **changes: Any) -> PortfolioReport:
    inputs: dict[str, Any] = dict(
        currency="USD",
        start=str(DAYS[0]),
        end=str(END),
        rebalance="none",
        cash_weight=0.1,
        holdings=[
            dict(symbol="aaa", weight=0.5, group="tech"),
            dict(symbol="BBB", weight=0.4, group="other"),
        ],
    )
    with (
        use_clock(FixedClock(instant=AFTER_CLOSE)),
        OneFinanceClient(cache_dir=tmp_path, audit=False) as client,
        patch.object(client, "get_price_history", side_effect=prices),
    ):
        return client.get_portfolio_performance(inputs=inputs | changes)


def growth(symbol: str, a: int = 0, b: int = N) -> float:
    bars = prices(symbol, DAYS[0], END)
    return bars[b].adj_close / bars[a].adj_close


def test_buy_and_hold_drift_and_contributions(tmp_path: Path) -> None:
    data = run(tmp_path)
    total = 0.5 * growth("AAA") + 0.4 * growth("BBB") + 0.1
    assert data.performance and data.cash_end_weight_pct is not None
    assert data.performance.total_return_pct == pytest.approx(100 * (total - 1))
    first, second = data.holdings
    assert first.contribution_pp == pytest.approx(50 * (growth("AAA") - 1))
    assert first.end_weight_pct == pytest.approx(50 * growth("AAA") / total)
    assert first.drift_pp == pytest.approx(50 * growth("AAA") / total - 50)
    assert second.end_weight_pct is not None and first.end_weight_pct is not None
    assert first.end_weight_pct + second.end_weight_pct + data.cash_end_weight_pct == (
        pytest.approx(100)
    )
    assert data.rebalance_dates == [] and data.rebalance_traded_pct == 0


def test_monthly_rebalance_resets_weights(tmp_path: Path) -> None:
    data = run(tmp_path, rebalance="monthly", annual_cash_rate=0.05)
    cuts = [0, *(DAYS.index(d) for d in data.rebalance_dates), N]
    assert [d.month for d in data.rebalance_dates] == [6, 7]
    expected = 1.0
    for a, b in zip(cuts, cuts[1:], strict=False):
        cash = 1.05 ** ((b - a) / 252)
        expected *= 0.5 * growth("AAA", a, b) + 0.4 * growth("BBB", a, b) + 0.1 * cash
    assert data.performance and data.cash_contribution_pp is not None
    assert data.performance.total_return_pct == pytest.approx(100 * (expected - 1))
    parts = [h.contribution_pp or 0 for h in data.holdings] + [data.cash_contribution_pp]
    assert sum(parts) == pytest.approx(data.performance.total_return_pct)
    assert data.rebalance_traded_pct and data.rebalance_traded_pct > 0


def test_flow_timing_changes_only_money_weighted_return(tmp_path: Path) -> None:
    flows = [
        dict(date=str(DAYS[20]), amount=500.0),
        dict(date=str(DAYS[40]), amount=-300.0),
    ]
    plain = run(tmp_path, initial_value=1000.0)
    moved = run(tmp_path, initial_value=1000.0, flows=flows)
    assert plain.performance and moved.performance and plain.money_weighted
    assert moved.performance.total_return_pct == plain.performance.total_return_pct
    # With no flows both measures are the same return.
    assert plain.money_weighted.period_return_pct == pytest.approx(
        plain.performance.total_return_pct
    )
    money = moved.money_weighted
    assert money and money.period_return_pct is not None
    assert money.net_flows == 200
    assert money.gain == pytest.approx(money.ending_value - 1200)
    span = (DAYS[-1] - DAYS[0]).days
    rate = 1 + money.period_return_pct / 100
    value = 1000 * rate
    for day, amount in ((DAYS[20], 500), (DAYS[40], -300)):
        value += amount * rate ** ((DAYS[-1] - day).days / span)
    assert value == pytest.approx(money.ending_value)


@pytest.mark.parametrize("rebalance", ["none", "monthly"])
def test_group_effects_explain_excess(tmp_path: Path, rebalance: str) -> None:
    groups = [
        dict(group="tech", symbol="XLK", weight=0.6),
        dict(group="finance", symbol="XLF", weight=0.4),
    ]
    data = run(tmp_path, rebalance=rebalance, benchmark_groups=groups)
    result = data.attribution
    assert result and data.performance
    assert result.excess_return_pp == pytest.approx(
        data.performance.total_return_pct - result.benchmark_return_pct
    )
    assert sum(g.allocation_pp + g.selection_pp for g in result.groups) == pytest.approx(
        result.excess_return_pp
    )
    rows = {g.group: g for g in result.groups}
    assert set(rows) == {"tech", "finance", "other", "cash"}
    # Without a benchmark weight or a holding there is no selection to measure.
    assert rows["finance"].selection_pp == rows["other"].selection_pp == 0
    if rebalance == "none":
        reference = 0.6 * growth("XLK") + 0.4 * growth("XLF")
        assert result.benchmark_return_pct == pytest.approx(100 * (reference - 1))
        assert rows["tech"].selection_pp == pytest.approx(50 * (growth("AAA") - growth("XLK")))
        assert rows["tech"].allocation_pp == pytest.approx(-10 * (growth("XLK") - reference))


def test_risk_shares_hedge_and_concentration(tmp_path: Path) -> None:
    data = run(
        tmp_path,
        cash_weight=0.5,
        holdings=[
            dict(symbol="SPY", weight=1.0),
            dict(symbol="AAA", weight=-0.5),
            dict(symbol="FLAT", weight=0.0),
        ],
    )
    assert data.risk and data.risk.weight_basis == "ending"
    shares = [h.variance_share_pct or 0 for h in data.holdings]
    assert sum(shares) == pytest.approx(100)
    assert min(shares) < 0 and data.risk.effective_risk_holdings is None
    assert data.holdings[0].beta == pytest.approx(1)
    assert data.risk.beta == pytest.approx(
        sum((h.end_weight_pct or 0) * (h.beta or 0) for h in data.holdings) / 100
    )
    gross = [abs(h.end_weight_pct or 0) for h in data.holdings]
    assert data.concentration.gross_exposure_pct == pytest.approx(sum(gross))
    assert data.concentration.effective_holdings == pytest.approx(
        sum(gross) ** 2 / sum(g * g for g in gross)
    )


def test_unpriced_holding_leaves_total_unknown(tmp_path: Path) -> None:
    path = tmp_path / "portfolio.json"
    path.write_text(
        json.dumps(
            dict(
                currency="USD",
                start=str(DAYS[0]),
                end=str(END),
                rebalance="none",
                initial_value=100.0,
                holdings=[dict(symbol="AAA", weight=0.7), dict(symbol="GAP", weight=0.3)],
            )
        )
    )
    with (
        use_clock(FixedClock(instant=AFTER_CLOSE)),
        OneFinanceClient(cache_dir=tmp_path / "cache", audit=False) as client,
        patch.object(client, "get_price_history", side_effect=prices),
    ):
        result = invoke(client, ["portfolio", "--input", str(path)])
    data = result["data"]
    assert result["metadata"]["data_quality"] == "partial"
    assert list(data["excluded"]) == ["GAP"] and data["holdings"][1]["issues"]
    assert data["performance"] is data["money_weighted"] is data["rebalance_traded_pct"] is None
    assert data["holdings"][0]["contribution_pp"] is data["holdings"][0]["end_weight_pct"] is None
    assert data["holdings"][0]["total_return_pct"] == pytest.approx(100 * (growth("AAA") - 1))
    assert data["risk"]["weight_basis"] == "starting"
    assert data["risk"]["uncovered_weight_pct"] == pytest.approx(30)
    assert data["concentration"]["largest_symbol"] == "AAA"


@pytest.mark.parametrize(
    "changes",
    [
        dict(cash_weight=0.2),
        dict(currency="EUR"),
        dict(rebalance="weekly"),
        dict(start="2026-08-20"),
        dict(start="2026-05-31"),
        dict(end="2026-08-30"),
        dict(holdings=[dict(symbol="AAA", weight=0.5), dict(symbol="aaa", weight=0.4)]),
        dict(flows=[dict(date=str(DAYS[9]), amount=1.0)]),
        dict(initial_value=10.0, flows=[dict(date=str(DAYS[0]), amount=1.0)]),
        dict(initial_value=10.0, flows=[dict(date="2026-07-04", amount=1.0)]),
        dict(initial_value=10.0, flows=[dict(date=str(DAYS[9]), amount=-50.0)]),
        dict(benchmark_groups=[dict(group="tech", symbol="XLK", weight=0.9)]),
        dict(benchmark_groups=[dict(group="cash", symbol="XLK", weight=1.0)]),
        dict(
            holdings=[dict(symbol="AAA", weight=0.9)],
            benchmark_groups=[dict(group="tech", symbol="XLK", weight=1.0)],
        ),
    ],
)
def test_reject_inconsistent_inputs(tmp_path: Path, changes: dict[str, Any]) -> None:
    with pytest.raises(InvalidArgumentError):
        run(tmp_path, **changes)
