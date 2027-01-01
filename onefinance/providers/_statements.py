"""Select a provider value and its evidence together, including fallback fields."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from datetime import date, datetime
from typing import Any

from onefinance.core.models import StatementCitation

type FieldMap = Mapping[str, str | tuple[str, ...]]


def sec_reference(cik: Any, accession: Any) -> tuple[str | None, str | None]:
    """Only construct public SEC index links from valid identifiers."""
    if not isinstance(accession, str) or not re.fullmatch(
        r"[0-9]{10}-[0-9]{2}-[0-9]{6}", accession
    ):
        return None, None
    if not re.fullmatch(r"[0-9]{1,10}", str(cik)) or not int(cik):
        return accession, None
    path = f"{int(cik)}/{accession.replace('-', '')}/{accession}-index.html"
    return accession, f"https://www.sec.gov/Archives/edgar/data/{path}"


def _unit(name: str, currency: str) -> str:
    if name.startswith("weighted_avg_shares_"):
        return "shares"
    if name.startswith("eps_"):
        return f"{currency}/shares"
    return currency


def statement_fields(
    fields: FieldMap,
    lookup: Callable[[str], float | None],
    *,
    currency: str,
    end: date,
    start: date | None = None,
    filed: date | None = None,
    accepted_at: datetime | None = None,
    form: str | None = None,
    accession: str | None = None,
    url: str | None = None,
    xbrl_units: Mapping[str, str | None] | None = None,
    absolute: tuple[str, ...] = (),
    derive_fcf: bool = False,
) -> dict[str, Any]:
    """Choose the first usable field, preserving zero and the original sign."""
    values: dict[str, Any] = {}
    citations: dict[str, StatementCitation] = {}
    for name, keys in fields.items():
        values[name] = None
        for key in (keys,) if isinstance(keys, str) else keys:
            raw = lookup(key)
            if raw is None:
                continue
            values[name] = abs(raw) if name in absolute else raw
            unit = xbrl_units.get(key) if xbrl_units is not None else None
            citations[name] = StatementCitation(
                source_field=key,
                raw_value=raw,
                unit=unit or _unit(name, currency),
                tag=key.replace("us-gaap_", "us-gaap:", 1) if xbrl_units is not None else None,
                start=start,
                end=end,
                filed=filed,
                accepted_at=accepted_at,
                form=form,
                accession=accession,
                url=url,
            )
            break

    if derive_fcf:
        ocf, capex = values["operating_cash_flow"], values["capital_expenditure"]
        values["free_cash_flow"] = None
        if ocf is not None and capex is not None:
            values["free_cash_flow"] = ocf - capex
            citations["free_cash_flow"] = StatementCitation(
                unit=currency,
                start=start,
                end=end,
                formula="operating_cash_flow - capital_expenditure",
                inputs=("operating_cash_flow", "capital_expenditure"),
            )
    return {**values, "citations": citations}
