"""Listing-level identity checks before multi-symbol research."""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import TYPE_CHECKING, Any

from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import FinanceError, InvalidArgumentError
from onefinance.core.models import FinanceModel, SecFilingSection

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient


class Listing(FinanceModel):
    symbol: str
    name: str | None
    exchange: str | None
    currency: str | None
    isin: str | None
    profile_cik: str | None
    filing_cik: str | None
    cik: str | None
    provider_symbol: str | None
    aliases: list[str]
    share_class: str | None
    class_evidence: str | None
    is_adr: bool | None
    ordinary_shares_per_ads: float | None
    ratio_evidence: list[str]
    subsidiary_evidence: str | None
    filing_form: str | None = None
    ticker_evidence: str | None = None
    filing_url: str | None
    filing_date: date | None
    profile_source: str | None
    profile_fetched_at: datetime | None
    filing_fetched_at: datetime | None
    warnings: list[str]
    errors: dict[str, str]


class IdentityCheck(FinanceModel):
    rows: list[Listing]
    shared_issuers: dict[str, list[str]]
    sources: list[str]
    fetched_at: datetime | None

    def metadata(self) -> dict[str, Any]:
        partial = any(row.warnings or row.errors for row in self.rows)
        return dict(sources=self.sources, data_quality="partial" if partial else "complete")


_NUMBERS = "one two three four five six seven eight nine ten eleven twelve".split()
_RATIO = re.compile(
    r"\b(?:each\s+ADS|(?:American\s+)?depositary shares?,?\s+each(?:\s+of\s+which)?)"
    r"\s+represent(?:s|ing)\s+(\d+(?:\.\d+)?|[a-z]+)(?:\s*\((\d+)\))?"
    r"\s+(?:class\s+[a-z]\s+)?(?:(?:ordinary|common)\s+)?shares?\b",
    re.I,
)
_CLASS = re.compile(
    r"\bClass\s+([A-Z])\s+(?:(?:common|ordinary|capital)\s+)?(?:stock|shares?)\b", re.I
)
_CIK = re.compile(r"^https://www\.sec\.gov/Archives/edgar/data/([0-9]{1,10})/")
_SUBSIDIARY = re.compile(
    r"\b(?:is|operates as)\s+(?:an?\s+)?(?:(?:wholly|majority)[ -]owned\s+)?"
    r"subsidiary of\s+[^;\n]{2,95}",
    re.I,
)


def _ratios(text: str) -> tuple[set[float], list[str]]:
    ratios = set()
    evidence = []
    for match in _RATIO.finditer(text):
        token = match[1].lower()
        if token in _NUMBERS:
            n = float(_NUMBERS.index(token) + 1)
        elif token[0].isdigit() and len(token) <= 12:
            n = float(token)
        else:
            continue
        if n <= 0 or (match[2] and float(match[2]) != n):
            continue
        if n not in ratios:
            ratios.add(n)
            evidence.append(match[0])
    return ratios, evidence


def _listing_details(symbol: str, text: str) -> tuple[str | None, str | None, list[str]]:
    # Only accept a ticker in the same cover row, or a matching class suffix
    # when the cover table has been flattened column by column.
    cover = text[:8000]
    parts = re.fullmatch(r"([A-Z]+)[.-]([A-Z])", symbol)
    alternatives = [symbol]
    if parts:
        alternatives = [parts[1] + "." + parts[2], parts[1] + "-" + parts[2]]
    observed = [
        s for s in alternatives if re.search(r"(?<![\w.-])" + re.escape(s) + r"(?![\w.-])", cover)
    ]
    aliases = [s for s in observed if s != symbol]
    lines = [line.strip() for line in cover.splitlines() if line.strip()]
    for i, line in enumerate(lines):
        match = _CLASS.search(line)
        if not match:
            continue
        candidate = (
            " ".join(lines[i : i + 2]) if i + 1 < len(lines) and lines[i + 1] in observed else line
        )
        for ticker in observed:
            if re.search(
                r"(?<![\w.-])" + re.escape(ticker) + r"(?![\w.-])", candidate[match.end() :]
            ):
                return match[1].upper(), candidate[:200], aliases
            if parts and parts[2] == match[1].upper() and ticker in lines:
                return parts[2], line[:150] + " … " + ticker, aliases
    return None, None, aliases


def _cover_row(symbol: str, text: str) -> str | None:
    """Require a single common equity row in a US registration table."""
    cover = text[:8000]
    header = re.search(
        r"Trading\s+Symbols?(?:\(s\))?.{0,140}?exchange.{0,60}?registered", cover, re.I | re.S
    )
    if not header:
        return None
    table = cover[header.end() : header.end() + 1800].strip()
    table = re.split(r"\n\s*\n|Indicate by check mark|Item \d+\.", table, maxsplit=1, flags=re.I)[0]
    tickers = {symbol, symbol.replace("-", "."), symbol.replace(".", "-")}
    matches = []
    for row in table.splitlines():
        securities = list(
            re.finditer(
                r"\s([A-Z0-9][A-Z0-9.-]*)\s+(?i:(?:the )?"
                r"(?:Nasdaq|New York Stock Exchange|NYSE|Cboe))\b",
                row,
            )
        )
        if len(securities) > 1:
            return None
        if not securities:
            continue
        ticker = securities[0]
        if ticker[1] in tickers and re.search(
            r"\b(?:common|ordinary)\s+(?:stock|shares?)\b", row[: ticker.start()], re.I
        ):
            matches.append(row[max(0, ticker.start() - 160) : ticker.end() + 80].strip())
    return matches[0] if len(matches) == 1 else None


def _identify(client: OneFinanceClient, symbol: str, no_cache: bool) -> Listing:
    errors = {}
    warnings = []
    try:
        profile = client.get_info(symbol, no_cache=no_cache)
    except FinanceError as exc:
        errors["profile"] = exc.effective_code
        profile = None
    doc: SecFilingSection | None = None
    ticker_evidence = None
    lookup = "annual_filing"
    sec_symbol = re.sub(r"^([A-Z]+)\.([A-Z])$", r"\1-\2", symbol)
    try:
        filings = client.get_sec_filings(sec_symbol, no_cache=no_cache)
        filing = next(
            (f for f in filings if f.form_type in {"10-K", "20-F", "40-F"} and f.url), None
        )
        if filing is None:
            lookup = "listing_filing"
            filing = next(
                (f for f in filings if f.form_type in {"10-Q", "8-K"} and f.url and f.accession),
                None,
            )
        if filing:
            doc = client.get_sec_filing_section(
                sec_symbol,
                "full",
                form=filing.form_type,
                accession=filing.accession,
                no_cache=no_cache,
                provider="edgar",
            )
            if lookup == "listing_filing":
                if (
                    doc.source == "edgar"
                    and doc.url == filing.url
                    and doc.filing_date == filing.filing_date
                    and doc.form_type == filing.form_type
                    and doc.symbol == sec_symbol
                    and doc.accession
                    and filing.accession
                    and doc.accession.replace("-", "") == filing.accession.replace("-", "")
                    and _CIK.match(doc.url)
                ):
                    ticker_evidence = _cover_row(symbol, doc.text)
                if not ticker_evidence:
                    warnings.append("unverified_filing_ticker")
                    doc = None
        else:
            errors["annual_filing"] = "DATA_NOT_FOUND"
    except FinanceError as exc:
        errors[lookup] = exc.effective_code
    profile_cik = profile.cik if profile else None
    match = _CIK.match(doc.url) if doc else None
    filing_cik = match[1].zfill(10) if match else None
    cik = profile_cik or filing_cik
    if not cik:
        warnings.append("missing_cik")
    if profile_cik and filing_cik and profile_cik != filing_cik:
        warnings.append("conflicting_cik")
        cik = None
    if "unverified_filing_ticker" in warnings:
        cik = None
    share_class, evidence, aliases = _listing_details(
        symbol, ticker_evidence or (doc.text if doc else "")
    )
    if (
        sec_symbol != symbol
        and doc
        and not (
            aliases
            or re.search(r"(?<![\w.-])" + re.escape(symbol) + r"(?![\w.-])", doc.text[:8000])
        )
    ):
        warnings.append("unverified_alias")
        cik = None
    elif sec_symbol != symbol and doc and sec_symbol not in aliases:
        aliases.append(sec_symbol)
    returned = profile.provider_symbol if profile else None
    if returned and returned not in [symbol, *aliases]:
        warnings.append("provider_symbol_mismatch")
        cik = None
    adr = profile.is_adr if profile else None
    ratios, quotes = _ratios(doc.text) if doc and doc.form_type in {"20-F", "40-F"} else (set(), [])
    if ratios and adr is False:
        warnings.append("conflicting_adr_status")
        adr = None
    elif ratios:
        adr = True
    if len(ratios) > 1:
        warnings.append("ambiguous_ads_ratio")
    if adr and not ratios:
        warnings.append("missing_ads_ratio")
    sub = _SUBSIDIARY.search((profile.description or "")[:700]) if profile else None
    if sub:
        warnings.append("possible_subsidiary")
    if not profile or not profile.exchange or not profile.currency:
        warnings.append("incomplete_listing")
    return Listing(
        symbol=symbol,
        name=profile.name if profile else None,
        exchange=profile.exchange if profile else None,
        currency=profile.currency if profile else None,
        isin=profile.isin if profile else None,
        profile_cik=profile_cik,
        filing_cik=filing_cik,
        cik=cik,
        provider_symbol=returned,
        aliases=aliases,
        share_class=share_class if cik else None,
        class_evidence=evidence,
        is_adr=adr,
        ordinary_shares_per_ads=next(iter(ratios)) if adr and len(ratios) == 1 and cik else None,
        ratio_evidence=quotes,
        subsidiary_evidence=sub[0] if sub else None,
        filing_date=doc.filing_date if doc else None,
        filing_form=doc.form_type if doc else None,
        ticker_evidence=ticker_evidence,
        filing_url=doc.url if doc else None,
        profile_source=profile.source if profile else None,
        profile_fetched_at=profile.fetched_at if profile else None,
        filing_fetched_at=doc.fetched_at if doc else None,
        errors=errors,
        warnings=warnings,
    )


def identity_check(client: OneFinanceClient, symbols: list[str], no_cache: bool) -> IdentityCheck:
    names = list(dict.fromkeys(normalize_symbol(s) for s in symbols))
    if not names:
        raise InvalidArgumentError("Supply at least one symbol.")
    rows = [_identify(client, s, no_cache) for s in names]
    groups: dict[str, list[str]] = {}
    for r in rows:
        if r.cik:
            groups.setdefault(r.cik, []).append(r.symbol)
    shared = {k: v for k, v in groups.items() if len(v) > 1}
    for i, r in enumerate(rows):
        if r.cik in shared:
            rows[i] = r.model_copy(update={"warnings": [*r.warnings, "shared_issuer"]})
    sources = {r.profile_source for r in rows if r.profile_source}
    if any(r.filing_url for r in rows):
        sources.add("edgar")
    return IdentityCheck(
        rows=rows,
        shared_issuers=shared,
        sources=sorted(sources),
        fetched_at=min(
            (t for r in rows for t in (r.profile_fetched_at, r.filing_fetched_at) if t),
            default=None,
        ),
    )
