"""Allocation scenarios: hand-checked optimizers, caps, infeasibility."""

import json
from datetime import date
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from onefinance._clock import use_clock
from onefinance.cache.manager import expected_sessions
from onefinance.core.client import OneFinanceClient
from onefinance.core.models import PriceBar
from onefinance.core.portfolio_allocation import (
    AllocationReport,
    maximum_sharpe,
    minimum_variance,
    risk_parity,
)
from tests.unit.test_cli_cache_metadata import invoke
from tests.unit.test_clock import FixedClock
from tests.unit.test_price_comparisons import history
from tests.unit.test_price_series import AFTER_CLOSE

# Uncorrelated assets, annual variances 0.04 and 0.01 (vol 20% and 10%).
COV = [[0.04, 0.0], [0.0, 0.01]]
FLOORS = [0.0, 0.0]
CAPS = [1.0, 1.0]
START = [0.5, 0.5]


def test_minimum_variance_hand_example() -> None:
    weights, converged, _ = minimum_variance(COV, FLOORS, CAPS, 1.0, START)
    # Inverse-variance weights: (1/0.04) / (1/0.04 + 1/0.01) = 0.2.
    assert weights == pytest.approx([0.2, 0.8], abs=1e-6)
    assert converged


def test_risk_parity_hand_example() -> None:
    weights, converged, _ = risk_parity(COV, FLOORS, CAPS, 1.0, START)
    # Equal risk contribution with no correlation: w_i * sigma_i equal.
    assert weights == pytest.approx([1 / 3, 2 / 3], abs=1e-5)
    assert converged


def test_maximum_sharpe_hand_example() -> None:
    # Tangency weights are proportional to Sigma^-1 excess = (2, 3).
    weights, _, _ = maximum_sharpe(COV, [0.08, 0.03], FLOORS, CAPS, 1.0, [START])
    assert weights == pytest.approx([0.4, 0.6], abs=1e-5)


def test_caps_bind_and_floors_hold() -> None:
    weights, _, _ = minimum_variance(COV, [0.1, 0.0], [1.0, 0.5], 1.0, START)
    assert weights == pytest.approx([0.5, 0.5], abs=1e-6)
    weights, _, _ = maximum_sharpe(COV, [0.08, 0.03], FLOORS, [0.3, 1.0], 1.0, [START])
    assert weights[0] == pytest.approx(0.3, abs=1e-6)
    assert sum(weights) == pytest.approx(1.0)


END = date(2026, 8, 31)
DAYS = expected_sessions("SPY", date(2026, 1, 5), END) or []
RETURNS = {
    "AAA": [0.012, -0.008, 0.004, -0.002],
    "BBB": [0.006, -0.004, 0.002, -0.001],
    "CCC": [0.002, 0.001, -0.001, 0.003],
}


def prices(symbol: str, start: date, end: date, **_: Any) -> list[PriceBar]:
    template = history(symbol)[0]
    pattern = RETURNS[symbol]
    level, bars = 100.0, []
    for i, day in enumerate(DAYS):
        if i:
            level *= 1 + pattern[i % len(pattern)]
        bars.append(template.model_copy(update=dict(date=day, adj_close=level)))
    return bars


def run(tmp_path: Path, **changes: Any) -> AllocationReport:
    inputs: dict[str, Any] = dict(
        currency="USD",
        start=str(DAYS[0]),
        end=str(END),
        risk_free_rate=0.04,
        holdings=[
            dict(symbol="AAA", weight=0.5, max_weight=0.7),
            dict(symbol="BBB", weight=0.3),
            dict(symbol="CCC", weight=0.2),
        ],
    )
    with (
        use_clock(FixedClock(instant=AFTER_CLOSE)),
        OneFinanceClient(cache_dir=tmp_path, audit=False) as client,
        patch.object(client, "get_price_history", side_effect=prices),
    ):
        return client.get_portfolio_allocation(inputs=inputs | changes)


def test_scenarios_share_history_and_report_holdout(tmp_path: Path) -> None:
    report = run(tmp_path)
    assert report.feasible and not report.conflicts
    assert report.estimation_sample_size + report.holdout_sample_size == report.sample_size
    assert report.holdout_sample_size > 0
    names = [s.name for s in report.scenarios]
    assert names == ["current", "minimum_variance", "risk_parity", "maximum_sharpe"]
    current, min_var, parity, sharpe = report.scenarios
    assert current.turnover_one_way_pct == 0
    for scenario in report.scenarios:
        assert sum(w.weight_pct for w in scenario.weights) == pytest.approx(100)
        assert scenario.realized is not None
        assert scenario.realized.sample_size == report.holdout_sample_size
    assert min_var.estimated_volatility_pct <= current.estimated_volatility_pct
    assert sharpe.estimated_sharpe is not None
    assert current.estimated_sharpe is not None
    assert sharpe.estimated_sharpe >= current.estimated_sharpe - 1e-9
    contributions = [w.risk_contribution_pct or 0 for w in parity.weights]
    assert max(contributions) - min(contributions) < 2.0
    assert all(w.weight_pct <= 70 + 1e-6 for w in min_var.weights if w.symbol == "AAA")
    assert report.frontier
    vols = [p.estimated_volatility_pct for p in report.frontier]
    assert vols == sorted(vols)
    assert report.expected_return_method == "historical"
    assert set(report.expected_returns_pct) == {"AAA", "BBB", "CCC"}


def test_caller_returns_shrinkage_and_no_holdout(tmp_path: Path) -> None:
    report = run(
        tmp_path,
        covariance=dict(method="shrinkage", shrinkage=0.5),
        expected_returns=dict(method="caller", annual=dict(AAA=0.10, BBB=0.05, CCC=0.03)),
        holdout_fraction=0.0,
        frontier_points=0,
    )
    assert report.covariance_method == "shrinkage" and report.shrinkage == 0.5
    assert report.expected_returns_pct["AAA"] == pytest.approx(10.0)
    assert all(s.realized is None for s in report.scenarios)
    assert report.frontier == []


def test_infeasible_caps_reported_not_relaxed(tmp_path: Path) -> None:
    report = run(
        tmp_path,
        holdings=[
            dict(symbol="AAA", weight=0.5, max_weight=0.3),
            dict(symbol="BBB", weight=0.3, max_weight=0.3),
            dict(symbol="CCC", weight=0.2, max_weight=0.3),
        ],
    )
    assert not report.feasible
    assert report.scenarios == [] and report.frontier == []
    assert any("caps sum" in conflict for conflict in report.conflicts)
    assert report.current_violations  # AAA current 0.5 above its 0.3 cap


def test_cli_allocation(tmp_path: Path) -> None:
    path = tmp_path / "allocation.json"
    path.write_text(
        json.dumps(
            dict(
                currency="USD",
                start=str(DAYS[0]),
                end=str(END),
                holdings=[
                    dict(symbol="AAA", weight=0.5),
                    dict(symbol="BBB", weight=0.3),
                    dict(symbol="CCC", weight=0.2),
                ],
            )
        ),
        encoding="utf-8",
    )
    with (
        use_clock(FixedClock(instant=AFTER_CLOSE)),
        OneFinanceClient(cache_dir=tmp_path, audit=False) as client,
        patch.object(client, "get_price_history", side_effect=prices),
    ):
        payload = invoke(client, ["allocation", "--input", str(path)])
    assert payload["command"] == "allocation"
    assert payload["data"]["feasible"] is True
    assert len(payload["data"]["scenarios"]) == 4
