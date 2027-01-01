"""Bounded SEC Form 4 XML review with transaction-level evidence."""

from __future__ import annotations

import re
import time
from collections import Counter, defaultdict
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from lxml import etree  # type: ignore[import-untyped]

from onefinance.cache.keys import make_key
from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import FinanceError, InsufficientDataError, InvalidArgumentError
from onefinance.core.models import FinanceModel, SecFiling, SecFilingDocument

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient
    from onefinance.providers.base import BaseProvider

# SEC Form 4, instruction 8. P and S can include private transactions.
_CODES = {
    "P": "purchase",
    "S": "sale",
    "A": "grant_or_award",
    "D": "disposition_to_issuer",
    "F": "tax_or_exercise_payment",
    "M": "exercise_or_conversion",
    "C": "conversion",
    "X": "exercise",
    "O": "exercise",
    "G": "gift",
    "I": "discretionary",
    "J": "other",
    "E": "expiration",
    "H": "expiration_or_cancellation",
    "K": "equity_swap",
    "L": "small_acquisition",
    "U": "tender",
    "V": "voluntary",
    "W": "inheritance",
    "Z": "voting_trust",
}
_TAX_SALE = re.compile(
    r"(?<!not )\b(?:sold|sales? (?:were |was )?made) (?:solely )?to (?:cover|satisfy|pay) "
    r"(?:\w+ ){0,4}tax(?:es)?\b|\bsell-to-cover (?:\w+ ){0,4}tax(?:es)?\b",
    re.I,
)


class ReportingOwner(FinanceModel):
    cik: str
    name: str
    title: str | None
    roles: list[str]


class OwnershipTransaction(FinanceModel):
    issuer_cik: str
    issuer_symbol: str | None
    issuer_name: str | None
    filing_10b5_1: bool | None
    accession: str
    filing_date: date
    accepted_at: datetime | None
    url: str
    fetched_at: datetime
    owners: list[ReportingOwner]
    security: str
    derivative: bool
    row: int
    trade_date: date
    code: str
    category: str
    venue_mentions: list[str]
    direction: str
    shares: float | None
    price_per_share: float | None
    shares_after: float | None
    ownership: str | None
    ownership_detail: str | None
    strike: float | None
    exercisable: str | None
    expiry: str | None
    underlying: str | None
    underlying_shares: float | None
    footnotes: dict[str, str]
    signed_usd: float | None
    exclusion: str | None


class InsiderCluster(FinanceModel):
    trade_date: date
    code: str
    owner_ciks: list[str]
    accessions: list[str]


class InsiderActivity(FinanceModel):
    symbol: str
    since: date | None
    until: date | None
    as_of: date | None
    codes: list[str]
    scanned: list[str]
    amendments: list[str]
    failures: dict[str, str]
    more_filings: bool
    code_counts: dict[str, int]
    distinct_owners: int
    buyers: int
    sellers: int
    net_usd: float | None
    priced_transactions: int
    unpriced_transactions: int
    clusters: list[InsiderCluster]
    total_matches: int
    offset: int
    next_offset: int | None
    transactions: list[OwnershipTransaction]

    def metadata(self) -> dict[str, Any]:
        return dict(
            sources=["edgar"],
            rows=len(self.transactions),
            coverage="recent_submissions",
            data_quality="partial",
            history_complete=False,
        )


def _date(value: str | date | None) -> date | None:
    if value is None:
        return None
    try:
        return date.fromisoformat(value) if isinstance(value, str) else value
    except ValueError as exc:
        raise InvalidArgumentError("Use YYYY-MM-DD for insider dates.") from exc


def filters(
    since: date | str | None,
    until: date | str | None,
    as_of: date | str | None,
    codes: str | None,
    filings: int,
    offset: int,
    limit: int,
) -> tuple[date | None, date | None, date | None, list[str]]:
    start, end, cutoff = _date(since), _date(until), _date(as_of)
    if start and end and start > end:
        raise InvalidArgumentError("since must not follow until.")
    if not 1 <= filings <= 50 or offset < 0 or not 1 <= limit <= 200:
        raise InvalidArgumentError("Use 1 to 50 filings, nonnegative offset and 1 to 200 rows.")
    selected = sorted({s.strip().upper() for s in codes.split(",")}) if codes is not None else []
    if any(code not in _CODES for code in selected):
        raise InvalidArgumentError("Supply comma-separated SEC transaction codes such as P,S.")
    return start, end, cutoff, selected


def _number(node: Any, path: str) -> float | None:
    value = node.findtext(path)
    if not value or not value.strip():
        return None
    if not re.fullmatch(r"(?:\d{1,20}(?:\.\d{0,18})?|\.\d{1,18})", value.strip()):
        raise ValueError("invalid_quantity")
    return float(value)


def _owner(node: Any) -> ReportingOwner:
    cik = node.findtext("reportingOwnerId/rptOwnerCik") or ""
    name = node.findtext("reportingOwnerId/rptOwnerName")
    if not cik.isdigit() or not name:
        raise ValueError("missing_owner")
    rel = "reportingOwnerRelationship/"
    return ReportingOwner(
        cik=cik.zfill(10),
        name=name,
        title=node.findtext(rel + "officerTitle"),
        roles=[
            key
            for key in ("isDirector", "isOfficer", "isTenPercentOwner", "isOther")
            if node.findtext(rel + key) in ("true", "1")
        ],
    )


def _parse(f: SecFiling, doc: SecFilingDocument) -> list[OwnershipTransaction]:
    assert f.accession
    root = etree.fromstring(
        (doc.html or "").encode(),
        parser=etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False),
    )
    if root.tag != "ownershipDocument" or root.findtext("documentType") != "4":
        raise ValueError("unexpected_form")
    issuer = root.findtext("issuer/issuerCik") or ""
    if not issuer.isdigit() or not f.cik or issuer.zfill(10) != f.cik.zfill(10):
        raise ValueError("issuer_mismatch")
    owners = [_owner(n) for n in root.findall("reportingOwner")]
    if not owners:
        raise ValueError("missing_owner")
    plan = root.findtext("aff10b5One")
    notes = {
        n.get("id"): " ".join("".join(n.itertext()).split())
        for n in root.findall("footnotes/footnote")
        if n.get("id")
    }
    rows = []
    for base in ("nonDerivative", "derivative"):
        derivative = base == "derivative"
        for index, node in enumerate(root.findall(f"{base}Table/{base}Transaction")):
            code = node.findtext("transactionCoding/transactionCode")
            security = node.findtext("securityTitle/value")
            direction = node.findtext("transactionAmounts/transactionAcquiredDisposedCode/value")
            if not security or not code or direction not in ("A", "D"):
                raise ValueError("missing_transaction_field")
            trade_date = date.fromisoformat(node.findtext("transactionDate/value") or "")
            footnotes = {
                n.get("id"): notes[n.get("id")]
                for n in node.iter("footnoteId")
                if n.get("id") in notes
            }
            shares = _number(node, "transactionAmounts/transactionShares/value")
            price = _number(node, "transactionAmounts/transactionPricePerShare/value")
            category = _CODES.get(code, "unknown")
            if code == "S" and any(_TAX_SALE.search(t) for t in footnotes.values()):
                category = "tax_sale"
            venues = [
                label
                for label, pattern in (
                    ("open_market", r"\bopen[ -]market\b"),
                    (
                        "private",
                        r"\b(?:privately negotiated|private (?:sale|purchase|transaction))\b",
                    ),
                )
                if code in ("P", "S")
                and any(re.search(pattern, t, re.I) for t in footnotes.values())
            ]
            exclusion = None
            if derivative:
                exclusion = "derivative"
            elif code not in ("P", "S"):
                exclusion = "non_trade_code"
            elif direction != ("A" if code == "P" else "D"):
                exclusion = "inconsistent_direction"
            elif node.findtext("transactionCoding/equitySwapInvolved") in ("true", "1"):
                exclusion = "swap"
            elif category == "tax_sale":
                exclusion = "tax_sale"
            elif not re.search(
                r"\b(?:common (?:stock|shares?)|ordinary shares?)\b", security, re.I
            ):
                exclusion = "other_security"
            elif shares is None or price is None:
                exclusion = "missing_price_or_shares"
            amount = None
            if exclusion is None:
                assert shares is not None and price is not None
                amount = float(
                    Decimal(str(shares)) * Decimal(str(price)) * (1 if code == "P" else -1)
                )
            rows.append(
                OwnershipTransaction(
                    issuer_cik=issuer.zfill(10),
                    issuer_symbol=root.findtext("issuer/issuerTradingSymbol"),
                    issuer_name=root.findtext("issuer/issuerName"),
                    filing_10b5_1={"1": True, "true": True, "0": False, "false": False}.get(plan),
                    accession=f.accession,
                    filing_date=f.filing_date,
                    accepted_at=f.accepted_at,
                    url=doc.url,
                    fetched_at=doc.fetched_at,
                    owners=owners,
                    security=security,
                    derivative=derivative,
                    row=index,
                    trade_date=trade_date,
                    code=code,
                    category=category,
                    venue_mentions=venues,
                    direction=direction,
                    shares=shares,
                    price_per_share=price,
                    shares_after=_number(
                        node, "postTransactionAmounts/sharesOwnedFollowingTransaction/value"
                    ),
                    ownership=node.findtext("ownershipNature/directOrIndirectOwnership/value"),
                    ownership_detail=node.findtext("ownershipNature/natureOfOwnership/value"),
                    strike=_number(node, "conversionOrExercisePrice/value"),
                    exercisable=node.findtext("exerciseDate/value"),
                    expiry=node.findtext("expirationDate/value"),
                    underlying=node.findtext("underlyingSecurity/underlyingSecurityTitle/value"),
                    underlying_shares=_number(
                        node, "underlyingSecurity/underlyingSecurityShares/value"
                    ),
                    footnotes=footnotes,
                    signed_usd=amount,
                    exclusion=exclusion,
                )
            )
    return rows


def _raw_url(f: SecFiling) -> str:
    match = re.fullmatch(
        r"(https://www\.sec\.gov/Archives/edgar/data/(\d+)/(\d{18})/)"
        r"(?:xslF345X\d+/)?([A-Za-z0-9_-][A-Za-z0-9_.-]*\.xml)",
        f.url or "",
        re.I,
    )
    if (
        not match
        or not f.cik
        or match[2].zfill(10) != f.cik.zfill(10)
        or match[3] != (f.accession or "").replace("-", "")
    ):
        raise ValueError("invalid_form_url")
    return match[1] + match[4]


def build_activity(
    client: OneFinanceClient,
    symbol: str,
    since: date | str | None,
    until: date | str | None,
    as_of: date | str | None,
    codes: str | None,
    filings: int,
    offset: int,
    limit: int,
    no_cache: bool,
) -> InsiderActivity:
    symbol = normalize_symbol(symbol)
    start, end, cutoff, selected = filters(since, until, as_of, codes, filings, offset, limit)
    reports = client.get_sec_filings(symbol, form="4,4/A", provider="edgar", no_cache=no_cache)
    eligible: dict[str, SecFiling] = {}
    failures = {}
    for f in reports:
        if start and f.filing_date < start:
            continue
        if cutoff:
            if f.filing_date > cutoff:
                continue
            if not f.accepted_at or not f.accepted_at.tzinfo:
                failures[f.accession or "unknown"] = "missing_acceptance"
                continue
            if f.accepted_at.astimezone(ZoneInfo("America/New_York")).date() > cutoff:
                continue
        if not f.accession:
            failures["unknown"] = "missing_accession"
            continue
        eligible.setdefault(f.accession, f)
    scanned = []
    amendments = []
    rows: list[OwnershipTransaction] = []
    first_error: FinanceError | None = None
    last_request = 0.0
    for accession, f in list(eligible.items())[:filings]:
        if f.form_type == "4/A":
            amendments.append(accession)
            continue
        try:
            url = _raw_url(f)

            def fetch(
                provider: BaseProvider, filing: SecFiling = f, xml_url: str = url
            ) -> SecFilingDocument:
                nonlocal last_request
                delay = last_request + 0.11 - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                last_request = time.monotonic()
                return provider.get_sec_filing_text(filing.model_copy(update={"url": xml_url}))

            doc: SecFilingDocument = client._cached_fetch(
                cache_key=make_key("sec_ownership_xml", symbol=symbol, url=url),
                symbol=symbol,
                endpoint="sec_filing_text",
                provider_name="edgar",
                no_cache=no_cache,
                fetch_fn=fetch,
            )
            parsed = _parse(f, doc)
        except FinanceError as exc:
            first_error = first_error or exc
            failures[accession] = exc.effective_code
            continue
        except (ValueError, etree.XMLSyntaxError):
            failures[accession] = "unverified_form"
            continue
        scanned.append(accession)
        rows.extend(
            r
            for r in parsed
            if (not start or r.trade_date >= start)
            and (not end or r.trade_date <= end)
            and (not cutoff or r.trade_date <= cutoff)
            and (not selected or r.code in selected)
        )
    if not scanned and first_error:
        raise first_error
    if not scanned and failures:
        raise InsufficientDataError("No verifiable Form 4 XML in the selected window.")
    rows.sort(key=lambda r: (r.trade_date, r.filing_date, r.accession), reverse=True)
    priced = [r for r in rows if r.signed_usd is not None]
    unpriced = sum(r.exclusion == "missing_price_or_shares" for r in rows)
    net = (
        sum(Decimal(str(r.signed_usd)) for r in priced)
        if priced and not unpriced and not amendments and not failures
        else None
    )
    groups: dict[tuple[date, str], list[OwnershipTransaction]] = defaultdict(list)
    sides: dict[str, set[str]] = defaultdict(set)
    for r in rows:
        if r.exclusion in (None, "missing_price_or_shares"):
            sides[r.code].update(o.cik for o in r.owners)
            if len(r.owners) == 1:
                groups[r.trade_date, r.code].append(r)
    clusters = []
    for (day, code), group in groups.items():
        owners = sorted({r.owners[0].cik for r in group})
        if len(owners) >= 2:
            clusters.append(
                InsiderCluster(
                    trade_date=day,
                    code=code,
                    owner_ciks=owners,
                    accessions=sorted({r.accession for r in group}),
                )
            )
    return InsiderActivity(
        symbol=symbol,
        since=start,
        until=end,
        as_of=cutoff,
        codes=selected,
        scanned=scanned,
        amendments=amendments,
        failures=failures,
        more_filings=len(eligible) > filings,
        code_counts=dict(Counter(r.code for r in rows)),
        distinct_owners=len({o.cik for r in rows for o in r.owners}),
        buyers=len(sides["P"]),
        sellers=len(sides["S"]),
        net_usd=float(net) if net is not None else None,
        priced_transactions=len(priced),
        unpriced_transactions=unpriced,
        clusters=clusters,
        total_matches=len(rows),
        offset=offset,
        next_offset=offset + limit if offset + limit < len(rows) else None,
        transactions=rows[offset : offset + limit],
    )
