"""Shared historical statement routing and cache parameters."""

from __future__ import annotations

from datetime import date
from typing import Any

from onefinance.core.errors import InvalidArgumentError


def statement_query(
    statement: str, period: str, provider: str | None, as_of: str | date | None, vintages: bool
) -> dict[str, Any]:
    params: dict[str, Any] = {"statement": statement, "period": period, "provider": provider}
    if as_of is None and not vintages:
        return params
    if provider not in (None, "edgar"):
        raise InvalidArgumentError("Historical statement versions require the edgar provider.")
    params["provider"] = "edgar"
    if as_of is not None:
        from onefinance.core.series import daily_window

        if not as_of:
            raise InvalidArgumentError("Use a supported ISO date for --as-of.")
        _, params["as_of"] = daily_window(str(as_of), 0)
    if vintages:
        params["vintages"] = True
    return params
