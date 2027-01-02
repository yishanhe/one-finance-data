"""Fiscal-year debt evidence and overlapping balance-sheet components."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

import pytest

from onefinance.core.models import BalanceSheet, StatementCitation
from onefinance.core.roic_debt import resolve_balance_debt, resolve_roic_debt

NOW = datetime(2026, 11, 10, tzinfo=UTC)
FY_START, OPEN_END, CLOSE_END = date(2025, 1, 1), date(2024, 12, 31), date(2025, 12, 31)


def _sheet(
    values: dict[str, float | None],
    *,
    symbol: str = "ABC",
    fiscal_date: date = CLOSE_END,
    currency: str = "USD",
    currency_confirmed: bool = True,
    period_kind: str = "instant",
    accession: str | None = "0000000001-26-000001",
    cik: str | None = "0000000001",
    form: str | None = "10-K",
    cite_overrides: dict[str, dict[str, Any]] | None = None,
    drop_citations: tuple[str, ...] = (),
) -> BalanceSheet:
    refs: dict[str, StatementCitation] = {}
    overrides = cite_overrides or {}
    for key, val in values.items():
        if key in drop_citations or (val is None and key not in overrides):
            continue
        meta: dict[str, Any] = dict(
            unit=currency,
            end=fiscal_date,
            accession=accession,
            cik=cik,
            form=form,
            source_field=key,
        )
        meta.update(overrides.get(key, {}))
        refs[key] = StatementCitation(**meta)
    return BalanceSheet(
        symbol=symbol,
        period=f"{fiscal_date.year}-FY",
        fiscal_date=fiscal_date,
        period_kind=period_kind,
        total_assets=1000.0,
        total_liabilities=400.0,
        total_equity=600.0,
        cash_and_equivalents=100.0,
        total_debt=values.get("total_debt"),
        currency=currency,
        currency_confirmed=currency_confirmed,
        source="edgar",
        fetched_at=NOW,
        citations=refs,
        **{k: v for k, v in values.items() if k != "total_debt"},
    )


@pytest.mark.parametrize(
    ("values", "sheet_kw", "exp_value", "exp_basis", "exp_formula"),
    [
        ({"total_debt": 100.0}, {}, 100.0, "reported", "total_debt"),
        ({"total_debt": 0.0}, {}, 0.0, "reported", "total_debt"),
        ({"total_debt": 100.0}, {"accession": None, "cik": None}, 100.0, "reported", "total_debt"),
        (
            {"current_debt": 25.0, "noncurrent_debt": 75.0},
            {},
            100.0,
            "derived",
            "current_debt + noncurrent_debt",
        ),
        (
            {"short_term_borrowings": 20.0, "long_term_debt": 80.0},
            {},
            100.0,
            "derived",
            "short_term_borrowings + long_term_debt",
        ),
        (
            {"short_term_borrowings": 20.0, "current_maturities": 10.0, "noncurrent_debt": 70.0},
            {},
            100.0,
            "derived",
            "short_term_borrowings + current_maturities + noncurrent_debt",
        ),
        (
            {"total_debt": 100.0, "current_debt": 30.0, "noncurrent_debt": 70.2},
            {},
            100.0,
            "reported",
            "total_debt",
        ),
        (
            {
                "current_debt": 30.0,
                "noncurrent_debt": 70.0,
                "short_term_borrowings": 20.0,
                "long_term_debt": 80.2,
            },
            {},
            100.0,
            "derived",
            "current_debt + noncurrent_debt",
        ),
    ],
)
def test_complete_debt_paths(
    values: dict[str, float | None],
    sheet_kw: dict[str, Any],
    exp_value: float,
    exp_basis: str,
    exp_formula: str,
) -> None:
    res = resolve_balance_debt(_sheet(values, **sheet_kw))
    assert (res.status, res.value, res.basis, res.formula, res.exclusion) == (
        "complete",
        exp_value,
        exp_basis,
        exp_formula,
        None,
    )


@pytest.mark.parametrize(
    ("values", "expected_relation"),
    [
        (
            {"total_debt": 100.0, "current_debt": 30.0, "noncurrent_debt": 80.0},
            "total_debt == current_debt + noncurrent_debt",
        ),
        (
            {"long_term_debt": 90.0, "current_maturities": 10.0, "noncurrent_debt": 70.0},
            "long_term_debt == current_maturities + noncurrent_debt",
        ),
        (
            {
                "current_debt": 30.0,
                "noncurrent_debt": 70.0,
                "short_term_borrowings": 20.0,
                "long_term_debt": 90.0,
            },
            "current_debt + noncurrent_debt == short_term_borrowings + long_term_debt",
        ),
        (
            {"short_term_borrowings": 10.0, "commercial_paper": 15.0},
            "commercial_paper <= short_term_borrowings",
        ),
        (
            {"total_debt": 100.0, "commercial_paper": 25.0, "long_term_debt": 80.0},
            "commercial_paper + long_term_debt <= total_debt",
        ),
        (
            {"current_debt": 20.0, "commercial_paper": 15.0, "current_maturities": 10.0},
            "commercial_paper + current_maturities <= current_debt",
        ),
        ({"long_term_debt": 50.0, "noncurrent_debt": 60.0}, "noncurrent_debt <= long_term_debt"),
        (
            {"current_debt": 10.0, "noncurrent_debt": 70.0, "long_term_debt": 90.0},
            "long_term_debt <= current_debt + noncurrent_debt",
        ),
    ],
)
def test_conflicts_and_subset_violations(
    values: dict[str, float | None], expected_relation: str
) -> None:
    res = resolve_balance_debt(_sheet(values))
    assert res.status == "conflict" and res.value is None
    assert expected_relation in {c.relation for c in res.conflicts}


@pytest.mark.parametrize(
    ("values", "exp_missing", "exp_exclusion"),
    [
        (
            {
                "commercial_paper": 5.0,
                "long_term_debt": 90.0,
                "current_maturities": 10.0,
                "noncurrent_debt": 80.0,
            },
            ("short_term_borrowings",),
            "commercial_paper_without_short_term_borrowings",
        ),
        (
            {"long_term_debt": 90.0, "current_maturities": 10.0, "noncurrent_debt": 80.0},
            ("short_term_borrowings",),
            "missing_short_term_borrowings",
        ),
        (
            {"current_debt": 30.0, "long_term_debt": 90.0},
            ("noncurrent_debt", "short_term_borrowings"),
            "overlapping_current_and_long_term_debt",
        ),
        (
            {"current_debt": 30.0, "long_term_debt": 90.0, "current_maturities": 10.0},
            ("noncurrent_debt", "short_term_borrowings"),
            "overlapping_current_and_long_term_debt",
        ),
        ({"current_debt": 30.0}, ("noncurrent_debt",), "missing_noncurrent_debt"),
        (
            {"short_term_borrowings": 10.0, "noncurrent_debt": 80.0},
            ("current_maturities",),
            "missing_current_maturities",
        ),
        ({"short_term_borrowings": 10.0}, ("long_term_debt",), "missing_long_term_debt"),
        ({"noncurrent_debt": 80.0}, ("current_debt",), "missing_current_debt"),
        (
            {"commercial_paper": 5.0},
            ("short_term_borrowings", "long_term_debt"),
            "commercial_paper_only",
        ),
        ({}, ("total_debt",), "no_debt_facts_reported"),
    ],
)
def test_incomplete_and_overlapping_cases(
    values: dict[str, float | None], exp_missing: tuple[str, ...], exp_exclusion: str
) -> None:
    res = resolve_balance_debt(_sheet(values))
    assert (res.status, res.value, res.missing, res.exclusion) == (
        "incomplete",
        None,
        exp_missing,
        exp_exclusion,
    )


@pytest.mark.parametrize(
    ("sheet", "kwargs", "exp_status", "exp_exclusion"),
    [
        (None, {}, "missing", "missing_balance_sheet"),
        (
            _sheet({"total_debt": 10.0}, period_kind="annual"),
            {},
            "invalid",
            "non_instant_balance_sheet",
        ),
        (
            _sheet({"total_debt": 10.0}, currency_confirmed=False),
            {},
            "invalid",
            "unconfirmed_currency",
        ),
        (
            _sheet({"total_debt": 10.0}, symbol="XYZ"),
            {"expected_symbol": "ABC"},
            "invalid",
            "mismatched_symbol",
        ),
        (
            _sheet({"total_debt": 10.0}, currency="EUR"),
            {"expected_currency": "USD"},
            "invalid",
            "mismatched_currency",
        ),
        (
            _sheet({"total_debt": 10.0}, fiscal_date=OPEN_END),
            {"expected_date": CLOSE_END},
            "invalid",
            "mismatched_balance_date",
        ),
        (
            _sheet({"total_debt": 10.0}, drop_citations=("total_debt",)),
            {},
            "invalid",
            "invalid_debt_component:total_debt:missing_citation",
        ),
        (
            _sheet({"total_debt": 10.0}, cite_overrides={"total_debt": {"end": OPEN_END}}),
            {},
            "invalid",
            "invalid_debt_component:total_debt:mismatched_fact_date",
        ),
        (
            _sheet({"total_debt": 10.0}, cite_overrides={"total_debt": {"start": FY_START}}),
            {},
            "invalid",
            "invalid_debt_component:total_debt:duration_fact_on_balance_sheet",
        ),
        (
            _sheet({"total_debt": 10.0}, cite_overrides={"total_debt": {"unit": "EUR"}}),
            {},
            "invalid",
            "invalid_debt_component:total_debt:unit_mismatch",
        ),
        (
            _sheet({"total_debt": -5.0}),
            {},
            "invalid",
            "invalid_debt_component:total_debt:negative_debt_value",
        ),
        (
            _sheet({"short_term_borrowings": 10.0, "long_term_debt": 80.0}, accession=None),
            {},
            "invalid",
            "unverified_filing_context",
        ),
        (
            _sheet({"short_term_borrowings": 10.0, "long_term_debt": 80.0}, cik=None),
            {},
            "invalid",
            "unverified_filing_context",
        ),
        (
            _sheet(
                {"short_term_borrowings": 10.0, "long_term_debt": 80.0},
                cite_overrides={"short_term_borrowings": {"accession": "other-acc"}},
            ),
            {},
            "invalid",
            "mixed_debt_context",
        ),
        (
            _sheet(
                {"short_term_borrowings": 10.0, "long_term_debt": 80.0},
                cite_overrides={"short_term_borrowings": {"cik": "9999999999"}},
            ),
            {},
            "invalid",
            "mixed_debt_context",
        ),
        (
            _sheet(
                {"short_term_borrowings": 10.0, "long_term_debt": 80.0},
                cite_overrides={"short_term_borrowings": {"form": "10-K/A"}},
            ),
            {},
            "invalid",
            "mixed_debt_context",
        ),
    ],
)
def test_context_and_invalid_inputs(
    sheet: BalanceSheet | None, kwargs: dict[str, Any], exp_status: str, exp_exclusion: str
) -> None:
    res = resolve_balance_debt(sheet, **kwargs)
    assert (res.status, res.value, res.exclusion) == (exp_status, None, exp_exclusion)


def test_cross_filing_warning_and_roic_pairs() -> None:
    partial = _sheet(
        {
            "commercial_paper": 0.0,
            "long_term_debt": 43.0,
            "current_maturities": 3.0,
            "noncurrent_debt": 40.0,
        },
        cite_overrides={"commercial_paper": {"accession": "prior-10k"}},
    )
    res = resolve_balance_debt(partial)
    assert res.exclusion == "commercial_paper_without_short_term_borrowings"
    assert any(w.startswith("mixed_filing_accession:") for w in res.warnings)

    open_ok = _sheet({"total_debt": 50.0}, fiscal_date=OPEN_END)
    close_ok = _sheet({"current_debt": 20.0, "noncurrent_debt": 40.0}, fiscal_date=CLOSE_END)
    both = resolve_roic_debt(
        open_ok,
        close_ok,
        fiscal_start=FY_START,
        fiscal_date=CLOSE_END,
        symbol="ABC",
        currency="USD",
    )
    assert both.complete and both.missing_sides == () and both.exclusion is None

    open_gap = _sheet({"commercial_paper": 5.0, "long_term_debt": 50.0}, fiscal_date=OPEN_END)
    one = resolve_roic_debt(
        open_gap,
        close_ok,
        fiscal_start=FY_START,
        fiscal_date=CLOSE_END,
        symbol="ABC",
        currency="USD",
    )
    assert not one.complete and one.missing_sides == ("opening",)
    assert one.exclusion == "opening_debt:commercial_paper_without_short_term_borrowings"

    close_gap = _sheet({"long_term_debt": 40.0}, fiscal_date=CLOSE_END)
    neither = resolve_roic_debt(
        open_gap,
        close_gap,
        fiscal_start=FY_START,
        fiscal_date=CLOSE_END,
        symbol="ABC",
        currency="USD",
    )
    assert not neither.complete and neither.missing_sides == ("opening", "closing")
    assert neither.exclusion == (
        "opening_debt:commercial_paper_without_short_term_borrowings;"
        "closing_debt:missing_short_term_borrowings"
    )
