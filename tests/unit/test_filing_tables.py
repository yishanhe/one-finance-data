from pathlib import Path
from unittest.mock import patch

import pytest

from onefinance.core.errors import InvalidArgumentError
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
