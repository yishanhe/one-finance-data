from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

from onefinance._clock import use_clock
from onefinance.core.models import (
    EarningsCalendarEntry,
    EarningsRecord,
    ForwardEstimates,
    OptionChain,
    OptionContract,
)
from onefinance.core.preview import event_risk
from tests.unit.test_clock import FixedClock
from tests.unit.test_research import research_client
from tests.unit.test_valuation import NOW, QUOTE


def chain(day: date) -> OptionChain:
    leg = OptionContract(
        contract_symbol="ABC-C", bid=1.4, ask=1.6, strike=25, multiplier=100, volume=10
    )
    return OptionChain(
        symbol="ABC",
        calls=[leg],
        puts=[leg.model_copy(update={"contract_symbol": "ABC-P"})],
        expiration_date=day,
        source="test",
        fetched_at=NOW,
    )


@pytest.mark.parametrize("session", ["bmo", "amc", "dmh"])
@use_clock(FixedClock(instant=NOW))
def test_preview(tmp_path: Path, session: str) -> None:
    day = date(2026, 1, 16)
    # Monday is a holiday. Tuesday is the first session after Friday.
    tuesday = day + timedelta(days=4)
    other = day + timedelta(days=7)
    upcoming = EarningsCalendarEntry(
        symbol="ABC",
        report_date=day,
        time_of_day=session,
        date_is_estimate=False,
        source="test",
        fetched_at=NOW,
    )
    forecast = ForwardEstimates(
        symbol="ABC",
        period="current_Q",
        frequency="quarterly",
        horizon="0q",
        eps_estimate=1,
        source="test",
        fetched_at=NOW,
    )

    def report(ticker: str, **kwargs: object) -> list[EarningsRecord]:
        return [
            EarningsRecord(
                symbol=ticker,
                period="Q1",
                report_date=date(2025, 3, 1),
                eps_estimate=0,
                eps_actual=1,
                source="test",
                fetched_at=NOW,
            )
        ]

    with (
        research_client(tmp_path) as client,
        patch.object(client, "get_next_earnings", return_value=upcoming),
        patch.object(client, "get_earnings", side_effect=report),
        patch.object(client, "get_forward_estimates", return_value=[forecast]),
        patch.object(client, "get_options_expirations", return_value=[other, day, tuesday]),
        patch.object(client, "get_quote", return_value=QUOTE),
        patch.object(client, "get_option_chain", side_effect=lambda s, d, **kwargs: chain(d)),
    ):
        result = client.get_earnings_preview("abc", peers=["abc", "xyz"])
        assert result.event_risk and result.event_risk.expiry == (
            other if session == "amc" else tuesday
        )
        assert result.event_risk.reaction_date == (tuesday if session == "amc" else day)
        assert result.skipped_expiries[str(day)] == "NOT_AFTER_REACTION"
        assert result.event_risk.implied_move_pct == 12
        assert (result.event_risk.bid_move_pct, result.event_risk.ask_move_pct) == pytest.approx(
            (11.2, 12.8)
        )
        assert (
            result.event_risk.time_to_expiry_days
            == (result.event_risk.expiry - NOW.date()).days + 3 / 24
        )
        assert result.event_risk.quote_skew_seconds is None
        assert "unknown_quote_time" in result.event_risk.warnings
        if session == "bmo":
            with patch.object(
                client,
                "get_option_chain",
                side_effect=lambda s, d, **kw: (
                    chain(d).model_copy(update={"calls": []}) if d == tuesday else chain(d)
                ),
            ):
                retry = client.get_earnings_preview("abc", peers=[])
                assert retry.event_risk and retry.event_risk.expiry == other
                assert retry.skipped_expiries[str(tuesday)] == "NO_VALID_ATM_PAIR"
        assert result.peers["XYZ"].eps_surprise == 1 and result.consensus == [forecast]
        assert result.coverage["prints"] == 1 and result.metadata()["data_quality"] == "partial"


@pytest.mark.parametrize(
    "bad",
    [
        {"bid": 3},
        {"ask": 0},
        {"bid": 0.1},
        {"multiplier": None},
        {"volume": 0},
        {"bid": float("nan")},
        {"quote_time": NOW - timedelta(days=5)},
        {"quote_time": NOW + timedelta(seconds=1)},
    ],
)
@use_clock(FixedClock(instant=NOW))
def test_invalid_quotes(bad: dict[str, object]) -> None:
    options = chain(date(2026, 3, 20))
    invalid = options.calls[0].model_copy(update=bad)
    assert event_risk(QUOTE, options.model_copy(update={"calls": [invalid]}), NOW.date()) is None


@use_clock(FixedClock(instant=NOW))
def test_nearest_valid_pair_preserves_quotes() -> None:
    options = chain(date(2026, 3, 20))
    call = options.calls[0].model_copy(
        update=dict(strike=25.5, quote_time=NOW, contract_symbol="C2")
    )
    put = options.puts[0].model_copy(
        update=dict(strike=25.5, quote_time=NOW - timedelta(seconds=7), contract_symbol="P2")
    )
    options = options.model_copy(
        update=dict(
            calls=[options.calls[0].model_copy(update={"bid": 0}), call], puts=[*options.puts, put]
        )
    )
    result = event_risk(QUOTE, options, NOW.date())
    assert result and result.strike == 25.5 and result.quote_skew_seconds == 7
    assert result.distance_pct == 2 and result.call.bid == 1.4
    assert event_risk(QUOTE, options.model_copy(update=dict(puts=[put, put])), NOW.date()) is None
