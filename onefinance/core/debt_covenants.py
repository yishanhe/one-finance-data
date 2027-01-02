"""Cited leverage and coverage tests expressed as multiples in a filing."""

from __future__ import annotations

import re
from datetime import date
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


def covenant_tests(text: str, period_end: date | None) -> list[CovenantTest]:
    """Never substitute a computed financial ratio for the issuer's own test."""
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
        limits = list(_LIMIT.finditer(sentence))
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
