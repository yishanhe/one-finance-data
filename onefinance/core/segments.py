"""Business and geographic results from visible inline XBRL table facts."""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import date

from onefinance.core.filing_grid import Cell, cell_amount, grids, inline_amount
from onefinance.core.models import FinanceModel
from onefinance.providers.edgar import _INCOME_TAGS

_AXES = {"StatementBusinessSegmentsAxis": "business", "StatementGeographicalAxis": "geography"}
_METRICS = {
    tag: metric
    for metric in ("revenue", "operating_income", "net_income")
    for tag in _INCOME_TAGS[metric]
}
_METRICS["RevenuesNetOfInterestExpense"] = "revenue_net_of_interest"
_OTHER = "RevenueNotFromContractWithCustomer"
_CONTRACT = "RevenueFromContractWithCustomerExcludingAssessedTax"
_OPERATING_COSTS = (
    ("stock-based compensation expense", "us-gaap:AllocatedShareBasedCompensationExpense"),
    (
        "unallocated operating expenses",
        "nvda:UnallocatedCorporateOperatingExpendituresAndOtherExpenses",
    ),
    ("acquisition-related and other costs", "nvda:AcquisitionRelatedAndOtherCosts"),
)


class SegmentFact(FinanceModel):
    member: str | None
    consolidation: str | None
    role: str
    tag: str
    value: float
    table: int
    row: int
    column: int
    context: str
    label: str | None = None
    displayed: str | None = None
    tagged_value: float | None = None
    mix_pct: float | None = None
    prior_start: date | None = None
    prior_end: date | None = None
    prior_value: float | None = None
    prior_context: str | None = None
    growth_pct: float | None = None


class SegmentPeriod(FinanceModel):
    accession: str
    table: int
    axis: str
    metric: str
    start: date
    end: date
    currency: str
    members: list[SegmentFact]
    adjustments: list[SegmentFact]
    consolidated: SegmentFact | None
    member_sum: float | None
    residual: float | None
    reconciled: bool | None
    issues: list[str]
    segment_subtotal: SegmentFact | None = None
    duplicate_of_table: int | None = None


def _classify(fact: dict[str, str]) -> tuple[str, str | None, str | None, str] | None:
    dims = {k.split(":")[-1]: v for k, v in fact.items() if k.startswith("dimension:")}
    consolidation = dims.pop("ConsolidationItemsAxis", None)
    item = (consolidation or "").split(":")[-1]
    if not dims:
        if not item:
            return ("", None, None, "total")
        if item in (
            "CorporateNonSegmentMember",
            "MaterialReconcilingItemsMember",
            "IntersegmentEliminationMember",
            "EliminationsAndReconcilingItemsMember",
        ):
            return ("business", None, consolidation, "adjustment")
        return None
    if len(dims) != 1:
        return None
    axis, member = next(iter(dims.items()))
    if axis not in _AXES or item not in (
        "",
        "OperatingSegmentsMember",
        "OperatingSegmentsExcludingIntersegmentEliminationMember",
    ):
        return None
    local = member.split(":")[-1]
    if "Aggregation" in local or local.startswith("Total"):
        return None
    role = (
        "adjustment"
        if re.search("Elimination|Reconciling|CorporateNonSegment", local)
        else "member"
    )
    return (_AXES[axis], member, consolidation, role)


type Period = tuple[date, date, str, str]


def _fact(
    cell: Cell, table: int, raw: dict[str, str], cik: str | None
) -> tuple[Period, str, SegmentFact] | None:
    tag = raw.get("name", "")
    name = tag.removeprefix("us-gaap:")
    if not tag.startswith("us-gaap:") or (name not in _METRICS and name != _OTHER):
        return None
    if cik and raw.get("identifier") and raw["identifier"].zfill(10) != cik.zfill(10):
        return None
    unit = raw.get("unit", "").removeprefix("iso4217:")
    if not re.fullmatch("[A-Z]{3}", unit):
        return None
    try:
        start, end = date.fromisoformat(raw["startdate"]), date.fromisoformat(raw["enddate"])
    except (KeyError, ValueError):
        return None
    classification = _classify(raw)
    value = inline_amount(raw)
    if end < start or classification is None or value is None:
        return None
    axis, member, consolidation, role = classification
    return (
        (start, end, unit, name),
        axis,
        SegmentFact(
            member=member,
            consolidation=consolidation,
            role=role,
            tag=tag,
            value=value,
            table=table,
            row=cell.row,
            column=cell.column,
            context=raw["contextref"],
        ),
    )


def _operating_costs(
    rows: list[list[Cell]], anchor: SegmentFact, currency: str
) -> list[SegmentFact]:
    """Match a complete expense block under the segment subtotal, before nonoperating rows."""
    costs = []
    for i, (label, tag) in enumerate(_OPERATING_COSTS, 1):
        if anchor.row + i >= len(rows):
            return []
        row = rows[anchor.row + i]
        if not row or row[0].text.casefold() != label:
            return []
        matches = [
            (cell, raw)
            for cell in row
            for raw in cell.facts
            if raw.get("contextref") == anchor.context
        ]
        if len(matches) != 1:
            return []
        cell, raw = matches[0]
        if (
            raw.get("name") != tag
            or raw.get("unit", "").removeprefix("iso4217:") != currency
            or not cell.column <= anchor.column < cell.column + cell.colspan
        ):
            return []
        tagged = inline_amount(raw)
        displayed = cell_amount(row, cell.column)
        # Expenses are normally positive XBRL facts. Require the filed deduction sign.
        if tagged is None or displayed is None or displayed > 0:
            return []
        magnitude = float(raw["numeric_text"].replace(",", "").replace(" ", "")) if tagged else 0
        if -displayed != magnitude:
            return []
        costs.append(
            SegmentFact(
                member=None,
                consolidation=anchor.consolidation,
                role="adjustment",
                tag=tag,
                value=-abs(tagged),
                table=anchor.table,
                row=cell.row,
                column=cell.column,
                context=anchor.context,
                label=row[0].text,
                displayed=cell.text,
                tagged_value=tagged,
            )
        )
    return costs


def _growth(
    current: SegmentFact, start: date, end: date, history: list[tuple[date, date, SegmentFact]]
) -> SegmentFact:
    # Never splice comparative years across filings or mix YTD with discrete quarters.
    prior = {
        (s, e, m.value)
        for s, e, m in history
        if 350 <= (start - s).days <= 380
        and 350 <= (end - e).days <= 380
        and abs((end - start).days - (e - s).days) <= 7
    }
    if len(prior) != 1:
        return current
    s, e, value = prior.pop()
    return current.model_copy(
        update=dict(
            prior_start=s,
            prior_end=e,
            prior_value=value,
            prior_context=next(m.context for a, b, m in history if (a, b) == (s, e)),
            growth_pct=(current.value / value - 1) * 100 if value > 0 else None,
        )
    )


def segment_periods(markup: str, accession: str, cik: str | None) -> list[SegmentPeriod]:
    """Keep each presentation separate. Link a unique standalone reconciliation by period."""
    totals: dict[Period, list[SegmentFact]] = defaultdict(list)
    schedules: dict[Period, list[tuple[SegmentFact, list[SegmentFact]]]] = defaultdict(list)
    groups: dict[tuple[int, Period, str], list[SegmentFact]] = defaultdict(list)
    history: dict[tuple[str, ...], list[tuple[date, date, SegmentFact]]] = defaultdict(list)
    for grid in grids(markup, resolve_facts=True):
        for row in grid.rows:
            for cell in row:
                for raw in cell.facts:
                    result = _fact(cell, grid.number, raw, cik)
                    if result is None:
                        continue
                    period, axis, fact = result
                    start, end, unit, name = period
                    if not axis:
                        totals[period].append(fact)
                    elif (
                        name == "OperatingIncomeLoss"
                        and fact.consolidation == "us-gaap:CorporateNonSegmentMember"
                        and fact.member is None
                        and row[0].text.casefold() == "segment operating income"
                    ):
                        # This is a subtotal, never an additive corporate adjustment.
                        costs = _operating_costs(grid.rows, fact, unit)
                        if costs:
                            reported = fact.model_copy(
                                update={"role": "subtotal", "label": row[0].text}
                            )
                            schedules[period].append((reported, costs))
                    elif name in _METRICS:
                        groups[grid.number, period, axis].append(fact)
                        if fact.role == "member":
                            history[
                                axis, unit, name, fact.member or "", fact.consolidation or ""
                            ].append((start, end, fact))
    # Some filings put corporate costs and eliminations in a separate
    # reconciliation table. Require a matching consolidated fact there.
    bridges: dict[Period, list[list[SegmentFact]]] = defaultdict(list)
    for (table, period, axis), rows in groups.items():
        if (
            axis == "business"
            and all(r.role == "adjustment" for r in rows)
            and any(t.table == table for t in totals.get(period, []))
        ):
            bridges[period].append(rows)
    output = []
    presentations: dict[tuple[Period, str, frozenset[tuple[str, str, float]]], int] = {}
    for (table, period, axis), rows in groups.items():
        start, end, unit, name = period
        issues = []
        if (
            axis == "business"
            and all(r.role == "member" for r in rows)
            and len(bridges.get(period, [])) == 1
        ):
            rows = rows + bridges[period][0]
        unique = {(r.member, r.consolidation, r.value): r for r in rows}
        members = [r for r in unique.values() if r.role == "member"]
        if not members:
            continue
        adjustments = [r for r in unique.values() if r.role == "adjustment"]
        # When gross and external sales are side by side, use the full
        # gross column with the filed elimination, never both columns.
        gross = [r for r in members if (r.consolidation or "").endswith(":OperatingSegmentsMember")]
        if {r.member for r in gross} == {r.member for r in members} and any(
            "Elimination" in (r.consolidation or "") for r in adjustments
        ):
            members = gross
        if len({r.member for r in members}) != len(members) or len(
            {(r.member, r.consolidation) for r in adjustments}
        ) != len(adjustments):
            issues.append("conflicting_members")
        # A combined adjustment already includes its corporate and elimination components.
        combined = [
            r
            for r in adjustments
            if (r.consolidation or "").endswith(":EliminationsAndReconcilingItemsMember")
        ]
        if combined:
            adjustments = combined
        candidates = totals.get(period, [])
        if not candidates and name == _CONTRACT:
            other = [r for r in totals.get((start, end, unit, _OTHER), []) if r.table == table]
            if len(other) == 1:
                candidates = [
                    r for r in totals.get((start, end, unit, "Revenues"), []) if r.table == table
                ]
                if candidates:
                    adjustments.append(other[0].model_copy(update={"role": "adjustment"}))
        total = None
        if len({t.value for t in candidates}) == 1:
            total = next((t for t in candidates if t.table == table), candidates[0])
        else:
            issues.append("conflicting_totals" if candidates else "missing_total")
        subtotal = None if "conflicting_members" in issues else sum(m.value for m in members)
        anchor = None
        duplicate = None
        if subtotal is not None:
            breakdown = frozenset((m.member or "", m.consolidation or "", m.value) for m in members)
            first = presentations.setdefault((period, axis, breakdown), table)
            duplicate = first if first != table else None
            if axis == "business" and not adjustments and total and total.value != subtotal:
                matched = [
                    (a, costs) for a, costs in schedules.get(period, []) if a.value == subtotal
                ]
                if len(matched) == 1:
                    anchor, adjustments = matched[0]
                elif matched:
                    issues.append("ambiguous_expense_schedule")
        residual = None
        if total and subtotal is not None:
            residual = total.value - subtotal - sum(r.value for r in adjustments)
            if residual:
                issues.append("unexplained_residual")
        enriched = []
        for m in members:
            values = history[axis, unit, name, m.member or "", m.consolidation or ""]
            point = _growth(m, start, end, values) if subtotal is not None else m
            if total and total.value > 0 and subtotal is not None:
                point = point.model_copy(update={"mix_pct": m.value / total.value * 100})
            enriched.append(point)
        output.append(
            SegmentPeriod(
                accession=accession,
                table=table,
                axis=axis,
                metric=_METRICS[name],
                start=start,
                end=end,
                currency=unit,
                members=enriched,
                adjustments=adjustments,
                consolidated=total,
                member_sum=subtotal,
                segment_subtotal=anchor,
                duplicate_of_table=duplicate,
                residual=residual,
                reconciled=residual == 0 if residual is not None else None,
                issues=issues,
            )
        )
    return sorted(output, key=lambda r: (r.end, r.start), reverse=True)
