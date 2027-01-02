from datetime import date

from onefinance.core.filing_grid import grids
from onefinance.core.reconciliations import extract

HTML = """<table>
<tr><td></td><th colspan="2">Three Months Ended June 30,</th></tr>
<tr><td></td><td>2026</td><td>2025</td></tr>
<tr><td>GAAP diluted EPS</td><td>$1.00</td><td>$0.50</td></tr>
<tr><td>Stock-based compensation</td><td>.25</td><td>0.12</td></tr>
<tr><td>Tax effects</td><td>(0.10)</td><td>—</td></tr>
<tr><td>Non-GAAP diluted EPS</td><td>$1.15</td><td>$0.62</td></tr></table>""".replace(
    ">.25", ">0.25"
)


def test_signed_bridge() -> None:
    rows, issues = extract(next(grids(HTML)), "ABC", "url", "quarterly")
    assert not issues and len(rows) == 2
    assert rows[0].fiscal_date == date(2026, 6, 30)
    assert rows[0].items[1].amount == -0.1
    assert rows[0].items[0].category == "sbc" and "column=1 row=3" in rows[0].items[0].citation
    assert rows[1].items[1].amount == 0
    assert not extract(next(grids(HTML)), "ABC", "url", "annual")[0]


def test_exclusions() -> None:
    for markup in (
        HTML.replace("diluted ", ""),
        HTML.replace("$", ""),
        HTML.replace("June 30,", ""),
    ):
        rows, issues = extract(next(grids(markup)), "ABC", "url", "quarterly")
        assert not rows and issues
    rows, issues = extract(next(grids(HTML.replace("$1.15", "$2.06"))), "ABC", "url", "quarterly")
    assert len(rows) == 1 and issues[0]["reason"] == "unverified_adjustments"


MIXED = """<table><caption>Unaudited</caption>
<tr><th></th><th colspan="6">Quarter Ended June 30, 2026</th></tr>
<tr><th rowspan="2">(in millions, except per share data)</th>
<th colspan="2" rowspan="2">Net income</th><th colspan="4">EPS</th></tr>
<tr><th colspan="2">Basic</th><th colspan="2">Diluted</th></tr>
<tr><td>As reported (GAAP)</td>
<td>$</td><td>100</td><td>$</td><td>2.00</td><td>$</td><td>1.00</td></tr>
<tr><td>Tax impact</td>
<td colspan="2">(10)</td><td colspan="2">(0.20)</td><td colspan="2">(0.10)</td></tr>
<tr><td>As adjusted (non-GAAP)</td>
<td>$</td><td>90</td><td>$</td><td>1.80</td><td>$</td><td>0.90</td></tr>
</table>"""


def test_parallel_amounts_and_eps() -> None:
    rows, issues = extract(next(grids(MIXED)), "ABC", "url", "quarterly")
    assert not issues
    assert [(d.metric, d.adjusted, d.items[0].amount) for d in rows] == [
        ("net_income", 90_000_000, -10_000_000),
        ("eps_basic", 1.8, -0.2),
        ("eps_diluted", 0.9, -0.1),
    ]
    assert rows[-1].items[0].citation == "url table=0 column=6 row=4"
    for old, new, column in (
        ("1.80", "1.81", 4),
        ("Diluted", "Basic/Diluted", 6),
        ("millions", "units", 2),
        (">$</td><td>1.00", ">C$</td><td>1.00", 6),
    ):
        good, bad = extract(next(grids(MIXED.replace(old, new))), "ABC", "url", "quarterly")
        assert good == [d for d in rows if f"column={column} " not in d.citation]
        assert [issue["column"] for issue in bad] == [column]


def test_mixed_block_cannot_share_adjustment_across_columns() -> None:
    merged = MIXED.replace('colspan="2">(0.20)</td><td colspan="2">(0.10)', 'colspan="4">(0.10)')
    markup = MIXED.replace("</table>", "") + merged[merged.index("<tr>") :].replace(
        "2026", "2025"
    ).replace("1.80", "1.90")
    rows, issues = extract(next(grids(markup)), "ABC", "url", "quarterly")
    assert [(d.fiscal_date.year, d.metric) for d in rows if d.fiscal_date.year == 2025] == [
        (2025, "net_income")
    ]
    assert [x["column"] for x in issues] == [4, 6]
