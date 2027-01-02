"""Compact unit tests for conservative EDGAR borrowing-note and lease-overlap checks."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from lxml import etree  # type: ignore[import-untyped]

from onefinance.core.borrowing_notes import BorrowingNoteResolver, extract_borrowing_notes
from onefinance.core.errors import ProviderError
from onefinance.core.models import BalanceSheet, SecFiling, SecFilingDocument, StatementCitation

_CIK = "0000123456"
_ACC = "0000123456-26-000001"
_ACC_OLD = "0000123456-25-000001"
_D1 = date(2026, 6, 30)
_NOW = datetime(2026, 10, 1, tzinfo=UTC)
_CIK_URI = "http://www.sec.gov/CIK"
_LOC_AXIS = "us-gaap:BalanceSheetLocationAxis"


def _filing(acc: str = _ACC, filed: date = date(2026, 7, 30)) -> SecFiling:
    url = f"https://www.sec.gov/Archives/edgar/data/123456/{acc.replace('-', '')}/f10k.htm"
    return SecFiling(
        symbol="ABC",
        filing_date=filed,
        period_end=_D1,
        accepted_at=datetime(filed.year, filed.month, filed.day, 20, 0, tzinfo=UTC),
        accession=acc,
        cik=_CIK,
        form_type="10-K",
        url=url,
        source="edgar",
        fetched_at=_NOW,
    )


def _doc(filing: SecFiling, html: str) -> SecFilingDocument:
    assert filing.url is not None
    return SecFilingDocument(
        symbol="ABC",
        url=filing.url,
        form_type=filing.form_type,
        filing_date=filing.filing_date,
        html=html,
        text="filing",
        source="edgar",
        fetched_at=_NOW,
    )


def _sheet(
    values: dict[str, float | None],
    *,
    fiscal_date: date = _D1,
    acc: str = _ACC,
    cite_overrides: dict[str, dict[str, Any]] | None = None,
) -> BalanceSheet:
    refs: dict[str, StatementCitation] = {}
    overrides = cite_overrides or {}
    for k, v in values.items():
        if v is None:
            continue
        meta: dict[str, Any] = dict(
            unit="USD", end=fiscal_date, accession=acc, cik=_CIK, form="10-K"
        )
        meta.update(overrides.get(k, {}))
        refs[k] = StatementCitation(**meta)
    return BalanceSheet(
        symbol="ABC",
        period=f"{fiscal_date.year}-FY",
        fiscal_date=fiscal_date,
        period_kind="instant",
        total_assets=1000e6,
        total_liabilities=400e6,
        total_equity=600e6,
        cash_and_equivalents=50e6,
        total_debt=values.get("total_debt"),
        currency="USD",
        currency_confirmed=True,
        source="edgar",
        fetched_at=_NOW,
        citations=refs,
        **{k: v for k, v in values.items() if k != "total_debt"},
    )


def _ix_num(
    tag: str,
    val: str,
    ctx: str = "C1",
    *,
    scale: str = "6",
    fmt: str = "ixt:num-dot-decimal",
    decimals: str = "-6",
) -> str:
    return (
        f'<ix:nonFraction name="{tag}" contextRef="{ctx}" unitRef="U0" '
        f'scale="{scale}" format="{fmt}" decimals="{decimals}">{val}</ix:nonFraction>'
    )


def _tr(label: str, body: str) -> str:
    return f"<tr><td>{label}</td><td>{body}</td></tr>"


def _note(text: str, extra_attr: str = "") -> str:
    return (
        f'<ix:nonNumeric name="us-gaap:DebtDisclosureTextBlock" '
        f'contextRef="C_DUR"{extra_attr}>{text}</ix:nonNumeric>'
    )


def _ext(name: str, target: str) -> str:
    return (
        f'<ix:nonNumeric name="us-gaap:{name}StatementOfFinancialPositionExtensibleList" '
        f'contextRef="C1">http://fasb.org/us-gaap/2026#{target}</ix:nonNumeric>'
    )


def _loc_ctx(ctx_id: str, ident: str, axis: str, member: str) -> str:
    return (
        f'<xbrli:context id="{ctx_id}"><xbrli:entity>'
        f'<xbrli:identifier scheme="{_CIK_URI}">{ident}</xbrli:identifier>'
        f'<xbrli:segment><xbrldi:explicitMember dimension="{axis}">'
        f"{member}</xbrldi:explicitMember></xbrli:segment></xbrli:entity>"
        f"<xbrli:period><xbrli:instant>{_D1.isoformat()}</xbrli:instant>"
        f"</xbrli:period></xbrli:context>"
    )


def _html(
    *,
    bs_rows: str,
    note_html: str = "",
    extra_tables: str = "",
    outside: str = "",
    hidden: str = "",
    title: str = "CONSOLIDATED BALANCE SHEETS (In millions, except share data in thousands)",
    ident: str = _CIK,
    unit: str = "iso4217:USD",
    dim: str = "",
    cont_html: str = "",
) -> str:
    seg = (
        f'<xbrli:segment><xbrldi:explicitMember dimension="us-gaap:SegmentAxis">'
        f"{dim}</xbrldi:explicitMember></xbrli:segment>"
        if dim
        else ""
    )
    ctxs = (
        f'<xbrli:context id="C1"><xbrli:entity>'
        f'<xbrli:identifier scheme="{_CIK_URI}">{ident}</xbrli:identifier>{seg}'
        f"</xbrli:entity><xbrli:period><xbrli:instant>{_D1.isoformat()}"
        f"</xbrli:instant></xbrli:period></xbrli:context>"
        + _loc_ctx("C_LOC_C", ident, _LOC_AXIS, "us-gaap:OtherCurrentLiabilitiesMember")
        + _loc_ctx("C_LOC_NC", ident, _LOC_AXIS, "us-gaap:OtherNoncurrentLiabilitiesMember")
        + _loc_ctx("C_LOC_DEBT", ident, _LOC_AXIS, "us-gaap:LongTermDebtMember")
        + f'<xbrli:context id="C_DUR"><xbrli:entity>'
        f'<xbrli:identifier scheme="{_CIK_URI}">{ident}</xbrli:identifier>'
        f"</xbrli:entity><xbrli:period><xbrli:startdate>2025-07-01</xbrli:startdate>"
        f"<xbrli:enddate>{_D1.isoformat()}</xbrli:enddate></xbrli:period></xbrli:context>"
    )
    lc_row = _tr("Total current liabilities", _ix_num("us-gaap:LiabilitiesCurrent", "200"))
    tl_row = _tr("Total liabilities", _ix_num("us-gaap:Liabilities", "400"))
    return (
        f'<html><body><ix:header><ix:resources>{ctxs}<xbrli:unit id="U0">'
        f"<xbrli:measure>{unit}</xbrli:measure></xbrli:unit></ix:resources>"
        f"<ix:hidden>{hidden}</ix:hidden></ix:header>"
        f"<p>{title}</p><table><tr><td>Current liabilities:</td></tr>"
        f"{bs_rows}{lc_row}{tl_row}</table>"
        f"{extra_tables}{note_html}{cont_html}{outside}</body></html>"
    )


def _lt_rows(total: str = "100", cur: str = "20", nc: str = "80") -> tuple[str, str]:
    bs = _tr(
        "Current portion of long-term debt", _ix_num("us-gaap:LongTermDebtCurrent", cur)
    ) + _tr("Long-term debt", _ix_num("us-gaap:LongTermDebtNoncurrent", nc))
    note = (
        "<table><tr><td>(In millions)</td></tr>"
        + _tr("Total debt", _ix_num("us-gaap:LongTermDebt", total))
        + _tr("Less: Current portion", f"({_ix_num('us-gaap:LongTermDebtCurrent', cur)})")
        + _tr("Long-term debt", _ix_num("us-gaap:LongTermDebtNoncurrent", nc))
        + "</table>"
    )
    return bs, note


@pytest.mark.parametrize(
    (
        "cp_row",
        "prose",
        "outside",
        "cont_html",
        "exp_status",
        "exp_st_scope",
        "exp_st_val",
        "exp_basis",
    ),
    [
        # Path 1: BS "Short-term debt" caption + Note corroboration (zero via numwordsen)
        (
            _tr("Short-term debt", _ix_num("us-gaap:CommercialPaper", "0")),
            _note(
                "<div>Short-term Debt</div>"
                "<div>As of June 30, 2026, we had no commercial paper outstanding.</div>"
            ),
            _ix_num(
                "us-gaap:CommercialPaper",
                "no",
                scale="9",
                fmt="ixt-sec:numwordsen",
                decimals="-9",
            ),
            "",
            "verified_complete",
            "commercial_paper_exhausts",
            0.0,
            "balance_sheet_short_term_debt_caption_and_note",
        ),
        # Path 1: BS "Short-term debt" caption + rounded $6.7B prose corroborated
        (
            _tr("Short-term debt", _ix_num("us-gaap:CommercialPaper", "6,693")),
            _note(
                "<div>Short-term Debt</div>"
                "<div>As of June 30, 2026, we had $6.7 billion of commercial paper "
                "outstanding.</div>"
            ),
            _ix_num("us-gaap:CommercialPaper", "6.7", scale="9", decimals="-8"),
            "",
            "verified_complete",
            "commercial_paper_exhausts",
            6_693e6,
            "balance_sheet_short_term_debt_caption_and_note",
        ),
        # AAPL-like: BS "Commercial paper" + continuedAt chain without exhaustiveness statement
        (
            _tr("Commercial paper", _ix_num("us-gaap:CommercialPaper", "1,997")),
            _note("Debt", ' continuedAt="c2"'),
            "",
            '<ix:continuation id="c2">Commercial Paper. As of June 30, 2026, the Company had '
            "$2.0 billion of commercial paper outstanding.</ix:continuation>",
            "verified_partial",
            "unverified",
            None,
            "commercial_paper_only_no_exhaustiveness_evidence",
        ),
        # MSFT FY26-like: omitted ST debt + Note 10 "Total debt" tagged LongTermDebt
        (
            "",
            _note("Long-term debt components as of June 30, 2026."),
            "",
            "",
            "verified_partial",
            "unverified",
            None,
            "omitted_short_term_debt_not_disclosed_as_zero",
        ),
        # Path 2: explicit Debt Note CP-only statement
        (
            _tr("Commercial paper", _ix_num("us-gaap:CommercialPaper", "25")),
            _note(
                "As of June 30, 2026, short-term borrowings consisted solely of commercial paper."
            ),
            "",
            "",
            "verified_complete",
            "commercial_paper_exhausts",
            25e6,
            "explicit_debt_note_cp_only",
        ),
        # Path 3: explicit Debt Note no short-term borrowings
        (
            "",
            _note("As of June 30, 2026, we had no short-term borrowings outstanding."),
            "",
            "",
            "verified_complete",
            "explicit_zero",
            0.0,
            "explicit_debt_note_no_short_term_borrowings",
        ),
        # "no commercial paper" alone without BS "Short-term debt" caption stays unverified
        (
            "",
            _note("As of June 30, 2026, we had no commercial paper issued or outstanding."),
            "",
            "",
            "verified_partial",
            "unverified",
            None,
            "omitted_short_term_debt_not_disclosed_as_zero",
        ),
        # A zero balance under one facility does not exclude other borrowings
        (
            "",
            _note(
                "As of June 30, 2026, we had no borrowings outstanding "
                "under our revolving credit facility."
            ),
            "",
            "",
            "verified_partial",
            "unverified",
            None,
            "omitted_short_term_debt_not_disclosed_as_zero",
        ),
        # The same limit applies when the facility sentence says short-term borrowings
        (
            "",
            _note(
                "As of June 30, 2026, no short-term borrowings were outstanding "
                "under the credit agreement."
            ),
            "",
            "",
            "verified_partial",
            "unverified",
            None,
            "omitted_short_term_debt_not_disclosed_as_zero",
        ),
        # Prior-date-only zero statement does not close current date
        (
            "",
            _note("As of June 30, 2025, we had no short-term borrowings outstanding."),
            "",
            "",
            "verified_partial",
            "unverified",
            None,
            "omitted_short_term_debt_not_disclosed_as_zero",
        ),
        # BS caption including current maturities is NOT accepted as pure ST debt
        (
            _tr(
                "Short-term debt including current maturities",
                _ix_num("us-gaap:CommercialPaper", "10"),
            ),
            _note("Short-term Debt. As of June 30, 2026, we had $10 million of commercial paper."),
            "",
            "",
            "verified_partial",
            "unverified",
            None,
            "commercial_paper_only_no_exhaustiveness_evidence",
        ),
    ],
)
def test_borrowing_scope_paths(
    cp_row: str,
    prose: str,
    outside: str,
    cont_html: str,
    exp_status: str,
    exp_st_scope: str,
    exp_st_val: float | None,
    exp_basis: str,
) -> None:
    bs_lt, note_lt = _lt_rows()
    html = _html(
        bs_rows=cp_row + bs_lt,
        note_html=prose,
        extra_tables=note_lt,
        outside=outside,
        cont_html=cont_html,
    )
    ev = extract_borrowing_notes(html, _filing())[(_D1, "USD")].evidence
    assert (ev.scope_status, ev.short_term_scope, ev.short_term_borrowings, ev.basis) == (
        exp_status,
        exp_st_scope,
        exp_st_val,
        exp_basis,
    )


def test_explicit_no_debt_disclosure() -> None:
    html = _html(
        bs_rows="",
        note_html=_note("As of June 30, 2026, we had no debt outstanding."),
    )
    ev = extract_borrowing_notes(html, _filing())[(_D1, "USD")].evidence
    assert (ev.scope_status, ev.short_term_scope, ev.short_term_borrowings, ev.basis) == (
        "verified_complete",
        "explicit_zero",
        0.0,
        "explicit_debt_note_no_debt",
    )


@pytest.mark.parametrize(
    ("extra_kw", "bs_extra", "note_lt_total", "outside", "expected_status", "expected_basis"),
    [
        ({}, "", "120", "", "conflict", "unreconciled_current_maturities"),
        (
            {},
            "",
            "100",
            _ix_num("us-gaap:CommercialPaper", "9.0", scale="9", decimals="-8"),
            "conflict",
            "conflicting_commercial_paper_note_amount",
        ),
        (
            {},
            _tr("Line of credit", _ix_num("us-gaap:LinesOfCreditCurrent", "15")),
            "100",
            "",
            "verified_partial",
            "commercial_paper_only_no_exhaustiveness_evidence",
        ),
        ({"ident": "0000999999"}, "", "100", "", None, None),
        ({"dim": "us-gaap:OperatingSegmentsMember"}, "", "100", "", None, None),
        ({"unit": "iso4217:EUR"}, "", "100", "", None, None),
        (
            {"title": "CONSOLIDATED BALANCE SHEETS (In thousands)"},
            "",
            "100",
            "",
            "verified_partial",
            "omitted_short_term_debt_not_disclosed_as_zero",
        ),
    ],
)
def test_scope_guards_and_conflicts(
    extra_kw: dict[str, Any],
    bs_extra: str,
    note_lt_total: str,
    outside: str,
    expected_status: str | None,
    expected_basis: str | None,
) -> None:
    bs_lt, note_lt = _lt_rows(total=note_lt_total)
    cp_row = _tr("Short-term debt", _ix_num("us-gaap:CommercialPaper", "5"))
    prose = _note("Short-term Debt. As of June 30, 2026, we had commercial paper outstanding.")
    html = _html(
        bs_rows=cp_row + bs_extra + bs_lt,
        note_html=prose,
        extra_tables=note_lt,
        outside=outside,
        **extra_kw,
    )
    snaps = extract_borrowing_notes(html, _filing())
    if expected_status is None:
        assert (_D1, "USD") not in snaps
    else:
        ev = snaps[(_D1, "USD")].evidence
        assert (ev.scope_status, ev.basis) == (expected_status, expected_basis)


@pytest.mark.parametrize(
    ("hidden", "lease_table", "exp_fin_overlap", "exp_fin_total"),
    [
        # AAPL-like hidden ExtensibleList -> OtherLiabilitiesCurrent/Noncurrent -> disjoint
        (
            _ext("FinanceLeaseLiabilityCurrent", "OtherLiabilitiesCurrent")
            + _ext("FinanceLeaseLiabilityNoncurrent", "OtherLiabilitiesNoncurrent"),
            "<table><tr><td>(In millions)</td></tr>"
            + _tr("Finance cur", _ix_num("us-gaap:FinanceLeaseLiabilityCurrent", "10"))
            + _tr("Finance nc", _ix_num("us-gaap:FinanceLeaseLiabilityNoncurrent", "40"))
            + "</table>",
            "disjoint",
            50e6,
        ),
        # MSFT-like BalanceSheetLocationAxis summing to total -> disjoint
        (
            "",
            "<table><tr><td>(In millions)</td></tr>"
            + _tr("Other current", _ix_num("us-gaap:FinanceLeaseLiability", "10", ctx="C_LOC_C"))
            + _tr("Other lt", _ix_num("us-gaap:FinanceLeaseLiability", "40", ctx="C_LOC_NC"))
            + _tr("Total finance", _ix_num("us-gaap:FinanceLeaseLiability", "50"))
            + "</table>",
            "disjoint",
            50e6,
        ),
        # Lease mapped to debt line -> overlaps_debt
        (
            "",
            "<table><tr><td>(In millions)</td></tr>"
            + _tr("Debt line", _ix_num("us-gaap:FinanceLeaseLiability", "50", ctx="C_LOC_DEBT"))
            + _tr("Total finance", _ix_num("us-gaap:FinanceLeaseLiability", "50"))
            + "</table>",
            "overlaps_debt",
            50e6,
        ),
        # Combined DebtAndCapitalLeaseObligations tag -> overlaps_debt
        (
            "",
            "<table><tr><td>(In millions)</td></tr>"
            + _tr("Combined", _ix_num("us-gaap:LongTermDebtAndCapitalLeaseObligations", "150"))
            + _tr("Total finance", _ix_num("us-gaap:FinanceLeaseLiability", "50"))
            + "</table>",
            "overlaps_debt",
            50e6,
        ),
        # Unmapped location -> unknown
        (
            "",
            "<table><tr><td>(In millions)</td></tr>"
            + _tr("Total finance", _ix_num("us-gaap:FinanceLeaseLiability", "50"))
            + "</table>",
            "unknown",
            50e6,
        ),
    ],
)
def test_lease_overlap_classification(
    hidden: str, lease_table: str, exp_fin_overlap: str, exp_fin_total: float
) -> None:
    bs_lt, _ = _lt_rows()
    html = _html(bs_rows=bs_lt, hidden=hidden, extra_tables=lease_table)
    leases = extract_borrowing_notes(html, _filing())[(_D1, "USD")].evidence.leases
    assert leases is not None
    assert (leases.finance_lease_debt_overlap, leases.finance_lease_liability) == (
        exp_fin_overlap,
        exp_fin_total,
    )


def test_resolver_lazy_cache_no_cache_and_errors() -> None:
    f1 = _filing(_ACC)
    bs_lt, note_lt = _lt_rows()
    html = _html(bs_rows=bs_lt, extra_tables=note_lt)
    provider = MagicMock()
    provider.get_sec_filing_text.return_value = _doc(f1, html)
    client = MagicMock()
    client.get_sec_filings.return_value = [f1]
    client._cached_fetch.side_effect = lambda **kw: kw["fetch_fn"](provider)

    resolver = BorrowingNoteResolver(client, "ABC", no_cache=True)
    sheet = _sheet({"long_term_debt": 100e6, "current_maturities": 20e6, "noncurrent_debt": 80e6})
    ev1 = resolver.resolve(sheet)
    ev2 = resolver.resolve(sheet)
    assert ev1 is not None and ev1.scope_status == "verified_partial"
    assert ev2 is not None and ev2.accession == _ACC
    client.get_sec_filings.assert_called_once_with("ABC", provider="edgar", no_cache=True)
    assert client._cached_fetch.call_count == 1
    assert client._cached_fetch.call_args.kwargs["no_cache"] is True

    bad_client = MagicMock()
    bad_client.get_sec_filings.side_effect = ProviderError(
        "PROVIDER_ERROR", "secret_key=123", provider="edgar"
    )
    res = BorrowingNoteResolver(bad_client, "ABC").resolve(sheet)
    assert res is not None and (res.scope_status, res.unavailability) == (
        "unavailable",
        "provider_failure",
    )
    assert "secret_key" not in res.model_dump_json()

    empty_client = MagicMock()
    empty_client.get_sec_filings.return_value = []
    res_miss = BorrowingNoteResolver(empty_client, "ABC").resolve(sheet)
    assert res_miss is not None and (res_miss.scope_status, res_miss.unavailability) == (
        "unavailable",
        "missing_document",
    )

    bad_doc_client = MagicMock()
    bad_doc_client.get_sec_filings.return_value = [f1]
    bad_doc_client._cached_fetch.return_value = _doc(f1, "<html></html>")
    with patch(
        "onefinance.core.borrowing_notes.lxml_html.fromstring",
        side_effect=etree.ParserError("bad"),
    ):
        res_parse = BorrowingNoteResolver(bad_doc_client, "ABC").resolve(sheet)
    assert res_parse is not None and (res_parse.scope_status, res_parse.unavailability) == (
        "unavailable",
        "parse_failure",
    )
    bad_doc_client._cached_fetch.return_value = _doc(f1, "   ")
    res_blank = BorrowingNoteResolver(bad_doc_client, "ABC").resolve(sheet)
    assert res_blank is not None and (res_blank.scope_status, res_blank.unavailability) == (
        "unavailable",
        "missing_document",
    )


@pytest.mark.parametrize(
    ("newer_lc", "expect_status", "expect_issue"),
    [
        ("200", "verified_complete", "prior_cited_accession_unrestated_vs_latest"),
        ("250", "verified_partial", "prior_accession_superseded_by_restatement"),
    ],
)
def test_resolver_prior_accession_restatement_guard(
    newer_lc: str, expect_status: str, expect_issue: str
) -> None:
    f_old = _filing(_ACC_OLD, filed=date(2025, 7, 30))
    f_new = _filing(_ACC, filed=date(2026, 7, 30))
    bs_lt, note_lt = _lt_rows()
    html_old = _html(
        bs_rows=_tr("Short-term debt", _ix_num("us-gaap:CommercialPaper", "0")) + bs_lt,
        note_html=_note(
            "Short-term Debt. As of June 30, 2026, we had no commercial paper outstanding."
        ),
        extra_tables=note_lt,
    )
    html_new = _html(bs_rows=bs_lt, extra_tables=note_lt).replace(
        _ix_num("us-gaap:LiabilitiesCurrent", "200"),
        _ix_num("us-gaap:LiabilitiesCurrent", newer_lc),
    )
    docs = {f_old.url: _doc(f_old, html_old), f_new.url: _doc(f_new, html_new)}
    provider = MagicMock()
    provider.get_sec_filing_text.side_effect = lambda f: docs[f.url]
    client = MagicMock()
    client.get_sec_filings.return_value = [f_new, f_old]
    client._cached_fetch.side_effect = lambda **kw: kw["fetch_fn"](provider)
    stitched = _sheet(
        {
            "commercial_paper": 0.0,
            "long_term_debt": 100e6,
            "current_maturities": 20e6,
            "noncurrent_debt": 80e6,
        },
        acc=_ACC,
        cite_overrides={"commercial_paper": {"accession": _ACC_OLD, "filed": date(2025, 7, 30)}},
    )
    res = BorrowingNoteResolver(client, "ABC").resolve(stitched)
    assert res is not None and res.scope_status == expect_status
    assert expect_issue in (*res.reconciled, *res.issues)
