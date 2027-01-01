"""Dated settlement evidence and portfolio turnover across changes of listing."""

from datetime import date, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from onefinance.cache.manager import _is_trading_day
from onefinance.core.client import OneFinanceClient
from onefinance.core.errors import InvalidArgumentError
from onefinance.core.membership import Membership
from onefinance.core.series import build_price_series
from tests.unit.test_universe import series

BARS = [b for b in series(0, 500) if _is_trading_day(b.date)]
SIGNAL, CHANGE, EXIT, END = (BARS[i].date for i in (-12, -8, -6, -1))


def roster(*, rename: bool = False, **terms: Any) -> dict[str, Any]:
    settlement = dict(
        source="agent notice", currency="USD", known_from=CHANGE, settled_on=EXIT, cash_per_share=0
    )
    if rename:
        settlement.update(successor="NEW", successor_exchange="NMS", conversion_ratio=1.2)
    settlement.update(terms)
    members = [
        dict(
            symbol="OLD",
            issuer_id="1",
            effective_from=SIGNAL,
            known_from=SIGNAL,
            exit_reason="ticker_change" if rename else "delisted",
            effective_to=CHANGE,
            known_to=CHANGE,
            settlement=settlement,
        )
    ]
    if rename:
        members.append(dict(symbol="NEW", issuer_id="1", effective_from=CHANGE, known_from=CHANGE))
    return dict(
        source="sample",
        coverage_start=SIGNAL,
        coverage_end=END,
        coverage="complete",
        intervals=members,
    )


def replay(packet: dict[str, Any], *, distributions: bool = False) -> dict[str, Any]:
    def prices(symbol: str, start: date, end: date, **kwargs: Any) -> Any:
        bars = [
            b.model_copy(
                update=dict(
                    symbol=symbol,
                    provider_symbol=symbol,
                    exchange="NMS",
                    exchange_timezone="America/New_York",
                    quote_unit="USD",
                )
            )
            for b in BARS
            if b.date <= end
        ]
        return build_price_series(symbol, bars, start, end)

    client = Mock()
    client.get_price_series.side_effect = prices
    client.get_corporate_actions.return_value = []
    if distributions:
        client.get_corporate_actions.side_effect = lambda symbol, **kw: [
            SimpleNamespace(action_type="dividend", date=day, amount=1 if symbol == "OLD" else 2)
            for day in (BARS[-11].date, BARS[-9].date, CHANGE, EXIT)
        ]
    output: dict[str, Any] = OneFinanceClient.get_scan(
        client, membership=packet, as_of=str(END), replay=12, holding_days=5, cost_bps=10
    )["data"]["replay"]
    return output


@pytest.mark.parametrize("cash", [0, 75, 112.5])
def test_confirmed_cash_or_extinguishment(cash: float) -> None:
    result = replay(roster(cash_per_share=cash))
    first, second, _ = result["cohorts"]
    assert first["return_pct"] == pytest.approx(cash - 100)
    assert first["listing_changes"]["OLD"]["cash"] == cash
    assert first["traded_pct"] == 100 and second["traded_pct"] == 0
    assert result["compounded_return_pct"] == pytest.approx(cash - 100)
    assert result["net_compounded_return_pct"] == pytest.approx(cash * 0.999 - 100)


def test_successor_proceeds_and_turnover() -> None:
    result = replay(roster(rename=True))
    first, second, _ = result["cohorts"]
    assert first["membership"]["members"] == {"OLD": "1"}
    assert first["return_pct"] == pytest.approx(20)
    assert first["listing_changes"]["OLD"]["ending_symbol"] == "NEW"
    assert second["selected"] == ["NEW"]
    assert second["traded_pct"] == pytest.approx(100)  # final sale only
    paid = replay(roster(rename=True), distributions=True)["cohorts"][0]
    # One old dividend and two new dividends per successor share.
    assert paid["listing_changes"]["OLD"]["dividends"] == pytest.approx(1 + 1.2 * 4)
    assert paid["return_pct"] == pytest.approx(25.8)
    # Stock acquired outside the original roster must be priced but never ranked.
    mixed = replay(
        roster(successor="BUYER", successor_exchange="NMS", conversion_ratio=0.5, cash_per_share=30)
    )
    first, second, _ = mixed["cohorts"]
    assert first["return_pct"] == pytest.approx(-20)
    assert second["selected"] == []
    assert second["traded_pct"] == pytest.approx(62.5)


@pytest.mark.parametrize(
    ("change", "issue"),
    [
        (dict(settled_on=EXIT + timedelta(days=1)), "pending_settlement"),
        (dict(known_from=END + timedelta(days=1)), "unknown_proceeds"),
        (dict(rename=True, successor_exchange="NYQ"), "unverified_successor"),
    ],
)
def test_unavailable_is_not_a_realized_loss(change: dict[str, Any], issue: str) -> None:
    packet = roster(**change)
    result = replay(packet)
    first = result["cohorts"][0]
    assert first["listing_changes"]["OLD"]["issue"] == issue
    assert first["unavailable"] == ["OLD"]
    assert first["return_pct"] is result["compounded_return_pct"] is None
    if issue == "unknown_proceeds":
        assert not first["listing_changes"]["OLD"]["events"]
        assert "settlement" not in Membership.parse(packet).history(END)["intervals"][0]


@pytest.mark.parametrize(
    "bad",
    [
        dict(currency="EUR"),
        dict(cash_per_share=-1),
        dict(successor="OTHER"),
        dict(settled_on=SIGNAL),
        dict(conversion_ratio=0),
    ],
)
def test_reject_inconsistent_terms(bad: dict[str, Any]) -> None:
    with pytest.raises(InvalidArgumentError):
        Membership.parse(roster(rename=True, **bad))
