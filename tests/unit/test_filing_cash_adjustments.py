from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any, Literal
from unittest.mock import MagicMock, patch

import pytest
from lxml import etree  # type: ignore[import-untyped]

from onefinance.core.earnings_quality import build_quality
from onefinance.core.errors import ProviderError
from onefinance.core.filing_grid import grids as real_grids
from onefinance.core.models import (
    CashFlow,
    IncomeStatement,
    SecFiling,
    SecFilingDocument,
    StatementCitation,
    StatementFact,
)
from onefinance.core.trends import trend_period
from tests.unit.test_comps import row_fixture
from tests.unit.test_exhibits import doc

_CIK, _SYM = "0000789019", "MSFT"
_ACC_10K, _ACC_9M = "0001193125-26-323660", "0001193125-26-191507"
_FY, _FY25 = (date(2025, 7, 1), date(2026, 6, 30)), (date(2024, 7, 1), date(2025, 6, 30))
_M9, _Q4 = (date(2025, 7, 1), date(2026, 3, 31)), (date(2026, 4, 1), date(2026, 6, 30))
_INV_TAG = "msft:GainLossOnInvestmentsAndDerivativeInstruments"
_GAIN_TAGS = {_INV_TAG, "us-gaap:GainLossOnInvestments"}
_NOW = datetime(2026, 10, 30, tzinfo=UTC)
_F10K_URL = f"https://www.sec.gov/Archives/edgar/data/789019/{_ACC_10K.replace('-', '')}/msft.htm"
_F9M_URL = f"https://www.sec.gov/Archives/edgar/data/789019/{_ACC_9M.replace('-', '')}/q3.htm"


def _col(
    span: tuple[date, date],
    header: str,
    ni: int,
    da: int,
    sbc: int,
    inv: int,
    cfo: int,
    split: bool = True,
) -> dict[str, Any]:
    return dict(
        start=span[0],
        end=span[1],
        header=header,
        ni=ni,
        da=da,
        sbc=sbc,
        inv=inv,
        cfo=cfo,
        split=split,
    )


def _filing(accession: str, form: str, period_end: date, filed: date, url: str) -> SecFiling:
    return SecFiling(
        symbol=_SYM,
        filing_date=filed,
        period_end=period_end,
        accepted_at=datetime(filed.year, filed.month, filed.day, 20, 0, tzinfo=UTC),
        accession=accession,
        cik=_CIK,
        form_type=form,
        url=url,
        source="edgar",
        fetched_at=_NOW,
    )


_F10K = _filing(_ACC_10K, "10-K", _FY[1], date(2026, 7, 29), _F10K_URL)
_F9M = _filing(_ACC_9M, "10-Q", _M9[1], date(2026, 4, 29), _F9M_URL)


def _ixbrl(
    filing: SecFiling,
    cols: list[dict[str, Any]],
    *,
    scale_label: str = "(In millions)",
    unit: str = "iso4217:USD",
    ident: str = _CIK,
    inv_label: str = "Net recognized losses (gains) on investments and derivatives",
    working_section: bool = False,
    dimension: str | None = None,
    extra_inv: int | None = None,
    broken_paren: bool = False,
    cfo_override: int | None = None,
    filler_tables: int = 0,
) -> SecFilingDocument:
    dim = (
        f'<xbrli:segment><xbrldi:explicitMember dimension="us-gaap:FinancialInstrumentAxis">'
        f"{dimension}</xbrldi:explicitMember></xbrli:segment>"
        if dimension
        else ""
    )
    ctxs = "".join(
        f'<xbrli:context id="C{i}"><xbrli:entity><xbrli:identifier '
        f'scheme="http://www.sec.gov/CIK">{ident}</xbrli:identifier>{dim}</xbrli:entity>'
        f"<xbrli:period><xbrli:startdate>{c['start']}</xbrli:startdate>"
        f"<xbrli:enddate>{c['end']}</xbrli:enddate></xbrli:period></xbrli:context>"
        for i, c in enumerate(cols)
    )

    def cell(i: int, tag: str, val: int, split: bool = False) -> str:
        neg_attr = (val >= 0 and tag in _GAIN_TAGS) or (val < 0 and tag not in _GAIN_TAGS)
        ix = (
            f'<ix:nonFraction name="{tag}" contextRef="C{i}" unitRef="U0" '
            f'format="ixt:num-dot-decimal" scale="6"{' sign="-"' if neg_attr else ""}>'
            f"{abs(val):,}</ix:nonFraction>"
        )
        if val < 0 and split:
            return f"<td>({ix}</td>" if broken_paren else f"<td>({ix}</td><td>)</td>"
        return f"<td>({ix})</td><td></td>" if val < 0 else f"<td>{ix}</td><td></td>"

    def tr(label: str, tag: str, field: str | int, split: bool = False) -> str:
        vals = "".join(
            cell(i, tag, field if isinstance(field, int) else c[field], split and c["split"])
            for i, c in enumerate(cols)
        )
        return f"<tr><td>{label}</td>{vals}</tr>"

    headers = "".join(f"<th colspan='2'>{c['header']}</th>" for c in cols)
    wc = "<tr><td>Changes in operating assets and liabilities:</td></tr>" if working_section else ""
    extra = (
        tr("Other investment gain", "us-gaap:GainLossOnInvestments", extra_inv)
        if extra_inv is not None
        else ""
    )
    filler = "".join(
        f"<table><tr><td>Note {n}</td><td>{n}</td></tr></table>" for n in range(filler_tables)
    )
    cfo_val: str | int = cfo_override if cfo_override is not None else "cfo"
    rows = "".join(
        [
            tr("Net income", "us-gaap:NetIncomeLoss", "ni"),
            tr(
                "Depreciation, amortization, and other",
                "msft:DepreciationAmortizationAndOther",
                "da",
            ),
            tr("Stock-based compensation", "us-gaap:ShareBasedCompensation", "sbc"),
            wc,
            tr(inv_label, _INV_TAG, "inv", split=True),
            extra,
            tr(
                "Net cash from operations",
                "us-gaap:NetCashProvidedByUsedInOperatingActivities",
                cfo_val,
            ),
        ]
    )
    html = (
        f'<html><body><ix:header><ix:resources>{ctxs}<xbrli:unit id="U0">'
        f"<xbrli:measure>{unit}</xbrli:measure></xbrli:unit></ix:resources></ix:header>{filler}"
        f"<p>CASH FLOWS STATEMENTS</p><table><tr><td>{scale_label}</td>{headers}</tr>"
        f"{rows}</table></body></html>"
    )
    assert filing.url
    return doc(filing.url, html, "cash flows").model_copy(
        update={"symbol": _SYM, "fetched_at": _NOW}
    )


def _income(span: tuple[date, date], ni: float, kind: str = "annual") -> IncomeStatement:
    ref = StatementCitation(start=span[0], end=span[1], unit="USD", cik=_CIK)
    keys = (
        "revenue",
        "gross_profit",
        "operating_income",
        "net_income",
        "consolidated_net_income",
        "net_income_attributable",
    )
    return (
        row_fixture()
        .income[0]
        .model_copy(
            update=dict(
                symbol=_SYM,
                source="edgar",
                period_kind=kind,
                fiscal_start=span[0],
                fiscal_date=span[1],
                revenue=ni * 2,
                gross_profit=ni * 1.5,
                operating_income=ni,
                net_income=ni,
                consolidated_net_income=ni,
                net_income_attributable=ni,
                currency="USD",
                currency_confirmed=True,
                citations=dict.fromkeys(keys, ref),
            )
        )
    )


def _flow(
    span: tuple[date, date],
    cfo: float,
    sbc: float,
    inv_raw: float,
    accession: str = _ACC_10K,
    *,
    derived: tuple[date, float, float] | None = None,
) -> CashFlow:
    def cite(tag: str, raw: float, cur_v: float, prev_v: float) -> StatementCitation:
        if derived is None:
            return StatementCitation(
                unit="USD",
                cik=_CIK,
                source_field=tag.split(":")[1],
                raw_value=raw,
                start=span[0],
                end=span[1],
                tag=tag,
                accession=accession,
            )
        prev_filed = derived[0]
        return StatementCitation(
            unit="USD",
            cik=_CIK,
            start=span[0],
            end=span[1],
            formula="current - previous",
            inputs=("current", "previous"),
            components={
                "current": StatementFact(
                    unit="USD",
                    cik=_CIK,
                    tag=tag,
                    accession=_ACC_10K,
                    start=_FY[0],
                    end=_FY[1],
                    filed=_F10K.filing_date,
                    raw_value=cur_v,
                ),
                "previous": StatementFact(
                    unit="USD",
                    cik=_CIK,
                    tag=tag,
                    accession=_ACC_9M,
                    start=_M9[0],
                    end=_M9[1],
                    filed=prev_filed,
                    raw_value=prev_v,
                ),
            },
        )

    base = row_fixture().cashflow
    assert base is not None
    cfo_cur, cfo_prev = (derived[1], derived[2]) if derived else (0.0, 0.0)
    return base.model_copy(
        update=dict(
            symbol=_SYM,
            source="edgar",
            period_kind="quarterly" if derived else "annual",
            fiscal_start=span[0],
            fiscal_date=span[1],
            currency="USD",
            currency_confirmed=True,
            operating_cash_flow=cfo,
            stock_based_compensation=sbc,
            investment_gain_loss=inv_raw,
            capital_expenditure=None,
            depreciation_and_amortization=None,
            depreciation_amortization_accretion=None,
            other_noncash_income=None,
            citations={
                "operating_cash_flow": cite(
                    "us-gaap:NetCashProvidedByUsedInOperatingActivities", cfo, cfo_cur, cfo_prev
                ),
                "stock_based_compensation": cite("us-gaap:ShareBasedCompensation", sbc, 12e6, 9e6),
                "investment_gain_loss": cite("us-gaap:GainLossOnInvestments", inv_raw, 4e6, 1e6),
            },
        )
    )


def _client(filings: list[SecFiling], docs: dict[str, SecFilingDocument]) -> Any:
    provider = MagicMock()
    provider.get_sec_filing_text.side_effect = lambda f: docs[f.url]
    client = MagicMock()
    client.get_sec_filings.return_value = filings
    client._cached_fetch.side_effect = lambda **kw: kw["fetch_fn"](provider)
    return client


def _run(incomes: list[IncomeStatement], flows: list[CashFlow], client: Any) -> Any:
    return build_quality(
        [trend_period([i], {}, {}) for i in incomes], incomes, {}, flows, client=client
    )


def test_direct_extension_lines_signs_and_overlap() -> None:
    cols = [_col(_FY, "2026", 100, 30, 10, -12, 128), _col(_FY25, "2025", 80, 20, 9, 5, 114, False)]
    client = _client([_F10K], {_F10K_URL: _ixbrl(_F10K, cols, filler_tables=3)})
    q = _run(
        [_income(_FY, 100e6), _income(_FY25, 80e6)],
        [_flow(_FY, 128e6, 10e6, 4e6), _flow(_FY25, 114e6, 9e6, -1e6)],
        client,
    )
    p26, p25 = q.periods
    assert p26.net_to_cash.status == "balanced" and p26.net_to_cash.residual == 0.0
    assert "net_to_cash" not in p26.exclusions and "filing_cash_adjustments" not in p26.exclusions
    assert p26.net_to_cash.effects["depreciation_amortization_and_other"] == 30e6
    assert p26.net_to_cash.effects["investment_and_derivative_gain_loss"] == -12e6
    assert (
        "investment_gain_loss" not in p26.net_to_cash.effects
        and p26.inputs["investment_gain_loss"].value == 4e6
    )
    assert (
        p26.exclusions["investment_gain_loss"] == "overlap_with_investment_and_derivative_gain_loss"
    )
    r26 = p26.inputs["investment_and_derivative_gain_loss"].citation
    assert r26.tag == _INV_TAG and r26.raw_value == 12e6 and r26.formula == "-raw_value"
    assert (
        r26.cell is not None and r26.cell.displayed == "(12)" and r26.cell.multiplier == 1_000_000
    )
    assert (
        p25.net_to_cash.status == "balanced"
        and p25.net_to_cash.effects["investment_and_derivative_gain_loss"] == 5e6
    )
    r25 = p25.inputs["investment_and_derivative_gain_loss"].citation
    assert (
        r25.raw_value == -5e6
        and r25.formula == "-raw_value"
        and r25.cell is not None
        and r25.cell.displayed == "5"
    )


def test_derived_q4_reconciles_and_populates_quarters() -> None:
    docs = {
        _F10K_URL: _ixbrl(_F10K, [_col(_FY, "2026", 100, 38, 12, -11, 139)]),
        _F9M_URL: _ixbrl(_F9M, [_col(_M9, "2026", 75, 27, 9, -7, 104)]),
    }
    q = _run(
        [_income(_Q4, 25e6, "quarterly")],
        [_flow(_Q4, 35e6, 3e6, 3e6, derived=(_F9M.filing_date, 139e6, 104e6))],
        _client([_F10K, _F9M], docs),
    )
    p = q.periods[0]
    assert p.net_to_cash.status == "balanced" and p.net_to_cash.residual == 0.0
    assert p.net_to_cash.effects["depreciation_amortization_and_other"] == 11e6
    assert p.net_to_cash.effects["investment_and_derivative_gain_loss"] == -4e6
    assert (
        p.exclusions["investment_gain_loss"] == "overlap_with_investment_and_derivative_gain_loss"
    )
    assert p.inputs["depreciation_amortization_and_other"].citation.formula == "current - previous"
    assert p.inputs["investment_and_derivative_gain_loss"].citation.formula == "previous - current"
    assert {
        "depreciation_amortization_and_other",
        "investment_and_derivative_gain_loss",
    } <= q.quarters.keys()
    assert "depreciation_amortization_and_other_qoq_change" not in q.quarters


@pytest.mark.parametrize(
    ("kwargs", "citation_update", "partial_only", "expected_unavail"),
    [
        ({"inv_label": "Other operating items"}, {}, True, None),
        ({"working_section": True}, {}, True, None),
        ({"dimension": "us-gaap:EquitySecuritiesMember"}, {}, False, None),
        ({"ident": ""}, {}, False, None),
        ({"ident": "0000320193"}, {}, False, None),
        ({"unit": "iso4217:EUR"}, {}, False, None),
        ({"broken_paren": True}, {}, False, None),
        ({"scale_label": "(In thousands)"}, {}, False, None),
        ({"cfo_override": 129}, {}, False, None),
        ({}, {"tag": None}, False, None),
        ({}, {"accession": "0001193125-26-999999"}, False, "missing_document"),
    ],
)
def test_guardrails_preserve_partial_amounts_and_residuals(
    kwargs: dict[str, Any],
    citation_update: dict[str, str | None],
    partial_only: bool,
    expected_unavail: str | None,
) -> None:
    flow = _flow(_FY, 128e6, 10e6, 4e6)
    ref = flow.citations["operating_cash_flow"]
    flow.citations["operating_cash_flow"] = ref.model_copy(update=citation_update)
    p = _run(
        [_income(_FY, 100e6)],
        [flow],
        _client(
            [_F10K],
            {_F10K_URL: _ixbrl(_F10K, [_col(_FY, "2026", 100, 30, 10, -12, 128)], **kwargs)},
        ),
    ).periods[0]
    assert (
        p.net_to_cash.status == "unexplained"
        and p.net_to_cash.effects["investment_gain_loss"] == -4e6
    )
    assert "investment_and_derivative_gain_loss" not in p.net_to_cash.effects
    assert p.net_to_cash.residual == (-8e6 if partial_only else 22e6)
    assert p.exclusions.get("filing_cash_adjustments") == expected_unavail


def test_anti_double_counting_keeps_on_statement_standard_fact() -> None:
    p = _run(
        [_income(_FY, 100e6)],
        [_flow(_FY, 125e6, 10e6, 3e6)],
        _client(
            [_F10K],
            {_F10K_URL: _ixbrl(_F10K, [_col(_FY, "2026", 100, 30, 10, -12, 125)], extra_inv=-3)},
        ),
    ).periods[0]
    assert p.net_to_cash.status == "balanced" and p.net_to_cash.residual == 0.0
    assert (
        p.net_to_cash.effects["investment_gain_loss"] == -3e6
        and "investment_gain_loss" not in p.exclusions
    )


@pytest.mark.parametrize(
    ("prev_filed", "extra_inv", "cfo_cur"),
    [(date(2026, 8, 1), None, 139), (date(2026, 4, 29), -4, 135)],
)
def test_derived_q4_rejects_vintage_and_scope_mismatch(
    prev_filed: date, extra_inv: int | None, cfo_cur: int
) -> None:
    docs = {
        _F10K_URL: _ixbrl(
            _F10K, [_col(_FY, "2026", 100, 38, 12, -11, cfo_cur)], extra_inv=extra_inv
        ),
        _F9M_URL: _ixbrl(_F9M, [_col(_M9, "2026", 75, 27, 9, -7, 104)]),
    }
    p = _run(
        [_income(_Q4, 25e6, "quarterly")],
        [_flow(_Q4, (cfo_cur - 104) * 1e6, 3e6, 3e6, derived=(prev_filed, cfo_cur * 1e6, 104e6))],
        _client([_F10K, _F9M], docs),
    ).periods[0]
    assert (
        p.net_to_cash.status == "unexplained"
        and "investment_and_derivative_gain_loss" not in p.net_to_cash.effects
    )
    assert p.net_to_cash.effects["investment_gain_loss"] == -3e6


@pytest.mark.parametrize(
    ("mode", "expected", "secret"),
    [
        ("filings_error", "provider_failure", "SECRET123"),
        ("doc_error", "provider_failure", "TOKEN_XYZ"),
        ("missing_doc", "missing_document", None),
        ("empty_html", "missing_document", None),
        ("parse_error", "parse_failure", None),
        ("derived_prev_parse_error", "parse_failure", None),
    ],
)
def test_unavailability_reasons_sanitized_and_preserve_residuals(
    mode: str, expected: str, secret: str | None
) -> None:
    client = MagicMock()
    if mode == "filings_error":
        client.get_sec_filings.side_effect = ProviderError(
            "UPSTREAM", f"https://sec.example?api_key={secret}", provider="edgar"
        )
    elif mode == "doc_error":
        client.get_sec_filings.return_value = [_F10K]
        client._cached_fetch.side_effect = ProviderError(
            "UPSTREAM", f"auth={secret}", provider="edgar"
        )
    elif mode == "missing_doc":
        client.get_sec_filings.return_value = []
    elif mode == "empty_html":
        client = _client([_F10K], {_F10K_URL: doc(_F10K_URL, "", "empty")})
    elif mode == "parse_error":
        client = _client([_F10K], {_F10K_URL: doc(_F10K_URL, "<html/>", "bad")})
    else:
        client = _client(
            [_F10K, _F9M],
            {
                _F10K_URL: _ixbrl(_F10K, [_col(_FY, "2026", 100, 38, 12, -11, 139)]),
                _F9M_URL: doc(_F9M_URL, "<bad/>", "bad"),
            },
        )

    inc, fl, exp_inv = (
        (
            _income(_Q4, 25e6, "quarterly"),
            _flow(_Q4, 35e6, 3e6, 3e6, derived=(_F9M.filing_date, 139e6, 104e6)),
            -3e6,
        )
        if mode == "derived_prev_parse_error"
        else (_income(_FY, 100e6), _flow(_FY, 128e6, 10e6, 4e6), -4e6)
    )
    if mode in {"parse_error", "derived_prev_parse_error"}:

        def maybe_fail(markup: str, **kw: Any) -> Any:
            if markup in {"<html/>", "<bad/>"}:
                raise etree.ParserError("bad html")
            yield from real_grids(markup, **kw)

        with patch("onefinance.core.filing_cash_adjustments.grids", side_effect=maybe_fail):
            p = _run([inc], [fl], client).periods[0]
    else:
        p = _run([inc], [fl], client).periods[0]
    assert (
        p.net_to_cash.status == "unexplained"
        and p.net_to_cash.effects["investment_gain_loss"] == exp_inv
    )
    assert p.exclusions["filing_cash_adjustments"] == expected
    assert secret is None or secret not in p.model_dump_json()


def test_programming_errors_not_masked() -> None:
    client = _client([_F10K], {_F10K_URL: doc(_F10K_URL, "<html><body>x</body></html>", "x")})
    with patch("onefinance.core.filing_cash_adjustments.grids", side_effect=RuntimeError("bug")):
        with pytest.raises(RuntimeError, match="bug"):
            _run([_income(_FY, 100e6)], [_flow(_FY, 128e6, 10e6, 4e6)], client)


type _RowVal = int | tuple[int, int] | Literal["zero_dash"]
type _RowSpec = tuple[str, str] | tuple[str, str, list[_RowVal]]


def _generic_ixbrl(
    filing: SecFiling,
    cols: list[tuple[tuple[date, date], str]],
    rows: list[_RowSpec],
) -> SecFilingDocument:
    ctxs = "".join(
        f'<xbrli:context id="C{i}"><xbrli:entity><xbrli:identifier '
        f'scheme="http://www.sec.gov/CIK">{filing.cik}</xbrli:identifier></xbrli:entity>'
        f"<xbrli:period><xbrli:startdate>{span[0]}</xbrli:startdate>"
        f"<xbrli:enddate>{span[1]}</xbrli:enddate></xbrli:period></xbrli:context>"
        for i, (span, _) in enumerate(cols)
    )

    def render_cell(i: int, tag: str, val: _RowVal) -> str:
        if val == "zero_dash":
            return (
                f'<td><ix:nonFraction name="{tag}" contextRef="C{i}" unitRef="U0" '
                f'format="ixt:fixed-zero" scale="6">—</ix:nonFraction></td>'
            )
        raw_v, disp_v = val if isinstance(val, tuple) else (val, val)
        sign_attr = ' sign="-"' if raw_v < 0 else ""
        ix = (
            f'<ix:nonFraction name="{tag}" contextRef="C{i}" unitRef="U0" '
            f'format="ixt:num-dot-decimal" scale="6"{sign_attr}>{abs(raw_v):,}</ix:nonFraction>'
        )
        return f"<td>({ix})</td>" if disp_v < 0 else f"<td>{ix}</td>"

    body_rows = []
    for spec in rows:
        if len(spec) == 2:
            body_rows.append(f"<tr><td>{spec[1]}</td></tr>")
        else:
            tag, label, vals = spec
            cells = "".join(render_cell(i, tag, v) for i, v in enumerate(vals))
            body_rows.append(f"<tr><td>{label}</td>{cells}</tr>")
    headers = "".join(f"<th>{hdr}</th>" for _, hdr in cols)
    html = (
        f'<html><body><ix:header><ix:resources>{ctxs}<xbrli:unit id="U0">'
        f"<xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit></ix:resources></ix:header>"
        f"<p>CONSOLIDATED STATEMENTS OF CASH FLOWS</p>"
        f"<table><tr><td>(In millions)</td>{headers}</tr>{''.join(body_rows)}</table></body></html>"
    )
    assert filing.url
    return doc(filing.url, html, "cash flows").model_copy(
        update={"symbol": _SYM, "fetched_at": _NOW}
    )


def _generic_flow(
    span: tuple[date, date],
    cfo: float,
    *,
    period_kind: str = "annual",
    accession: str = _ACC_10K,
    effects: dict[str, tuple[str, float]] | None = None,
    derived: tuple[tuple[date, date], date, float, float] | None = None,
    derived_effects: dict[str, tuple[str, float, float]] | None = None,
) -> CashFlow:
    base = row_fixture().cashflow
    assert base is not None
    cleared: dict[str, Any] = {
        k: None
        for k in (
            "capital_expenditure",
            "depreciation_and_amortization",
            "depreciation_amortization_accretion",
            "stock_based_compensation",
            "deferred_tax_adjustment",
            "deferred_tax_expense",
            "other_noncash_income",
            "investment_gain_loss",
            "increase_in_receivables",
            "increase_in_inventory",
            "increase_in_other_operating_assets",
            "increase_in_payables",
            "increase_in_accrued_liabilities",
        )
    }
    citations: dict[str, StatementCitation] = {}

    def make_derived_cite(tag: str, cur_v: float, prev_v: float) -> StatementCitation:
        assert derived is not None
        prev_span, prev_filed, _, _ = derived
        cur_span = (prev_span[0], span[1])
        return StatementCitation(
            unit="USD",
            cik=_CIK,
            start=span[0],
            end=span[1],
            formula="current - previous",
            inputs=("current", "previous"),
            components={
                "current": StatementFact(
                    unit="USD",
                    cik=_CIK,
                    tag=tag,
                    accession=_ACC_10K,
                    start=cur_span[0],
                    end=cur_span[1],
                    filed=_F10K.filing_date,
                    raw_value=cur_v,
                ),
                "previous": StatementFact(
                    unit="USD",
                    cik=_CIK,
                    tag=tag,
                    accession=_ACC_9M,
                    start=prev_span[0],
                    end=prev_span[1],
                    filed=prev_filed,
                    raw_value=prev_v,
                ),
            },
        )

    cfo_tag = "us-gaap:NetCashProvidedByUsedInOperatingActivities"
    if derived is None:
        citations["operating_cash_flow"] = StatementCitation(
            unit="USD",
            cik=_CIK,
            source_field="operating_cash_flow",
            raw_value=cfo,
            start=span[0],
            end=span[1],
            tag=cfo_tag,
            accession=accession,
        )
        for field_name, (tag, val) in (effects or {}).items():
            cleared[field_name] = val
            citations[field_name] = StatementCitation(
                unit="USD",
                cik=_CIK,
                source_field=field_name,
                raw_value=val,
                start=span[0],
                end=span[1],
                tag=tag,
                accession=accession,
            )
    else:
        citations["operating_cash_flow"] = make_derived_cite(cfo_tag, derived[2], derived[3])
        for field_name, (tag, cur_v, prev_v) in (derived_effects or {}).items():
            cleared[field_name] = cur_v - prev_v
            citations[field_name] = make_derived_cite(tag, cur_v, prev_v)

    return base.model_copy(
        update=dict(
            symbol=_SYM,
            source="edgar",
            period_kind=period_kind,
            fiscal_start=span[0],
            fiscal_date=span[1],
            currency="USD",
            currency_confirmed=True,
            operating_cash_flow=cfo,
            citations=citations,
            **cleared,
        )
    )


def test_working_capital_and_partial_derived_quarter() -> None:
    fy_doc = _generic_ixbrl(
        _F10K,
        [(_FY, "FY26")],
        [
            ("us-gaap:NetIncomeLoss", "Net income", [100]),
            ("heading", "Changes in operating assets and liabilities:"),
            (
                "us-gaap:IncreaseDecreaseInPrepaidDeferredExpenseAndOtherAssets",
                "Prepaid expenses and other assets",
                [(-577, 577)],
            ),
            (
                "us-gaap:IncreaseDecreaseInAccruedLiabilitiesAndOtherOperatingLiabilities",
                "Accrued and other current liabilities",
                [5257],
            ),
            ("us-gaap:NetCashProvidedByUsedInOperatingActivities", "Operating cash", [5934]),
        ],
    )
    p_fy = _run(
        [_income(_FY, 100e6)],
        [_generic_flow(_FY, 5934e6)],
        _client([_F10K], {_F10K_URL: fy_doc}),
    ).periods[0]
    assert p_fy.net_to_cash.status == "balanced" and p_fy.net_to_cash.residual == 0.0
    assert p_fy.metrics["working_capital_observed_cash_effect"] == 5834e6
    prepaid = p_fy.inputs["increase_in_prepaid_and_other_assets"].citation
    accrued = p_fy.inputs["increase_in_accrued_and_other_operating_liabilities"].citation
    assert prepaid.raw_value == -577e6 and prepaid.formula == "-raw_value"
    assert prepaid.cell is not None and prepaid.cell.displayed == "577"
    assert accrued.raw_value == 5257e6 and accrued.formula is None
    assert accrued.cell is not None and accrued.cell.displayed == "5,257"

    m9_doc = _generic_ixbrl(
        _F10K,
        [(_FY, "9M")],
        [
            ("us-gaap:NetIncomeLoss", "Net income", [1000]),
            (
                "us-gaap:UnrealizedGainLossOnDerivatives",
                "Losses from derivatives, net",
                [(-829, 829)],
            ),
            ("heading", "Changes in operating assets and liabilities:"),
            (
                "us-gaap:IncreaseDecreaseInPrepaidDeferredExpenseAndOtherAssets",
                "Prepaid expenses and other assets",
                [(7846, -7846)],
            ),
            (
                "us-gaap:IncreaseDecreaseInAccruedLiabilitiesAndOtherOperatingLiabilities",
                "Accrued and other current liabilities",
                [9666],
            ),
            ("us-gaap:NetCashProvidedByUsedInOperatingActivities", "Operating cash", [3649]),
        ],
    )
    m6_doc = _generic_ixbrl(
        _F9M,
        [(_M9, "6M")],
        [
            ("us-gaap:NetIncomeLoss", "Net income", [700]),
            ("heading", "Changes in operating assets and liabilities:"),
            (
                "us-gaap:IncreaseDecreaseInPrepaidDeferredExpenseAndOtherAssets",
                "Prepaid expenses and other assets",
                [(6480, -6480)],
            ),
            (
                "us-gaap:IncreaseDecreaseInAccruedLiabilitiesAndOtherOperatingLiabilities",
                "Accrued and other current liabilities",
                [8015],
            ),
            ("us-gaap:NetCashProvidedByUsedInOperatingActivities", "Operating cash", [2235]),
        ],
    )
    p_q3 = _run(
        [_income(_Q4, 300e6, "quarterly")],
        [
            _generic_flow(
                _Q4,
                1414e6,
                period_kind="quarterly",
                derived=(_M9, _F9M.filing_date, 3649e6, 2235e6),
            )
        ],
        _client([_F10K, _F9M], {_F10K_URL: m9_doc, _F9M_URL: m6_doc}),
    ).periods[0]
    assert p_q3.net_to_cash.status == "unexplained" and p_q3.net_to_cash.residual == 829e6
    assert p_q3.net_to_cash.effects["increase_in_prepaid_and_other_assets"] == -1366e6
    assert p_q3.net_to_cash.effects["increase_in_accrued_and_other_operating_liabilities"] == 1651e6
    assert (
        p_q3.inputs["increase_in_prepaid_and_other_assets"].citation.formula == "previous - current"
    )
    assert (
        p_q3.inputs["increase_in_accrued_and_other_operating_liabilities"].citation.formula
        == "current - previous"
    )


@pytest.mark.parametrize("case", ["meta", "googl"])
def test_meta_and_googl_operating_adjustments(case: str) -> None:
    if case == "meta":
        ix_doc = _generic_ixbrl(
            _F10K,
            [(_FY, "2025"), (_FY25, "2024")],
            [
                ("us-gaap:NetIncomeLoss", "Net income", [100, 80]),
                (
                    "us-gaap:ImpairmentOfLongLivedAssetsHeldForUse",
                    "Impairment charges for facilities consolidation",
                    ["zero_dash", 383],
                ),
                (
                    "meta:UnrealizedGainLossOnMarketableAndNonmarketableEquityInvestments",
                    "Unrealized (gain) and loss on equity investments",
                    [(50, -50), (-20, 20)],
                ),
                ("heading", "Changes in operating assets and liabilities:"),
                (
                    "us-gaap:IncreaseDecreaseInPrepaidDeferredExpenseAndOtherAssets",
                    "Prepaid expenses and other current assets",
                    [(30, -30), (-15, 15)],
                ),
                (
                    "us-gaap:IncreaseDecreaseInOtherOperatingAssets",
                    "Other assets",
                    [(10, -10), (5, -5)],
                ),
                (
                    "us-gaap:IncreaseDecreaseInAccountsPayableTrade",
                    "Accounts payable",
                    [40, -10],
                ),
                ("us-gaap:NetCashProvidedByUsedInOperatingActivities", "Operating cash", [50, 483]),
            ],
        )
        q = _run(
            [_income(_FY, 100e6), _income(_FY25, 80e6)],
            [
                _generic_flow(
                    _FY,
                    50e6,
                    effects={
                        "increase_in_other_operating_assets": (
                            "us-gaap:IncreaseDecreaseInOtherOperatingAssets",
                            10e6,
                        )
                    },
                ),
                _generic_flow(
                    _FY25,
                    483e6,
                    effects={
                        "increase_in_other_operating_assets": (
                            "us-gaap:IncreaseDecreaseInOtherOperatingAssets",
                            5e6,
                        )
                    },
                ),
            ],
            _client([_F10K], {_F10K_URL: ix_doc}),
        )
        p25, p24 = q.periods
        assert p25.net_to_cash.status == "balanced" and p25.net_to_cash.residual == 0.0
        assert p24.net_to_cash.status == "balanced" and p24.net_to_cash.residual == 0.0
        imp25 = p25.inputs["long_lived_asset_impairment"].citation
        assert imp25.raw_value == 0.0 and imp25.cell is not None and imp25.cell.displayed == "—"
        assert p24.net_to_cash.effects["long_lived_asset_impairment"] == 383e6
        assert p25.net_to_cash.effects["unrealized_equity_investment_gain_loss"] == -50e6
        assert p24.net_to_cash.effects["unrealized_equity_investment_gain_loss"] == 20e6
        assert p25.net_to_cash.effects["increase_in_prepaid_and_other_assets"] == -30e6
        assert p25.net_to_cash.effects["increase_in_accounts_payable_trade"] == 40e6
    else:
        ix_doc = _generic_ixbrl(
            _F10K,
            [(_FY, "2025")],
            [
                ("us-gaap:NetIncomeLoss", "Net income", [100]),
                ("us-gaap:Depreciation", "Depreciation of property and equipment", [200]),
                (
                    "us-gaap:DebtAndEquitySecuritiesGainLoss",
                    "Loss (gain) on debt and equity securities, net",
                    [(50, -50)],
                ),
                ("heading", "Changes in operating assets and liabilities:"),
                ("us-gaap:IncreaseDecreaseInIncomeTaxes", "Income taxes, net", [(-3226, -3226)]),
                (
                    "us-gaap:IncreaseDecreaseInAccruedLiabilities",
                    "Accrued expenses and other liabilities",
                    [150],
                ),
                (
                    "goog:IncreaseDecreaseInAccruedRevenueShare",
                    "Accrued revenue share",
                    [90],
                ),
                (
                    "us-gaap:NetCashProvidedByUsedInOperatingActivities",
                    "Operating cash",
                    [-2736],
                ),
            ],
        )
        p = _run(
            [_income(_FY, 100e6)],
            [
                _generic_flow(
                    _FY,
                    -2736e6,
                    effects={
                        "increase_in_accrued_liabilities": (
                            "us-gaap:IncreaseDecreaseInAccruedLiabilities",
                            150e6,
                        )
                    },
                )
            ],
            _client([_F10K], {_F10K_URL: ix_doc}),
        ).periods[0]
        assert p.net_to_cash.status == "balanced" and p.net_to_cash.residual == 0.0
        assert p.net_to_cash.effects["depreciation_of_ppe"] == 200e6
        sec = p.inputs["debt_and_equity_securities_gain_loss"].citation
        assert sec.raw_value == 50e6 and sec.formula == "-raw_value"
        tax = p.inputs["increase_in_income_taxes"].citation
        assert tax.raw_value == -3226e6 and tax.formula is None
        assert tax.cell is not None and tax.cell.displayed == "(3,226)"
        assert p.net_to_cash.effects["increase_in_accrued_revenue_share"] == 90e6


@pytest.mark.parametrize(
    ("mode", "expected_status", "expected_residual", "forbidden_keys"),
    [
        ("wrong_ns_depreciation", "unexplained", 200e6, {"depreciation_of_ppe"}),
        ("wrong_ns_rev_share", "unexplained", 90e6, {"increase_in_accrued_revenue_share"}),
        ("wrong_section_prepaid", "unexplained", -30e6, {"increase_in_prepaid_and_other_assets"}),
        ("wrong_section_depreciation", "unexplained", 200e6, {"depreciation_of_ppe"}),
        ("mismatched_label", "unexplained", 200e6, {"depreciation_of_ppe"}),
        ("blocked_off_statement_da", "unexplained", 150e6, {"depreciation_of_ppe"}),
        (
            "blocked_off_statement_inv",
            "unexplained",
            -60e6,
            {"debt_and_equity_securities_gain_loss", "unrealized_equity_investment_gain_loss"},
        ),
        ("blocked_off_statement_ap", "unexplained", 30e6, {"increase_in_accounts_payable_trade"}),
        ("same_tag_dedup_direct", "balanced", 0.0, {"increase_in_accounts_payable_trade"}),
        ("same_tag_dedup_derived", "balanced", 0.0, {"increase_in_accounts_payable_trade"}),
    ],
)
def test_r149_guardrails_prevent_double_counting_and_scope_errors(
    mode: str, expected_status: str, expected_residual: float, forbidden_keys: set[str]
) -> None:
    ni_row: _RowSpec = ("us-gaap:NetIncomeLoss", "Net income", [100])
    wc_hdr: _RowSpec = ("heading", "Changes in operating assets and liabilities:")
    effects: dict[str, tuple[str, float]] = {}

    if mode == "same_tag_dedup_derived":
        docs = {
            _F10K_URL: _generic_ixbrl(
                _F10K,
                [(_FY, "FY")],
                [
                    ni_row,
                    wc_hdr,
                    ("us-gaap:IncreaseDecreaseInAccountsPayableTrade", "Accounts payable", [100]),
                    ("us-gaap:NetCashProvidedByUsedInOperatingActivities", "CFO", [200]),
                ],
            ),
            _F9M_URL: _generic_ixbrl(
                _F9M,
                [(_M9, "9M")],
                [
                    ("us-gaap:NetIncomeLoss", "Net income", [75]),
                    wc_hdr,
                    ("us-gaap:IncreaseDecreaseInAccountsPayableTrade", "Accounts payable", [60]),
                    ("us-gaap:NetCashProvidedByUsedInOperatingActivities", "CFO", [135]),
                ],
            ),
        }
        p = _run(
            [_income(_Q4, 25e6, "quarterly")],
            [
                _generic_flow(
                    _Q4,
                    65e6,
                    period_kind="quarterly",
                    derived=(_M9, _F9M.filing_date, 200e6, 135e6),
                    derived_effects={
                        "increase_in_payables": (
                            "us-gaap:IncreaseDecreaseInAccountsPayableTrade",
                            100e6,
                            60e6,
                        )
                    },
                )
            ],
            _client([_F10K, _F9M], docs),
        ).periods[0]
        assert p.net_to_cash.status == expected_status
        assert p.net_to_cash.residual == expected_residual
        assert not (forbidden_keys & p.net_to_cash.effects.keys())
        return

    if mode == "wrong_ns_depreciation":
        rows: list[_RowSpec] = [
            ni_row,
            ("xyz:Depreciation", "Depreciation of property and equipment", [200]),
        ]
        cfo = 300
    elif mode == "wrong_ns_rev_share":
        rows = [
            ni_row,
            wc_hdr,
            ("us-gaap:IncreaseDecreaseInAccruedRevenueShare", "Accrued revenue share", [90]),
        ]
        cfo = 190
    elif mode == "wrong_section_prepaid":
        rows = [
            ni_row,
            (
                "us-gaap:IncreaseDecreaseInPrepaidDeferredExpenseAndOtherAssets",
                "Prepaid expenses and other assets",
                [(30, -30)],
            ),
            wc_hdr,
        ]
        cfo = 70
    elif mode == "wrong_section_depreciation":
        rows = [
            ni_row,
            wc_hdr,
            ("us-gaap:Depreciation", "Depreciation of property and equipment", [200]),
        ]
        cfo = 300
    elif mode == "mismatched_label":
        rows = [ni_row, ("us-gaap:Depreciation", "Amortization", [200])]
        cfo = 300
    elif mode == "blocked_off_statement_da":
        rows = [ni_row, ("us-gaap:Depreciation", "Depreciation of property and equipment", [200])]
        cfo = 300
        effects["depreciation_and_amortization"] = ("us-gaap:DepreciationAndAmortization", 50e6)
    elif mode == "blocked_off_statement_inv":
        rows = [
            ni_row,
            (
                "us-gaap:DebtAndEquitySecuritiesGainLoss",
                "Loss (gain) on debt and equity securities, net",
                [(50, -50)],
            ),
            (
                "meta:UnrealizedGainLossOnMarketableAndNonmarketableEquityInvestments",
                "Unrealized gain on equity investments",
                [(20, -20)],
            ),
        ]
        cfo = 30
        effects["investment_gain_loss"] = ("us-gaap:GainLossOnInvestments", 10e6)
    elif mode == "blocked_off_statement_ap":
        rows = [
            ni_row,
            wc_hdr,
            ("us-gaap:IncreaseDecreaseInAccountsPayableTrade", "Accounts payable", [40]),
        ]
        cfo = 140
        effects["increase_in_payables"] = ("us-gaap:IncreaseDecreaseInAccountsPayable", 10e6)
    else:
        rows = [
            ni_row,
            wc_hdr,
            ("us-gaap:IncreaseDecreaseInAccountsPayableTrade", "Accounts payable", [40]),
        ]
        cfo = 140
        effects["increase_in_payables"] = ("us-gaap:IncreaseDecreaseInAccountsPayableTrade", 40e6)

    rows.append(("us-gaap:NetCashProvidedByUsedInOperatingActivities", "CFO", [cfo]))
    p = _run(
        [_income(_FY, 100e6)],
        [_generic_flow(_FY, cfo * 1e6, effects=effects)],
        _client([_F10K], {_F10K_URL: _generic_ixbrl(_F10K, [(_FY, "FY")], rows)}),
    ).periods[0]
    assert p.net_to_cash.status == expected_status
    assert p.net_to_cash.residual == expected_residual
    assert not (forbidden_keys & p.net_to_cash.effects.keys())
