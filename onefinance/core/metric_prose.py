"""Dated operating metrics reported in sentences, in the issuer's display units."""

from __future__ import annotations

import re
from datetime import date

from onefinance.core.filing_grid import column_period
from onefinance.core.models import FinanceModel


class RecognitionWindow(FinanceModel):
    window: str
    percent: float
    approximate: bool


class MetricCellRef(FinanceModel):
    table: int
    row: int
    column: int


class NarrativeValue(FinanceModel):
    subject: str
    scope: str
    as_of: date
    amount: float
    reported_number: str
    unit: str
    approximate: bool
    yoy_change_pct: float | None
    expected_recognition: list[RecognitionWindow]
    start: int
    end: int
    text: str
    duplicate_of: int | None = None
    table_match: MetricCellRef | None = None


BALANCE_KEYS = {"arr", "rpo", "backlog"}
DATE_PATTERN = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|"
    r"Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.? \d{1,2},? 20\d\d"
)
_NUM = r"(?:\d{1,3}(?:,\d{3}){1,6}|\d{1,20})(?:\.\d+)?"
_PERCENT = r"(?:%| percent\b)"
_RPO = r"(?:remaining performance obligations?|RPO)"
_FORECAST = re.compile(
    r"(?:, with a weighted average duration of (?:approximately )?\d+(?:\.\d+)? years?)?"
    r"(?P<link>, of which we expect(?: to recognize)? |"
    r"\. (?:We expect|The Company expects) to recognize )",
    re.I,
)
_WINDOW = re.compile(
    rf"(?P<approx>approximately |about )?(?P<pct>\d+(?:\.\d+)?){_PERCENT}"
    rf"(?: (?:to be recognized )?as revenues?| of the {_RPO})?"
    r" (?P<window>(?:over|in|within) (?:the )?(?:next )?(?:\d+|twelve) months?"
    rf"(?: (?:ending|following) {DATE_PATTERN})?|over the subsequent month \d+ to month \d+"
    r"|between \d+ (?:to|and) \d+ months)\b",
    re.I,
)
_NEXT = re.compile(r", (?:and )?| and ")
_BOTH = re.compile(
    rf"(?P<approx>approximately |about )?(?P<pct>\d+(?:\.\d+)?){_PERCENT}"
    rf" of both our total company {_RPO}(?: revenue)? and commercial {_RPO}(?: revenue)?"
    r" (?P<window>over the next (?:\d+|twelve) months)\b",
    re.I,
)


def _recognition(
    text: str, end: int, scope: str, as_of: date
) -> tuple[list[RecognitionWindow], int, bool]:
    """Require a continuation of this balance, not just a nearby percentage."""
    prefix = _FORECAST.match(text, end)
    if not prefix:
        return [], end, False
    both = _BOTH.match(text, prefix.end())
    if both and scope != "commercial":
        return [], end, False
    windows: list[RecognitionWindow] = []
    stop = end
    match = both or _WINDOW.match(text, prefix.end())
    if (
        match
        and not both
        and prefix["link"].startswith(".")
        and (scope != "company" or " of the " not in match[0].lower())
    ):
        return [], end, False
    while match:
        pct = float(match["pct"])
        if pct > 100 or sum(w.percent for w in windows) + pct > 100:
            return [], end, False
        window = match["window"]
        if re.search(r"\b(?:ending|following)\b", window, re.I):
            anchor = column_period(window)[1]
            if not anchor or (
                anchor != as_of if "following" in window.lower() else anchor <= as_of
            ):
                return [], end, False
        windows.append(
            RecognitionWindow(window=window, percent=pct, approximate=bool(match["approx"]))
        )
        stop = match.end()
        separator = _NEXT.match(text, stop)
        match = _WINDOW.match(text, separator.end()) if separator and not both else None
    return (windows, stop, bool(both)) if windows else ([], end, False)


def _pattern(metric: str) -> re.Pattern[str]:
    # A subject must start a statement or a labelled bullet. Do not lift a
    # balance out of a forecast, a subsidiary qualifier or a comparison.
    return re.compile(
        rf"(?:^|(?<=[.!?•\n])|(?<=\(\d\))) *(?:(?:{metric}): )?(?P<start>"
        rf"(?:As of (?P<before>{DATE_PATTERN}),? )?"
        r"(?P<subject>(?:our |the )?(?:aggregate amount of the transaction price allocated to "
        r"|revenue allocated to )?(?P<scope>total company |total |commercial |current )?"
        rf"(?:{metric})(?P<commercial> related to the commercial portion of revenue)?)"
        r"(?:, which (?:includes?|represents?) [^.;\n\d$%]{1,170},)?"
        rf"(?: as of (?P<middle>{DATE_PATTERN}),?)? "
        rf"(?:(?:was|were|totaled|stood at)|(?P<move>increased|decreased) "
        rf"(?P<growth>{_NUM}){_PERCENT} year-over-year and (?P<trend>grew|rose|fell|declined) to) "
        rf"(?P<approx>approximately |about )?"
        rf"(?:(?P<currency>US\$|\$|USD |€|£) *(?P<money>{_NUM}) "
        rf"(?P<scale>thousand|million|billion|trillion)\b|(?P<rate>{_NUM}){_PERCENT})"
        rf"(?: as of (?P<after>{DATE_PATTERN}))?"
        rf"(?:, (?:an? )?(?P<change>increase|decrease) of (?P<delta>{_NUM})"
        rf"{_PERCENT} year-over-year)?"
        r")(?=$|[.;\n]|, )(?!, (?:respectively|excluding|for the|on a pro forma))",
        re.I,
    )


def balance_scope(label: str | None) -> str:
    scope = (label or "company").lower().strip()
    return "company" if scope in {"total", "total company"} else scope


def _comparatives(text: str, metric: str) -> list[NarrativeValue]:
    """Require two ordered balances and an explicit shared calendar date."""
    pattern = re.compile(
        rf"(?:^|(?<=[.!?•\n])) *(?P<start>(?P<subject>(?:our |the )?"
        rf"(?P<scope>total company |total |current |commercial )?(?:{metric})) were "
        rf"(?P<currency>US\$|\$|USD |€|£) *(?P<first>{_NUM}) "
        rf"(?P<scale>thousand|million|billion|trillion) and "
        rf"(?P=currency) *(?P<second>{_NUM}) (?P=scale) as of "
        rf"(?P<date>{DATE_PATTERN}) and (?P<year>20\d\d), respectively)(?=$|[.;\n])",
        re.I,
    )
    values = []
    for m in pattern.finditer(text):
        first = column_period(m["date"])[1]
        second = column_period(m["date"][:-4] + m["year"])[1]
        if not first or not second or first == second:
            continue
        start, end = m.span("start")
        for as_of, number in ((first, m["first"]), (second, m["second"])):
            values.append(
                NarrativeValue(
                    subject=m["subject"],
                    scope=balance_scope(m["scope"]),
                    as_of=as_of,
                    reported_number=number,
                    amount=float(number.replace(",", "")),
                    unit=f"{m['currency'].strip()} {m['scale'].lower()}",
                    approximate=False,
                    yoy_change_pct=None,
                    expected_recognition=[],
                    start=start,
                    end=end,
                    text=text[start:end],
                )
            )
    return values


def narrative_values(text: str, key: str, metric: str) -> list[NarrativeValue]:
    result: list[NarrativeValue] = []
    for m in _pattern(metric).finditer(text):
        dates = [d for d in (m["before"], m["middle"], m["after"]) if d]
        if len(dates) != 1 or not (as_of := column_period(dates[0])[1]):
            continue
        if (m["scope"] and m["commercial"]) or (m["move"] and m["change"]):
            continue
        if m["move"] and (m["move"].lower() == "increased") != (
            m["trend"].lower() in {"grew", "rose"}
        ):
            continue
        if m["rate"] and key in {"rpo", "arr", "backlog", "merchandise_volume", "payment_volume"}:
            continue
        if m["money"] and key in {
            "retention",
            "net_interest_margin",
            "net_interest_yield",
            "net_charge_off_rate",
            "deliveries",
        }:
            continue
        scope = "commercial" if m["commercial"] else balance_scope(m["scope"])
        if key != "rpo" and (m["commercial"] or "allocated to" in m["subject"].lower()):
            continue
        start, end = m.span("start")
        windows: list[RecognitionWindow] = []
        if key == "rpo":
            windows, end, both = _recognition(text, end, scope, as_of)
            if both and result:
                prior = result[-1]
                if (
                    prior.scope == "company"
                    and prior.as_of == as_of
                    and text[prior.end : start] == ". "
                ):
                    result[-1] = prior.model_copy(
                        update={
                            "expected_recognition": windows,
                            "end": end,
                            "text": text[prior.start : end],
                        }
                    )
        growth = m["growth"] or m["delta"]
        change = None
        if growth:
            sign = -1 if (m["move"] or m["change"]).lower().startswith("decreas") else 1
            change = sign * float(growth.replace(",", ""))
        result.append(
            NarrativeValue(
                subject=m["subject"],
                scope=scope,
                as_of=as_of,
                reported_number=m["money"] or m["rate"],
                amount=float((m["money"] or m["rate"]).replace(",", "")),
                unit=f"{m['currency'].strip()} {m['scale'].lower()}" if m["money"] else "%",
                approximate=bool(m["approx"]),
                yoy_change_pct=change,
                expected_recognition=windows,
                start=start,
                end=end,
                text=text[start:end],
            )
        )
    if key in BALANCE_KEYS:
        result.extend(_comparatives(text, metric))
        result.sort(key=lambda value: value.start)
    return result
