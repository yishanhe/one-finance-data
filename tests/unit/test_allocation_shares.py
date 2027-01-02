"""Quarterly share count reconciliation across filings."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from onefinance._clock import use_clock
from onefinance.cache.manager import expected_sessions
from onefinance.core.action_history import ActionHistory, ActionPoint
from onefinance.core.allocation import allocation_period
from onefinance.core.errors import ProviderError
from onefinance.core.models import BalanceSheet, IncomeStatement, StatementCell, StatementCitation
from onefinance.core.trends import trend_period
from tests.unit.test_clock import FixedClock
from tests.unit.test_comps import row_fixture
from tests.unit.test_research import research_client
from tests.unit.test_valuation import SHEET

_CIK = "0000001234"
_NOW = datetime(2026, 2, 10, 22, 0, tzinfo=UTC)
_CLOCK = FixedClock(instant=_NOW)
_OUT, _ISS = "shares_outstanding_end", "shares_issued_end"
_OUT_TAG, _ISS_TAG = "CommonStockSharesOutstanding", "CommonStockSharesIssued"
_FY23, _FY24, _Q1, _Q2, _Q3, _FY25 = (
    f"0000001234-{y}-00000{i}" for y, i in [(24, 1), (25, 1), (25, 2), (25, 3), (25, 4), (26, 1)]
)
_FY24A, _Q1A, _Q2A = "0000001234-25-000011", "0000001234-25-000012", "0000001234-25-000013"
_D23, _D24, _DQ1, _DQ2, _DQ3, _D25 = (
    date(2023, 12, 31),
    date(2024, 12, 31),
    date(2025, 3, 31),
    date(2025, 6, 30),
    date(2025, 9, 30),
    date(2025, 12, 31),
)
_F23, _F24, _FQ1, _FQ2, _FQ3, _F25 = (
    date(2024, 2, 1),
    date(2025, 2, 3),
    date(2025, 5, 1),
    date(2025, 8, 1),
    date(2025, 11, 3),
    date(2026, 2, 2),
)
_SPLIT = date(2025, 6, 10)


def _cell(displayed: str, multiplier: int = 1_000_000) -> StatementCell:
    return StatementCell(
        table=0,
        row=0,
        column=0,
        headers=["Shares"],
        displayed=displayed,
        unit_label="millions",
        multiplier=multiplier,
    )


def _ref(
    end: date,
    acc: str,
    filed: date,
    val: float,
    *,
    form: str = "10-Q",
    cik: str = _CIK,
    unit: str = "shares",
    field: str = _OUT_TAG,
    cell: StatementCell | None = None,
) -> StatementCitation:
    url = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc.replace('-', '')}/{acc}.html"
    return StatementCitation(
        end=end,
        cik=cik,
        source_field=field,
        tag=f"us-gaap:{field}",
        unit=unit,
        form=form,
        filed=filed,
        accession=acc,
        split_basis=acc,
        raw_value=val,
        url=url,
        cell=cell,
    )


def _sheet(
    end: date,
    out: list[StatementCitation],
    *,
    iss: list[StatementCitation] | None = None,
    symbol: str = "ABC",
    with_vintages: bool = True,
) -> BalanceSheet:
    cits = ({_OUT: out[-1]} if out else {}) | ({_ISS: iss[-1]} if iss else {})
    vints = (({_OUT: out} if out else {}) | ({_ISS: iss} if iss else {})) if with_vintages else {}
    return SHEET.model_copy(
        update=dict(
            symbol=symbol,
            source="edgar",
            fiscal_date=end,
            period_kind="instant",
            shares_outstanding_end=out[-1].raw_value if out else None,
            shares_issued_end=iss[-1].raw_value if iss else None,
            citations=cits,
            vintages=vints,
        )
    )


def _inc(start: date, end: date, *, quarterly: bool, symbol: str = "ABC") -> IncomeStatement:
    return (
        row_fixture()
        .income[0]
        .model_copy(
            update=dict(
                symbol=symbol,
                source="edgar",
                period_kind="quarterly" if quarterly else "annual",
                fiscal_start=start,
                fiscal_date=end,
                revenue=100.0,
                citations={"revenue": StatementCitation(start=start, end=end, unit="USD")},
                fetched_at=_NOW,
            )
        )
    )


def _hist(
    start: date,
    end: date,
    *,
    splits: list[tuple[date, float]] | None = None,
    split_coverage: str | None = None,
    dividend_coverage: str = "none_reported",
    issues: list[str] | None = None,
    stale: bool = False,
    through: date | None | str = "__end__",
    missing: list[date] | None = None,
) -> ActionHistory:
    days = expected_sessions("ABC", start, end) or []
    events = [
        ActionPoint(
            ex_session=d, kind="split", value=r, unit="new_shares_per_old_share", fetched_at=_NOW
        )
        for d, r in (splits or [])
    ]
    eff = end if through == "__end__" else through
    assert eff is None or isinstance(eff, date)
    return ActionHistory(
        symbol="ABC",
        start=start,
        end=end,
        sessions=len(days),
        observed_sessions=len(days) - len(missing or []),
        through=eff,
        stale=stale,
        split_coverage=split_coverage or ("events" if events else "none_reported"),
        dividend_coverage=dividend_coverage,
        issues=list(issues or []),
        missing_sessions=list(missing or []),
        events=events,
        fetched_at=_NOW,
        latest_fetch=_NOW,
    )


def _fy25() -> tuple[list[IncomeStatement], list[IncomeStatement], dict[date, BalanceSheet]]:
    annual = [_inc(date(2025, 1, 1), _D25, quarterly=False)]
    quarters = [
        _inc(s, e, quarterly=True)
        for s, e in [
            (date(2025, 10, 1), _D25),
            (date(2025, 7, 1), _DQ3),
            (date(2025, 4, 1), _DQ2),
            (date(2025, 1, 1), _DQ1),
        ]
    ]
    sheets = {
        _D24: _sheet(
            _D24,
            [
                _ref(_D24, _FY24, _F24, 100.0, form="10-K"),
                _ref(_D24, _FY25, _F25, 400.0, form="10-K"),
            ],
            iss=[
                _ref(_D24, _FY24, _F24, 110.0, form="10-K", field=_ISS_TAG),
                _ref(_D24, _FY25, _F25, 440.0, form="10-K", field=_ISS_TAG),
            ],
        ),
        _DQ1: _sheet(
            _DQ1, [_ref(_DQ1, _Q1, _FQ1, 99.0)], iss=[_ref(_DQ1, _Q1, _FQ1, 110.0, field=_ISS_TAG)]
        ),
        _DQ2: _sheet(
            _DQ2, [_ref(_DQ2, _Q2, _FQ2, 392.0)], iss=[_ref(_DQ2, _Q2, _FQ2, 440.0, field=_ISS_TAG)]
        ),
        _DQ3: _sheet(
            _DQ3, [_ref(_DQ3, _Q3, _FQ3, 388.0)], iss=[_ref(_DQ3, _Q3, _FQ3, 440.0, field=_ISS_TAG)]
        ),
        _D25: _sheet(
            _D25,
            [_ref(_D25, _FY25, _F25, 384.0, form="10-K")],
            iss=[_ref(_D25, _FY25, _F25, 440.0, form="10-K", field=_ISS_TAG)],
        ),
    }
    return annual, quarters, sheets


def _wire(
    client: Any,
    annual: list[IncomeStatement],
    quarters: list[IncomeStatement],
    sheets: dict[date, BalanceSheet],
    action_fn: Any,
) -> None:
    client.get_financials = lambda s, k, p="annual", **_: (
        (annual if p == "annual" else quarters)
        if k == "income"
        else (list(sheets.values()) if k == "balance" and p == "annual" else [])
    )
    client.get_action_history = action_fn


def _eval_q2(
    sheets: dict[date, BalanceSheet], history: ActionHistory | None
) -> tuple[float | None, str | None]:
    q2 = _inc(date(2025, 4, 1), _DQ2, quarterly=True)
    res = allocation_period(trend_period([q2], {}, {}), q2, None, sheets, action_history=history)
    return res.metrics["net_share_change"], res.exclusions.get("net_share_change")


@use_clock(_CLOCK)
def test_four_quarters_reconciled_with_single_shared_fetch(tmp_path: Path) -> None:
    annual, quarters, sheets = _fy25()
    hist = _hist(date(2025, 1, 1), _F25, splits=[(_SPLIT, 4.0)])
    calls: list[tuple[str, str, str | None, bool]] = []

    def fetch(
        sym: str, start: str, end: str | None = None, no_cache: bool = False
    ) -> ActionHistory:
        calls.append((sym, start, end, no_cache))
        return hist

    with research_client(tmp_path) as client:
        _wire(client, annual, quarters, sheets, fetch)
        result = client.get_trends("ABC", limit=4, allocation=True)

    assert calls == [("ABC", "2025-01-01", "2026-02-02", False)]
    assert "yfinance" in result.sources and result.allocation is not None
    fy = next(p for p in result.allocation if p.period_kind == "annual")
    qs = [p for p in result.allocation if p.period_kind == "quarterly"]
    assert (
        fy.share_basis
        and fy.share_basis.method == "same_filing"
        and fy.metrics["net_share_change"] == -16.0
    )
    assert len(qs) == 4 and sum(p.metrics["net_share_change"] or 0.0 for p in qs) == -16.0
    assert all(
        p.share_basis
        and p.share_basis.method == "cross_filing_reconciled"
        and p.share_basis.reconciliation
        and p.share_basis.reconciliation.matched
        for p in qs
    )
    q2 = next(p for p in qs if p.fiscal_date == _DQ2)
    assert q2.share_basis and (
        q2.share_basis.opening_treasury_shares,
        q2.share_basis.closing_treasury_shares,
    ) == (11.0, 48.0)
    assert q2.share_basis.action_window == (date(2025, 4, 1), date(2025, 8, 1))
    assert {"opening_shares_issued", "closing_shares_issued"} <= q2.inputs.keys()


@use_clock(_CLOCK)
def test_same_filing_skips_fetch_and_rejects_contradictions(tmp_path: Path) -> None:
    def forbid(*_: Any, **__: Any) -> ActionHistory:
        raise AssertionError("unexpected action fetch")

    q2 = _inc(date(2025, 4, 1), _DQ2, quarterly=True)
    clean = {
        _DQ1: _sheet(_DQ1, [_ref(_DQ1, _Q2, _FQ2, 396.0)]),
        _DQ2: _sheet(_DQ2, [_ref(_DQ2, _Q2, _FQ2, 392.0)]),
    }
    with research_client(tmp_path) as client:
        _wire(client, [], [q2], clean, forbid)
        res = client.get_trends("ABC", limit=1, allocation=True)
    assert res.allocation and res.allocation[0].metrics["net_share_change"] == -4.0
    assert res.allocation[0].share_basis and res.allocation[0].share_basis.method == "same_filing"

    cases = [
        (
            "ABC",
            _sheet(
                _DQ1,
                [_ref(_DQ1, _Q2, _FQ2, 396.0)],
                iss=[_ref(_DQ1, _Q2, _FQ2, 300.0, field=_ISS_TAG)],
            ),
            _sheet(_DQ2, [_ref(_DQ2, _Q2, _FQ2, 392.0)]),
            "inconsistent_treasury_shares",
        ),
        (
            "ABC",
            _sheet(
                _DQ1,
                [_ref(_DQ1, _Q2, _FQ2, 396.0)],
                iss=[_ref(_DQ1, _Q2, _FQ2, 410.0, field=_ISS_TAG)],
            ),
            _sheet(_DQ2, [_ref(_DQ2, _Q2, _FQ2, 392.0)]),
            "inconsistent_treasury_shares",
        ),
        (
            "ABC",
            _sheet(_DQ1, [_ref(_DQ1, _Q1, _FQ1, 99.0), _ref(_DQ1, _Q2, _FQ2, 396.0)]),
            _sheet(_DQ2, [_ref(_DQ2, _Q2, _FQ2, 392.0), _ref(_DQ2, _Q2, _FQ2, 150.0)]),
            "ambiguous_share_class",
        ),
        (
            "ABC",
            _sheet(_DQ1, [_ref(_DQ1, _Q2, _FQ1, 396.0)]),
            _sheet(_DQ2, [_ref(_DQ2, _Q2, _FQ2, 392.0)]),
            "inconsistent_same_filing_shares",
        ),
        (
            "BRK-B",
            _sheet(_DQ1, [_ref(_DQ1, _Q2, _FQ2, 396.0)], symbol="BRK-B"),
            _sheet(_DQ2, [_ref(_DQ2, _Q2, _FQ2, 392.0)], symbol="BRK-B"),
            "unverified_share_class_equivalence",
        ),
    ]
    for sym, open_s, close_s, expected in cases:
        for quarterly in (True, False):
            inc = _inc(date(2025, 4, 1), _DQ2, quarterly=quarterly, symbol=sym)
            out = allocation_period(
                trend_period([inc], {}, {}), inc, None, {_DQ1: open_s, _DQ2: close_s}
            )
            assert (
                out.metrics["net_share_change"] is None
                and out.exclusions["net_share_change"] == expected
            )


@use_clock(_CLOCK)
@pytest.mark.parametrize(
    ("src", "dst", "factor", "c0", "c1", "expected"),
    [
        # Without rounding evidence even a one-share discrepancy is meaningful.
        (
            10_000_000_000.0,
            40_000_000_001.0,
            4.0,
            None,
            None,
            "same_filing_reconciliation_mismatch",
        ),
        (
            10_000_000_000.0,
            40_010_000_000.0,
            4.0,
            None,
            None,
            "same_filing_reconciliation_mismatch",
        ),
        # Evidenced millions precision (tol 5.5M) accepts 3M diff and rejects 6M diff.
        (2_464_000_000.0, 24_643_000_000.0, 10.0, _cell("2,464"), _cell("24,643"), None),
        (
            2_464_000_000.0,
            24_646_000_000.0,
            10.0,
            _cell("2,464"),
            _cell("24,646"),
            "same_filing_reconciliation_mismatch",
        ),
    ],
)
def test_split_precision_uses_evidenced_cell_only(
    src: float,
    dst: float,
    factor: float,
    c0: StatementCell | None,
    c1: StatementCell | None,
    expected: str | None,
) -> None:
    sheets = {
        _D24: _sheet(
            _D24,
            [
                _ref(_D24, _FY24, _F24, src, form="10-K", cell=c0),
                _ref(_D24, _FY25, _F25, dst, form="10-K", cell=c1),
            ],
        ),
        _DQ1: _sheet(_DQ1, [_ref(_DQ1, _Q1, _FQ1, src)]),
        _DQ2: _sheet(_DQ2, [_ref(_DQ2, _Q2, _FQ2, src * factor - 1_000.0)]),
        _D25: _sheet(_D25, [_ref(_D25, _FY25, _F25, dst - 2_000.0, form="10-K")]),
    }
    delta, reason = _eval_q2(sheets, _hist(date(2025, 1, 1), _F25, splits=[(_SPLIT, factor)]))
    assert reason == expected and (delta is not None) == (expected is None)
    if c0 is None:
        _, _, base = _fy25()
        base[_DQ1] = _sheet(
            _DQ1,
            [
                _ref(_DQ1, _Q1, _FQ1, 10_000_000_000.0),
                _ref(_DQ1, _Q1A, date(2025, 5, 15), 10_002_500_000.0, form="10-Q/A"),
            ],
        )
        assert _eval_q2(base, _hist(date(2025, 1, 1), _F25, splits=[(_SPLIT, 4.0)])) == (
            None,
            "opening_share_count_restated",
        )


@use_clock(_CLOCK)
@pytest.mark.parametrize(
    ("splits", "expected"),
    [
        ([(_SPLIT, 2.0)], "same_filing_reconciliation_mismatch"),
        ([(_SPLIT, 0.25)], "same_filing_reconciliation_mismatch"),
        ([], "same_filing_reconciliation_mismatch"),
        ([(date(2025, 5, 15), 2.0), (_SPLIT, 1.5)], "same_filing_reconciliation_mismatch"),
        ([(date(2025, 5, 15), 2.0), (_SPLIT, 2.0)], None),
        ([(date(2025, 1, 15), 4.0)], "ambiguous_control_split_timing"),
        ([(date(2025, 4, 15), 4.0)], "ambiguous_split_timing"),
    ],
)
def test_split_ratios_and_timing(splits: list[tuple[date, float]], expected: str | None) -> None:
    delta, reason = _eval_q2(_fy25()[2], _hist(date(2025, 1, 1), _F25, splits=splits))
    assert reason == expected and (delta == -4.0) == (expected is None)


@use_clock(_CLOCK)
def test_control_must_genuinely_verify_basis() -> None:
    sheets = _fy25()[2]
    no_span = dict(sheets)
    no_span[_D23] = _sheet(
        _D23,
        [_ref(_D23, _FY23, _F23, 102.0, form="10-K"), _ref(_D23, _FY24, _F24, 102.0, form="10-K")],
    )
    no_span[_D24] = _sheet(_D24, [_ref(_D24, _FY24, _F24, 100.0, form="10-K")])
    assert _eval_q2(no_span, _hist(date(2024, 1, 1), _F25, splits=[(_SPLIT, 4.0)])) == (
        None,
        "unreconciled_split_event",
    )

    same_day = {
        _D23: _sheet(
            _D23,
            [
                _ref(_D23, _FY23, _F24, 100.0, form="10-K"),
                _ref(_D23, _FY24, _F24, 100.0, form="10-K"),
            ],
        ),
        _D24: _sheet(_D24, [_ref(_D24, _FY24, _F24, 100.0, form="10-K")]),
        _DQ1: _sheet(_DQ1, [_ref(_DQ1, _Q1, _FQ1, 99.0)]),
        _DQ2: _sheet(_DQ2, [_ref(_DQ2, _Q2, _FQ2, 392.0)]),
    }
    assert _eval_q2(same_day, _hist(date(2025, 1, 1), _F25, splits=[(_SPLIT, 4.0)])) == (
        None,
        "missing_same_filing_control",
    )
    same_period_amend = dict(same_day)
    same_period_amend[_D23] = _sheet(
        _D23,
        [
            _ref(_D23, _FY23, _F23, 100.0, form="10-K"),
            _ref(_D23, _FY24A, _F24, 100.0, form="10-K/A"),
        ],
    )
    assert _eval_q2(same_period_amend, _hist(date(2025, 1, 1), _F25, splits=[(_SPLIT, 4.0)])) == (
        None,
        "missing_same_filing_control",
    )

    hidden = dict(sheets)
    hidden[_D24] = _sheet(
        _D24,
        [
            _ref(_D24, _FY24, _F24, 100.0, form="10-K"),
            _ref(_D24, _FY24A, date(2025, 3, 3), 103.0, form="10-K/A"),
            _ref(_D24, _FY25, _F25, 400.0, form="10-K"),
        ],
        iss=sheets[_D24].vintages[_ISS],
    )
    assert _eval_q2(hidden, _hist(date(2025, 1, 1), _F25, splits=[(_SPLIT, 4.0)])) == (
        None,
        "control_share_count_restated",
    )

    no_split = {
        _D23: no_span[_D23],
        _D24: no_span[_D24],
        _DQ1: _sheet(_DQ1, [_ref(_DQ1, _Q1, _FQ1, 98.0)]),
    }
    q1 = _inc(date(2025, 1, 1), _DQ1, quarterly=True)
    res = allocation_period(
        trend_period([q1], {}, {}),
        q1,
        None,
        no_split,
        action_history=_hist(date(2024, 1, 1), _FQ1, split_coverage="none_reported"),
    )
    assert (
        res.metrics["net_share_change"] == -2.0
        and res.share_basis
        and res.share_basis.split_coverage == "none_reported"
    )


@use_clock(_CLOCK)
@pytest.mark.parametrize(
    ("target", "override", "expected"),
    [
        (
            _DQ1,
            _sheet(
                _DQ1,
                [
                    _ref(_DQ1, _Q1, _FQ1, 99.0),
                    _ref(_DQ1, _Q1A, date(2025, 5, 15), 97.0, form="10-Q/A"),
                ],
            ),
            "opening_share_count_restated",
        ),
        (
            _DQ2,
            _sheet(
                _DQ2,
                [
                    _ref(_DQ2, _Q2, _FQ2, 392.0),
                    _ref(_DQ2, _Q2A, date(2025, 8, 15), 390.0, form="10-Q/A"),
                ],
            ),
            "closing_share_count_restated",
        ),
        (
            _DQ2,
            _sheet(
                _DQ2,
                [
                    _ref(_DQ2, _Q2, _FQ2, 392.0),
                    _ref(_DQ2, _Q2A, date(2025, 8, 15), 392.0, form="10-Q/A"),
                ],
            ),
            None,
        ),
        (
            _DQ2,
            _sheet(_DQ2, [_ref(_DQ2, _Q2A, date(2025, 8, 15), 392.0, form="10-Q/A")]),
            "unverified_amended_filing",
        ),
        (
            _DQ2,
            _sheet(
                _DQ2,
                [
                    _ref(_DQ2, _Q2, _FQ2, 392.0),
                    _ref(_DQ2, _Q2A, date(2025, 8, 15), 392.0, form="10-Q/A"),
                ],
                iss=[
                    _ref(_DQ2, _Q2, _FQ2, 440.0, field=_ISS_TAG),
                    _ref(_DQ2, _Q2A, date(2025, 8, 15), 450.0, form="10-Q/A", field=_ISS_TAG),
                ],
            ),
            "restated_treasury_or_issued_shares",
        ),
        (
            _DQ2,
            _sheet(_DQ2, [], iss=[_ref(_DQ2, _Q2, _FQ2, 440.0, field=_ISS_TAG)]),
            "issued_only_no_outstanding_shares",
        ),
        (
            _DQ2,
            _sheet(_DQ2, [_ref(_DQ2, _Q2, _FQ2, 392.0, cik="0000009999")]),
            "unverified_issuer_identity",
        ),
        (_DQ2, _sheet(_DQ2, [_ref(_DQ2, _Q2, _FQ2, 392.0, unit="USD")]), "incompatible_share_unit"),
        (
            _DQ2,
            _sheet(_DQ2, [_ref(_DQ2, _Q2, _FQ2, 392.0)], with_vintages=False),
            "missing_vintage_evidence",
        ),
    ],
)
def test_restatements_identity_units_and_vintages(
    target: date, override: BalanceSheet, expected: str | None
) -> None:
    sheets = _fy25()[2]
    sheets[target] = override
    delta, reason = _eval_q2(sheets, _hist(date(2025, 1, 1), _F25, splits=[(_SPLIT, 4.0)]))
    assert reason == expected and (delta == -4.0) == (expected is None)


@use_clock(_CLOCK)
def test_split_coverage_errors_and_dividend_independence(tmp_path: Path) -> None:
    _, quarters, sheets = _fy25()
    q2 = next(q for q in quarters if q.fiscal_date == _DQ2)
    for hist, expected in [
        (_hist(date(2025, 1, 1), _F25, split_coverage="unknown"), "unknown_split_coverage"),
        (_hist(date(2025, 1, 1), _F25, splits=[(_SPLIT, 4.0)], stale=True), "stale_action_history"),
        (
            _hist(
                date(2025, 1, 1),
                _F25,
                splits=[(_SPLIT, 4.0)],
                through=None,
                missing=[date(2025, 6, 11)],
            ),
            "incomplete_action_history",
        ),
        (
            _hist(date(2025, 1, 1), _F25, splits=[(_SPLIT, 4.0)], through=date(2025, 7, 1)),
            "incomplete_split_coverage",
        ),
        (
            _hist(
                date(2025, 1, 1),
                _F25,
                splits=[(_SPLIT, 4.0)],
                dividend_coverage="unknown",
                issues=["unknown_dividend_coverage"],
            ),
            None,
        ),
    ]:
        delta, reason = _eval_q2(sheets, hist)
        assert reason == expected and (delta == -4.0) == (expected is None)

    def fail(*_: Any, **__: Any) -> ActionHistory:
        raise ProviderError("NETWORK_ERROR", "offline", provider="yfinance")

    with research_client(tmp_path) as client:
        _wire(client, [], [q2], sheets, fail)
        result = client.get_trends("ABC", limit=1, allocation=True)
    assert result.errors["action_history"] == "NETWORK_ERROR"
    assert (
        result.allocation
        and result.allocation[0].exclusions["net_share_change"] == "action_history_unavailable"
    )
