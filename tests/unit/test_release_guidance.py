from datetime import date
from pathlib import Path
from unittest.mock import patch

import pytest

from onefinance.core.errors import InvalidArgumentError
from onefinance.core.release_guidance import ReleaseGuidance
from tests.unit.test_exhibits import FILING, HOME, doc
from tests.unit.test_research import research_client


def locate(path: Path, text: str, interval: str | None = None) -> ReleaseGuidance:
    release = doc(HOME + "release.htm", text=text)
    with (
        research_client(path) as client,
        patch(
            "onefinance.core.release_guidance.load_exhibit",
            return_value=(FILING, None, [], release),
        ),
    ):
        return client.get_release_guidance("ABC", interval=interval)


def test_handoff(tmp_path: Path) -> None:
    text = (
        "Results\nOutlook for three months from April 1, 2026 through June 30, 2026:\n"
        "•GAAP revenue of $2 to $3 million.\nAdjusted EPS $1 to $2."
    )
    r = locate(tmp_path, text)
    assert r.packet and len(r.packet.releases) == 1
    a, b = r.candidates
    assert text[a.start : a.end] == a.excerpt and a.period_source == "release"
    assert b.review_reason == "adjusted_or_mixed_definition"
    with research_client(tmp_path) as client:
        row = client.get_guidance("ABC", inputs=r.packet.model_dump(mode="json")).history[0]
        assert row.midpoint == 2500000 and row.release.fiscal_start == date(2026, 4, 1)
        assert row.release.citation == a.citation and row.release.as_of == FILING.accepted_at


def test_verified_period(tmp_path: Path) -> None:
    text = "For Q4 2026, we expect:\n•Revenue of between $2.649 - $2.653 billion."
    interval = "Q4 2026=2026-10-01/2026-12-31"
    assert not locate(tmp_path, text).packet
    r = locate(tmp_path, text, interval)
    assert r.packet and r.candidates[0].period_source == "caller"
    for example in (
        text.replace("Q4", "Q3"),
        text.replace("Revenue", "Product revenue"),
        text.replace(" - ", " ± "),
        text + "\n" + text,
        text.replace("billion", "billion or $3 to $4"),
    ):
        assert not locate(tmp_path, example, interval).packet
    with pytest.raises(InvalidArgumentError):
        locate(tmp_path, text, "Q4 2026=bad")


def test_column_periods_units_and_saved_handoff(tmp_path: Path) -> None:
    markup = """
    <h2>Guidance</h2>
    <table>
    <tr><th rowspan="2">($ in millions)</th><th colspan="2">GAAP Q4 FY26</th>
        <th>Full Year FY26 GAAP</th><th>Q4 FY26 Non-GAAP</th></tr>
    <tr><th>Low</th><th>High</th><th>Outlook</th><th>Outlook</th></tr>
    <tr><td>Revenue</td><td>220</td><td>240</td><td>900 to 940</td><td>300 to 320</td></tr>
    </table>"""
    quarter = "Q4 FY26=2026-10-01/2026-12-31"
    year = "FY26=2026-01-01/2026-12-31"
    with (
        research_client(tmp_path) as c,
        patch(
            "onefinance.core.release_guidance.load_exhibit",
            return_value=(FILING, None, [], doc(HOME + "outlook.htm", markup)),
        ),
    ):
        partial = c.get_release_guidance("ABC", interval=year)
        assert partial.candidates[0].review_reason == "unresolved_period"
        assert partial.packet and len(partial.packet.releases) == 1
        report = c.get_release_guidance("ABC", interval=quarter + "," + year)
        a, b, excluded = report.candidates
        assert a.cell and a.cell.columns == [1, 2] and a.cell.values == ["220", "240"]
        assert b.cell and b.cell.row == 2 and b.cell.columns == [3]
        assert a.start is None and a.period_source == b.period_source == "caller"
        assert excluded.review_reason == "adjusted_or_mixed_definition"
        saved = dict(command="release-guidance", data=report.model_dump(mode="json"))
        q, fy = c.get_guidance("ABC", inputs=saved).history
        assert (q.release.frequency, q.low, q.high) == ("quarterly", 220e6, 240e6)
        assert (fy.release.frequency, fy.midpoint) == ("annual", 920e6)
        assert q.release.display_unit == "millions" and fy.release.period_label == "FY26"
        assert q.release.citation == a.citation and fy.release.citation == b.citation
        with pytest.raises(InvalidArgumentError):
            c.get_release_guidance("ABC", interval=quarter + "," + quarter)


@pytest.mark.parametrize(
    ("label", "amount", "expected"),
    [
        ("Revenue", "$10 billion ± $0.5 billion", (9.5e9, 10.5e9)),
        ("Revenue", "$10 billion, plus or minus 3%", (9.7e9, 10.3e9)),
        ("Diluted net income per share", "$2.50 +/- $0.25", (2.25, 2.75)),
        ("Gross margin", "45% ± 50 basis points", (0.445, 0.455)),
        ("Gross margin", "45% ± 1 percentage point", (0.44, 0.46)),
        ("Gross margin", "45% ± 1%", None),
        ("Revenue", "$10 billion ± $1 million", None),
    ],
)
def test_explicit_tolerances_and_release_dates(
    label: str, amount: str, expected: tuple[float, float] | None
) -> None:
    from onefinance.core.guidance import release_history
    from onefinance.core.release_guidance import parse_guidance

    markup = f"""<h2>GAAP Outlook</h2><table><tr><th></th>
    <th>Quarter from April 1, 2026 through June 30, 2026</th></tr>
    <tr><td>{label}</td><td>{amount}</td></tr></table>"""
    report = parse_guidance(FILING, doc(HOME + "ex.htm", markup), [])
    (candidate,) = report.candidates
    if expected is None:
        assert candidate.review_reason == "ambiguous_range" and report.packet is None
    else:
        (entry,) = release_history("ABC", report).history
        assert entry.range_text == amount and entry.release.period_source == "release"
        assert (entry.low, entry.high) == pytest.approx(expected)
        assert entry.tolerance == pytest.approx((expected[1] - expected[0]) / 2)


def test_flattened_row_and_conflicting_periods_stay_distinct() -> None:
    from onefinance.core.release_guidance import _interval, parse_guidance

    header = "Q4 FY26 ending December 31, 2026"
    markup = f"""<table><caption>Guidance</caption>
    <tr><th></th><th>{header}</th></tr>
    <tr><td>Revenue</td><td>$5 to $6 million</td></tr></table>"""
    line = f"Guidance {header} Revenue $5 to $6 million"
    exhibit = doc(HOME + "outlook.htm", markup, line)
    supplied = _interval("Q4 FY26=2026-10-01/2026-12-31")
    result = parse_guidance(FILING, exhibit, supplied)
    assert result.packet and len(result.packet.releases) == 1
    assert "table=0" in result.packet.releases[0].citation
    assert result.candidates[1].review_reason == "repeated_table_range"
    conflicting = exhibit.model_copy(update={"html": markup + markup.replace("$6", "$8")})
    assert parse_guidance(FILING, conflicting, supplied).packet is None
    mismatch = parse_guidance(FILING, exhibit, _interval("Q4 FY26=2026-09-01/2026-11-30"))
    assert not mismatch.packet and all(
        c.review_reason == "conflicting_period" for c in mismatch.candidates
    )
