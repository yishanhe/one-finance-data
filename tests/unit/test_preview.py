from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

from onefinance.core.models import (
    EarningsCalendarEntry,
    EarningsRecord,
    ForwardEstimates,
    OptionChain,
    OptionContract,
)
from onefinance.core.preview import event_risk
from tests.unit.test_research import research_client
from tests.unit.test_valuation import NOW, QUOTE


def chain(day: date) -> OptionChain:
    leg = OptionContract(contract_symbol="ABC", bid=1, ask=2, strike=25)
    return OptionChain(
        symbol="ABC", calls=[leg], puts=[leg], expiration_date=day, source="test", fetched_at=NOW
    )


@pytest.mark.parametrize("session", ["bmo", "amc"])
def test_preview(tmp_path: Path, session: str) -> None:
    day = date(2030, 1, 18)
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
        patch.object(client, "get_options_expirations", return_value=[other, day]),
        patch.object(client, "get_quote", return_value=QUOTE),
        patch.object(client, "get_option_chain", side_effect=lambda s, d, **kwargs: chain(d)),
    ):
        result = client.get_earnings_preview("abc", peers=["abc", "xyz"])
        assert result.event_risk and result.event_risk.expiry == (
            day if session == "bmo" else other
        )
        assert result.event_risk.implied_move_pct == 12
        assert result.peers["XYZ"].eps_surprise == 1 and result.consensus == [forecast]
        assert result.coverage["prints"] == 1 and result.metadata()["data_quality"] == "partial"


def test_invalid_quotes() -> None:
    options = chain(date(2026, 3, 20))
    assert (
        event_risk(
            QUOTE,
            options.model_copy(update={"calls": [options.calls[0].model_copy(update={"bid": 3})]}),
        )
        is None
    )
