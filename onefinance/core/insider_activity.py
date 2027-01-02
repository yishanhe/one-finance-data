"""Bounded SEC Form 4 XML review with transaction-level evidence."""

from __future__ import annotations

import re
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from lxml import etree  # type: ignore[import-untyped]

from onefinance.cache.keys import make_key
from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import FinanceError, InsufficientDataError, InvalidArgumentError
from onefinance.core.models import (
    FinanceModel,
    SecFiling,
    SecFilingDocument,
    SecSubmissionsCoverage,
)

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
_PLAN = re.compile(
    r"\b(?:transactions?|sales?|purchases?|shares?)\b[^.;]{0,75}?"
    r"\b(?:pursuant to|under|in accordance with)\b[^.;]{0,75}?"
    r"\b10b5[-‐‑–]1\b",
    re.I,
)
_NOT_PLAN = re.compile(r"\b(?:not|never|except|excluding|only some|may be)\b", re.I)


class ReportingOwner(FinanceModel):
    cik: str
    name: str
    title: str | None
    roles: list[str]


class FormRow(FinanceModel):
    accession: str
    derivative: bool
    row: int
    url: str


class OwnershipTransaction(FormRow):
    issuer_cik: str
    issuer_symbol: str | None
    issuer_name: str | None
    filing_10b5_1: bool | None
    plan_footnotes: list[str]
    replaces: FormRow | None = None
    correction_note: str | None = None
    duplicate_of: FormRow | None = None
    filing_date: date
    accepted_at: datetime | None
    fetched_at: datetime
    owners: list[ReportingOwner]
    security: str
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

    def reference(self) -> FormRow:
        return FormRow(
            accession=self.accession, derivative=self.derivative, row=self.row, url=self.url
        )


class InsiderCluster(FinanceModel):
    trade_date: date
    code: str
    owner_ciks: list[str]
    accessions: list[str]


class OwnershipSnapshot(FinanceModel):
    """Latest reported post-trade balance for one owner set and position.

    ``revision_status`` is ``revised`` when a matched 4/A line feeds the
    snapshot, ``unresolved_amendment`` when an unmatched 4/A covers the same
    owners and security, and ``as_filed`` otherwise. ``chain_status`` checks
    consecutive ``shares_after`` values against the intervening signed share
    counts: ``consistent``, ``gap`` (the sample cannot reconcile the balance,
    which missing intervening filings can also cause) or ``unverified``.
    """

    owner_ciks: list[str]
    security: str
    derivative: bool
    ownership: str | None
    ownership_detail: str | None
    shares_after: float | None
    trade_date: date
    filing_date: date
    accession: str
    revision_status: str
    chain_status: str
    discrepancy_shares: float | None
    cross_checked: bool


class InsiderActivity(FinanceModel):
    symbol: str
    since: date | None
    until: date | None
    as_of: date | None
    codes: list[str]
    scanned: list[str]
    amendments: list[str]
    unresolved_amendments: dict[str, str]
    duplicate_reports: int
    plan_transactions: int
    plan_net_usd: float | None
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
    coverage: SecSubmissionsCoverage
    paged_originals: list[str] = []
    ownership_snapshot: list[OwnershipSnapshot] = []

    def metadata(self) -> dict[str, Any]:
        complete = (
            self.coverage.history_complete
            and not self.more_filings
            and not self.failures
            and not self.unresolved_amendments
        )
        return dict(
            sources=["edgar"],
            rows=len(self.transactions),
            coverage=self.coverage.scope,
            data_quality="complete" if complete else "partial",
            history_complete=complete,
            submissions_coverage=self.coverage.model_dump(mode="json"),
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
    max_archives: int = 8,
) -> tuple[date | None, date | None, date | None, list[str]]:
    start, end, cutoff = _date(since), _date(until), _date(as_of)
    if start and end and start > end:
        raise InvalidArgumentError("since must not follow until.")
    if not 1 <= filings <= 50 or offset < 0 or not 1 <= limit <= 200:
        raise InvalidArgumentError("Use 1 to 50 filings, nonnegative offset and 1 to 200 rows.")
    if (
        isinstance(max_archives, bool)
        or not isinstance(max_archives, int)
        or not (0 <= max_archives <= 50)
    ):
        raise InvalidArgumentError("Use 0 to 50 SEC archive files.")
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


@dataclass
class _Report:
    rows: list[OwnershipTransaction]
    original_date: date | None
    remarks: str


def _parse(f: SecFiling, doc: SecFilingDocument) -> _Report:
    assert f.accession
    root = etree.fromstring(
        (doc.html or "").encode(),
        parser=etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False),
    )
    if root.tag != "ownershipDocument" or root.findtext("documentType") != f.form_type:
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
                    plan_footnotes=[
                        key
                        for key, text in footnotes.items()
                        if _PLAN.search(text) and not _NOT_PLAN.search(text)
                    ],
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
    submitted = root.findtext("dateOfOriginalSubmission")
    return _Report(
        rows,
        date.fromisoformat(submitted) if submitted else None,
        (root.findtext("remarks") or "").strip(),
    )


def _trade_key(r: OwnershipTransaction) -> tuple[Any, ...]:
    return (
        r.issuer_cik,
        r.derivative,
        r.security.casefold(),
        r.trade_date,
        r.code,
        r.direction,
        r.strike,
        r.expiry,
        r.underlying,
    )


def _owners(r: OwnershipTransaction) -> frozenset[str]:
    return frozenset(o.cik for o in r.owners)


def _correct(
    originals: dict[str, _Report],
    amendment: _Report,
    replacements: dict[FormRow, OwnershipTransaction],
) -> str | None:
    """Instruction 9 permits a subset of lines. Apply an amendment atomically."""
    if not amendment.rows or not amendment.original_date:
        return "missing_original_date_or_rows"
    new = amendment.rows[0]
    candidates = [
        report.rows
        for report in originals.values()
        if report.rows
        and report.rows[0].filing_date == amendment.original_date
        and report.rows[0].issuer_cik == new.issuer_cik
        and _owners(report.rows[0]) == _owners(new)
    ]
    if len(candidates) != 1:
        return "original_not_found" if not candidates else "ambiguous_original"
    rows = candidates[0]
    prior = rows[0]
    if (
        prior.filing_date > new.filing_date
        or not prior.accepted_at
        or not new.accepted_at
        or not prior.accepted_at.tzinfo
        or not new.accepted_at.tzinfo
        or prior.accepted_at >= new.accepted_at
    ):
        return "unverified_filing_order"
    updates: dict[FormRow, OwnershipTransaction] = {}
    for row in amendment.rows:
        matches = [
            old
            for old in rows
            if _trade_key(row) == _trade_key(old)
            and row.ownership == old.ownership
            and row.ownership_detail == old.ownership_detail
        ]
        if len(matches) > 1:
            # Repeated trades on a day can have distinct fills. Only retain exact
            # economic matches in this case (e.g. a correction to a footnote).
            matches = [
                old
                for old in matches
                if (old.shares, old.price_per_share, old.shares_after)
                == (row.shares, row.price_per_share, row.shares_after)
            ]
        if len(matches) != 1 or matches[0].reference() in updates:
            return "unmatched_or_ambiguous_line"
        ref = matches[0].reference()
        if ref in replacements:
            return "multiple_revisions"
        notes = [amendment.remarks, *row.footnotes.values()]
        if any(
            re.search(r"\b(?:omitted|additional|unreported|inadvertently excluded)\b", t, re.I)
            for t in notes
        ):
            return "possible_added_line"
        correction = next(
            (
                t
                for t in notes
                if re.search(
                    r"\b(?:correct(?:s|ed|ing|ion)?|incorrect(?:ly)?|misstated|restates?)\b",
                    t,
                    re.I,
                )
            ),
            None,
        )
        if not correction:
            return "unverified_correction"
        updates[ref] = row.model_copy(
            update={
                "replaces": ref,
                "correction_note": correction,
            }
        )
    replacements.update(updates)
    return None


def _same_position(a: OwnershipTransaction, b: OwnershipTransaction) -> bool:
    if a.ownership == b.ownership:
        if a.ownership == "I" and not a.ownership_detail:
            return False
        if a.ownership_detail != b.ownership_detail:
            return False
        return bool(_owners(a) & _owners(b))
    indirect, direct = (a, b) if a.ownership == "I" else (b, a)
    detail = re.sub(r"^by\s+", "", (indirect.ownership_detail or "").casefold())
    return len(direct.owners) == 1 and direct.owners[0].name.casefold() == detail


def _mark_duplicates(rows: list[OwnershipTransaction]) -> set[FormRow]:
    """Only collapse cross-filing trades with an identifiable shared position."""
    seen: dict[tuple[Any, ...], list[OwnershipTransaction]] = defaultdict(list)
    overlaps: set[FormRow] = set()
    for index, row in enumerate(rows):
        if row.signed_usd is None or row.shares_after is None or row.ownership not in ("D", "I"):
            continue
        key = (*_trade_key(row), row.shares, row.price_per_share, row.shares_after)
        for other in seen[key]:
            if other.accession == row.accession or not _same_position(row, other):
                continue
            rows[index] = row.model_copy(
                update={
                    "duplicate_of": other.reference(),
                    "signed_usd": None,
                    "exclusion": "duplicate_report",
                }
            )
            overlaps.add(other.reference())
            break
        else:
            seen[key].append(row)
    return overlaps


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


def _ownership_snapshot(
    rows: list[OwnershipTransaction],
    revisions: dict[str, _Report],
    unresolved: dict[str, str],
) -> list[OwnershipSnapshot]:
    """Latest post-trade balance per position, checked against revisions."""
    pending = [
        row
        for accession, report in revisions.items()
        if accession in unresolved
        for row in report.rows
    ]
    groups: dict[tuple[Any, ...], list[OwnershipTransaction]] = defaultdict(list)
    for row in rows:
        if row.duplicate_of:
            continue
        key = (
            _owners(row),
            row.security.casefold(),
            row.derivative,
            row.ownership,
            row.ownership_detail,
        )
        groups[key].append(row)
    snapshot = []
    for (owners, _security, derivative, ownership, detail), group in groups.items():
        ordered = sorted(group, key=lambda r: (r.trade_date, r.filing_date, r.accession, r.row))
        latest = ordered[-1]
        checked = False
        discrepancy: float | None = None
        for prior, current in zip(ordered, ordered[1:], strict=False):
            if prior.shares_after is None or current.shares_after is None or current.shares is None:
                continue
            checked = True
            expected = Decimal(str(prior.shares_after)) + Decimal(str(current.shares)) * (
                1 if current.direction == "A" else -1
            )
            gap = abs(Decimal(str(current.shares_after)) - expected)
            if gap > Decimal("0.001"):
                discrepancy = max(discrepancy or 0.0, float(gap))
        if any(
            _owners(row) & owners
            and row.security.casefold() == latest.security.casefold()
            and row.derivative == derivative
            for row in pending
        ):
            revision_status = "unresolved_amendment"
        elif any(row.replaces for row in ordered):
            revision_status = "revised"
        else:
            revision_status = "as_filed"
        chain_status = (
            "gap" if discrepancy is not None else "consistent" if checked else "unverified"
        )
        snapshot.append(
            OwnershipSnapshot(
                owner_ciks=sorted(owners),
                security=latest.security,
                derivative=derivative,
                ownership=ownership,
                ownership_detail=detail,
                shares_after=latest.shares_after,
                trade_date=latest.trade_date,
                filing_date=latest.filing_date,
                accession=latest.accession,
                revision_status=revision_status,
                chain_status=chain_status,
                discrepancy_shares=discrepancy,
                cross_checked=(
                    latest.shares_after is not None
                    and revision_status != "unresolved_amendment"
                    and chain_status == "consistent"
                ),
            )
        )
    snapshot.sort(key=lambda s: (s.trade_date, s.accession), reverse=True)
    return snapshot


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
    max_archives: int = 8,
) -> InsiderActivity:
    symbol = normalize_symbol(symbol)
    start, end, cutoff, selected = filters(
        since, until, as_of, codes, filings, offset, limit, max_archives
    )
    # R132 archive search. ``until=cutoff`` is the stable cutoff: filings
    # accepted after as_of never enter, so paging older filings with the same
    # as_of returns the same window. Coverage discloses unsearched ranges.
    found = client.get_sec_filing_history(
        symbol,
        form="4,4/A",
        since=start,
        until=cutoff,
        limit=filings,
        max_archives=max_archives,
        no_cache=no_cache,
    )
    coverage = found.coverage
    reports = found.filings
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
    originals: dict[str, _Report] = {}
    revisions: dict[str, _Report] = {}
    unresolved: dict[str, str] = {}
    first_error: FinanceError | None = None
    last_request = 0.0

    def load(f: SecFiling) -> _Report:
        nonlocal last_request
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
        return _parse(f, doc)

    for accession, f in list(eligible.items())[:filings]:
        if f.form_type == "4/A":
            amendments.append(accession)
        try:
            parsed = load(f)
        except FinanceError as exc:
            first_error = first_error or exc
            failures[accession] = exc.effective_code
            if f.form_type == "4/A":
                unresolved[accession] = exc.effective_code
            continue
        except (ValueError, etree.XMLSyntaxError):
            if f.form_type == "4/A":
                unresolved[accession] = "unverified_form"
            else:
                failures[accession] = "unverified_form"
            continue
        if f.form_type == "4/A":
            revisions[accession] = parsed
        else:
            scanned.append(accession)
            originals[accession] = parsed
    replacements: dict[FormRow, OwnershipTransaction] = {}
    for accession, amendment in reversed(revisions.items()):
        if reason := _correct(originals, amendment, replacements):
            unresolved[accession] = reason
    # Page older filings for amendments whose original fell outside the
    # budget or before ``since``: search the original submission date through
    # the archives, still bounded by the as_of cutoff. Fetched originals are
    # disclosed in paged_originals and do not consume the filings budget.
    paged_originals: list[str] = []
    for accession, reason in list(unresolved.items()):
        pending_amendment = revisions.get(accession)
        if (
            reason != "original_not_found"
            or pending_amendment is None
            or not pending_amendment.original_date
        ):
            continue
        try:
            older = client.get_sec_filing_history(
                symbol,
                form="4",
                since=pending_amendment.original_date,
                until=pending_amendment.original_date,
                limit=10,
                max_archives=max_archives,
                no_cache=no_cache,
            )
        except FinanceError as exc:
            failures[accession] = exc.effective_code
            continue
        fetched = 0
        for candidate in older.filings:
            if fetched >= 5:
                break
            if (
                not candidate.accession
                or candidate.accession in originals
                or candidate.form_type != "4"
                or candidate.filing_date != pending_amendment.original_date
            ):
                continue
            if cutoff and (
                not candidate.accepted_at
                or not candidate.accepted_at.tzinfo
                or candidate.accepted_at.astimezone(ZoneInfo("America/New_York")).date() > cutoff
            ):
                continue
            fetched += 1
            try:
                originals[candidate.accession] = load(candidate)
            except FinanceError as exc:
                failures[candidate.accession] = exc.effective_code
                continue
            except (ValueError, etree.XMLSyntaxError):
                failures[candidate.accession] = "unverified_form"
                continue
            paged_originals.append(candidate.accession)
        if reason := _correct(originals, pending_amendment, replacements):
            unresolved[accession] = reason
            if not older.coverage.request_satisfied:
                failures[accession] = "original_search_incomplete"
        else:
            del unresolved[accession]
    if not originals and first_error:
        raise first_error
    if not originals and failures:
        raise InsufficientDataError("No verifiable Form 4 XML in the selected window.")
    rows = [
        replacements.get(r.reference(), r)
        for report in originals.values()
        for r in report.rows
        if (not start or r.trade_date >= start)
        and (not end or r.trade_date <= end)
        and (not cutoff or r.trade_date <= cutoff)
        and (not selected or r.code in selected)
    ]
    rows.sort(key=lambda r: (r.trade_date, r.filing_date, r.accession), reverse=True)
    overlaps = _mark_duplicates(rows)
    priced = [r for r in rows if r.signed_usd is not None]
    unpriced = sum(r.exclusion == "missing_price_or_shares" for r in rows)
    plan_refs = {r.duplicate_of for r in rows if r.duplicate_of and r.plan_footnotes}
    planned = [r for r in priced if r.plan_footnotes or r.reference() in plan_refs]

    def net(trades: list[OwnershipTransaction]) -> float | None:
        if not trades or unpriced or unresolved or failures or not coverage.request_satisfied:
            return None
        return float(sum(Decimal(str(r.signed_usd)) for r in trades))

    groups: dict[tuple[date, str], list[OwnershipTransaction]] = defaultdict(list)
    sides: dict[str, set[str]] = defaultdict(set)
    for r in rows:
        if r.exclusion in (None, "missing_price_or_shares", "duplicate_report"):
            sides[r.code].update(o.cik for o in r.owners)
            if len(r.owners) == 1 and not r.duplicate_of and r.reference() not in overlaps:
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
        unresolved_amendments=unresolved,
        duplicate_reports=sum(r.duplicate_of is not None for r in rows),
        plan_transactions=len(planned),
        plan_net_usd=net(planned),
        failures=failures,
        more_filings=len(eligible) > filings or bool(coverage.unsearched_ranges),
        code_counts=dict(Counter(r.code for r in rows)),
        distinct_owners=len({o.cik for r in rows for o in r.owners}),
        buyers=len(sides["P"]),
        sellers=len(sides["S"]),
        net_usd=net(priced),
        priced_transactions=len(priced),
        unpriced_transactions=unpriced,
        clusters=clusters,
        total_matches=len(rows),
        offset=offset,
        next_offset=offset + limit if offset + limit < len(rows) else None,
        transactions=rows[offset : offset + limit],
        coverage=coverage,
        paged_originals=paged_originals,
        ownership_snapshot=_ownership_snapshot(rows, revisions, unresolved),
    )
