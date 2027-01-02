"""Current research inputs share the definitions used for comparable companies."""

from datetime import UTC, date, datetime
from pathlib import Path
from unittest.mock import Mock

import pytest

from onefinance._clock import use_clock
from onefinance.core.comps import compare_row
from onefinance.core.errors import InsufficientDataError, InvalidArgumentError
from onefinance.core.models import (
    AnalystData,
    CorporateAction,
    EarningsRecord,
    PriceBar,
)
from onefinance.core.snapshot import build_snapshot
from onefinance.indicators.core import TechnicalIndicators
from tests.unit.test_cli_cache_metadata import invoke
from tests.unit.test_clock import FixedClock
from tests.unit.test_comps import row_fixture
from tests.unit.test_research import research_client
from tests.unit.test_snapshot import _client
from tests.unit.test_valuation import NOW, SHEET


@pytest.mark.parametrize(
    ("change", "net"),
    [
        ({}, 160),
        ({"cash_and_equivalents": None, "net_debt": 44}, None),
        ({"total_debt": None, "net_debt": 44}, None),
        ({"total_debt": 0}, -40),
        ({"currency": "JPY"}, None),  # citations still USD
        (
            {
                "currency": "JPY",
                "citations": {
                    k: v.model_copy(update={"unit": "JPY"}) for k, v in SHEET.citations.items()
                },
            },
            160,
        ),
    ],
)
def test_snapshot_and_peer_metrics_share_valuation_inputs(
    tmp_path: Path, change: dict[str, object], net: float | None
) -> None:
    row = row_fixture()
    sheet = SHEET.model_copy(update={"shares_outstanding_end": 24, **change})
    with research_client(tmp_path) as c:
        assert isinstance(c.get_financials, Mock)
        c.get_financials.side_effect = lambda s, kind, *a, **kw: {
            "income": row.income,
            "cashflow": [row.cashflow],
            "balance": [sheet],
        }[kind]
        quote = row.quote
        if not change:
            assert quote is not None
            quote = quote.model_copy(
                update={
                    "market_cap_source": "filler",
                    "market_cap_timestamp": NOW.replace(hour=14),
                    "market_cap_fetched_at": NOW.replace(hour=15),
                }
            )
        c.get_quote = Mock(return_value=quote)  # type: ignore[method-assign]
        c.get_info = Mock(return_value=row.profile)  # type: ignore[method-assign]
        c.get_ratios = Mock(return_value=[row.ratios])  # type: ignore[method-assign]
        c.get_indicators = Mock(side_effect=InsufficientDataError("no closes"))  # type: ignore[method-assign]
        c.get_analyst_data = Mock(side_effect=InsufficientDataError("no targets"))  # type: ignore[method-assign]
        c.get_short_interest = Mock(side_effect=InsufficientDataError("missing"))  # type: ignore[method-assign]
        c.get_next_earnings = Mock(side_effect=InsufficientDataError("missing"))  # type: ignore[method-assign]
        response = invoke(
            c, ["snapshot", "ABC", "--sections", "financials,valuation", "--no-options"]
        )
        sections = response["data"]["research"]
        assert set(sections) == {"financials", "valuation"}
        assert "citations" not in sections["financials"]["income"][0]
        v = sections["valuation"]
        assert v["net_debt"] == net
        assert v["shares_date"] == "2025-12-15"
        if not change:
            assert v["ev"]["equity_source"] == "filler" and "filler" in v["sources"]
            assert v["ev"]["equity_timestamp"] == "2026-01-02T14:00:00Z"
            assert v["fetched_at"] == v["ev"]["equity_fetched_at"] == "2026-01-02T15:00:00Z"
            assert v["metrics"] == compare_row(row).model_dump(mode="json")["metrics"]
        else:
            assert v["ev"]["equity_timestamp"] == "2026-01-02T18:00:00Z"
        if "currency" in change:
            assert v["reporting_currency"] == "JPY" and v["listing_currency"] == "USD"
            assert v["ev"]["enterprise_value"] is None and "ev_to_sales" in v["exclusions"]


@pytest.mark.parametrize(
    ("unit", "basis", "reference", "issue"),
    [
        ("USD", True, 100, None),
        ("CAD", True, 100, "unconfirmed_or_mismatched_unit"),
        ("USD", None, 100, "unverified_split_basis"),
        ("USD", True, 50, "reference_price_mismatch"),
    ],
)
def test_target_comparison_needs_a_matching_settled_close(
    unit: str, basis: bool | None, reference: float, issue: str | None
) -> None:
    c = _client()
    c.providers = Mock()
    c.providers.candidates.return_value = []
    stamp = datetime(2026, 1, 2, 21, tzinfo=UTC)
    a = AnalystData(
        symbol="AAPL",
        target_low=110,
        target_mean=120,
        reference_unit=unit,
        reference_at=stamp,
        reference_price=reference,
        source="test",
        fetched_at=stamp,
    )
    bar = PriceBar(
        symbol="AAPL",
        date=stamp.date(),
        open=90,
        high=100,
        low=80,
        close=100,
        adj_close=95,
        split_adjusted=basis,
        volume=1,
        quote_unit="USD",
        source="test",
        fetched_at=stamp,
    )
    c.get_indicators.side_effect = None
    c.get_indicators.return_value = TechnicalIndicators(
        as_of=bar.date,
        reference_bar=bar,
        ma50=80,
        price_metadata={"split_adjusted": basis, "missing_sessions": []},
    )
    c.get_analyst_data.side_effect = None
    c.get_analyst_data.return_value = a
    c.get_forward_estimates.side_effect = InsufficientDataError("missing")
    with use_clock(FixedClock(instant=stamp)):
        snapshot = build_snapshot(c, "AAPL", sections="consensus", include_options=False)
    result = snapshot.wire()["research"]["consensus"]
    assert result["errors"]["estimates"] == "INSUFFICIENT_DATA"
    assert result["analyst"]["target_mean"] == 120
    assert result["errors"].get("comparison") == issue
    if issue:
        assert result["target_vs_close_pct"] == result["target_vs_ma50_pct"] == {}
    else:
        assert result["target_vs_close_pct"]["mean"] == pytest.approx(20)
        assert result["target_vs_ma50_pct"]["mean"] == pytest.approx(50)


@pytest.mark.asyncio
async def test_live_sections_are_independent_and_not_historical() -> None:
    from onefinance.mcp_server import build_server

    c = _client()
    assert "research" not in build_snapshot(c, "AAPL").wire()
    c.get_next_earnings.side_effect = InsufficientDataError("unannounced")
    d = CorporateAction(
        symbol="AAPL",
        date=date(2025, 12, 2),
        source="test",
        fetched_at=NOW,
        action_type="dividend",
        amount=0.25,
    )
    c.get_corporate_actions.return_value = [d.model_copy(update={"date": date(2026, 1, 5)}), d]
    c.get_earnings.return_value = [
        EarningsRecord(
            symbol="AAPL",
            period="Q3",
            source="test",
            fetched_at=NOW,
            eps_actual=2,
            eps_estimate=1.5,
            report_date=date(2025, 12, 3),
        )
    ]
    c.get_snapshot.side_effect = lambda symbol, **kw: build_snapshot(c, symbol, **kw)
    with use_clock(FixedClock(instant=NOW.replace(hour=22))):
        result = await build_server(c).call_tool(
            "get_ticker_snapshot",
            {"symbol": "AAPL", "sections": "earnings,catalysts", "include_options": False},
        )
    assert hasattr(result, "structured_content") and result.structured_content
    response = result.structured_content
    e = response["data"]["research"]
    assert e["catalysts"]["last_dividend"]["date"] == "2025-12-02"
    assert e["catalysts"]["upcoming_actions"][0]["date"] == "2026-01-05"
    assert e["catalysts"]["errors"] == {"next_earnings": "INSUFFICIENT_DATA"}
    assert e["earnings"]["reports"][0]["eps_surprise"] == 0.5
    assert (
        e["earnings"]["age_seconds"] == 14400 and response["metadata"]["data_quality"] == "partial"
    )
    with pytest.raises(InvalidArgumentError):
        build_snapshot(c, "AAPL", sections="all", as_of="2025-12-30")
    with pytest.raises(InvalidArgumentError):
        build_snapshot(c, "AAPL", sections="valuation,unknown")
