"""Transcript evidence from caller-authorized files or feeds (R044).

No transcript is fetched here: providers do not license one for
redistribution, so the caller supplies the authorized text or structured
rows together with its source, license and definition, all preserved
verbatim. The document is indexed into speaker turns with prepared
remarks separated from Q&A, timestamps kept only when the source states
them (otherwise null, never interpolated), and character spans that
slice back into the supplied text.

Prior promises come from two cited routes only: caller annotations that
quote or span the document, and explicit guidance-like sentences
extracted with their sentence span. A promise is judged met, missed or
unresolved against a caller-supplied reported outcome (or, on request,
a provider earnings actual for the same fiscal period end). Without a
matching outcome, a matching unit and a stated comparator the verdict
stays unresolved with the reason named; nothing is inferred.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import TYPE_CHECKING, Annotated, Any, Literal, Self

from pydantic import Field, ValidationError, model_validator

from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import FinanceError, InvalidArgumentError
from onefinance.core.models import FinanceModel

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

Label = Annotated[str, Field(min_length=1)]
Finite = Annotated[float, Field(allow_inf_nan=False)]
type Section = Literal["prepared_remarks", "qna", "operator_instructions", "preamble", "unknown"]
type Verdict = Literal["met", "missed", "unresolved"]

MAX_CHARS = 2_000_000
_SECTIONS: dict[str, Section] = {
    "prepared_remarks": "prepared_remarks",
    "prepared remarks": "prepared_remarks",
    "prepared": "prepared_remarks",
    "qna": "qna",
    "q&a": "qna",
    "question-and-answer": "qna",
    "question and answer": "qna",
    "questions and answers": "qna",
    "operator_instructions": "operator_instructions",
    "operator instructions": "operator_instructions",
    "preamble": "preamble",
    "unknown": "unknown",
}


class TranscriptRow(FinanceModel):
    """One caller row from an authorized feed; absent fields stay null."""

    speaker: Label | None = None
    speaker_title: Label | None = None
    section: str | None = None
    timestamp: str | None = None
    start_seconds: Annotated[float, Field(ge=0, allow_inf_nan=False)] | None = None
    text: Label


class CallerPromise(FinanceModel):
    """One caller-annotated promise, cited by quote or character span."""

    metric: Label
    period_label: Label | None = None
    period_end: date | None = None
    low: Finite | None = None
    high: Finite | None = None
    value: Finite | None = None
    comparator: Literal["range", "at_least", "at_most", "around"] | None = None
    tolerance_pct: Annotated[float, Field(ge=0, allow_inf_nan=False)] | None = None
    unit: Label
    quote: Label | None = None
    span_start: Annotated[int, Field(ge=0)] | None = None
    span_end: Annotated[int, Field(ge=0)] | None = None
    definition: Label | None = None

    @model_validator(mode="after")
    def shape(self) -> Self:
        if self.quote is None and (self.span_start is None or self.span_end is None):
            raise ValueError("a caller promise must cite a quote or a span_start/span_end")
        if self.span_start is not None and self.span_end is not None:
            if self.span_end <= self.span_start:
                raise ValueError("span_end must exceed span_start")
        if (self.low is None) != (self.high is None):
            raise ValueError("low and high must be supplied together")
        if self.low is not None and self.high is not None and self.low > self.high:
            raise ValueError("low must not exceed high")
        if self.low is None and self.value is None:
            raise ValueError("a promise needs low/high or a value")
        if self.low is not None and self.value is not None:
            raise ValueError("supply either low/high or value, not both")
        if self.comparator == "range" and self.low is None:
            raise ValueError("comparator range requires low/high")
        if self.comparator in ("at_least", "at_most", "around") and self.value is None:
            raise ValueError(f"comparator {self.comparator} requires value")
        if self.tolerance_pct is not None and self.comparator != "around":
            raise ValueError("tolerance_pct applies only to comparator around")
        return self


class CallerOutcome(FinanceModel):
    """One reported outcome the caller supplies as promise evidence."""

    metric: Label
    period_label: Label | None = None
    period_end: date | None = None
    value: Finite
    unit: Label
    source: Label
    definition: Label
    reported_at: date | None = None


class TranscriptInputs(FinanceModel):
    """Authorized transcript plus optional promise/outcome evidence."""

    symbol: str | None = None
    source: Label
    license: Label
    definition: Label | None = None
    title: Label | None = None
    call_date: date | None = None
    text: str | None = None
    rows: list[TranscriptRow] | None = None
    promises: list[CallerPromise] = Field(default_factory=list)
    outcomes: list[CallerOutcome] = Field(default_factory=list)
    extract_promises: bool = True
    use_provider_outcomes: bool = False

    @model_validator(mode="after")
    def shape(self) -> Self:
        if (self.text is None) == (self.rows is None):
            raise ValueError("supply exactly one of text or rows")
        if self.text is not None and not self.text.strip():
            raise ValueError("text must not be empty")
        if self.rows is not None and not self.rows:
            raise ValueError("rows must not be empty")
        return self


class Segment(FinanceModel):
    """One speaker turn; ``text`` is document[span_start:span_end]."""

    segment_id: int
    section: Section
    speaker: str | None
    speaker_title: str | None
    timestamp: str | None  # Verbatim; None when the source states none.
    start_seconds: float | None
    span_start: int
    span_end: int
    header_span_start: int | None
    header_span_end: int | None
    text: str


class SpeakerIndex(FinanceModel):
    speaker: str | None
    titles: list[str]
    turns: int
    characters: int
    sections: list[str]
    first_segment_id: int
    last_segment_id: int


class SectionIndex(FinanceModel):
    section: Section
    turns: int
    characters: int
    speakers: list[str]
    first_segment_id: int | None
    last_segment_id: int | None


class SearchHit(FinanceModel):
    segment_id: int
    section: Section
    speaker: str | None
    span_start: int  # Match span in the document.
    span_end: int
    excerpt: str


class Promise(FinanceModel):
    """A cited prior promise and its evidence-based verdict."""

    origin: Literal["caller_annotated", "extracted_guidance_like"]
    metric: str | None  # None: guidance-like sentence named no known metric.
    period_label: str | None
    period_end: date | None
    low: float | None
    high: float | None
    value: float | None
    comparator: str | None
    tolerance_pct: float | None
    unit: str | None
    quote: str
    span_start: int
    span_end: int
    segment_id: int | None
    speaker: str | None
    section: Section | None
    extraction_basis: str | None
    definition: str | None
    verdict: Verdict
    verdict_reason: str
    outcome_position: Literal["within", "below", "above"] | None
    outcome_value: float | None
    outcome_unit: str | None
    outcome_source: str | None
    outcome_definition: str | None
    outcome_reported_at: date | None
    alternative_outcomes: int
    issues: list[str]


class TranscriptEvidence(FinanceModel):
    symbol: str
    source: str
    license: str
    definition: str | None
    title: str | None
    call_date: date | None
    input_kind: Literal["text", "rows"]
    span_basis: str
    document_chars: int
    constructed_text: str | None  # Rows only: the text spans slice into.
    total_segments: int
    returned_segments: int
    segments: list[Segment]
    speakers: list[SpeakerIndex]
    sections: list[SectionIndex]
    search_query: str | None
    search_hits: list[SearchHit]
    promises: list[Promise]
    superseded_extracted_promises: int
    coverage: list[str]
    limitations: list[str]
    errors: dict[str, str]
    fetched_at: datetime | None

    def metadata(self) -> dict[str, Any]:
        unresolved = sum(1 for p in self.promises if p.verdict == "unresolved")
        return dict(
            sources=[self.source],
            data_quality="complete"
            if not self.limitations and not unresolved and not self.errors
            else "partial",
            cache_status="bypass",
        )


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

_HEADER_RE = re.compile(
    r"^\s{0,3}(?:#{1,6}\s*)?(prepared remarks|questions?\s*(?:and|&|-)\s*answers?"
    r"(?:\s+session)?|q\s*&\s*a|operator instructions)\s*:?\s*$",
    re.IGNORECASE,
)
_QNA_CUE = re.compile(
    r"(begin|open|start|move to|turn to)[^.]{0,60}question[- ]and[- ]answer"
    r"|question[- ]and[- ]answer session (will|is about to) (begin|start)",
    re.IGNORECASE,
)
_PREPARED_CUE = re.compile(r"prepared remarks", re.IGNORECASE)
_TS = r"\(?\[?(\d{1,2}:\d{2}(?::\d{2})?(?:\.\d+)?)\]?\)?"
# "Jane Doe -- Chief Executive Officer:" / "[00:12:34] Jane Doe, CEO:" /
# "Jane Doe [00:12:34]:" / "Operator:"
_TURN_RE = re.compile(
    r"^[ \t]{0,3}(?:" + _TS + r"[ \t]+)?"
    r"([A-Z][A-Za-z.'-]*(?:[ \t]+(?:[A-Z][A-Za-z.'-]*|de|van|von)){0,3}|Operator)"
    r"(?:[ \t]*--[ \t]*([^:\n]{1,80}?))?"
    r"(?:,[ \t]*([^:\n]{1,80}?))?"
    r"(?:[ \t]+" + _TS + r")?"
    r"[ \t]*:[ \t]?",
    re.MULTILINE,
)


def _timestamp_seconds(raw: str) -> float | None:
    parts = raw.split(":")
    try:
        values = [float(p) for p in parts]
    except ValueError:
        return None
    if len(values) == 2:
        minutes, seconds = values
        if seconds >= 60:
            return None
        return minutes * 60 + seconds
    if len(values) == 3:
        hours, minutes, seconds = values
        if minutes >= 60 or seconds >= 60:
            return None
        return hours * 3600 + minutes * 60 + seconds
    return None


def _parse_text(document: str) -> list[Segment]:
    # Section header lines and their spans.
    headers: list[tuple[int, int, Section]] = []
    offset = 0
    for line in document.splitlines(keepends=True):
        match = _HEADER_RE.match(line.rstrip("\r\n"))
        if match:
            key = " ".join(match.group(1).casefold().split())
            header_section: Section = _SECTIONS.get(key) or (
                "qna" if "answer" in key or "q" in key else "prepared_remarks"
            )
            headers.append((offset, offset + len(line), header_section))
        offset += len(line)

    turns: list[dict[str, Any]] = []
    for match in _TURN_RE.finditer(document):
        # A turn header must start a line (the regex anchors there) and the
        # name must not be a sentence fragment: reject single lowercase-led
        # or overly long names, already bounded by the pattern.
        name = match.group(2).strip()
        if name.casefold() in {"note", "source", "definition", "license", "date", "time"}:
            continue
        turns.append(
            dict(
                header_start=match.start(),
                body_start=match.end(),
                speaker=name,
                title=(match.group(3) or match.group(4) or "").strip() or None,
                timestamp=match.group(1) or match.group(5),
            )
        )

    raw_segments: list[dict[str, Any]] = []
    if not turns:
        body = document.strip()
        start = document.index(body)
        raw_segments.append(
            dict(
                speaker=None,
                title=None,
                timestamp=None,
                body_start=start,
                body_end=start + len(body),
                header_start=None,
                header_end=None,
            )
        )
    else:
        first = turns[0]["header_start"]
        preamble = document[:first]
        # Drop pure section-header lines from the preamble body.
        kept = [
            (s, e)
            for s, e in _line_spans(preamble)
            if not _HEADER_RE.match(document[s:e].rstrip("\r\n")) and document[s:e].strip()
        ]
        if kept:
            start, end = kept[0][0], kept[-1][1]
            text = document[start:end].strip()
            start = document.index(text, start, end)
            raw_segments.append(
                dict(
                    speaker=None,
                    title=None,
                    timestamp=None,
                    body_start=start,
                    body_end=start + len(text),
                    header_start=None,
                    header_end=None,
                )
            )
        for i, turn in enumerate(turns):
            end = turns[i + 1]["header_start"] if i + 1 < len(turns) else len(document)
            # A section header inside this turn's span ends the body there;
            # the next turn inherits the new section.
            for h_start, _h_end, _section in headers:
                if turn["body_start"] <= h_start < end:
                    end = h_start
                    break
            body = document[turn["body_start"] : end]
            text = body.strip()
            if text:
                start = turn["body_start"] + (len(body) - len(body.lstrip()))
                body_start, body_end = start, start + len(text)
            else:
                body_start = body_end = turn["body_start"]
            raw_segments.append(
                dict(
                    speaker=turn["speaker"],
                    title=turn["title"],
                    timestamp=turn["timestamp"],
                    body_start=body_start,
                    body_end=body_end,
                    header_start=turn["header_start"],
                    header_end=turn["body_start"],
                )
            )

    segments: list[Segment] = []
    section: Section = "unknown"
    header_idx = 0
    for i, raw in enumerate(raw_segments):
        anchor = raw["header_start"] if raw["header_start"] is not None else raw["body_start"]
        while header_idx < len(headers) and headers[header_idx][0] <= anchor:
            section = headers[header_idx][2]
            header_idx += 1
        seg_section = section
        if i == 0 and raw["speaker"] is None and section == "unknown":
            seg_section = "preamble"
        text = document[raw["body_start"] : raw["body_end"]]
        # Explicit in-text cues move following turns, not this one.
        segments.append(
            Segment(
                segment_id=i,
                section=seg_section,
                speaker=raw["speaker"],
                speaker_title=raw["title"],
                timestamp=raw["timestamp"],
                start_seconds=_timestamp_seconds(raw["timestamp"]) if raw["timestamp"] else None,
                span_start=raw["body_start"],
                span_end=raw["body_end"],
                header_span_start=raw["header_start"],
                header_span_end=raw["header_end"],
                text=text,
            )
        )
        if section == "unknown" and _PREPARED_CUE.search(text) and raw["speaker"]:
            # Operator introducing prepared remarks: next turns are prepared.
            section = "prepared_remarks"
        if _QNA_CUE.search(text):
            section = "qna"
    return segments


def _line_spans(text: str) -> list[tuple[int, int]]:
    spans, offset = [], 0
    for line in text.splitlines(keepends=True):
        spans.append((offset, offset + len(line)))
        offset += len(line)
    return spans


def _parse_rows(rows: list[TranscriptRow]) -> tuple[str, list[Segment]]:
    parts: list[str] = []
    segments: list[Segment] = []
    offset = 0
    for i, row in enumerate(rows):
        if row.section is not None and row.section.strip().casefold() not in _SECTIONS:
            raise InvalidArgumentError(
                f"Unknown section {row.section!r}; use one of {sorted(_SECTIONS)}."
            )
        section: Section = _SECTIONS[row.section.strip().casefold()] if row.section else "unknown"
        timestamp = row.timestamp
        seconds = row.start_seconds
        if timestamp is not None:
            parsed = _timestamp_seconds(timestamp.strip().strip("[]()"))
            if parsed is None:
                raise InvalidArgumentError(f"Unparseable timestamp {timestamp!r}.")
            if seconds is not None and abs(seconds - parsed) > 1.0:
                raise InvalidArgumentError("timestamp and start_seconds disagree.")
            seconds = parsed
        header = ""
        if timestamp is not None:
            header += f"[{timestamp}] "
        if row.speaker:
            header += row.speaker
            if row.speaker_title:
                header += f" -- {row.speaker_title}"
            header += ": "
        body = row.text.strip()
        chunk = header + body
        segments.append(
            Segment(
                segment_id=i,
                section=section,
                speaker=row.speaker,
                speaker_title=row.speaker_title,
                timestamp=timestamp,
                start_seconds=seconds,
                span_start=offset + len(header),
                span_end=offset + len(header) + len(body),
                header_span_start=offset if header else None,
                header_span_end=offset + len(header) if header else None,
                text=body,
            )
        )
        parts.append(chunk)
        offset += len(chunk) + 2  # "\n\n" join
    return "\n\n".join(parts), segments


# ---------------------------------------------------------------------------
# Promise extraction
# ---------------------------------------------------------------------------

_GUIDANCE_CUE = re.compile(
    r"\b(we|the company|management)\s+(now\s+|also\s+|continue\s+to\s+)?"
    r"(expect|anticipate|forecast|project|"
    r"guide|are\s+(raising|lowering|reaffirming|maintaining|updating|narrowing)|"
    r"continue\s+to\s+expect)\b"
    r"|\b(guidance|outlook)\b[^.]{0,40}\b(of|to|for|is|are|at)\b"
    r"|\b(raising|lowering|reaffirming|narrowing)\s+(our\s+)?(full[- ]year\s+)?guidance\b",
    re.IGNORECASE,
)
_METRICS: list[tuple[str, re.Pattern[str]]] = [
    ("eps", re.compile(r"\b(eps|earnings per share|diluted earnings)\b", re.I)),
    ("revenue", re.compile(r"\b(revenue|sales|net sales)\b", re.I)),
    ("gross_margin", re.compile(r"\bgross margin\b", re.I)),
    ("operating_margin", re.compile(r"\boperating margin\b", re.I)),
    ("operating_income", re.compile(r"\boperating (income|profit)\b", re.I)),
    ("capex", re.compile(r"\b(capex|capital expenditures?)\b", re.I)),
    ("free_cash_flow", re.compile(r"\bfree cash flow\b", re.I)),
    ("ebitda", re.compile(r"\bebitda\b", re.I)),
]
_SCALE = {"thousand": 1e3, "million": 1e6, "billion": 1e9, "trillion": 1e12}
_NUM = r"(-?\d{1,3}(?:,\d{3})+(?:\.\d+)?|-?\d+(?:\.\d+)?)"
_RANGE_RE = re.compile(
    r"(?:between\s+)?(\$)?\s*" + _NUM + r"\s*(thousand|million|billion|trillion)?\s*"
    r"(?:to|and|-|–|—)\s*(\$)?\s*" + _NUM + r"\s*(thousand|million|billion|trillion)?"
    r"\s*(%|percent)?",
    re.IGNORECASE,
)
_POINT_RE = re.compile(
    r"(at least|more than|over|approximately|about|around|roughly|of|to|at)?\s*"
    r"(\$)?\s*" + _NUM + r"\s*(thousand|million|billion|trillion)?\s*(%|percent)?",
    re.IGNORECASE,
)
_PERIOD_RE = re.compile(
    r"\b((?:fiscal\s+)?(?:full[- ]year|fy|q[1-4]|first quarter|second quarter|"
    r"third quarter|fourth quarter)\s*(?:20\d{2})?|20\d{2})\b",
    re.IGNORECASE,
)
# A decimal point between digits ("$10.5 billion") is not a sentence end.
_SENTENCE_RE = re.compile(r"(?:[^.!?]|\.(?=\d))+(?:[.!?]+|$)")


def _number(raw: str, scale: str | None) -> float:
    return float(raw.replace(",", "")) * (_SCALE[scale.casefold()] if scale else 1.0)


def _extract_promises(segments: list[Segment]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for segment in segments:
        if segment.section == "qna" and segment.speaker is None:
            continue
        for sentence in _SENTENCE_RE.finditer(segment.text):
            text = sentence.group(0).strip()
            if len(text) < 15 or not _GUIDANCE_CUE.search(text):
                continue
            metric = next((name for name, pat in _METRICS if pat.search(text)), None)
            period_match = _PERIOD_RE.search(text)
            period = " ".join(period_match.group(1).split()) if period_match else None
            span_start = (
                segment.span_start
                + sentence.start()
                + (len(sentence.group(0)) - len(sentence.group(0).lstrip()))
            )
            base: dict[str, Any] = dict(
                metric=metric,
                period_label=period,
                quote=text,
                span_start=span_start,
                segment_id=segment.segment_id,
                speaker=segment.speaker,
                section=segment.section,
            )
            base["span_end"] = span_start + len(text)
            range_match = _RANGE_RE.search(text)
            if range_match and (
                range_match.group(1)
                or range_match.group(4)
                or range_match.group(7)
                or range_match.group(3)
                or range_match.group(6)
            ):
                low = _number(range_match.group(2), range_match.group(3) or range_match.group(6))
                high = _number(range_match.group(5), range_match.group(6) or range_match.group(3))
                if low > high:
                    low, high = high, low
                unit = (
                    "percent" if range_match.group(7) else "USD/share" if metric == "eps" else "USD"
                )
                found.append(
                    {
                        **base,
                        "low": low,
                        "high": high,
                        "value": None,
                        "comparator": "range",
                        "unit": unit,
                        "basis": "guidance_cue_with_numeric_range",
                    }
                )
                continue
            # Point value: require a currency/percent/scale marker so bare
            # years and counts are never read as a promised amount.
            for point in _POINT_RE.finditer(text):
                if not (point.group(2) or point.group(4) or point.group(5)):
                    continue
                value = _number(point.group(3), point.group(4))
                if 1900 <= value <= 2100 and not point.group(2):
                    continue
                cue = (point.group(1) or "").casefold()
                comparator = "at_least" if cue in {"at least", "more than", "over"} else None
                unit = "percent" if point.group(5) else "USD/share" if metric == "eps" else "USD"
                found.append(
                    {
                        **base,
                        "low": None,
                        "high": None,
                        "value": value,
                        "comparator": comparator,
                        "unit": unit,
                        "basis": "guidance_cue_with_numeric_value",
                    }
                )
                break
    return found


# ---------------------------------------------------------------------------
# Verdicts
# ---------------------------------------------------------------------------


def _norm(value: str | None) -> str:
    return " ".join((value or "").casefold().split())


def _judge(
    promise: dict[str, Any],
    outcomes: list[CallerOutcome],
    call_date: date | None,
) -> dict[str, Any]:
    result: dict[str, Any] = dict(
        verdict="unresolved",
        verdict_reason="no_outcome_supplied",
        outcome_position=None,
        outcome_value=None,
        outcome_unit=None,
        outcome_source=None,
        outcome_definition=None,
        outcome_reported_at=None,
        alternative_outcomes=0,
        issues=[],
    )
    if promise["metric"] is None:
        result["verdict_reason"] = "promise_metric_not_named"
        return result
    matches = [
        o
        for o in outcomes
        if _norm(o.metric) == _norm(promise["metric"])
        and (
            (promise["period_end"] is not None and o.period_end == promise["period_end"])
            or (
                promise["period_label"] is not None
                and _norm(o.period_label) == _norm(promise["period_label"])
            )
            or (promise["period_end"] is None and promise["period_label"] is None)
        )
    ]
    if not matches:
        if any(_norm(o.metric) == _norm(promise["metric"]) for o in outcomes):
            result["verdict_reason"] = "no_outcome_for_promised_period"
        return result
    matches.sort(key=lambda o: o.reported_at or date.min)
    outcome = matches[-1]
    result.update(
        outcome_value=outcome.value,
        outcome_unit=outcome.unit,
        outcome_source=outcome.source,
        outcome_definition=outcome.definition,
        outcome_reported_at=outcome.reported_at,
        alternative_outcomes=len(matches) - 1,
    )
    if _norm(outcome.unit) != _norm(promise["unit"]):
        result["verdict_reason"] = "unit_mismatch_not_rescaled"
        return result
    if call_date and outcome.reported_at and outcome.reported_at < call_date:
        result["verdict_reason"] = "outcome_predates_transcript"
        return result
    value = outcome.value
    if promise["low"] is not None:
        low, high = promise["low"], promise["high"]
        position = "within" if low <= value <= high else "below" if value < low else "above"
        result.update(
            outcome_position=position,
            verdict="met" if position == "within" else "missed",
            verdict_reason=f"outcome_{position}_promised_range",
        )
        return result
    comparator, target = promise["comparator"], promise["value"]
    if comparator is None:
        result["verdict_reason"] = "comparator_not_stated"
        return result
    if comparator == "at_least":
        met = value >= target
        position = "within" if met else "below"
    elif comparator == "at_most":
        met = value <= target
        position = "within" if met else "above"
    else:  # around
        tolerance = promise["tolerance_pct"]
        if tolerance is None:
            result["verdict_reason"] = "tolerance_not_stated"
            return result
        band = abs(target) * tolerance / 100.0
        met = abs(value - target) <= band
        position = "within" if met else "below" if value < target else "above"
    result.update(
        outcome_position=position,
        verdict="met" if met else "missed",
        verdict_reason=f"outcome_{'satisfies' if met else 'fails'}_{comparator}",
    )
    return result


def build_transcript(
    client: OneFinanceClient,
    symbol: str,
    *,
    inputs: dict[str, Any] | None = None,
    query: str | None = None,
    speaker: str | None = None,
    section: str | None = None,
    no_cache: bool = False,
) -> TranscriptEvidence:
    symbol = normalize_symbol(symbol)
    if inputs is None:
        raise InvalidArgumentError(
            "Supply authorized transcript inputs (source, license and text or rows); "
            "no transcript source is fetched without authorization."
        )
    try:
        parsed = TranscriptInputs.model_validate(inputs)
    except ValidationError as exc:
        error = exc.errors(include_input=False, include_url=False)[0]
        path = ".".join(map(str, error["loc"])) or "inputs"
        raise InvalidArgumentError(f"Invalid {path}. {error['msg']}") from exc
    if parsed.symbol is not None and normalize_symbol(parsed.symbol) != symbol:
        raise InvalidArgumentError("Transcript inputs must match the requested symbol.")
    if query is not None and not query.strip():
        raise InvalidArgumentError("query must not be empty.")
    wanted_section: Section | None = None
    if section is not None:
        if section.strip().casefold() not in _SECTIONS:
            raise InvalidArgumentError(
                f"Unknown section {section!r}; use one of {sorted(_SECTIONS)}."
            )
        wanted_section = _SECTIONS[section.strip().casefold()]

    if parsed.text is not None:
        document = parsed.text
        if len(document) > MAX_CHARS:
            raise InvalidArgumentError(f"Transcript exceeds {MAX_CHARS} characters.")
        segments = _parse_text(document)
        constructed = None
        span_basis = "character offsets into the supplied text"
    else:
        assert parsed.rows is not None
        document, segments = _parse_rows(parsed.rows)
        if len(document) > MAX_CHARS:
            raise InvalidArgumentError(f"Transcript exceeds {MAX_CHARS} characters.")
        constructed = document
        span_basis = (
            "character offsets into constructed_text, built as "
            "'[timestamp] Speaker -- Title: text' chunks joined by blank lines"
        )

    # Caller promises, cited against the document.
    promise_dicts: list[dict[str, Any]] = []
    for caller in parsed.promises:
        if caller.span_start is not None and caller.span_end is not None:
            if caller.span_end > len(document):
                raise InvalidArgumentError("Promise span exceeds the transcript length.")
            quote = document[caller.span_start : caller.span_end]
            if caller.quote is not None and caller.quote.strip() != quote.strip():
                raise InvalidArgumentError("Promise quote does not match its span.")
            start, end = caller.span_start, caller.span_end
        else:
            assert caller.quote is not None
            start = document.find(caller.quote)
            if start < 0:
                raise InvalidArgumentError(
                    "Promise quote was not found verbatim in the transcript."
                )
            end = start + len(caller.quote)
            quote = caller.quote
        owner = next((s for s in segments if s.span_start <= start < s.span_end), None)
        promise_dicts.append(
            dict(
                origin="caller_annotated",
                metric=caller.metric,
                period_label=caller.period_label,
                period_end=caller.period_end,
                low=caller.low,
                high=caller.high,
                value=caller.value,
                comparator=caller.comparator or ("range" if caller.low is not None else None),
                tolerance_pct=caller.tolerance_pct,
                unit=caller.unit,
                quote=quote.strip(),
                span_start=start,
                span_end=end,
                segment_id=owner.segment_id if owner else None,
                speaker=owner.speaker if owner else None,
                section=owner.section if owner else None,
                extraction_basis=None,
                definition=caller.definition,
            )
        )

    superseded = 0
    if parsed.extract_promises:
        for extracted in _extract_promises(segments):
            if any(
                extracted["span_start"] < p["span_end"] and p["span_start"] < extracted["span_end"]
                for p in promise_dicts
            ):
                superseded += 1
                continue
            promise_dicts.append(
                dict(
                    origin="extracted_guidance_like",
                    metric=extracted["metric"],
                    period_label=extracted["period_label"],
                    period_end=None,
                    low=extracted["low"],
                    high=extracted["high"],
                    value=extracted["value"],
                    comparator=extracted["comparator"],
                    tolerance_pct=None,
                    unit=extracted["unit"],
                    quote=extracted["quote"],
                    span_start=extracted["span_start"],
                    span_end=extracted["span_end"],
                    segment_id=extracted["segment_id"],
                    speaker=extracted["speaker"],
                    section=extracted["section"],
                    extraction_basis=extracted["basis"],
                    definition=None,
                )
            )
    promise_dicts.sort(key=lambda p: p["span_start"])

    outcomes = list(parsed.outcomes)
    errors: dict[str, str] = {}
    fetched_at: datetime | None = None
    provider_issues: dict[int, list[str]] = {}
    if parsed.use_provider_outcomes:
        try:
            records = client.get_earnings(symbol, no_cache=no_cache)
        except FinanceError as exc:
            errors["provider_outcomes"] = exc.effective_code
            records = []
        stamps = [r.fetched_at for r in records]
        fetched_at = min(stamps) if stamps else None
        for index, promise in enumerate(promise_dicts):
            if promise["period_end"] is None or promise["metric"] not in (
                "revenue",
                "eps",
            ):
                continue
            for record in records:
                if record.fiscal_date != promise["period_end"]:
                    continue
                value = (
                    record.revenue_actual if promise["metric"] == "revenue" else record.eps_actual
                )
                if value is None:
                    continue
                outcomes.append(
                    CallerOutcome(
                        metric=promise["metric"],
                        period_end=promise["period_end"],
                        value=value,
                        unit=promise["unit"] or "USD",
                        source=record.source,
                        definition="provider earnings actual for the fiscal period "
                        "end; the provider states no unit, compared as reported",
                        reported_at=record.report_date,
                    )
                )
                provider_issues.setdefault(index, []).append("provider_unit_unstated")
                break

    promises = []
    for index, promise in enumerate(promise_dicts):
        judged = _judge(promise, outcomes, parsed.call_date)
        judged["issues"] = (
            provider_issues.get(index, []) if judged["outcome_value"] is not None else []
        )
        promises.append(Promise(**promise, **judged))

    # Indexes over the full document, regardless of segment filters.
    speaker_map: dict[str | None, list[Segment]] = {}
    for segment in segments:
        speaker_map.setdefault(segment.speaker, []).append(segment)
    speakers = [
        SpeakerIndex(
            speaker=name,
            titles=sorted({s.speaker_title for s in group if s.speaker_title}),
            turns=len(group),
            characters=sum(len(s.text) for s in group),
            sections=sorted({s.section for s in group}),
            first_segment_id=group[0].segment_id,
            last_segment_id=group[-1].segment_id,
        )
        for name, group in sorted(speaker_map.items(), key=lambda kv: kv[1][0].segment_id)
    ]
    section_order: list[Section] = [
        "preamble",
        "operator_instructions",
        "prepared_remarks",
        "qna",
        "unknown",
    ]
    sections = []
    for name in section_order:
        group = [s for s in segments if s.section == name]
        if not group:
            continue
        sections.append(
            SectionIndex(
                section=name,
                turns=len(group),
                characters=sum(len(s.text) for s in group),
                speakers=sorted({s.speaker for s in group if s.speaker}),
                first_segment_id=group[0].segment_id,
                last_segment_id=group[-1].segment_id,
            )
        )

    hits: list[SearchHit] = []
    if query is not None:
        needle = query.strip().casefold()
        for segment in segments:
            haystack = segment.text.casefold()
            at = haystack.find(needle)
            while at >= 0:
                start = segment.span_start + at
                excerpt_start = max(segment.span_start, start - 60)
                excerpt_end = min(segment.span_end, start + len(needle) + 60)
                hits.append(
                    SearchHit(
                        segment_id=segment.segment_id,
                        section=segment.section,
                        speaker=segment.speaker,
                        span_start=start,
                        span_end=start + len(needle),
                        excerpt=document[excerpt_start:excerpt_end].strip(),
                    )
                )
                at = haystack.find(needle, at + len(needle))

    returned = [
        s
        for s in segments
        if (speaker is None or _norm(s.speaker) == _norm(speaker))
        and (wanted_section is None or s.section == wanted_section)
    ]

    coverage = [
        f"{len(segments)} speaker turns indexed from caller-authorized "
        f"{'text' if parsed.text is not None else 'rows'}; no transcript was fetched",
        "sections present: " + ", ".join(s.section for s in sections),
    ]
    limitations: list[str] = []
    stamped = sum(1 for s in segments if s.start_seconds is not None)
    if stamped == 0:
        limitations.append(
            "no timestamps in the supplied transcript; start_seconds is null, not interpolated"
        )
    elif stamped < len(segments):
        limitations.append(f"timestamps on {stamped} of {len(segments)} turns; the rest are null")
    if any(s.section == "unknown" for s in segments):
        limitations.append(
            "some turns precede any prepared-remarks/Q&A marker and stay section=unknown"
        )
    if any(s.speaker is None for s in segments):
        limitations.append("some turns name no speaker; speaker is null, not guessed")
    if not promises:
        limitations.append("no caller-annotated or explicit guidance-like promises found")
    elif any(p.verdict == "unresolved" for p in promises):
        limitations.append(
            "unresolved promises lack a matching outcome, unit or comparator; see verdict_reason"
        )

    return TranscriptEvidence(
        symbol=symbol,
        source=parsed.source,
        license=parsed.license,
        definition=parsed.definition,
        title=parsed.title,
        call_date=parsed.call_date,
        input_kind="text" if parsed.text is not None else "rows",
        span_basis=span_basis,
        document_chars=len(document),
        constructed_text=constructed,
        total_segments=len(segments),
        returned_segments=len(returned),
        segments=returned,
        speakers=speakers,
        sections=sections,
        search_query=query.strip() if query else None,
        search_hits=hits,
        promises=promises,
        superseded_extracted_promises=superseded,
        coverage=coverage,
        limitations=limitations,
        errors=errors,
        fetched_at=fetched_at,
    )
