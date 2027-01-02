"""Verify independent routing and field-level evidence."""

from datetime import date
from pathlib import Path
from unittest.mock import Mock

import pytest

from onefinance.core.errors import InsufficientDataError, InvalidArgumentError
from onefinance.core.statement_check import check_period
from onefinance.core.units import Statement
from tests.unit.test_comps import row_fixture
from tests.unit.test_research import research_client


def test_tolerance_and_evidence(tmp_path: Path) -> None:
    fy = row_fixture().income[0]
    ref = fy.citations["revenue"].model_copy(
        update={"raw_value": 600, "source_field": "Total Revenue"}
    )
    other = fy.model_copy(
        update={
            "source": "yfinance",
            "revenue": 600.0,
            "citations": {**fy.citations, "revenue": ref},
        }
    )
    with research_client(tmp_path) as client:
        client.get_financials = Mock(side_effect=[[fy], [other]])  # type: ignore[method-assign]
        check = client.get_statement_check(
            "abc", primary="fmp", secondary="yfinance", no_cache=True
        )
        assert [c.kwargs["provider"] for c in client.get_financials.call_args_list] == [
            "fmp",
            "yfinance",
        ]
        assert all(c.kwargs["no_cache"] for c in client.get_financials.call_args_list)
        result = check.periods[0]
        assert result.differences == {"revenue": -100}
        assert result.observations["yfinance"].citations["revenue"].source_field == "Total Revenue"
        assert result.observations["fmp"].citations["revenue"].raw_value == 500
        assert check.metadata()["disagreements"] == 1
        assert "revenue" in check_period(fy.fiscal_date, result.observations, 20).matched
        with pytest.raises(InvalidArgumentError):
            client.get_statement_check("abc", primary="fmp", secondary="fmp")
        with pytest.raises(InvalidArgumentError):
            client.get_statement_check("abc", secondary="fmp", tolerance_pct=float("nan"))


def test_period_and_currency_safety(tmp_path: Path) -> None:
    fy = row_fixture().income[0]
    other = fy.model_copy(update={"source": "edgar", "fiscal_date": date(2025, 12, 31)})
    with research_client(tmp_path) as client:
        client.get_financials = Mock(side_effect=[[other], [fy]])  # type: ignore[method-assign]
        result = client.get_statement_check("ABC", secondary="fmp")
        assert [p.fiscal_date for p in result.periods] == [other.fiscal_date, fy.fiscal_date]
        assert all(p.period_exclusion == "unmatched_fiscal_date" for p in result.periods)
        assert result.metadata()["compared"] == 0
    for update in ({"currency_confirmed": False}, {"period_kind": "ytd"}, {"currency": "EUR"}):
        r = check_period(fy.fiscal_date, {"a": fy, "b": fy.model_copy(update=update)}, 0)
        assert not r.matched and not r.differences
        assert r.period_exclusion or "revenue" in r.exclusions


def test_reject_wrong_source_and_keep_partial(tmp_path: Path) -> None:
    fy = row_fixture().income[0]
    with research_client(tmp_path) as client:
        client.get_financials = Mock(return_value=[fy])  # type: ignore[method-assign]
        check = client.get_statement_check("ABC", secondary="fmp")
        assert check.errors == {"edgar": "SOURCE_OR_SYMBOL_MISMATCH"}
        assert check.sources == ["fmp"] and check.metadata()["compared"] == 0
        client.get_financials.side_effect = InsufficientDataError("no data")
        with pytest.raises(InsufficientDataError):
            client.get_statement_check("ABC", secondary="fmp")


def test_quarterly_flows_use_discrete_edgar(tmp_path: Path) -> None:
    fy = row_fixture().income[0]
    with research_client(tmp_path) as client:
        client.get_financials = Mock(return_value=[fy])  # type: ignore[method-assign]
        client.get_statement_check("ABC", period="quarterly", secondary="fmp")
        assert [call.args[2] for call in client.get_financials.call_args_list] == [
            "discrete",
            "quarterly",
        ]


def test_dividend_scope_and_sign() -> None:
    from onefinance.core.models import CashFlow, StatementCitation

    cash = row_fixture().cashflow
    assert cash
    end = cash.fiscal_date

    def dividend(source: str, field: str, value: float) -> CashFlow:
        ref = StatementCitation(unit="USD", source_field=field, raw_value=value, end=end)
        return cash.model_copy(
            update={"source": source, "dividends_paid": value, "citations": {"dividends_paid": ref}}
        )

    rows: dict[str, Statement] = {
        "fmp": dividend("fmp", "netDividendsPaid", -50.0),
        "edgar": dividend("edgar", "PaymentsOfDividends", 50.0),
    }
    period = check_period(end, rows, 0)
    assert period.matched == ["dividends_paid"]
    assert period.outlays["dividends_paid"] == {"fmp": 50, "edgar": 50}
    rows["edgar"] = dividend("edgar", "PaymentsOfDividendsCommonStock", 50.0)
    assert check_period(end, rows, 0).exclusions["dividends_paid"] == "different_dividend_scope"


def test_equity_scope_preserves_consolidated_comparison() -> None:
    from tests.unit.test_valuation import SHEET

    ref = SHEET.citations["minority_interest"]
    gross = ref.model_copy(
        update={
            "source_field": (
                "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"
            ),
            "raw_value": 105.0,
        }
    )
    parent = ref.model_copy(update={"source_field": "Stockholders Equity", "raw_value": 100.0})
    filed = SHEET.model_copy(
        update={
            "source": "edgar",
            "total_equity": 105.0,
            "consolidated_equity": 105.0,
            "citations": {"total_equity": gross, "consolidated_equity": gross},
        }
    )
    yahoo = filed.model_copy(
        update={
            "source": "yfinance",
            "total_equity": 100.0,
            "citations": {
                "total_equity": parent,
                "consolidated_equity": gross.model_copy(
                    update={"source_field": "Total Equity Gross Minority Interest"}
                ),
            },
        }
    )
    result = check_period(filed.fiscal_date, {"edgar": filed, "yfinance": yahoo}, 0)
    assert result.matched == ["consolidated_equity"] and not result.differences
    assert result.exclusions == {"total_equity": "different_equity_scope"}


def test_possible_operating_lease_scope_difference() -> None:
    from onefinance.providers.fmp import FMPProvider
    from tests.unit.test_valuation import NOW

    provider = FMPProvider(api_key="test")
    item = dict(date="2025-12-31", reportedCurrency="USD", period="FY")
    left = provider._normalise_balance(dict(item, propertyPlantEquipmentNet=200), "ABC", NOW)
    right = provider._normalise_balance(dict(item, propertyPlantEquipmentNet=220), "ABC", NOW)
    left = left.model_copy(update={"operating_lease_rou_asset": 20.0})
    result = check_period(left.fiscal_date, {"a": left, "b": right}, 0)
    assert result.exclusions["net_ppe"] == "possible_operating_lease_inclusion"
    assert "net_ppe" not in result.differences


@pytest.mark.parametrize("case", ["verified", "disagreement", "different_filing", "ambiguous"])
def test_independent_calendar_evidence(tmp_path: Path, case: str) -> None:
    from onefinance.core.models import StatementCitation
    from tests.unit.test_valuation import SHEET

    issuer, calendar = date(2026, 10, 2), date(2026, 9, 30)
    fy = row_fixture().income[0]

    def row(source: str, statement: str, end: date) -> Statement:
        filed = source == "edgar"
        if statement == "income":
            values = {"revenue": 500 if filed else 501}
        else:
            values = {"total_assets": 1000, "cash_and_equivalents": 50}
            if case == "disagreement" and not filed:
                values["total_assets"] += 1
        accession = "other" if case == "different_filing" and statement == "balance" else "one"
        refs = {
            key: StatementCitation(
                source_field=key,
                unit="USD",
                raw_value=v,
                end=end,
                accession=accession if filed else None,
            )
            for key, v in values.items()
        }
        base = fy if statement == "income" else SHEET
        return base.model_copy(
            update={
                "source": source,
                "fiscal_date": end,
                "period_basis": "issuer" if filed else "calendar",
                "period_kind": "quarterly" if statement == "income" else "instant",
                "citations": refs,
                **{k: float(v) for k, v in values.items()},
            }
        )

    def fetch(
        s: str, statement: str, period: str, *, provider: str, no_cache: bool
    ) -> list[Statement]:
        rows = [row(provider, statement, issuer if provider == "edgar" else calendar)]
        if case == "ambiguous" and provider == "edgar" and statement == "income":
            rows.append(row(provider, statement, date(2026, 9, 29)))
        return rows

    with research_client(tmp_path) as client:
        client.get_financials = Mock(side_effect=fetch)  # type: ignore[method-assign]
        out = client.get_statement_check(
            "ABC",
            primary="yfinance",
            secondary="edgar",
            period="quarterly",
            limit=1,
            tolerance_pct=0,
        )
        if case == "verified":
            (p,) = out.periods
            assert p.fiscal_date == issuer and p.calendar_link
            assert p.calendar_link.calendar_end == calendar
            assert p.calendar_link.citations["edgar"]["total_assets"].raw_value == 1000
            assert p.observations["yfinance"].citations["revenue"].end == calendar
            assert p.differences == {"revenue": 1}
        else:
            assert len(out.periods) == 2 and all(
                p.period_exclusion == "unmatched_fiscal_date" for p in out.periods
            )
