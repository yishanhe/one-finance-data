"""Volatility window boundaries and independent price quality gates."""

from datetime import date, timedelta
from math import log, sqrt
from pathlib import Path
from unittest.mock import patch

import pytest

from onefinance._clock import use_clock
from onefinance.cache.manager import expected_sessions
from onefinance.core.client import OneFinanceClient
from onefinance.core.errors import InvalidArgumentError, NotSupportedError
from onefinance.core.models import OptionChain, OptionContract, PriceBar, Quote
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


@use_clock(FixedClock(instant=AFTER_CLOSE))
def test_bracketed_atm_variance_and_no_extrapolation(tmp_path: Path) -> None:
    spot = Quote(
        symbol="AAPL",
        price=100,
        volume=30,
        timestamp=AFTER_CLOSE,
        source="yfinance",
        fetched_at=AFTER_CLOSE,
    )
    short, invalid, long = date(2027, 1, 8), date(2027, 1, 13), date(2027, 1, 15)

    def chain(symbol: str, expiry: date, **kwargs: object) -> OptionChain:
        iv = 0.2 if expiry == short else 0.4
        call = OptionContract(
            contract_symbol="C",
            bid=4.9,
            ask=5.1,
            strike=100,
            multiplier=100,
            volume=20,
            implied_volatility=iv + 0.02,
            quote_time=AFTER_CLOSE,
        )
        put = call.model_copy(
            update=dict(
                contract_symbol="P", implied_volatility=None if expiry == invalid else iv - 0.02
            )
        )
        return OptionChain(
            symbol=symbol,
            calls=[call],
            puts=[put],
            expiration_date=expiry,
            source="yfinance",
            fetched_at=AFTER_CLOSE,
        )

    prices = bars()
    prices[-1] = prices[-1].model_copy(update=dict(close=99))
    with (
        OneFinanceClient(cache_dir=tmp_path, audit=False) as c,
        patch.object(c, "get_price_history", return_value=prices),
        patch.object(c, "get_quote", return_value=spot),
        patch.object(c, "get_options_expirations", return_value=[long, invalid, short]),
        patch.object(c, "get_option_chain", side_effect=chain),
    ):
        data = invoke(c, ["volatility", "AAPL", "--implied"])["data"]
    iv = data["implied"]
    assert iv["errors"][str(invalid)] == "NO_QUOTED_ATM_IV_PAIR"
    near = iv["windows"]["20"]
    days = 20 * 365 / 252
    weight = (days - (23 - 1 / 24)) / 7
    expected = sqrt(((1 - weight) * 20**2 * (23 - 1 / 24) + weight * 40**2 * (30 - 1 / 24)) / days)
    assert near["implied_pct"] == pytest.approx(expected)
    assert near["spread_vol_points"] == pytest.approx(
        expected - data["realized"]["20"]["annualized_pct"]
    )
    assert near["lower_offset_days"] < 0 < near["upper_offset_days"]
    assert near["upper_weight"] == pytest.approx(weight)
    assert iv["windows"]["90"]["exclusion"] == "NO_BRACKET"
    assert iv["windows"]["90"]["spread_vol_points"] is None


@use_clock(FixedClock(instant=AFTER_CLOSE))
def test_live_iv_cannot_leak_into_history_or_hide_realized(tmp_path: Path) -> None:
    with (
        OneFinanceClient(cache_dir=tmp_path, audit=False) as c,
        patch.object(c, "get_price_history", return_value=bars()),
        patch.object(
            c,
            "get_options_expirations",
            side_effect=NotSupportedError("test", "options_expirations"),
        ),
    ):
        result = c.get_volatility("AAPL", implied=True)
        assert result.realized["20"].annualized_pct == 0
        assert result.implied and result.implied.errors["options"] == "NOT_SUPPORTED"
        assert result.metadata()["data_quality"] == "partial"
        with pytest.raises(InvalidArgumentError):
            c.get_volatility("AAPL", as_of="2026-12-01", implied=True)
