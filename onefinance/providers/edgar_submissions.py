"""SEC EDGAR submissions manifest parsing, bounded archive traversal, and coverage."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

from onefinance.core.errors import InvalidArgumentError, ProviderError, RateLimitError
from onefinance.core.models import (
    FinanceModel,
    SecFiling,
    SecSubmissionsCoverage,
    SecSubmissionsResult,
    UnsearchedRange,
    UnsearchedReason,
)
from onefinance.providers._fiscal import acceptance, optional_date
from onefinance.providers._utils import utc_now

logger = logging.getLogger(__name__)

SUBMISSIONS_BASE_URL = "https://data.sec.gov/submissions/"
SUBMISSIONS_ROOT_URL = SUBMISSIONS_BASE_URL + "CIK{cik:010d}.json"
ARCHIVE_PREFIX = "https://www.sec.gov/Archives/edgar/data/"
ARCHIVE_DOC_URL = ARCHIVE_PREFIX + "{cik}/{accession}/{document}"
DEFAULT_MAX_ARCHIVE_REQUESTS = 8
MAX_ARCHIVE_REQUESTS_LIMIT = 50

_CORE_COLUMNS = ("accessionNumber", "filingDate", "form")
_ARCHIVE_NAME_RE = re.compile(
    r"^CIK(?P<cik>[0-9]{10})-submissions-(?P<seq>[0-9]{3,})\.json$",
    re.ASCII,
)
_ACCESSION_DASHED_RE = re.compile(r"^[0-9]{10}-[0-9]{2}-[0-9]{6}$", re.ASCII)
_ACCESSION_COMPACT_RE = re.compile(r"^[0-9]{18}$", re.ASCII)
_ISO_DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$", re.ASCII)
_DOC_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_.-]+$", re.ASCII)

_BLOCKING_GAPS = frozenset(
    {
        "unverified_cik",
        "manifest_missing",
        "untrusted_archive_path",
        "archives_disabled",
        "archive_request_cap",
        "archive_missing",
        "archive_fetch_failed",
        "archive_malformed",
        "archive_incomplete",
        "recent_incomplete",
    }
)


class ArchiveManifestEntry(FinanceModel):
    """One entry from ``filings.files`` in a root SEC submissions payload."""

    name: str
    url: str | None = None
    filing_count: int | None = None
    filing_from: date | None = None
    filing_to: date | None = None
    trusted: bool = True
    issue: str | None = None


@dataclass(frozen=True, slots=True)
class ParsedSubmissionTable:
    """Internal result of parsing a columnar SEC submissions table."""

    filings: list[SecFiling]
    raw_count: int
    skipped_rows: int
    min_date: date | None
    max_date: date | None
    malformed: bool
    incomplete: bool


@dataclass(frozen=True, slots=True)
class ValidatedQuery:
    """Pre-validated submissions query arguments."""

    forms: frozenset[str] | None
    accession: str | None
    since: date | None
    until: date | None
    min_matches: int | None
    include_archives: bool | None
    max_archive_requests: int


def normalize_cik(raw: Any) -> int | None:
    """Return a positive 10-digit-bounded integer CIK, or ``None`` if invalid."""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw if 1 <= raw <= 9_999_999_999 else None
    if isinstance(raw, str):
        text = raw.strip()
        if 1 <= len(text) <= 10 and text.isascii() and text.isdigit():
            value = int(text)
            return value if value >= 1 else None
    return None


def verify_payload_cik(
    payload: Mapping[str, Any],
    expected_cik: int,
    *,
    source: str = "edgar",
    label: str = "submissions",
) -> bool:
    """Verify ``payload['cik']`` when present.

    Returns ``True`` if verified, ``False`` if absent/``None``, and raises
    ``ProviderError`` when present and invalid or mismatched.
    """
    if "cik" not in payload or payload["cik"] is None:
        return False
    actual = normalize_cik(payload["cik"])
    if actual is None or actual != expected_cik:
        raise ProviderError(
            code="PROVIDER_ERROR",
            message=f"SEC EDGAR {label} CIK mismatch for CIK{expected_cik:010d}",
            provider=source,
            retry_safe=False,
        )
    return True


def normalize_accession(raw: str) -> str:
    """Validate and canonicalize an SEC accession to dashed ``10-2-6`` form."""
    if not isinstance(raw, str):
        raise InvalidArgumentError("Accession must be a 10-2-6 or 18-digit string.")
    text = raw.strip()
    if _ACCESSION_DASHED_RE.fullmatch(text):
        return text
    if _ACCESSION_COMPACT_RE.fullmatch(text):
        return f"{text[:10]}-{text[10:12]}-{text[12:]}"
    raise InvalidArgumentError("Accession must be a 10-2-6 or 18-digit string.")


def accession_year_window(
    accession: str, *, reference_year: int | None = None
) -> tuple[date, date]:
    """Return a padded filing-date window around the 2-digit year inside *accession*."""
    canonical = normalize_accession(accession)
    yy = int(canonical[11:13])
    ref = reference_year if reference_year is not None else utc_now().year
    year = 1900 + yy if 2000 + yy > ref + 1 else 2000 + yy
    # Include late-December after-hours submissions assigned an early-January filing date.
    return date(year - 1, 12, 25), date(year + 1, 1, 15)


def trusted_archive_url(name: Any, cik: int) -> tuple[str | None, int | None]:
    """Return ``(url, sequence)`` only for a strict CIK-bound SEC archive filename."""
    if not isinstance(name, str):
        return None, None
    match = _ARCHIVE_NAME_RE.fullmatch(name)
    if match is None:
        return None, None
    if int(match["cik"]) != cik:
        return None, None
    seq = int(match["seq"])
    if seq < 1:
        return None, None
    return f"{SUBMISSIONS_BASE_URL}{name}", seq


def build_filing_url(cik: int, accession: str | None, document: str | None) -> str | None:
    """Construct an SEC archive document URL only from validated safe components."""
    if not normalize_cik(cik) or not accession or not isinstance(document, str):
        return None
    doc = document.strip()
    if not doc or doc.startswith("/") or "\\" in doc or "?" in doc or "#" in doc or ":" in doc:
        return None
    segments = doc.split("/")
    if not 1 <= len(segments) <= 2:
        return None
    if any(not _DOC_SEGMENT_RE.fullmatch(seg) or seg in (".", "..") for seg in segments):
        return None
    try:
        canonical = normalize_accession(accession)
    except InvalidArgumentError:
        return None
    return ARCHIVE_DOC_URL.format(cik=cik, accession=canonical.replace("-", ""), document=doc)


def validate_submissions_query(
    *,
    forms: Collection[str] | None = None,
    since: date | None = None,
    until: date | None = None,
    accession: str | None = None,
    min_matches: int | None = None,
    include_archives: bool | None = None,
    max_archive_requests: int = DEFAULT_MAX_ARCHIVE_REQUESTS,
) -> ValidatedQuery:
    """Validate query parameters before issuing any network requests."""
    if since is not None and until is not None and since > until:
        raise InvalidArgumentError("since must not follow until.")
    if (
        isinstance(max_archive_requests, bool)
        or not isinstance(max_archive_requests, int)
        or not 0 <= max_archive_requests <= MAX_ARCHIVE_REQUESTS_LIMIT
    ):
        raise InvalidArgumentError(
            f"max_archive_requests must be between 0 and {MAX_ARCHIVE_REQUESTS_LIMIT}."
        )
    if min_matches is not None and (
        isinstance(min_matches, bool) or not isinstance(min_matches, int) or min_matches < 1
    ):
        raise InvalidArgumentError("min_matches must be at least 1.")
    normalized_forms: frozenset[str] | None = None
    if forms is not None:
        items = list(forms)
        if not items or any(not isinstance(f, str) or not f.strip() for f in items):
            raise InvalidArgumentError("Supply one or more non-empty SEC form types.")
        normalized_forms = frozenset(f.strip().upper() for f in items)
    canonical_accession = normalize_accession(accession) if accession is not None else None
    return ValidatedQuery(
        forms=normalized_forms,
        accession=canonical_accession,
        since=since,
        until=until,
        min_matches=min_matches,
        include_archives=include_archives,
        max_archive_requests=max_archive_requests,
    )


def _strict_iso_date(raw: Any) -> date | None:
    if not isinstance(raw, str) or not _ISO_DATE_RE.fullmatch(raw):
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


def _column_value(table: Mapping[str, Any], name: str, index: int) -> Any:
    values = table.get(name)
    if isinstance(values, list) and index < len(values):
        return values[index]
    return None


def _parse_items(raw: Any) -> list[str]:
    if isinstance(raw, str):
        return [part.strip() for part in raw.split(",") if part.strip()]
    if isinstance(raw, list):
        out: list[str] = []
        for elem in raw:
            if isinstance(elem, str) and elem.strip():
                out.append(elem.strip())
        return out
    return []


def parse_submission_table(
    table: Any,
    *,
    symbol: str,
    cik: int,
    fetched_at: datetime,
    source: str = "edgar",
    expected_count: int | None = None,
) -> ParsedSubmissionTable:
    """Parse one columnar SEC submissions table (``filings.recent`` or an archive file)."""
    if not isinstance(table, Mapping):
        return ParsedSubmissionTable([], 0, 0, None, None, malformed=True, incomplete=True)

    columns: list[list[Any]] = []
    for name in _CORE_COLUMNS:
        col = table.get(name)
        if not isinstance(col, list):
            return ParsedSubmissionTable([], 0, 0, None, None, malformed=True, incomplete=True)
        columns.append(col)

    lengths = [len(col) for col in columns]
    min_len = min(lengths)
    max_len = max(lengths)
    incomplete = min_len != max_len

    if max_len == 0:
        if expected_count is not None and expected_count > 0:
            incomplete = True
        return ParsedSubmissionTable([], 0, 0, None, None, malformed=False, incomplete=incomplete)

    if expected_count is not None and min_len != expected_count:
        incomplete = True

    cik_str = f"{cik:010d}"
    filings: list[SecFiling] = []
    skipped = 0
    min_date: date | None = None
    max_date: date | None = None
    accn_col, date_col, form_col = columns

    for i in range(min_len):
        raw_accn = accn_col[i]
        raw_date = date_col[i]
        raw_form = form_col[i]
        try:
            filing_date = _strict_iso_date(raw_date)
            if filing_date is None:
                raise ValueError("invalid filingDate")
            if not isinstance(raw_form, str) or not raw_form.strip():
                raise ValueError("invalid form")
            accession_str: str | None
            if isinstance(raw_accn, str) and raw_accn.strip():
                try:
                    accession_str = normalize_accession(raw_accn)
                except InvalidArgumentError:
                    accession_str = raw_accn.strip()
            else:
                accession_str = None
            raw_doc = _column_value(table, "primaryDocument", i)
            url = build_filing_url(
                cik, accession_str, raw_doc if isinstance(raw_doc, str) else None
            )
            raw_desc = _column_value(table, "primaryDocDescription", i)
            description = raw_desc.strip() or None if isinstance(raw_desc, str) else None
            row = SecFiling(
                symbol=symbol,
                filing_date=filing_date,
                period_end=optional_date(_column_value(table, "reportDate", i)),
                accepted_at=acceptance(_column_value(table, "acceptanceDateTime", i)),
                accession=accession_str,
                cik=cik_str,
                items=_parse_items(_column_value(table, "items", i)),
                form_type=raw_form.strip(),
                description=description,
                url=url,
                source=source,
                fetched_at=fetched_at,
            )
            filings.append(row)
            min_date = filing_date if min_date is None else min(min_date, filing_date)
            max_date = filing_date if max_date is None else max(max_date, filing_date)
        except Exception as exc:
            skipped += 1
            incomplete = True
            logger.warning("Skipping EDGAR filing %s for %s: %s", raw_accn, symbol, exc)

    return ParsedSubmissionTable(
        filings=filings,
        raw_count=min_len,
        skipped_rows=skipped,
        min_date=min_date,
        max_date=max_date,
        malformed=False,
        incomplete=incomplete,
    )


def parse_manifest(
    filings_block: Mapping[str, Any], cik: int
) -> tuple[bool, list[ArchiveManifestEntry]]:
    """Parse and validate ``filings.files`` from a root SEC submissions payload."""
    if "files" not in filings_block or not isinstance(filings_block["files"], list):
        return False, []

    seen_names: set[str] = set()
    entries_with_seq: list[tuple[ArchiveManifestEntry, int | None]] = []
    for raw in filings_block["files"]:
        if not isinstance(raw, Mapping):
            entries_with_seq.append(
                (
                    ArchiveManifestEntry(
                        name="",
                        url=None,
                        trusted=False,
                        issue="untrusted_archive_path",
                    ),
                    None,
                )
            )
            continue

        filing_from = _strict_iso_date(raw.get("filingFrom"))
        filing_to = _strict_iso_date(raw.get("filingTo"))
        issue: str | None = None
        if filing_from is not None and filing_to is not None and filing_from > filing_to:
            filing_from = None
            filing_to = None
            issue = "incomplete_manifest_entry"

        raw_count = raw.get("filingCount")
        filing_count = (
            raw_count
            if isinstance(raw_count, int) and not isinstance(raw_count, bool) and raw_count >= 0
            else None
        )

        raw_name = raw.get("name")
        url, seq = trusted_archive_url(raw_name, cik)
        if url is None or seq is None or not isinstance(raw_name, str):
            entries_with_seq.append(
                (
                    ArchiveManifestEntry(
                        name="",
                        url=None,
                        filing_count=filing_count,
                        filing_from=filing_from,
                        filing_to=filing_to,
                        trusted=False,
                        issue="untrusted_archive_path",
                    ),
                    None,
                )
            )
            continue

        if raw_name in seen_names:
            continue
        seen_names.add(raw_name)
        entries_with_seq.append(
            (
                ArchiveManifestEntry(
                    name=raw_name,
                    url=url,
                    filing_count=filing_count,
                    filing_from=filing_from,
                    filing_to=filing_to,
                    trusted=True,
                    issue=issue,
                ),
                seq,
            )
        )

    dated = [
        item
        for item in entries_with_seq
        if item[0].filing_from is not None and item[0].filing_to is not None
    ]
    undated = [
        item
        for item in entries_with_seq
        if item[0].filing_from is None or item[0].filing_to is None
    ]
    # Newest-first deterministic ordering: dated slices first, then undated by sequence.
    dated.sort(
        key=lambda item: (
            item[0].filing_to or date.min,
            item[0].filing_from or date.min,
            -(item[1] if item[1] is not None else 10**9),
        ),
        reverse=True,
    )
    undated.sort(key=lambda item: (item[1] is None, item[1] or 0, item[0].name))
    return True, [item[0] for item in (*dated, *undated)]


def _entry_overlaps(entry: ArchiveManifestEntry, lo: date | None, hi: date | None) -> bool:
    if lo is not None and hi is not None and lo > hi:
        return False
    if entry.filing_from is None or entry.filing_to is None:
        return True
    if hi is not None and entry.filing_from > hi:
        return False
    if lo is not None and entry.filing_to < lo:
        return False
    return True


def _span_overlaps(
    span_from: date | None, span_to: date | None, lo: date | None, hi: date | None
) -> bool:
    if lo is not None and hi is not None and lo > hi:
        return False
    if span_from is None or span_to is None:
        return lo is None and hi is None
    if hi is not None and span_from > hi:
        return False
    if lo is not None and span_to < lo:
        return False
    return True


def _dedupe_key(filing: SecFiling) -> tuple[Any, ...]:
    if filing.accession:
        return ("accn", filing.accession)
    return ("row", filing.filing_date, filing.form_type, filing.url, filing.description)


def _merge_filing(existing: SecFiling, incoming: SecFiling) -> SecFiling:
    updates: dict[str, Any] = {}
    if existing.period_end is None and incoming.period_end is not None:
        updates["period_end"] = incoming.period_end
    if existing.accepted_at is None and incoming.accepted_at is not None:
        updates["accepted_at"] = incoming.accepted_at
    if existing.url is None and incoming.url is not None:
        updates["url"] = incoming.url
    if existing.description is None and incoming.description is not None:
        updates["description"] = incoming.description
    if not existing.items and incoming.items:
        updates["items"] = incoming.items
    return existing.model_copy(update=updates) if updates else existing


def _sort_key(filing: SecFiling) -> tuple[date, datetime, str, str, str]:
    return (
        filing.filing_date,
        filing.accepted_at or datetime.min.replace(tzinfo=UTC),
        filing.accession or "",
        filing.form_type,
        filing.url or "",
    )


def _matches_query(filing: SecFiling, query: ValidatedQuery) -> bool:
    if query.accession is not None and filing.accession != query.accession:
        return False
    if query.forms is not None and filing.form_type.upper() not in query.forms:
        return False
    if query.since is not None and filing.filing_date < query.since:
        return False
    if query.until is not None and filing.filing_date > query.until:
        return False
    return True


def _intersect_windows(
    a_lo: date | None, a_hi: date | None, b_lo: date | None, b_hi: date | None
) -> tuple[date | None, date | None]:
    lo = max(a_lo, b_lo) if a_lo is not None and b_lo is not None else (a_lo or b_lo)
    hi = min(a_hi, b_hi) if a_hi is not None and b_hi is not None else (a_hi or b_hi)
    return lo, hi


def _record_gap(gaps: list[str], gap: str) -> None:
    if gap not in gaps:
        gaps.append(gap)


def _coalesce_unsearched(
    entries: list[ArchiveManifestEntry],
    dispositions: list[str],
    extra_ranges: list[UnsearchedRange],
) -> list[UnsearchedRange]:
    ranges: list[UnsearchedRange] = []
    current_reason: UnsearchedReason | None = None
    current_start: date | None = None
    current_end: date | None = None
    current_count = 0
    current_archives: list[str] = []
    current_dated = False

    def flush() -> None:
        nonlocal current_reason, current_start, current_end, current_count
        nonlocal current_archives, current_dated
        if current_reason is None:
            return
        ranges.append(
            UnsearchedRange(
                start=current_start,
                end=current_end,
                reason=current_reason,
                archive_count=current_count,
                archives=current_archives,
            )
        )
        current_reason = None
        current_start = None
        current_end = None
        current_count = 0
        current_archives = []
        current_dated = False

    for entry, disp in zip(entries, dispositions, strict=True):
        if not disp.startswith("unsearched:"):
            flush()
            continue
        reason = disp.removeprefix("unsearched:")
        typed_reason: UnsearchedReason = reason  # type: ignore[assignment]
        is_dated = entry.filing_from is not None and entry.filing_to is not None
        can_merge = (
            current_reason == typed_reason
            and current_dated == is_dated
            and (typed_reason != "untrusted_archive_path")
        )
        if not can_merge:
            flush()
            current_reason = typed_reason
            current_start = entry.filing_from
            current_end = entry.filing_to
            current_count = 1
            current_archives = [entry.name] if entry.trusted and entry.name else []
            current_dated = is_dated
        else:
            if is_dated and entry.filing_from is not None and entry.filing_to is not None:
                current_start = (
                    entry.filing_from
                    if current_start is None
                    else min(current_start, entry.filing_from)
                )
                current_end = (
                    entry.filing_to if current_end is None else max(current_end, entry.filing_to)
                )
            current_count += 1
            if entry.trusted and entry.name:
                current_archives.append(entry.name)

    flush()
    ranges.extend(extra_ranges)
    return ranges


def _manifest_bounds(entries: list[ArchiveManifestEntry]) -> tuple[date | None, date | None]:
    starts = [e.filing_from for e in entries if e.filing_from is not None]
    ends = [e.filing_to for e in entries if e.filing_to is not None]
    return (min(starts) if starts else None, max(ends) if ends else None)


def collect_submissions(
    symbol: str,
    cik: int,
    root_payload: Any,
    fetch_archive: Callable[[str], Any],
    *,
    forms: Collection[str] | None = None,
    since: date | None = None,
    until: date | None = None,
    accession: str | None = None,
    min_matches: int | None = None,
    include_archives: bool | None = None,
    max_archive_requests: int = DEFAULT_MAX_ARCHIVE_REQUESTS,
    fetched_at: datetime | None = None,
    source: str = "edgar",
) -> SecSubmissionsResult:
    """Collect recent and (when needed) bounded archived SEC submissions."""
    query = validate_submissions_query(
        forms=forms,
        since=since,
        until=until,
        accession=accession,
        min_matches=min_matches,
        include_archives=include_archives,
        max_archive_requests=max_archive_requests,
    )
    if not isinstance(root_payload, Mapping):
        raise ProviderError(
            code="PROVIDER_ERROR",
            message=f"SEC EDGAR submissions payload malformed for CIK{cik:010d}",
            provider=source,
            retry_safe=False,
        )

    cik_verified = verify_payload_cik(root_payload, cik, source=source, label="submissions")
    cik_str = f"{cik:010d}"
    stamp = fetched_at or utc_now()

    filings_block = root_payload.get("filings")
    if not isinstance(filings_block, Mapping):
        raise ProviderError(
            code="PROVIDER_ERROR",
            message=f"SEC EDGAR submissions payload missing filings for CIK{cik_str}",
            provider=source,
            retry_safe=False,
        )

    recent_parsed = parse_submission_table(
        filings_block.get("recent"),
        symbol=symbol,
        cik=cik,
        fetched_at=stamp,
        source=source,
    )
    if recent_parsed.malformed:
        raise ProviderError(
            code="PROVIDER_ERROR",
            message=f"SEC EDGAR recent submissions malformed for CIK{cik_str}",
            provider=source,
            retry_safe=False,
        )

    manifest_present, manifest = parse_manifest(filings_block, cik)
    manifest_earliest, manifest_latest = _manifest_bounds(manifest)

    gaps: list[str] = []
    if recent_parsed.incomplete:
        _record_gap(gaps, "recent_incomplete")

    matched_by_key: dict[tuple[Any, ...], SecFiling] = {}
    duplicate_accessions = 0
    skipped_rows = recent_parsed.skipped_rows
    accession_found = False
    accession_found_complete = False

    def absorb(rows: list[SecFiling], *, table_incomplete: bool) -> None:
        nonlocal duplicate_accessions, accession_found, accession_found_complete
        for row in rows:
            if query.accession is not None and row.accession == query.accession:
                accession_found = True
                if not table_incomplete:
                    accession_found_complete = True
            if not _matches_query(row, query):
                continue
            key = _dedupe_key(row)
            existing = matched_by_key.get(key)
            if existing is None:
                matched_by_key[key] = row
            else:
                duplicate_accessions += 1
                matched_by_key[key] = _merge_filing(existing, row)

    absorb(recent_parsed.filings, table_incomplete=recent_parsed.incomplete)

    def current_threshold() -> date | None:
        if query.min_matches is None or len(matched_by_key) < query.min_matches:
            return None
        ordered = sorted(matched_by_key.values(), key=_sort_key, reverse=True)
        return ordered[query.min_matches - 1].filing_date

    if query.accession is not None:
        accn_lo, accn_hi = accession_year_window(query.accession)
        search_lo, search_hi = _intersect_windows(query.since, query.until, accn_lo, accn_hi)
    else:
        search_lo, search_hi = query.since, query.until

    def need_archives_check() -> bool:
        if query.accession is not None:
            return not accession_found
        if query.include_archives is True:
            return True
        if query.since is not None or query.until is not None:
            if not manifest_present:
                ref = recent_parsed.min_date
                return (
                    ref is None
                    or (query.since is not None and query.since <= ref)
                    or (query.until is not None and query.until <= ref)
                )
            return any(_entry_overlaps(e, query.since, query.until) for e in manifest)
        if query.min_matches is not None:
            if len(matched_by_key) < query.min_matches:
                return True
            threshold = current_threshold()
            if threshold is None:
                return True
            return any(e.filing_to is None or e.filing_to >= threshold for e in manifest)
        return False

    need_archives = need_archives_check()
    dispositions = ["pruned"] * len(manifest)
    extra_ranges: list[UnsearchedRange] = []
    searched_spans: list[tuple[date, date]] = []
    archives_candidate = 0
    archives_fetched = 0
    archives_failed = 0
    request_capped = False
    outside_year_indices: list[int] = []
    pruned_before_fetch = False
    first_fetched_index: int | None = None

    if not need_archives:
        if query.accession is not None and accession_found:
            pass  # All manifest entries remain pruned because the accession is in recent.
        elif query.since is not None or query.until is not None:
            pass  # No archive overlaps the requested date window.
        elif query.min_matches is not None:
            for idx in range(len(manifest)):
                dispositions[idx] = "unsearched:target_satisfied"
        else:
            for idx in range(len(manifest)):
                dispositions[idx] = "unsearched:archives_not_queried"
    elif query.include_archives is False:
        _record_gap(gaps, "archives_disabled")
        if not manifest_present:
            extra_ranges.append(
                UnsearchedRange(
                    start=query.since,
                    end=(
                        min(query.until, recent_parsed.min_date)
                        if query.until is not None and recent_parsed.min_date is not None
                        else (query.until or recent_parsed.min_date)
                    ),
                    reason="archives_not_queried",
                    archive_count=0,
                )
            )
        else:
            for idx, entry in enumerate(manifest):
                if _entry_overlaps(entry, search_lo, search_hi):
                    archives_candidate += 1
                    dispositions[idx] = "unsearched:archives_not_queried"
    elif not cik_verified:
        _record_gap(gaps, "unverified_cik")
        if not manifest_present:
            extra_ranges.append(
                UnsearchedRange(
                    start=query.since,
                    end=(
                        min(query.until, recent_parsed.min_date)
                        if query.until is not None and recent_parsed.min_date is not None
                        else (query.until or recent_parsed.min_date)
                    ),
                    reason="unverified_cik",
                    archive_count=0,
                )
            )
        else:
            for idx, entry in enumerate(manifest):
                if _entry_overlaps(entry, search_lo, search_hi):
                    archives_candidate += 1
                    dispositions[idx] = "unsearched:unverified_cik"
    elif not manifest_present:
        _record_gap(gaps, "manifest_missing")
        end_bound = (
            min(query.until, recent_parsed.min_date)
            if query.until is not None and recent_parsed.min_date is not None
            else (query.until or recent_parsed.min_date)
        )
        extra_ranges.append(
            UnsearchedRange(
                start=query.since,
                end=end_bound,
                reason="manifest_missing",
                archive_count=0,
            )
        )
    else:
        for idx, entry in enumerate(manifest):
            in_outer = _entry_overlaps(entry, query.since, query.until)
            in_window = _entry_overlaps(entry, search_lo, search_hi)
            if not in_window:
                if query.accession is not None and in_outer:
                    outside_year_indices.append(idx)
                elif first_fetched_index is None:
                    pruned_before_fetch = True
                continue

            if not entry.trusted or entry.url is None:
                _record_gap(gaps, "untrusted_archive_path")
                dispositions[idx] = "unsearched:untrusted_archive_path"
                archives_candidate += 1
                continue

            if query.accession is not None and accession_found:
                continue

            if query.accession is None and query.min_matches is not None:
                threshold = current_threshold()
                if (
                    threshold is not None
                    and entry.filing_to is not None
                    and entry.filing_to < threshold
                ):
                    dispositions[idx] = "unsearched:target_satisfied"
                    for rest in range(idx + 1, len(manifest)):
                        if _entry_overlaps(manifest[rest], search_lo, search_hi):
                            dispositions[rest] = "unsearched:target_satisfied"
                    break

            archives_candidate += 1
            if archives_fetched >= query.max_archive_requests:
                request_capped = True
                _record_gap(gaps, "archive_request_cap")
                dispositions[idx] = "unsearched:request_cap"
                for rest in range(idx + 1, len(manifest)):
                    other = manifest[rest]
                    if _entry_overlaps(other, search_lo, search_hi):
                        if not other.trusted or other.url is None:
                            _record_gap(gaps, "untrusted_archive_path")
                            dispositions[rest] = "unsearched:untrusted_archive_path"
                        else:
                            dispositions[rest] = "unsearched:request_cap"
                        archives_candidate += 1
                break

            try:
                payload = fetch_archive(entry.url)
            except RateLimitError:
                raise
            except ProviderError as exc:
                archives_failed += 1
                if exc.http_status == 404:
                    _record_gap(gaps, "archive_missing")
                    dispositions[idx] = "unsearched:archive_missing"
                else:
                    _record_gap(gaps, "archive_fetch_failed")
                    dispositions[idx] = "unsearched:archive_fetch_failed"
                continue
            except ValueError:
                archives_failed += 1
                _record_gap(gaps, "archive_malformed")
                dispositions[idx] = "unsearched:archive_malformed"
                continue

            archives_fetched += 1
            if first_fetched_index is None:
                first_fetched_index = idx

            if not isinstance(payload, Mapping):
                archives_failed += 1
                _record_gap(gaps, "archive_malformed")
                dispositions[idx] = "unsearched:archive_malformed"
                continue

            try:
                verify_payload_cik(payload, cik, source=source, label="archive")
            except ProviderError:
                archives_failed += 1
                _record_gap(gaps, "archive_malformed")
                dispositions[idx] = "unsearched:archive_malformed"
                continue

            parsed = parse_submission_table(
                payload,
                symbol=symbol,
                cik=cik,
                fetched_at=stamp,
                source=source,
                expected_count=entry.filing_count,
            )
            if parsed.malformed:
                archives_failed += 1
                _record_gap(gaps, "archive_malformed")
                dispositions[idx] = "unsearched:archive_malformed"
                continue

            skipped_rows += parsed.skipped_rows
            absorb(parsed.filings, table_incomplete=parsed.incomplete)

            span_starts = [d for d in (entry.filing_from, parsed.min_date) if d is not None]
            span_ends = [d for d in (entry.filing_to, parsed.max_date) if d is not None]
            if span_starts and span_ends:
                searched_spans.append((min(span_starts), max(span_ends)))

            if parsed.incomplete:
                _record_gap(gaps, "archive_incomplete")
                dispositions[idx] = "unsearched:archive_incomplete"
            else:
                dispositions[idx] = "searched"

        if query.accession is not None and not accession_found and outside_year_indices:
            for idx in outside_year_indices:
                dispositions[idx] = "unsearched:outside_accession_year"

    recent_span = (
        (recent_parsed.min_date, recent_parsed.max_date)
        if recent_parsed.min_date is not None and recent_parsed.max_date is not None
        else None
    )
    if recent_span is not None:
        if archives_fetched == 0:
            if (query.since is None and query.until is None) or _span_overlaps(
                recent_span[0], recent_span[1], query.since, query.until
            ):
                searched_spans.append(recent_span)
        elif not pruned_before_fetch or _span_overlaps(
            recent_span[0], recent_span[1], query.since, query.until
        ):
            searched_spans.append(recent_span)

    searched_from = min((s[0] for s in searched_spans), default=None)
    searched_to = max((s[1] for s in searched_spans), default=None)
    unsearched_ranges = _coalesce_unsearched(manifest, dispositions, extra_ranges)

    if query.accession is not None and accession_found_complete:
        request_satisfied = True
    else:
        request_satisfied = not any(gap in _BLOCKING_GAPS for gap in gaps)

    history_complete = cik_verified and manifest_present and not gaps and not unsearched_ranges
    filings_sorted = sorted(matched_by_key.values(), key=_sort_key, reverse=True)

    coverage = SecSubmissionsCoverage(
        cik=cik_str,
        cik_verified=cik_verified,
        scope="recent_and_archives" if archives_fetched > 0 else "recent_only",
        recent_from=recent_parsed.min_date,
        recent_to=recent_parsed.max_date,
        searched_from=searched_from,
        searched_to=searched_to,
        manifest_earliest=manifest_earliest,
        manifest_latest=manifest_latest,
        archives_total=len(manifest),
        archives_candidate=archives_candidate,
        archives_fetched=archives_fetched,
        archives_failed=archives_failed,
        max_archive_requests=query.max_archive_requests,
        request_capped=request_capped,
        duplicate_accessions=duplicate_accessions,
        skipped_rows=skipped_rows,
        request_satisfied=request_satisfied,
        history_complete=history_complete,
        gaps=gaps,
        unsearched_ranges=unsearched_ranges,
    )
    return SecSubmissionsResult(
        symbol=symbol,
        cik=cik_str,
        filings=filings_sorted,
        coverage=coverage,
    )
