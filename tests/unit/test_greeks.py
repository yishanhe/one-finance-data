"""Numerical checks and integration boundaries for opt-in option sensitivities."""

from datetime import date, timedelta
from math import exp, log, sqrt
from pathlib import Path
from statistics import NormalDist
from unittest.mock import patch

import pytest

from onefinance._clock import use_clock
from onefinance.core.client import OneFinanceClient
from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import OptionChain, OptionContract, Quote
from onefinance.options.greeks import model_chain, model_inputs, sensitivities
from tests.unit.test_cli_cache_metadata import invoke
from tests.unit.test_client import _FakeProvider
from tests.unit.test_clock import FixedClock
from tests.unit.test_price_series import AFTER_CLOSE


@pytest.mark.parametrize("call", [True, False])
def test_sensitivities_match_repricing(call: bool) -> None:
    def price(s: float = 97, t: float = 0.4, v: float = 0.22, r: float = 0.035) -> float:
        fwd = s * exp((r - 0.01) * t)
        width = v * sqrt(t)
        d = log(fwd / 100) / width
        cdf = NormalDist().cdf
        value = fwd * cdf(d + width / 2) - 100 * cdf(d - width / 2)
        return exp(-r * t) * (value if call else value + 100 - fwd)

    h = 0.00001
    result = sensitivities(97, 100, 0.4, 0.22, 0.035, 0.01, call=call)
    assert result == pytest.approx(
        {
            "delta": (price(97 + h) - price(97 - h)) / (2 * h),
            "gamma": (price(97.01) + price(96.99) - 2 * price()) / 0.01**2,
            "vega": (price(v=0.22 + h) - price(v=0.22 - h)) / (200 * h),
            "rho": (price(r=0.035 + h) - price(r=0.035 - h)) / (200 * h),
            "theta": (price(t=0.4 - h) - price(t=0.4 + h)) / (730 * h),
        }
    )


def chain() -> OptionChain:
    return OptionChain(
        symbol="AAPL",
        expiration_date=date(2027, 1, 15),
        source="fake",
        fetched_at=AFTER_CLOSE,
        calls=[
            OptionContract(
                contract_symbol="C", strike=100, multiplier=100, implied_volatility=0.25, delta=0
            )
        ],
        puts=[
            OptionContract(contract_symbol="P", strike=100, multiplier=100),
            OptionContract(contract_symbol="P2", strike=105, implied_volatility=0.25),
        ],
    )


@use_clock(FixedClock(instant=AFTER_CLOSE))
def test_cli_preserves_greeks_and_raw_cache(tmp_path: Path) -> None:
    provider = _FakeProvider()
    spot = Quote(
        symbol="AAPL",
        timestamp=AFTER_CLOSE - timedelta(hours=1),
        price=101,
        volume=1,
        source="spot",
        fetched_at=AFTER_CLOSE,
    )
    raw = chain()
    with (
        OneFinanceClient(providers=provider, cache_dir=tmp_path, audit=False) as client,
        patch.object(provider, "get_option_chain", return_value=raw),
        patch.object(provider, "get_quote", return_value=spot),
    ):
        args = ["options", "AAPL", "-e", "2027-01-15"]
        modeled = [*args, "--greeks", "--risk-free-rate", "0.04", "--dividend-yield", "0"]
        response = invoke(client, modeled)
        assert invoke(client, [*modeled, "--dry-run"])["plan"]["cache_hit_predicted"]
        original = invoke(client, args)
    assert original["metadata"]["cache_hit"]
    assert "greek_model" not in original["data"]
    assert original["data"]["calls"][0]["gamma"] is None
    call = response["data"]["calls"][0]
    assert call["delta"] == 0 and call["gamma"] > 0
    assert call["modeled_greeks"] == ["gamma", "theta", "vega", "rho"]
    assert [leg["greek_exclusion"] for leg in response["data"]["puts"]] == [
        "INVALID_IV",
        "UNVERIFIED_DELIVERABLE",
    ]
    assert response["metadata"]["data_quality"] == "partial"


@pytest.mark.parametrize(
    ("enabled", "rate", "dividend"),
    [(True, None, 0), (True, 0, None), (True, float("inf"), 0), (True, 0, -1), (False, 0, 0)],
)
def test_explicit_carry_inputs(enabled: bool, rate: float | None, dividend: float | None) -> None:
    with pytest.raises(InvalidArgumentError):
        model_inputs(enabled, rate, dividend)


@use_clock(FixedClock(instant=AFTER_CLOSE))
@pytest.mark.parametrize(
    "reason", ["EXPIRED", "STALE_CHAIN", "UNVERIFIED_SPOT_TIME", "MISSING_SPOT"]
)
def test_no_estimates_without_valid_times(reason: str) -> None:
    data = chain()
    if reason == "EXPIRED":
        data = data.model_copy(update={"expiration_date": AFTER_CLOSE.date()})
    if reason == "STALE_CHAIN":
        data = data.model_copy(update={"fetched_at": AFTER_CLOSE - timedelta(days=1)})
    quote = (
        None
        if reason == "MISSING_SPOT"
        else Quote(
            symbol="AAPL",
            timestamp=AFTER_CLOSE,
            price=101,
            volume=1,
            source="spot",
            fetched_at=AFTER_CLOSE,
        )
    )
    call = model_chain(data, quote, AFTER_CLOSE, (0, 0)).calls[0]
    assert call.greek_exclusion == reason and call.delta == 0 and call.gamma is None
