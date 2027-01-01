"""Unit tests for SEC filing text conversion and section extraction."""

from __future__ import annotations

from onefinance.providers._filing_text import extract_section, filing_text

_TEN_K = """
<html><head><style>p {color: red}</style><script>var x = 1;</script></head>
<body>
<div style="display:none"><ix:header>dei:EntityRegistrantName Hidden XBRL</ix:header></div>
<table>
  <tr><td>Item 1.</td><td>Business</td><td>1</td></tr>
  <tr><td>Item 1A.</td><td>Risk Factors</td><td>5</td></tr>
  <tr><td>Item 2.</td><td>Properties</td><td>20</td></tr>
  <tr><td>Item 7.</td><td>Management&#8217;s Discussion and Analysis</td><td>25</td></tr>
  <tr><td>Item 8.</td><td>Financial Statements</td><td>40</td></tr>
</table>
<div><span>Item 1.</span></div><div>Business</div>
<p>We design phones.</p>
<div>Item 1A.&#160;Risk Factors</div>
<p>Competition is intense.</p>
<p>See Item 7 for details on results.</p>
<p>Supply chains can fail.</p>
<div>Item 2. Properties</div>
<p>We own offices.</p>
<div>Item 7. Management&#8217;s Discussion and Analysis</div>
<p>Revenue grew.</p>
<div>Item 8. Financial Statements</div>
<p>Balance sheet.</p>
</body></html>
"""


def test_filing_text_drops_hidden_script_and_style() -> None:
    text = filing_text(_TEN_K)
    assert "Hidden XBRL" not in text
    assert "var x" not in text
    assert "color: red" not in text
    assert "Item 1A. Risk Factors" in text  # &nbsp; becomes a plain space


def test_extract_section_skips_table_of_contents() -> None:
    section = extract_section(filing_text(_TEN_K), "1a", "risk factors")
    assert section is not None
    assert section.title == "Item 1A. Risk Factors"
    assert "Competition is intense." in section.text
    # An in-sentence "Item 7" reference does not end the section.
    assert "Supply chains can fail." in section.text
    assert "We own offices." not in section.text


def test_extract_section_title_on_next_line() -> None:
    section = extract_section(filing_text(_TEN_K), "1", "business")
    assert section is not None
    assert section.title == "Item 1. Business"
    assert "We design phones." in section.text
    assert "Competition" not in section.text


def test_extract_section_phrase_separates_ten_q_parts() -> None:
    ten_q = """<body>
    <div>PART I</div><div>Item 2. Management's Discussion and Analysis</div>
    <p>Quarterly results.</p>
    <div>Item 3. Quantitative and Qualitative Disclosures About Market Risk</div>
    <div>PART II</div><div>Item 2. Unregistered Sales of Equity Securities</div>
    <p>Buybacks happened and this paragraph is longer than the MD&amp;A one.</p>
    <div>Item 5. Other Information</div></body>"""
    section = extract_section(filing_text(ten_q), "2", "management")
    assert section is not None
    assert "Quarterly results." in section.text
    assert "Buybacks" not in section.text


def test_extract_section_missing_returns_none() -> None:
    assert extract_section(filing_text("<p>No items here.</p>"), "7", "management") is None


def test_financials_avoid_contents_and_part_two() -> None:
    toc = "Item 8. Financial Statements and Supplementary Data 41\nItem 9. Other"
    assert extract_section(toc, "8", "financial statements") is None
    ten_q = "Item 1. Financial Statements\nCash 4\nItem 2. Discussion\n"
    legal = "Item 1. Legal Proceedings\nSee notes to financial statements about pending actions."
    found = extract_section(ten_q + legal, "1", "financial statements")
    assert found and found.text.endswith("Cash 4") and not found.incorporated
    pointer = "Item 8. Financial Statements\nThe annual report is incorporated herein by reference."
    found = extract_section(pointer, "8", "financial statements")
    assert found and found.incorporated
    denied = extract_section(
        pointer.replace("is incorporated", "is not incorporated"), "8", "financial statements"
    )
    assert denied and not denied.incorporated
