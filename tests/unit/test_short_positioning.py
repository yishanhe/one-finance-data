"""Short positioning: settlement-dated trend and availability lag (R057).

Nasdaq payload shape is from the live AAPL table (2027-01-02): rows
newest first, comma-formatted interest and average volume.
"""

from datetime import UTC, date, datetime
from typing import Any

import pytest

from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import PriceBar, ShortInterest
from onefinance.core.short_positioning import (
    ShortPositioningInputs,
    build_short_positioning,
    build_trend,
    scheduled_publication,
)
from onefinance.providers.nasdaq import _short_interest_rows

NOW = datetime(2027, 1, 2, tzinfo=UTC)

NASDAQ_PAYLOAD: dict[str, Any] = {
    "data": {
        "symbol": "aapl",
        "shortInterestTable": {
            "headers": {"settlementDate": "Settlement Date"},
            "rows": [
                {
                    "settlementDate": "12/15/2026",
                    "interest": "149,531,875",
                    "avgDailyShareVolume": "36,441,469",
                    "daysToCover": 4.103344,
                },
                {
                    "settlementDate": "11/30/2026",
                    "interest": "164,838,306",
                    "avgDailyShareVolume": "47,351,383",
                    "daysToCover": 3.481172,
                },
            ],
        },
    },
    "message": None,
}


def provider_row(
    settlement: date, shares: int, *, pct: float | None = None, dtc: float | None = None
) -> ShortInterest:
    return ShortInterest(
        symbol="MSTR",
        short_interest=shares,
        short_float_pct=pct,
        days_to_cover=dtc,
        settlement_date=settlement,
        source="nasdaq",
        fetched_at=NOW,
    )


def test_nasdaq_rows_parse_and_sort() -> None:
    rows = _short_interest_rows("AAPL", NASDAQ_PAYLOAD, NOW)
    assert rows is not None
    assert [r.settlement_date for r in rows] == [date(2026, 11, 30), date(2026, 12, 15)]
    assert rows[1].short_interest == 149_531_875
    assert rows[1].avg_daily_volume == 36_441_469
    assert rows[1].days_to_cover == pytest.approx(4.103344)
    # Non-Nasdaq listings answer data: null.
    assert _short_interest_rows("GME", {"data": None, "message": "not available"}, NOW) is None


def test_scheduled_publication_is_seventh_session() -> None:
    # FINRA schedule: 2026-12-15 settlement publishes 2026-12-24;
    # 2026-12-31 publishes 2027-01-12.
    assert scheduled_publication(date(2026, 12, 15)) == date(2026, 12, 24)
    assert scheduled_publication(date(2026, 12, 31)) == date(2027, 1, 12)


def test_trend_changes_float_price_and_lag() -> None:
    rows, excluded = build_trend(
        [
            provider_row(date(2026, 11, 30), 100, dtc=2.0),
            provider_row(date(2026, 12, 15), 125, dtc=2.5),
        ],
        ShortPositioningInputs(
            float_rows=[
                {
                    "as_of": "2026-11-01",
                    "float_shares": 1000,
                    "source": "caller",
                    "definition": "float",
                },
                {
                    "as_of": "2026-12-01",
                    "float_shares": 1250,
                    "source": "caller",
                    "definition": "float",
                },
            ]
        ),
        as_of=date(2027, 1, 2),
        limit=25,
        prices={
            date(2026, 11, 30): (50.0, date(2026, 11, 30)),
            date(2026, 12, 15): (55.0, date(2026, 12, 15)),
        },
    )
    assert excluded == 0
    first, second = rows
    assert first.short_float_pct == pytest.approx(10.0)  # 100 / 1000, point-in-time float
    assert second.short_float_pct == pytest.approx(10.0)  # 125 / 1250
    assert second.float_as_of == date(2026, 12, 1)
    assert second.shares_short_change == 25
    assert second.shares_short_change_pct == pytest.approx(25.0)
    assert second.days_to_cover_change == pytest.approx(0.5)
    assert second.price_change_pct == pytest.approx(10.0)
    assert second.publication_date == date(2026, 12, 24)
    assert second.publication_basis == "scheduled_estimate"
    assert second.availability_lag_days == 9
    assert second.borrow_fee_pct is None


def test_as_of_excludes_unpublished() -> None:
    rows, excluded = build_trend(
        [
            provider_row(date(2026, 11, 30), 100),
            provider_row(date(2026, 12, 15), 125),
            provider_row(date(2026, 12, 31), 130),
        ],
        ShortPositioningInputs(),
        as_of=date(2026, 12, 20),
        limit=25,
    )
    # 12/15 publishes 12/24 and 12/31 publishes 2027-01-12: both hidden.
    assert [r.settlement_date for r in rows] == [date(2026, 11, 30)]
    assert excluded == 2
    assert rows[0].short_float_pct is None  # no float known, never zero


def test_caller_row_wins_tie_and_borrow_fees_stay_separate() -> None:
    rows, _ = build_trend(
        [provider_row(date(2026, 12, 15), 125)],
        ShortPositioningInputs(
            rows=[
                {
                    "settlement_date": "2026-12-15",
                    "publication_date": "2026-12-23",
                    "shares_short": 120,
                    "source": "finra-file",
                    "definition": "Rule 4560 census",
                }
            ],
            borrow_fees=[
                {
                    "as_of": "2026-12-15",
                    "fee_pct": 12.5,
                    "source": "broker",
                    "definition": "annualized fee",
                }
            ],
        ),
        as_of=date(2027, 1, 2),
        limit=25,
    )
    assert rows[0].origin == "caller"
    assert rows[0].shares_short == 120
    assert rows[0].publication_basis == "caller"
    assert rows[0].availability_lag_days == 8
    assert rows[0].borrow_fee_pct is None


def test_caller_validation() -> None:
    with pytest.raises(InvalidArgumentError):
        build_short_positioning(
            _FakeClient(),  # type: ignore[arg-type]
            "MSTR",
            inputs={"rows": [{"settlement_date": "2026-12-15", "source": "x", "definition": "y"}]},
        )
    with pytest.raises(InvalidArgumentError):
        build_short_positioning(_FakeClient(), "MSTR", limit=0)  # type: ignore[arg-type]


class _FakeClient:
    """Provider rows + snapshot + prices without any network."""

    def _cached_fetch(self, **kwargs: Any) -> list[ShortInterest]:
        assert kwargs["endpoint"] == "short_interest_history"
        return [
            provider_row(date(2026, 11, 30), 100, dtc=2.0),
            provider_row(date(2026, 12, 15), 125, dtc=2.5),
        ]

    def get_short_interest(self, symbol: str, *, no_cache: bool = False) -> ShortInterest:
        return ShortInterest(
            symbol=symbol,
            short_interest=125,
            short_float_pct=12.5,
            days_to_cover=2.5,
            settlement_date=date(2026, 12, 15),
            source="yfinance",
            fetched_at=NOW,
        )

    def get_price_history(
        self, symbol: str, start: date, end: date, *, no_cache: bool = False
    ) -> list[PriceBar]:
        return [
            PriceBar(
                symbol=symbol,
                date=day,
                open=close,
                high=close,
                low=close,
                close=close,
                adj_close=close,
                volume=1000,
                source="test",
                fetched_at=NOW,
            )
            for day, close in [(date(2026, 11, 30), 50.0), (date(2026, 12, 15), 55.0)]
        ]


def test_build_end_to_end_implied_float() -> None:
    result = build_short_positioning(
        _FakeClient(),  # type: ignore[arg-type]
        "MSTR",
        as_of=date(2027, 1, 2),
        inputs={
            "borrow_fees": [
                {
                    "as_of": "2026-12-15",
                    "fee_pct": 12.5,
                    "source": "broker",
                    "definition": "annualized fee",
                }
            ]
        },
    )
    assert result.status == "ok"
    assert result.coverage.provider_source == "nasdaq"
    assert result.coverage.borrow_fee_status == "caller_supplied"
    assert len(result.borrow_fees) == 1
    latest = result.rows[-1]
    # Implied float = 125 / 12.5% = 1000, dated at the Yahoo settlement.
    assert latest.float_shares == pytest.approx(1000)
    assert latest.float_source == "implied_from_short_float_pct:yfinance"
    assert latest.short_float_pct == pytest.approx(12.5)
    assert result.rows[0].short_float_pct == pytest.approx(10.0)
    assert latest.price_close == 55.0


def test_build_caller_only() -> None:
    result = build_short_positioning(
        _FakeClient(),  # type: ignore[arg-type]
        "GME",
        as_of=date(2027, 1, 2),
        inputs={
            "include_provider": False,
            "include_price": False,
            "rows": [
                {
                    "settlement_date": "2026-11-30",
                    "shares_short": 40,
                    "source": "finra-file",
                    "definition": "Rule 4560 census",
                },
                {
                    "settlement_date": "2026-12-15",
                    "shares_short": 45,
                    "source": "finra-file",
                    "definition": "Rule 4560 census",
                },
            ],
        },
    )
    assert result.status == "ok"
    assert result.coverage.provider_rows == 0
    assert result.coverage.borrow_fee_status == "pending_source"
    assert result.rows[-1].shares_short_change_pct == pytest.approx(12.5)
