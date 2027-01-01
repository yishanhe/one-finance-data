"""Signed price, Greek and terminal cash flows for option baskets."""

from datetime import timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from onefinance._clock import use_clock
from onefinance.core.client import OneFinanceClient
from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import OptionChain, OptionContract
from tests.unit.test_cli_cache_metadata import invoke
from tests.unit.test_clock import FixedClock
from tests.unit.test_greeks import chain
from tests.unit.test_price_series import AFTER_CLOSE


def spread() -> OptionChain:
    def call(strike: int, bid: float, delta: float) -> OptionContract:
        return OptionContract(
            contract_symbol=f"C{strike}",
            strike=strike,
            bid=bid,
            ask=bid + 0.2,
            multiplier=100,
            quote_time=AFTER_CLOSE - timedelta(seconds=strike),
            delta=delta,
            gamma=0.01,
            theta=-0.1,
            vega=0.2,
            rho=0.03,
        )

    return chain().model_copy(update={"calls": [call(100, 5, 0.6), call(105, 2, 0.4)]})


def legs() -> list[dict[str, Any]]:
    return [
        dict(expiration="2027-01-15", kind="call", strike=strike, quantity=qty)
        for strike, qty in ((100, 2), (105, -1))
    ]


@use_clock(FixedClock(instant=AFTER_CLOSE))
def test_signed_basket_and_inverse(tmp_path: Path) -> None:
    with (
        OneFinanceClient(cache_dir=tmp_path, audit=False) as client,
        patch.object(client, "get_option_chain", return_value=spread()),
    ):
        result = invoke(
            client,
            [
                "options",
                "AAPL",
                "--leg",
                "2027-01-15:call:100:2",
                "--leg",
                "2027-01-15:call:105:-1",
            ],
        )
        inverse = client.get_option_strategy(
            "AAPL", legs=[dict(row, quantity=-row["quantity"]) for row in legs()]
        )
    data = result["data"]
    assert result["metadata"]["data_quality"] == "complete"
    assert (data["net_bid"], data["net_ask"], data["mid"]) == (780, 840, 810)
    assert (inverse.net_bid, inverse.net_ask, inverse.mid) == (-840, -780, -810)
    assert data["quote_skew_seconds"] == 5
    assert data["net_greeks"]["delta"] == 80
    payoff = data["payoff_by_expiry"][0]
    assert payoff["slope_above_last_strike"] == 100
    assert [(p["spot"], p["pnl_at_mid"]) for p in payoff["points"]] == [
        (0, -810),
        (100, -810),
        (105, 190),
    ]


@use_clock(FixedClock(instant=AFTER_CLOSE))
@pytest.mark.parametrize(
    ("issue", "change"),
    [
        ("MISSING_CONTRACT", {"strike": 106}),
        ("AMBIGUOUS_CONTRACT", {}),
        ("UNVERIFIED_DELIVERABLE", {"multiplier": None}),
        ("INCOMPLETE_MARKET", {"bid": 0}),
        ("CROSSED_MARKET", {"ask": 1}),
        ("UNKNOWN_QUOTE_TIME", {"quote_time": None}),
        ("INVALID_QUOTE_TIME", {"quote_time": AFTER_CLOSE - timedelta(days=2)}),
        ("MISSING_GREEK", {"rho": None}),
    ],
)
def test_incomplete_legs(tmp_path: Path, issue: str, change: dict[str, Any]) -> None:
    data = spread()
    data.calls[1] = data.calls[1].model_copy(update=change)
    if issue == "AMBIGUOUS_CONTRACT":
        data.calls.append(data.calls[1])
    with (
        OneFinanceClient(cache_dir=tmp_path, audit=False) as client,
        patch.object(client, "get_option_chain", return_value=data),
    ):
        result = client.get_option_strategy("AAPL", legs=legs())
    assert result.data_quality == "partial"
    if issue == "MISSING_GREEK":
        assert result.net_greeks["rho"] is None and result.net_greeks["delta"] == 80
        assert result.mid == 810
        return
    assert issue in result.legs[1].issues
    if issue == "UNKNOWN_QUOTE_TIME":
        assert result.quote_skew_seconds is None and result.mid == 810
        return
    assert result.net_ask is None and result.mid is None
    if issue == "INCOMPLETE_MARKET":
        assert result.net_bid == 780
    else:
        assert result.net_bid is None
    if issue in ("MISSING_CONTRACT", "AMBIGUOUS_CONTRACT", "UNVERIFIED_DELIVERABLE"):
        assert result.payoff_by_expiry == [] and result.net_greeks["delta"] is None
    else:
        assert result.payoff_by_expiry[0].points[-1].pnl_at_mid is None


@use_clock(FixedClock(instant=AFTER_CLOSE))
def test_calendar_puts_are_separate_payoffs(tmp_path: Path) -> None:
    rows = legs()
    rows[1]["expiration"] = "2027-02-19"
    for row in rows:
        row["kind"] = "put"
    data = spread()
    near = data.model_copy(update={"puts": data.calls})
    far = near.model_copy(update={"expiration_date": near.expiration_date + timedelta(days=35)})
    with (
        OneFinanceClient(cache_dir=tmp_path, audit=False) as client,
        patch.object(
            client,
            "get_option_chain",
            side_effect=lambda sym, d, **kw: near if d == near.expiration_date else far,
        ),
    ):
        result = client.get_option_strategy("AAPL", legs=rows)
    assert [p.points[0].intrinsic for p in result.payoff_by_expiry] == [20000, -10500]
    assert [p.slope_above_last_strike for p in result.payoff_by_expiry] == [0, 0]


@pytest.mark.parametrize(
    "change",
    [
        {"quantity": 0},
        {"quantity": True},
        {"strike": 100},
        {"strike": float("inf")},
        {"kind": "stock"},
    ],
)
def test_invalid_leg_requests(tmp_path: Path, change: dict[str, Any]) -> None:
    rows = legs()
    rows[1].update(change)
    with (
        OneFinanceClient(cache_dir=tmp_path, audit=False) as client,
        pytest.raises(InvalidArgumentError),
    ):
        client.get_option_strategy("AAPL", legs=rows)
