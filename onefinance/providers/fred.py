"""FRED/ALFRED provider: keyless macro series CSV downloads.

Current-vintage observations come from ``fredgraph.csv``; a vintage date
switches to ALFRED's ``alfredgraph.csv``, which returns values as known
on that date. No API key is used. Unknown or withdrawn codes (for
example ISM's NAPM) answer 404 with an HTML page, mapped to
``NotSupportedError`` so the router does not bench the provider.
"""

from __future__ import annotations

import csv
import io
from datetime import date
from typing import Any

import httpx

from onefinance.core.errors import NotSupportedError, ProviderError
from onefinance.core.macro_series import RawObservation
from onefinance.providers._http import HttpProviderMixin
from onefinance.providers._utils import utc_now
from onefinance.providers.base import BaseProvider

_SOURCE = "fred"
_CURRENT_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv"
_VINTAGE_URL = "https://alfred.stlouisfed.org/graph/alfredgraph.csv"
# No explicit User-Agent: FRED stalls requests carrying an unfamiliar
# agent string (observed 2027-01-02: onefinance UA read-times-out while
# the httpx default answers in seconds).


class FredProvider(HttpProviderMixin, BaseProvider):
    """Provider adapter for FRED/ALFRED macro time series."""

    name = _SOURCE
    _default_rate_limit_cooldown_s = 120.0

    def __init__(
        self,
        *,
        timeout: float = 15.0,
        http_client: httpx.Client | None = None,
        current_url: str = _CURRENT_URL,
        vintage_url: str = _VINTAGE_URL,
    ) -> None:
        super().__init__(timeout=timeout, http_client=http_client)
        self._current_url = current_url
        self._vintage_url = vintage_url

    def is_rate_limited(self, response: Any) -> bool:
        return isinstance(response, httpx.Response) and response.status_code == 429

    def cooldown_for(self, response: Any) -> float:
        return 120.0

    def get_macro_observations(
        self,
        code: str,
        start: date,
        end: date,
        vintage_date: date | None = None,
    ) -> list[RawObservation]:
        """Fetch raw observations for *code* in ``[start, end]``.

        With *vintage_date*, ALFRED returns the values as known on that
        date; periods not yet released then are simply absent.
        """
        now = utc_now()
        params: dict[str, str] = {
            "id": code,
            "cosd": start.isoformat(),
            "coed": end.isoformat(),
        }
        url = self._current_url
        if vintage_date is not None:
            url = self._vintage_url
            params["vintage_date"] = vintage_date.isoformat()
        response = self._request("GET", url, params=params)
        if response.status_code == 404:
            raise NotSupportedError(self.name, "macro_series")
        self._raise_for_status(response, include_body=False)
        rows = list(csv.reader(io.StringIO(response.text)))
        if not rows or not rows[0] or rows[0][0] != "observation_date":
            raise ProviderError(
                code="PROVIDER_ERROR",
                message=f"Unexpected FRED CSV header for {code}",
                provider=self.name,
                retry_safe=False,
            )
        results: list[RawObservation] = []
        for row in rows[1:]:
            if len(row) < 2 or not row[0]:
                continue
            try:
                period = date.fromisoformat(row[0])
            except ValueError:
                continue
            text = row[1].strip()
            if text in ("", "."):
                results.append(
                    RawObservation(
                        period=period,
                        value=None,
                        state="missing_reported",
                        source=_SOURCE,
                        fetched_at=now,
                    )
                )
                continue
            try:
                value = float(text)
            except ValueError:
                continue
            results.append(
                RawObservation(
                    period=period,
                    value=value,
                    state="observed",
                    source=_SOURCE,
                    fetched_at=now,
                )
            )
        return results
