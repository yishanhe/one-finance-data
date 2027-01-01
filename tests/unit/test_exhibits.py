from datetime import date
from pathlib import Path
from unittest.mock import patch

import pytest

from onefinance.core.errors import InsufficientDataError
from onefinance.core.models import SecFiling, SecFilingDocument
from tests.unit.test_research import research_client
from tests.unit.test_valuation import NOW

HOME = "https://www.sec.gov/Archives/edgar/data/123/000000012326000001/"
FILING = SecFiling(
    symbol="ABC",
    source="edgar",
    form_type="8-K",
    filing_date=date(2026, 1, 2),
    accepted_at=NOW,
    accession="0000000123-26-000001",
    url=HOME + "doc.htm",
    items=["2.02", "9.01"],
    fetched_at=NOW,
)


def doc(url: str, markup: str = "", text: str = "") -> SecFilingDocument:
    return SecFilingDocument(
        symbol="ABC",
        source="edgar",
        form_type="8-K",
        filing_date=FILING.filing_date,
        url=url,
        html=markup,
        text=text,
        fetched_at=NOW,
    )


def test_accession_and_page(tmp_path: Path) -> None:
    index = doc(
        HOME + "index.html",
        "<table>"
        + "".join(
            f'<tr><td>2</td><td>Release</td><td><a href="{url}">file</a></td><td>EX-99.1</td></tr>'
            for url in ["release.htm", "../bad.htm", "https://other.org/bad.htm", "x%2fy.htm"]
        )
        + "</table>",
    )
    primary = doc(HOME + "doc.htm", text="Item 2.02 Results\nGood\nItem 9.01 Exhibits")
    release = doc(HOME + "release.htm", text="0123456789")
    with (
        research_client(tmp_path) as client,
        patch.object(client, "get_sec_filings", return_value=[FILING]),
        patch(
            "onefinance.core.exhibits.document", side_effect=[index, primary, index, release, index]
        ),
    ):
        item = client.get_exhibits("ABC", item="2.02")
        assert len(item.attachments) == 1 and item.text.endswith("Good")
        page = client.get_exhibits(
            "ABC", accession="000000012326000001", exhibit="EX-99.1", offset=2, max_chars=4
        )
        assert page.next_offset == 6 and page.text == "2345"
        with pytest.raises(InsufficientDataError):
            client.get_exhibits("ABC", exhibit="EX-99.2")
