from datetime import date, datetime
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import pandas as pd  # type: ignore[import-untyped]
import pytest

from onefinance.cache.manager import _xnys_sessions
from onefinance.core.models import EarningsRecord, PriceBar
from onefinance.core.reactions import reaction
from onefinance.providers.yfinance_provider import YFinanceProvider
from tests.unit.test_valuation import NOW

SESSIONS = sorted(_xnys_sessions()[2])
ET = ZoneInfo("America/New_York")


def report(day: date, hour: int) -> EarningsRecord:
    return EarningsRecord(
        symbol="ABC",
        period="Q3",
        report_date=day,
        report_at=datetime(day.year, day.month, day.day, hour, tzinfo=ET),
        source="test",
        fetched_at=NOW,
    )


def test_holiday_and_early_close() -> None:
    friday = date(2025, 11, 28)
    monday = date(2025, 12, 1)
    assert reaction(report(friday, 13), SESSIONS, monday, {}, {}).reaction_date == monday
    assert reaction(report(friday, 12), SESSIONS, monday, {}, {}).exclusion == "during_session"
    assert reaction(report(friday, 8), SESSIONS, monday, {}, {}).reaction_date == friday
    assert (
        reaction(report(date(2025, 11, 26), 16), SESSIONS, monday, {}, {}).reaction_date == friday
    )
    assert (
        reaction(report(friday, 0), SESSIONS, monday, {}, {}).exclusion == "ambiguous_report_time"
    )


def test_aligned_returns() -> None:
    day = date(2025, 12, 1)
    start = SESSIONS.index(day) - 1
    days = SESSIONS[start : start + 22]

    def bars(step: int) -> dict[date, PriceBar]:
        return {
            d: PriceBar(
                symbol="ABC",
                date=d,
                open=103,
                close=100 + i * step,
                adj_close=99,
                low=90,
                high=160,
                volume=10,
                source="test",
                split_adjusted=True,
                fetched_at=NOW,
            )
            for i, d in enumerate(days)
        }

    a, b = bars(2), bars(1)
    r = report(day, 7)
    event = reaction(r, SESSIONS, days[20], a, b)
    assert event.gap_pct == 3 and event.returns["5"].excess_pp == 5
    assert event.returns["20"].excess_pp == 20
    assert event.drift["20"].exclusion == "incomplete_window"
    assert event.drift["1"].return_pct == pytest.approx(200 / 102)
    del b[days[3]]
    event = reaction(r, SESSIONS, days[21], a, b)
    assert event.returns["5"].excess_pp is None and event.returns["1"].excess_pp == 1


def test_timestamp_normalization() -> None:
    ticker = MagicMock()
    ticker.earnings_history = pd.DataFrame(
        {"epsActual": [1.0]}, index=pd.to_datetime(["2025-09-30"])
    )
    ticker.earnings_dates = pd.DataFrame(
        {"Reported EPS": [1.0]}, index=pd.to_datetime(["2025-10-30T00:30:00Z"])
    )
    with patch("onefinance.providers.yfinance_provider.yf.Ticker", return_value=ticker):
        row = YFinanceProvider().get_earnings("ABC")[0]
    assert row.report_date == date(2025, 10, 29) and row.report_at and row.report_at.hour == 20
