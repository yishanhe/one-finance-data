"""Coverage, time boundaries and event identity in a watchlist calendar."""

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from freezegun import freeze_time

from onefinance.core.client import OneFinanceClient
from onefinance.core.errors import InvalidArgumentError, NotSupportedError
from onefinance.core.models import (
    CorporateAction,
    EarningsCalendarEntry,
    EconomicEvent,
    IpoCalendarEntry,
    Quote,
    SplitCalendarEntry,
)
from tests.unit.test_cli_cache_metadata import invoke

NOW = datetime(2026, 7, 2, 1, tzinfo=UTC)
DAY = date(2026, 7, 1)
TOMORROW = DAY + timedelta(days=1)
YESTERDAY = DAY - timedelta(days=1)


@pytest.fixture
def feeds() -> Mock:
    client = Mock(spec=OneFinanceClient)
    client.get_catalyst_calendar.side_effect = lambda *a, **kw: (
        OneFinanceClient.get_catalyst_calendar(client, *a, **kw)
    )
    earnings = EarningsCalendarEntry(
        symbol="ABC",
        report_date=TOMORROW,
        year=2026,
        quarter=2,
        eps_estimate=3,
        time_of_day="amc",
        source="calendar",
        fetched_at=NOW,
    )
    client.get_earnings_calendar.return_value = [
        earnings,
        earnings.model_copy(update={"symbol": "OTHER"}),
    ]
    client.get_next_earnings.return_value = earnings.model_copy(
        update={"source": "issuer", "date_is_estimate": False}
    )
    client.get_economic_calendar.return_value = [
        EconomicEvent(
            event="Orders",
            event_date=TOMORROW,
            event_time="00:30",
            country="US",
            previous=0,
            previous_original=1,
            previous_revised=0,
            source="yfinance",
            fetched_at=NOW,
        ),
        EconomicEvent(
            event="Prices",
            event_date=TOMORROW,
            event_time="08:30",
            previous_original=2,
            previous_revised=2,
            source="other",
            fetched_at=NOW,
        ),
    ]
    client.get_ipo_calendar.return_value = [
        IpoCalendarEntry(
            company="New", ipo_date=TOMORROW, status="withdrawn", source="market", fetched_at=NOW
        )
    ]
    client.get_splits_calendar.return_value = [
        SplitCalendarEntry(
            symbol="ABC", split_date=YESTERDAY, split_ratio=4, source="market", fetched_at=NOW
        )
    ]
    client.get_corporate_actions.return_value = [
        CorporateAction(
            symbol="ABC",
            date=YESTERDAY,
            action_type="split",
            split_ratio=4,
            source="actions",
            fetched_at=NOW,
        ),
        CorporateAction(
            symbol="ABC",
            date=YESTERDAY,
            action_type="dividend",
            amount=1,
            source="actions",
            fetched_at=NOW,
        ),
    ]
    client.get_quotes.return_value = [
        Quote(
            symbol="ABC",
            timestamp=NOW,
            price=100,
            volume=100,
            source="yfinance",
            fetched_at=NOW,
            ex_dividend_date=TOMORROW,
        )
    ]
    return client


@freeze_time(NOW)
def test_calendar_combines_matching_dates_and_keeps_previous_values(
    feeds: Mock, tmp_path: Path
) -> None:
    args = [
        "calendar",
        "--catalysts",
        "abc",
        "ABC",
        "--start",
        str(YESTERDAY),
        "--end",
        str(TOMORROW),
    ]
    main = feeds.get_earnings_calendar.return_value[0]
    feeds.get_next_earnings.return_value = feeds.get_next_earnings.return_value.model_copy(
        update={"time_of_day": None}
    )
    feeds.get_earnings_calendar.side_effect = lambda *a, **kw: (
        [main.model_copy(update={"source": "yfinance"})]
        if kw.get("provider") == "yfinance"
        else [
            main.model_copy(update={"time_of_day": None, "quarter": None}),
            main.model_copy(update={"symbol": "OTHER"}),
        ]
    )
    result = invoke(feeds, args)
    data = result["data"]
    assert data["symbols"] == ["ABC"]
    assert sorted(e["kind"] for e in data["past"]) == ["dividend", "split"]
    assert data["withdrawn"][0]["details"]["company"] == "New"
    (release,) = data["today"]
    assert (release["event_date"], release["event_time"], release["timezone"]) == (
        "2026-07-01",
        "20:30",
        "America/New_York",
    )
    assert release["revisions"] == [dict(field="previous", before=1, after=0, basis="provider")]
    future = {e["kind"]: e for e in data["upcoming"]}
    assert len(data["upcoming"]) == 3
    assert future["macro"]["timezone"] is None
    assert future["macro"]["revisions"] == []
    assert future["macro"]["details"]["prior_revision"] == 0
    assert future["dividend"]["details"] == {"basis": "quote_ex_date"}
    report = future["earnings"]
    assert report["confirmation"] == "confirmed" and report["timing"] == "amc"
    assert report["details"]["next_earnings"]["source"] == "issuer"
    assert result["metadata"]["partial"] is False

    data["observed_at"] = report["fetched_at"] = (NOW - timedelta(days=1)).isoformat()
    report.update(event_date="2026-07-03", confirmation="estimated")
    (version,) = data["earnings_versions"]
    assert version["confirmation"] == "confirmed" and version["changes"] == ["first_observed"]
    version.update(
        known_at=data["observed_at"],
        fetched_at=data["observed_at"],
        report_date="2026-07-03",
        confirmation="estimated",
    )
    report["details"]["next_earnings"].update(
        report_date="2026-07-03", date_is_estimate=True, fetched_at=report["fetched_at"]
    )
    report["details"]["timing_evidence"].update(
        report_date="2026-07-03", fetched_at=report["fetched_at"]
    )
    report["details"]["eps_estimate"] = 2.5
    prior = tmp_path / "prior.json"
    prior.write_text(json.dumps(result))
    current = invoke(feeds, [*args, "--previous", str(prior)])["data"]
    before, after = current["earnings_versions"]
    assert before["report_date"] == "2026-07-03"
    assert after["changes"] == ["report_date", "confirmation"]
    assert after["report_date"] == str(TOMORROW) and after["confirmation"] == "confirmed"
    assert datetime.fromisoformat(after["known_at"]) == NOW
    assert "eps_estimate" not in after
    revised = next(e for e in current["upcoming"] if e["kind"] == "earnings")
    assert {c["field"]: c["before"] for c in revised["revisions"]} == {
        "event_date": "2026-07-03",
        "confirmation": "estimated",
        "eps_estimate": 2.5,
    }


@freeze_time(NOW)
def test_calendar_partial_and_conflicting_evidence(feeds: Mock) -> None:
    feeds.get_ipo_calendar.side_effect = NotSupportedError("test", "ipo_calendar")
    feeds.get_quotes.return_value = [NotSupportedError("test", "quote")]
    feeds.get_next_earnings.return_value = feeds.get_next_earnings.return_value.model_copy(
        update={"report_date": TOMORROW + timedelta(days=1)}
    )
    result = feeds.get_catalyst_calendar(["ABC"])
    assert result.start == DAY and result.metadata()["partial"]
    assert result.coverage["ipo"]["error"] == "NOT_SUPPORTED"
    assert result.coverage["dividend_dates.ABC"]["status"] == "unavailable"
    assert result.coverage["next_earnings.ABC"]["status"] == "conflict"
    assert len([e for e in result.upcoming if e.kind == "earnings"]) == 2
    assert result.earnings_versions[0].confirmation == "conflict"
    assert result.earnings_versions[0].report_date is None
    assert not result.past
    feeds.get_next_earnings.return_value = feeds.get_next_earnings.return_value.model_copy(
        update={"report_date": TOMORROW + timedelta(days=30)}
    )
    # An earlier calendar event conflicts even if the next-date feed is outside the window.
    assert feeds.get_catalyst_calendar(["ABC"]).earnings_versions[0].confirmation == "conflict"
    feeds.get_earnings_calendar.return_value = []
    future = feeds.get_catalyst_calendar(["ABC"])
    assert future.earnings_versions[0].report_date == TOMORROW + timedelta(days=30)
    assert all(e.kind != "earnings" for e in future.upcoming)
    invalid: dict[str, Any]
    for invalid in (
        dict(country="USA"),
        dict(start=DAY, end=YESTERDAY),
        dict(previous={}),
        dict(start=DAY, end=DAY + timedelta(days=31)),
    ):
        with pytest.raises(InvalidArgumentError):
            feeds.get_catalyst_calendar(["ABC"], **invalid)
