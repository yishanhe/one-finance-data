"""Macro series: catalog search, transforms, vintages, missing states."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

import pytest

from onefinance.core.errors import FinanceError, InvalidArgumentError, NotSupportedError
from onefinance.core.macro_series import RawObservation, build_macro_series, search_catalog

NOW = datetime(2027, 1, 2, tzinfo=UTC)


def monthly(start: date, values: list[float | None]) -> list[RawObservation]:
    rows = []
    year, month = start.year, start.month
    for value in values:
        rows.append(
            RawObservation(
                period=date(year, month, 1),
                value=value,
                state="observed" if value is not None else "missing_reported",
                source="fred",
                fetched_at=NOW,
            )
        )
        month += 1
        if month > 12:
            year, month = year + 1, 1
    return rows


class StubClient:
    def __init__(self, rows: list[RawObservation]) -> None:
        self.rows = rows
        self.calls: list[dict[str, Any]] = []

    def _fetch_macro_raw(
        self,
        code: str,
        start: date,
        end: date,
        *,
        vintage_date: date | None,
        no_cache: bool,
        provider: str | None,
    ) -> list[RawObservation]:
        self.calls.append(dict(code=code, start=start, end=end, vintage=vintage_date))
        return [r for r in self.rows if start <= r.period <= end]


def build(rows: list[RawObservation], code: str = "CPIAUCSL", **kwargs: Any) -> Any:
    kwargs.setdefault("start", None)
    kwargs.setdefault("end", date(2026, 12, 31))
    kwargs.setdefault("transform", "level")
    kwargs.setdefault("vintage_date", None)
    kwargs.setdefault("limit", 120)
    kwargs.setdefault("no_cache", False)
    kwargs.setdefault("provider", None)
    return build_macro_series(StubClient(rows), code, **kwargs)  # type: ignore[arg-type]


def test_search_surfaces_ambiguity_and_ism_licensing() -> None:
    result = search_catalog("cpi")
    codes = [m.entry.code for m in result.matches]
    assert "CPIAUCSL" in codes and "CPILFESL" in codes
    assert result.ambiguous is True
    ism = search_catalog("ism")
    assert ism.matches[0].entry.code == "NAPM"
    assert ism.matches[0].entry.status == "unavailable_licensing"
    exact = search_catalog("CPIAUCSL")
    assert exact.matches[0].match_basis == "exact_code"
    assert exact.ambiguous is False
    payrolls = search_catalog("payrolls")
    assert payrolls.matches[0].entry.code == "PAYEMS"
    assert payrolls.matches[0].entry.unit == "Thousands of Persons"


def test_ambiguous_name_rejected_with_candidates() -> None:
    with pytest.raises(InvalidArgumentError, match="Ambiguous"):
        build([], code="inflation")
    with pytest.raises(InvalidArgumentError, match="unavailable"):
        build([], code="NAPM")


def test_yoy_transform_and_paging_by_end_date() -> None:
    rows = monthly(date(2025, 1, 1), [100.0 + i for i in range(24)])
    series = build(rows, transform="yoy_pct", limit=3)
    assert series.unit == "Index 1982-1984=100"
    assert series.frequency == "monthly"
    assert series.seasonal_adjustment == "SA"
    assert series.license == "public_domain"
    assert "x_{t-12}" in series.transform_formula
    assert [o.period for o in series.observations] == [
        date(2026, 12, 1),
        date(2026, 11, 1),
        date(2026, 10, 1),
    ]
    assert series.observations[0].value == pytest.approx(100 * (123 / 111 - 1))
    assert series.has_more is True
    assert series.next_page_end == date(2026, 9, 30)
    page2 = build(rows, transform="yoy_pct", limit=3, end=series.next_page_end)
    assert page2.observations[0].period == date(2026, 9, 1)


def test_vintage_known_from_and_current_vintage_null() -> None:
    rows = monthly(date(2026, 1, 1), [100.0, 101.0])
    vintage = build(rows, vintage_date=date(2026, 3, 15), end=date(2026, 2, 28))
    assert vintage.vintage_date == date(2026, 3, 15)
    assert all(o.known_from == date(2026, 3, 15) for o in vintage.observations)
    assert all(o.known_from_basis == "alfred_vintage_date" for o in vintage.observations)
    current = build(rows, end=date(2026, 2, 28))
    assert all(o.known_from is None for o in current.observations)
    assert "current_vintage_values_may_be_revised" in current.issues


def test_missing_states_stay_distinct_and_null() -> None:
    rows = monthly(date(2026, 1, 1), [100.0, None, 102.0])
    del rows[2]  # provider skipped March entirely; April present below
    rows += monthly(date(2026, 4, 1), [103.0])
    series = build(rows, end=date(2026, 4, 30))
    by_period = {o.period: o for o in series.observations}
    assert by_period[date(2026, 2, 1)].state == "missing_reported"
    assert by_period[date(2026, 2, 1)].value is None
    assert by_period[date(2026, 3, 1)].state == "missing_gap"
    assert by_period[date(2026, 3, 1)].value is None
    assert by_period[date(2026, 4, 1)].value == 103.0


def test_percent_rate_rejects_percent_transform() -> None:
    rows = monthly(date(2026, 1, 1), [4.0, 4.2])
    with pytest.raises(InvalidArgumentError, match="percent rate"):
        build(rows, code="UNRATE", transform="mom_pct", end=date(2026, 2, 28))
    change = build(rows, code="UNRATE", transform="mom_change", end=date(2026, 2, 28))
    assert change.observations[0].value == pytest.approx(0.2)
    assert change.transformed_unit == "Percent"


def test_payrolls_mom_change_and_gdp_annualized() -> None:
    rows = monthly(date(2026, 1, 1), [159000.0, 159150.0])
    payrolls = build(rows, code="PAYEMS", transform="mom_change", end=date(2026, 2, 28))
    assert payrolls.observations[0].value == 150.0
    gdp_rows = [
        RawObservation(
            period=date(2026, 1, 1),
            value=100.0,
            state="observed",
            source="fred",
            fetched_at=NOW,
        ),
        RawObservation(
            period=date(2026, 4, 1),
            value=101.0,
            state="observed",
            source="fred",
            fetched_at=NOW,
        ),
    ]
    gdp = build(gdp_rows, code="GDPC1", transform="annualized_mom_pct", end=date(2026, 6, 30))
    assert gdp.observations[0].value == pytest.approx(100 * (1.01**4 - 1))
    assert gdp.frequency == "quarterly"
    assert gdp.seasonal_adjustment == "SAAR"


def test_direct_fred_code_metadata_unknown() -> None:
    rows = monthly(date(2026, 1, 1), [1.0, 2.0])
    series = build(rows, code="SOMESERIES", end=date(2026, 2, 28))
    assert series.cataloged is False
    assert series.unit is None and series.license is None
    assert "not_in_catalog_metadata_and_licensing_unknown" in series.issues


def test_copyrighted_series_flagged() -> None:
    rows = monthly(date(2026, 1, 1), [55.0])
    series = build(rows, code="UMCSENT", end=date(2026, 1, 31))
    assert series.license == "copyrighted_source"
    assert "Michigan" in (series.attribution or "")


def test_unknown_code_negative_cache_scoped_to_that_code(tmp_path: Any) -> None:
    """A bad FRED code must not bench every other macro series.

    Regression: _fetch_macro_raw passed no symbol, so the router
    negative-cached (fred, macro_series, None) for 24 h and skipped
    all series, including DFF/SOFR, after one unknown code.
    """
    from onefinance.core.client import OneFinanceClient
    from onefinance.providers.base import BaseProvider

    class FakeFred(BaseProvider):
        name = "fred"

        def __init__(self) -> None:
            self.calls: list[str] = []

        def is_rate_limited(self, response: Any) -> bool:
            return False

        def cooldown_for(self, response: Any) -> float:
            return 60.0

        def get_macro_observations(
            self,
            code: str,
            start: date,
            end: date,
            vintage_date: date | None = None,
        ) -> list[RawObservation]:
            self.calls.append(code)
            if code == "DEXALUS":
                raise NotSupportedError(self.name, "macro_series")
            return monthly(date(2026, 12, 1), [4.33])

    fake = FakeFred()
    client = OneFinanceClient(providers=[fake], cache_dir=tmp_path / "cache", audit=False)
    try:
        with pytest.raises(FinanceError):
            client.get_macro_series("DEXALUS", end="2026-12-31", limit=1)
        # The negative entry is scoped to the bad code only.
        assert client.cache.get_negative("fred", "macro_series", "DEXALUS") is True
        assert client.cache.get_negative("fred", "macro_series", None) is False
        assert client.cache.get_negative("fred", "macro_series", "DFF") is False
        # A good code still fetches afterwards.
        series = client.get_macro_series("DFF", end="2026-12-31", limit=1)
        assert series.observations[0].value == pytest.approx(4.33)
        assert fake.calls == ["DEXALUS", "DFF"]
        # And the bad code is skipped from cache, not retried.
        with pytest.raises(FinanceError):
            client.get_macro_series("DEXALUS", end="2026-12-31", limit=1)
        assert fake.calls == ["DEXALUS", "DFF"]
    finally:
        client.close()
