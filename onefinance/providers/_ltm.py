"""Trailing EDGAR flows with explicit time windows and source arithmetic."""

from __future__ import annotations

from datetime import date, timedelta
from itertools import pairwise
from typing import Any

from onefinance.core.errors import InsufficientDataError
from onefinance.core.models import (
    BalanceSheet,
    CashFlow,
    StatementCitation,
    StatementCoverage,
    StatementFact,
)
from onefinance.core.units import Statement, comparable_values

_DAY = timedelta(days=1)


def _consecutive(quarters: list[Statement], end: date) -> bool:
    if len(quarters) != 4 or quarters[-1].fiscal_date != end:
        return False
    start = quarters[0].fiscal_start
    if start is None or not 350 <= (end - start).days + 1 <= 380:
        return False
    for row in quarters:
        if not row.fiscal_year or not row.fiscal_quarter or row.period_kind != "quarterly":
            return False
    return all(
        left.fiscal_date + _DAY == right.fiscal_start
        and (left.fiscal_quarter or 0) % 4 + 1 == right.fiscal_quarter
        and (left.fiscal_year or 0) + (left.fiscal_quarter == 4) == right.fiscal_year
        for left, right in pairwise(quarters)
    )


def _bridge(annual: list[Statement], cumulative: list[Statement], end: date) -> list[Statement]:
    """FY + current YTD − prior YTD, including matching first quarters."""
    current = next((r for r in cumulative if r.fiscal_date == end), None)
    if (
        not current
        or not current.fiscal_year
        or not current.fiscal_quarter
        or current.period_kind not in {"ytd", "quarterly"}
    ):
        return []
    for fy in annual:
        if (
            fy.period_kind != "annual"
            or fy.fiscal_year != current.fiscal_year - 1
            or fy.fiscal_date + _DAY != current.fiscal_start
        ):
            continue
        for prior in cumulative:
            if (
                prior.fiscal_year == fy.fiscal_year
                and prior.fiscal_start == fy.fiscal_start
                and prior.fiscal_quarter == current.fiscal_quarter
                and prior.period_kind == current.period_kind
                and 350 <= (end - prior.fiscal_date).days <= 380
            ):
                return [fy, current, prior]
    return []


def _aggregate(
    rows: list[Statement], field: str, start: date, *, bridge: bool
) -> tuple[float, StatementCitation]:
    values = comparable_values(rows, field)
    components: dict[str, StatementFact] = {}
    expressions = []
    for label, row in zip(
        ("fy", "current_ytd", "prior_ytd") if bridge else ("q1", "q2", "q3", "q4"),
        rows,
        strict=True,
    ):
        ref = row.citations[field]
        if ref.components:
            # Preserve the full derivation of a synthetic quarter.
            components[f"{label}_current"] = ref.components["current"]
            components[f"{label}_previous"] = ref.components["previous"]
            expressions.append(f"({label}_current - {label}_previous)")
        else:
            components[label] = ref
            expressions.append(label)
    tags = {c.tag for c in components.values()}
    if None in tags or len(tags) != 1:
        raise InsufficientDataError("Incompatible XBRL concepts")
    if bridge:
        amount = values[0] + values[1] - values[2]
        formula = "fy + current_ytd - prior_ytd"
    else:
        amount = sum(values)
        formula = " + ".join(expressions)
    return amount, StatementCitation(
        start=start,
        end=max(r.fiscal_date for r in rows),
        unit=rows[0].currency,
        formula=formula,
        inputs=tuple(components),
        components=components,
    )


def latest_ltm(
    quarterly: list[Statement],
    cumulative: list[Statement],
    annual: list[Statement],
    fields: list[str],
    *,
    vintages: bool,
) -> list[Statement]:
    """Stay at the latest observed end even when older windows are more complete."""
    available = [*quarterly, *cumulative, *annual]
    if not available:
        return []
    latest = max(available, key=lambda row: row.fiscal_date)
    end = latest.fiscal_date
    if isinstance(latest, BalanceSheet):
        coverage = {
            name: StatementCoverage(
                method="ending_balance" if name in latest.citations else None,
                included_ends=[end] if name in latest.citations else [],
                gaps=[] if name in latest.citations else ["missing_ending_balance"],
            )
            for name in fields
        }
        return [latest.model_copy(update={"ltm_coverage": coverage})]

    quarters = sorted(quarterly, key=lambda row: row.fiscal_date)[-4:]
    bridge = _bridge(annual, cumulative, end)
    full = _consecutive(quarters, end)
    start = quarters[0].fiscal_start if full else bridge[-1].fiscal_date + _DAY if bridge else None
    if bridge and start != bridge[-1].fiscal_date + _DAY:
        bridge = []
    coverage = {}
    refs: dict[str, StatementCitation] = {}
    history: dict[str, list[StatementCitation]] = {}
    values: dict[str, Any] = {name: None for name in fields}
    for name in fields:
        if name.startswith(("eps_", "weighted_avg_shares_")):
            coverage[name] = StatementCoverage(gaps=["non_additive"])
            continue
        gaps = []
        for use_bridge, rows in ((False, quarters if full else []), (True, bridge)):
            method = "fy_plus_ytd_less_prior" if use_bridge else "four_quarters"
            if not rows or start is None:
                gaps.append(f"{method}:incomplete_window")
                continue
            missing = [r.fiscal_date.isoformat() for r in rows if name not in r.citations]
            if missing:
                gaps.extend(f"{method}:missing:{d}" for d in missing)
                continue
            try:
                amount, ref = _aggregate(rows, name, start, bridge=use_bridge)
            except InsufficientDataError:
                gaps.append(f"{method}:incompatible_inputs")
                continue
            values[name] = amount
            refs[name] = ref
            coverage[name] = StatementCoverage(
                method=method, included_ends=[r.fiscal_date for r in rows]
            )
            if vintages:
                for row in rows:
                    for key, versions in row.vintages.items():
                        if key.split(".")[0] == name:
                            history[f"{row.fiscal_date}.{key}"] = versions
            break
        else:
            coverage[name] = StatementCoverage(gaps=gaps)
    if isinstance(latest, CashFlow):
        inputs = ("operating_cash_flow", "capital_expenditure")
        values["free_cash_flow"] = None
        missing_inputs = [name for name in inputs if name not in refs]
        if missing_inputs:
            coverage["free_cash_flow"] = StatementCoverage(gaps=missing_inputs)
        else:
            values["free_cash_flow"] = values[inputs[0]] - values[inputs[1]]
            refs["free_cash_flow"] = StatementCitation(
                start=start,
                end=end,
                unit=latest.currency,
                formula="operating_cash_flow - capital_expenditure",
                inputs=inputs,
            )
            coverage["free_cash_flow"] = StatementCoverage(
                method="operating_cash_flow_minus_capex",
                included_ends=sorted({d for k in inputs for d in coverage[k].included_ends}),
            )
    values.update(
        period="LTM",
        period_kind="ltm",
        fiscal_start=start,
        period_days=(end - start).days + 1 if start else None,
        ltm_coverage=coverage,
        citations=refs,
        vintages=history,
        filing_date=None,
        accepted_at=None,
        acceptance_time_raw=None,
    )
    return [latest.model_copy(update=values)]
