"""Unit tests for SecEdgarProvider with mocked SEC JSON responses."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pytest

from onefinance.core.client import OneFinanceClient
from onefinance.core.errors import (
    InsufficientDataError,
    InvalidArgumentError,
    NotSupportedError,
    ProviderError,
    RateLimitError,
)
from onefinance.core.models import (
    BalanceSheet,
    CashFlow,
    IncomeStatement,
    SecFiling,
    SecFilingDocument,
)
from onefinance.core.quality import statement_quality
from onefinance.providers._utils import utc_now
from onefinance.providers.edgar import SecEdgarProvider, reuse_statement_documents
from tests.unit.test_cli_cache_metadata import invoke

_TICKERS = {"0": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."}}


def _usd(facts: list[dict[str, Any]]) -> dict[str, Any]:
    return {"units": {"USD": facts}}


def _eps(facts: list[dict[str, Any]]) -> dict[str, Any]:
    return {"units": {"USD/shares": facts}}


def _shares(facts: list[dict[str, Any]]) -> dict[str, Any]:
    return {"units": {"shares": facts}}


# companyfacts fixture: annual (10-K) + quarterly (10-Q), with a year-to-date
# Q3 fact that MUST be filtered out in favour of the discrete ~90-day one.
_FACTS = {
    "facts": {
        "us-gaap": {
            "Revenues": _usd(
                [
                    # annual
                    {
                        "start": "2023-10-01",
                        "end": "2024-09-28",
                        "val": 391e9,
                        "accn": "0000320193-24-000123",
                        "form": "10-K",
                        "fp": "FY",
                        "fy": 2024,
                        "filed": "2024-11-01",
                    },
                    {
                        "start": "2022-10-02",
                        "end": "2023-09-30",
                        "val": 383e9,
                        "form": "10-K",
                        "fp": "FY",
                        "fy": 2023,
                        "filed": "2023-11-03",
                    },
                    # quarterly discrete (~90d) — should be kept
                    {
                        "start": "2024-03-31",
                        "end": "2024-06-29",
                        "val": 85e9,
                        "form": "10-Q",
                        "fp": "Q3",
                        "fy": 2024,
                        "filed": "2024-08-02",
                    },
                    # quarterly YTD (~270d), same end as discrete — should be dropped
                    {
                        "start": "2023-10-01",
                        "end": "2024-06-29",
                        "val": 296e9,
                        "form": "10-Q",
                        "fp": "Q3",
                        "fy": 2024,
                        "filed": "2024-08-02",
                    },
                ]
            ),
            "DividendsPreferredStock": _usd(
                [
                    {
                        "start": "2023-10-01",
                        "end": "2024-09-28",
                        "val": 100,
                        "form": "10-K",
                        "fp": "FY",
                        "fy": 2024,
                        "filed": "2024-11-01",
                    }
                ]
            ),
            "NetIncomeLoss": _usd(
                [
                    {
                        "start": "2023-10-01",
                        "end": "2024-09-28",
                        "val": 93e9,
                        "form": "10-K",
                        "fp": "FY",
                        "fy": 2024,
                        "filed": "2024-11-01",
                    },
                    {
                        "start": "2024-03-31",
                        "end": "2024-06-29",
                        "val": 21e9,
                        "form": "10-Q",
                        "fp": "Q3",
                        "fy": 2024,
                        "filed": "2024-08-02",
                    },
                    # net income for a period with NO revenue anchor → must not emit a statement
                    {
                        "start": "2022-01-01",
                        "end": "2022-12-31",
                        "val": 99e9,
                        "form": "10-K",
                        "fp": "FY",
                        "fy": 2022,
                        "filed": "2023-01-01",
                    },
                ]
            ),
            "WeightedAverageNumberOfSharesOutstandingBasic": _shares(
                [
                    {
                        "start": "2023-10-01",
                        "end": "2024-09-28",
                        "val": 15_000_000_000,
                        "form": "10-K",
                        "fp": "FY",
                        "fy": 2024,
                        "filed": "2024-11-01",
                    },
                ]
            ),
            "WeightedAverageNumberOfDilutedSharesOutstanding": _shares(
                [
                    {
                        "start": "2023-10-01",
                        "end": "2024-09-28",
                        "val": 15_100_000_000,
                        "form": "10-K",
                        "fp": "FY",
                        "fy": 2024,
                        "filed": "2024-11-01",
                    },
                ]
            ),
            "EarningsPerShareDiluted": _eps(
                [
                    {
                        "start": "2023-10-01",
                        "end": "2024-09-28",
                        "val": 6.08,
                        "form": "10-K",
                        "fp": "FY",
                        "fy": 2024,
                        "filed": "2024-11-01",
                    },
                ]
            ),
            "Assets": _usd(
                [
                    {
                        "end": "2024-09-28",
                        "val": 365e9,
                        "form": "10-K",
                        "fp": "FY",
                        "fy": 2024,
                        "filed": "2024-11-01",
                    },
                ]
            ),
            "Liabilities": _usd(
                [
                    {
                        "end": "2024-09-28",
                        "val": 308e9,
                        "form": "10-K",
                        "fp": "FY",
                        "fy": 2024,
                        "filed": "2024-11-01",
                    },
                ]
            ),
            "NetCashProvidedByUsedInOperatingActivities": _usd(
                [
                    {
                        "start": "2023-10-01",
                        "end": "2024-09-28",
                        "val": 118e9,
                        "form": "10-K",
                        "fp": "FY",
                        "fy": 2024,
                        "filed": "2024-11-01",
                    },
                ]
            ),
            "PaymentsToAcquirePropertyPlantAndEquipment": _usd(
                [
                    {
                        "start": "2023-10-01",
                        "end": "2024-09-28",
                        "val": 9e9,
                        "form": "10-K",
                        "fp": "FY",
                        "fy": 2024,
                        "filed": "2024-11-01",
                    },
                ]
            ),
        }
    }
}


@pytest.fixture
def provider() -> SecEdgarProvider:
    return SecEdgarProvider()


def _fake_get(url: str) -> Any:
    if "company_tickers" in url:
        return _TICKERS
    return _FACTS


class TestConstructor:
    def test_name(self) -> None:
        assert SecEdgarProvider().name == "edgar"

    def test_no_key_required(self) -> None:
        # Constructing must not raise even with no env vars.
        with patch.dict("os.environ", {}, clear=True):
            assert SecEdgarProvider().name == "edgar"

    def test_user_agent_from_env(self) -> None:
        with patch.dict("os.environ", {"EDGAR_USER_AGENT": "myapp me@x.com"}):
            assert SecEdgarProvider()._user_agent == "myapp me@x.com"


class TestSupports:
    def test_financials_supported(self) -> None:
        assert SecEdgarProvider().supports("financials")

    def test_others_unsupported(self) -> None:
        p = SecEdgarProvider()
        assert not p.supports("quote")
        assert not p.supports("price_history")
        assert not p.supports("insider_trades")


class TestUnservable:
    """Filers without supported, attributable facts must signal
    NotSupportedError (router falls through + negative-caches, no cooldown),
    never ProviderError (cooldown) or [] (caches an empty success)."""

    def test_unknown_ticker_not_supported(self, provider: SecEdgarProvider) -> None:
        # No CIK (ETF / non-filer / unknown) → NotSupportedError, not cooldown.
        with patch.object(provider, "_get_json", side_effect=_fake_get):
            with pytest.raises(NotSupportedError):
                provider.get_financials("ZZZZ", "income", "annual")

    def test_cik_form_resolves_delisted_filer(self, provider: SecEdgarProvider) -> None:
        # Delisted targets leave company_tickers.json; the CIK form must
        # resolve financials directly (precedent transactions, R096).
        with patch.object(provider, "_get_json", side_effect=_fake_get):
            rows = provider.get_financials("CIK0000320193", "income", "annual")
        assert rows and isinstance(rows[0], IncomeStatement)

    def test_foreign_facts_without_accession_not_supported(
        self, provider: SecEdgarProvider
    ) -> None:
        # A 20-F fact without an accession has no verifiable currency, so the
        # parse yields zero periods. Must raise NotSupportedError, not return [].
        adr_facts = {
            "facts": {
                "us-gaap": {
                    "Revenues": _usd(
                        [
                            {
                                "start": "2023-01-01",
                                "end": "2023-12-31",
                                "val": 70e9,
                                "form": "20-F",
                                "fp": "FY",
                                "fy": 2023,
                                "filed": "2024-04-01",
                            },
                        ]
                    )
                }
            }
        }

        def fake(url: str) -> Any:
            return _TICKERS if "company_tickers" in url else adr_facts

        with patch.object(provider, "_get_json", side_effect=fake):
            with pytest.raises(NotSupportedError):
                provider.get_financials("AAPL", "income", "annual")


class TestIncomeStatement:
    def test_annual(self, provider: SecEdgarProvider) -> None:
        with patch.object(provider, "_get_json", side_effect=_fake_get):
            rows = provider.get_financials("AAPL", "income", "annual")
        assert [r.period for r in rows] == ["2024-FY", "2023-FY"]
        latest = rows[0]
        assert isinstance(latest, IncomeStatement)
        assert latest.revenue == 391e9
        assert latest.preferred_dividends == 100
        assert latest.citations["preferred_dividends"].source_field == "DividendsPreferredStock"
        assert latest.net_income == 93e9
        assert latest.net_income_attributable == 93e9
        assert latest.net_income_common == 93e9
        assert latest.weighted_avg_shares_basic == 15_000_000_000
        assert latest.weighted_avg_shares_diluted == 15_100_000_000
        assert latest.eps_diluted == 6.08
        assert latest.eps_basic is None
        assert latest.fiscal_date == date(2024, 9, 28)

    def test_quarterly_excludes_ytd(self, provider: SecEdgarProvider) -> None:
        with patch.object(provider, "_get_json", side_effect=_fake_get):
            rows = provider.get_financials("AAPL", "income", "quarterly")
        # Exactly one quarter, and it's the discrete (85e9) value — never the
        # year-to-date 296e9 fact that shares the same end date.
        assert len(rows) == 1
        row = rows[0]
        assert isinstance(row, IncomeStatement)
        assert row.period == "2024-Q3"
        assert row.revenue == 85e9
        assert row.net_income == 21e9

    def test_anchor_skip(self, provider: SecEdgarProvider) -> None:
        # The 2022 net-income fact has no matching revenue anchor → no statement.
        with patch.object(provider, "_get_json", side_effect=_fake_get):
            rows = provider.get_financials("AAPL", "income", "annual")
        assert all(r.fiscal_date.year != 2022 for r in rows)


class TestBalanceSheet:
    def test_annual(self, provider: SecEdgarProvider) -> None:
        with patch.object(provider, "_get_json", side_effect=_fake_get):
            rows = provider.get_financials("AAPL", "balance", "annual")
        assert len(rows) == 1
        assert isinstance(rows[0], BalanceSheet)
        assert rows[0].total_assets == 365e9
        assert rows[0].total_liabilities == 308e9

    def test_debt_breakdown_and_restricted_cash(self, provider: SecEdgarProvider) -> None:
        values = {
            "Assets": 300,
            "DebtLongtermAndShorttermCombinedAmount": 100,
            "DebtCurrent": 20,
            "LongTermDebtNoncurrent": 80,
            "LongTermDebt": 90,
            "LongTermDebtCurrent": 10,
            "ShortTermBorrowings": 10,
            "CommercialPaper": 5,
            "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents": 45,
            "RestrictedCashAndCashEquivalents": 5,
            "MarketableSecuritiesCurrent": 12,
            "FinanceLeaseLiability": 3,
            "OperatingLeaseLiability": 8,
            "AccountsReceivableNetCurrent": 15,
            "AccountsPayableCurrent": 13,
            "ContractWithCustomerLiabilityCurrent": 12,
            "ContractWithCustomerLiabilityNoncurrent": 7,
            "FiniteLivedIntangibleAssetsNet": 6,
            "PropertyPlantAndEquipmentNet": 55,
            "RetainedEarningsAccumulatedDeficit": -45,
            "DeferredIncomeTaxLiabilitiesNet": 3,
        }

        def read() -> BalanceSheet:
            gaap = {
                tag: _usd([{"end": "2024-09-28", "val": v, "form": "10-K"}])
                for tag, v in values.items()
            }
            with patch.object(provider, "_get_json", return_value={"facts": {"us-gaap": gaap}}):
                row = provider.get_financials("AAPL", "balance", "annual")[0]
            assert isinstance(row, BalanceSheet)
            return row

        with patch.object(provider, "_cik_for", return_value=320193):
            row = read()
            assert row.total_debt == 100
            assert row.cash_and_equivalents is None
            assert row.cash_including_restricted == 45
            assert row.restricted_cash == 5
            assert row.short_term_investments == 12
            assert row.finance_lease_liability == 3
            assert row.operating_lease_liability == 8
            assert row.commercial_paper == 5
            assert row.accounts_receivable == 15 and row.accounts_payable == 13
            assert row.current_deferred_revenue == 12 and row.noncurrent_deferred_revenue == 7
            assert row.deferred_revenue is None
            assert row.net_ppe == 55 and row.gross_ppe is None
            assert row.retained_earnings == -45 and row.net_deferred_tax_liabilities == 3
            assert row.finite_lived_intangibles == 6 and row.intangible_assets is None
            assert not statement_quality([row])["derived_candidates"]
            values["DebtCurrent"] = 30
            conflicts = [
                x for x in statement_quality([read()])["quality_issues"] if x["code"] == "conflict"
            ]
            assert conflicts[0]["reported"] == 100
            assert conflicts[0]["expected"] == 110
            del values["DebtLongtermAndShorttermCombinedAmount"], values["DebtCurrent"]
            row = read()
            assert row.total_debt is None
            assert statement_quality([row])["derived_candidates"][0]["value"] == 100
            del values["ShortTermBorrowings"]
            assert not statement_quality([read()])["derived_candidates"]


class TestCashFlow:
    def test_annual_derives_fcf(self, provider: SecEdgarProvider) -> None:
        with patch.object(provider, "_get_json", side_effect=_fake_get):
            rows = provider.get_financials("AAPL", "cashflow", "annual")
        assert len(rows) == 1
        assert isinstance(rows[0], CashFlow)
        assert rows[0].operating_cash_flow == 118e9
        assert rows[0].capital_expenditure == 9e9
        assert rows[0].free_cash_flow == 118e9 - 9e9


class TestBadStatement:
    def test_invalid_statement_raises(self, provider: SecEdgarProvider) -> None:
        with pytest.raises(ProviderError) as exc:
            provider.get_financials("AAPL", "bogus", "annual")
        assert exc.value.code == "INVALID_ARGUMENT"


class TestGetSecFilings:
    _SUBMISSIONS = {
        "filings": {
            "recent": {
                "accessionNumber": ["0000320193-26-000026", "0001140361-26-046868"],
                "filingDate": ["2026-11-03", "2026-12-03"],
                "reportDate": ["2026-09-26", ""],
                "acceptanceDateTime": ["2026-11-03T13:05:15.000Z"],
                "form": ["10-K", "4"],
                "primaryDocument": ["aapl-20260926.htm", ""],
                "primaryDocDescription": ["10-K", "FORM 4"],
            }
        }
    }

    def _fake(self, url: str) -> Any:
        if "company_tickers" in url:
            return _TICKERS
        assert url.endswith("/submissions/CIK0000320193.json")
        return self._SUBMISSIONS

    def test_maps_column_arrays(self, provider: SecEdgarProvider) -> None:
        with patch.object(provider, "_get_json", side_effect=self._fake):
            filings = provider.get_sec_filings("aapl")
        assert all(isinstance(f, SecFiling) for f in filings)
        ten_k, form4 = filings
        assert ten_k.cik == form4.cik == "0000320193"
        with patch.object(provider, "_get_json", side_effect=self._fake):
            assert provider.get_sec_filings("CIK0000320193")[0].url == ten_k.url
        assert (ten_k.symbol, ten_k.form_type, ten_k.filing_date) == (
            "AAPL",
            "10-K",
            date(2026, 11, 3),
        )
        assert ten_k.accession == "0000320193-26-000026"
        assert ten_k.period_end == date(2026, 9, 26)
        assert ten_k.accepted_at is not None
        assert ten_k.accepted_at.isoformat() == "2026-11-03T13:05:15+00:00"
        assert form4.period_end is None and form4.accepted_at is None
        assert ten_k.url == (
            "https://www.sec.gov/Archives/edgar/data/320193/000032019326000026/aapl-20260926.htm"
        )
        # No primary document -> no fabricated link.
        assert form4.url is None
        assert form4.description == "FORM 4"

    def test_symbol_without_cik_not_supported(self, provider: SecEdgarProvider) -> None:
        with patch.object(provider, "_get_json", side_effect=self._fake):
            with pytest.raises(NotSupportedError) as exc_info:
                provider.get_sec_filings("SPY")
        assert exc_info.value.endpoint == "sec_filings"


class TestGetSecFilingText:
    _URL = "https://www.sec.gov/Archives/edgar/data/320193/000032019326000026/aapl-20260926.htm"

    def _filing(self, url: str | None) -> SecFiling:
        return SecFiling(
            symbol="AAPL",
            filing_date=date(2026, 11, 3),
            form_type="10-K",
            url=url,
            source="edgar",
            fetched_at=utc_now(),
        )

    def test_downloads_with_user_agent_and_converts(self, provider: SecEdgarProvider) -> None:
        response = httpx.Response(
            200,
            content=b"<html><body><p>Item 1A. Risk Factors</p><p>Risky.</p></body></html>",
            request=httpx.Request("GET", self._URL),
        )
        with patch.object(provider, "_request", return_value=response) as request:
            document = provider.get_sec_filing_text(self._filing(self._URL))
        assert isinstance(document, SecFilingDocument)
        assert document.text == "Item 1A. Risk Factors\nRisky."
        assert (document.form_type, document.url, document.source) == ("10-K", self._URL, "edgar")
        assert "User-Agent" in request.call_args.kwargs["headers"]

    def test_non_archive_url_not_fetched(self, provider: SecEdgarProvider) -> None:
        with patch.object(provider, "_request") as request:
            with pytest.raises(NotSupportedError):
                provider.get_sec_filing_text(self._filing("https://example.com/filing.htm"))
        request.assert_not_called()


def test_statement_citations_survive_cache(tmp_path: Path) -> None:
    args = ["financials", "AAPL", "--limit", "1"]
    provider = SecEdgarProvider()
    with (
        patch.object(provider, "_get_json", side_effect=_fake_get),
        OneFinanceClient(provider, cache_dir=tmp_path, audit=False) as client,
    ):
        assert "citations" not in invoke(client, args)["data"][0]
    with OneFinanceClient(SecEdgarProvider(), cache_dir=tmp_path, audit=False) as client:
        response = invoke(client, [*args, "--citations"])
        assert response["metadata"]["cache_hit"]
        refs = response["data"][0]["citations"]
        assert refs["revenue"]["tag"] == "us-gaap:Revenues"
        assert refs["revenue"]["unit"] == "USD"
        assert refs["revenue"]["source_field"] == "Revenues"
        assert refs["revenue"]["raw_value"] == 391e9
        assert refs["revenue"]["start"] == "2023-10-01"
        assert refs["revenue"]["filed"] == "2024-11-01"
        assert refs["revenue"]["url"] == (
            "https://www.sec.gov/Archives/edgar/data/320193/000032019324000123/"
            "0000320193-24-000123-index.html"
        )
        assert refs["net_income"]["url"] is None
        assert refs["eps_diluted"]["unit"] == "USD/shares"
        assert refs["weighted_avg_shares_basic"]["unit"] == "shares"
        assert "eps_basic" not in refs


def test_fcf_cites_components(provider: SecEdgarProvider) -> None:
    with patch.object(provider, "_get_json", side_effect=_fake_get):
        row = provider.get_financials("AAPL", "cashflow", "annual")[0]
    ref = row.citations["free_cash_flow"]
    assert ref.tag is None and ref.formula == "operating_cash_flow - capital_expenditure"
    assert ref.inputs == ("operating_cash_flow", "capital_expenditure")
    assert all(row.citations[name].tag for name in ref.inputs)


def test_original_quarter_identity_survives_later_comparative(provider: SecEdgarProvider) -> None:
    first = "0000320193-25-000001"
    later = "0000320193-26-000002"
    current = dict(
        start="2024-09-29",
        end="2024-12-28",
        form="10-Q",
        fy=2025,
        fp="Q1",
        accn=first,
        filed="2025-01-31",
        val=90,
    )
    comparative = dict(current, fy=2026, accn=later, filed="2026-01-30", val=92)
    facts = {"facts": {"us-gaap": {"Revenues": _usd([comparative, current])}}}
    submissions = {
        "filings": {
            "recent": {
                "accessionNumber": [later, first],
                "reportDate": ["2025-12-27", "2024-12-28"],
                "acceptanceDateTime": ["2026-01-30T06:01:32-05:00", "2025-01-31T11:30:00Z"],
            }
        }
    }
    with patch.object(provider, "_get_json", side_effect=[_TICKERS, facts, submissions]):
        row = provider.get_financials("AAPL", "income", "quarterly")[0]
    assert isinstance(row, IncomeStatement)
    assert row.period == "2025-Q1" and row.period_basis == "issuer"
    assert (row.fiscal_year, row.fiscal_quarter, row.period_days) == (2025, 1, 91)
    assert row.fiscal_start == date(2024, 9, 29)
    assert row.revenue == 92 and row.citations["revenue"].accession == later
    assert row.filing_date == date(2026, 1, 30)
    assert row.accepted_at == row.citations["revenue"].accepted_at
    assert row.accepted_at is not None
    assert row.accepted_at.isoformat() == "2026-01-30T11:01:32+00:00"


def test_transition_period_and_53_weeks(provider: SecEdgarProvider) -> None:
    rows = [
        dict(start="2022-09-25", end="2023-09-30", val=100, fy=2023, fp="FY", form="10-K"),
        dict(start="2023-10-01", end="2023-12-31", val=20, fy=2024, fp="FY", form="10-KT"),
        dict(start="2024-01-01", end="2024-12-31", val=120, fy=2025, fp="FY", form="10-K"),
        # A standalone Q4 inside a normal annual filing must never replace the year.
        dict(start="2024-10-01", end="2024-12-31", val=29, fy=2025, fp="FY", form="10-K"),
    ]
    facts = {"facts": {"us-gaap": {"Revenues": _usd(rows)}}}
    with patch.object(provider, "_get_json", side_effect=[_TICKERS, facts, {}]):
        results = provider.get_financials("AAPL", "income", "annual")
    assert [(r.period, r.period_days, r.period_kind) for r in results] == [
        ("2025-FY", 366, "annual"),
        ("2024-FY", 92, "stub"),
        ("2023-FY", 371, "annual"),
    ]
    assert all(r.fiscal_quarter is None for r in results)


def test_14_week_quarter_and_missing_submissions(provider: SecEdgarProvider) -> None:
    rows = [
        dict(
            start="2022-09-25",
            end="2022-12-31",
            val=100,
            fy=2023,
            fp="Q1",
            form="10-Q",
            accn="0000320193-23-000001",
        )
    ]
    facts = {"facts": {"us-gaap": {"Revenues": _usd(rows)}}}
    with patch.object(
        provider,
        "_get_json",
        side_effect=[_TICKERS, facts, ProviderError("NETWORK_ERROR", "offline", provider="edgar")],
    ):
        row = provider.get_financials("AAPL", "income", "quarterly")[0]
    assert (row.period, row.period_days, row.period_kind) == ("2023-Q1", 98, "quarterly")
    assert row.accepted_at is None and row.filing_date is None


def test_balance_comparatives_do_not_invent_quarters(provider: SecEdgarProvider) -> None:
    rows = [
        dict(end="2025-09-27", val=90, fy=2025, fp="FY", form="10-K", accn="annual"),
        dict(end="2025-09-27", val=90, fy=2026, fp="Q1", form="10-Q", accn="quarter"),
        dict(end="2025-12-27", val=100, fy=2026, fp="Q1", form="10-Q", accn="quarter"),
    ]
    with patch.object(
        provider,
        "_get_json",
        side_effect=[_TICKERS, {"facts": {"us-gaap": {"Assets": _usd(rows)}}}, {}],
    ):
        results = provider.get_financials("AAPL", "balance", "quarterly")
    assert len(results) == 1
    assert results[0].period == "2026-Q1" and results[0].period_kind == "instant"
    assert results[0].period_days is None and results[0].fiscal_start is None


def test_transition_flows_must_match_both_boundaries(provider: SecEdgarProvider) -> None:
    stub = dict(
        start="2025-10-01",
        end="2025-12-31",
        val=80,
        fy=2025,
        fp="FY",
        form="10-KT",
        filed="2026-02-01",
    )
    shorter = dict(stub, start="2025-12-01", val=4, filed="2026-02-02")
    gaap = {
        "Revenues": _usd([stub]),
        "OperatingIncomeLoss": _usd([shorter]),
        "NetIncomeLoss": _usd([dict(stub, val=10), shorter]),
    }
    with patch.object(
        provider, "_get_json", side_effect=[_TICKERS, {"facts": {"us-gaap": gaap}}, {}]
    ):
        row = provider.get_financials("AAPL", "income", "annual")[0]
    assert isinstance(row, IncomeStatement)
    assert row.period_kind == "stub" and row.period_days == 92
    assert row.net_income == 10 and row.operating_income is None
    assert "operating_income" not in row.citations
    assert row.citations["net_income"].start == row.fiscal_start


def _versions(url: str) -> Any:
    if "company_tickers" in url:
        return _TICKERS
    accessions = [f"0000320193-24-00000{i}" for i in range(1, 5)]
    if "submissions" in url:
        return {
            "filings": {
                "recent": {
                    "accessionNumber": accessions,
                    "reportDate": ["2024-09-28"] * 4,
                    # Friday before and after close, Monday at close, then date only.
                    "acceptanceDateTime": [
                        "2024-11-01T19:59:00Z",
                        "2024-11-01T20:01:00Z",
                        "2024-11-04T21:00:00Z",
                        "",
                    ],
                }
            }
        }
    base = dict(start="2023-10-01", end="2024-09-28", fy=2024, fp="FY")
    facts = [
        dict(base, accn=a, form="10-K" if i == 0 else "10-K/A", filed=day, val=100 + i)
        for i, (a, day) in enumerate(
            zip(accessions, ["2024-11-01", "2024-11-01", "2024-11-04", "2024-11-04"], strict=True)
        )
    ]
    # Reverse order and mix in a comparative published the next year.
    return {
        "facts": {
            "us-gaap": {
                "Revenues": _usd(
                    [
                        dict(
                            facts[0],
                            fy=2025,
                            filed="2025-11-01",
                            accn="0000320193-25-000001",
                            val=110,
                        ),
                        *reversed(facts),
                    ]
                ),
                "NetIncomeLoss": _usd([dict(facts[1], val=11), dict(facts[0], val=10)]),
                "GrossProfit": _usd([dict(facts[3], val=60)]),
                "OperatingIncomeLoss": _usd([dict(base, form="10-K", val=88)]),
            }
        }
    }


def test_statement_vintages_filter_before_selection_and_cache(tmp_path: Path) -> None:
    provider = SecEdgarProvider()
    args = ["financials", "AAPL", "--provider", "edgar"]
    with (
        patch.object(provider, "_get_json", side_effect=_versions),
        OneFinanceClient(provider, cache_dir=tmp_path, audit=False) as client,
    ):
        latest = invoke(client, args)["data"][0]
        assert latest["revenue"] == 110
        assert "as_of" not in latest and "vintages" not in latest
        past = invoke(client, [*args, "--as-of", "2024-11-03", "--vintages"])
        assert past["metadata"]["as_of"] == "2024-11-01"
        row = past["data"][0]
        assert row["revenue"] == 100 and row["net_income"] == 10
        assert row["gross_profit"] is None and row["operating_income"] is None
        assert [v["raw_value"] for v in row["vintages"]["revenue"]] == [100]
        assert row["citations"]["revenue"] == row["vintages"]["revenue"][0]
        monday = client.get_financials("AAPL", as_of=date(2024, 11, 4), vintages=True)[0]
        assert isinstance(monday, IncomeStatement)
        assert monday.revenue == 102 and monday.net_income == 11 and monday.gross_profit is None
        assert [v.raw_value for v in monday.vintages["revenue"]] == [100, 101, 102]
        assert monday.vintages["revenue"][-1].form == "10-K/A"
        tuesday = client.get_financials("AAPL", as_of="2024-11-05")[0]
        assert isinstance(tuesday, IncomeStatement)
        assert tuesday.revenue == 103 and tuesday.gross_profit == 60
        assert tuesday.vintages == {}
        all_versions = client.get_financials("AAPL", vintages=True)[0]
        assert [v.raw_value for v in all_versions.vintages["revenue"]] == [100, 101, 102, 103, 110]
    with (
        OneFinanceClient(SecEdgarProvider(), cache_dir=tmp_path, audit=False) as client,
        patch.object(SecEdgarProvider, "_get_json", side_effect=AssertionError),
    ):
        cached = invoke(client, ["financials", "AAPL", "--as-of", "2024-11-01", "--vintages"])
        assert cached["metadata"]["cache_hit"] and cached["data"] == past["data"]


def test_statement_cutoff_errors_do_not_poison_current_results(tmp_path: Path) -> None:
    from onefinance.core.errors import FinanceError, InvalidArgumentError

    provider = SecEdgarProvider()
    with (
        patch.object(provider, "_get_json", side_effect=_versions),
        OneFinanceClient(provider, cache_dir=tmp_path, audit=False) as client,
    ):
        with pytest.raises(InvalidArgumentError):
            client.get_financials("AAPL", as_of="2024-11-01", provider="yfinance")
        with pytest.raises(InvalidArgumentError):
            client.get_financials("AAPL", as_of="bad date")
        with pytest.raises(FinanceError) as exc:
            client.get_financials("AAPL", as_of="2024-10-31")
        assert exc.value.effective_code == "DATA_NOT_FOUND"
        assert (
            client.get_financials("AAPL", provider="edgar")[0].citations["revenue"].raw_value == 110
        )


def _cumulative_facts() -> dict[str, Any]:
    rows: list[dict[str, Any]] = [
        dict(
            start="2024-01-01",
            end=end,
            form="10-K" if part == "FY" else "10-Q",
            fy=2024,
            fp=part,
            filed=filed,
            val=value,
        )
        for part, end, filed, value in [
            ("Q1", "2024-03-31", "2024-04-25", 10),
            ("Q2", "2024-06-30", "2024-07-25", 34),
            ("Q3", "2024-09-30", "2024-10-25", 60),
            ("FY", "2024-12-31", "2025-02-12", 100),
        ]
    ]
    return {
        "Revenues": _usd([*rows, dict(rows[1], start="2024-04-01", val=23)]),
        "NetIncomeLoss": _usd([dict(r, val=r["val"] / 2) for r in rows]),
        "EarningsPerShareDiluted": _eps([dict(r, val=2) for r in rows]),
        "WeightedAverageNumberOfSharesOutstandingBasic": _shares([dict(r, val=20) for r in rows]),
        "NetCashProvidedByUsedInOperatingActivities": _usd(rows),
        "RepaymentsOfLongTermDebt": _usd([dict(r, val=i * 5) for i, r in enumerate(rows)]),
        "PaymentsToAcquirePropertyPlantAndEquipment": _usd(
            [dict(r, val=i + 1) for i, r in enumerate(rows)]
        ),
    }


def test_discrete_flows_preserve_reported_and_cumulative_facts(tmp_path: Path) -> None:
    def fake(url: str) -> Any:
        if "company_tickers" in url:
            return _TICKERS
        return {"facts": {"us-gaap": _cumulative_facts()}} if "companyfacts" in url else {}

    provider = SecEdgarProvider()
    with (
        patch.object(provider, "_get_json", side_effect=fake),
        OneFinanceClient(provider, cache_dir=tmp_path, audit=False) as client,
    ):
        ytd = invoke(client, ["financials", "AAPL", "--period", "ytd"])
        assert [r["revenue"] for r in ytd["data"]] == [60, 34, 10]
        args = ["financials", "AAPL", "--period", "discrete", "--vintages"]
        quarters = invoke(client, args)["data"]
        assert [r["revenue"] for r in quarters] == [40, 26, 23, 10]
        q4, q3, q2, q1 = quarters
        assert q4["period"] == "2024-Q4" and q4["period_days"] == 92
        assert q4["eps_diluted"] is None and q4["weighted_avg_shares_basic"] is None
        assert q1["eps_diluted"] == 2
        assert q2["citations"]["revenue"]["formula"] is None
        assert q2["net_income"] == 12
        assert q3["citations"]["revenue"]["components"]["previous"]["raw_value"] == 34
        assert q4["vintages"]["revenue.previous"][0]["raw_value"] == 60
        cash = invoke(client, [*args, "--statement", "cashflow"])["data"]
        assert [r["free_cash_flow"] for r in cash] == [39, 25, 23, 9]
        assert cash[0]["citations"]["free_cash_flow"]["inputs"] == [
            "operating_cash_flow",
            "capital_expenditure",
        ]
        past = invoke(client, [*args, "--as-of", "2024-11-01"])["data"]
        assert past[0]["period"] == "2024-Q3"
        assert invoke(client, args)["data"] == quarters


@pytest.mark.parametrize("mismatch", ["start", "tag", "revision", "missing"])
def test_discrete_skips_incompatible_q4(provider: SecEdgarProvider, mismatch: str) -> None:
    gaap = _cumulative_facts()
    flows = gaap["NetCashProvidedByUsedInOperatingActivities"]["units"]["USD"]
    if mismatch == "start":
        flows[-1]["start"] = "2024-01-02"
    elif mismatch == "tag":
        gaap["NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"] = _usd([flows.pop()])
    elif mismatch == "revision":
        flows[-2]["filed"] = "2025-03-01"
    else:
        del flows[-2]
    with patch.object(
        provider, "_get_json", side_effect=[_TICKERS, {"facts": {"us-gaap": gaap}}, {}]
    ):
        results = provider.get_financials("AAPL", "cashflow", "discrete")
    assert results and all(row.fiscal_quarter != 4 for row in results)


def test_discrete_never_subtracts_balance_sheets(tmp_path: Path) -> None:
    from onefinance.core.errors import InvalidArgumentError

    with OneFinanceClient(SecEdgarProvider(), cache_dir=tmp_path, audit=False) as client:
        with pytest.raises(InvalidArgumentError):
            client.get_financials("AAPL", "balance", "discrete")


@pytest.mark.parametrize(("repeat", "expect_q2"), [(10, True), (12, False)])
def test_discrete_later_comparative_must_agree(
    provider: SecEdgarProvider, repeat: int, expect_q2: bool
) -> None:
    gaap = _cumulative_facts()
    flows = gaap["NetCashProvidedByUsedInOperatingActivities"]["units"]["USD"]
    flows.append(dict(flows[0], filed="2025-04-25", fy=2025, val=repeat))
    with patch.object(
        provider, "_get_json", side_effect=[_TICKERS, {"facts": {"us-gaap": gaap}}, {}]
    ):
        quarters = provider.get_financials("AAPL", "cashflow", "discrete")
    q2 = [r for r in quarters if r.fiscal_quarter == 2]
    assert bool(q2) == expect_q2
    if q2:
        assert not q2[0].vintages
        assert q2[0].citations["operating_cash_flow"].components["previous"].filed == date(
            2024, 4, 25
        )


def test_ltm_complete_quarters_and_citations(tmp_path: Path) -> None:
    def fake(url: str) -> Any:
        if "company_tickers" in url:
            return _TICKERS
        return {"facts": {"us-gaap": _cumulative_facts()}} if "companyfacts" in url else {}

    provider = SecEdgarProvider()
    with (
        patch.object(provider, "_get_json", side_effect=fake),
        OneFinanceClient(provider, cache_dir=tmp_path, audit=False) as client,
    ):
        args = ["financials", "AAPL", "--period", "ltm", "--statement", "cashflow", "--vintages"]
        row = invoke(client, args)["data"][0]
        assert row["period"] == "LTM" and row["period_days"] == 366
        assert row["operating_cash_flow"] == 100 and row["free_cash_flow"] == 96
        assert row["debt_repaid"] == -15
        assert row["citations"]["debt_repaid"]["formula"].startswith("-(")
        evidence = row["ltm_coverage"]["operating_cash_flow"]
        assert evidence["method"] == "four_quarters"
        assert evidence["included_ends"] == ["2024-03-31", "2024-06-30", "2024-09-30", "2024-12-31"]
        assert not evidence["gaps"]
        assert (
            row["citations"]["operating_cash_flow"]["components"]["q4_previous"]["raw_value"] == 60
        )
        assert row["vintages"]["2024-12-31.operating_cash_flow.current"][0]["raw_value"] == 100
        assert invoke(client, args)["data"][0] == row
        past = invoke(client, [*args, "--as-of", "2024-11-01"])
        assert past["metadata"]["data_quality"] == "partial"
        assert past["data"][0]["operating_cash_flow"] is None
        assert (
            "four_quarters:incomplete_window"
            in past["data"][0]["ltm_coverage"]["operating_cash_flow"]["gaps"]
        )


def test_ltm_bridge_and_gaps(provider: SecEdgarProvider) -> None:
    gaap = _cumulative_facts()
    revenues = gaap["Revenues"]["units"]["USD"]
    # One current quarter, the previous year and the matching prior quarter.
    prior = revenues[0]
    current = dict(prior, fy=2025, start="2025-01-01", end="2025-03-31", filed="2025-04-25", val=25)
    gaap["Revenues"] = _usd([prior, revenues[3], current])
    gaap["NetIncomeLoss"] = _usd([current, revenues[3]])
    with patch.object(
        provider, "_get_json", side_effect=[_TICKERS, {"facts": {"us-gaap": gaap}}, {}]
    ):
        row = provider.get_financials("AAPL", "income", "ltm")[0]
    assert isinstance(row, IncomeStatement)
    assert row.revenue == 115 and row.net_income is None and row.eps_diluted is None
    assert row.fiscal_start == date(2024, 4, 1) and row.fiscal_date == date(2025, 3, 31)
    assert row.ltm_coverage["revenue"].method == "fy_plus_ytd_less_prior"
    assert row.citations["revenue"].components["prior_ytd"].raw_value == 10
    assert "fy_plus_ytd_less_prior:missing:2024-03-31" in row.ltm_coverage["net_income"].gaps
    assert row.ltm_coverage["eps_diluted"].gaps == ["non_additive"]


@pytest.mark.parametrize("issue", ["gap", "tag", "wrong_fy"])
def test_ltm_rejects_incompatible_or_stale_windows(provider: SecEdgarProvider, issue: str) -> None:
    gaap = _cumulative_facts()
    rows = gaap["Revenues"]["units"]["USD"]
    if issue == "gap":
        rows.pop(2)
    elif issue == "tag":
        gaap["SalesRevenueNet"] = _usd([rows.pop(-1)])
    else:
        rows.append(
            dict(rows[0], fy=2026, start="2025-01-01", end="2025-03-31", filed="2025-04-25")
        )
    with patch.object(
        provider, "_get_json", side_effect=[_TICKERS, {"facts": {"us-gaap": gaap}}, {}]
    ):
        row = provider.get_financials("AAPL", "income", "ltm")[0]
    assert isinstance(row, IncomeStatement) and row.revenue is None
    assert row.ltm_coverage["revenue"].gaps


def test_ltm_balance_uses_ending_observation(provider: SecEdgarProvider) -> None:
    with patch.object(provider, "_get_json", side_effect=_fake_get):
        row = provider.get_financials("AAPL", "balance", "ltm")[0]
    assert isinstance(row, BalanceSheet)
    assert row.period_kind == "instant" and row.fiscal_start is None
    assert row.total_assets == row.citations["total_assets"].raw_value
    assert row.ltm_coverage["total_assets"].method == "ending_balance"
    assert row.ltm_coverage["total_assets"].included_ends == [row.fiscal_date]


def test_broader_asset_purchases_never_substitute_for_ppe(provider: SecEdgarProvider) -> None:
    gaap = _cumulative_facts()
    gaap["PaymentsToAcquireProductiveAssets"] = gaap.pop(
        "PaymentsToAcquirePropertyPlantAndEquipment"
    )

    def fake(url: str) -> Any:
        if "company_tickers" in url:
            return _TICKERS
        return {"facts": {"us-gaap": gaap}} if "companyfacts" in url else {}

    with patch.object(provider, "_get_json", side_effect=fake):
        for period, amount, cash in [("annual", 4, 96), ("discrete", 1, 39), ("ltm", 4, 96)]:
            row = provider.get_financials("AAPL", "cashflow", period)[0]
            assert isinstance(row, CashFlow)
            assert row.productive_asset_purchases == amount
            assert row.cash_after_productive_asset_purchases == cash
            assert row.capital_expenditure is None and row.free_cash_flow is None
            assert row.citations["cash_after_productive_asset_purchases"].inputs == (
                "operating_cash_flow",
                "productive_asset_purchases",
            )
            if period == "ltm":
                assert "capital_expenditure" in row.ltm_coverage["free_cash_flow"].gaps
                assert (
                    len(row.ltm_coverage["cash_after_productive_asset_purchases"].included_ends)
                    == 4
                )


def test_only_operating_cash_interest_excluding_capitalized(provider: SecEdgarProvider) -> None:
    gaap = _FACTS["facts"]["us-gaap"]
    cash = gaap["NetCashProvidedByUsedInOperatingActivities"]["units"]["USD"][0]
    gross = _usd([{**cash, "val": 104}])
    net = _usd([{**cash, "val": 89, "accn": "0001140361-24-000123"}])
    with (
        patch.object(provider, "_get_json", side_effect=_fake_get),
        patch.dict(gaap, InterestPaid=gross, InterestExpense=gross),
    ):
        row = provider.get_financials("AAPL", "cashflow", "annual")[0]
        assert isinstance(row, CashFlow) and row.cash_interest_paid_excluding_capitalized is None
        gaap["InterestPaidNet"] = net
        row = provider.get_financials("AAPL", "cashflow", "annual")[0]
        assert isinstance(row, CashFlow) and row.cash_interest_paid_excluding_capitalized == 89
        citation = row.citations["cash_interest_paid_excluding_capitalized"]
        assert citation.tag == "us-gaap:InterestPaidNet" and citation.cik == "0000320193"
        assert citation.accession == "0001140361-24-000123"


def test_quality_bridges_use_discrete_cited_adjustments(tmp_path: Path) -> None:
    gaap = _cumulative_facts()
    rows = gaap["NetCashProvidedByUsedInOperatingActivities"]["units"]["USD"]
    for tag, values in {
        "OperatingIncomeLoss": [9, 28, 42, 72],
        "IncomeTaxExpenseBenefit": [3, 9, 15, 23],
        "NonoperatingIncomeExpense": [-1, -2, 3, 1],
        (
            "IncomeLossFromContinuingOperationsBeforeIncomeTaxes"
            "ExtraordinaryItemsNoncontrollingInterest"
        ): [8, 26, 45, 73],
        "InterestIncomeExpenseNonoperatingNet": [-1, -2, -3, -4],
        "ResearchAndDevelopmentExpense": [1, 2, 3, 7],
        "SellingGeneralAndAdministrativeExpense": [2, 4, 7, 12],
        "DepreciationDepletionAndAmortization": [4, 10, 16, 26],
        "ShareBasedCompensation": [0, 3, 6, 13],
        "DeferredIncomeTaxExpenseBenefit": [1, 2, 3, 5],
        "DeferredIncomeTaxesAndTaxCredits": [1, 2, 3, 3],
        "IncreaseDecreaseInAccountsReceivable": [3, 4, 9, 13],
        "IncreaseDecreaseInAccountsPayable": [1, 4, 6, 9],
        "IncreaseDecreaseInInventories": [1, 2, 6, 2],
        "PaymentsForRepurchaseOfCommonStock": [2, 5, 10, 31],
        "PaymentsOfDividends": [1, 3, 5, 8],
        "PaymentsToAcquireBusinessesNetOfCashAcquired": [1, 4, 7, 15],
        "ProceedsFromIssuanceOfLongTermDebt": [0, 0, 5, 8],
        "ProceedsFromRepaymentsOfCommercialPaper": [0, 0, 2, -1],
        "ProceedsFromRepaymentsOfShortTermDebt": [0, 0, 4, 0],
    }.items():
        gaap[tag] = _usd([dict(r, val=v) for r, v in zip(rows, values, strict=True)])

    def fake(url: str) -> Any:
        if "company_tickers" in url:
            return _TICKERS
        return {"facts": {"us-gaap": gaap}} if "companyfacts" in url else {}

    provider = SecEdgarProvider()
    with (
        patch.object(provider, "_get_json", side_effect=fake),
        OneFinanceClient(provider, cache_dir=tmp_path, audit=False) as client,
    ):
        result = client.get_trends("AAPL", limit=4, quality=True, allocation=True)
        q = result.quality
        assert q and not q.gaps and not q.coverage
        q4 = next(p for p in q.periods if p.period_kind == "quarterly")
        assert q4.operating_to_net.status == q4.net_to_cash.status == "balanced"
        assert q4.net_to_cash.start == 20 and q4.net_to_cash.end == 40
        assert q4.net_to_cash.effects["increase_in_receivables"] == -4
        assert q4.net_to_cash.effects["increase_in_inventory"] == 4
        assert q4.net_to_cash.effects["increase_in_payables"] == 3
        assert q4.net_to_cash.effects["deferred_tax_adjustment"] == 0
        assert "deferred_tax_expense" not in q4.net_to_cash.effects
        assert "net_nonoperating_interest" not in q4.operating_to_net.effects
        assert q4.inputs["increase_in_inventory"].citation.components["previous"].raw_value == 6
        assert q4.metrics["accruals"] == -20 and q4.metrics["cash_to_earnings"] == 2
        assert q4.metrics["free_cash_flow"] == 39
        assert q4.metrics["research_and_development_to_revenue"] == 0.1
        assert q4.metrics["sga_expenses_to_revenue"] == 0.125
        assert q.quarters["stock_based_compensation"].nonzero_streak == 3
        assert q.quarters["operating_cash_flow_qoq_change"].positive_streak == 3
        assert q.periods[0].exclusions["net_to_cash"] == "unexplained_residual"
        assert result.allocation
        uses = next(p for p in result.allocation if p.period_kind == "quarterly")
        assert uses.metrics["free_cash_flow"] == q4.metrics["free_cash_flow"]
        assert uses.metrics["distributions"] == 24 and uses.metrics["fcf_after_distributions"] == 15
        assert uses.to_fcf["stock_based_compensation"] == pytest.approx(7 / 39)
        assert uses.to_fcf["acquisition_outlay"] == pytest.approx(8 / 39)
        assert uses.inputs["debt_repaid"].value == -5
        assert uses.inputs["debt_repaid"].citation.components["current"].raw_value == 15
        assert uses.debt_scope == ["long_term", "short_term"]
        assert uses.metrics["observed_net_repayment"] == 6
        assert uses.metrics["net_share_change"] is None


def _jpm_archive_root() -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    base = "https://data.sec.gov/submissions/"
    arch_name = "CIK0000019617-submissions-001.json"
    root = {
        "cik": "0000019617",
        "filings": {
            "recent": {
                "accessionNumber": ["0001628280-26-008131"],
                "filingDate": ["2026-02-13"],
                "reportDate": ["2025-12-31"],
                "acceptanceDateTime": ["2026-02-13T21:10:00.000Z"],
                "form": ["10-K"],
                "primaryDocument": ["jpm-20251231.htm"],
                "primaryDocDescription": ["10-K"],
                "items": [""],
            },
            "files": [
                {
                    "name": arch_name,
                    "filingCount": 1,
                    "filingFrom": "2025-01-01",
                    "filingTo": "2025-12-31",
                }
            ],
        },
    }
    archive = {
        "accessionNumber": ["0000019617-25-000270"],
        "filingDate": ["2025-02-14"],
        "reportDate": ["2024-12-31"],
        "acceptanceDateTime": ["2025-02-14T21:17:07.000Z"],
        "form": ["10-K"],
        "primaryDocument": ["jpm-20241231.htm"],
        "primaryDocDescription": ["10-K"],
        "items": [""],
    }
    return root, {f"{base}{arch_name}": archive}


def test_default_recent_only_cost_unchanged_and_cik_verified(provider: SecEdgarProvider) -> None:
    root, archives = _jpm_archive_root()
    calls: list[str] = []

    def fake(url: str) -> Any:
        calls.append(url)
        return root if url.endswith("CIK0000019617.json") else archives[url]

    with patch.object(provider, "_get_json", side_effect=fake):
        filings = provider.get_sec_filings("CIK0000019617")
        result = provider.get_sec_submissions("CIK0000019617")
    assert len(filings) == 1 and len(result.filings) == 1
    assert calls == [
        "https://data.sec.gov/submissions/CIK0000019617.json",
        "https://data.sec.gov/submissions/CIK0000019617.json",
    ]
    assert result.coverage.scope == "recent_only"
    assert result.coverage.unsearched_ranges[0].reason == "archives_not_queried"

    bad = {**root, "cik": "0000320193"}
    with patch.object(provider, "_get_json", return_value=bad):
        with pytest.raises(ProviderError, match="CIK mismatch"):
            provider.get_sec_filings("CIK0000019617")


def test_submissions_propagates_rate_limit_and_reuses_documents(provider: SecEdgarProvider) -> None:
    root, archives = _jpm_archive_root()

    def limited(url: str) -> Any:
        if url.endswith("CIK0000019617.json"):
            return root
        raise RateLimitError(
            provider="edgar", message="429", retry_after_seconds=2, http_status=429
        )

    with patch.object(provider, "_get_json", side_effect=limited):
        with pytest.raises(RateLimitError):
            provider.get_sec_submissions("CIK0000019617", include_archives=True)

    calls: list[str] = []

    def ok(url: str) -> Any:
        calls.append(url)
        return root if url.endswith("CIK0000019617.json") else archives[url]

    with patch.object(provider, "_get_json", side_effect=ok), reuse_statement_documents():
        first = provider.get_sec_submissions("CIK0000019617", forms=("10-K",), min_matches=2)
        second = provider.get_sec_submissions(
            "CIK0000019617", forms=("10-K",), since=date(2025, 1, 1)
        )
    assert len(first.filings) == 2 and len(second.filings) == 2
    assert len(calls) == 2


def test_request_pacing_sleeps_only_when_too_fast() -> None:
    provider = SecEdgarProvider(min_request_interval_s=0.5)
    url = "https://data.sec.gov/submissions/CIK0000019617.json"
    resp = httpx.Response(200, json={}, request=httpx.Request("GET", url))
    with (
        patch("onefinance.providers.edgar.time_mod.monotonic", side_effect=[10.0, 10.2, 11.5]),
        patch("onefinance.providers.edgar.time_mod.sleep") as sleep,
        patch.object(provider._client, "get", return_value=resp),
    ):
        provider._request("GET", url)
        provider._request("GET", url)
        provider._request("GET", url)
    sleep.assert_called_once()
    assert sleep.call_args.args[0] == pytest.approx(0.3)


def test_archived_filings_reach_cli_cache_and_sections(tmp_path: Path) -> None:
    root, archives = _jpm_archive_root()
    calls: list[str] = []
    fail = True

    def fake(_: SecEdgarProvider, url: str) -> Any:
        calls.append(url)
        if url.endswith("CIK0000019617.json"):
            return root
        if fail:
            raise ProviderError("NETWORK_ERROR", "down", provider="edgar", http_status=503)
        return archives[url]

    window = ["filings", "CIK0000019617", "--form", "10-K", "--since", "2025-01-01"]
    window += ["--until", "2025-12-31"]
    old = "0000019617-25-000270"
    with (
        patch.object(SecEdgarProvider, "_get_json", fake),
        patch("onefinance.core.client._FAILED_ARCHIVE_TTL_S", 0),
    ):
        with OneFinanceClient(cache_dir=tmp_path, audit=False) as client:
            broken = invoke(client, window)
            fail = False
            # The failed read is not kept, so the same query recovers.
            fixed = invoke(client, window)
        assert broken["data"] == [] and broken["metadata"]["data_quality"] == "partial"
        assert broken["metadata"]["submissions_coverage"]["gaps"] == ["archive_fetch_failed"]
        assert [r["accession"] for r in fixed["data"]] == [old]
        assert fixed["metadata"]["submissions_coverage"]["request_satisfied"]
        assert "data_quality" not in fixed["metadata"]

        calls.clear()
        # A new client reads the stored result from disk.
        with OneFinanceClient(cache_dir=tmp_path, audit=False) as client:
            again = invoke(client, window)
            assert again["data"] == fixed["data"] and calls == []
            recent = client.get_sec_filings("CIK0000019617", form="10-K")
            assert [f.accession for f in recent] == ["0001628280-26-008131"]
            assert len(calls) == 1
            filled = client.get_sec_filing_history("CIK0000019617", form="10-K", limit=2)
            assert [f.filing_date.year for f in filled.filings] == [2026, 2025]
            everything = client.get_sec_filing_history("CIK0000019617")
            assert everything.coverage.history_complete and len(everything.filings) == 2

            def text(_: SecEdgarProvider, filing: SecFiling) -> SecFilingDocument:
                return SecFilingDocument(
                    symbol=filing.symbol,
                    form_type=filing.form_type,
                    filing_date=filing.filing_date,
                    url=filing.url or "",
                    text="Annual report",
                    source="edgar",
                    fetched_at=utc_now(),
                )

            with patch.object(SecEdgarProvider, "get_sec_filing_text", text):
                section = client.get_sec_filing_section("CIK0000019617", "full", accession=old)
            assert section.accession == old and section.filing_date == date(2025, 2, 14)
            fail = True
            # An unread archive is not proof that the accession does not exist.
            with pytest.raises(InsufficientDataError, match="archive_fetch_failed"):
                client.get_sec_filing_section(
                    "CIK0000019617", "full", accession="0000019617-25-000999"
                )
            with pytest.raises(InvalidArgumentError, match="ISO"):
                client.get_sec_filing_history("CIK0000019617", since="soon")
