from pathlib import Path
from unittest.mock import patch

import pytest

from onefinance.core.errors import InvalidArgumentError
from onefinance.core.operating_metrics import operating_metrics
from onefinance.core.segments import segment_periods
from tests.unit.test_exhibits import FILING, HOME, doc
from tests.unit.test_research import research_client

HTML = """<?xml version="1.0" encoding="ASCII"?>
<html><body><ix:header>
<xbrli:context id="current"><xbrldi:explicitMember dimension="region">West</xbrldi:explicitMember>
<xbrli:period><xbrli:startDate>2025-01-01</xbrli:startDate>
<xbrli:endDate>2025-12-31</xbrli:endDate></xbrli:period></xbrli:context>
<xbrli:unit id="usd"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit>
<ix:relationship fromRefs="f" toRefs="note"/></ix:header>
<p>Regional Results</p><p>(In millions)</p>
<!--separator--><div><table><tr><th rowspan="2">Region</th><th colspan="2">Year ended</th></tr>
<tr><td>2025</td><td>2024</td></tr>
<tr hidden><td>West excluded</td></tr><tr style="display: none"><td>West hidden</td></tr>
<tr><td>West</td><td><ix:nonFraction id="f" name="Sales" unitRef="usd"
 contextRef="current" scale="6">20</ix:nonFraction></td><td>10</td></tr>
</table></div><p>(1) Includes tax.</p><ix:footnote id="note">Unaudited</ix:footnote>
</body></html>"""


def test_cells(tmp_path: Path) -> None:
    report = FILING.model_copy(update={"form_type": "10-K"})
    with (
        research_client(tmp_path) as client,
        patch.object(client, "get_sec_filings", return_value=[report]),
        patch("onefinance.core.filing_tables.document", return_value=doc(HOME + "doc.htm", HTML)),
    ):
        page = client.get_filing_tables("ABC", query="WEST", limit=1, offset=1)
        assert page.next_offset == 2 and page.total_matches == 3
        c = page.cells[0]
        assert c.title == "Regional Results (In millions)" and c.title in c.unit_labels
        assert c.notes == ["(1) Includes tax."] and c.row_label == "West"
        assert (c.table, c.row, c.column) == (0, 2, 1)
        assert c.column_headers == ["Year ended", "2025"]
        fact = c.facts[0]
        assert fact["startdate"] == "2025-01-01" and fact["enddate"] == "2025-12-31"
        assert fact["dimension:region"] == "West" and fact["footnote:note"] == "Unaudited"
        assert fact["scale"] == "6" and fact["unit"] == "iso4217:USD"
        assert not client.get_filing_tables("ABC", table=1).cells


def test_search(tmp_path: Path) -> None:
    other = FILING.model_copy(update={"accession": "0000000123-26-000002"})
    text = "One\nA+B and more"
    with (
        research_client(tmp_path) as client,
        patch.object(client, "get_sec_filings", return_value=[other, FILING]),
        patch(
            "onefinance.core.filing_tables.document", return_value=doc(HOME + "doc.htm", HTML, text)
        ),
    ):
        r = client.get_filing_tables(
            "ABC", form="8-K", query="a+b", scope="text", filings=2, offset=1
        )
        assert r.total_matches == 2 and len(r.snippets) == 1
        h = r.snippets[0]
        assert h.accession == FILING.accession and text[h.match_start : h.match_end] == "A+B"
        assert text[h.start : h.end] == h.text
        p = client.get_filing_tables("ABC", form="8-K", query="West", filings=2, offset=2, limit=2)
        assert [c.accession for c in p.cells] == [other.accession, FILING.accession]
        with pytest.raises(InvalidArgumentError):
            client.get_filing_tables("ABC", filings=6)
        with pytest.raises(InvalidArgumentError):
            client.get_filing_tables("ABC", scope="text")


def _segments(prior: int, total: int = 100) -> str:
    contexts = []
    cells = []

    def amount(
        ref: str,
        value: int,
        business: str = "",
        consolidation: str = "",
        region: str = "",
        year: int = 2025,
        month: int = 1,
        metric: str = "Revenues",
    ) -> None:
        dims = "".join(
            f'<xbrldi:explicitMember dimension="us-gaap:{axis}Axis">'
            f"abc:{member}Member</xbrldi:explicitMember>"
            for axis, member in (
                ("StatementBusinessSegments", business),
                ("ConsolidationItems", consolidation),
                ("StatementGeographical", region),
            )
            if member
        )
        contexts.append(
            f'<xbrli:context id="{ref}">{dims}<xbrli:period>'
            f"<xbrli:startDate>{year}-{month:02}-01</xbrli:startDate>"
            f"<xbrli:endDate>{year}-12-31</xbrli:endDate></xbrli:period></xbrli:context>"
        )
        sign = 'sign="-"' if value < 0 else ""
        cells.append(
            f'<td><ix:nonFraction contextRef="{ref}" name="us-gaap:{metric}" '
            f'unitRef="usd" scale="6" {sign}>{abs(value)}</ix:nonFraction></td>'
        )

    amount("west", 60, "West", "OperatingSegments")
    amount("external", 55, "West", "OperatingSegmentsExcludingIntersegmentElimination")
    amount("east", 50, "East", "OperatingSegments")
    amount("corp", -4, consolidation="CorporateNonSegment")
    amount("elim", -6, consolidation="IntersegmentElimination")
    amount("both", -10, consolidation="EliminationsAndReconcilingItems")
    amount("geo", 100, region="US")
    amount("intersection", 45, "West", region="US")
    amount("total", total)
    amount("old", prior, "West", "OperatingSegments", year=2024)
    amount("q4", 7, "West", "OperatingSegments", year=2024, month=10)
    amount("income", -2, "West", metric="OperatingIncomeLoss")
    return (
        '<html><ix:header><xbrli:unit id="usd"><xbrli:measure>iso4217:USD</xbrli:measure>'
        "</xbrli:unit>"
        + "".join(contexts)
        + "</ix:header><table><tr>"
        + "".join(cells)
        + "</tr></table></html>"
    )


def test_segment_vintages_and_reconciliation(tmp_path: Path) -> None:
    other = FILING.model_copy(update={"accession": "0000000123-25-000002"})
    with (
        research_client(tmp_path) as client,
        patch.object(client, "get_sec_filings", return_value=[FILING, other]),
        patch(
            "onefinance.core.filing_tables.document",
            side_effect=[
                doc(HOME + "doc.htm", _segments(40)),
                doc(HOME + "old.htm", _segments(50, 98)),
            ],
        ),
    ):
        page = client.get_filing_tables("ABC", form="8-K", scope="segments", filings=2)
    current, geo, income, q4, old, earlier, *_ = page.segments
    assert current.accession == FILING.accession and earlier.accession == other.accession
    assert current.member_sum == 110_000_000 and current.reconciled
    assert [m.value for m in current.adjustments] == [-10_000_000]
    west, east = current.members
    assert west.mix_pct == 60 and west.growth_pct == 50 and west.prior_context == "old"
    assert west.prior_value == old.members[0].value and q4.start.month == 10
    assert east.growth_pct is None and (east.table, east.row, east.column) == (0, 0, 2)
    assert earlier.members[0].growth_pct == pytest.approx(20)
    assert earlier.residual == -2_000_000 and not earlier.reconciled
    assert geo.axis == "geography" and geo.member_sum == 100_000_000 and not geo.adjustments
    assert income.metric == "operating_income" and income.member_sum == -2_000_000
    assert income.reconciled is None and income.members[0].mix_pct is None
    assert "missing_total" in income.issues and page.metadata()["data_quality"] == "partial"


@pytest.mark.parametrize(
    ("case", "residual"),
    [
        ("complete", 0),
        ("unexplained", -1),
        ("wrong_period", -10),
        ("wrong_subtotal", -10),
        ("unsigned", -10),
        ("two_schedules", -10),
        ("other_currency", -10),
    ],
)
def test_segment_expense_schedule(case: str, residual: int) -> None:
    def amount(ref: str, tag: str, value: int, unit: str = "usd") -> str:
        number = (
            f'<ix:nonFraction contextRef="{ref}" name="{tag}" unitRef="{unit}" '
            f'scale="6">{abs(value)}</ix:nonFraction>'
        )
        return f"<td>({number})</td>" if value < 0 else f"<td>{number}</td>"

    header = (
        _segments(40)
        .split("<table>")[0]
        .replace("abc:CorporateNonSegmentMember", "us-gaap:CorporateNonSegmentMember")
        .replace(
            "</ix:header>",
            '<xbrli:unit id="eur"><xbrli:measure>iso4217:EUR</xbrli:measure>'
            "</xbrli:unit></ix:header>",
        )
    )
    op = "us-gaap:OperatingIncomeLoss"
    members = "<table><tr>" + amount("west", op, 60) + amount("east", op, 50) + "</tr></table>"
    total = amount("total", op, 99 if case == "unexplained" else 100)
    rows = [
        ("Segment operating income", amount("corp", op, 111 if case == "wrong_subtotal" else 110)),
        (
            "Stock-based compensation expense",
            amount(
                "corp",
                "us-gaap:AllocatedShareBasedCompensationExpense",
                5 if case == "unsigned" else -5,
            ),
        ),
        (
            "Unallocated operating expenses",
            amount(
                "q4" if case == "wrong_period" else "corp",
                "nvda:UnallocatedCorporateOperatingExpendituresAndOtherExpenses",
                -3,
            ),
        ),
        (
            "Acquisition-related and other costs",
            amount(
                "corp",
                "nvda:AcquisitionRelatedAndOtherCosts",
                -2,
                "eur" if case == "other_currency" else "usd",
            ),
        ),
        ("Interest expense", amount("corp", "us-gaap:InterestExpenseNonoperating", -6)),
    ]
    schedule = (
        "<table>" + "".join(f"<tr><td>{label}</td>{cell}</tr>" for label, cell in rows) + "</table>"
    )
    markup = (
        header
        + members * 2
        + f"<table><tr>{total}</tr></table>"
        + schedule * (2 if case == "two_schedules" else 1)
    )
    first, second = segment_periods(markup + "</html>", "test", None)
    assert first.duplicate_of_table is None and second.duplicate_of_table == first.table == 0
    assert first.residual == second.residual == residual * 1_000_000
    assert first.reconciled is (residual == 0)
    if residual == -10:
        assert not first.adjustments and first.segment_subtotal is None
        assert "unexplained_residual" in first.issues
    else:
        assert first.segment_subtotal and first.segment_subtotal.value == first.member_sum
        assert [c.value for c in first.adjustments] == [-5_000_000, -3_000_000, -2_000_000]
        cost = first.adjustments[1]
        assert (cost.table, cost.row, cost.column, cost.context) == (3, 2, 1, "corp")
        assert (cost.displayed, cost.tagged_value) == ("(3)", 3_000_000)


def test_metric_evidence_preserves_issuer_basis_and_distinguishes_mentions(tmp_path: Path) -> None:
    text = (
        "We define ARR as annualized active subscriptions.\n"
        "We expect remaining performance obligations to reach $3 billion next year."
    )
    table = """<html><p>Subscription data (in thousands)</p><table>
    <tr><th></th><th colspan="2">2025</th><th colspan="2">2024</th><th>2025 vs. 2024</th></tr>
    <tr><td>Annual recurring revenue</td><td>$</td><td>1,234</td>
    <td>$</td><td>900</td><td>334</td></tr>
    <tr><td>Dollar-based net retention rate</td><td>110</td><td>%</td><td>98%</td></tr>
    <tr><td>Comparable sales excluding fuel:</td></tr>
    <tr><td>Domestic</td><td>(2.4)</td><td>%</td><td>—</td></tr>
    <tr><td>Other:</td></tr><tr><td>Online</td><td>8</td><td>%</td></tr>
    </table></html>"""
    with (
        research_client(tmp_path) as client,
        patch.object(client, "get_sec_filings", return_value=[FILING]),
        patch(
            "onefinance.core.filing_tables.document",
            return_value=doc(HOME + "doc.htm", table, text),
        ),
    ):
        page = client.get_filing_tables("ABC", form="8-K", scope="metrics")
        by_key = {m.metric: m for m in page.metrics}
        arr = by_key["arr"]
        (row,) = arr.rows
        assert row.unit_labels == ["Subscription data (in thousands)"]
        assert [(v.headers, v.marker, v.amount) for v in row.values] == [
            (["2025"], "$", 1234),
            (["2024"], "$", 900),
        ]
        lead = arr.passages[0]
        assert lead.kind == "definition_candidate" and text[lead.start : lead.end] == lead.text
        assert [v.marker for v in by_key["retention"].rows[0].values] == ["%", "%"]
        (comparable,) = by_key["comparable_sales"].rows
        assert comparable.section == "Comparable sales excluding fuel:"
        assert [v.amount for v in comparable.values] == [-2.4]
        assert not by_key["rpo"].rows and by_key["rpo"].passages[0].kind == "numeric_mention"
        assert not by_key["rpo"].narrative_values
        assert page.metadata()["data_quality"] == "partial"
        with pytest.raises(InvalidArgumentError):
            client.get_filing_tables("ABC", scope="metrics", query="unknown")


def test_dated_company_and_commercial_balances_share_only_explicit_forecast() -> None:
    text = (
        "Revenue allocated to remaining performance obligations, which includes unearned "
        "revenue, was $48 billion as of June 30, 2025. Revenue allocated to remaining "
        "performance obligations related to the commercial portion of revenue was $25 billion "
        "as of June 30, 2025, with a weighted average duration of approximately 2.5 years. "
        "We expect to recognize approximately 40% of both our total company remaining "
        "performance obligation revenue and commercial remaining performance obligation revenue "
        "over the next 12 months and the remainder thereafter. "
        "Current RPO as of June 30, 2025 was approximately $12 million, a decrease of "
        "8 percent year-over-year."
    )
    (metric,) = operating_metrics("<html/>", text, "test", "rpo")
    total, commercial, current = metric.narrative_values
    assert [(v.scope, v.amount) for v in metric.narrative_values] == [
        ("company", 48),
        ("commercial", 25),
        ("current", 12),
    ]
    assert total.unit == "$ billion" and current.unit == "$ million"
    assert total.expected_recognition == commercial.expected_recognition
    (forecast,) = commercial.expected_recognition
    assert forecast.approximate and forecast.percent == 40 and "12 months" in forecast.window
    assert current.approximate and current.yoy_change_pct == -8 and not current.expected_recognition
    for value in metric.narrative_values:
        assert value.as_of.isoformat() == "2025-06-30"
        assert value.text == text[value.start : value.end]


def test_changes_and_recognition_windows_do_not_replace_levels() -> None:
    text = (
        "ARR increased 24% year-over-year and grew to $5.3 billion as of January 31, 2026, "
        "of which $1.0 billion was net new ARR. As of January 31, 2026, our RPO was "
        "$120 million, of which we expect to recognize approximately 12% as revenues over "
        "the next twelve months, 34% over the subsequent month 13 to month 36 and the "
        "remainder thereafter."
    )
    metrics = {m.metric: m for m in operating_metrics("<html/>", text, "test", None)}
    (arr,) = metrics["arr"].narrative_values
    assert arr.amount == 5.3 and arr.yoy_change_pct == 24
    (rpo,) = metrics["rpo"].narrative_values
    assert rpo.amount == 120 and [w.percent for w in rpo.expected_recognition] == [12, 34]
    assert "month 36" in rpo.text


def test_comparative_balances_link_to_repetitions_without_losing_forecasts() -> None:
    text = (
        "Remaining performance obligations were $9.8 billion and $8.7 billion "
        "as of May 31, 2026 and 2025, respectively. "
        "As of May 31, 2026, our RPO was approximately $9.8 billion, "
        "of which we expect to recognize 40% over the next twelve months. "
        "Current RPO was $9.8 billion as of May 31, 2026."
    )
    table = """<table><tr><th></th><th>May 31, 2026</th><th>May 31, 2025</th></tr>
    <tr><td>Remaining performance obligations (in millions)(5)</td>
    <td>$9,771.5</td><td>$8,673.2</td></tr></table>"""
    (metric,) = operating_metrics(table, text, "test", "rpo")
    latest, prior, repeated, current = metric.narrative_values
    assert (latest.as_of.year, latest.amount, prior.as_of.year, prior.amount) == (
        2026,
        9.8,
        2025,
        8.7,
    )
    assert latest.text == prior.text == text[latest.start : latest.end]
    assert latest.table_match and latest.table_match.model_dump() == {
        "table": 0,
        "row": 1,
        "column": 1,
    }
    assert prior.table_match and prior.table_match.column == 2
    assert repeated.duplicate_of == 0 and repeated.table_match == latest.table_match
    assert not latest.expected_recognition and repeated.expected_recognition[0].percent == 40
    assert current.duplicate_of is None and current.table_match is None


@pytest.mark.parametrize(
    "cell,year,copies",
    [
        ("$9,771.5", 2026, 1),  # $9.80 is more precise than $9.8
        ("$9,795", 2026, 1),  # rounding tie
        ("9,801", 2026, 1),
        ("$9,801", 2025, 1),
        ("$9,801", 2026, 2),
    ],
)
def test_no_unverified_table_link(cell: str, year: int, copies: int) -> None:
    table = (
        f"<table><tr><th></th><th>May 31, {year}</th></tr>"
        f"<tr><td>ARR (in millions)</td><td>{cell}</td></tr></table>"
    )
    (metric,) = operating_metrics(
        table * copies, "ARR was $9.80 billion as of May 31, 2026.", "test", "arr"
    )
    (value,) = metric.narrative_values
    assert value.reported_number == "9.80" and value.table_match is None


@pytest.mark.parametrize(
    "forecast",
    [
        "60% of the RPO in the 12 months following January 31, 2024",
        "75% over the next twelve months and 50% over the subsequent month 13 to month 24",
        "40% of future sales over the next twelve months",
    ],
)
def test_unverified_conversion_keeps_only_the_balance(forecast: str) -> None:
    text = (
        f"As of May 31, 2026, our RPO was $7 billion, of which we expect to recognize {forecast}."
    )
    (metric,) = operating_metrics("<html/>", text, "test", "rpo")
    (value,) = metric.narrative_values
    assert value.amount == 7 and not value.expected_recognition
    assert forecast in metric.passages[0].text


@pytest.mark.parametrize(
    "sentence",
    [
        "Our RPO was $12 million.",
        "RPO was 50 million as of June 30, 2025.",
        "As of June 31, 2025, our RPO was $4 million.",
        "We expect RPO to be $40 million as of July 31, 2026.",
        "The European subsidiary's RPO was $20 million as of May 31, 2026.",
        "Forecast: RPO was $30 million as of June 30, 2026.",
        "Our RPO was $10 million and $12 million as of May 31, 2026 and 2025.",
        "RPO were $10 million and $12 million as of February 29, 2024 and 2023, respectively.",
        "RPO were $10 million and €12 million as of May 31, 2026 and 2025, respectively.",
        "RPO increased 15% as of May 31, 2026.",
    ],
)
def test_unverified_amounts_remain_passages(sentence: str) -> None:
    (result,) = operating_metrics("<html/>", sentence, "test", "rpo")
    assert not result.narrative_values
    assert result.passages[0].text == sentence
