from datetime import date
from pathlib import Path
from unittest.mock import patch

import pytest

from onefinance.core.errors import InsufficientDataError, InvalidArgumentError
from onefinance.core.filing_diff import changes
from tests.unit.test_exhibits import FILING, HOME, doc
from tests.unit.test_research import research_client


def test_spans() -> None:
    left = "A\nold\nB\nremoved\nC\nD"
    right = "A\nnew\nB\nC\nadded\nD"
    edits = changes(left, right)
    assert [e.kind for e in edits] == ["changed", "removed", "added"]
    assert edits[1].after.start == edits[1].after.end
    assert edits[2].before.text == ""
    for edit in reversed(edits):
        a, b = edit.before, edit.after
        assert left[a.start : a.end] == a.text and right[b.start : b.end] == b.text
        left = left[: a.start] + b.text + left[a.end :]
    assert left == right and not changes(left, right)


def test_sections(tmp_path: Path) -> None:
    old = FILING.model_copy(update={"form_type": "10-K"})
    url = HOME.replace("000001/", "000002/") + "doc.htm"
    new = old.model_copy(
        update={"accession": "0000000123-26-000002", "url": url, "filing_date": date(2026, 12, 31)}
    )
    text = "Item 1A. Risk Factors\nBefore\nSame\nLast\nItem 1B. Other\n"
    with (
        research_client(tmp_path) as client,
        patch.object(client, "get_sec_filings", return_value=[new, old]),
        patch(
            "onefinance.core.filing_diff.document",
            side_effect=[
                doc(HOME + "doc.htm", text=text),
                doc(url, text=text.replace("Before", "After").replace("Last", "End")),
                doc(url, text="Missing"),
            ],
        ),
    ):
        r = client.get_filing_diff("ABC", limit=1, after="000000012326000002")
        assert r.before.accession == old.accession and r.after.url == url
        assert r.total_changes == 2 and r.next_offset == 1
        assert r.changes[0].before.text == "Before\n" and r.changes[0].after.text == "After\n"
        with pytest.raises(InvalidArgumentError):
            client.get_filing_diff("ABC", before=new.accession)
        with pytest.raises(InvalidArgumentError):
            client.get_filing_diff("ABC", section="full")
        with pytest.raises(InsufficientDataError):
            client.get_filing_diff("ABC", section="mda")


def test_trace_earlier_filer_by_cik_and_accession(tmp_path: Path) -> None:
    old = FILING.model_copy(
        update={"form_type": "10-K", "cik": "0000000123", "period_end": date(2023, 12, 31)}
    )
    url = HOME.replace("/123/", "/456/").replace("000001/", "000002/") + "doc.htm"
    new = old.model_copy(
        update={
            "cik": "0000000456",
            "period_end": date(2025, 12, 31),
            "url": url,
            "accession": "0000000123-26-000002",
            "filing_date": date(2026, 12, 31),
        }
    )
    text = "Item 8. Financial Statements\nRevenue 20\nItem 9. Changes"
    with (
        research_client(tmp_path) as client,
        patch.object(client, "get_sec_filings", side_effect=[[new], [old]]),
        patch(
            "onefinance.core.filing_diff.document",
            side_effect=[
                doc(HOME + "doc.htm", text=text),
                doc(url, text="Our predecessor was ABC.\n" + text),
            ],
        ),
    ):
        r = client.get_filing_diff(
            "ABC", section="financial_statements", before=old.accession, before_cik="123"
        )
        assert r.before.cik == old.cik and r.after.cik == new.cik
        assert r.after.predecessor_excerpt and "ABC" in r.after.predecessor_excerpt
        assert "multiple_filers" in r.filing_history["warnings"]
        assert r.filing_history["gaps"][0]["before_cik"] == old.cik
        assert r.metadata()["data_quality"] == "partial"
        with pytest.raises(InvalidArgumentError):
            client.get_filing_diff("ABC", before_cik="123")


def test_gap_evidence_allows_annual_in_place_of_fourth_quarter() -> None:
    from onefinance.core.filing_history import filing_history

    q3 = FILING.model_copy(
        update={"form_type": "10-Q", "cik": "0000000123", "period_end": date(2025, 9, 30)}
    )
    q1 = q3.model_copy(update={"accession": "next", "period_end": date(2026, 3, 31)})
    assert not filing_history([q1, q3], "10-Q", 2)["filing_history"]["warnings"]
    result = filing_history([q1, q3], "10-K,10-Q", 3)
    assert result["data_quality"] == "partial"
    assert result["filing_history"]["gaps"][0]["before"] == q3.accession
    assert "fewer_filings_than_requested" in result["filing_history"]["warnings"]
