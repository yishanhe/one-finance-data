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
