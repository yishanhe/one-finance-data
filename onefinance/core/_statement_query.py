"""Shared historical statement routing and cache parameters."""

from __future__ import annotations

from datetime import date
from typing import Any

from onefinance.core.errors import InvalidArgumentError


def statement_query(
    statement: str,
    period: str,
    provider: str | None,
    as_of: str | date | None,
    vintages: bool,
    prospectus: bool = False,
) -> dict[str, Any]:
    params: dict[str, Any] = {"statement": statement, "period": period, "provider": provider}
    if period not in {"annual", "quarterly", "ytd", "discrete", "ltm"}:
        raise InvalidArgumentError(
            "Use annual, quarterly, ytd, discrete or ltm for financial statements."
        )
    flows = period in {"ytd", "discrete"}
    if flows and statement not in {"income", "cashflow"}:
        raise InvalidArgumentError(
            "Discrete and YTD flows require an income or cash flow statement."
        )
    if prospectus:
        if statement not in {"income", "cashflow", "balance"}:
            raise InvalidArgumentError("Use income, balance or cashflow for prospectus queries.")
        params["prospectus"] = True
        params["prospectus_version"] = 3
    if as_of is None and not vintages and not prospectus and not flows and period != "ltm":
        # Yahoo previously put equity including minority interests in both fields.
        if statement == "balance" and provider in (None, "yfinance"):
            params["equity_scope_version"] = 2
        return params
    if provider not in (None, "edgar"):
        raise InvalidArgumentError(
            "Statement history and derived periods require the edgar provider."
        )
    params["provider"] = "edgar"
    if as_of is not None:
        from onefinance.core.series import daily_window

        if not as_of:
            raise InvalidArgumentError("Use a supported ISO date for --as-of.")
        _, params["as_of"] = daily_window(str(as_of), 0)
    if vintages:
        params["vintages"] = True
    return params
