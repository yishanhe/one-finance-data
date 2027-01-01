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
