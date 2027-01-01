"""Select a provider value and its evidence together, including fallback fields."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from datetime import date, datetime
from typing import Any

from onefinance.core.models import StatementCitation
from onefinance.core.units import statement_unit, unit_matches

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
    signed_capex: bool = False,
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
            if signed_capex and name == "capital_expenditure":
                # Invert the signed cash movement, preserving any reversal.
                values[name] = -raw
            unit = xbrl_units.get(key) if xbrl_units is not None else None
            expected = statement_unit(name, currency)
            citations[name] = StatementCitation(
                source_field=key,
                raw_value=raw,
                unit=unit or expected,
                split_basis=accession if expected != currency else None,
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
        derive_cash_flows(values, citations, currency, start, end)
    return {**values, "citations": citations}


# XBRL payment amounts become signed movements in these normalized fields.
EDGAR_SIGNED_OUTFLOWS = {"business_purchases", "debt_repaid"}

CASH_OUTLAYS = {
    "free_cash_flow": "capital_expenditure",
    "cash_after_productive_asset_purchases": "productive_asset_purchases",
}


def derive_cash_flows(
    values: dict[str, Any],
    citations: dict[str, StatementCitation],
    currency: str,
    start: date | None,
    end: date,
) -> None:
    """Each spending measure is independent. Never combine or substitute them."""
    for result, outlay in CASH_OUTLAYS.items():
        inputs = ("operating_cash_flow", outlay)
        values[result] = None
        citations.pop(result, None)
        if any(
            values.get(k) is None
            or k not in citations
            or not unit_matches(k, citations[k].unit, currency)
            for k in inputs
        ):
            continue
        values[result] = values["operating_cash_flow"] - values[outlay]
        citations[result] = StatementCitation(
            unit=currency,
            start=start,
            end=end,
            formula=f"operating_cash_flow - {outlay}",
            inputs=inputs,
        )
