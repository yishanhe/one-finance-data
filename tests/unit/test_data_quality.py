"""Regression fixtures for the December 2026 data quality report."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pandas as pd  # type: ignore[import-untyped]
import pytest
from pydantic import ValidationError

from onefinance import comparable_values
from onefinance.core.client import OneFinanceClient
from onefinance.core.errors import InsufficientDataError
from onefinance.core.models import PriceBar
from onefinance.core.quality import normalize_ratios
from onefinance.indicators.core import compute_indicators, price_metadata
from onefinance.providers.alpha_vantage import AlphaVantageProvider
from onefinance.providers.fmp import FMPProvider
from onefinance.providers.yfinance_provider import YFinanceProvider
from tests.unit.test_cli_cache_metadata import invoke
from tests.unit.test_client import _RangeProvider


def test_goog_missing_contradiction_zero_and_cache(tmp_path: Path) -> None:
    frame = pd.DataFrame(
        {
            pd.Timestamp("2025-12-31"): {
                "Operating Revenue": 9,
                "Gross Profit": 6,
                "Cost Of Revenue": 3,
                "Basic EPS": float("nan"),
            },
            pd.Timestamp("2024-12-31"): {"Total Revenue": 0, "Gross Profit": 6, "Basic EPS": 0},
        }
    )
    with patch("onefinance.providers.yfinance_provider.yf.Ticker") as ticker:
        ticker.return_value.income_stmt = frame
        ticker.return_value.info = {"currency": "USD"}
        with OneFinanceClient(YFinanceProvider(), cache_dir=tmp_path, audit=False) as client:
            args = ["financials", "GOOG"]
            response = invoke(client, args)
            first, second = response["data"]
            assert first["revenue"] is None and first["eps_basic"] is None
            assert first["eps_diluted"] is None and first["gross_profit"] == 6
            assert second["revenue"] == second["eps_basic"] == 0
            meta = response["metadata"]
            assert meta["data_quality"] == "partial"
            assert {"revenue", "eps_basic", "eps_diluted"} <= set(meta["missing_fields"])
            issue = next(x for x in meta["quality_issues"] if x["code"] == "inconsistent")
            assert issue["fiscal_date"] == "2024-12-31"
            limited = invoke(client, [*args, "--limit", "1"])["metadata"]
            assert limited["cache_hit"]
            assert all(x["code"] != "inconsistent" for x in limited["quality_issues"])
            ticker.return_value.income_stmt = pd.DataFrame()
            stale = invoke(client, [*args, "--no-cache"])
            assert stale["data"] == response["data"]
            assert stale["metadata"]["cache_status"] == "stale"
            assert stale["metadata"]["stale_age_s"] is not None
            assert stale["metadata"]["quality_issues"] == meta["quality_issues"]


def test_missing_inputs_cannot_produce_eps_or_cashflow() -> None:
    now = datetime.now(UTC)
    av = AlphaVantageProvider(api_key="test")
    cash = av._normalise_cashflow(
        {"fiscalDateEnding": "2025-09-30", "operatingCashflow": "10", "dividendPayout": "0"},
        "ABC",
        now,
    )
    assert cash.free_cash_flow is cash.capital_expenditure is None
    assert cash.dividends_paid == 0
    fmp = FMPProvider(api_key="test")
    income = fmp._normalise_income({"date": "2025-01-01", "eps": 0, "revenue": None}, "ABC", now)
    assert income.revenue is income.eps_diluted is None
    assert income.eps_basic == 0
    assert fmp._normalise_balance({"date": "2025-01-01"}, "ABC", now).total_debt is None


@pytest.mark.parametrize(
    ("provider", "source", "raw"),
    [
        ("yfinance", "dividendYield", 0.33),
        ("finnhub", "dividendYieldIndicatedAnnual", 0.33),
        ("fmp", "dividendYield", 0.0033),
        ("alpha_vantage", "DividendYield", "0.0033"),
    ],
)
def test_yield_unit_uses_source_not_magnitude(provider: str, source: str, raw: Any) -> None:
    result = normalize_ratios(provider, {source: raw})
    assert result["dividend_yield"] == pytest.approx(0.0033)
    assert result["source_fields"]["dividend_yield"] == source


def test_finnhub_mixed_basis_and_explicit_zero() -> None:
    result = normalize_ratios(
        "finnhub",
        {
            "peAnnual": 0,
            "peTTM": 32,
            "roeTTM": 127.61,
            "grossMarginTTM": 48.79,
            "totalDebt/totalEquityAnnual": 0.7,
        },
    )
    assert result["pe_ratio"] == 0
    assert result["source_fields"]["pe_ratio"] == "peAnnual"
    assert result["return_on_equity"] == pytest.approx(1.2761)
    assert result["gross_margin"] == pytest.approx(0.4879)
    assert result["debt_to_equity"] == 0.7


def test_ratio_semantics_survive_disk_cache(tmp_path: Path) -> None:
    with patch("onefinance.providers.yfinance_provider.yf.Ticker") as ticker:
        ticker.return_value.info = {
            "quoteType": "EQUITY",
            "dividendYield": 0.33,
            "profitMargins": 0.50031,
            "trailingPE": 14.02,
        }
        for hit in [False, True]:
            with OneFinanceClient(YFinanceProvider(), cache_dir=tmp_path, audit=False) as client:
                response = invoke(client, ["ratios", "GOOG", "--period", "quarterly"])
                assert response["metadata"]["cache_hit"] is hit
                metrics = response["metadata"]["metrics"]
                assert metrics["pe_ratio"] == {
                    "unit": "multiple",
                    "source_field": "trailingPE",
                    "basis": "TTM",
                    "includes_nonrecurring": "unknown",
                }
                assert metrics["dividend_yield"]["unit"] == "fraction"
                assert response["data"][0]["raw_values"]["dividend_yield"] == 0.33
                assert response["data"][0]["net_margin"] == 0.50031
                assert response["data"][0]["dividend_yield"] == pytest.approx(0.0033)


def series() -> list[PriceBar]:
    return [
        PriceBar(
            symbol="SNDK",
            date=date(2025, 1, 1) + timedelta(days=i),
            open=80 + i,
            high=81 + i,
            low=79 + i,
            close=80 + i,
            adj_close=78 + i,
            volume=120,
            split_ratio=0,
            split_adjusted=True,
            source="yfinance",
            fetched_at=datetime.now(UTC),
        )
        for i in range(70)
    ]


def test_adjusted_split_matches_control_and_unknown_window_is_trimmed() -> None:
    bars = series()
    reference = compute_indicators(bars)
    bars[60] = bars[60].model_copy(update={"split_ratio": 8.0})
    actual = compute_indicators(bars)
    assert actual.ma60 == reference.ma60
    assert actual.macd_dif == reference.macd_dif
    assert actual.atr14 == reference.atr14
    assert actual.price_metadata["split_events_in_window"] == [
        {"date": bars[60].date.isoformat(), "ratio": 8}
    ]
    assert price_metadata(bars, adjusted=True)["close_field"] == "adj_close"
    assert price_metadata(bars[:50])["split_events_in_window"] == []
    for basis in [False, None]:
        raw = [bar.model_copy(update={"split_adjusted": basis}) for bar in bars]
        safe = compute_indicators(raw)
        assert safe.indicator_stale and safe.stale_reason == "unsafe_split_window"
        assert safe.price_metadata["bars_used"] == 10
        assert safe.ma60 is safe.macd_dif is safe.atr14 is None
        assert safe.ma5 == reference.ma5
    bars[59] = bars[59].model_copy(update={"close": bars[60].open * 8})
    assert compute_indicators(bars).ma60 is None


def test_invalid_prices_and_unknown_coverage() -> None:
    row = series()[0].model_dump()
    row.pop("split_ratio")
    assert price_metadata([PriceBar.model_validate(row)])["split_coverage"] == "unknown"
    with pytest.raises(ValidationError):
        PriceBar.model_validate({**row, "close": float("inf")})


def test_range_extension_refreshes_pre_split_history(tmp_path: Path) -> None:
    split = date(2025, 1, 8)

    class SplitProvider(_RangeProvider):
        def get_price_history(
            self, symbol: str, start: date, end: date, interval: str = "1d"
        ) -> list[PriceBar]:
            bars = super().get_price_history(symbol, start, end, interval)
            return [
                b.model_copy(
                    update={
                        "close": 100 if end >= split else 800,
                        "split_ratio": 8 if b.date == split else 0,
                        "split_adjusted": True,
                    }
                )
                for b in bars
            ]

    provider = SplitProvider()
    with OneFinanceClient(provider, cache_dir=tmp_path, audit=False) as client:
        start = date(2025, 1, 2)
        assert client.get_price_history("SNDK", start, date(2025, 1, 7))[0].close == 800
        full = client.get_price_history("SNDK", start, date(2025, 1, 10))
        assert provider.requests[-1][0] == start
        assert all(bar.close == 100 for bar in full)
        sub = client.get_price_history("SNDK", date(2025, 1, 6), date(2025, 1, 9))
        for since in (start, date(2025, 1, 4)):
            prior = client.get_price_history("SNDK", since, date(2025, 1, 7))
            assert prior and all(bar.close == 100 for bar in prior)
        assert provider.calls == 3
        assert price_metadata(sub)["split_events_in_window"] == [{"date": "2025-01-08", "ratio": 8}]


def test_old_statement_and_ratio_keys_do_not_match_new_records() -> None:
    import hashlib
    import json

    from onefinance.cache.keys import make_key

    for endpoint in ("financials", "ratios"):
        for daily in (False, True):
            args = {"symbol": "GOOG", "period": "annual"}
            if endpoint == "financials":
                args["statement"] = "income"
            if daily:
                args["date"] = date.today().isoformat()
            legacy = json.dumps(args, sort_keys=True, separators=(",", ":"))
            assert (
                make_key(endpoint, **args)
                != endpoint + ":" + hashlib.sha256(legacy.encode()).hexdigest()[:16]
            )


def _income(**values: float | None) -> Any:
    from onefinance.core.models import IncomeStatement

    fields: dict[str, Any] = {
        "revenue": None,
        "cost_of_revenue": None,
        "gross_profit": None,
        "operating_income": None,
        "net_income": None,
        "eps_basic": None,
        "eps_diluted": None,
    }
    fields.update(values)
    return IncomeStatement(
        symbol="GOOG",
        period="2025-FY",
        fiscal_date=date(2025, 12, 31),
        currency="USD",
        source="edgar",
        fetched_at=datetime.now(UTC),
        **fields,
    )


def test_statement_quality_offers_derived_gross_profit_separately() -> None:
    from onefinance.core.quality import statement_quality

    row = _income(revenue=400.0, cost_of_revenue=160.0)
    quality = statement_quality([row])
    assert row.gross_profit is None
    assert quality["derived_candidates"] == [
        {
            "fiscal_date": "2025-12-31",
            "period": "2025-FY",
            "field": "gross_profit",
            "value": 240.0,
            "formula": "revenue - cost_of_revenue",
            "inputs": ["revenue", "cost_of_revenue"],
            "currency": "USD",
            "scale": "units",
            "sign_convention": "cost_of_revenue positive expense",
            "source": "edgar",
        }
    ]
    # The reported field is still missing; the candidate does not hide that.
    assert "gross_profit" in quality["quality_issues"][0]["fields"]


def test_statement_quality_derives_cost_and_flags_conflicts() -> None:
    from onefinance.core.quality import statement_quality

    derived = statement_quality([_income(revenue=400.0, gross_profit=240.0)])
    assert [(c["field"], c["value"]) for c in derived["derived_candidates"]] == [
        ("cost_of_revenue", 160.0)
    ]
    conflict = statement_quality(
        [_income(revenue=400.0, cost_of_revenue=160.0, gross_profit=300.0)]
    )
    assert conflict["derived_candidates"] == []
    assert any(issue["code"] == "conflict" for issue in conflict["quality_issues"])


def test_statement_quality_never_derives_from_missing_or_zero_inputs() -> None:
    from onefinance.core.quality import statement_quality

    for row in (
        _income(revenue=None, cost_of_revenue=160.0),
        _income(revenue=400.0, cost_of_revenue=0.0),
        _income(revenue=0.0, gross_profit=6.0),
    ):
        assert statement_quality([row])["derived_candidates"] == []


@pytest.mark.parametrize(
    "bid,ask,expected",
    [
        (1.0, 1.2, ("two_sided", 1.1)),
        (0.0, 0.0, ("zero", None)),
        (None, None, ("zero", None)),
        (0.0, 1.2, ("one_sided", None)),
        (1.3, 1.2, ("crossed", None)),
    ],
)
def test_option_quote_quality(
    bid: float | None, ask: float | None, expected: tuple[str, float | None]
) -> None:
    from onefinance.core.models import option_quote_quality

    assert option_quote_quality(bid, ask) == expected


def test_reconcile_basic_eps_rounding_missing_inputs_and_losses() -> None:
    from onefinance.core.quality import statement_quality

    cases = [
        _income(net_income_common=0, weighted_avg_shares_basic=10, eps_basic=0.004),
        _income(net_income_common=-20, weighted_avg_shares_basic=10, eps_basic=-2),
        _income(net_income_common=21, weighted_avg_shares_basic=0, eps_basic=1),
        _income(net_income=42, weighted_avg_shares_basic=2, eps_basic=0),
        _income(net_income_common=2, weighted_avg_shares_basic=2, eps_basic=0),
    ]
    conflicts = [i for i in statement_quality(cases)["quality_issues"] if i["code"] == "conflict"]
    assert len(conflicts) == 1
    assert conflicts[0]["fields"][0] == "eps_basic"
    assert conflicts[0]["difference"] == -1
    assert conflicts[0]["tolerance"] == 0.005


def test_balance_check_needs_consolidated_equity() -> None:
    from onefinance.core.quality import statement_quality

    p = FMPProvider(api_key="test")
    item = {
        "date": "2025-12-31",
        "totalAssets": 100,
        "totalLiabilities": 60,
        "totalStockholdersEquity": 30,
    }
    rows = [
        p._normalise_balance({**item, "totalEquity": equity}, "ABC", datetime.now(UTC))
        for equity in (None, 40, 35)
    ]
    issues = statement_quality(rows)["quality_issues"]
    conflicts = [i for i in issues if i["code"] == "conflict"]
    assert len(conflicts) == 1
    assert conflicts[0]["fields"] == ["total_assets", "total_liabilities", "consolidated_equity"]
    assert conflicts[0]["expected"] == 95


def test_cash_reconciliation_signed_capex_and_missing_fx() -> None:
    from onefinance.core.quality import statement_quality

    row = FMPProvider(api_key="test")._normalise_cashflow(
        {
            "date": "2025-12-31",
            "cashAtBeginningOfPeriod": 10,
            "cashAtEndOfPeriod": 23,
            "operatingCashFlow": 20,
            "netCashProvidedByInvestingActivities": -7,
            "netCashProvidedByFinancingActivities": -1,
            "effectOfForexChangesOnCash": 1,
            "capitalExpenditure": -4,
            "freeCashFlow": 16,
            "dividendsPaid": 0,
        },
        "ABC",
        datetime.now(UTC),
    )
    assert row.cash_beginning == 10 and row.cash_ending == 23
    assert row.capital_expenditure == 4
    assert row.citations["capital_expenditure"].raw_value == -4
    outflow = row.model_copy(update={"source": "edgar", "capital_expenditure": 4})
    unknown_fx = row.model_copy(update={"fx_effect_on_cash": None, "cash_ending": 0})
    assert statement_quality([row, outflow, unknown_fx])["quality_issues"] == []
    bad = row.model_copy(update={"free_cash_flow": 19, "cash_ending": 10})
    result = statement_quality([bad])
    assert result["data_quality"] == "partial"
    assert {i["fields"][0]: i["expected"] for i in result["quality_issues"]} == {
        "free_cash_flow": 16,
        "cash_ending": 23,
    }
    assert bad.free_cash_flow == 19


def test_ratio_scale_and_raw_values() -> None:
    raw = {"enterpriseValue": 1.5, "roeTTM": 30}
    values = normalize_ratios("finnhub", raw)
    assert values["enterprise_value"] == 1_500_000
    assert values["return_on_equity"] == 0.3
    assert values["raw_values"] == {"enterprise_value": 1.5, "return_on_equity": 30}
    assert normalize_ratios("fmp", raw)["enterprise_value"] == 1.5


def test_statement_comparability_requires_currency_and_share_basis() -> None:
    provider = FMPProvider(api_key="test")
    now = datetime.now(UTC)
    raw = {"date": "2026-01-31", "revenue": 2, "eps": 1, "weightedAverageShsOut": 2}
    row = provider._normalise_income({**raw, "reportedCurrency": "USD"}, "ABC", now)
    other = provider._normalise_income({**raw, "reportedCurrency": "EUR"}, "ABC", now)
    assumed = provider._normalise_income(raw, "ABC", now)
    assert comparable_values([row, row], "revenue") == (2, 2)
    for second in (other, assumed):
        with pytest.raises(InsufficientDataError, match="currency"):
            comparable_values([row, second], "revenue")
    for field in ("eps_basic", "weighted_avg_shares_basic"):
        with pytest.raises(InsufficientDataError, match="split basis"):
            comparable_values([row, row], field)

        def tagged(basis: str) -> Any:
            ref = row.citations[field].model_copy(update={"split_basis": basis})
            return row.model_copy(update={"citations": {field: ref}})

        assert comparable_values([tagged("A"), tagged("A")], field) == (getattr(row, field),) * 2
        with pytest.raises(InsufficientDataError, match="split basis"):
            comparable_values([tagged("A"), tagged("B")], field)


def test_yahoo_statement_currency_and_signed_reversal() -> None:
    with patch("onefinance.providers.yfinance_provider.yf.Ticker") as ticker:
        ticker.return_value.info = {"currency": "USD", "financialCurrency": "JPY"}
        ticker.return_value.cashflow = pd.DataFrame(
            {
                pd.Timestamp("2025-03-31"): {
                    "Capital Expenditure": 4,
                    "Operating Cash Flow": 20,
                    "Free Cash Flow": 24,
                }
            }
        )
        row = YFinanceProvider().get_financials("ABC", "cashflow", "annual")[0]
    assert row.currency == "JPY" and row.currency_confirmed
    assert comparable_values([row], "capital_expenditure") == (-4,)
    assert row.citations["capital_expenditure"].raw_value == 4


def test_no_mixed_currency_cash_flow() -> None:
    from onefinance.core.models import CashFlow
    from onefinance.core.quality import statement_quality
    from onefinance.providers.finnhub import FinnhubProvider

    facts = [
        {
            "concept": "us-gaap_NetCashProvidedByUsedInOperatingActivities",
            "unit": "eur",
            "value": 50,
        },
        {
            "concept": "us-gaap_PaymentsToAcquirePropertyPlantAndEquipment",
            "unit": "usd",
            "value": 10,
        },
    ]
    entry = {"endDate": "2026-01-31", "report": {"cf": facts}}
    provider = FinnhubProvider(api_key="test")
    with patch.object(provider, "_get", return_value={"data": [entry]}):
        row = provider.get_financials("ABC", "cashflow", "annual")[0]
    assert isinstance(row, CashFlow)
    assert row.currency == "EUR" and row.free_cash_flow is None
    assert statement_quality([row])["quality_issues"][0]["code"] == "unit_mismatch"
