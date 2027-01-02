"""Cited leverage and coverage tests expressed as multiples in a filing."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from onefinance.core.filing_grid import column_period
from onefinance.core.models import FinanceModel

_METRIC = (
    r"(?:(?:consolidated|total|senior|secured|net|adjusted|first lien) ){0,6}"
    r"(?:leverage|(?:interest |fixed[ -]charge |debt service )coverage) ratio"
)
_MULTIPLE = r"(\d{1,3}(?:\.\d+)?)\s*(?:x\b|times\b|(?:to|:)\s*1(?:\.0+)?(?!\d|\.\d))"
_OPERATORS = {
    "maximum": "<=",
    "not greater than": "<=",
    "not to exceed": "<=",
    "no more than": "<=",
    "less than": "<",
    "minimum": ">=",
    "at least": ">=",
    "not less than": ">=",
    "greater than": ">",
}
_LIMIT = re.compile(
    rf"\b(?:(maximum|minimum) )?({_METRIC}) (?:of |is |shall be |must be )?"
    rf"({'|'.join(_OPERATORS)})? *{_MULTIPLE}",
    re.I,
)
_ACTUAL = re.compile(
    rf"\b(?:our|the|its) ({_METRIC}) (?:under the credit agreement |"
    rf"as defined in the credit agreement )(?:was|equaled) {_MULTIPLE}",
    re.I,
)
_CONDITIONAL = re.compile(
    r"\b(?:previously|prior|waiv\w*|suspend\w*|unless|if|may(?! \d)|temporar\w*|"
    r"subject to adjustment|would|pro forma|forecast\w*|expected|no longer|"
    r"expired|terminated|other (?:credit|facility)|another|different|except|step[ -]up)\b",
    re.I,
)
_DATES = re.compile(r"\b[A-Za-z]{3,9}\.? \d{1,2},? 20\d{2}\b")


class CovenantTest(FinanceModel):
    metric: str
    operator: str
    threshold_x: float
    actual_x: float | None
    as_of: date | None
    headroom_x: float | None
    exclusion: str | None
    start: int
    end: int
    text: str


_AGREEMENT = re.compile(
    r"\b(?:under|pursuant to|in) the ([A-Z][A-Za-z0-9&'’ -]{2,70}?"
    r"(?:Credit Agreement|Loan Agreement|Indenture))\b"
    r"|\bthe ([A-Z][A-Za-z0-9&'’ -]{2,70}?(?:Credit Agreement|Loan Agreement|Indenture))\b"
    r"|\bthe (credit agreement|loan agreement|indenture)\b"
    r"|\b(20\d\d (?:Credit|Loan) Agreement)\b",
    re.I,
)
_FACILITY = re.compile(
    r"\b(20\d\d term loan [a-z]|term loan [a-z]|term loan facility|"
    r"revolving credit facility|revolving facility|abl facility|"
    r"asset-based (?:lending )?facility|delayed draw term loan|ddtl)\b",
    re.I,
)
_HISTORICAL = re.compile(
    r"\b(?:previously|prior to|expired|terminated|no longer|was amended to)\b", re.I
)
_STEP = (
    r"(?:step[ -]?up(?: by (\d{1,2}(?:\.\d+)?)\s*(?:x|times))?"
    r"|increase[sd]? by (\d{1,2}(?:\.\d+)?)\s*(?:x|times)"
    r"|increase[sd]? to (\d{1,3}(?:\.\d+)?)\s*(?:x|times))"
)
_STEP_UP = re.compile(
    rf"\b{_STEP}\b[^.]{{0,160}}?\bacquisition\b"
    rf"|\bacquisition\b[^.]{{0,160}}?\b{_STEP}\b",
    re.I,
)
_WAIVER = re.compile(r"\bwaiv\w*\b", re.I)
_DATE = r"([A-Za-z]{3,9}\.? \d{1,2},? 20\d{2})"


class CovenantScheduleEntry(FinanceModel):
    """One cited covenant limit matched across tables and paragraphs.

    ``applicable`` is true only when this entry is the single threshold whose
    effective range covers the filing period end for its metric, agreement
    and facility, with no waiver in effect and no unverified acquisition
    step-up. Otherwise ``exclusion`` says why it was not selected.
    """

    metric: str
    operator: str
    threshold_x: float
    agreement: str | None
    facility: str | None
    effective_from: date | None
    effective_to: date | None
    step_up_x: float | None
    waiver_until: date | None
    applicable: bool
    exclusion: str | None
    start: int
    end: int
    text: str


def _segments(text: str) -> list[tuple[int, str]]:
    output = []
    start = 0
    for stop in re.finditer(r"[.!?](?=\s)|\n|\Z", text):
        end = stop.end()
        raw = text[start:end]
        start = end
        sentence = raw.strip()
        if sentence and len(sentence) <= 1600:
            output.append((end - len(raw.lstrip()), sentence))
    return output


def _agreement(sentence: str) -> str | None:
    match = _AGREEMENT.search(sentence)
    if not match:
        return None
    name = next(g for g in match.groups() if g)
    return " ".join(name.split()).casefold()


def _facility(sentence: str) -> str | None:
    match = _FACILITY.search(sentence)
    return " ".join(match[1].split()).casefold() if match else None


def _cue_date(sentence: str, cues: str) -> date | None:
    match = re.search(rf"\b(?:{cues})\s+(?:the\s+)?{_DATE}", sentence, re.I)
    return column_period(match[1])[1] if match else None


@dataclass
class _ScheduleRow:
    metric: str
    operator: str
    threshold_x: float
    agreement: str | None
    facility: str | None
    effective_from: date | None
    effective_to: date | None
    historical: bool
    start: int
    end: int
    text: str


@dataclass
class _StepUp:
    metric: str | None
    agreement: str | None
    facility: str | None
    step_up_x: float | None
    window_from: date | None
    window_to: date | None


@dataclass
class _Waiver:
    metric: str | None
    agreement: str | None
    facility: str | None
    waiver_from: date | None
    waiver_until: date | None


def covenant_schedule(text: str, period_end: date | None) -> list[CovenantScheduleEntry]:
    """Match covenant limits by agreement, facility and effective date.

    Headings in separate tables or paragraphs supply the agreement and
    facility context for following rows. Acquisition step-ups and waivers
    are tested before any threshold is selected as applicable: a waiver
    covering the period end, or a step-up whose acquisition and window
    cannot be verified from the filing, leaves no applicable threshold.
    """
    rows: list[_ScheduleRow] = []
    step_ups: list[_StepUp] = []
    waivers: list[_Waiver] = []
    context_agreement: str | None = None
    context_facility: str | None = None
    seen: set[str] = set()
    for offset, sentence in _segments(text):
        agreement = _agreement(sentence) or context_agreement
        facility = _facility(sentence) or context_facility
        if _agreement(sentence):
            context_agreement = agreement
        if _facility(sentence):
            context_facility = facility
        if sentence in seen:
            continue
        seen.add(sentence)
        metric_match = re.search(_METRIC, sentence, re.I)
        metric = metric_match[0].casefold() if metric_match else None
        if _WAIVER.search(sentence) and re.search(
            r"\b(?:covenants?|ratio|compliance)\b", sentence, re.I
        ):
            waivers.append(
                _Waiver(
                    metric=metric,
                    agreement=agreement,
                    facility=facility,
                    waiver_from=_cue_date(sentence, "from|effective|beginning"),
                    waiver_until=_cue_date(sentence, "through|until|to"),
                )
            )
            continue
        step = _STEP_UP.search(sentence)
        if step and re.search(r"\b(?:covenants?|ratio)\b", sentence, re.I):
            amount = next((g for g in step.groups() if g), None)
            step_ups.append(
                _StepUp(
                    metric=metric,
                    agreement=agreement,
                    facility=facility,
                    step_up_x=float(amount) if amount else None,
                    window_from=_cue_date(sentence, "from|effective|beginning|following"),
                    window_to=_cue_date(sentence, "through|until"),
                )
            )
            # A step-up sentence can also state the base limit; fall through.
        # Table rows separate cells with pipes; blank them (same length, so
        # offsets still cite the original sentence) before matching.
        limits = list(_LIMIT.finditer(sentence.replace("|", " ")))
        if not limits:
            continue
        if not re.search(
            r"\b(?:covenants?|credit|agreement|facility|indenture)\b", sentence, re.I
        ) and not (context_agreement or context_facility):
            continue
        effective_to = _cue_date(sentence, "through|until|on or before|ending")
        effective_from = _cue_date(sentence, "from|effective|beginning")
        after = _cue_date(sentence, "after")
        if effective_from is None and after is not None:
            effective_from = after + timedelta(days=1)
        for match in limits:
            prefix, name, comparison, limit = match.groups()
            if bool(prefix) == bool(comparison):
                continue
            row_from, row_to = effective_from, effective_to
            tail = sentence[match.end() : match.end() + 80]
            if re.search(r"\bthereafter\b", tail, re.I) and effective_to is not None:
                row_from, row_to = effective_to + timedelta(days=1), None
            rows.append(
                _ScheduleRow(
                    metric=name.casefold(),
                    operator=_OPERATORS[(prefix or comparison).lower()],
                    threshold_x=float(limit),
                    agreement=agreement,
                    facility=facility,
                    effective_from=row_from,
                    effective_to=row_to,
                    historical=bool(_HISTORICAL.search(sentence)),
                    start=offset,
                    end=offset + len(sentence),
                    text=sentence,
                )
            )
    # Dedupe identical limits repeated across a table and a paragraph.
    unique: dict[tuple[object, ...], _ScheduleRow] = {}
    for row in rows:
        key = (
            row.metric,
            row.operator,
            row.threshold_x,
            row.agreement,
            row.facility,
            row.effective_from,
            row.effective_to,
        )
        unique.setdefault(key, row)
    rows = list(unique.values())

    def compatible(
        metric: str | None, agreement: str | None, facility: str | None, row: _ScheduleRow
    ) -> bool:
        return all(
            value is None or getattr(row, field) is None or value == getattr(row, field)
            for field, value in (
                ("metric", metric),
                ("agreement", agreement),
                ("facility", facility),
            )
        )

    def covers(row: _ScheduleRow) -> bool:
        return (
            period_end is not None
            and (row.effective_from is None or row.effective_from <= period_end)
            and (row.effective_to is None or period_end <= row.effective_to)
        )

    groups: dict[tuple[str, str | None, str | None], list[_ScheduleRow]] = {}
    for row in rows:
        groups.setdefault((row.metric, row.agreement, row.facility), []).append(row)
    output = []
    for row in rows:
        waiver_until = None
        exclusion = None
        applicable = False
        step_up_x = None
        for waiver in waivers:
            if not compatible(waiver.metric, waiver.agreement, waiver.facility, row):
                continue
            waiver_until = waiver.waiver_until
            if (
                period_end
                and (waiver.waiver_from is None or waiver.waiver_from <= period_end)
                and (waiver_until is None or period_end <= waiver_until)
            ):
                exclusion = "waiver_in_effect"
        for step_up in step_ups:
            if not compatible(step_up.metric, step_up.agreement, step_up.facility, row):
                continue
            step_up_x = step_up.step_up_x
            window_known = step_up.window_from is not None or step_up.window_to is not None
            in_window = (
                period_end is not None
                and (step_up.window_from is None or step_up.window_from <= period_end)
                and (step_up.window_to is None or period_end <= step_up.window_to)
            )
            if exclusion is None and (not window_known or in_window):
                exclusion = "step_up_unverified"
        if row.historical:
            exclusion = exclusion or "conditional_or_historical"
        elif period_end is None:
            exclusion = exclusion or "missing_period_end"
        elif not covers(row):
            exclusion = exclusion or "outside_effective_range"
        elif exclusion is None:
            rivals = [
                other
                for other in groups[(row.metric, row.agreement, row.facility)]
                if not other.historical and covers(other)
            ]
            if len({(r.operator, r.threshold_x) for r in rivals}) > 1:
                exclusion = "ambiguous_schedule"
            else:
                applicable = True
        output.append(
            CovenantScheduleEntry(
                metric=row.metric,
                operator=row.operator,
                threshold_x=row.threshold_x,
                agreement=row.agreement,
                facility=row.facility,
                effective_from=row.effective_from,
                effective_to=row.effective_to,
                step_up_x=step_up_x,
                waiver_until=waiver_until,
                applicable=applicable,
                exclusion=exclusion,
                start=row.start,
                end=row.end,
                text=row.text,
            )
        )
    return output


def covenant_tests(text: str, period_end: date | None) -> list[CovenantTest]:
    """Never substitute a computed financial ratio for the issuer's own test.

    Headroom also requires the schedule check: no waiver in effect, no
    unverified acquisition step-up and no ambiguous or mismatched applicable
    threshold for the same metric.
    """
    schedule = covenant_schedule(text, period_end)
    tests = []
    start = 0
    seen: set[str] = set()
    for stop in re.finditer(r"[.!?](?=\s)|\n|\Z", text):
        end = stop.end()
        raw = text[start:end]
        start = end
        sentence = raw.strip()
        if len(sentence) > 1600 or "ratio" not in sentence.lower() or sentence in seen:
            continue
        if not re.search(r"\b(?:covenants?|credit (?:agreement|facility))\b", sentence, re.I):
            continue
        seen.add(sentence)
        # Table rows separate cells with pipes; blank them (same length, so
        # offsets still cite the original sentence) before matching.
        limits = list(_LIMIT.finditer(sentence.replace("|", " ")))
        for match in limits:
            prefix, metric, comparison, limit = match.groups()
            if bool(prefix) == bool(comparison):
                continue
            operator = _OPERATORS[(prefix or comparison).lower()]
            actual = None
            headroom = None
            dates = _DATES.findall(sentence)
            observations = [
                value
                for name, value in _ACTUAL.findall(sentence)
                if name.casefold() == metric.casefold()
            ]
            if _CONDITIONAL.search(sentence):
                exclusion = "conditional_or_historical"
            elif (
                len(limits) != 1
                or len(observations) != 1
                or len(re.findall(_MULTIPLE, sentence, re.I)) != 2
            ):
                exclusion = "no_unique_reported_test"
            elif (
                not period_end
                or len(dates) != 1
                or column_period(dates[0])[1] != period_end
                or "as of " + dates[0].lower() not in sentence.lower()
            ):
                exclusion = "unverified_test_date"
            elif blocked := next(
                (
                    e.exclusion
                    for e in schedule
                    if e.metric == metric.casefold()
                    and e.exclusion
                    in ("waiver_in_effect", "step_up_unverified", "ambiguous_schedule")
                ),
                None,
            ):
                exclusion = blocked
            elif any(
                e.metric == metric.casefold()
                and e.applicable
                and (e.operator, e.threshold_x) != (operator, float(limit))
                for e in schedule
            ):
                exclusion = "schedule_threshold_mismatch"
            else:
                exclusion = None
                actual = float(observations[0])
                distance = Decimal(limit) - Decimal(observations[0])
                headroom = float(distance if operator.startswith("<") else -distance)
            offset = end - len(raw.lstrip())
            tests.append(
                CovenantTest(
                    metric=metric,
                    operator=operator,
                    threshold_x=float(limit),
                    actual_x=actual,
                    as_of=period_end if actual is not None else None,
                    headroom_x=headroom,
                    exclusion=exclusion,
                    start=offset,
                    end=offset + len(sentence),
                    text=sentence,
                )
            )
    return tests
