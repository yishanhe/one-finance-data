"""US Treasury provider: keyless daily par yield curve from home.treasury.gov.

The Treasury publishes one CSV per calendar year (newest day first). A range
that spans years costs one request per year.
"""

from __future__ import annotations

import csv
import io
from datetime import date, datetime, timedelta
from typing import Any

import httpx

from onefinance import __version__
from onefinance.core.errors import ProviderError
from onefinance.core.models import TreasuryRate
from onefinance.providers._http import HttpProviderMixin
from onefinance.providers._utils import _safe_float, utc_now
from onefinance.providers.base import BaseProvider

_SOURCE = "treasury"
_CSV_URL = (
    "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
    "daily-treasury-rates.csv/{year}/all"
)
_HEADERS = {"User-Agent": f"onefinance/{__version__}"}
# CSV column → TreasuryRate field.
_COLUMNS = {
    "1 Mo": "month_1",
    "1.5 Month": "month_1_5",
    "2 Mo": "month_2",
    "3 Mo": "month_3",
    "4 Mo": "month_4",
    "6 Mo": "month_6",
    "1 Yr": "year_1",
    "2 Yr": "year_2",
    "3 Yr": "year_3",
    "5 Yr": "year_5",
    "7 Yr": "year_7",
    "10 Yr": "year_10",
    "20 Yr": "year_20",
    "30 Yr": "year_30",
}


class TreasuryProvider(HttpProviderMixin, BaseProvider):
    """Provider adapter for the US Treasury daily par yield curve."""

    name = _SOURCE
    _default_rate_limit_cooldown_s = 60.0

    def __init__(
        self,
        *,
        timeout: float = 15.0,
        http_client: httpx.Client | None = None,
        csv_url: str = _CSV_URL,
    ) -> None:
        super().__init__(timeout=timeout, http_client=http_client)
        self._csv_url = csv_url

    def get_treasury_rates(
        self,
        start: date | None = None,
        end: date | None = None,
    ) -> list[TreasuryRate]:
        """Fetch daily yield-curve rows in ``[start, end]``, newest first."""
        return self._rates(start, end, real=False)

    def get_real_treasury_rates(
        self, start: date | None = None, end: date | None = None
    ) -> list[TreasuryRate]:
        """Treasury par real yields, in percent, on published dates."""
        return self._rates(start, end, real=True)

    def _rates(self, start: date | None, end: date | None, *, real: bool) -> list[TreasuryRate]:
        now = utc_now()
        end_d = end or now.date()
        start_d = start or end_d
        results: list[TreasuryRate] = []
        for year in range(end_d.year, start_d.year - 1, -1):
            # The new annual file can return 404 before its first publication.
            # Skip only a year whose requested prefix is New Year's Day and weekends.
            first = date(year, 1, 2)
            while first.weekday() >= 5:
                first += timedelta(days=1)
            if end_d < first:
                continue
            for row in self._year_rows(year, real=real):
                rate = _rate(row, now, real=real)
                if rate is not None and start_d <= rate.date <= end_d:
                    results.append(rate)
        results.sort(key=lambda r: r.date, reverse=True)
        return results

    def _year_rows(self, year: int, *, real: bool) -> list[dict[str, str]]:
        response = self._request(
            "GET",
            self._csv_url.format(year=year),
            params={
                "type": "daily_treasury_real_yield_curve" if real else "daily_treasury_yield_curve",
                "field_tdr_date_value": str(year),
                "_format": "csv",
            },
            headers=_HEADERS,
        )
        self._raise_for_status(response)
        rows = list(csv.DictReader(io.StringIO(response.text)))
        expected = "10 YR" if real else "10 Yr"
        if rows and ("Date" not in rows[0] or expected not in rows[0]):
            raise ProviderError(
                code="PROVIDER_ERROR",
                message=f"Unexpected Treasury CSV header: {list(rows[0])[:5]}",
                provider=self.name,
                retry_safe=False,
            )
        return rows

    def is_rate_limited(self, response: Any) -> bool:
        return isinstance(response, httpx.Response) and response.status_code == 429

    def cooldown_for(self, response: Any) -> float:
        return 60.0


def _rate(row: dict[str, str], now: datetime, *, real: bool) -> TreasuryRate | None:
    try:
        day = datetime.strptime(row.get("Date") or "", "%m/%d/%Y").date()
    except ValueError:
        return None
    values = {
        field: _safe_float(row.get(column.upper() if real else column))
        for column, field in _COLUMNS.items()
    }
    return TreasuryRate(date=day, **values, source=_SOURCE, fetched_at=now)
