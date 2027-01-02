from datetime import date
from pathlib import Path
from unittest.mock import patch

import pytest

from onefinance.core.debt import debt_report
from onefinance.core.debt_covenants import covenant_tests
from onefinance.core.errors import InvalidArgumentError
from tests.unit.test_exhibits import FILING, HOME, doc
from tests.unit.test_research import research_client

REPORT = FILING.model_copy(
    update={"form_type": "10-K", "period_end": date(2025, 12, 31), "cik": "0000000123"}
)


def _context(key: str, *, start: str = "", member: str = "", issuer: str = "123") -> str:
    dimension = (
        f'<xbrldi:explicitMember dimension="us-gaap:InstrumentAxis">'
        f"{member}</xbrldi:explicitMember>"
        if member
        else ""
    )
    dates = (
        f"<xbrli:startDate>{start}</xbrli:startDate><xbrli:endDate>2025-12-31</xbrli:endDate>"
        if start
        else "<xbrli:instant>2025-12-31</xbrli:instant>"
    )
    return (
        f'<xbrli:context id="{key}"><xbrli:identifier>{issuer}</xbrli:identifier>'
        f"{dimension}{dates}</xbrli:context>"
    )


def _amount(tag: str, amount: int, context: str = "end", unit: str = "usd") -> str:
    scale = -2 if unit == "pct" else 6
    sign = 'sign="-"' if amount < 0 else ""
    return (
        f'<ix:nonFraction name="us-gaap:{tag}" contextRef="{context}" '
        f'unitRef="{unit}" scale="{scale}" {sign}>{abs(amount)}</ix:nonFraction>'
    )


def _markup(extra: str = "") -> str:
    contexts = "".join(
        [
            _context("end"),
            _context("other", issuer="456"),
            _context("year", start="2025-01-01"),
            _context("q", start="2025-10-01"),
            _context("loan", member="abc:FloatingRateNotesMember"),
        ]
    )
    years = (
        "InNextTwelveMonths",
        "InYearTwo",
        "InYearThree",
        "InYearFour",
        "InYearFive",
        "AfterYearFive",
    )
    payments = "".join(
        f"<tr><td>{2026 + i}</td><td>"
        f"{_amount('LongTermDebtMaturitiesRepaymentsOfPrincipal' + suffix, 10)}</td></tr>"
        for i, suffix in enumerate(years)
    )
    return f"""<html><body><ix:header>{contexts}
    <xbrli:unit id="usd"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit>
    <xbrli:unit id="pct"><xbrli:measure>xbrli:pure</xbrli:measure></xbrli:unit></ix:header>
    <table>{payments}
    <tr><td>Total principal</td><td>{_amount("DebtInstrumentCarryingAmount", 60)}</td></tr>
    <tr><td>2026</td><td>{_amount("LongTermDebtPrincipalAndInterestPaymentsYearOne", 12)}</td></tr>
    </table>
    <table><tr><td>Convertible floating-rate notes due 2029</td>
    <td>{_amount("DebtInstrumentCarryingAmount", 25, "loan")}</td>
    <td>{_amount("DebtInstrumentFaceAmount", 20, "loan")}</td>
    <td>{_amount("DebtInstrumentInterestRateStatedPercentage", 4, "loan", "pct")}</td>
    <td>{_amount("DebtInstrumentInterestRateEffectivePercentage", 5, "loan", "pct")}</td></tr>
    <tr><td>Interest expense</td><td>{_amount("InterestExpense", -4, "year")}</td></tr></table>
    {_amount("OperatingIncomeLoss", 2, "q")}{_amount("OperatingIncomeLoss", 12, "year")}
    {_amount("InterestPaidNet", 3, "year")}{_amount("CashAndCashEquivalentsAtCarryingValue", 15)}
    {_amount("CashAndCashEquivalentsAtCarryingValue", 80, "other")}
    {_amount("LongTermDebtCurrent", 8)}{_amount("LongTermDebt", 59)}
    {_amount("LineOfCreditFacilityRemainingBorrowingCapacity", 42)}
    {extra}</body></html>"""


def test_debt_schedule_and_separate_exposures(tmp_path: Path) -> None:
    text = "A revolving credit facility has financial covenants."
    with (
        research_client(tmp_path) as client,
        patch.object(client, "get_sec_filings", return_value=[REPORT]),
        patch(
            "onefinance.core.filing_tables.document",
            return_value=doc(HOME + "doc.htm", _markup(), text),
        ),
    ):
        (report,) = client.get_filing_tables("ABC", scope="debt", shock_bps=150).debt
    assert report.scheduled_principal == 60e6 and report.principal_residual == 0
    assert report.balances["long_term_debt"].value == 59e6
    assert report.balances["current_portion"].value == 8e6
    assert report.balances["unused_credit"].value == 42e6
    assert report.cash_to_next_principal == 1.5 and report.operating_interest_coverage == 3
    first = report.maturities[0]
    assert first.year_label == 2026 and first.implied_interest == 2e6
    assert first.annual_refinancing_interest_change == 150000
    assert report.flows["cash_interest_excluding_capitalized"].value == 3e6
    (note,) = report.instruments
    assert (
        note.convertible
        and note.carrying_amount.value == 25e6
        and report.face_amounts[0].value == 20e6
    )
    assert note.stated_rates_pct == [4] and note.effective_rates_pct == [5]
    assert report.rate_mix[0].floating_annual_interest_change_proxy == 375000
    assert {p.topic for p in report.passages} == {"revolver", "covenant"}
    assert all(text[p.start : p.end] == p.text for p in report.passages)


def test_conflicting_maturity_and_mismatched_period_block_arithmetic() -> None:
    extra = _amount("LongTermDebtMaturitiesRepaymentsOfPrincipalInNextTwelveMonths", 11)
    html = _markup(extra).replace(_amount("OperatingIncomeLoss", 12, "year"), "")
    report = debt_report(REPORT, doc(HOME + "doc.htm", html), 0)
    assert report.scheduled_principal is None and report.cash_to_next_principal is None
    assert report.maturities[0].annual_refinancing_interest_change is None
    assert (
        report.operating_interest_coverage is None and "interest_period_mismatch" in report.issues
    )
    assert report.rate_mix[0].floating_annual_interest_change_proxy == 0


def test_prospectus_keeps_conversion_out_of_actual_debt() -> None:
    markup = """<table><tr><td></td><th colspan="3">As of September 30, 2025</th></tr>
        <tr><td></td><td>Actual</td><td>ProForma</td><td>Pro Forma As Adjusted</td></tr>
        <tr><td>(in millions)</td></tr>
        <tr><td>Convertible notes payable</td><td>$85</td><td>$60</td><td>$31</td></tr></table>
        <table><tr><td></td><td>As of September 30, 2025</td></tr>
        <tr><td></td><td>Class A Common Stock (Outstanding)</td></tr>
        <tr><td>Pro forma adjustments</td></tr>
        <tr><td>Preferred stock conversion</td><td>40,000</td></tr>
        <tr><td>Convertible notes conversion</td><td>1,500</td></tr></table>"""
    report = debt_report(
        FILING.model_copy(update={"form_type": "424B4"}), doc(HOME + "doc.htm", markup), 100
    )
    (bridge,) = report.convertible_note_offering
    assert (
        bridge.as_of == date(2025, 9, 30)
        and bridge.pro_forma == 60e6
        and bridge.pro_forma_change == -25e6
    )
    (shares,) = report.pro_forma_conversion_shares
    assert shares.shares == 1500 and shares.as_of == bridge.as_of
    assert not report.balances and report.scheduled_principal is None


@pytest.mark.parametrize("context", ["loan", "end"])
def test_foreign_face_needs_explicit_matching_dollar_equivalent(context: str) -> None:
    extra = f"""<table><tr><td>Notes</td><td>Principal</td><td>USD equivalent</td></tr>
    <tr><td>2037</td><td>{_amount("DebtInstrumentFaceAmount", 50, "loan", "eur")}</td>
    <td>{_amount("DebtInstrumentFaceAmount", 56, context)}</td></tr></table>
    {_amount("LongTermDebt", 80, "end", "eur")}"""
    html = _markup(extra).replace(
        "</ix:header>",
        '<xbrli:unit id="eur"><xbrli:measure>iso4217:EUR</xbrli:measure></xbrli:unit></ix:header>',
    )
    result = debt_report(REPORT, doc(HOME + "doc.htm", html), 100)
    (fx,) = result.foreign_face_amounts
    assert fx.currency == "EUR" and fx.face.value == 50e6
    assert [r.value for r in result.face_amounts] == [20e6]
    assert result.balances["long_term_debt"].value == 59e6
    if context == "loan":
        assert fx.usd_equivalent and fx.usd_equivalent.value == 56e6
        assert fx.implied_usd_per_unit == pytest.approx(1.12)
    else:
        assert fx.usd_equivalent is None and fx.implied_usd_per_unit is None
        assert "foreign_face_without_usd_equivalent" in result.issues


@pytest.mark.parametrize(
    ("rate", "terms", "amount", "expected"),
    [
        ("Floating", "Pay fixed receive floating", 4, 16e6),
        ("Fixed", "Pay variable receive fixed", 4, 4e6),
        ("Fixed", "Pay floating receive fixed cross-currency", 4, None),
        ("Fixed", "Pay floating receive fixed", 21, None),
        ("Fixed", "Pay floating", 4, None),
    ],
)
def test_swap_requires_both_legs_on_matching_principal(
    rate: str, terms: str, amount: int, expected: float | None
) -> None:
    extra = f"""<table><tr><td>Debt</td><td>Outstanding principal</td><td>{terms} swaps</td></tr>
    <tr><td>{rate}-rate notes</td><td>{_amount("DebtInstrumentFaceAmount", 20, "loan")}</td>
    <td>{_amount("InterestRateSwapNotionalAmount", amount, "loan")}</td></tr>
    <tr><td>Other</td><td>{_amount("DebtInstrumentFaceAmount", 20, "loan")}</td>
    <td>{_amount("InterestRateSwapNotionalAmount", 5, "end")}</td></tr></table>"""
    html = _markup(extra).replace("abc:FloatingRateNotesMember", "abc:SeniorNotesMember")
    report = debt_report(REPORT, doc(HOME + "doc.htm", html), 100)
    (swap,) = report.swap_exposures
    assert swap.notional.value == amount * 1e6
    assert swap.floating_face_after_swap == expected
    assert swap.direction == ("pay_fixed" if rate == "Floating" else "pay_floating")
    assert "unmatched_swap_scope_or_direction" in report.issues
    assert report.rate_mix[0].floating_annual_interest_change_proxy == 250000


@pytest.mark.parametrize(
    ("metric", "limit", "operator", "headroom"),
    [
        ("total leverage ratio", "total leverage ratio of less than 3.0x", "<", 0.7),
        ("net leverage ratio", "maximum net leverage ratio of 2.00 to 1.00", "<=", -0.3),
        ("interest coverage ratio", "minimum interest coverage ratio of 1.5:1", ">=", 0.8),
    ],
)
def test_covenant_distance_uses_filed_test_and_preserves_strict_comparison(
    metric: str, limit: str, operator: str, headroom: float
) -> None:
    sentence = (
        f"As of December 31, 2025, our {metric} under the credit agreement was 2.30x, "
        f"compared with a required {limit}."
    )
    text = f"Note 5.\n   {sentence}\n{sentence}"
    (test,) = covenant_tests(text, REPORT.period_end)
    assert text[test.start : test.end] == test.text == sentence
    assert test.as_of == REPORT.period_end and test.actual_x == 2.3
    assert test.operator == operator and test.headroom_x == headroom


@pytest.mark.parametrize(
    "evidence",
    [
        "We were in compliance",
        "As of December 31, 2024, our leverage ratio under the credit agreement was 2x",
        "As of December 31, 2025, our net leverage ratio under the credit agreement was 2x",
        "As of December 31, 2025, our leverage ratio was 2x",
        "As of December 31, 2025, our leverage ratio under the credit agreement was 2x, "
        "but the maximum may increase to 4x",
    ],
)
def test_covenant_no_inferred_compliance_or_mismatched_headroom(evidence: str) -> None:
    text = f"{evidence}, with a covenant requiring a maximum leverage ratio of 3.5x."
    (test,) = covenant_tests(text, REPORT.period_end)
    assert test.threshold_x == 3.5
    assert test.headroom_x is None and test.actual_x is None and test.exclusion


@pytest.mark.parametrize("scope,shock", [("debt", float("nan")), ("debt", 10001), ("tables", 100)])
def test_invalid_shock(tmp_path: Path, scope: str, shock: float) -> None:
    with research_client(tmp_path) as client, pytest.raises(InvalidArgumentError):
        client.get_filing_tables("ABC", scope=scope, shock_bps=shock)


def _facility_markup(rows: str, contexts: str) -> str:
    return _markup(f"<table>{rows}</table>").replace("</ix:header>", contexts + "</ix:header>")


def test_gross_exposure_combines_only_verified_nonoverlapping_facilities() -> None:
    contexts = _context("abl", member="abc:AblFacilityMember") + _context(
        "rev", member="abc:RevolverMember"
    )
    rows = "".join(
        f"<tr><td>{label}</td><td>{_amount(tag, value, ctx)}</td></tr>"
        for label, tag, value, ctx in [
            ("ABL limit", "LineOfCreditFacilityMaximumBorrowingCapacity", 100, "abl"),
            ("ABL used", "LineOfCredit", 30, "abl"),
            ("ABL unused", "LineOfCreditFacilityRemainingBorrowingCapacity", 70, "abl"),
            ("Revolver limit", "LineOfCreditFacilityMaximumBorrowingCapacity", 50, "rev"),
            ("Revolver used", "LineOfCredit", 10, "rev"),
            ("Revolver unused", "LineOfCreditFacilityRemainingBorrowingCapacity", 40, "rev"),
            ("ABL limit repeated", "LineOfCreditFacilityMaximumBorrowingCapacity", 100, "abl"),
        ]
    )
    report = debt_report(REPORT, doc(HOME + "doc.htm", _facility_markup(rows, contexts)), 100)
    gross = report.gross_exposure
    assert gross.status == "verified" and not gross.overlapping
    assert (gross.total_limit, gross.total_used, gross.total_unused) == (150e6, 40e6, 110e6)
    assert [f.status for f in gross.facilities] == ["verified", "verified"]


def test_gross_exposure_never_combines_overlapping_facilities() -> None:
    nested = (
        '<xbrli:context id="abl-us"><xbrli:identifier>123</xbrli:identifier>'
        '<xbrldi:explicitMember dimension="us-gaap:InstrumentAxis">abc:AblFacilityMember'
        '</xbrldi:explicitMember><xbrldi:explicitMember dimension="srt:SegmentAxis">'
        "abc:UsMember</xbrldi:explicitMember>"
        "<xbrli:instant>2025-12-31</xbrli:instant></xbrli:context>"
    )
    contexts = _context("abl", member="abc:AblFacilityMember") + nested
    rows = "".join(
        f"<tr><td>{label}</td><td>{_amount(tag, value, ctx)}</td></tr>"
        for label, tag, value, ctx in [
            ("ABL limit", "LineOfCreditFacilityMaximumBorrowingCapacity", 100, "abl"),
            ("ABL used", "LineOfCredit", 30, "abl"),
            ("ABL unused", "LineOfCreditFacilityRemainingBorrowingCapacity", 60, "abl"),
            ("ABL US limit", "LineOfCreditFacilityMaximumBorrowingCapacity", 80, "abl-us"),
        ]
    )
    report = debt_report(REPORT, doc(HOME + "doc.htm", _facility_markup(rows, contexts)), 100)
    gross = report.gross_exposure
    assert gross.overlapping and gross.status == "overlapping_not_combined"
    assert gross.total_limit is None and gross.total_used is None
    assert "overlapping_facilities_not_combined" in report.issues
    mismatch = next(f for f in gross.facilities if f.residual is not None)
    assert mismatch.status == "mismatch" and mismatch.residual == 10e6
    assert "facility_capacity_mismatch" in report.issues


@pytest.mark.parametrize(
    ("hedge", "status", "mismatches"),
    [
        (
            "The interest rate swap resets quarterly based on SOFR with a floor of 0.50% "
            "and a cap of 5.00%.",
            "matched",
            [],
        ),
        (
            "The interest rate swap resets monthly based on SOFR with a floor of 0.25%.",
            "mismatch",
            [
                "reset_frequency: contract quarterly vs hedge monthly",
                "floor_pct: contract 0.5 vs hedge 0.25",
            ],
        ),
        ("The interest rate swap has a notional amount of $10 million.", "incomplete", []),
    ],
)
def test_reset_reconciliation_contract_vs_hedge(
    hedge: str, status: str, mismatches: list[str]
) -> None:
    text = (
        "Borrowings under the term loan bear interest at three-month term SOFR, "
        "reset quarterly, subject to an interest rate floor of 0.50% and an "
        f"interest rate cap of 5.00%. {hedge}"
    )
    report = debt_report(REPORT, doc(HOME + "doc.htm", _markup(), text), 100)
    result = report.reset_reconciliation
    assert result.status == status and result.mismatches == mismatches
    assert result.contract[0].reset_frequency == "quarterly"
    assert result.contract[0].floor_pct == 0.5 and result.contract[0].cap_pct == 5.0
    assert all(text[t.start : t.end] == t.text for t in result.contract + result.hedge)


def test_covenant_schedule_matches_tables_and_paragraphs_by_agreement() -> None:
    from onefinance.core.debt_covenants import covenant_schedule

    text = (
        "2023 Credit Agreement\nTerm Loan B facility\n"
        "Maximum total leverage ratio | 4.50x | through December 31, 2025\n"
        "The credit agreement requires a maximum total leverage ratio of 4.00x "
        "from January 1, 2026.\n"
        "Under the 2024 Loan Agreement, the revolving credit facility requires a "
        "minimum interest coverage ratio of 2.00x."
    )
    schedule = covenant_schedule(text, REPORT.period_end)
    leverage = [e for e in schedule if e.metric == "total leverage ratio"]
    assert [(e.threshold_x, e.applicable, e.exclusion) for e in leverage] == [
        (4.5, True, None),
        (4.0, False, "outside_effective_range"),
    ]
    assert leverage[0].agreement == "2023 credit agreement"
    assert leverage[0].facility == "term loan b"
    assert leverage[0].effective_to == REPORT.period_end
    assert leverage[1].effective_from == date(2026, 1, 1)
    (coverage,) = [e for e in schedule if e.metric == "interest coverage ratio"]
    assert coverage.agreement == "2024 loan agreement"
    assert coverage.facility == "revolving credit facility" and coverage.applicable
    assert all(text[e.start : e.end] == e.text for e in schedule)


@pytest.mark.parametrize(
    ("extra", "exclusion", "headroom"),
    [
        (
            "The lenders waived the total leverage ratio covenant through March 31, 2026.",
            "waiver_in_effect",
            None,
        ),
        (
            "The lenders waived the total leverage ratio covenant through September 30, 2025.",
            None,
            0.6,
        ),
        (
            "Following a material acquisition, the maximum total leverage ratio may "
            "step up by 0.50x for two quarters.",
            "step_up_unverified",
            None,
        ),
        (
            "Following a material acquisition, the maximum total leverage ratio may "
            "step up by 0.50x through September 30, 2025.",
            None,
            0.6,
        ),
    ],
)
def test_covenant_waiver_and_step_up_tested_before_headroom(
    extra: str, exclusion: str | None, headroom: float | None
) -> None:
    text = (
        "As of December 31, 2025, our total leverage ratio under the credit "
        "agreement was 3.90x, compared with a required maximum total leverage "
        f"ratio of 4.50x.\n{extra}"
    )
    report = debt_report(REPORT, doc(HOME + "doc.htm", _markup(), text), 100)
    (test,) = [t for t in report.covenant_tests if t.threshold_x == 4.5]
    assert test.exclusion == exclusion and test.headroom_x == headroom
    (entry,) = report.covenant_schedule
    assert entry.applicable is (exclusion is None) and entry.exclusion == exclusion
