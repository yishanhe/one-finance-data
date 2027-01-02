"""Buyer candidates (R097): sector fit, capacity, verified priors."""

from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest

from onefinance.core.buyer_candidates import build_buyer_candidates
from onefinance.core.errors import InvalidArgumentError, NotSupportedError
from onefinance.core.models import BalanceSheet, CashFlow, CompanyInfo, IncomeStatement

NOW = datetime(2027, 1, 2, tzinfo=UTC)


def info(symbol: str, sector: str, industry: str, mcap: float) -> CompanyInfo:
    return CompanyInfo(
        symbol=symbol,
        name=f"{symbol} Inc",
        sector=sector,
        industry=industry,
        market_cap=mcap,
        source="fake",
        fetched_at=NOW,
    )


def income(symbol: str, operating_income: float) -> IncomeStatement:
    return IncomeStatement(
        symbol=symbol,
        period="ltm",
        revenue=100e9,
        cost_of_revenue=None,
        gross_profit=None,
        operating_income=operating_income,
        net_income=None,
        eps_basic=None,
        eps_diluted=None,
        currency="USD",
        source="edgar",
        fetched_at=NOW,
        fiscal_date=date(2026, 9, 30),
        period_kind="ltm",
    )


def cashflow(symbol: str, dna: float) -> CashFlow:
    return CashFlow(
        symbol=symbol,
        period="ltm",
        operating_cash_flow=None,
        capital_expenditure=None,
        free_cash_flow=None,
        dividends_paid=None,
        currency="USD",
        source="edgar",
        fetched_at=NOW,
        fiscal_date=date(2026, 9, 30),
        depreciation_and_amortization=dna,
    )


def balance(symbol: str, cash: float, debt: float) -> BalanceSheet:
    return BalanceSheet(
        symbol=symbol,
        period="2026-Q3",
        total_assets=None,
        total_liabilities=None,
        total_equity=None,
        cash_and_equivalents=cash,
        total_debt=debt,
        currency="USD",
        source="edgar",
        fetched_at=NOW,
        fiscal_date=date(2026, 9, 30),
    )


class FakeClient:
    """KR-like: same industry, capacity, one closed deal. AMZN-like:
    adjacent, huge capacity, no verified record. TINY: missing data."""

    def get_info(self, symbol: str, **kw: Any) -> CompanyInfo:
        data = {
            "ACI": ("Consumer Defensive", "Grocery Stores", 5e9),
            "KR": ("Consumer Defensive", "Grocery Stores", 40e9),
            "WMT": ("Consumer Defensive", "Discount Stores", 900e9),
            "AMZN": ("Consumer Cyclical", "Specialty Retail", 2_900e9),
            "TINY": ("Consumer Defensive", "Grocery Stores", 1e8),
        }
        sector, industry, mcap = data[symbol]
        return info(symbol, sector, industry, mcap)

    def get_peers(self, symbol: str, **kw: Any) -> list[Any]:
        raise NotSupportedError("fmp", "peers")

    def get_enterprise_value(self, symbol: str, **kw: Any) -> Any:
        return SimpleNamespace(equity_value=5e9, equity_source="fake", fetched_at=NOW)

    def get_financials(self, symbol: str, statement: str, period: str, **kw: Any) -> list[Any]:
        if symbol == "TINY":
            return []
        if statement == "income":
            return [income(symbol, 4e9 if symbol == "KR" else 30e9)]
        if statement == "cashflow":
            return [cashflow(symbol, 1e9)]
        if statement == "balance":
            return [balance(symbol, 1e9, 16e9)] if symbol == "KR" else [balance(symbol, 80e9, 60e9)]
        raise AssertionError(statement)

    def get_public_deal_events(self, symbol: str, **kw: Any) -> Any:
        assert isinstance(kw.get("since"), str)  # client API takes ISO dates
        deals = []
        if symbol == "KR":
            deals = [
                SimpleNamespace(
                    buyer="registrant (KR)",
                    counterparty="Harris Teeter",
                    status="closed",
                    announced_date=date(2013, 7, 9),
                    closed_date=date(2014, 1, 28),
                    steps=[SimpleNamespace(kind="closed", accession="0001")],
                ),
                SimpleNamespace(
                    buyer="Kroger",
                    counterparty="Albertsons",
                    status="terminated",
                    announced_date=date(2022, 10, 14),
                    closed_date=None,
                    steps=[],
                ),
            ]
        return SimpleNamespace(deals=deals, fetched_at=NOW)


INPUTS = {
    "candidates": [
        {"symbol": "KR", "source": "disclosed_peer", "source_detail": "filing peer group"},
        {"symbol": "WMT", "source": "disclosed_peer"},
        {
            "symbol": "AMZN",
            "source": "adjacent",
            "segment_overlap": "caller: grocery delivery segment",
        },
        {"symbol": "TINY", "source": "caller"},
    ]
}


def build(inputs: dict[str, Any] = INPUTS, client: Any = None) -> Any:
    return build_buyer_candidates(cast(Any, client or FakeClient()), "ACI", inputs=inputs)


def test_ranking_components_and_reasons() -> None:
    result = build()
    by_symbol = {r.symbol: r for r in result.candidates}
    kr = by_symbol["KR"]
    assert kr.sector_fit.score == 100.0
    # EBITDA 5B, net debt 15B, headroom 4*5-15=5B, cash 1B -> 6B, 1.2x deal 5B
    assert kr.capacity_dollars == pytest.approx(6e9)
    assert kr.capacity_coverage == pytest.approx(1.2)
    assert kr.capacity.score == pytest.approx(60.0)
    assert kr.prior_acquisitions.score == 40.0  # one verified closed
    assert kr.acquisition_records[0].target_name == "Harris Teeter"
    assert kr.completeness == pytest.approx(1.0)
    assert any("filing peer group" in r for r in kr.reasons)

    amzn = by_symbol["AMZN"]
    assert amzn.sector_fit.score == 50.0  # different sector + segment evidence
    assert amzn.capacity.score == 100.0
    assert amzn.prior_acquisitions.score is None  # unverified, never zero
    assert "verified prior acquisition record" in amzn.missing_factors
    assert amzn.completeness == pytest.approx(0.8)

    wmt = by_symbol["WMT"]
    assert wmt.sector_fit.score == 60.0

    assert result.candidates[0].rank == 1
    assert [r.rank for r in result.candidates if r.rank] == [1, 2, 3, 4]
    assert result.target.deal_size == 5e9
    assert "assumption" in result.target.deal_size_basis
    assert result.coverage.disclosed_peers_error is not None
    assert any("screening aid" in limit for limit in result.limitations)


def test_missing_data_component_is_null_not_zero() -> None:
    tiny = {r.symbol: r for r in build().candidates}["TINY"]
    assert tiny.capacity.score is None
    assert tiny.capacity_dollars is None
    assert any("balance sheet" in m or "EBITDA" in m for m in tiny.missing_factors)
    assert tiny.composite_score is not None  # sector fit only, renormalised
    assert tiny.completeness == pytest.approx(0.4)


def test_caller_weights_and_deal_size_are_used_and_disclosed() -> None:
    result = build(
        {
            **INPUTS,
            "weights": {"sector_fit": 1.0, "capacity": 0.0, "prior_acquisitions": 0.0},
            "deal_size": {"equity_value": 20e9, "source": "caller assumption"},
            "max_leverage": 3.0,
        }
    )
    assert result.coverage.weights_used["sector_fit"] == pytest.approx(1.0)
    assert result.coverage.max_leverage == 3.0
    assert result.target.deal_size == 20e9
    kr = {r.symbol: r for r in result.candidates}["KR"]
    assert kr.composite_score == pytest.approx(100.0)  # sector fit only
    assert kr.capacity_coverage == pytest.approx((1e9 + max(0.0, 3 * 5e9 - 15e9)) / 20e9)


def test_caller_prior_acquisitions_count_as_verified() -> None:
    result = build(
        {
            "candidates": [
                {
                    "symbol": "AMZN",
                    "source": "adjacent",
                    "prior_acquisitions": [
                        {
                            "target_name": "Whole Foods",
                            "announced_date": "2017-06-16",
                            "status": "closed",
                            "source": "caller: 8-K",
                        },
                        {
                            "target_name": "One Medical",
                            "announced_date": "2022-07-21",
                            "status": "closed",
                            "source": "caller: 8-K",
                        },
                    ],
                }
            ],
            "include_disclosed_peers": False,
        }
    )
    row = result.candidates[0]
    assert row.prior_acquisitions.score == pytest.approx(60.0)  # 40 + 20
    assert len(row.acquisition_records) == 2


def test_no_candidates_and_bad_weights_raise() -> None:
    with pytest.raises(InvalidArgumentError):
        build({"candidates": []})
    with pytest.raises(InvalidArgumentError):
        build({**INPUTS, "weights": {"sector_fit": 0, "capacity": 0, "prior_acquisitions": 0}})
