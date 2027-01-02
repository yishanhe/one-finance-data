"""Credit and debt cost (R089): market vs accounting, never substituted."""

from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest

from onefinance.core import credit_cost
from onefinance.core.credit_cost import (
    accounting_cost_rows,
    build_credit_debt_cost,
    parse_rating_mentions,
)
from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import SecFiling, TreasuryRate

NOW = datetime(2027, 1, 2, tzinfo=UTC)
ROOT = "https://www.sec.gov/Archives/edgar/data/37996/000003799626000001/"


def filing(form: str = "8-K", items: list[str] | None = None) -> SecFiling:
    return SecFiling(
        symbol="F",
        filing_date=date(2026, 3, 2),
        form_type=form,
        accession="0000037996-26-000001",
        cik="0000037996",
        items=items or ["8.01"],
        period_end=date(2026, 2, 27),
        url=ROOT + "doc.htm",
        source="edgar",
        fetched_at=NOW,
    )


def income(year: int, interest: float | None) -> SimpleNamespace:
    return SimpleNamespace(
        fiscal_date=date(year, 12, 31),
        fiscal_start=date(year, 1, 1),
        period_days=365,
        currency="USD",
        interest_expense=interest,
        source="edgar",
        filing_date=date(year + 1, 2, 1),
        fetched_at=NOW,
        citations={"interest_expense": SimpleNamespace(tag="InterestExpenseNonoperating")},
    )


def balance(
    year: int,
    *,
    total: float | None = None,
    ltd: float | None = None,
    stb: float | None = None,
    noncurrent: float | None = None,
    current_maturities: float | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        fiscal_date=date(year, 12, 31),
        currency="USD",
        total_debt=total,
        long_term_debt=ltd,
        short_term_borrowings=stb,
        noncurrent_debt=noncurrent,
        current_maturities=current_maturities,
    )


def test_accounting_cost_average_debt_and_basis() -> None:
    rows = accounting_cost_rows(
        [income(2025, 5.0), income(2024, 4.0)],
        [balance(2025, total=120.0), balance(2024, total=80.0), balance(2023, total=80.0)],
        [],
    )
    assert rows[0].average_debt == 100.0
    assert rows[0].accounting_cost_pct == 5.0
    assert rows[0].debt_basis == "total_debt"
    assert rows[0].interest_tag == "InterestExpenseNonoperating"
    assert rows[1].accounting_cost_pct == 5.0


def test_accounting_cost_basis_change_and_missing_interest_stay_null() -> None:
    rows = accounting_cost_rows(
        [income(2025, None)],
        [balance(2025, ltd=90.0, stb=10.0), balance(2024, total=80.0)],
        [],
    )
    assert rows[0].accounting_cost_pct is None
    assert rows[0].average_debt is None  # basis changed: not averaged
    assert "debt_basis_changed_between_period_ends" in rows[0].issues
    assert "interest_expense_untagged" in rows[0].issues


def test_accounting_cost_long_term_only_flags_scope() -> None:
    rows = accounting_cost_rows(
        [income(2025, 3.0)],
        [balance(2025, ltd=100.0), balance(2024, ltd=100.0)],
        [],
    )
    assert rows[0].accounting_cost_pct == 3.0
    assert "short_term_borrowings_untagged_may_be_excluded" in rows[0].issues


RATING_8K = (
    "Item 8.01 Other Events. On February 27, 2026, Moody's Investors "
    "Service downgraded the Company's long-term issuer rating to Ba1 "
    "from Baa3, with a negative outlook. S&P Global Ratings affirmed "
    "its BBB- issuer credit rating with a stable outlook."
)


def test_parse_rating_mentions_keeps_agencies_apart() -> None:
    events = parse_rating_mentions(filing(), RATING_8K)
    by_agency = {e.agency: e for e in events}
    assert by_agency["Moody's Investors Service"].rating == "Ba1"
    assert by_agency["Moody's Investors Service"].outlook == "negative"
    assert by_agency["Moody's Investors Service"].action == "downgraded"
    assert by_agency["S&P Global Ratings"].rating == "BBB-"
    assert by_agency["S&P Global Ratings"].outlook == "stable"
    assert all(e.excerpt and e.accession for e in events)


def test_parse_rating_mention_without_rating_stays_null() -> None:
    events = parse_rating_mentions(
        filing(), "Fitch Ratings placed the Company's ratings on review."
    )
    assert len(events) == 1
    assert events[0].rating is None
    assert events[0].outlook is None


class FakeClient:
    def __init__(self) -> None:
        self.macro_codes: list[str] = []

    def get_macro_series(self, code: str, **kwargs: Any) -> SimpleNamespace:
        self.macro_codes.append(code)
        base = 1.0 if not code.endswith("EY") else 6.0
        observations = [
            SimpleNamespace(period=date(2026, 12, 30), value=base),
            SimpleNamespace(period=date(2026, 11, 30), value=base - 0.1),
            SimpleNamespace(period=date(2026, 10, 1), value=base - 0.2),
        ]
        return SimpleNamespace(observations=observations)

    def get_financials(self, symbol: str, statement: str, period: str, **kw: Any) -> list[Any]:
        if statement == "income":
            return [income(2025, 5.0)]
        if statement == "balance":
            return [balance(2025, total=120.0), balance(2024, total=80.0)]
        return [
            SimpleNamespace(
                fiscal_date=date(2025, 12, 31),
                cash_interest_paid_excluding_capitalized=4.5,
            )
        ]

    def get_sec_filing_history(self, symbol: str, **kw: Any) -> SimpleNamespace:
        return SimpleNamespace(filings=[filing()], coverage=None)

    def get_treasury_rates(self, start: date, end: date, **kw: Any) -> list[TreasuryRate]:
        return [
            TreasuryRate(
                date=date(2026, 12, 29),
                year_5=4.0,
                year_10=4.5,
                source="treasury",
                fetched_at=NOW,
            )
        ]


def test_build_separates_market_accounting_and_caller(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        credit_cost,
        "document",
        lambda client, f, url, no_cache: SimpleNamespace(text=RATING_8K),
    )
    result = build_credit_debt_cost(
        cast(Any, FakeClient()),
        "F",
        buckets=("IG", "BBB"),
        inputs={
            "ratings": [
                {
                    "agency": "Fitch Ratings",
                    "rating": "BBB",
                    "outlook": "stable",
                    "rating_date": "2026-01-15",
                    "scale": "long-term issuer",
                    "source": "caller file",
                },
                {
                    "agency": "Fitch Ratings",
                    "rating": "BBB-",
                    "outlook": "negative",
                    "rating_date": "2026-06-15",
                    "scale": "long-term issuer",
                    "source": "caller file",
                },
            ],
            "bond_trades": [
                {
                    "trade_date": "2026-12-30",
                    "cusip": "345370CR0",
                    "maturity_date": "2031-12-30",
                    "coupon_pct": 5.5,
                    "price": 98.0,
                    "yield_pct": 5.9,
                    "spread_bp_stated": 250.0,
                    "source": "caller blotter",
                }
            ],
        },
    )
    proxies = {p.bucket: p for p in result.market_cost.index_proxies}
    assert proxies["IG"].oas_pct == 1.0
    assert proxies["IG"].oas_bp == 100.0
    assert proxies["IG"].effective_yield_pct == 6.0
    assert proxies["IG"].issuer_specific is False
    assert proxies["IG"].license == "copyrighted_source"
    assert proxies["IG"].oas_change_30d_bp == 10.0
    # Issuer yield comes only from the caller trade, never the index.
    assert result.market_cost.issuer_market_yield_pct == 5.9
    trade = result.market_cost.bond_trades[0]
    assert trade.treasury_basis == "published_nearest_tenor"
    assert trade.treasury_tenor_years == 5.0
    assert trade.spread_bp_computed == 190.0
    assert trade.spread_conflict is True  # stated 250 kept separate
    assert result.accounting_cost[0].accounting_cost_pct == 5.0
    assert result.accounting_cost[0].cash_interest_paid_excluding_capitalized == 4.5
    assert result.market_cost.matched_bucket == "BBB"
    fitch = [e for e in result.ratings_timeline if e.agency == "Fitch Ratings"]
    assert fitch[0].change_vs_prior == "rating BBB -> BBB-; outlook stable -> negative"
    assert len(result.caller_ratings) == 2
    assert result.coverage.documents_parsed == 1


def test_build_no_caller_trade_issuer_yield_null_with_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        credit_cost,
        "document",
        lambda client, f, url, no_cache: SimpleNamespace(text="No rating wording."),
    )
    result = build_credit_debt_cost(cast(Any, FakeClient()), "F", buckets=("HY",))
    assert result.market_cost.issuer_market_yield_pct is None
    assert result.market_cost.issuer_market_yield_reason is not None
    assert "not" in result.market_cost.issuer_market_yield_reason
    assert result.market_cost.index_proxies[0].oas_pct == 1.0


def test_build_rejects_unknown_bucket_and_bad_inputs() -> None:
    with pytest.raises(InvalidArgumentError):
        build_credit_debt_cost(cast(Any, FakeClient()), "F", buckets=("ZZZ",))
    with pytest.raises(InvalidArgumentError):
        build_credit_debt_cost(
            cast(Any, FakeClient()),
            "F",
            inputs={
                "bond_trades": [{"trade_date": "2026-01-01", "source": "x", "yield_pct": 500.0}]
            },
        )


def test_build_as_of_excludes_later_caller_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        credit_cost,
        "document",
        lambda client, f, url, no_cache: SimpleNamespace(text=""),
    )
    result = build_credit_debt_cost(
        cast(Any, FakeClient()),
        "F",
        as_of=date(2026, 6, 30),
        buckets=("IG",),
        inputs={
            "ratings": [
                {
                    "agency": "Fitch Ratings",
                    "rating": "BBB",
                    "rating_date": "2026-12-01",
                    "source": "caller",
                }
            ]
        },
    )
    assert result.caller_ratings == []
    assert result.coverage.excluded_after_as_of >= 1
