"""Registration statement coverage with no paid feeds or live SEC access."""

from datetime import date
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

from onefinance.core.client import OneFinanceClient
from onefinance.core.errors import InsufficientDataError, InvalidArgumentError
from onefinance.core.models import CashFlow
from onefinance.core.prospectus import parse_prospectus
from onefinance.providers.edgar import SecEdgarProvider
from tests.unit.test_cli_cache_metadata import invoke
from tests.unit.test_exhibits import FILING, HOME, doc

_HTML = """
<p>All amounts reported in U.S. dollars.</p>
<h2>Consolidated Statements of Operations</h2>
<div><div><table>
<tr><th>(in millions, except share amounts which are in thousands, and per share data)</th>
<th>Year Ended December 31, 2023</th>
<th>Three Months Ended September 30, 2024</th>
<th>Pro Forma Three Months Ended September 30, 2024</th>
<th>Nine Months Ended September 30, 2024</th></tr>
<tr><td>Revenue</td><td>$17</td><td>$21</td><td>99</td><td>35</td></tr>
<tr><td>Operating loss</td><td>(7)</td><td>(2)</td><td>3</td><td>(4)</td></tr>
<tr><td>Net loss per share, basic and diluted</td>
<td>(0.4)</td><td>(0.52)</td><td>2</td><td>(0.8)</td></tr>
<tr><td>Weighted-average shares outstanding, basic and diluted</td>
<td>1,000</td><td>1,250</td><td>2,000</td><td>1,200</td></tr>
</table></div></div>
<h2>Consolidated Statements of Cash Flows (in thousands)</h2>
<table><tr><th></th><th>Six Months Ended June 30, 2024</th>
<th>Nine Months Ended September 30, 2024</th></tr>
<tr><td>Net cash provided by (used in) operating activities</td><td>(200)</td><td>$400</td></tr>
<tr><td>Purchases of property and equipment</td><td>(10)</td><td>(50)</td></tr></table>
<h2>Consolidated Balance Sheets (in millions)</h2>
<table><tr><th></th><th colspan="2">As of September 30, 2024</th></tr>
<tr><th></th><th>Actual</th><th>Pro Forma</th></tr>
<tr><td>Total assets</td><td>$120</td><td>$250</td></tr>
<tr><td>Cash and cash equivalents</td><td>$12</td><td>$142</td></tr></table>
<h2>Supplemental balance sheet information (in millions)</h2>
<table><tr><th></th><th>As of September 30, 2024</th></tr>
<tr><td>Cash and cash equivalents</td><td>7</td></tr></table>
"""


def test_prospectus_as_of_and_periodic_precedence(tmp_path: Path) -> None:
    def request(method: str, url: str, **kwargs: object) -> httpx.Response:
        req = httpx.Request(method, url)
        if "company_tickers" in url:
            return httpx.Response(200, json={"0": {"ticker": "ABC", "cik_str": 123}}, request=req)
        if "submissions" in url:
            recent = dict(
                form=["424B4", "S-1/A", "S-1"],
                filingDate=["2024-10-22", "2024-10-21", "2024-10-17"],
                acceptanceDateTime=["2024-10-22T21:00:00Z", "2024-10-21T15:00:00Z", ""],
                accessionNumber=[f"0000000999-24-00000{i}" for i in (3, 2, 1)],
                primaryDocument=["final.htm", "draft.htm", "first.htm"],
            )
            return httpx.Response(200, json={"filings": {"recent": recent}}, request=req)
        if "companyfacts" in url:
            fact = dict(
                form="10-Q",
                accn="0000000123-24-000010",
                start="2024-07-01",
                end="2024-09-30",
                fy=2024,
                fp="Q3",
                filed="2024-11-01",
                val=22e6,
            )
            return httpx.Response(
                200,
                json={"facts": {"us-gaap": {"Revenues": {"units": {"USD": [fact]}}}}},
                request=req,
            )
        return httpx.Response(
            200,
            text=_HTML if url.endswith("final.htm") else _HTML.replace("$21", "$20"),
            request=req,
        )

    provider = SecEdgarProvider()
    with (
        patch.object(provider, "_request", side_effect=request),
        OneFinanceClient(provider, cache_dir=tmp_path, audit=False) as client,
    ):
        # Periodic-only coverage can already be negative before the first 10-Q.
        client.cache.set_negative("edgar", "financials", "ABC")
        args = ["financials", "ABC", "--period", "quarterly", "--prospectus"]
        (draft,) = invoke(client, [*args, "--as-of", "2024-10-22"])["data"]
        assert draft["revenue"] == 20e6 and draft["citations"]["revenue"]["form"] == "S-1/A"
        (final,) = invoke(client, [*args, "--as-of", "2024-10-23"])["data"]
        assert final["revenue"] == 21e6 and final["operating_income"] == -2e6
        ref = final["citations"]["revenue"]
        assert ref["cik"] == "0000000123" and ref["accession"] == "0000000999-24-000003"
        assert (ref["cell"]["table"], ref["cell"]["row"], ref["cell"]["column"]) == (0, 1, 2)
        assert ref["cell"]["displayed"] == "$21" and ref["cell"]["multiplier"] == 10**6
        assert final["eps_diluted"] == -0.52 and final["weighted_avg_shares_basic"] == 1250000
        assert final["citations"]["eps_basic"]["split_basis"] == ref["accession"]
        assert final["fiscal_start"] == "2024-07-01"
        (ytd,) = invoke(
            client,
            ["financials", "ABC", "--period", "ytd", "--prospectus", "--as-of", "2024-10-23"],
        )["data"]
        assert ytd["revenue"] == 35e6 and ytd["fiscal_start"] == "2024-01-01"
        (current,) = invoke(client, [*args, "--vintages"])["data"]
        assert current["revenue"] == 22e6
        assert [v["form"] for v in current["vintages"]["revenue"]] == ["424B4", "10-Q"]
        (balance,) = invoke(client, [*args, "--statement", "balance"])["data"]
        assert balance["total_assets"] == 120e6 and balance["cash_and_equivalents"] == 12e6
        (cash,) = invoke(
            client,
            [
                "financials",
                "ABC",
                "--prospectus",
                "--statement",
                "cashflow",
                "--period",
                "discrete",
            ],
        )["data"]
        assert (cash["operating_cash_flow"], cash["free_cash_flow"]) == (600000, 560000)
        assert (
            cash["citations"]["operating_cash_flow"]["components"]["previous"]["cell"]["column"]
            == 1
        )
        with pytest.raises(InvalidArgumentError):
            client.get_financials("ABC", provider="yfinance", prospectus=True)


@pytest.mark.parametrize(
    ("half", "currency"),
    [
        ("Six Months Ended June 30, 2023", "All amounts reported in USD"),
        ("Pro Forma Six Months Ended June 30, 2024", "All amounts reported in USD"),
        ("Six Months Ended June 30, 2024", "We borrowed USD 100 under our credit facility."),
    ],
)
def test_no_implied_quarter_without_comparable_half(half: str, currency: str) -> None:
    from onefinance.providers._quarters import discrete_quarters

    html = _HTML.replace("Six Months Ended June 30, 2024", half)
    issuer = FILING.model_copy(update={"cik": "0000000123", "form_type": "424B4"})
    rows = parse_prospectus(issuer, doc(HOME + "a.htm", html, currency), "cashflow", None)
    assert rows[-1].currency_confirmed == currency.startswith("All amounts")
    assert isinstance(rows[-1], CashFlow) and rows[-1].operating_cash_flow == 400000
    assert rows[-1].period_kind == "ytd"
    assert discrete_quarters([], rows, [], vintages=False) == []


def test_missing_scale_and_post_cutoff_are_not_actuals() -> None:
    with pytest.raises(InsufficientDataError):
        parse_prospectus(
            FILING, doc(HOME + "a.htm", _HTML.replace("in thousands", ""), "USD"), "cashflow", None
        )
    with pytest.raises(InsufficientDataError):
        parse_prospectus(FILING, doc(HOME + "a.htm", _HTML, "USD"), "income", date(2022, 12, 31))
