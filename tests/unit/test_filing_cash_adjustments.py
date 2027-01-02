from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any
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
