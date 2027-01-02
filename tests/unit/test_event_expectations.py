"""Event expectations: implied odds, vig, cutoff exclusion, matching."""

from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from onefinance.core.catalysts import Catalyst, CatalystCalendar
from onefinance.core.errors import InvalidArgumentError
from onefinance.core.event_expectations import build_event_expectations

AS_OF = "2027-01-10T12:00:00Z"


def contract(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "contract_id": "c1",
        "event_name": "Construction Spending MM",
        "event_date": "2027-01-04",
        "outcome": "above 0.5%",
        "resolution_terms": "Resolves YES if Census construction spending m/m > 0.5%.",
        "observation_time": "2027-01-03T15:00:00Z",
        "bid": 0.58,
        "ask": 0.62,
        "last": 0.60,
        "volume": 1200,
        "open_interest": 5000,
        "source": "caller_licensed_feed",
        "license": "caller_authorized",
    }
    row.update(overrides)
    return row


def calendar() -> dict[str, Any]:
    event = Catalyst(
        kind="macro",
        symbol=None,
        event_date=date(2027, 1, 4),
        event_time="10:00",
        timezone="America/New_York",
        details={"event": "Construction Spending MM", "country": "US"},
        source="yfinance",
        fetched_at=datetime(2027, 1, 2, tzinfo=UTC),
    )
    cal = CatalystCalendar(
        symbols=["AAPL"],
        start=date(2027, 1, 2),
        end=date(2027, 1, 9),
        country="US",
        observed_at=datetime(2027, 1, 2, tzinfo=UTC),
        compared_at=None,
        past=[],
        today=[],
        upcoming=[event],
        withdrawn=[],
        coverage={},
        fetched_at=None,
    )
    return cal.model_dump(mode="json")


class TestEventExpectations:
    def test_implied_odds_hand_checked_and_matched(self) -> None:
        result = build_event_expectations(
            None, {"contracts": [contract()], "as_of": AS_OF, "calendar": calendar()}
        )
        assert result.status == "ok"
        assert len(result.enriched_events) == 1
        row = result.enriched_events[0].contracts[0]
        assert row.mid == pytest.approx(0.60)
        assert row.implied_probability_pct == pytest.approx(60.0)
        assert row.implied_basis == "mid"
        assert row.decimal_odds == pytest.approx(1 / 0.6)
        assert row.american_odds == pytest.approx(-150.0)
        assert row.spread_pp == pytest.approx(4.0)
        assert row.resolution_terms.startswith("Resolves YES")
        assert row.stale is True  # observed 2027-01-03, cutoff 2027-01-10

    def test_vig_and_normalized_probabilities(self) -> None:
        rows = [
            contract(contract_id="yes", bid=0.58, ask=0.62, group_id="g1", outcome="yes"),
            contract(contract_id="no", bid=0.40, ask=0.44, group_id="g1", outcome="no"),
        ]
        result = build_event_expectations(
            None, {"contracts": rows, "as_of": AS_OF, "calendar": calendar()}
        )
        group = result.groups[0]
        # Mids 60 + 42 = 102 -> overround 2pp.
        assert group.sum_implied_probability_pct == pytest.approx(102.0)
        assert group.overround_pct == pytest.approx(2.0)
        yes = result.enriched_events[0].contracts[0]
        assert yes.vig_normalized_probability_pct == pytest.approx(100 * 60 / 102)

    def test_quote_after_cutoff_excluded_and_counted(self) -> None:
        rows = [
            contract(),
            contract(contract_id="future", observation_time="2027-01-11T00:00:00Z"),
        ]
        result = build_event_expectations(
            None, {"contracts": rows, "as_of": AS_OF, "calendar": calendar()}
        )
        assert result.contracts_supplied == 2
        assert result.contracts_included == 1
        assert [e.contract_id for e in result.excluded_after_cutoff] == ["future"]

    def test_unmatched_and_missing_liquidity_null(self) -> None:
        row = contract(
            event_name="Fed rate decision January",
            event_date="2027-01-28",
            volume=None,
            open_interest=None,
        )
        result = build_event_expectations(
            None, {"contracts": [row], "as_of": AS_OF, "calendar": calendar()}
        )
        assert len(result.unmatched) == 1
        unmatched = result.unmatched[0]
        assert unmatched.contract.volume is None
        assert unmatched.contract.liquidity_known is False
        assert "liquidity_for_some_contracts" in result.missing
        assert result.status == "partial"

    def test_cents_basis_and_last_only(self) -> None:
        row = contract(bid=None, ask=None, last=25, quote_basis="cents_0_100")
        result = build_event_expectations(None, {"contracts": [row], "as_of": AS_OF})
        row_out = result.unmatched[0].contract
        assert row_out.implied_probability_pct == pytest.approx(25.0)
        assert row_out.implied_basis == "last"
        assert row_out.american_odds == pytest.approx(300.0)
        assert result.unmatched[0].reason == "no_catalyst_calendar"

    def test_source_and_license_required(self) -> None:
        with pytest.raises(InvalidArgumentError):
            build_event_expectations(None, {"contracts": [contract(source="")], "as_of": AS_OF})
        row = contract()
        del row["license"]
        with pytest.raises(InvalidArgumentError):
            build_event_expectations(None, {"contracts": [row], "as_of": AS_OF})

    def test_bid_above_ask_rejected(self) -> None:
        with pytest.raises(InvalidArgumentError):
            build_event_expectations(
                None, {"contracts": [contract(bid=0.7, ask=0.6)], "as_of": AS_OF}
            )

    def test_fetched_calendar_via_client(self) -> None:
        cal = CatalystCalendar.model_validate(calendar())
        client = SimpleNamespace(
            get_catalyst_calendar=lambda symbols, start, end, country=None, no_cache=False: cal
        )
        result = build_event_expectations(
            client,  # type: ignore[arg-type]
            {"contracts": [contract()], "as_of": AS_OF, "symbols": ["AAPL"], "country": "US"},
        )
        assert result.calendar_basis == "fetched_r066_catalyst_calendar"
        assert len(result.enriched_events) == 1
