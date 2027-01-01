"""Dated evidence must never silently fall through to a live snapshot."""

import json
from datetime import UTC, date, datetime
from pathlib import Path
from unittest.mock import Mock

import pytest

from onefinance.core.client import OneFinanceClient
from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import IncomeStatement, PriceBar, StatementCitation
from tests.unit.test_cli_cache_metadata import invoke
from tests.unit.test_identity import identity_client

NOW = datetime(2025, 12, 31, 12, tzinfo=UTC)
DAY = "2025-12-30"
CLOSE = f"ABC.close.{DAY}"
Q3 = "ABC.revenue.quarterly.2025-09-30"
Q2 = "ABC.revenue.quarterly.2025-06-30"
FY = "ABC.revenue.annual.2024-12-31"


def _bar(day: str, close: float) -> PriceBar:
    return PriceBar(
        symbol="ABC",
        date=date.fromisoformat(day),
        open=150,
        low=145,
        high=160,
        close=close,
        adj_close=120,
        volume=10,
        source="test",
        fetched_at=NOW,
        split_adjusted=True,
    )


def _flow(
    start: str,
    end: str,
    amount: float,
    *,
    cik: str = "123",
    accepted: datetime | None = datetime(2025, 11, 1, tzinfo=UTC),
) -> IncomeStatement:
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    return IncomeStatement(
        symbol="ABC",
        period=end,
        fiscal_start=first,
        fiscal_date=last,
        period_kind="quarterly" if (last - first).days < 110 else "annual",
        currency="USD",
        currency_confirmed=True,
        source="edgar",
        fetched_at=NOW,
        revenue=amount,
        cost_of_revenue=None,
        gross_profit=None,
        operating_income=None,
        net_income=None,
        eps_basic=None,
        eps_diluted=None,
        citations={
            "revenue": StatementCitation(
                start=first,
                end=last,
                unit="USD",
                accepted_at=accepted,
                url=f"https://www.sec.gov/Archives/edgar/data/{cik}/1/example.htm",
            )
        },
    )


def _client(tmp_path: Path, *quarters: IncomeStatement) -> OneFinanceClient:
    client = identity_client(tmp_path)
    client.get_price_history = Mock(return_value=[_bar("2025-12-29", 150.34), _bar(DAY, 153.37)])  # type: ignore[method-assign]

    def statements(
        symbol: str, statement: str, period: str, **kwargs: object
    ) -> list[IncomeStatement]:
        assert kwargs["as_of"] == date.fromisoformat(DAY) and kwargs["provider"] == "edgar"
        if statement != "income":
            return []
        if period == "annual":
            return [_flow("2024-01-01", "2024-12-31", 400)]
        return list(quarters)

    client.get_financials = Mock(side_effect=statements)  # type: ignore[method-assign]
    return client


def test_reference_close_and_identity(tmp_path: Path) -> None:
    with _client(tmp_path) as c:
        base = {"symbol": "ABC", "evidence_id": CLOSE, "value": 153.37}
        inputs: list[dict[str, object]] = [
            {},
            {"value": 150.34},
            {"value": 157.05},
            {"cik": "234"},
            {"currency": "CAD"},
            {"exchange": "XNAS"},
            {"symbol": "XYZ"},
            {"issuer": "Another ABC"},
            {"available_at": "2025-12-30T21:00:01Z"},
            {"effective_date": "2025-12-29"},
            {"available_at": "2025-12-30T20:59:59Z"},
        ]
        result = c.get_snapshot("abc", as_of=DAY, claims=[base | x for x in inputs], no_cache=True)
        assert set(result.wire()) == {"symbol", "errors", "evidence"}
        e = result.evidence
        assert e and e.observations[0].split_adjusted
        assert [check.matched for check in e.checks] == [True, False, False] + [None] * 8
        assert [check.reason for check in e.checks] == [
            None,
            "value_mismatch",
            "value_mismatch",
            "conflicting_cik",
            "currency_mismatch",
            "listing_mismatch",
            "symbol_mismatch",
            "issuer_name_unverified",
            "future_input",
            "date_mismatch",
            "not_yet_available",
        ]
        assert (
            isinstance(c.get_price_history, Mock)
            and c.get_price_history.call_args.kwargs["no_cache"]
        )
        assert isinstance(c.get_info, Mock)
        c.get_info.return_value = c.get_info.return_value.model_copy(update={"cik": "0000000234"})
        unknown = c.get_snapshot("ABC", as_of=DAY, claims=[base]).evidence
        assert unknown and "conflicting_cik" in unknown.issues
        assert unknown.checks[0].reason == "unresolved_identity"


@pytest.mark.parametrize(
    ("start", "end", "amount", "reason"),
    [
        ("2025-04-01", "2025-06-30", 100, None),
        ("2025-01-01", "2025-03-31", 100, "nonconsecutive_periods"),
        ("2025-04-01", "2025-06-30", -20, "nonpositive_base"),
        ("2025-06-01", "2025-06-30", 100, "irregular_period"),
    ],
)
def test_only_adjacent_comparable_flows(
    tmp_path: Path, start: str, end: str, amount: float, reason: str | None
) -> None:
    with _client(tmp_path, _flow(start, end, amount), _flow("2025-07-01", "2025-09-30", 125)) as c:
        claims = [
            dict(symbol="ABC", evidence_id=Q3, prior_id=p, value=25)
            for p in [Q2[:-10] + end, FY, "missing"]
        ]
        result = c.get_snapshot("ABC", as_of=DAY, claims=claims).evidence
        assert result
        valid, mixed, absent = result.checks
        assert valid.reason == reason and valid.expected == (25 if reason is None else None)
        assert mixed.reason == "incompatible_basis" and mixed.matched is None
        assert absent.reason == "missing_comparison"


def test_future_and_foreign_filings_stale_and_future_bars(tmp_path: Path) -> None:
    with _client(
        tmp_path,
        _flow("2025-04-01", "2025-06-30", 100, cik="444"),
        _flow("2025-07-01", "2025-09-30", 125, accepted=NOW),
    ) as c:
        assert isinstance(c.get_price_history, Mock)
        c.get_price_history.return_value = [_bar("2025-12-29", 150.34), _bar("2025-12-31", 159)]
        result = c.get_snapshot(
            "ABC",
            as_of=DAY,
            claims=[dict(symbol="ABC", evidence_id="ABC.close.2025-12-29", value=150.34)],
        ).evidence
        assert result and {"unexpected_bar", Q3 + ":future_input", Q2 + ":conflicting_cik"} <= set(
            result.issues
        )
        assert all(o.evidence_id not in (Q3, Q2) for o in result.observations)
        assert result.checks[0].reason == "stale_close"


@pytest.mark.asyncio
async def test_claims_cli_and_mcp(tmp_path: Path) -> None:
    from onefinance.mcp_server import build_server

    with _client(tmp_path, _flow("2025-07-01", "2025-09-30", 125, accepted=None)) as c:
        claims = [dict(symbol="ABC", evidence_id=Q3, value=125)]
        path = tmp_path / "claims.json"
        path.write_text(json.dumps(claims))
        cli = invoke(c, ["snapshot", "ABC", "--as-of", DAY, "--claims", str(path)])
        assert cli["data"]["evidence"]["checks"][0]["reason"] == "unknown_acceptance"
        result = await build_server(c).call_tool(
            "get_ticker_snapshot", dict(symbol="ABC", as_of=DAY, claims=claims)
        )
        assert hasattr(result, "structured_content") and result.structured_content
        assert result.structured_content["data"] == cli["data"]
        assert (
            result.structured_content["metadata"]["data_quality"]
            == cli["metadata"]["data_quality"]
            == "partial"
        )
        with pytest.raises(InvalidArgumentError):
            c.get_snapshot("ABC", claims=claims)
        with pytest.raises(InvalidArgumentError):
            c.get_snapshot("ABC", as_of=DAY, claims=[{"symbol": "ABC"}])
