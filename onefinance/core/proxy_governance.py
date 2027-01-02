"""Proxy and governance data from the latest DEF 14A (R054).

Leadership, director tenure, board independence, compensation
incentives, insider stakes and related-party disclosures are extracted
from the issuer's own definitive proxy statement on EDGAR, located
through the bounded submissions search (R132) and cited by accession,
filing date and span. Span offsets refer to the whitespace-normalized
filing text. A field the proxy does not state in a form this parser can
verify stays null with a reason; nothing is inferred from a job title
alone and a displayed ``*`` percent is never turned into a number.
Caller supplements are preserved verbatim beside the filed evidence
and are never merged into it.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import Field, ValidationError

from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import FinanceError, InvalidArgumentError
from onefinance.core.exhibits import document
from onefinance.core.filing_grid import Grid, grids
from onefinance.core.models import FinanceModel, SecFiling, SecSubmissionsCoverage

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

Label = Annotated[str, Field(min_length=1)]
type Status = Literal["ok", "partial", "unavailable"]


class Supplement(FinanceModel):
    """One caller-supplied governance fact, kept apart from filed data."""

    kind: Label
    label: Label
    value: str | float | bool | None = None
    as_of: date | None = None
    source: Label
    definition: Label


class ProxyInputs(FinanceModel):
    supplements: list[Supplement] = Field(default_factory=list)
    include_provider: bool = True


class Evidence(FinanceModel):
    kind: str
    excerpt: str
    start: int | None  # Offsets into the whitespace-normalized filing text.
    end: int | None
    accession: str | None
    filing_date: date | None
    url: str | None
    table: int | None = None
    row: int | None = None


class FilingRef(FinanceModel):
    form_type: str
    accession: str | None
    cik: str | None
    filing_date: date
    accepted_at: datetime | None
    period_end: date | None
    url: str | None
    fetched_at: datetime | None


class Director(FinanceModel):
    name: str
    role: str | None
    occupation: str | None
    age: int | None
    director_since_year: int | None
    tenure_years_at_filing: int | None  # Filing year minus since year.
    independent: bool | None
    independent_displayed: str | None
    evidence: Evidence | None


class NamedExecutive(FinanceModel):
    name: str
    principal_position: str | None
    year: int | None
    total_compensation: float | None
    total_displayed: str | None
    evidence: Evidence | None


class Leadership(FinanceModel):
    ceo_name: str | None
    chair_name: str | None
    lead_independent_director: str | None
    chair_ceo_separated: bool | None
    separated_basis: str | None
    named_executives: list[NamedExecutive]
    evidence: list[Evidence]
    missing: list[str]


class BoardIndependence(FinanceModel):
    independent_count: int | None
    total: int | None
    fraction: float | None
    basis: Literal["explicit_statement", "nominee_table", "explicit_plus_nominees"] | None
    displayed: str | None
    evidence: Evidence | None
    reason: str | None


class Policy(FinanceModel):
    kind: Literal["clawback", "hedging", "pledging", "stock_ownership"]
    present: bool | None
    evidence: Evidence | None
    reason: str | None


class IncentiveMention(FinanceModel):
    kind: Literal[
        "performance_units", "restricted_units", "options", "annual_cash_incentive", "stock_awards"
    ]
    mentions: int
    evidence: Evidence | None


class PayVersusPerformance(FinanceModel):
    present: bool | None
    latest_year: int | None
    rows: list[dict[str, str]]
    evidence: Evidence | None
    reason: str | None


class CompensationIncentives(FinanceModel):
    pay_versus_performance: PayVersusPerformance
    incentive_mentions: list[IncentiveMention]
    mix_statements: list[Evidence]
    policies: list[Policy]


class Stake(FinanceModel):
    name: str
    holder_kind: Literal["insider", "five_percent", "group"]
    shares: float | None
    shares_displayed: str | None
    percent: float | None
    percent_displayed: str | None
    percent_reason: str | None
    evidence: Evidence | None


class RelatedParty(FinanceModel):
    section_found: bool
    has_disclosed_transactions: bool | None
    explicit_none: bool
    heading: str | None
    evidence: Evidence | None
    reason: str | None


class ProxyGovernance(FinanceModel):
    symbol: str
    status: Status
    filing: FilingRef | None
    leadership: Leadership
    directors: list[Director]
    board_independence: BoardIndependence
    compensation: CompensationIncentives
    insider_stakes: list[Stake]
    five_percent_holders: list[Stake]
    related_party: RelatedParty
    supplements: list[Supplement]
    coverage: list[str]
    limitations: list[str]
    missing: list[str]
    errors: dict[str, str]
    submissions_coverage: SecSubmissionsCoverage | None
    fetched_at: datetime | None

    def metadata(self) -> dict[str, Any]:
        return dict(
            sources=["edgar"] if self.filing else [],
            rows=len(self.directors) + len(self.insider_stakes),
            data_quality="complete" if self.status == "ok" and not self.errors else "partial",
        )


# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------

_ROLE_SUFFIX = re.compile(
    r"(Lead Independent Director|Board Chair|Chair of the Board|Chairman and "
    r"(?:Chief Executive Officer|CEO)|Chairman|Chair|Chief Executive Officer|"
    r"Director since (?:19|20)\d\d|Independent Director)$"
)
_POSITION_START = re.compile(
    r"(Chairman|Chief|Senior|Executive|Former|President|Co-CEO|CEO|CFO|COO|"
    r"Vice Chair|General Counsel|Group CEO)"
)


def _flat(text: str) -> str:
    return " ".join(text.split())


def _evidence(
    kind: str,
    flat: str,
    filing: SecFiling,
    start: int,
    end: int,
    *,
    context: int = 220,
    table: int | None = None,
    row: int | None = None,
    label: str | None = None,
) -> Evidence:
    lo, hi = max(0, start - context), min(len(flat), end + context)
    excerpt = flat[lo:hi].strip()[:900]
    if start == 0 and end == 0 and label:
        excerpt = f"table {table} row {row}: {label}"
    return Evidence(
        kind=kind,
        excerpt=excerpt,
        start=start,
        end=end,
        accession=filing.accession,
        filing_date=filing.filing_date,
        url=filing.url,
        table=table,
        row=row,
    )


def _search_evidence(
    kind: str, flat: str, filing: SecFiling, pattern: str, *, flags: int = re.I
) -> tuple[re.Match[str], Evidence] | None:
    match = re.search(pattern, flat, flags)
    if not match:
        return None
    return match, _evidence(kind, flat, filing, match.start(), match.end())


def _clean_name(raw: str) -> tuple[str, str | None]:
    """Split a nominee cell into name and trailing role, if glued together."""
    text = " ".join(raw.split()).strip(" ,;")
    role: str | None = None
    for _ in range(3):
        match = _ROLE_SUFFIX.search(text)
        if not match or match.start() == 0:
            break
        role = match.group(1) if role is None else f"{match.group(1)}; {role}"
        text = text[: match.start()].strip(" ,;")
    # Occupation glued after the name in summary tables is handled by the
    # caller; here only drop a trailing footnote digit glued to a surname.
    text = re.sub(r"(?<=[a-z])\d{1,2}$", "", text)
    return text, role


def _number(text: str) -> float | None:
    cleaned = text.replace(",", "").replace("$", "").strip()
    cleaned = re.sub(r"[¹²³⁴⁵⁶⁷⁸⁹⁰*]+$", "", cleaned)
    cleaned = re.sub(r"\(\d+\)$", "", cleaned).strip()
    if cleaned in {"", "—", "–", "-", "*"}:
        return None
    if not re.fullmatch(r"[+-]?\d+(?:\.\d+)?", cleaned):
        return None
    return float(cleaned)


def _percent(text: str) -> tuple[float | None, str | None, str | None]:
    displayed = text.strip() or None
    if displayed is None:
        return None, None, "no percent column value in the table row"
    if displayed == "*":
        return None, "*", "proxy displays '*'; no numeric percent is stated in the row"
    value = _number(displayed.rstrip("%"))
    if value is None or value > 100:
        return None, displayed, "percent cell is not a plain percent"
    return value, displayed, None


# ---------------------------------------------------------------------------
# Table extraction
# ---------------------------------------------------------------------------


def _header_index(cells: list[str], *needles: str) -> int | None:
    for index, cell in enumerate(cells):
        lowered = cell.casefold()
        if any(needle in lowered for needle in needles):
            return index
    return None


def _directors_from_grids(all_grids: list[Grid], flat: str, filing: SecFiling) -> list[Director]:
    best: list[Director] = []
    for grid in all_grids:
        for header_row, row in enumerate(grid.rows[:4]):
            headers = [c.text for c in row]
            joined = " ".join(headers).casefold()
            if "director since" not in joined and "director of" not in joined:
                continue
            if "age" not in joined:
                continue
            age_i = _header_index(headers, "age")
            since_i = _header_index(headers, "director since", "since")
            indep_i = _header_index(headers, "independent")
            occ_i = _header_index(headers, "occupation")
            directors: list[Director] = []
            for row_index, cells in enumerate(grid.rows[header_row + 1 :], header_row + 1):
                texts = [c.text.strip() for c in cells if c.text.strip()]
                if len(texts) < 2 or texts[0].casefold().startswith(("●", "name")):
                    continue
                if re.search(r"chair ●|● member", texts[0], re.I):
                    continue
                name, role = _clean_name(texts[0])
                glued = re.search(
                    r"\s+(Chairman|Lead Independent Director|Co-founder|Former|"
                    r"Retired|Founder|Group CEO|Executive|Chief|Senior|"
                    r"Vice President|President and)\b",
                    name,
                )
                glued_occupation: str | None = None
                if glued and 2 <= len(name[: glued.start()].split()) <= 4:
                    glued_occupation = name[glued.start() + 1 :]
                    name, glued_role = _clean_name(name[: glued.start()])
                    role = role or glued_role
                    if "lead independent" in glued_occupation.casefold():
                        role = role or "Lead Independent Director"
                    if glued_occupation.casefold().startswith("chairman"):
                        role = role or "Chairman"
                if len(name.split()) < 2 or len(name) > 60:
                    continue
                age: int | None = None
                since: int | None = None
                independent: bool | None = None
                displayed: str | None = None
                occupation: str | None = None
                since_match = re.search(r"director since ((?:19|20)\d\d)", texts[0], re.I)
                if since_match:
                    since = int(since_match.group(1))
                aligned = len(texts) == len(headers)
                if aligned:
                    if age_i is not None and (value := _number(texts[age_i])) is not None:
                        age = int(value) if 25 <= value <= 105 else None
                    if since_i is not None and since is None:
                        year = re.search(r"(?:19|20)\d\d", texts[since_i])
                        since = int(year.group(0)) if year else None
                        if "new" in texts[since_i].casefold():
                            since = None
                    if indep_i is not None:
                        displayed = texts[indep_i]
                        lowered = displayed.casefold()
                        independent = (
                            True
                            if lowered in {"yes", "✓", "x"}
                            else False
                            if lowered == "no"
                            else None
                        )
                    if occ_i is not None:
                        occupation = texts[occ_i]
                    elif len(texts) > 1 and _number(texts[1]) is None:
                        occupation = texts[1]
                else:
                    # Collapsed rows (check-mark columns dropped): classify
                    # each remaining cell by shape instead of position.
                    for text in texts[1:]:
                        value = _number(text)
                        if value is not None and 25 <= value <= 105 and age is None:
                            age = int(value)
                        elif value is not None and 1950 <= value <= 2100 and since is None:
                            since = int(value)
                        elif text.casefold() in {"yes", "no"} and independent is None:
                            displayed = text
                            independent = text.casefold() == "yes"
                        elif occupation is None and len(text) > 3:
                            occupation = text
                occupation = occupation or glued_occupation
                if occupation:
                    # Summary tables glue occupation onto the name cell.
                    occ_name, occ_role = _clean_name(occupation)
                    del occ_name
                    role = role or occ_role
                evidence = _evidence(
                    "director",
                    flat,
                    filing,
                    *_span_of(flat, name),
                    table=grid.number,
                    row=row_index,
                    label=" | ".join(texts),
                )
                directors.append(
                    Director(
                        name=name,
                        role=role,
                        occupation=occupation,
                        age=age,
                        director_since_year=since,
                        tenure_years_at_filing=(
                            filing.filing_date.year - since if since is not None else None
                        ),
                        independent=independent,
                        independent_displayed=displayed,
                        evidence=evidence,
                    )
                )
            if len(directors) > len(best):
                best = directors
    if len(best) >= 3:
        return best
    return _directors_from_text(flat, filing) or best


def _span_of(flat: str, needle: str) -> tuple[int, int]:
    index = flat.casefold().find(needle.casefold())
    return (index, index + len(needle)) if index >= 0 else (0, 0)


def _directors_from_text(flat: str, filing: SecFiling) -> list[Director]:
    """Bio-line fallback: 'Age: 63 | Director Since: 2014 ... Independent'."""
    directors: list[Director] = []
    pattern = re.compile(
        r"([A-Z][A-Za-z.'-]+(?: [A-Z][A-Za-z.'-]+){1,3})\s+Age:\s*(\d{2})\s*\|\s*"
        r"Director [Ss]ince:\s*((?:19|20)\d\d|New Nominee)"
    )
    for match in pattern.finditer(flat):
        name, _ = _clean_name(match.group(1))
        if any(d.name == name for d in directors):
            continue
        since = int(match.group(3)) if match.group(3)[0].isdigit() else None
        tail = flat[match.end() : match.end() + 160]
        independent = True if re.search(r"\bIndependent\b", tail) else None
        directors.append(
            Director(
                name=name,
                role=None,
                occupation=None,
                age=int(match.group(2)),
                director_since_year=since,
                tenure_years_at_filing=(
                    filing.filing_date.year - since if since is not None else None
                ),
                independent=independent,
                independent_displayed="Independent" if independent else None,
                evidence=_evidence("director", flat, filing, match.start(), match.end()),
            )
        )
    return directors


def _named_executives(all_grids: list[Grid], flat: str, filing: SecFiling) -> list[NamedExecutive]:
    best: list[NamedExecutive] = []
    best_score = -1
    for grid in all_grids:
        for header_row, row in enumerate(grid.rows[:5]):
            headers = [c.text for c in row]
            joined = " ".join(headers).casefold()
            if "principal position" not in joined or "total" not in joined:
                continue
            if "name" not in joined and "named executive" not in joined:
                continue
            if "year" not in joined:
                continue
            # Summary-compensation columns outrank award-mix tables that
            # also carry a name/position/year/total shape.
            score = sum(
                2
                for needle in (
                    "salary",
                    "stock awards",
                    "stockawards",
                    "non-equity",
                    "all other compensation",
                    "pension",
                )
                if needle in joined
            ) + (1 if "summary" in grid.title.casefold() else 0)
            executives: list[NamedExecutive] = []
            seen: set[str] = set()
            for row_index, cells in enumerate(grid.rows[header_row + 1 :], header_row + 1):
                texts = [c.text.strip() for c in cells if c.text.strip()]
                if len(texts) < 3 or re.fullmatch(r"(?:19|20)\d\d", texts[0]):
                    continue
                raw = texts[0]
                position_match = _POSITION_START.search(raw)
                if position_match and position_match.start() > 3:
                    name_raw, position = (
                        raw[: position_match.start()],
                        raw[position_match.start() :],
                    )
                else:
                    name_raw, position = raw, None
                name, role = _clean_name(name_raw)
                if len(name.split()) < 2 or len(name) > 50 or name in seen:
                    continue
                year = next((int(t) for t in texts[1:3] if re.fullmatch(r"(?:19|20)\d\d", t)), None)
                numeric = [(t, _number(t)) for t in texts[1:]]
                totals = [(t, v) for t, v in numeric if v is not None and v >= 1000]
                total_text, total = totals[-1] if totals else (None, None)
                seen.add(name)
                executives.append(
                    NamedExecutive(
                        name=name,
                        principal_position=(position or role),
                        year=year,
                        total_compensation=total,
                        total_displayed=total_text,
                        evidence=_evidence(
                            "named_executive",
                            flat,
                            filing,
                            *_span_of(flat, name),
                            table=grid.number,
                            row=row_index,
                            label=" | ".join(texts),
                        ),
                    )
                )
            if len(executives) >= 2 and score > best_score:
                best, best_score = executives, score
    return best


def _stakes(all_grids: list[Grid], flat: str, filing: SecFiling) -> tuple[list[Stake], list[Stake]]:
    insiders: list[Stake] = []
    holders: list[Stake] = []
    seen: set[tuple[str, float | None]] = set()
    for grid in all_grids:
        for header_row, row in enumerate(grid.rows[:5]):
            headers = [c.text for c in row]
            joined = " ".join(headers).casefold()
            title = grid.title.casefold()
            is_ownership = (
                "beneficial" in joined
                or "beneficial" in title
                or ("percent" in joined and "owner" in joined)
                or ("common stock" in joined and "total" in joined and "name" in joined)
            )
            if not is_ownership or "name" not in joined:
                continue
            if "summary compensation" in joined or "director since" in joined:
                continue
            percent_i = _header_index(headers, "percent")
            shares_i = _header_index(
                headers,
                "total beneficial",
                "beneficially owned",
                "amount and nature",
                "common stock owned",
                "commonstock",
                "shares",
            )
            header_columns = [(c.column, c.colspan) for c in row]
            five_context = "more than 5%" in title or "5% of" in title
            for row_index, cells in enumerate(grid.rows[header_row + 1 :], header_row + 1):
                texts = [c.text.strip() for c in cells]
                nonempty = [t for t in texts if t]
                if len(nonempty) < 2:
                    continue
                name_raw = nonempty[0]
                if name_raw.casefold().startswith(("name", "(", "●")) or len(name_raw) > 90:
                    continue
                # Address glued to institution names in 5% tables.
                name = re.split(r"\s+\d{2,5}\s+[A-Z]", name_raw)[0].strip()
                name, _ = _clean_name(name)
                if len(name.split()) < 1 or not re.search(r"[A-Za-z]", name):
                    continue

                def _in_span(index: int | None) -> str | None:
                    if index is None or index >= len(header_columns):
                        return None
                    start, span = header_columns[index]
                    for cell in cells:
                        if start <= cell.column < start + span and cell.text.strip():
                            return cell.text.strip()
                    return None

                shares_text = _in_span(shares_i)
                percent_text = _in_span(percent_i)
                if shares_text is None:
                    numeric = [t for t in nonempty[1:] if _number(t) is not None]
                    shares_text = numeric[0] if numeric else None
                    if percent_i is not None and percent_text is None:
                        marked = [n for n in nonempty[1:] if "%" in n]
                        if marked:
                            percent_text = marked[-1]
                shares = _number(shares_text) if shares_text else None
                if shares is None or shares < 0:
                    continue
                # A year-like share count in a compensation table is not a stake.
                if shares < 100 and percent_text is None and not five_context:
                    pass  # Small insider holdings are real; keep them.
                percent, displayed, reason = (
                    _percent(percent_text) if percent_text is not None else (None, None, None)
                )
                if percent_text is None:
                    reason = "table states share counts without a percent column"
                key = (name.casefold(), shares)
                if key in seen:
                    continue
                seen.add(key)
                if "as a group" in name.casefold():
                    kind: Literal["insider", "five_percent", "group"] = "group"
                elif percent is not None and percent >= 5:
                    kind = "five_percent"
                else:
                    kind = "insider"
                stake = Stake(
                    name=name,
                    holder_kind=kind,
                    shares=shares,
                    shares_displayed=shares_text,
                    percent=percent,
                    percent_displayed=displayed,
                    percent_reason=reason,
                    evidence=_evidence(
                        "stake",
                        flat,
                        filing,
                        *_span_of(flat, name),
                        table=grid.number,
                        row=row_index,
                        label=" | ".join(nonempty),
                    ),
                )
                (holders if kind == "five_percent" else insiders).append(stake)
    return insiders[:100], holders[:50]


# ---------------------------------------------------------------------------
# Narrative extraction
# ---------------------------------------------------------------------------


def _leadership(
    flat: str,
    filing: SecFiling,
    directors: list[Director],
    executives: list[NamedExecutive],
) -> Leadership:
    evidence: list[Evidence] = []
    ceo: str | None = None
    chair: str | None = None
    lead: str | None = None
    candidates = [d.name for d in directors] + [e.name for e in executives]
    for executive in executives:
        position = (executive.principal_position or "").casefold()
        if "chief executive officer" in position or re.search(r"\bceo\b", position):
            if "co-ceo" not in position and "ceo," not in position:
                ceo = ceo or executive.name
            if "chairman" in position or "chair" in position:
                chair = chair or executive.name
    for director in directors:
        role = (director.role or "").casefold()
        occupation = (director.occupation or "").casefold()
        if "lead independent" in role or "lead independent" in occupation:
            lead = lead or director.name
        if "board chair" in role or role == "chairman" or "chair of the board" in role:
            chair = chair or director.name
        if occupation.startswith("ceo") or "chief executive officer, " in occupation[:40]:
            ceo = ceo or director.name
    title_patterns = (
        ("ceo", r"{name}\s+(?:Chairman and\s+)?Chief Executive Officer\b"),
        ("ceo", r"{name},\s+(?:our\s+)?Chief Executive Officer\b"),
        ("chair", r"{name}\s+(?:independent\s+)?(?:Board\s+)?Chair(?:man)?(?:\s+of the Board)?\b"),
        ("chair", r"{name}\s+Chairman and (?:Chief Executive Officer|CEO)\b"),
        ("lead", r"{name}\s+Lead Independent Director\b"),
        ("lead", r"{name},\s+(?:our\s+)?Lead Independent Director\b"),
    )
    for name in dict.fromkeys(candidates):
        for kind, template in title_patterns:
            found = _search_evidence(
                f"leadership_{kind}", flat, filing, template.format(name=re.escape(name))
            )
            if not found:
                continue
            if kind == "ceo" and ceo is None:
                ceo = name
            elif kind == "chair" and chair is None:
                chair = name
            elif kind == "lead" and lead is None:
                lead = name
            if len(evidence) < 6:
                evidence.append(found[1])
    separated: bool | None = None
    basis: str | None = None
    explicit = _search_evidence(
        "chair_ceo_separation",
        flat,
        filing,
        r"roles of (?:the )?(?:Chair|Chairman) and (?:the )?CEO are separated|"
        r"(?:Chair|Chairman) and CEO roles are (?:separate|separated)",
    )
    combined = _search_evidence(
        "chair_ceo_combined",
        flat,
        filing,
        r"combined (?:roles of )?(?:Chair|Chairman) and (?:Chief Executive Officer|CEO)|"
        r"roles of (?:the )?(?:Chair|Chairman) and (?:the )?CEO are combined",
    )
    if ceo and chair and ceo.casefold() == chair.casefold():
        separated, basis = False, "same person is titled Chair and CEO in the proxy"
    elif explicit:
        separated, basis = True, "proxy states the Chair and CEO roles are separated"
        evidence.append(explicit[1])
    elif combined:
        separated, basis = False, "proxy states the Chair and CEO roles are combined"
        evidence.append(combined[1])
    elif ceo and chair:
        separated = ceo.casefold() != chair.casefold()
        basis = "CEO and Chair names as titled in the proxy"
    missing = [
        label
        for label, value in (
            ("ceo_name", ceo),
            ("chair_name", chair),
            ("chair_ceo_separated", separated),
            ("named_executives", executives or None),
        )
        if value is None
    ]
    return Leadership(
        ceo_name=ceo,
        chair_name=chair,
        lead_independent_director=lead,
        chair_ceo_separated=separated,
        separated_basis=basis,
        named_executives=executives,
        evidence=evidence,
        missing=missing,
    )


def _independence(flat: str, filing: SecFiling, directors: list[Director]) -> BoardIndependence:
    patterns = (
        r"(\d+) of (?:the )?(\d+) (?:director nominees|board nominees|directors|nominees)"
        r"[^.]{0,80}?independent",
        r"[Oo]f the (\d+) (?:[Bb]oard nominees|director nominees|directors|nominees),"
        r" (\d+) are independent",
        r"(\d+) of our (\d+) directors are independent",
    )
    for index, pattern in enumerate(patterns):
        found = _search_evidence("board_independence", flat, filing, pattern)
        if not found:
            continue
        match, evidence = found
        first, second = int(match.group(1)), int(match.group(2))
        independent, total = (second, first) if index == 1 else (first, second)
        if 0 <= independent <= total and total > 0:
            return BoardIndependence(
                independent_count=independent,
                total=total,
                fraction=independent / total,
                basis="explicit_statement",
                displayed=match.group(0),
                evidence=evidence,
                reason=None,
            )
    known = [d for d in directors if d.independent is not None]
    if directors and len(known) == len(directors):
        independent = sum(1 for d in directors if d.independent)
        return BoardIndependence(
            independent_count=independent,
            total=len(directors),
            fraction=independent / len(directors),
            basis="nominee_table",
            displayed=f"{independent} of {len(directors)} nominees marked independent",
            evidence=known[0].evidence,
            reason=None,
        )
    all_but_one = _search_evidence(
        "board_independence",
        flat,
        filing,
        r"all (?:of our )?(?:board members|directors|nominees).{0,80}?"
        r"(?:other than|except).{0,80}?independent|"
        r"all are independent other than[^.]{0,60}|"
        r"all but one[^.]{0,60}?independent",
    )
    if all_but_one and len(directors) >= 3:
        total = len(directors)
        return BoardIndependence(
            independent_count=total - 1,
            total=total,
            fraction=(total - 1) / total,
            basis="explicit_plus_nominees",
            displayed=all_but_one[0].group(0),
            evidence=all_but_one[1],
            reason=None,
        )
    return BoardIndependence(
        independent_count=None,
        total=len(directors) or None,
        fraction=None,
        basis=None,
        displayed=None,
        evidence=all_but_one[1] if all_but_one else None,
        reason=(
            "proxy does not state an independent count in a verifiable form and "
            "the nominee table does not mark every nominee"
        ),
    )


def _policy(
    kind: Literal["clawback", "hedging", "pledging", "stock_ownership"],
    flat: str,
    filing: SecFiling,
    pattern: str,
) -> Policy:
    found = _search_evidence(f"policy_{kind}", flat, filing, pattern)
    if found:
        return Policy(kind=kind, present=True, evidence=found[1], reason=None)
    return Policy(
        kind=kind,
        present=None,
        evidence=None,
        reason="no verifiable policy statement found in the proxy text",
    )


def _compensation(all_grids: list[Grid], flat: str, filing: SecFiling) -> CompensationIncentives:
    # Pay versus performance: prefer a substantive section over the TOC entry.
    pvp_evidence: Evidence | None = None
    for match in re.finditer(r"pay versus performance", flat, re.I):
        window = flat[match.start() : match.start() + 2500]
        if "compensation actually paid" in window.casefold():
            pvp_evidence = _evidence(
                "pay_versus_performance", flat, filing, match.start(), match.end()
            )
            break
    rows: list[dict[str, str]] = []
    for grid in all_grids:
        for header_row, row in enumerate(grid.rows[:4]):
            headers = [c.text for c in row]
            joined = " ".join(headers).casefold()
            if "compensation actually paid" not in joined or "shareholder return" not in joined:
                continue
            for cells in grid.rows[header_row + 1 : header_row + 8]:
                texts = [c.text.strip() for c in cells if c.text.strip()]
                if texts and re.fullmatch(r"(?:19|20)\d\d", texts[0]):
                    rows.append(
                        {
                            headers[i] if i < len(headers) else f"column_{i}": text
                            for i, text in enumerate(texts)
                        }
                    )
            if rows:
                break
        if rows:
            break
    years = [int(next(iter(r.values()))) for r in rows if next(iter(r.values())).isdigit()]
    pvp = PayVersusPerformance(
        present=True if pvp_evidence else None,
        latest_year=max(years) if years else None,
        rows=rows[:6],
        evidence=pvp_evidence,
        reason=None if pvp_evidence else "no pay-versus-performance section found",
    )
    mention_specs: list[tuple[Any, str]] = [
        (
            "performance_units",
            r"performance (?:stock|share) units?|\bPSUs?\b|performance-based (?:RSUs?|restricted)",
        ),
        ("restricted_units", r"restricted stock units?|\bRSUs?\b"),
        ("options", r"stock options?|option awards?"),
        ("annual_cash_incentive", r"annual cash incentive|non-equity incentive"),
        ("stock_awards", r"stock awards?"),
    ]
    mentions: list[IncentiveMention] = []
    for kind, pattern in mention_specs:
        found = list(re.finditer(pattern, flat, re.I))
        evidence = None
        for match in found:
            window = flat[max(0, match.start() - 200) : match.end() + 300].casefold()
            if "table of contents" not in window:
                evidence = _evidence(f"incentive_{kind}", flat, filing, match.start(), match.end())
                break
        mentions.append(IncentiveMention(kind=kind, mentions=len(found), evidence=evidence))
    mix: list[Evidence] = []
    for match in re.finditer(
        r"\d+(?:\.\d+)?\s*%[^.]{0,120}?(?:PSUs?|RSUs?|performance-based|time-based|"
        r"equity|at-risk|variable)",
        flat,
        re.I,
    ):
        if "table of contents" in flat[max(0, match.start() - 200) : match.start()].casefold():
            continue
        mix.append(_evidence("incentive_mix", flat, filing, match.start(), match.end()))
        if len(mix) >= 8:
            break
    policies = [
        _policy(
            "clawback",
            flat,
            filing,
            r"(?:clawback|recoupment|compensation recovery)[^.]{0,240}?"
            r"(?:policy|recovery|restatement|misconduct|repay)|"
            r"policy for the recovery of[^.]{0,160}?(?:incentive|compensation)",
        ),
        _policy(
            "hedging",
            flat,
            filing,
            r"prohibit[^.]{0,160}?hedging|hedging[^.]{0,120}?prohibit|anti-hedging",
        ),
        _policy(
            "pledging",
            flat,
            filing,
            r"prohibit[^.]{0,160}?pledging|pledging[^.]{0,120}?prohibit|anti-pledging",
        ),
        _policy(
            "stock_ownership",
            flat,
            filing,
            r"stock ownership (?:guidelines?|requirements?|policy)[^.]{0,200}",
        ),
    ]
    return CompensationIncentives(
        pay_versus_performance=pvp,
        incentive_mentions=mentions,
        mix_statements=mix,
        policies=policies,
    )


def _related_party(flat: str, filing: SecFiling) -> RelatedParty:
    headings = (
        "Related Party Policy and Transactions",
        "Certain Relationships and Related Transactions",
        "Transactions with Related Persons",
        "Related Person Transactions",
        "Related Party Transactions",
        "Policies and procedures for approval of related party transactions",
    )
    best: tuple[str, re.Match[str]] | None = None
    for heading in headings:
        for match in re.finditer(re.escape(heading), flat, re.I):
            following = flat[match.end() : match.end() + 120]
            # TOC entries are followed by page numbers / other headings.
            if re.match(r"\s+\d{1,3}\s+[A-Z]", following):
                continue
            if best is None or match.start() > best[1].start():
                # The substantive section follows the TOC; keep the last
                # plausible heading occurrence for the chosen heading set.
                if best is None or heading == best[0]:
                    best = (heading, match)
    if best is None:
        return RelatedParty(
            section_found=False,
            has_disclosed_transactions=None,
            explicit_none=False,
            heading=None,
            evidence=None,
            reason="no related-party section heading found in the proxy text",
        )
    heading, match = best
    section = flat[match.start() : match.start() + 9000]
    none_match = re.search(
        r"none of these transactions constituted a related-party transaction|"
        r"there were no (?:related[- ]party|related person) transactions|"
        r"no related[- ]party transactions (?:were|that)|"
        r"did not (?:engage in|enter into) any related[- ]party transaction",
        section,
        re.I,
    )
    transaction_match = None
    for candidate in re.finditer(
        r"[^.]{0,220}?\$\s?[\d,]+(?:\.\d+)?\s*(?:million|billion)?[^.]{0,220}",
        section,
    ):
        sentence = candidate.group(0)
        if re.search(r"exceeds or is reasonably expected|amount involved.*exceeds", sentence, re.I):
            continue
        if re.search(
            r"\b(?:received|paid|fees of|entered into|purchased|sold|leased|"
            r"compensation in excess|agreed to|will receive)\b",
            sentence,
            re.I,
        ):
            transaction_match = candidate
            break
    if none_match:
        has: bool | None = False
        reason = None
        evidence = _evidence(
            "related_party_none",
            flat,
            filing,
            match.start() + none_match.start(),
            match.start() + none_match.end(),
            context=320,
        )
    elif transaction_match:
        has, reason = True, None
        evidence = _evidence(
            "related_party",
            flat,
            filing,
            match.start() + transaction_match.start(),
            match.start() + transaction_match.end(),
            context=160,
        )
    else:
        has = None
        reason = (
            "section states policy/procedures; no explicit none statement and no "
            "verifiable transaction amount was extracted"
        )
        evidence = _evidence("related_party", flat, filing, match.start(), match.end(), context=420)
    return RelatedParty(
        section_found=True,
        has_disclosed_transactions=has,
        explicit_none=none_match is not None,
        heading=heading,
        evidence=evidence,
        reason=reason,
    )


# ---------------------------------------------------------------------------
# Build
# ---------------------------------------------------------------------------


def parse_proxy(
    symbol: str,
    filing: SecFiling,
    text: str,
    html: str | None,
    *,
    supplements: list[Supplement] | None = None,
    submissions_coverage: SecSubmissionsCoverage | None = None,
    fetched_at: datetime | None = None,
    errors: dict[str, str] | None = None,
) -> ProxyGovernance:
    """Parse one DEF 14A document. Pure: unit tests feed real fragments."""
    flat = _flat(text)
    all_grids = list(grids(html)) if html else []
    directors = _directors_from_grids(all_grids, flat, filing)
    executives = _named_executives(all_grids, flat, filing)
    leadership = _leadership(flat, filing, directors, executives)
    independence = _independence(flat, filing, directors)
    compensation = _compensation(all_grids, flat, filing)
    insiders, holders = _stakes(all_grids, flat, filing)
    related = _related_party(flat, filing)
    missing: list[str] = []
    if not directors:
        missing.append("directors: no nominee table or bio lines parsed")
    if independence.independent_count is None:
        missing.append(f"board_independence: {independence.reason}")
    if not executives:
        missing.append("named_executives: no summary compensation table parsed")
    if not insiders:
        missing.append("insider_stakes: no beneficial ownership table parsed")
    if related.has_disclosed_transactions is None:
        missing.append(f"related_party: {related.reason}")
    missing.extend(f"leadership.{name}" for name in leadership.missing)
    status: Status = "ok" if not missing else "partial"
    return ProxyGovernance(
        symbol=symbol,
        status=status,
        filing=FilingRef(
            form_type=filing.form_type,
            accession=filing.accession,
            cik=filing.cik,
            filing_date=filing.filing_date,
            accepted_at=filing.accepted_at,
            period_end=filing.period_end,
            url=filing.url,
            fetched_at=fetched_at,
        ),
        leadership=leadership,
        directors=directors,
        board_independence=independence,
        compensation=compensation,
        insider_stakes=insiders,
        five_percent_holders=holders,
        related_party=related,
        supplements=supplements or [],
        coverage=[
            f"latest {filing.form_type} filed {filing.filing_date} (accession {filing.accession})",
            "span offsets refer to whitespace-normalized filing text",
            "caller supplements are separate from filed evidence",
        ],
        limitations=[
            "extraction is textual/table based; a null field means not "
            "verifiably stated in a parsed form, not that the fact is false",
            "tenure is filing year minus disclosed director-since year",
            "displayed '*' percents stay non-numeric",
        ],
        missing=missing,
        errors=errors or {},
        submissions_coverage=submissions_coverage,
        fetched_at=fetched_at,
    )


def _empty(
    symbol: str,
    supplements: list[Supplement],
    errors: dict[str, str],
    reason: str,
    submissions_coverage: SecSubmissionsCoverage | None = None,
) -> ProxyGovernance:
    leadership = Leadership(
        ceo_name=None,
        chair_name=None,
        lead_independent_director=None,
        chair_ceo_separated=None,
        separated_basis=None,
        named_executives=[],
        evidence=[],
        missing=["ceo_name", "chair_name", "named_executives"],
    )
    return ProxyGovernance(
        symbol=symbol,
        status="unavailable",
        filing=None,
        leadership=leadership,
        directors=[],
        board_independence=BoardIndependence(
            independent_count=None,
            total=None,
            fraction=None,
            basis=None,
            displayed=None,
            evidence=None,
            reason=reason,
        ),
        compensation=CompensationIncentives(
            pay_versus_performance=PayVersusPerformance(
                present=None, latest_year=None, rows=[], evidence=None, reason=reason
            ),
            incentive_mentions=[],
            mix_statements=[],
            policies=[],
        ),
        insider_stakes=[],
        five_percent_holders=[],
        related_party=RelatedParty(
            section_found=False,
            has_disclosed_transactions=None,
            explicit_none=False,
            heading=None,
            evidence=None,
            reason=reason,
        ),
        supplements=supplements,
        coverage=["no DEF 14A document was parsed"],
        limitations=[reason],
        missing=[reason],
        errors=errors,
        submissions_coverage=submissions_coverage,
        fetched_at=None,
    )


def build_proxy_governance(
    client: OneFinanceClient,
    symbol: str,
    *,
    inputs: dict[str, Any] | None = None,
    accession: str | None = None,
    max_archives: int = 8,
    no_cache: bool = False,
) -> ProxyGovernance:
    symbol = normalize_symbol(symbol)
    if isinstance(max_archives, bool) or not 0 <= max_archives <= 50:
        raise InvalidArgumentError("Use 0 to 50 SEC archive files.")
    if accession is not None and not re.fullmatch(
        r"(?:\d{10}-\d{2}-\d{6}|\d{18})", accession.strip()
    ):
        raise InvalidArgumentError("Use an SEC accession such as 0001308179-26-000008.")
    try:
        parsed = ProxyInputs.model_validate(inputs or {})
    except ValidationError as exc:
        error = exc.errors(include_input=False, include_url=False)[0]
        path = ".".join(map(str, error["loc"])) or "inputs"
        raise InvalidArgumentError(f"Invalid {path}. {error['msg']}") from exc
    if not parsed.include_provider:
        return _empty(
            symbol,
            parsed.supplements,
            {},
            "include_provider is false; no DEF 14A was fetched",
        )
    errors: dict[str, str] = {}
    try:
        found = client.get_sec_filing_history(
            symbol,
            form="DEF 14A,DEF 14A/A",
            accession=accession.strip() if accession else None,
            limit=1 if accession is None else None,
            max_archives=max_archives,
            no_cache=no_cache,
        )
    except FinanceError as exc:
        errors["submissions"] = exc.effective_code
        return _empty(symbol, parsed.supplements, errors, "DEF 14A submissions search failed")
    filings = [f for f in found.filings if f.form_type.upper().startswith("DEF 14A")]
    if accession:
        wanted = accession.strip().replace("-", "")
        filings = [f for f in filings if (f.accession or "").replace("-", "") == wanted]
    if not filings:
        return _empty(
            symbol,
            parsed.supplements,
            errors,
            "no DEF 14A found in the searched submissions window; check submissions_coverage gaps",
            found.coverage,
        )
    filing = max(filings, key=lambda f: (f.filing_date, f.accession or ""))
    if not filing.url:
        return _empty(
            symbol,
            parsed.supplements,
            errors,
            "latest DEF 14A has no primary document URL",
            found.coverage,
        )
    try:
        doc = document(client, filing, filing.url, no_cache)
    except FinanceError as exc:
        errors["filing_text"] = exc.effective_code
        return _empty(
            symbol,
            parsed.supplements,
            errors,
            "DEF 14A document could not be fetched",
            found.coverage,
        )
    return parse_proxy(
        symbol,
        filing,
        doc.text,
        doc.html,
        supplements=parsed.supplements,
        submissions_coverage=found.coverage,
        fetched_at=doc.fetched_at,
        errors=errors,
    )
