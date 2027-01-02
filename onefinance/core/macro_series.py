"""Macro time series from FRED/ALFRED, keyless, with release vintages.

Observations come from the public ``fredgraph.csv`` download; a
``vintage_date`` switches to ALFRED (``alfredgraph.csv``), which returns
the values as known on that date, so point-in-time work never sees later
revisions. The keyless CSV carries no per-observation release timestamp:
with a vintage, every value was known by that date (``known_from`` is the
vintage date, an upper bound); without one, values are the current
vintage and ``known_from`` stays null rather than invented.

A curated catalog carries unit, frequency, seasonal adjustment, source
agency and licensing per series. Federal-source series are public domain;
copyrighted-source series (Michigan sentiment, Freddie Mac mortgage
rates) are flagged and keep their attribution. ISM survey data is not on
FRED for licensing reasons and is listed as unavailable instead of being
approximated. Any other FRED code can be fetched directly, with catalog
metadata null and licensing unknown.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal

from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import FinanceModel
from onefinance.core.status import DataStatusValue

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

Frequency = Literal["daily", "weekly", "monthly", "quarterly"]
Transform = Literal[
    "level",
    "mom_pct",
    "yoy_pct",
    "mom_change",
    "yoy_change",
    "annualized_mom_pct",
]
TRANSFORMS: tuple[str, ...] = (
    "level",
    "mom_pct",
    "yoy_pct",
    "mom_change",
    "yoy_change",
    "annualized_mom_pct",
)

# Periods per year and the year-over-year lag, by frequency.
_PERIODS_PER_YEAR = {"daily": 365, "weekly": 52, "monthly": 12, "quarterly": 4}
_CODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,63}$")


class CatalogEntry(FinanceModel):
    code: str
    name: str
    aliases: list[str]
    unit: str
    # "percent_rate" series are already rates: percent transforms of a
    # rate are rejected, change transforms give percentage points.
    unit_kind: Literal["index", "level", "percent_rate"]
    frequency: Frequency
    seasonal_adjustment: Literal["SA", "SAAR", "NSA"]
    source_agency: str
    license: Literal["public_domain", "copyrighted_source"]
    attribution: str
    status: Literal["active", "unavailable_licensing"] = "active"
    notes: str | None = None


def _entry(**kwargs: Any) -> CatalogEntry:
    return CatalogEntry(**kwargs)


CATALOG: tuple[CatalogEntry, ...] = (
    _entry(
        code="CPIAUCSL",
        name="Consumer Price Index for All Urban Consumers: All Items",
        aliases=["cpi", "consumer price index", "headline cpi"],
        unit="Index 1982-1984=100",
        unit_kind="index",
        frequency="monthly",
        seasonal_adjustment="SA",
        source_agency="U.S. Bureau of Labor Statistics",
        license="public_domain",
        attribution="U.S. Bureau of Labor Statistics via FRED",
    ),
    _entry(
        code="CPIAUCNS",
        name="Consumer Price Index for All Urban Consumers: All Items (NSA)",
        aliases=["cpi nsa", "inflation nsa", "consumer price index nsa"],
        unit="Index 1982-1984=100",
        unit_kind="index",
        frequency="monthly",
        seasonal_adjustment="NSA",
        source_agency="U.S. Bureau of Labor Statistics",
        license="public_domain",
        attribution="U.S. Bureau of Labor Statistics via FRED",
        notes="Not seasonally adjusted; the NSA index behind CPI-U escalation.",
    ),
    _entry(
        code="CPILFESL",
        name="Consumer Price Index: All Items Less Food and Energy (Core CPI)",
        aliases=["core cpi", "core inflation"],
        unit="Index 1982-1984=100",
        unit_kind="index",
        frequency="monthly",
        seasonal_adjustment="SA",
        source_agency="U.S. Bureau of Labor Statistics",
        license="public_domain",
        attribution="U.S. Bureau of Labor Statistics via FRED",
    ),
    _entry(
        code="PCEPI",
        name="Personal Consumption Expenditures: Chain-type Price Index",
        aliases=["pce", "pce price index", "headline pce"],
        unit="Index 2017=100",
        unit_kind="index",
        frequency="monthly",
        seasonal_adjustment="SA",
        source_agency="U.S. Bureau of Economic Analysis",
        license="public_domain",
        attribution="U.S. Bureau of Economic Analysis via FRED",
    ),
    _entry(
        code="PCEPILFE",
        name="PCE Price Index Excluding Food and Energy (Core PCE)",
        aliases=["core pce", "core pce price index"],
        unit="Index 2017=100",
        unit_kind="index",
        frequency="monthly",
        seasonal_adjustment="SA",
        source_agency="U.S. Bureau of Economic Analysis",
        license="public_domain",
        attribution="U.S. Bureau of Economic Analysis via FRED",
        notes="The Federal Reserve's preferred underlying inflation gauge.",
    ),
    _entry(
        code="PPIFIS",
        name="Producer Price Index by Commodity: Final Demand",
        aliases=["ppi", "producer price index"],
        unit="Index Nov 2009=100",
        unit_kind="index",
        frequency="monthly",
        seasonal_adjustment="SA",
        source_agency="U.S. Bureau of Labor Statistics",
        license="public_domain",
        attribution="U.S. Bureau of Labor Statistics via FRED",
    ),
    _entry(
        code="PAYEMS",
        name="All Employees, Total Nonfarm (Payrolls)",
        aliases=["payrolls", "nonfarm payrolls", "nfp", "employment level"],
        unit="Thousands of Persons",
        unit_kind="level",
        frequency="monthly",
        seasonal_adjustment="SA",
        source_agency="U.S. Bureau of Labor Statistics",
        license="public_domain",
        attribution="U.S. Bureau of Labor Statistics via FRED",
        notes="Use mom_change for the monthly payroll gain in thousands.",
    ),
    _entry(
        code="UNRATE",
        name="Unemployment Rate",
        aliases=["unemployment", "unemployment rate", "jobless rate"],
        unit="Percent",
        unit_kind="percent_rate",
        frequency="monthly",
        seasonal_adjustment="SA",
        source_agency="U.S. Bureau of Labor Statistics",
        license="public_domain",
        attribution="U.S. Bureau of Labor Statistics via FRED",
    ),
    _entry(
        code="CIVPART",
        name="Labor Force Participation Rate",
        aliases=["participation rate", "labor force participation"],
        unit="Percent",
        unit_kind="percent_rate",
        frequency="monthly",
        seasonal_adjustment="SA",
        source_agency="U.S. Bureau of Labor Statistics",
        license="public_domain",
        attribution="U.S. Bureau of Labor Statistics via FRED",
    ),
    _entry(
        code="EMRATIO",
        name="Employment-Population Ratio",
        aliases=["employment population ratio", "epop"],
        unit="Percent",
        unit_kind="percent_rate",
        frequency="monthly",
        seasonal_adjustment="SA",
        source_agency="U.S. Bureau of Labor Statistics",
        license="public_domain",
        attribution="U.S. Bureau of Labor Statistics via FRED",
    ),
    _entry(
        code="AHETPI",
        name="Average Hourly Earnings of All Employees, Total Private",
        aliases=["hourly earnings", "wages", "average hourly earnings"],
        unit="Dollars per Hour",
        unit_kind="level",
        frequency="monthly",
        seasonal_adjustment="SA",
        source_agency="U.S. Bureau of Labor Statistics",
        license="public_domain",
        attribution="U.S. Bureau of Labor Statistics via FRED",
    ),
    _entry(
        code="ICSA",
        name="Initial Claims for Unemployment Insurance",
        aliases=["initial claims", "jobless claims", "weekly claims"],
        unit="Number",
        unit_kind="level",
        frequency="weekly",
        seasonal_adjustment="SA",
        source_agency="U.S. Employment and Training Administration",
        license="public_domain",
        attribution="U.S. Employment and Training Administration via FRED",
    ),
    _entry(
        code="JTSJOL",
        name="Job Openings: Total Nonfarm (JOLTS)",
        aliases=["jolts", "job openings"],
        unit="Thousands of Jobs (Level)",
        unit_kind="level",
        frequency="monthly",
        seasonal_adjustment="SA",
        source_agency="U.S. Bureau of Labor Statistics",
        license="public_domain",
        attribution="U.S. Bureau of Labor Statistics via FRED",
    ),
    _entry(
        code="GDPC1",
        name="Real Gross Domestic Product",
        aliases=["real gdp", "gdp real"],
        unit="Billions of Chained 2017 Dollars",
        unit_kind="level",
        frequency="quarterly",
        seasonal_adjustment="SAAR",
        source_agency="U.S. Bureau of Economic Analysis",
        license="public_domain",
        attribution="U.S. Bureau of Economic Analysis via FRED",
        notes="Use annualized_mom_pct for the headline quarterly growth rate.",
    ),
    _entry(
        code="GDP",
        name="Gross Domestic Product (Nominal)",
        aliases=["gdp", "nominal gdp"],
        unit="Billions of Dollars",
        unit_kind="level",
        frequency="quarterly",
        seasonal_adjustment="SAAR",
        source_agency="U.S. Bureau of Economic Analysis",
        license="public_domain",
        attribution="U.S. Bureau of Economic Analysis via FRED",
    ),
    _entry(
        code="FEDFUNDS",
        name="Federal Funds Effective Rate (Monthly)",
        aliases=["fed funds", "federal funds rate", "policy rate"],
        unit="Percent",
        unit_kind="percent_rate",
        frequency="monthly",
        seasonal_adjustment="NSA",
        source_agency="Board of Governors of the Federal Reserve System",
        license="public_domain",
        attribution="Board of Governors of the Federal Reserve System via FRED",
    ),
    _entry(
        code="DFF",
        name="Federal Funds Effective Rate (Daily)",
        aliases=["fed funds daily", "effective fed funds", "effr"],
        unit="Percent",
        unit_kind="percent_rate",
        frequency="daily",
        seasonal_adjustment="NSA",
        source_agency="Board of Governors of the Federal Reserve System",
        license="public_domain",
        attribution="Board of Governors of the Federal Reserve System via FRED",
    ),
    _entry(
        code="DFEDTARU",
        name="Federal Funds Target Range - Upper Limit",
        aliases=["fed funds target upper", "target rate upper", "policy rate upper"],
        unit="Percent",
        unit_kind="percent_rate",
        frequency="daily",
        seasonal_adjustment="NSA",
        source_agency="Board of Governors of the Federal Reserve System",
        license="public_domain",
        attribution="Board of Governors of the Federal Reserve System via FRED",
    ),
    _entry(
        code="DFEDTARL",
        name="Federal Funds Target Range - Lower Limit",
        aliases=["fed funds target lower", "target rate lower", "policy rate lower"],
        unit="Percent",
        unit_kind="percent_rate",
        frequency="daily",
        seasonal_adjustment="NSA",
        source_agency="Board of Governors of the Federal Reserve System",
        license="public_domain",
        attribution="Board of Governors of the Federal Reserve System via FRED",
    ),
    _entry(
        code="INDPRO",
        name="Industrial Production: Total Index",
        aliases=["industrial production", "ip"],
        unit="Index 2017=100",
        unit_kind="index",
        frequency="monthly",
        seasonal_adjustment="SA",
        source_agency="Board of Governors of the Federal Reserve System",
        license="public_domain",
        attribution="Board of Governors of the Federal Reserve System via FRED",
    ),
    _entry(
        code="RSAFS",
        name="Advance Retail Sales: Retail Trade",
        aliases=["retail sales"],
        unit="Millions of Dollars",
        unit_kind="level",
        frequency="monthly",
        seasonal_adjustment="SA",
        source_agency="U.S. Census Bureau",
        license="public_domain",
        attribution="U.S. Census Bureau via FRED",
    ),
    _entry(
        code="HOUST",
        name="Housing Starts: Total: New Privately Owned Housing Units Started",
        aliases=["housing starts"],
        unit="Thousands of Units",
        unit_kind="level",
        frequency="monthly",
        seasonal_adjustment="SAAR",
        source_agency="U.S. Census Bureau",
        license="public_domain",
        attribution="U.S. Census Bureau via FRED",
    ),
    _entry(
        code="PERMIT",
        name="Building Permits: New Privately Owned Housing Units Authorized",
        aliases=["building permits", "permits"],
        unit="Thousands of Units",
        unit_kind="level",
        frequency="monthly",
        seasonal_adjustment="SAAR",
        source_agency="U.S. Census Bureau",
        license="public_domain",
        attribution="U.S. Census Bureau via FRED",
    ),
    _entry(
        code="WALCL",
        name="Assets: Total Assets: Wednesday Level (Fed Balance Sheet)",
        aliases=["fed balance sheet", "walcl", "total assets fed"],
        unit="Millions of Dollars",
        unit_kind="level",
        frequency="weekly",
        seasonal_adjustment="NSA",
        source_agency="Board of Governors of the Federal Reserve System",
        license="public_domain",
        attribution="Board of Governors of the Federal Reserve System via FRED",
    ),
    _entry(
        code="UMCSENT",
        name="University of Michigan: Consumer Sentiment",
        aliases=["consumer sentiment", "michigan sentiment", "umcsent"],
        unit="Index 1966:Q1=100",
        unit_kind="index",
        frequency="monthly",
        seasonal_adjustment="NSA",
        source_agency="Surveys of Consumers, University of Michigan",
        license="copyrighted_source",
        attribution="Surveys of Consumers, University of Michigan via FRED",
        notes="Copyrighted source: attribute and check the source terms before redistributing.",
    ),
    _entry(
        code="MORTGAGE30US",
        name="30-Year Fixed Rate Mortgage Average in the United States",
        aliases=["mortgage rate", "30 year mortgage", "mortgage30us"],
        unit="Percent",
        unit_kind="percent_rate",
        frequency="weekly",
        seasonal_adjustment="NSA",
        source_agency="Freddie Mac",
        license="copyrighted_source",
        attribution="Freddie Mac via FRED",
        notes="Copyrighted source: attribute and check the source terms before redistributing.",
    ),
    _entry(
        code="BAMLC0A1CAAA",
        name="ICE BofA AAA US Corporate Index Option-Adjusted Spread",
        aliases=["aaa credit oas", "bamlc0a1caaa"],
        unit="Percent",
        unit_kind="percent_rate",
        frequency="daily",
        seasonal_adjustment="NSA",
        source_agency="ICE Data Indices",
        license="copyrighted_source",
        attribution="ICE Data Indices via FRED",
        notes="Copyrighted ICE BofA index; attribute ICE Data Indices "
        "and check source terms before redistributing. Index proxy, "
        "not an issuer yield.",
    ),
    _entry(
        code="BAMLC0A1CAAAEY",
        name="ICE BofA AAA US Corporate Index Effective Yield",
        aliases=["aaa credit effective yield", "bamlc0a1caaaey"],
        unit="Percent",
        unit_kind="percent_rate",
        frequency="daily",
        seasonal_adjustment="NSA",
        source_agency="ICE Data Indices",
        license="copyrighted_source",
        attribution="ICE Data Indices via FRED",
        notes="Copyrighted ICE BofA index; attribute ICE Data Indices "
        "and check source terms before redistributing. Index proxy, "
        "not an issuer yield.",
    ),
    _entry(
        code="BAMLC0A2CAA",
        name="ICE BofA AA US Corporate Index Option-Adjusted Spread",
        aliases=["aa credit oas", "bamlc0a2caa"],
        unit="Percent",
        unit_kind="percent_rate",
        frequency="daily",
        seasonal_adjustment="NSA",
        source_agency="ICE Data Indices",
        license="copyrighted_source",
        attribution="ICE Data Indices via FRED",
        notes="Copyrighted ICE BofA index; attribute ICE Data Indices "
        "and check source terms before redistributing. Index proxy, "
        "not an issuer yield.",
    ),
    _entry(
        code="BAMLC0A2CAAEY",
        name="ICE BofA AA US Corporate Index Effective Yield",
        aliases=["aa credit effective yield", "bamlc0a2caaey"],
        unit="Percent",
        unit_kind="percent_rate",
        frequency="daily",
        seasonal_adjustment="NSA",
        source_agency="ICE Data Indices",
        license="copyrighted_source",
        attribution="ICE Data Indices via FRED",
        notes="Copyrighted ICE BofA index; attribute ICE Data Indices "
        "and check source terms before redistributing. Index proxy, "
        "not an issuer yield.",
    ),
    _entry(
        code="BAMLC0A3CA",
        name="ICE BofA A US Corporate Index Option-Adjusted Spread",
        aliases=["a credit oas", "bamlc0a3ca"],
        unit="Percent",
        unit_kind="percent_rate",
        frequency="daily",
        seasonal_adjustment="NSA",
        source_agency="ICE Data Indices",
        license="copyrighted_source",
        attribution="ICE Data Indices via FRED",
        notes="Copyrighted ICE BofA index; attribute ICE Data Indices "
        "and check source terms before redistributing. Index proxy, "
        "not an issuer yield.",
    ),
    _entry(
        code="BAMLC0A3CAEY",
        name="ICE BofA A US Corporate Index Effective Yield",
        aliases=["a credit effective yield", "bamlc0a3caey"],
        unit="Percent",
        unit_kind="percent_rate",
        frequency="daily",
        seasonal_adjustment="NSA",
        source_agency="ICE Data Indices",
        license="copyrighted_source",
        attribution="ICE Data Indices via FRED",
        notes="Copyrighted ICE BofA index; attribute ICE Data Indices "
        "and check source terms before redistributing. Index proxy, "
        "not an issuer yield.",
    ),
    _entry(
        code="BAMLC0A4CBBB",
        name="ICE BofA BBB US Corporate Index Option-Adjusted Spread",
        aliases=["bbb credit oas", "bamlc0a4cbbb"],
        unit="Percent",
        unit_kind="percent_rate",
        frequency="daily",
        seasonal_adjustment="NSA",
        source_agency="ICE Data Indices",
        license="copyrighted_source",
        attribution="ICE Data Indices via FRED",
        notes="Copyrighted ICE BofA index; attribute ICE Data Indices "
        "and check source terms before redistributing. Index proxy, "
        "not an issuer yield.",
    ),
    _entry(
        code="BAMLC0A4CBBBEY",
        name="ICE BofA BBB US Corporate Index Effective Yield",
        aliases=["bbb credit effective yield", "bamlc0a4cbbbey"],
        unit="Percent",
        unit_kind="percent_rate",
        frequency="daily",
        seasonal_adjustment="NSA",
        source_agency="ICE Data Indices",
        license="copyrighted_source",
        attribution="ICE Data Indices via FRED",
        notes="Copyrighted ICE BofA index; attribute ICE Data Indices "
        "and check source terms before redistributing. Index proxy, "
        "not an issuer yield.",
    ),
    _entry(
        code="BAMLC0A0CM",
        name="ICE BofA US Corporate Index Option-Adjusted Spread",
        aliases=["ig credit oas", "bamlc0a0cm"],
        unit="Percent",
        unit_kind="percent_rate",
        frequency="daily",
        seasonal_adjustment="NSA",
        source_agency="ICE Data Indices",
        license="copyrighted_source",
        attribution="ICE Data Indices via FRED",
        notes="Copyrighted ICE BofA index; attribute ICE Data Indices "
        "and check source terms before redistributing. Index proxy, "
        "not an issuer yield.",
    ),
    _entry(
        code="BAMLC0A0CMEY",
        name="ICE BofA US Corporate Index Effective Yield",
        aliases=["ig credit effective yield", "bamlc0a0cmey"],
        unit="Percent",
        unit_kind="percent_rate",
        frequency="daily",
        seasonal_adjustment="NSA",
        source_agency="ICE Data Indices",
        license="copyrighted_source",
        attribution="ICE Data Indices via FRED",
        notes="Copyrighted ICE BofA index; attribute ICE Data Indices "
        "and check source terms before redistributing. Index proxy, "
        "not an issuer yield.",
    ),
    _entry(
        code="BAMLH0A1HYBB",
        name="ICE BofA BB US High Yield Index Option-Adjusted Spread",
        aliases=["bb credit oas", "bamlh0a1hybb"],
        unit="Percent",
        unit_kind="percent_rate",
        frequency="daily",
        seasonal_adjustment="NSA",
        source_agency="ICE Data Indices",
        license="copyrighted_source",
        attribution="ICE Data Indices via FRED",
        notes="Copyrighted ICE BofA index; attribute ICE Data Indices "
        "and check source terms before redistributing. Index proxy, "
        "not an issuer yield.",
    ),
    _entry(
        code="BAMLH0A1HYBBEY",
        name="ICE BofA BB US High Yield Index Effective Yield",
        aliases=["bb credit effective yield", "bamlh0a1hybbey"],
        unit="Percent",
        unit_kind="percent_rate",
        frequency="daily",
        seasonal_adjustment="NSA",
        source_agency="ICE Data Indices",
        license="copyrighted_source",
        attribution="ICE Data Indices via FRED",
        notes="Copyrighted ICE BofA index; attribute ICE Data Indices "
        "and check source terms before redistributing. Index proxy, "
        "not an issuer yield.",
    ),
    _entry(
        code="BAMLH0A2HYB",
        name="ICE BofA B US High Yield Index Option-Adjusted Spread",
        aliases=["b credit oas", "bamlh0a2hyb"],
        unit="Percent",
        unit_kind="percent_rate",
        frequency="daily",
        seasonal_adjustment="NSA",
        source_agency="ICE Data Indices",
        license="copyrighted_source",
        attribution="ICE Data Indices via FRED",
        notes="Copyrighted ICE BofA index; attribute ICE Data Indices "
        "and check source terms before redistributing. Index proxy, "
        "not an issuer yield.",
    ),
    _entry(
        code="BAMLH0A2HYBEY",
        name="ICE BofA B US High Yield Index Effective Yield",
        aliases=["b credit effective yield", "bamlh0a2hybey"],
        unit="Percent",
        unit_kind="percent_rate",
        frequency="daily",
        seasonal_adjustment="NSA",
        source_agency="ICE Data Indices",
        license="copyrighted_source",
        attribution="ICE Data Indices via FRED",
        notes="Copyrighted ICE BofA index; attribute ICE Data Indices "
        "and check source terms before redistributing. Index proxy, "
        "not an issuer yield.",
    ),
    _entry(
        code="BAMLH0A3HYC",
        name="ICE BofA CCC & Lower US High Yield Index Option-Adjusted Spread",
        aliases=["ccc credit oas", "bamlh0a3hyc"],
        unit="Percent",
        unit_kind="percent_rate",
        frequency="daily",
        seasonal_adjustment="NSA",
        source_agency="ICE Data Indices",
        license="copyrighted_source",
        attribution="ICE Data Indices via FRED",
        notes="Copyrighted ICE BofA index; attribute ICE Data Indices "
        "and check source terms before redistributing. Index proxy, "
        "not an issuer yield.",
    ),
    _entry(
        code="BAMLH0A3HYCEY",
        name="ICE BofA CCC & Lower US High Yield Index Effective Yield",
        aliases=["ccc credit effective yield", "bamlh0a3hycey"],
        unit="Percent",
        unit_kind="percent_rate",
        frequency="daily",
        seasonal_adjustment="NSA",
        source_agency="ICE Data Indices",
        license="copyrighted_source",
        attribution="ICE Data Indices via FRED",
        notes="Copyrighted ICE BofA index; attribute ICE Data Indices "
        "and check source terms before redistributing. Index proxy, "
        "not an issuer yield.",
    ),
    _entry(
        code="BAMLH0A0HYM2",
        name="ICE BofA US High Yield Index Option-Adjusted Spread",
        aliases=["hy credit oas", "bamlh0a0hym2"],
        unit="Percent",
        unit_kind="percent_rate",
        frequency="daily",
        seasonal_adjustment="NSA",
        source_agency="ICE Data Indices",
        license="copyrighted_source",
        attribution="ICE Data Indices via FRED",
        notes="Copyrighted ICE BofA index; attribute ICE Data Indices "
        "and check source terms before redistributing. Index proxy, "
        "not an issuer yield.",
    ),
    _entry(
        code="BAMLH0A0HYM2EY",
        name="ICE BofA US High Yield Index Effective Yield",
        aliases=["hy credit effective yield", "bamlh0a0hym2ey"],
        unit="Percent",
        unit_kind="percent_rate",
        frequency="daily",
        seasonal_adjustment="NSA",
        source_agency="ICE Data Indices",
        license="copyrighted_source",
        attribution="ICE Data Indices via FRED",
        notes="Copyrighted ICE BofA index; attribute ICE Data Indices "
        "and check source terms before redistributing. Index proxy, "
        "not an issuer yield.",
    ),
    _entry(
        code="NAPM",
        name="ISM Manufacturing: PMI Composite Index",
        aliases=["ism", "ism manufacturing", "pmi", "napm"],
        unit="Index",
        unit_kind="index",
        frequency="monthly",
        seasonal_adjustment="SA",
        source_agency="Institute for Supply Management",
        license="copyrighted_source",
        attribution="Institute for Supply Management",
        status="unavailable_licensing",
        notes="ISM withdrew its series from FRED for licensing reasons; "
        "the keyless download answers 404. Not approximated from other data.",
    ),
)

_BY_CODE = {entry.code: entry for entry in CATALOG}


class MacroSearchMatch(FinanceModel):
    entry: CatalogEntry
    match_basis: Literal["exact_code", "exact_alias", "name", "alias", "keyword"]


class MacroSearchResult(FinanceModel):
    query: str
    matches: list[MacroSearchMatch]
    ambiguous: bool  # more than one plausible series; none is auto-picked
    catalog_size: int
    note: str


class RawObservation(FinanceModel):
    """One provider row before transformation."""

    period: date
    value: float | None
    state: Literal["observed", "missing_reported"]  # FRED "." rows
    source: str
    fetched_at: datetime


class MacroObservation(FinanceModel):
    period: date  # period start; release timing is known_from, kept separate
    value: float | None
    state: Literal["observed", "missing_reported", "missing_gap"]
    known_from: date | None  # vintage date (upper bound) or null
    known_from_basis: Literal["alfred_vintage_date", "current_vintage_unknown"]


class MacroSeries(FinanceModel):
    code: str
    cataloged: bool
    name: str | None
    unit: str | None
    frequency: str | None
    seasonal_adjustment: str | None
    source_agency: str | None
    license: str | None
    attribution: str | None
    # Top-level completeness; the catalog value (active /
    # unavailable_licensing / direct_fred_code) is catalog_status.
    status: DataStatusValue
    catalog_status: str
    transform: str
    transform_formula: str
    transformed_unit: str | None
    vintage_date: date | None
    observations: list[MacroObservation]  # newest first, paged by end date
    page_end: date
    next_page_end: date | None  # pass as end for the next older page
    has_more: bool
    latest_period: date | None
    stale_or_discontinued_possible: bool
    source: str
    fetched_at: datetime | None
    issues: list[str]
    assumptions: list[str]

    def metadata(self) -> dict[str, Any]:
        partial = (
            not self.cataloged
            or bool(self.issues)
            or any(o.state != "observed" for o in self.observations)
        )
        return dict(
            sources=[self.source],
            data_quality="partial" if partial else "complete",
            fetched_at=self.fetched_at.isoformat() if self.fetched_at else None,
        )


def search_catalog(query: str, limit: int = 10) -> MacroSearchResult:
    """Match by code, alias, name or keyword; surface ambiguity, never pick."""
    normalized = " ".join(query.strip().lower().split())
    if not normalized:
        raise InvalidArgumentError("macro search query must not be empty")
    ranked: list[tuple[int, MacroSearchMatch]] = []
    for entry in CATALOG:
        basis: Literal["exact_code", "exact_alias", "name", "alias", "keyword"] | None = None
        rank = 99
        if normalized == entry.code.lower():
            basis, rank = "exact_code", 0
        elif normalized in entry.aliases:
            basis, rank = "exact_alias", 1
        elif normalized in entry.name.lower():
            basis, rank = "name", 2
        elif any(normalized in alias for alias in entry.aliases):
            basis, rank = "alias", 3
        elif all(word in entry.name.lower() for word in normalized.split()):
            basis, rank = "keyword", 4
        if basis:
            ranked.append((rank, MacroSearchMatch(entry=entry, match_basis=basis)))
    ranked.sort(key=lambda pair: (pair[0], pair[1].entry.code))
    matches = [match for _, match in ranked[:limit]]
    exact_code = [m for m in matches if m.match_basis == "exact_code"]
    return MacroSearchResult(
        query=query,
        matches=matches,
        # An exact alias still surfaces its alternatives as ambiguous;
        # only an exact code is unambiguous.
        ambiguous=len(matches) > 1 and not exact_code,
        catalog_size=len(CATALOG),
        note=(
            "Matches are listed, never auto-picked: pass the exact code to "
            "get_macro_series. Any FRED code outside the catalog can also "
            "be fetched directly, with metadata and licensing unknown."
        ),
    )


def resolve_code(code: str) -> tuple[str, CatalogEntry | None]:
    """Exact catalog code, unique exact alias, or a direct FRED code."""
    cleaned = code.strip()
    if not _CODE_RE.match(cleaned):
        raise InvalidArgumentError(f"Invalid macro series code: {code!r}")
    entry = _BY_CODE.get(cleaned.upper())
    if entry is not None:
        return entry.code, entry
    result = search_catalog(cleaned, limit=25)
    exact = [m for m in result.matches if m.match_basis == "exact_alias"]
    if len(exact) == 1:
        return exact[0].entry.code, exact[0].entry
    if result.matches and not cleaned.isupper():
        candidates = ", ".join(m.entry.code for m in result.matches[:5])
        raise InvalidArgumentError(
            f"Ambiguous macro series {code!r}; candidates: {candidates}. Pass an exact code."
        )
    # Uppercase token with no catalog match: a direct FRED code.
    return cleaned.upper(), None


def _shift(period: date, frequency: str, periods: int) -> date:
    """Move *period* back by *periods* frequency steps (period starts)."""
    if frequency == "daily":
        return period - timedelta(days=periods)
    if frequency == "weekly":
        return period - timedelta(weeks=periods)
    months = periods * (3 if frequency == "quarterly" else 1)
    year, month = divmod(period.year * 12 + period.month - 1 - months, 12)
    return date(year, month + 1, 1)


def _expected_periods(first: date, last: date, frequency: str) -> list[date]:
    periods: list[date] = []
    current = first
    while current <= last and len(periods) < 20000:
        periods.append(current)
        current = _shift(current, frequency, -1)
    return periods


def _transform_spec(transform: str, entry: CatalogEntry | None) -> tuple[int, str, str | None]:
    """(lag periods, formula, transformed unit) for one transform."""
    frequency = entry.frequency if entry else "monthly"
    per_year = _PERIODS_PER_YEAR[frequency]
    unit = entry.unit if entry else None
    if transform == "level":
        return 0, "value as published", unit
    if transform in ("mom_pct", "yoy_pct", "annualized_mom_pct") and (
        entry is not None and entry.unit_kind == "percent_rate"
    ):
        raise InvalidArgumentError(
            f"{entry.code} is already a percent rate; a percent change of a "
            "rate is not applied. Use mom_change/yoy_change for percentage "
            "points."
        )
    if transform == "mom_pct":
        return 1, "100 * (x_t / x_{t-1} - 1)", "Percent"
    if transform == "yoy_pct":
        return per_year, f"100 * (x_t / x_{{t-{per_year}}} - 1)", "Percent"
    if transform == "mom_change":
        return 1, "x_t - x_{t-1}", unit
    if transform == "yoy_change":
        return per_year, f"x_t - x_{{t-{per_year}}}", unit
    if transform == "annualized_mom_pct":
        return (
            1,
            f"100 * ((x_t / x_{{t-1}})^{per_year} - 1)",
            "Percent, annualized",
        )
    raise InvalidArgumentError(
        f"Unknown transform {transform!r}; choose from {', '.join(TRANSFORMS)}."
    )


def build_macro_series(
    client: OneFinanceClient,
    code: str,
    *,
    start: date | None,
    end: date | None,
    transform: str,
    vintage_date: date | None,
    limit: int,
    no_cache: bool,
    provider: str | None,
) -> MacroSeries:
    resolved, entry = resolve_code(code)
    if entry is not None and entry.status != "active":
        raise InvalidArgumentError(f"{entry.code} is unavailable: {entry.notes or entry.status}")
    if not 1 <= limit <= 1000:
        raise InvalidArgumentError("limit must be between 1 and 1000")
    page_end = end or date.today()
    if start is not None and start > page_end:
        raise InvalidArgumentError("start must not be after end")
    lag, formula, transformed_unit = _transform_spec(transform, entry)
    frequency = entry.frequency if entry else None

    # Fetch enough history for the transform lag and one full page. With
    # no start, page by end date: limit rows ending at page_end.
    fetch_end = page_end
    if start is not None:
        fetch_start = _shift(start, frequency or "monthly", lag + 1)
    elif frequency:
        fetch_start = _shift(page_end, frequency, limit + lag + 2)
    else:
        fetch_start = page_end - timedelta(days=365 * 5)
    raw = client._fetch_macro_raw(
        resolved,
        fetch_start,
        fetch_end,
        vintage_date=vintage_date,
        no_cache=no_cache,
        provider=provider,
    )
    by_period = {row.period: row for row in raw}
    issues: list[str] = []
    if entry is None:
        issues.append("not_in_catalog_metadata_and_licensing_unknown")
    if vintage_date is None:
        issues.append("current_vintage_values_may_be_revised")
    else:
        issues.append("known_from_is_vintage_date_upper_bound")

    rows: list[MacroObservation] = []
    periods = sorted(by_period)
    if frequency in ("monthly", "quarterly", "weekly") and periods:
        # Surface expected periods the provider skipped entirely.
        expected = _expected_periods(periods[0], periods[-1], frequency)
        gap_periods = [p for p in expected if p not in by_period]
    else:
        gap_periods = []
    all_periods = sorted(set(periods) | set(gap_periods))
    for period in all_periods:
        if start is not None and period < start:
            continue
        if period > page_end:
            continue
        row = by_period.get(period)
        if row is None:
            rows.append(
                MacroObservation(
                    period=period,
                    value=None,
                    state="missing_gap",
                    known_from=vintage_date,
                    known_from_basis=(
                        "alfred_vintage_date" if vintage_date else "current_vintage_unknown"
                    ),
                )
            )
            continue
        value: float | None = row.value
        state: Literal["observed", "missing_reported", "missing_gap"] = row.state
        if transform != "level":
            base_period = _shift(period, frequency or "monthly", lag)
            base = by_period.get(base_period)
            if value is None or base is None or base.value is None:
                value = None
                if state == "observed":
                    state = "missing_gap"
            elif transform in ("mom_pct", "yoy_pct"):
                value = 100 * (value / base.value - 1) if base.value else None
            elif transform == "annualized_mom_pct":
                per_year = _PERIODS_PER_YEAR[frequency or "monthly"]
                value = (
                    100 * ((value / base.value) ** per_year - 1)
                    if base.value and value > 0
                    else None
                )
            else:  # change transforms
                value = value - base.value
            if value is None and state == "observed":
                state = "missing_gap"
        rows.append(
            MacroObservation(
                period=period,
                value=value,
                state=state,
                known_from=vintage_date,
                known_from_basis=(
                    "alfred_vintage_date" if vintage_date else "current_vintage_unknown"
                ),
            )
        )

    rows.sort(key=lambda r: r.period, reverse=True)
    has_more = len(rows) > limit
    page = rows[:limit]
    next_page_end = page[-1].period - timedelta(days=1) if has_more and page else None
    latest = max(periods) if periods else None
    stale = False
    if latest is not None and frequency:
        # More than three expected periods behind the page end.
        stale = _shift(page_end, frequency, 3) > latest and vintage_date is None
    return MacroSeries(
        code=resolved,
        cataloged=entry is not None,
        name=entry.name if entry else None,
        unit=entry.unit if entry else None,
        frequency=frequency,
        seasonal_adjustment=entry.seasonal_adjustment if entry else None,
        source_agency=entry.source_agency if entry else None,
        license=entry.license if entry else None,
        attribution=entry.attribution if entry else None,
        status=(
            "unavailable"
            if entry and entry.status == "unavailable_licensing"
            else "ok"
            if entry
            else "partial"
        ),
        catalog_status=entry.status if entry else "direct_fred_code",
        transform=transform,
        transform_formula=formula,
        transformed_unit=transformed_unit,
        vintage_date=vintage_date,
        observations=page,
        page_end=page_end,
        next_page_end=next_page_end,
        has_more=has_more,
        latest_period=latest,
        stale_or_discontinued_possible=stale,
        source=raw[0].source if raw else "fred",
        fetched_at=max((r.fetched_at for r in raw), default=None),
        issues=issues,
        assumptions=[
            "Period is the reference period start; release timing is "
            "known_from and the two are never merged. The keyless FRED "
            "CSV has no per-observation release timestamp, so known_from "
            "is the ALFRED vintage date (every value was known by then) "
            "or null for the current vintage.",
            "Transforms apply once, from the published level, with the "
            "formula shown. Percent transforms of an already-percent "
            "rate are rejected; change transforms give percentage points.",
            "Missing states stay distinct: missing_reported is a FRED "
            "'.' row, missing_gap is an expected period with no row (or "
            "no transform base). Missing values are null, never zero.",
            "Licensing is per series: federal-source series are public "
            "domain with attribution; copyrighted-source series are "
            "flagged. ISM survey data is unavailable on FRED for "
            "licensing reasons and is not approximated.",
        ],
    )
