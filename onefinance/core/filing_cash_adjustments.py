"""Filing-specific operating cash adjustments verified against inline XBRL statements."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from math import fsum
from typing import TYPE_CHECKING, Literal

from lxml import etree  # type: ignore[import-untyped]

from onefinance.core.errors import FinanceError, InvalidArgumentError
from onefinance.core.exhibits import document
from onefinance.core.filing_grid import Cell, Grid, cell_amount, grids, inline_amount
from onefinance.core.models import (
    CashFlow,
    SecFiling,
    StatementCell,
    StatementCitation,
    StatementFact,
)

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

type UnavailabilityReason = Literal["provider_failure", "missing_document", "parse_failure"]
type _SliceKey = tuple[date, date, str, str, float]
type _Group = Literal["noncash", "working_capital"]
type _Namespace = Literal["extension", "us-gaap"]

_DAY = timedelta(days=1)
_REASON_PRIORITY: dict[UnavailabilityReason, int] = {
    "provider_failure": 3,
    "parse_failure": 2,
    "missing_document": 1,
}
_CFO_TAGS = frozenset(
    {
        "us-gaap:NetCashProvidedByUsedInOperatingActivities",
        "us-gaap:NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
    }
)
_EARNINGS_TAGS = frozenset({"us-gaap:ProfitLoss", "us-gaap:NetIncomeLoss"})
_STANDARD_PREFIXES = frozenset(
    "us-gaap dei srt ifrs-full ecd ffd country currency exch naics sic stpr".split()
)
_SCALE_WORDS = {"thousands": 3, "millions": 6, "billions": 9}
_SCALE_RE = re.compile(r"\bin\s+(thousands|millions|billions)\b", re.I)
_WORKING_HEADING_RE = re.compile(r"\bchanges?\s+in\b.*\bassets?\s+and\s+liabilities\b", re.I)
_OTHER_SECTION_RE = re.compile(r"^(?:cash\s+flows?\s+from\s+)?(?:investing|financing)\b", re.I)
_CASHFLOW_TITLE_RE = re.compile(r"cash\s+flows?", re.I)
_TAG_RE = re.compile(r"([A-Za-z][A-Za-z0-9_-]*):([A-Za-z][A-Za-z0-9_]*)")
_ZERO_FORMATS = frozenset({"", "fixed-zero", "zerodash"})


class _FilingParseError(Exception):
    """Raised only when lxml fails to parse a filing HTML document."""


@dataclass(frozen=True, slots=True)
class FilingCashAdjustment:
    key: str
    group: _Group
    effect: float
    citation: StatementCitation
    replaces: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ResolutionResult:
    adjustments: tuple[FilingCashAdjustment, ...] = ()
    unavailability: UnavailabilityReason | None = None


@dataclass(frozen=True, slots=True)
class _Rule:
    key: str
    group: _Group
    namespace: _Namespace
    tag_pattern: re.Pattern[str]
    label_pattern: re.Pattern[str]
    overlaps: tuple[str, ...] = ()
    blocked_by: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _ExtractedLine:
    key: str
    group: _Group
    effect: float
    sign_factor: int
    citation: StatementCitation
    overlaps: tuple[str, ...]
    blocked_by: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _OperatingSlice:
    cik: str
    net_income: float
    cfo: float
    statement_tags: frozenset[str]
    adjustments: dict[str, _ExtractedLine]


@dataclass(frozen=True, slots=True)
class _AccessionEvidence:
    slices: Mapping[_SliceKey, _OperatingSlice | None] = field(default_factory=dict)
    unavailability: UnavailabilityReason | None = None


_RULES: tuple[_Rule, ...] = (
    _Rule(
        "depreciation_amortization_and_other",
        "noncash",
        "extension",
        re.compile(r"Depreciation(?:Depletion)?(?:And)?AmortizationAndOther"),
        re.compile(r"depreciation,?\s+(?:depletion,?\s+)?amortization,?\s+and\s+other", re.I),
        (
            "depreciation_and_amortization",
            "depreciation_amortization_accretion",
            "other_noncash_income",
        ),
    ),
    _Rule(
        "investment_and_derivative_gain_loss",
        "noncash",
        "extension",
        re.compile(
            r"(?:Net|Recognized|Realized)?"
            r"(?:GainLoss|LossGain|GainsLosses|LossesGains)"
            r"OnInvestmentsAndDerivatives?(?:Instruments)?"
        ),
        re.compile(
            r"(?:net\s+)?(?:recognized\s+)?"
            r"(?:losses?\s*\(gains?\)|\(losses?\)\s*gains?|gains?\s*\(losses?\)|"
            r"\(gains?\)\s*losses?|losses?\s+and\s+gains?|gains?\s+and\s+losses?|"
            r"gains?|losses?)\s+on\s+investments\s+and\s+derivatives?",
            re.I,
        ),
        ("investment_gain_loss",),
    ),
    _Rule(
        "unrealized_equity_investment_gain_loss",
        "noncash",
        "extension",
        re.compile(
            r"Unrealized(?:GainLoss|LossGain|GainsLosses|LossesGains)"
            r"On(?:MarketableAndNonmarketable)?Equity(?:Investments|Securities)"
        ),
        re.compile(
            r"unrealized\s+(?:loss(?:es)?\s*(?:and\s+)?\(gains?\)|\(loss(?:es)?\)\s*(?:and\s+)?gains?|"
            r"gains?\s*(?:and\s+)?\(loss(?:es)?\)|\(gains?\)\s*(?:and\s+)?loss(?:es)?|"
            r"loss(?:es)?\s+and\s+gains?|gains?\s+and\s+loss(?:es)?|gains?|loss(?:es)?)"
            r"\s+on\s+equity\s+(?:investments|securities)",
            re.I,
        ),
        blocked_by=("investment_gain_loss",),
    ),
    _Rule(
        "depreciation_of_ppe",
        "noncash",
        "us-gaap",
        re.compile(r"Depreciation"),
        re.compile(r"depreciation(?:\s+of\s+property(?:,?\s+plant)?\s+and\s+equipment)?", re.I),
        blocked_by=("depreciation_and_amortization", "depreciation_amortization_accretion"),
    ),
    _Rule(
        "debt_and_equity_securities_gain_loss",
        "noncash",
        "us-gaap",
        re.compile(r"DebtAndEquitySecuritiesGainLoss"),
        re.compile(
            r"(?:net\s+)?(?:loss(?:es)?\s*\(gains?\)|\(loss(?:es)?\)\s*gains?|"
            r"gains?\s*\(loss(?:es)?\)|\(gains?\)\s*loss(?:es)?|"
            r"loss(?:es)?\s+and\s+gains?|gains?\s+and\s+loss(?:es)?|gains?|loss(?:es)?)"
            r"\s+on\s+(?:debt\s+and\s+equity|equity\s+and\s+debt)"
            r"\s+securities(?:,\s*net)?",
            re.I,
        ),
        blocked_by=("investment_gain_loss",),
    ),
    _Rule(
        "long_lived_asset_impairment",
        "noncash",
        "us-gaap",
        re.compile(r"ImpairmentOfLongLivedAssetsHeldForUse"),
        re.compile(
            r"impairment(?:\s+charges?)?\s+"
            r"(?:of\s+long[- ]lived\s+assets|for\s+facilities\s+consolidation)",
            re.I,
        ),
    ),
    _Rule(
        "increase_in_prepaid_and_other_assets",
        "working_capital",
        "us-gaap",
        re.compile(r"IncreaseDecreaseInPrepaidDeferredExpenseAndOtherAssets"),
        re.compile(r"prepaid\s+expenses?\s+and\s+other(?:\s+current)?\s+assets", re.I),
        overlaps=("increase_in_other_current_assets",),
        blocked_by=("increase_in_other_operating_assets",),
    ),
    _Rule(
        "increase_in_accrued_and_other_operating_liabilities",
        "working_capital",
        "us-gaap",
        re.compile(r"IncreaseDecreaseInAccruedLiabilitiesAndOtherOperatingLiabilities"),
        re.compile(
            r"accrued(?:\s+(?:expenses?|liabilities))?\s+and\s+"
            r"other(?:\s+(?:current|operating))?\s+liabilities",
            re.I,
        ),
        overlaps=(
            "increase_in_accrued_liabilities",
            "increase_in_other_operating_liabilities",
            "increase_in_other_current_liabilities",
        ),
    ),
    _Rule(
        "increase_in_accounts_payable_trade",
        "working_capital",
        "us-gaap",
        re.compile(r"IncreaseDecreaseInAccountsPayableTrade"),
        re.compile(r"accounts?\s+payable(?:,?\s+trade)?", re.I),
        blocked_by=("increase_in_payables",),
    ),
    _Rule(
        "increase_in_income_taxes",
        "working_capital",
        "us-gaap",
        re.compile(r"IncreaseDecreaseInIncomeTaxes"),
        re.compile(r"(?:accrued\s+)?income\s+taxes(?:,\s*net)?", re.I),
        overlaps=("increase_in_accrued_taxes", "increase_in_accrued_income_taxes"),
    ),
    _Rule(
        "increase_in_accrued_revenue_share",
        "working_capital",
        "extension",
        re.compile(r"IncreaseDecreaseInAccruedRevenueShare"),
        re.compile(r"accrued\s+revenue\s+share", re.I),
        blocked_by=("increase_in_accrued_liabilities",),
    ),
)


FILING_CASH_EFFECTS = tuple(rule.key for rule in _RULES)


def _match_rule(tag: str, label: str, section: str) -> _Rule | None:
    match = _TAG_RE.fullmatch(tag)
    if match is None:
        return None
    prefix, local = match[1].lower(), match[2]
    is_us_gaap = prefix == "us-gaap"
    is_extension = prefix not in _STANDARD_PREFIXES
    clean = " ".join(label.split()).strip().rstrip(":")
    return next(
        (
            r
            for r in _RULES
            if r.group == section
            and (
                (r.namespace == "us-gaap" and is_us_gaap)
                or (r.namespace == "extension" and is_extension)
            )
            and r.tag_pattern.fullmatch(local)
            and r.label_pattern.fullmatch(clean)
        ),
        None,
    )


def _base_scope_ok(raw: dict[str, str]) -> bool:
    return (
        bool(raw.get("contextref"))
        and "instant" not in raw
        and not any(k.startswith("dimension:") for k in raw)
    )


def _fact_matches_scope(
    raw: dict[str, str], *, start: date, end: date, currency: str, cik: str
) -> bool:
    if (
        not _base_scope_ok(raw)
        or raw.get("startdate") != start.isoformat()
        or raw.get("enddate") != end.isoformat()
        or raw.get("unit", "").removeprefix("iso4217:") != currency
    ):
        return False
    ident = raw.get("identifier", "")
    return ident.isdigit() and ident.zfill(10) == cik


def _cfo_slice_key(raw: dict[str, str]) -> _SliceKey | None:
    tag = raw.get("name", "")
    currency = raw.get("unit", "").removeprefix("iso4217:")
    if tag not in _CFO_TAGS or not _base_scope_ok(raw) or not re.fullmatch(r"[A-Z]{3}", currency):
        return None
    try:
        start, end = date.fromisoformat(raw["startdate"]), date.fromisoformat(raw["enddate"])
    except (KeyError, ValueError):
        return None
    value = inline_amount(raw)
    return None if value is None else (start, end, currency, tag, value)


def _displayed_value(row: list[Cell], cell: Cell, raw: dict[str, str]) -> tuple[float, str] | None:
    raw_val = inline_amount(raw)
    if raw_val is None:
        return None
    prev = next((c for c in row if c.column + c.colspan == cell.column and not c.facts), None)
    nxt = next((c for c in row if c.column == cell.column + cell.colspan and not c.facts), None)
    displayed = cell.text.strip()
    prev_txt = prev.text.strip() if prev is not None else ""
    if prev_txt in {"(", "$(", "($"} and "(" not in displayed:
        displayed = "(" + displayed
    elif prev_txt in {"-", "−"} and not displayed.startswith(("-", "−", "(")):
        displayed = "-" + displayed
    if nxt is not None and nxt.text.strip() == ")" and ")" not in displayed:
        displayed += ")"

    cleaned = displayed.replace("\xa0", " ")
    disp_num = cell_amount([cell.model_copy(update={"text": cleaned})], cell.column)
    if disp_num is None:
        return None
    compact = cleaned.replace(",", "").replace("$", "").replace(" ", "").replace("−", "-")
    fmt = raw.get("format", "").split(":")[-1]
    if raw_val == 0.0 and disp_num == 0.0 and compact in {"—", "–", "-"} and fmt in _ZERO_FORMATS:
        return (0.0, displayed)
    unsigned = (
        compact[1:-1] if compact.startswith("(") and compact.endswith(")") else compact.lstrip("+-")
    )
    raw_text = raw.get("numeric_text", "").replace(" ", "").replace(",", "")
    if not raw_text:
        return None
    try:
        if Decimal(unsigned) != Decimal(raw_text):
            return None
    except InvalidOperation:
        return None
    return (0.0 if raw_val == 0.0 else abs(raw_val) * (-1 if disp_num < 0 else 1), displayed)


def _table_scale(grid: Grid, stop_row: int) -> tuple[str | None, int | None] | None:
    exponents: set[int] = set()
    label_text: str | None = None
    for text in (grid.title, *(c.text for row in grid.rows[:stop_row] for c in row)):
        for match in _SCALE_RE.finditer(text):
            label_text = label_text or match.group(0)
            exponents.add(_SCALE_WORDS[match.group(1).lower()])
    return (
        None
        if len(exponents) > 1
        else ((label_text, next(iter(exponents))) if exponents else (None, None))
    )


def _cell_unit(
    raw: dict[str, str], currency: str, table_scale: tuple[str | None, int | None]
) -> tuple[str, int] | None:
    scale_str = raw.get("scale", "0")
    if not (scale_str.isdigit() and scale_str.isascii()) or (scale := int(scale_str)) > 12:
        return None
    label, exp = table_scale
    if exp is not None and exp != scale:
        return None
    return (label or (currency if scale == 0 else f"10^{scale} {currency}"), 10**scale)


def _extract_candidate(
    grid: Grid,
    ctx: str,
    end_idx: int,
    cfo_cell: Cell,
    cfo_raw: dict[str, str],
    filing: SecFiling,
    key: _SliceKey,
    cik: str,
) -> _OperatingSlice | None:
    start, end, currency, _cfo_tag, cfo_value = key
    cfo_pair = _displayed_value(grid.rows[end_idx], cfo_cell, cfo_raw)
    table_scale = _table_scale(grid, end_idx)
    if cfo_pair is None or cfo_pair[0] != cfo_value or table_scale is None:
        return None
    cfo_disp = cfo_pair[0]

    ni_matches = [
        (r_idx, cell, raw)
        for r_idx, row in enumerate(grid.rows[:end_idx])
        for cell in row
        for raw in cell.facts
        if raw.get("contextref") == ctx
        and raw.get("name") in _EARNINGS_TAGS
        and _fact_matches_scope(raw, start=start, end=end, currency=currency, cik=cik)
    ]
    if len(ni_matches) != 1:
        return None
    start_idx, ni_cell, ni_raw = ni_matches[0]
    ni_raw_val = inline_amount(ni_raw)
    ni_pair = _displayed_value(grid.rows[start_idx], ni_cell, ni_raw)
    if ni_raw_val is None or ni_pair is None or ni_pair[0] != ni_raw_val:
        return None
    ni_disp = ni_pair[0]

    section = "noncash"
    line_effects: list[float] = []
    statement_tags: set[str] = set()
    adjustments: dict[str, _ExtractedLine] = {}
    ambiguous: set[str] = set()
    for row in grid.rows[start_idx + 1 : end_idx]:
        if not row:
            continue
        label = row[0].text
        matched = [(c, raw) for c in row for raw in c.facts if raw.get("contextref") == ctx]
        if not matched:
            if _OTHER_SECTION_RE.search(label):
                return None
            if _WORKING_HEADING_RE.search(label):
                section = "working_capital"
            continue
        if len(matched) != 1:
            return None
        cell, raw = matched[0]
        if not _fact_matches_scope(raw, start=start, end=end, currency=currency, cik=cik):
            return None
        raw_val = inline_amount(raw)
        disp_pair = _displayed_value(row, cell, raw)
        unit_meta = _cell_unit(raw, currency, table_scale)
        if raw_val is None or disp_pair is None or unit_meta is None:
            return None
        effect, displayed = disp_pair
        unit_label, multiplier = unit_meta
        tag = raw.get("name", "")
        line_effects.append(effect)
        statement_tags.add(tag)

        rule = _match_rule(tag, label, section)
        if rule is None:
            continue
        rule_key, group, overlaps, blocked_by = (
            rule.key,
            rule.group,
            rule.overlaps,
            rule.blocked_by,
        )
        if rule_key in adjustments or rule_key in ambiguous:
            ambiguous.add(rule_key)
            continue
        sign_factor = 0 if raw_val == 0.0 else (1 if effect == raw_val else -1)
        citation = StatementCitation(
            unit=currency,
            cik=cik,
            source_field=label,
            raw_value=raw_val,
            start=start,
            end=end,
            tag=tag,
            form=filing.form_type,
            filed=filing.filing_date,
            accepted_at=filing.accepted_at,
            accession=filing.accession,
            url=filing.url,
            formula="-raw_value" if sign_factor == -1 else None,
            cell=StatementCell(
                table=grid.number,
                row=cell.row,
                column=cell.column,
                headers=grid.headings(cell.row, cell.column),
                displayed=displayed,
                unit_label=unit_label,
                multiplier=multiplier,
            ),
        )
        adjustments[rule_key] = _ExtractedLine(
            rule_key, group, effect, sign_factor, citation, overlaps, blocked_by
        )

    if fsum([cfo_disp, -ni_disp, *(-e for e in line_effects)]) != 0.0:
        return None
    for key_name in ambiguous:
        adjustments.pop(key_name, None)
    return _OperatingSlice(cik, ni_disp, cfo_disp, frozenset(statement_tags), adjustments)


def _slice_signature(
    op: _OperatingSlice,
) -> tuple[str, float, float, frozenset[str], dict[str, tuple[str | None, float | None, float]]]:
    return (
        op.cik,
        op.net_income,
        op.cfo,
        op.statement_tags,
        {k: (a.citation.tag, a.citation.raw_value, a.effect) for k, a in op.adjustments.items()},
    )


def extract_operating_slices(
    markup: str, filing: SecFiling
) -> dict[_SliceKey, _OperatingSlice | None]:
    """Stream tables and retain only reconciled operating cash flow slices."""
    found: dict[_SliceKey, tuple[bool, _OperatingSlice] | None] = {}
    grid_iter = grids(markup, resolve_facts=True)
    while True:
        try:
            grid = next(grid_iter)
        except StopIteration:
            break
        except (etree.LxmlError, ValueError) as exc:
            raise _FilingParseError from exc
        cfo_hits: dict[str, list[tuple[int, Cell, dict[str, str], _SliceKey]]] = {}
        for r_idx, row in enumerate(grid.rows):
            for cell in row:
                for raw in cell.facts:
                    if (key := _cfo_slice_key(raw)) is not None:
                        cfo_hits.setdefault(raw["contextref"], []).append((r_idx, cell, raw, key))
        if not cfo_hits:
            continue
        preferred = bool(_CASHFLOW_TITLE_RE.search(grid.title))
        for ctx, matches in cfo_hits.items():
            if len(matches) != 1:
                continue
            end_idx, cfo_cell, cfo_raw, key = matches[0]
            ident = cfo_raw.get("identifier", "")
            if not ident.isdigit() or not filing.cik or ident.zfill(10) != filing.cik.zfill(10):
                continue
            cik = ident.zfill(10)
            op = _extract_candidate(grid, ctx, end_idx, cfo_cell, cfo_raw, filing, key, cik)
            if op is None:
                continue
            if key not in found:
                found[key] = (preferred, op)
            elif (existing := found[key]) is not None:
                prev_pref, prev_op = existing
                if _slice_signature(prev_op) != _slice_signature(op):
                    found[key] = None
                elif preferred and not prev_pref:
                    found[key] = (preferred, op)
    return {k: (entry[1] if entry is not None else None) for k, entry in found.items()}


def _component_tags(ref: StatementCitation | None) -> tuple[str, str] | None:
    if ref is None:
        return None
    if (
        ref.formula == "current - previous"
        and ref.inputs == ("current", "previous")
        and set(ref.components) == {"current", "previous"}
    ):
        cur_tag, prev_tag = ref.components["current"].tag, ref.components["previous"].tag
        return (cur_tag, prev_tag) if cur_tag and prev_tag else None
    return (ref.tag, ref.tag) if not ref.components and ref.formula is None and ref.tag else None


def _overlap_replaces(
    overlaps: tuple[str, ...],
    blocked_by: tuple[str, ...],
    flow: CashFlow,
    existing_effects: Mapping[str, float],
    cur_tags: frozenset[str],
    prev_tags: frozenset[str] | None = None,
) -> tuple[str, ...] | None:
    for blocker in blocked_by:
        if blocker not in existing_effects:
            continue
        if prev_tags is None:
            blocker_ref = flow.citations.get(blocker)
            if blocker_ref is None or not blocker_ref.tag or blocker_ref.tag not in cur_tags:
                return None
        else:
            tags = _component_tags(flow.citations.get(blocker))
            if tags is None or tags[0] not in cur_tags or tags[1] not in prev_tags:
                return None
    replaces: list[str] = []
    for part in overlaps:
        if part not in existing_effects:
            continue
        if prev_tags is None:
            part_ref = flow.citations.get(part)
            if part_ref is None or not part_ref.tag:
                return None
            if part_ref.tag not in cur_tags:
                replaces.append(part)
        else:
            tags = _component_tags(flow.citations.get(part))
            if tags is None:
                return None
            in_cur, in_prev = tags[0] in cur_tags, tags[1] in prev_tags
            if in_cur != in_prev:
                return None
            if not in_cur:
                replaces.append(part)
    return tuple(replaces)


def _as_fact(citation: StatementCitation) -> StatementFact:
    return StatementFact(**{k: getattr(citation, k) for k in StatementFact.model_fields})


class FilingCashAdjustmentResolver:
    """Lazily stream EDGAR primary filings per accession and cache only extracted slices."""

    def __init__(self, client: OneFinanceClient, symbol: str, *, no_cache: bool = False) -> None:
        self._client = client
        self._symbol = symbol
        self._no_cache = no_cache
        self._filings: dict[str, SecFiling] | None = None
        self._filings_error: UnavailabilityReason | None = None
        self._evidence: dict[str, _AccessionEvidence] = {}

    def _load_evidence(self, accession: str) -> _AccessionEvidence:
        if accession in self._evidence:
            return self._evidence[accession]
        if self._filings is None:
            try:
                rows = self._client.get_sec_filings(
                    self._symbol, provider="edgar", no_cache=self._no_cache
                )
            except FinanceError:
                self._filings = {}
                self._filings_error = "provider_failure"
            else:
                self._filings = {
                    f.accession: f
                    for f in rows
                    if f.form_type.upper().startswith(("10-K", "10-Q")) and f.accession and f.url
                }
        filing = self._filings.get(accession)
        if self._filings_error is not None:
            entry = _AccessionEvidence(unavailability=self._filings_error)
        elif filing is None or not filing.url:
            entry = _AccessionEvidence(unavailability="missing_document")
        else:
            try:
                doc = document(self._client, filing, filing.url, self._no_cache)
            except InvalidArgumentError:
                entry = _AccessionEvidence(unavailability="missing_document")
            except FinanceError:
                entry = _AccessionEvidence(unavailability="provider_failure")
            else:
                if not doc.html or not doc.html.strip():
                    entry = _AccessionEvidence(unavailability="missing_document")
                else:
                    try:
                        entry = _AccessionEvidence(
                            slices=extract_operating_slices(doc.html, filing)
                        )
                    except _FilingParseError:
                        entry = _AccessionEvidence(unavailability="parse_failure")
        self._evidence[accession] = entry
        return entry

    def _lookup_slice(
        self, accession: str, key: _SliceKey, cik: str | None
    ) -> tuple[_OperatingSlice | None, UnavailabilityReason | None]:
        evidence = self._load_evidence(accession)
        if evidence.unavailability is not None:
            return (None, evidence.unavailability)
        op = evidence.slices.get(key)
        return (None, None) if op is None or (cik and op.cik != cik.zfill(10)) else (op, None)

    def _resolve_direct(
        self,
        flow: CashFlow,
        cfo_ref: StatementCitation,
        earnings: float,
        cfo: float,
        existing_effects: Mapping[str, float],
    ) -> ResolutionResult:
        assert flow.fiscal_start is not None and cfo_ref.accession
        if (
            not cfo_ref.tag
            or cfo_ref.start != flow.fiscal_start
            or cfo_ref.end != flow.fiscal_date
            or cfo_ref.unit != flow.currency
            or cfo_ref.raw_value != cfo
            or cfo_ref.tag not in _CFO_TAGS
        ):
            return ResolutionResult()
        key: _SliceKey = (flow.fiscal_start, flow.fiscal_date, flow.currency, cfo_ref.tag, cfo)
        op, error = self._lookup_slice(cfo_ref.accession, key, cfo_ref.cik)
        if error is not None:
            return ResolutionResult(unavailability=error)
        if op is None or op.net_income != earnings or op.cfo != cfo:
            return ResolutionResult()
        used_tags = {
            ref.tag
            for k in existing_effects
            if (ref := flow.citations.get(k)) is not None and ref.tag
        }
        results = [
            FilingCashAdjustment(a.key, a.group, a.effect, a.citation, replaces)
            for a in op.adjustments.values()
            if a.citation.tag not in used_tags
            and (
                replaces := _overlap_replaces(
                    a.overlaps, a.blocked_by, flow, existing_effects, op.statement_tags
                )
            )
            is not None
        ]
        return ResolutionResult(adjustments=tuple(results))

    def _resolve_derived(
        self,
        flow: CashFlow,
        cfo_ref: StatementCitation,
        earnings: float,
        cfo: float,
        existing_effects: Mapping[str, float],
    ) -> ResolutionResult:
        assert flow.fiscal_start is not None
        cur, prev = cfo_ref.components["current"], cfo_ref.components["previous"]
        if (
            not cur.accession
            or not prev.accession
            or cur.start is None
            or cur.end is None
            or prev.start is None
            or prev.end is None
            or cur.raw_value is None
            or prev.raw_value is None
            or cur.tag not in _CFO_TAGS
            or prev.tag not in _CFO_TAGS
            or cur.tag != prev.tag
            or cur.unit != flow.currency
            or prev.unit != flow.currency
            or cur.start != prev.start
            or prev.end + _DAY != flow.fiscal_start
            or cur.end != flow.fiscal_date
            or (cur.cik and prev.cik and cur.cik.zfill(10) != prev.cik.zfill(10))
            or (cur.filed and prev.filed and prev.filed > cur.filed)
            or cur.raw_value - prev.raw_value != cfo
        ):
            return ResolutionResult()
        cur_op, cur_err = self._lookup_slice(
            cur.accession, (cur.start, cur.end, flow.currency, cur.tag, cur.raw_value), cur.cik
        )
        prev_op, prev_err = self._lookup_slice(
            prev.accession,
            (prev.start, prev.end, flow.currency, prev.tag, prev.raw_value),
            prev.cik,
        )
        error = (
            cur_err
            if prev_err is None
            or (cur_err and _REASON_PRIORITY[cur_err] >= _REASON_PRIORITY[prev_err])
            else prev_err
        )
        if error is not None:
            return ResolutionResult(unavailability=error)
        if (
            cur_op is None
            or prev_op is None
            or cur_op.cik != prev_op.cik
            or (cfo_ref.cik and cur_op.cik != cfo_ref.cik.zfill(10))
            or cur_op.net_income - prev_op.net_income != earnings
            or cur_op.cfo - prev_op.cfo != cfo
        ):
            return ResolutionResult()
        used_cur_tags: set[str] = set()
        used_prev_tags: set[str] = set()
        for k in existing_effects:
            if (tags := _component_tags(flow.citations.get(k))) is not None:
                used_cur_tags.add(tags[0])
                used_prev_tags.add(tags[1])
        results: list[FilingCashAdjustment] = []
        for name, a_cur in cur_op.adjustments.items():
            a_prev = prev_op.adjustments.get(name)
            if (
                a_prev is None
                or a_cur.citation.tag != a_prev.citation.tag
                or a_cur.citation.tag in used_cur_tags
                or a_prev.citation.tag in used_prev_tags
                or a_cur.group != a_prev.group
                or (
                    a_cur.sign_factor
                    and a_prev.sign_factor
                    and a_cur.sign_factor != a_prev.sign_factor
                )
            ):
                continue
            replaces = _overlap_replaces(
                a_cur.overlaps,
                a_cur.blocked_by,
                flow,
                existing_effects,
                cur_op.statement_tags,
                prev_op.statement_tags,
            )
            if replaces is None:
                continue
            sf = a_cur.sign_factor or a_prev.sign_factor
            citation = StatementCitation(
                unit=flow.currency,
                cik=cur_op.cik,
                start=flow.fiscal_start,
                end=flow.fiscal_date,
                formula="previous - current" if sf == -1 else "current - previous",
                inputs=("current", "previous"),
                components={
                    "current": _as_fact(a_cur.citation),
                    "previous": _as_fact(a_prev.citation),
                },
            )
            results.append(
                FilingCashAdjustment(
                    name, a_cur.group, a_cur.effect - a_prev.effect, citation, replaces
                )
            )
        return ResolutionResult(adjustments=tuple(results))

    def resolve(
        self,
        flow: CashFlow,
        *,
        earnings: float,
        cfo: float,
        existing_effects: Mapping[str, float],
    ) -> ResolutionResult:
        """Return verified filing-specific adjustments or a sanitized unavailability reason."""
        if flow.source != "edgar" or flow.fiscal_start is None:
            return ResolutionResult()
        cfo_ref = flow.citations.get("operating_cash_flow")
        if cfo_ref is None:
            return ResolutionResult()
        if cfo_ref.accession and not cfo_ref.components and cfo_ref.formula is None:
            return self._resolve_direct(flow, cfo_ref, earnings, cfo, existing_effects)
        if (
            cfo_ref.formula == "current - previous"
            and cfo_ref.inputs == ("current", "previous")
            and set(cfo_ref.components) == {"current", "previous"}
        ):
            return self._resolve_derived(flow, cfo_ref, earnings, cfo, existing_effects)
        return ResolutionResult()
