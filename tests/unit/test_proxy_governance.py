"""Proxy governance from DEF 14A fragments (R054).

Fixtures are cropped from real proxies: Apple 2026 (accession
0001308179-26-000008), Microsoft 2026 (0001193125-26-427849) and
JPMorganChase 2026 (0000019617-26-000096).
"""

from datetime import UTC, date, datetime
from typing import Any

import pytest

from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import SecFiling
from onefinance.core.proxy_governance import build_proxy_governance, parse_proxy

NOW = datetime(2027, 1, 2, tzinfo=UTC)


def filing(symbol: str = "AAPL", accession: str = "0001308179-26-000008") -> SecFiling:
    return SecFiling(
        symbol=symbol,
        filing_date=date(2026, 1, 8),
        form_type="DEF 14A",
        accession=accession,
        cik="0000320193",
        url="https://www.sec.gov/Archives/edgar/data/320193/000130817926000008/x.htm",
        source="edgar",
        fetched_at=NOW,
    )


# Cropped Apple nominee / summary-compensation / beneficial-ownership tables.
APPLE_HTML = """
<html><body>
<table><tr><th>Name</th><th>Occupation</th><th>Independent</th><th>Age</th>
<th>Director Since</th><th>Audit Committee</th></tr>
<tr><td>Art Levinson Board Chair</td><td>Founder and CEO, Calico</td><td>75</td><td>2000</td></tr>
<tr><td>Tim Cook</td><td>CEO, Apple</td><td>65</td><td>2011</td></tr>
<tr><td>Wanda Austin</td><td>Former President and CEO, The Aerospace Corporation</td>
<td>71</td><td>2024</td></tr>
<tr><td>Andrea Jung</td><td>President and CEO, Grameen America</td><td>67</td><td>2008</td></tr>
</table>
<table><tr><th>Name and Principal Position</th><th>Year</th><th>Salary ($)</th>
<th>Stock Awards ($)</th><th>Total ($)</th></tr>
<tr><td>Tim Cook Chief Executive Officer</td><td>2025</td><td>3,000,000</td>
<td>57,535,293</td><td>74,294,811</td></tr>
<tr><td>2024</td><td>3,000,000</td><td>58,088,946</td><td>74,609,802</td></tr>
<tr><td>Kate Adams Senior Vice President, General Counsel and Secretary</td>
<td>2025</td><td>1,000,000</td><td>22,009,766</td><td>27,032,248</td></tr>
</table>
<table><tr><th>Name of Beneficial Owner</th>
<th>Shares of Common Stock Beneficially Owned(1)</th>
<th>Percent of Common Stock Outstanding</th></tr>
<tr><td>The Vanguard Group</td><td>1,415,826,462(2)</td><td>9.63%</td></tr>
<tr><td>Tim Cook</td><td>3,280,295(6)</td><td>*</td></tr>
<tr><td>Art Levinson</td><td>4,126,689(10)</td><td>*</td></tr>
<tr><td>All directors and executive officers as a group</td><td>9,000,000</td><td>*</td></tr>
</table>
<table><tr><th>Fiscal Year</th><th>Summary Compensation Table Total for Mr. Cook ($)</th>
<th>Compensation Actually Paid to Mr. Cook ($)</th>
<th>Total Shareholder Return ($)</th></tr>
<tr><td>2025</td><td>74,294,811</td><td>108,423,733</td><td>233.88</td></tr>
</table>
</body></html>
"""

APPLE_TEXT = """
The Board believes its current leadership structure, in which the roles of
Chair and CEO are separated, best serves Apple. Dr. Levinson, the independent
Chair of the Board, leads the evaluation. Art Levinson Chair of the Board
Director since 2000. Tim Cook Chief Executive Officer Director since 2011.
Pay versus Performance The information below is provided pursuant to the SEC
pay versus performance disclosure requirements, which requires Compensation
Actually Paid disclosure. Performance-based RSUs generally vest based on
Apple's total shareholder return. We have a policy for the recovery of any
erroneously awarded performance-based incentive compensation, as required
under Section 10D-1. We prohibit short sales, transactions in derivatives,
and hedging of Apple securities by directors, and prohibit pledging of Apple
securities. Stock ownership guidelines We have robust stock ownership
requirements. Related Party Policy and Transactions Our policy requires
review of related party transactions by the Audit Committee.
"""


def test_apple_proxy_extraction() -> None:
    result = parse_proxy("AAPL", filing(), APPLE_TEXT, APPLE_HTML)
    assert result.filing is not None
    assert result.filing.accession == "0001308179-26-000008"
    assert result.filing.filing_date == date(2026, 1, 8)
    names = {d.name: d for d in result.directors}
    assert names["Art Levinson"].director_since_year == 2000
    assert names["Art Levinson"].age == 75
    assert names["Art Levinson"].tenure_years_at_filing == 26
    assert names["Tim Cook"].director_since_year == 2011
    # Collapsed check-mark column: independence is not invented per director.
    assert names["Tim Cook"].independent is None
    assert result.board_independence.independent_count is None
    assert result.board_independence.reason
    assert result.leadership.ceo_name == "Tim Cook"
    assert result.leadership.chair_name == "Art Levinson"
    assert result.leadership.chair_ceo_separated is True
    executives = {e.name: e for e in result.leadership.named_executives}
    assert executives["Tim Cook"].total_compensation == 74_294_811
    assert executives["Tim Cook"].year == 2025
    assert "Chief Executive Officer" in (executives["Tim Cook"].principal_position or "")
    stakes = {s.name: s for s in result.insider_stakes}
    assert stakes["Tim Cook"].shares == 3_280_295
    assert stakes["Tim Cook"].percent is None
    assert stakes["Tim Cook"].percent_displayed == "*"
    assert stakes["Tim Cook"].percent_reason
    assert any(s.holder_kind == "group" for s in result.insider_stakes)
    holders = {s.name: s for s in result.five_percent_holders}
    assert holders["The Vanguard Group"].percent == pytest.approx(9.63)
    comp = result.compensation
    assert comp.pay_versus_performance.present is True
    assert comp.pay_versus_performance.latest_year == 2025
    policies = {p.kind: p for p in comp.policies}
    assert policies["clawback"].present is True
    assert policies["hedging"].present is True
    assert policies["pledging"].present is True
    mentions = {m.kind: m for m in comp.incentive_mentions}
    assert mentions["performance_units"].mentions >= 1
    assert mentions["restricted_units"].mentions >= 1
    # Policy-only related-party section: neither true nor false.
    assert result.related_party.section_found is True
    assert result.related_party.has_disclosed_transactions is None
    assert result.status == "partial"
    assert any("board_independence" in item for item in result.missing)


MSFT_HTML = """
<html><body>
<table><tr><th>Name Occupation</th><th>Age</th><th>Director Since</th>
<th>Independent</th><th>Other Public Boards</th></tr>
<tr><td>Satya Nadella Chairman and CEO, Microsoft Corporation</td><td>59</td>
<td>2014</td><td>No</td><td>0</td></tr>
<tr><td>Sandra E. Peterson Lead Independent Director, Microsoft Corporation</td>
<td>67</td><td>2015</td><td>Yes</td><td>1</td></tr>
<tr><td>John Collison Co-founder, President, and Director, Stripe</td><td>36</td>
<td>New Nominee</td><td>Yes</td><td>0</td></tr>
</table>
<table><tr><th>Name</th><th>Amount and Nature of Beneficial Ownership as of 09/30/2026</th>
<th>Percent of Class to be Voted During the Meeting</th></tr>
<tr><td>Vanguard Capital Management LLC 100 Vanguard Blvd., Malvern, PA 19355</td>
<td>555,988,240</td><td>7.48%</td></tr>
</table>
</body></html>
"""

MSFT_TEXT = """
Of the 12 Board nominees, 11 are independent, including Sandra Peterson as
Lead Independent Director. Satya Nadella Chairman and Chief Executive Officer.
Sandra Peterson Lead Independent Director. Certain Relationships and Related
Transactions We are a global company. None of these transactions constituted
a related-party transaction that required approval by the Audit and Finance
Committee. Comprehensive no-fault executive compensation recovery (clawback)
policy that applies to executive officers. Strict hedging and pledging
prohibitions against our directors hedging their ownership.
"""


def test_microsoft_independence_and_explicit_none() -> None:
    result = parse_proxy(
        "MSFT",
        filing("MSFT", "0001193125-26-427849"),
        MSFT_TEXT,
        MSFT_HTML,
    )
    independence = result.board_independence
    assert independence.independent_count == 11
    assert independence.total == 12
    assert independence.fraction == pytest.approx(11 / 12)
    assert independence.basis == "explicit_statement"
    directors = {d.name: d for d in result.directors}
    assert directors["Satya Nadella"].independent is False
    assert directors["John Collison"].director_since_year is None
    assert directors["John Collison"].tenure_years_at_filing is None
    assert result.leadership.lead_independent_director == "Sandra E. Peterson"
    assert result.related_party.has_disclosed_transactions is False
    assert result.related_party.explicit_none is True
    assert result.five_percent_holders[0].name.startswith("Vanguard Capital")
    assert result.five_percent_holders[0].percent == pytest.approx(7.48)


JPM_HTML = """
<html><body>
<table><tr><th>Nominee/Director of JPMorganChase since</th><th>Age</th>
<th>Principal Occupation</th><th>Other Directorships</th><th>Committee</th></tr>
<tr><td>Stephen B. BurkeLead Independent DirectorDirector since 2004</td><td>67</td>
<td>Retired Chairman and Chief Executive Officer of NBCUniversal, LLC</td>
<td>1</td><td>Compensation (Chair)</td></tr>
<tr><td>James DimonDirector since 2004</td><td>70</td>
<td>Chairman and Chief Executive Officer of JPMorgan Chase &amp; Co.</td>
<td>0</td><td></td></tr>
<tr><td>Linda B. BammannDirector since 2013</td><td>70</td>
<td>Retired Deputy Head of Risk Management</td><td>0</td><td>Risk (Chair)</td></tr>
</table>
<table><tr><th>Name</th><th>Common stock (#)</th><th>SARs/Options exercisable (#)</th>
<th>Total beneficial ownership (#)</th><th>Additional units (#)</th><th>Total (#)</th></tr>
<tr><td>James Dimon</td><td>6,266,647</td><td>—</td><td>6,266,647</td>
<td>653,426</td><td>6,920,073</td></tr>
<tr><td>Stephen B. Burke</td><td>107,334</td><td>—</td><td>107,334</td>
<td>155,063</td><td>262,397</td></tr>
</table>
</body></html>
"""

JPM_TEXT = """
James Dimon Chairman and Chief Executive Officer. Stephen B. Burke, our Lead
Independent Director. 100% is in at-risk Performance Share Units (PSUs).
Strong clawback provisions enable us to cancel, reduce or require repayment.
Robust anti-hedging and anti-pledging policies. Policies and procedures for
approval of related party transactions The Firm has adopted a written
Transactions with Related Persons Policy.
"""


def test_jpm_glued_names_and_combined_chair_ceo() -> None:
    result = parse_proxy("JPM", filing("JPM", "0000019617-26-000096"), JPM_TEXT, JPM_HTML)
    directors = {d.name: d for d in result.directors}
    assert directors["Stephen B. Burke"].director_since_year == 2004
    assert directors["James Dimon"].age == 70
    assert result.leadership.ceo_name == "James Dimon"
    assert result.leadership.chair_name == "James Dimon"
    assert result.leadership.chair_ceo_separated is False
    assert result.leadership.lead_independent_director == "Stephen B. Burke"
    stakes = {s.name: s for s in result.insider_stakes}
    assert stakes["James Dimon"].shares == 6_266_647
    assert stakes["James Dimon"].percent is None
    assert stakes["James Dimon"].percent_reason
    assert result.compensation.mix_statements


def test_empty_document_is_partial_not_zero_filled() -> None:
    result = parse_proxy("AAPL", filing(), "Proxy statement.", "<html></html>")
    assert result.status == "partial"
    assert result.directors == []
    assert result.board_independence.independent_count is None
    assert result.leadership.ceo_name is None
    assert result.related_party.has_disclosed_transactions is None
    assert result.missing


class FakeClient:
    pass


def test_caller_supplements_without_provider() -> None:
    result = build_proxy_governance(
        FakeClient(),  # type: ignore[arg-type]
        "AAPL",
        inputs={
            "include_provider": False,
            "supplements": [
                {
                    "kind": "board",
                    "label": "classified board",
                    "value": False,
                    "source": "caller review",
                    "definition": "annual election of all directors",
                }
            ],
        },
    )
    assert result.status == "unavailable"
    assert result.filing is None
    assert result.supplements[0].label == "classified board"
    assert result.directors == []


def test_invalid_inputs_and_accession() -> None:
    with pytest.raises(InvalidArgumentError):
        build_proxy_governance(FakeClient(), "AAPL", accession="not-an-accession")  # type: ignore[arg-type]
    with pytest.raises(InvalidArgumentError):
        build_proxy_governance(FakeClient(), "AAPL", max_archives=99)  # type: ignore[arg-type]
    with pytest.raises(InvalidArgumentError):
        build_proxy_governance(
            FakeClient(),  # type: ignore[arg-type]
            "AAPL",
            inputs={"supplements": [{"kind": "x"}]},
        )


def test_evidence_spans_point_into_normalized_text() -> None:
    result = parse_proxy("AAPL", filing(), APPLE_TEXT, APPLE_HTML)
    flat = " ".join(APPLE_TEXT.split())
    for policy in result.compensation.policies:
        if policy.evidence and policy.evidence.start is not None:
            assert 0 <= policy.evidence.start < len(flat)
            assert policy.evidence.accession == "0001308179-26-000008"
            assert policy.evidence.filing_date == date(2026, 1, 8)


def _unused(_: Any) -> None:
    pass


def test_msft_sct_header_variant_and_jpm_glued_executives() -> None:
    msft_html = """
    <html><body><table>
    <tr><th>Named Executive and Principal Position</th><th>Year</th>
    <th>Salary ($)</th><th>Stock Awards ($)</th><th>Total ($)</th></tr>
    <tr><td>Satya Nadella Chairman and Chief Executive Officer</td><td>2026</td>
    <td>2,500,000</td><td>77,570,774</td><td>90,628,977</td></tr>
    <tr><td>Amy E. Hood Executive Vice President and Chief Financial Officer</td>
    <td>2026</td><td>1,000,000</td><td>29,136,390</td><td>33,716,789</td></tr>
    </table></body></html>
    """
    result = parse_proxy("MSFT", filing("MSFT"), MSFT_TEXT, msft_html)
    executives = {e.name: e for e in result.leadership.named_executives}
    assert executives["Satya Nadella"].total_compensation == 90_628_977
    # A shareholder proposal to separate the roles must not override the
    # titled combined Chair/CEO.
    assert result.leadership.chair_ceo_separated is False

    jpm_html = """
    <html><body><table>
    <tr><th>Name and principal position</th><th>Year</th><th>Salary($)</th>
    <th>Stockawards ($)</th><th>All othercompensation($)</th><th>Total($)</th></tr>
    <tr><td>James DimonChairman and CEO</td><td>2025</td><td>1,500,000</td>
    <td>32,500,000</td><td>1,587,852</td><td>40,632,724</td></tr>
    <tr><td>Troy Rohrbaugh7Co-CEO, CIB</td><td>2025</td><td>1,000,000</td>
    <td>13,800,000</td><td>8,676</td><td>25,415,894</td></tr>
    </table></body></html>
    """
    jpm = parse_proxy("JPM", filing("JPM"), JPM_TEXT, jpm_html)
    names = {e.name for e in jpm.leadership.named_executives}
    assert names == {"James Dimon", "Troy Rohrbaugh"}
