"""Filing-local contractual payments, debt terms and illustrative rate sensitivity."""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import date

from pydantic import ConfigDict

from onefinance.core.debt_covenants import (
    CovenantScheduleEntry,
    CovenantTest,
    covenant_schedule,
    covenant_tests,
)
from onefinance.core.filing_grid import Cell, Grid, cell_amount, column_period, grids, inline_amount
from onefinance.core.models import FinanceModel, SecFiling, SecFilingDocument

_BUCKETS = (
    "InNextTwelveMonths",
    "InYearTwo",
    "InYearThree",
    "InYearFour",
    "InYearFive",
    "AfterYearFive",
)
_PRINCIPAL = {"LongTermDebtMaturitiesRepaymentsOfPrincipal" + k: i for i, k in enumerate(_BUCKETS)}
_SERVICE = {
    "LongTermDebtPrincipalAndInterestPayments" + k: i
    for i, k in enumerate(
        ("YearOne", "YearTwo", "YearThree", "YearFour", "YearFive", "AfterYearFive")
    )
}
_BALANCES = {
    "CashAndCashEquivalentsAtCarryingValue": "cash",
    "LongTermDebt": "long_term_debt",
    "LongTermDebtCurrent": "current_portion",
    "LongTermDebtNoncurrent": "noncurrent_portion",
    "ConvertibleDebtCurrent": "convertible_current",
    "ConvertibleDebtNoncurrent": "convertible_noncurrent",
    "LineOfCreditFacilityMaximumBorrowingCapacity": "credit_limit",
    "LineOfCreditFacilityRemainingBorrowingCapacity": "unused_credit",
    "LineOfCredit": "credit_used",
}
_FLOWS = {
    "OperatingIncomeLoss": "operating_income",
    "InterestExpense": "interest_expense",
    "InterestExpenseNonoperating": "interest_expense_nonoperating",
    "InterestPaidNet": "cash_interest_excluding_capitalized",
    "InterestPaid": "cash_interest_paid",
}
_TERMS = {
    "revolver": r"\brevolving (?:credit |loan )?(?:facility|agreement|commitments?)|\brevolver\b",
    "covenant": r"\b(?:financial |restrictive |debt )?covenants?\b",
    "conversion": r"\bconvertible notes? conversion\b|"
    r"\bconversion of (?:our |the )?convertible notes?\b",
    "convertible_valuation": r"convertible notes? (?:are|were) (?:recognized|measured|recorded) at",
    "note_principal": r"(?:rollover|convertible) notes?[^.]{0,85}principal (?:balance|amount)",
    "floating_rate": r"\b(?:floating|variable)[ -]rate (?:debt|borrowings|notes|loans)\b",
    "rate_swap": r"\b(?:interest[ -]rate|cross[ -]currency|pay[ -](?:floating|fixed)) swaps?\b",
    "rate_reset": r"\b(?:resets? (?:daily|monthly|quarterly|semiannually)|"
    r"interest rate (?:floor|cap)s?)\b",
}
_USD_EQUIVALENT = re.compile(r"\b(?:USD|U\.?S\.? dollars?)\s+equivalent\b", re.I)
_PAY = re.compile(r"\bpay[ -](fixed|floating|variable)\b", re.I)


class DebtFact(FinanceModel):
    value: float
    tag: str
    context: str
    fact_id: str | None
    start: date | None
    table: int | None
    row: int | None
    column: int | None
    label: str | None
    headers: list[str]
    dimensions: list[str]


class ForeignFace(FinanceModel):
    currency: str
    face: DebtFact
    usd_equivalent: DebtFact | None
    implied_usd_per_unit: float | None


class SwapExposure(FinanceModel):
    direction: str
    scope: str
    contractual_rate_type: str
    notional: DebtFact
    borrowing: DebtFact
    floating_face_after_swap: float | None


class Maturity(FinanceModel):
    bucket: str
    year_label: int | None
    principal: DebtFact | None
    principal_and_interest: DebtFact | None
    implied_interest: float | None
    annual_refinancing_interest_change: float | None


class DebtInstrument(FinanceModel):
    carrying_amount: DebtFact
    rate_type: str
    stated_rates_pct: list[float]
    effective_rates_pct: list[float]
    maturity_labels: list[str]
    convertible: bool | None


class RateMix(FinanceModel):
    table: int
    fixed: float | None
    floating: float | None
    unclassified: float | None
    floating_annual_interest_change_proxy: float | None


class OfferingBalance(FinanceModel):
    as_of: date
    table: int
    row: int
    actual_column: int
    pro_forma_column: int
    actual: float
    pro_forma: float
    pro_forma_change: float
    scale_label: str


class ConversionShares(FinanceModel):
    as_of: date
    table: int
    row: int
    column: int
    security: str
    shares: int


class FacilityExposure(FinanceModel):
    """One dimensional credit facility, verified on its own terms."""

    dimensions: list[str]
    label: str | None
    limit: DebtFact | None
    used: DebtFact | None
    unused: DebtFact | None
    residual: float | None
    status: str


class GrossExposure(FinanceModel):
    """Facility totals only when facilities provably do not overlap.

    Totals stay null when dimension sets overlap (one facility inside
    another), when a component is missing or conflicting, or when no
    dimensional facility is reported. Overlapping facilities are never
    combined into a gross figure.
    """

    facilities: list[FacilityExposure]
    overlapping: bool
    total_limit: float | None
    total_used: float | None
    total_unused: float | None
    status: str


class ResetTerms(FinanceModel):
    """Cited reset schedule, floor and cap for a contract or a hedge."""

    kind: str
    benchmark: str | None
    reset_frequency: str | None
    floor_pct: float | None
    cap_pct: float | None
    start: int
    end: int
    text: str


class ResetReconciliation(FinanceModel):
    """Contract versus hedge reset terms; mismatches stay visible."""

    contract: list[ResetTerms]
    hedge: list[ResetTerms]
    status: str
    mismatches: list[str]


class DebtPassage(FinanceModel):
    model_config = ConfigDict(str_strip_whitespace=False)
    topic: str
    start: int
    end: int
    text: str


class DebtReport(FinanceModel):
    accession: str
    period_end: date | None
    basis: str
    currency: str
    shock_bps: float
    maturities: list[Maturity]
    scheduled_principal: float | None
    schedule_total: DebtFact | None
    principal_residual: float | None
    balances: dict[str, DebtFact]
    flows: dict[str, DebtFact]
    facilities: list[DebtFact]
    instruments: list[DebtInstrument]
    face_amounts: list[DebtFact]
    foreign_face_amounts: list[ForeignFace]
    swap_exposures: list[SwapExposure]
    covenant_tests: list[CovenantTest]
    covenant_schedule: list[CovenantScheduleEntry]
    gross_exposure: GrossExposure
    reset_reconciliation: ResetReconciliation
    rate_mix: list[RateMix]
    cash_to_next_principal: float | None
    operating_interest_coverage: float | None
    convertible_note_offering: list[OfferingBalance]
    pro_forma_conversion_shares: list[ConversionShares]
    passages: list[DebtPassage]
    issues: list[str]


def _offering(grid: Grid) -> list[OfferingBalance]:
    # Capitalization tables often include a third "pro forma as adjusted"
    # column that also incorporates offering proceeds. Never use that column.
    output = []
    for row in grid.rows:
        if not row or not re.fullmatch(r"convertible notes(?: payable)?", row[0].text, re.I):
            continue
        columns: dict[str, list[tuple[int, float]]] = defaultdict(list)
        for c in row[1:]:
            headers = grid.headings(c.row, c.column)
            basis = next(
                (
                    h.lower().replace(" ", "")
                    for h in headers
                    if re.fullmatch("actual|pro *forma", h, re.I)
                ),
                None,
            )
            if not basis or any("adjusted" in h.lower() for h in headers):
                continue
            value = cell_amount(row, c.column)
            if value is not None and value >= 0:
                columns[basis].append((c.column, value))
        if len(columns["actual"]) != 1 or len(columns["proforma"]) != 1:
            continue
        labels = [grid.title, *(c.text for cells in grid.rows[: row[0].row] for c in cells)]
        scales = [
            s for s in labels if re.search(r"\bin (?:thousands|millions|billions)\b", s, re.I)
        ]
        dates = {d for s in labels if (d := column_period(s)[1])}
        if len(dates) != 1 or len(scales) != 1 or not any("$" in c.text for c in row):
            continue
        if re.search(
            r"(?:CAD|HKD|AUD|C\$|A\$|HK\$|Canadian|Australian)",
            " ".join([*labels, *(c.text for c in row)]),
            re.I,
        ):
            continue
        scale = next(
            10**n
            for n, unit in ((3, "thousands"), (6, "millions"), (9, "billions"))
            if "in " + unit in scales[0].lower()
        )
        (a, x), (p, y) = columns["actual"][0], columns["proforma"][0]
        output.append(
            OfferingBalance(
                as_of=dates.pop(),
                table=grid.number,
                row=row[0].row,
                actual_column=a,
                pro_forma_column=p,
                actual=x * scale,
                pro_forma=y * scale,
                pro_forma_change=y * scale - x * scale,
                scale_label=scales[0],
            )
        )
    return output


def _conversion_shares(grid: Grid) -> list[ConversionShares]:
    # Only outstanding-share columns in an explicit pro forma adjustment section.
    output = []
    pro_forma = False
    for row in grid.rows:
        if not row:
            continue
        if len(row) == 1:
            pro_forma = bool(re.fullmatch(r"pro *forma adjustments:?", row[0].text, re.I))
        if not pro_forma or not re.fullmatch(r"convertible notes? conversion", row[0].text, re.I):
            continue
        if any(
            re.search(r"\bin (?:thousands|millions|billions)\b", label, re.I)
            for label in [grid.title, *(c.text for cells in grid.rows[: row[0].row] for c in cells)]
        ):
            continue
        for cell in row[1:]:
            headers = grid.headings(cell.row, cell.column)
            dates = {d for h in headers if (d := column_period(h)[1])}
            securities = [h for h in headers if re.search(r"common stock \(outstanding\)", h, re.I)]
            if (
                len(dates) != 1
                or len(securities) != 1
                or not re.fullmatch(r"(?:[0-9]{1,3}(?:,[0-9]{3}){1,5}|[0-9]{1,18})", cell.text)
            ):
                continue
            output.append(
                ConversionShares(
                    as_of=dates.pop(),
                    table=grid.number,
                    row=cell.row,
                    column=cell.column,
                    security=securities[0],
                    shares=int(cell.text.replace(",", "")),
                )
            )
    return output


def _passages(text: str) -> list[DebtPassage]:
    results = []
    for topic, pattern in _TERMS.items():
        end = 0
        count = 0
        for match in re.finditer(pattern, text, re.I):
            if match.start() < end:
                continue
            start, end = max(0, match.start() - 120), min(len(text), match.end() + 300)
            results.append(DebtPassage(topic=topic, start=start, end=end, text=text[start:end]))
            count += 1
            if count == 3:
                break
    return results


def _rate_type(terms: str) -> str:
    fixed = bool(re.search("fixed[ -]?rate", terms, re.I))
    floating = bool(re.search(r"floating|variable[ -]?rate|\bSOFR\b", terms, re.I))
    return "unknown" if floating == fixed else "floating" if floating else "fixed"


def _instrument(carrying: DebtFact, cells: list[Cell], end: date, grid: Grid) -> DebtInstrument:
    stated = set()
    effective = set()
    maturities = []
    label = carrying.label or ""
    for cell in cells:
        if re.search(r"\b20\d\d\b", cell.text) and any(
            re.fullmatch(r"maturit(?:y|ies)(?:\s*\(calendar year\))?", h, re.I)
            for h in grid.headings(cell.row, cell.column)
        ):
            maturities.append(cell.text)
        for raw in cell.facts:
            if (raw.get("instant") or raw.get("enddate")) != end.isoformat():
                continue
            dimensions = {v for k, v in raw.items() if k.startswith("dimension:")}
            if not set(carrying.dimensions) <= dimensions:
                continue
            tag = raw.get("name", "")
            if tag.split(":")[-1].startswith("DebtInstrumentMaturity"):
                maturities.append(cell.text)
            if raw.get("unit") != "xbrli:pure":
                continue
            value = inline_amount(raw)
            if value is None:
                continue
            if tag == "us-gaap:DebtInstrumentInterestRateStatedPercentage":
                stated.add(round(value * 100, 8))
            if tag == "us-gaap:DebtInstrumentInterestRateEffectivePercentage":
                effective.add(round(value * 100, 8))
    if not maturities and (
        due := re.search(r"\bdue\s+(?:[A-Za-z]+\s+(?:\d+,?\s+)?)?20\d\d\b", label, re.I)
    ):
        maturities.append(due[0])
    terms = " ".join([label, *carrying.dimensions])
    return DebtInstrument(
        carrying_amount=carrying,
        rate_type=_rate_type(terms),
        stated_rates_pct=sorted(stated),
        effective_rates_pct=sorted(effective),
        maturity_labels=list(dict.fromkeys(maturities)),
        convertible=True if re.search("convertible", terms, re.I) else None,
    )


def _foreign_faces(
    foreign: list[tuple[str, DebtFact]], equivalents: list[DebtFact], issues: list[str]
) -> list[ForeignFace]:
    output = []
    for currency, face in foreign:
        matching = [
            usd
            for usd in equivalents
            if face.table is not None
            and (usd.table, usd.row, usd.context) == (face.table, face.row, face.context)
        ]
        # A shared row may contain several currencies and a combined dollar total.
        unique = sum((f.table, f.row) == (face.table, face.row) for _, f in foreign) == 1
        equivalent = matching[0] if unique and len(matching) == 1 else None
        if not equivalent:
            issues.append("foreign_face_without_usd_equivalent")
        output.append(
            ForeignFace(
                currency=currency,
                face=face,
                usd_equivalent=equivalent,
                implied_usd_per_unit=equivalent.value / face.value
                if equivalent and face.value > 0
                else None,
            )
        )
    return output


def _swap_exposures(
    swaps: list[DebtFact], borrowings: list[DebtFact], issues: list[str]
) -> list[SwapExposure]:
    """Match within one filing row. A carrying value cannot establish unswapped principal."""
    output = []
    for swap in swaps:
        headers = " ".join(swap.headers)
        directions = {
            "fixed" if s.lower() == "fixed" else "floating" for s in _PAY.findall(headers)
        }
        matches = [
            debt
            for debt in borrowings
            if (debt.table, debt.row, debt.context) == (swap.table, swap.row, swap.context)
        ]
        if len(directions) != 1 or len(matches) != 1 or not re.search(r"\bswaps?\b", headers, re.I):
            issues.append("unmatched_swap_scope_or_direction")
            continue
        debt = matches[0]
        direction = directions.pop()
        rate = _rate_type(" ".join([debt.label or "", *debt.dimensions]))
        floating = None
        if (
            debt.tag == "us-gaap:DebtInstrumentFaceAmount"
            and debt.dimensions
            and re.search(
                r"outstanding (?:principal|face)|principal outstanding",
                " ".join(debt.headers),
                re.I,
            )
            and 0 <= swap.value <= debt.value
            and not re.search(r"cross[ -]?currency", headers + " " + swap.tag, re.I)
            and sum(s.table == swap.table and s.row == swap.row for s in swaps) == 1
        ):
            if (
                direction == "floating"
                and rate == "fixed"
                and re.search(r"receive[ -]fixed\b", headers, re.I)
            ):
                floating = swap.value
            if (
                direction == "fixed"
                and rate == "floating"
                and re.search(r"receive[ -](?:floating|variable)\b", headers, re.I)
            ):
                floating = debt.value - swap.value
        if floating is None:
            issues.append("post_swap_principal_unverified")
        scope = "consolidated"
        if debt.dimensions:
            scope = "parent" if "srt:ParentCompanyMember" in debt.dimensions else "dimensional"
        output.append(
            SwapExposure(
                direction="pay_" + direction,
                scope=scope,
                contractual_rate_type=rate,
                notional=swap,
                borrowing=debt,
                floating_face_after_swap=floating,
            )
        )
    if len({s.scope for s in output}) > 1:
        issues.append("non_additive_swap_scopes")
    return output


def _mix(rows: list[DebtInstrument], shock: float, issues: list[str]) -> list[RateMix]:
    by_table: dict[int, list[DebtInstrument]] = defaultdict(list)
    for row in rows:
        table = row.carrying_amount.table
        assert table is not None
        by_table[table].append(row)
    output = []
    for table, group in by_table.items():
        dimensions = [frozenset(r.carrying_amount.dimensions) for r in group]
        if any(
            a <= b for i, a in enumerate(dimensions) for j, b in enumerate(dimensions) if i != j
        ):
            issues.append(f"overlapping_instruments:{table}")
            continue
        amounts: dict[str, float] = defaultdict(float)
        for r in group:
            amounts[r.rate_type] += r.carrying_amount.value
        floating = amounts.get("floating")
        output.append(
            RateMix(
                table=table,
                fixed=amounts.get("fixed"),
                floating=floating,
                unclassified=amounts.get("unknown"),
                floating_annual_interest_change_proxy=floating * shock / 10000
                if floating is not None
                else None,
            )
        )
    return output


def _unique(facts: list[DebtFact], key: str, issues: list[str]) -> DebtFact | None:
    if not facts:
        return None
    if len({f.value for f in facts}) != 1:
        issues.append("conflict:" + key)
        return None
    return facts[0]


def _coverage(
    flows: dict[str, list[DebtFact]], issues: list[str]
) -> tuple[dict[str, DebtFact], float | None]:
    # A 10-Q can show quarterly and cumulative amounts ending on the same date.
    # Retain the longest current fiscal interval for each flow. Never divide across spans.
    reported = {}
    for key, group in flows.items():
        first = min(f.start for f in group if f.start is not None)
        if choice := _unique([f for f in group if f.start == first], key, issues):
            reported[key] = choice
    income = reported.get("operating_income")
    expense = reported.get("interest_expense_nonoperating") or reported.get("interest_expense")
    coverage = None
    if income and expense and income.start == expense.start:
        if expense.value > 0 or (
            expense.value < 0 and (expense.label or "").lower() == "interest expense"
        ):
            coverage = income.value / abs(expense.value)
        else:
            issues.append("unusable_interest_expense")
    elif income and expense:
        issues.append("interest_period_mismatch")
    return reported, coverage


def _schedule(
    principal: dict[int, list[DebtFact]],
    service: dict[int, list[DebtFact]],
    schedule_total: DebtFact | None,
    shock: float,
    issues: list[str],
) -> tuple[list[Maturity], float | None, float | None]:
    maturities = []
    for number in sorted(set(principal) | set(service)):
        bucket = _BUCKETS[number]
        p = _unique(principal.get(number, []), bucket, issues)
        s = _unique(service.get(number, []), "service:" + bucket, issues)
        interest = None
        if p and s and p.table == s.table and p.table is not None:
            if s.value >= p.value:
                interest = s.value - p.value
            else:
                issues.append("service_below_principal:" + bucket)
        years = {
            int(h)
            for f in (p, s)
            if f
            for h in [f.label or "", *f.headers]
            if re.fullmatch("20[0-9]{2}", h)
        }
        maturities.append(
            Maturity(
                bucket=bucket,
                year_label=years.pop() if len(years) == 1 and number < 5 else None,
                principal=p,
                principal_and_interest=s,
                implied_interest=interest,
                annual_refinancing_interest_change=p.value * shock / 10000 if p else None,
            )
        )
    scheduled = None
    residual = None
    if len(maturities) == len(_BUCKETS) and all(m.principal for m in maturities):
        scheduled = sum(m.principal.value for m in maturities if m.principal)
        if schedule_total:
            residual = schedule_total.value - scheduled
            if residual:
                issues.append("principal_mismatch")
    else:
        issues.append("incomplete_principal_schedule")
    return maturities, scheduled, residual


_FACILITY_TAGS = {
    "us-gaap:LineOfCreditFacilityMaximumBorrowingCapacity": "limit",
    "us-gaap:LineOfCredit": "used",
    "us-gaap:LineOfCreditFacilityRemainingBorrowingCapacity": "unused",
}


def _gross_exposure(facilities: list[DebtFact], issues: list[str]) -> GrossExposure:
    """Verify each facility alone; combine only non-overlapping facilities."""
    grouped: dict[frozenset[str], dict[str, list[DebtFact]]] = defaultdict(
        lambda: defaultdict(list)
    )
    labels: dict[frozenset[str], str | None] = {}
    for fact in facilities:
        component = _FACILITY_TAGS.get(fact.tag)
        if component is None:
            continue
        key = frozenset(fact.dimensions)
        grouped[key][component].append(fact)
        labels.setdefault(key, fact.label)
    exposures = []
    for key in sorted(grouped, key=lambda k: sorted(k)):
        parts: dict[str, DebtFact | None] = {}
        conflict = False
        for component in ("limit", "used", "unused"):
            facts = grouped[key].get(component, [])
            if len({f.value for f in facts}) > 1:
                conflict = True
                parts[component] = None
            else:
                parts[component] = facts[0] if facts else None
        residual = None
        if all(parts.values()):
            residual = (
                parts["limit"].value - parts["used"].value - parts["unused"].value  # type: ignore[union-attr]
            )
        tolerance = max(1.0, abs(parts["limit"].value) * 1e-6) if parts["limit"] else 1.0
        if conflict:
            status = "conflict"
            issues.append("facility_component_conflict")
        elif residual is None:
            status = "incomplete"
        elif abs(residual) <= tolerance:
            status = "verified"
        else:
            status = "mismatch"
            issues.append("facility_capacity_mismatch")
        exposures.append(
            FacilityExposure(
                dimensions=sorted(key),
                label=labels.get(key),
                limit=parts["limit"],
                used=parts["used"],
                unused=parts["unused"],
                residual=residual,
                status=status,
            )
        )
    dimension_sets = [frozenset(e.dimensions) for e in exposures]
    overlapping = any(
        a <= b for i, a in enumerate(dimension_sets) for j, b in enumerate(dimension_sets) if i != j
    )
    if overlapping:
        issues.append("overlapping_facilities_not_combined")

    def total(component: str) -> float | None:
        if not exposures or overlapping:
            return None
        values = [getattr(e, component) for e in exposures]
        if any(v is None for v in values):
            return None
        return float(sum(v.value for v in values if v is not None))

    if not exposures:
        status = "unavailable"
    elif overlapping:
        status = "overlapping_not_combined"
    elif all(e.status == "verified" for e in exposures):
        status = "verified"
    elif any(e.status in ("mismatch", "conflict") for e in exposures):
        status = "mismatch"
    else:
        status = "incomplete"
    return GrossExposure(
        facilities=exposures,
        overlapping=overlapping,
        total_limit=total("limit"),
        total_used=total("used"),
        total_unused=total("unused"),
        status=status,
    )


_RESET = re.compile(
    r"\bresets?\s+(daily|monthly|quarterly|semiannually|annually)\b"
    r"|\b(one|three|six)[ -]month\s+(?:term\s+)?(SOFR|LIBOR|EURIBOR)\b"
    r"|\b(SOFR|LIBOR|EURIBOR)\b[^.]{0,60}?\bresets?\s+(daily|monthly|quarterly|semiannually)\b",
    re.I,
)
_FLOOR = re.compile(
    r"\b(?:interest[ -]rate\s+)?floor\s+(?:of|at|is)\s+(\d{1,2}(?:\.\d+)?)\s*%", re.I
)
_CAP = re.compile(r"\b(?:interest[ -]rate\s+)?cap\s+(?:of|at|is)\s+(\d{1,2}(?:\.\d+)?)\s*%", re.I)
_BENCHMARK = re.compile(r"\b(SOFR|LIBOR|EURIBOR|prime rate|federal funds rate)\b", re.I)
_TENOR_FREQUENCY = {"one": "monthly", "three": "quarterly", "six": "semiannually"}


def _reset_terms(text: str) -> list[ResetTerms]:
    output = []
    start = 0
    seen: set[str] = set()
    for stop in re.finditer(r"[.!?](?=\s)|\n|\Z", text):
        end = stop.end()
        raw = text[start:end]
        start = end
        sentence = raw.strip()
        if not sentence or len(sentence) > 1600 or sentence in seen:
            continue
        seen.add(sentence)
        reset = _RESET.search(sentence)
        floor = _FLOOR.search(sentence)
        cap = _CAP.search(sentence)
        if not (reset or floor or cap):
            continue
        hedge = bool(
            re.search(r"\b(?:swaps?|hedg\w*|cap agreement|floor agreement)\b", sentence, re.I)
        )
        contract = bool(
            re.search(
                r"\b(?:borrowings?|loans?|facility|credit agreement|notes?|term loan)\b",
                sentence,
                re.I,
            )
        )
        if not hedge and not contract:
            continue
        frequency = None
        if reset:
            frequency = next(
                (g.lower() for g in (reset[1], reset[5]) if g),
                _TENOR_FREQUENCY.get((reset[2] or "").lower()),
            )
        benchmark = _BENCHMARK.search(sentence)
        offset = end - len(raw.lstrip())
        output.append(
            ResetTerms(
                kind="hedge" if hedge else "contract",
                benchmark=benchmark[1].upper() if benchmark else None,
                reset_frequency=frequency,
                floor_pct=float(floor[1]) if floor else None,
                cap_pct=float(cap[1]) if cap else None,
                start=offset,
                end=offset + len(sentence),
                text=sentence,
            )
        )
    return output


def _reset_reconciliation(text: str, issues: list[str]) -> ResetReconciliation:
    """Reconcile one contract schedule against one hedge schedule.

    A field compares only when both sides state it. Multiple schedules on a
    side, or no comparable field, leave the status incomplete or unknown
    instead of forcing a match.
    """
    terms = _reset_terms(text)
    contract = [t for t in terms if t.kind == "contract"]
    hedge = [t for t in terms if t.kind == "hedge"]
    mismatches: list[str] = []
    compared = 0
    if len(contract) == 1 and len(hedge) == 1:
        left, right = contract[0], hedge[0]
        for field in ("benchmark", "reset_frequency", "floor_pct", "cap_pct"):
            a, b = getattr(left, field), getattr(right, field)
            if a is None or b is None:
                continue
            compared += 1
            if isinstance(a, float):
                differ = abs(a - b) > 0.001
            else:
                differ = a != b
            if differ:
                mismatches.append(f"{field}: contract {a} vs hedge {b}")
    if mismatches:
        status = "mismatch"
        issues.append("reset_terms_mismatch")
    elif compared:
        status = "matched"
    elif contract or hedge:
        status = "incomplete"
        issues.append("reset_terms_incomplete")
    else:
        status = "unknown"
    return ResetReconciliation(contract=contract, hedge=hedge, status=status, mismatches=mismatches)


def debt_report(filing: SecFiling, doc: SecFilingDocument, shock: float) -> DebtReport:
    """Keep each filing vintage separate. Only consolidated USD facts enter ratios."""
    assert filing.accession
    prospectus = filing.form_type in ("S-1", "S-1/A", "424B4")
    end = filing.period_end
    issues: list[str] = []
    balances: dict[str, list[DebtFact]] = defaultdict(list)
    flows: dict[str, list[DebtFact]] = defaultdict(list)
    principal: dict[int, list[DebtFact]] = defaultdict(list)
    service: dict[int, list[DebtFact]] = defaultdict(list)
    totals: list[DebtFact] = []
    facilities = []
    instruments = []
    face_amounts = []
    foreign: list[tuple[str, DebtFact]] = []
    equivalents: list[DebtFact] = []
    swaps: list[DebtFact] = []
    borrowings: list[DebtFact] = []
    offering = []
    conversions = []
    outside: list[dict[str, str]] = []

    def collect(
        raw: dict[str, str],
        source: Grid | None = None,
        row: list[Cell] | None = None,
        column: int | None = None,
    ) -> None:
        name = raw.get("name", "")
        if not end or ":" not in name or not raw.get("contextref"):
            return
        tag = name.split(":")[-1]
        swap = "Notional" in tag and "Swap" in tag and "InterestRate" in tag
        if (
            not swap
            and tag not in _BALANCES
            and tag not in _FLOWS
            and tag not in _PRINCIPAL
            and tag not in _SERVICE
            and tag not in ("DebtInstrumentCarryingAmount", "DebtInstrumentFaceAmount")
        ):
            return
        if raw.get("enddate" if tag in _FLOWS else "instant") != end.isoformat():
            return
        if (
            filing.cik
            and raw.get("identifier")
            and raw["identifier"].zfill(10) != filing.cik.zfill(10)
        ):
            issues.append("different_filer")
            return
        headers = source.headings(row[0].row, column) if source and row and column else []
        # Accept an issuer extension for a combined payment only where the
        # exact year tag and column label independently identify the measure.
        if (
            not swap
            and not name.startswith("us-gaap:")
            and not (
                tag in _SERVICE
                and any(
                    re.search(r"(?:borrowings|debt|principal) and interest", h, re.I)
                    for h in headers
                )
            )
        ):
            return
        unit = raw.get("unit", "")
        if unit != "iso4217:USD" and not (
            tag == "DebtInstrumentFaceAmount"
            and re.fullmatch(r"iso4217:[A-Z]{3}", unit)
            and unit not in ("iso4217:XXX", "iso4217:XTS")
        ):
            issues.append("excluded_non_usd_or_unknown_unit")
            return
        value = inline_amount(raw)
        if value is None or (
            value < 0
            and (tag in _PRINCIPAL or tag in _SERVICE or tag == "DebtInstrumentFaceAmount" or swap)
        ):
            issues.append("unreadable:" + tag)
            return
        dims = sorted(v for k, v in raw.items() if k.startswith("dimension:"))
        start = None
        if tag in _FLOWS:
            try:
                start = date.fromisoformat(raw.get("startdate", ""))
            except ValueError:
                return
            if start > end or (end - start).days > 380:
                return
        fact = DebtFact(
            value=value,
            tag=name,
            context=raw["contextref"],
            fact_id=raw.get("id"),
            start=start,
            table=source.number if source else None,
            row=row[0].row if row else None,
            column=column,
            label=row[0].text if row else None,
            headers=headers,
            dimensions=dims,
        )
        if swap or tag == "DebtInstrumentFaceAmount":
            if not filing.cik or not raw.get("identifier"):
                issues.append("unverified_debt_issuer")
                return
        if swap:
            if source and row:
                swaps.append(fact)
            return
        if unit != "iso4217:USD":
            foreign.append((unit.split(":")[1], fact))
            return
        if tag == "DebtInstrumentFaceAmount" and any(_USD_EQUIVALENT.search(h) for h in headers):
            equivalents.append(fact)
            return
        if (
            source
            and row
            and raw.get("identifier")
            and filing.cik
            and tag in ("LongTermDebt", "DebtInstrumentCarryingAmount", "DebtInstrumentFaceAmount")
        ):
            borrowings.append(fact)
        if tag == "DebtInstrumentFaceAmount":
            face_amounts.append(fact)
            return
        if dims:
            if tag.startswith("LineOfCredit"):
                facilities.append(fact)
            elif tag == "DebtInstrumentCarryingAmount" and row and source:
                instruments.append(_instrument(fact, row, end, source))
            return
        if tag in _PRINCIPAL:
            principal[_PRINCIPAL[tag]].append(fact)
        elif tag in _SERVICE:
            service[_SERVICE[tag]].append(fact)
        elif tag in _FLOWS:
            flows[_FLOWS[tag]].append(fact)
        elif tag in ("DebtInstrumentCarryingAmount", "LongTermDebt"):
            totals.append(fact)
        else:
            balances[_BALANCES[tag]].append(fact)

    for grid in grids(doc.html or "<html/>", resolve_facts=True, outside=outside):
        if prospectus:
            offering.extend(_offering(grid))
            conversions.extend(_conversion_shares(grid))
        for cells in grid.rows:
            for cell in cells:
                for raw in cell.facts:
                    collect(raw, grid, cells, cell.column)
    for raw in outside:
        collect(raw)
    schedule_tables = {
        f.table for facts in principal.values() for f in facts if f.table is not None
    }
    instruments = [i for i in instruments if i.carrying_amount.table not in schedule_tables]
    schedule_total = _unique(
        [f for f in totals if f.table in schedule_tables], "schedule_total", issues
    )
    for fact in totals:
        if fact.table not in schedule_tables and fact.tag == "us-gaap:LongTermDebt":
            balances["long_term_debt"].append(fact)
    amounts = {k: v for k, group in balances.items() if (v := _unique(group, k, issues))}
    reported, coverage = _coverage(flows, issues)
    maturities, scheduled, residual = _schedule(principal, service, schedule_total, shock, issues)
    cash = amounts.get("cash")
    due = next((m.principal for m in maturities if m.bucket == _BUCKETS[0]), None)
    if not end:
        issues.append("missing_period_end")
    if not any(k.startswith("cash_interest") for k in reported):
        issues.append("cash_interest_unavailable")
    if not instruments or any(i.rate_type == "unknown" for i in instruments):
        issues.append("rate_mix_incomplete")
    mix = _mix(instruments, shock, issues)
    return DebtReport(
        accession=filing.accession,
        period_end=end,
        basis="offering" if prospectus else "reported",
        currency="USD",
        shock_bps=shock,
        maturities=maturities,
        scheduled_principal=scheduled,
        schedule_total=schedule_total,
        principal_residual=residual,
        balances=amounts,
        flows=reported,
        facilities=facilities,
        instruments=instruments,
        face_amounts=face_amounts,
        foreign_face_amounts=_foreign_faces(foreign, equivalents, issues),
        swap_exposures=_swap_exposures(swaps, borrowings, issues),
        covenant_tests=covenant_tests(doc.text, end),
        covenant_schedule=covenant_schedule(doc.text, end),
        gross_exposure=_gross_exposure(facilities, issues),
        reset_reconciliation=_reset_reconciliation(doc.text, issues),
        rate_mix=mix,
        cash_to_next_principal=cash.value / due.value if cash and due and due.value > 0 else None,
        operating_interest_coverage=coverage,
        convertible_note_offering=offering,
        pro_forma_conversion_shares=conversions,
        passages=_passages(doc.text),
        issues=list(dict.fromkeys(issues)),
    )
