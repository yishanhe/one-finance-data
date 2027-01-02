"""Replay diagnostics: compounding, split purge, drawdown and bias evidence."""

from datetime import UTC, datetime
from typing import Any
from unittest.mock import Mock

import pytest

from onefinance.cache.manager import _is_trading_day
from onefinance.core.client import OneFinanceClient
from onefinance.core.errors import InvalidArgumentError, ProviderError
from onefinance.core.models import CorporateAction, PriceBar
from onefinance.core.series import build_price_series
from tests.unit.test_universe import series

FLAT = [b for b in series(0, 500) if _is_trading_day(b.date)]
DAYS = [b.date for b in FLAT]


def _bars(symbol: str, closes: dict[int, float] | None = None) -> list[PriceBar]:
    """Flat 100 closes, with overrides by negative session index."""
    rows = [b.model_copy(update={"symbol": symbol}) for b in FLAT]
    for i, close in (closes or {}).items():
        update = dict(close=close, adj_close=close, high=max(close, 101), low=min(close, 99))
        rows[i] = rows[i].model_copy(update=update)
    return rows


def _replay(histories: dict[str, list[PriceBar]], **kwargs: Any) -> dict[str, Any]:
    client = Mock()
    client.get_price_series.side_effect = lambda name, *a, **k: build_price_series(
        name, histories[name], DAYS[0], DAYS[-1]
    )
    client.get_corporate_actions.side_effect = kwargs.pop("actions", lambda *a, **k: [])
    names = kwargs.pop("names", [n for n in histories if n != "SPY"])
    args: dict[str, Any] = dict(as_of=str(DAYS[-1]), replay=17, holding_days=5) | kwargs
    data = OneFinanceClient.get_scan(client, names, **args)["data"]["replay"]
    return dict(data)


def _flags(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {f["code"]: f for f in data["diagnostics"]["flags"]}


def test_daily_drawdown_and_costs() -> None:
    # Entry is session -16. The price halves inside the first interval and
    # recovers by its exit, so interval endpoints show no loss.
    data = _replay({"SPY": _bars("SPY"), "A": _bars("A", {-14: 50})}, cost_bps=100)
    full = data["diagnostics"]["full"]
    assert full["start"] == DAYS[-16] and full["end"] == DAYS[-1]
    assert full["cohorts"] == dict(total=4, finished=3, invested=3, cash=0, priced=3)
    assert full["gross_return_pct"] == pytest.approx(0)
    # One purchase and one liquidation at 1% each.
    assert full["net_return_pct"] == pytest.approx(100 * (0.99**2 - 1))
    assert full["net_return_pct"] == pytest.approx(data["net_compounded_return_pct"])
    assert full["cost_drag_pp"] == pytest.approx(-full["net_return_pct"])
    assert full["traded_pct"] == pytest.approx(200)
    assert full["drawdown"]["depth_pct"] == pytest.approx(100 * (1 - 0.99 * 0.5))
    assert full["drawdown"]["trough"] == DAYS[-14]
    assert full["benchmark_drawdown"]["depth_pct"] == 0
    assert full["beat_benchmark"] == dict(count=0, eligible=3)
    flags = _flags(data)
    assert flags.keys() == {"fixed_universe_selection_bias", "unfinished_intervals"}


def test_split_excludes_crossing_interval() -> None:
    histories = {"SPY": _bars("SPY"), "A": _bars("A", {-11: 110, -6: 121, -1: 242})}
    signals = [DAYS[i] for i in (-17, -12, -7, -2)]
    # The second interval starts before the date and ends after it.
    data = _replay(histories, oos_start=str(DAYS[-9]))["diagnostics"]
    assert data["excluded_from_split"] == [signals[1]]
    before, after = data["in_sample"], data["out_of_sample"]
    assert before["end"] < data["oos_start"] <= after["start"]
    assert before["gross_return_pct"] == pytest.approx(10)
    assert after["gross_return_pct"] == pytest.approx(100)
    assert after["cohorts"]["total"] == 2 and after["cohorts"]["finished"] == 1
    assert data["full"]["gross_return_pct"] == pytest.approx(142)


@pytest.mark.parametrize(
    "args",
    [
        dict(oos_start="soon"),
        dict(oos_start=str(DAYS[-17])),
        dict(oos_start=str(DAYS[-1])),
        dict(oos_start=str(DAYS[-9]), replay=None, holding_days=None),
    ],
)
def test_reject_empty_or_invalid_split(args: dict[str, Any]) -> None:
    with pytest.raises(InvalidArgumentError):
        _replay({"SPY": _bars("SPY"), "A": _bars("A")}, **args)


def test_incomplete_history_and_dividends_are_disclosed() -> None:
    def actions(symbol: str, **_: Any) -> list[CorporateAction]:
        if symbol == "A":
            raise ProviderError("DATA_NOT_FOUND", "none", provider="test")
        return [
            CorporateAction(
                symbol=symbol,
                date=DAYS[-15],
                action_type="dividend",
                amount=5.0,
                source="test",
                fetched_at=datetime(2025, 1, 1, tzinfo=UTC),
            )
        ]

    histories = {"SPY": _bars("SPY", {-13: 90}), "A": _bars("A"), "GONE": _bars("GONE")[:-14]}
    data = _replay(histories, actions=actions)
    full = data["diagnostics"]["full"]
    assert full["benchmark_return_pct"] == pytest.approx(5)
    assert full["benchmark_drawdown"]["depth_pct"] == pytest.approx(100 * (1 - 95 / 105))
    flags = _flags(data)
    assert flags["missing_dividends"]["symbols"] == ["A"]
    assert flags["excluded_histories"]["symbols"] == ["GONE"]
    assert "unknown_signals" not in flags and "zero_trading_cost" in flags


def test_former_listing_without_exit_keeps_return_unknown() -> None:
    start, end = DAYS[-17], DAYS[-1]
    roster = dict(
        source="sample",
        coverage_start=start,
        coverage_end=end,
        intervals=[
            dict(issuer_id=s, symbol=s, effective_from=start, known_from=start)
            for s in ("A", "GONE")
        ],
    )
    histories = {"SPY": _bars("SPY"), "A": _bars("A"), "GONE": _bars("GONE")[:-14]}
    data = _replay(histories, names=None, membership=roster)
    flags = _flags(data)
    assert flags["unverified_membership"]["coverage"] == "partial"
    assert flags["unavailable_returns"]["rows"] == [
        dict(as_of=start, symbol="GONE", reason="missing_exit")
    ]
    assert list(flags["unknown_signals"]["symbols"]) == [str(DAYS[i]) for i in (-12, -7, -2)]
    full = data["diagnostics"]["full"]
    assert full["cohorts"]["finished"] == 3 and full["cohorts"]["priced"] == 0
    assert full["net_return_pct"] is full["drawdown"] is full["net_excess_pp"] is None
    assert full["benchmark_return_pct"] == pytest.approx(0)
