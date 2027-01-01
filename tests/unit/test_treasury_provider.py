"""Unit tests for TreasuryProvider with mocked HTTP responses."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import httpx
import pytest

from onefinance.core.errors import ProviderError
from onefinance.providers.treasury import TreasuryProvider

_HEADER = (
    'Date,"1 Mo","1.5 Month","2 Mo","3 Mo","4 Mo","6 Mo","1 Yr","2 Yr","3 Yr",'
    '"5 Yr","7 Yr","10 Yr","20 Yr","30 Yr"\n'
)
_CSV = {
    2026: _HEADER
    + "01/05/2026,4.29,4.32,4.38,4.37,4.47,4.55,4.69,4.74,4.72,4.73,4.80,4.88,5.30,5.26\n"
    + "01/02/2026,4.30,,4.39,4.38,,4.56,4.70,4.75,4.73,4.74,4.81,4.89,5.31,5.27\n",
    2025: _HEADER
    + "12/31/2025,4.31,4.33,4.40,4.39,4.48,4.57,4.71,4.76,4.74,4.75,4.82,4.90,5.32,5.28\n"
    + "12/30/2025,4.32,4.34,4.41,4.40,4.49,4.58,4.72,4.77,4.75,4.76,4.83,4.91,5.33,5.29\n",
}


def _provider(seen: list[httpx.Request], body: str | None = None) -> TreasuryProvider:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        year = int(request.url.params["field_tdr_date_value"])
        return httpx.Response(200, request=request, text=body or _CSV[year])

    return TreasuryProvider(http_client=httpx.Client(transport=httpx.MockTransport(handler)))


class TestGetTreasuryRates:
    def test_range_across_years_newest_first(self) -> None:
        seen: list[httpx.Request] = []
        rates = _provider(seen).get_treasury_rates(date(2025, 12, 31), date(2026, 1, 2))

        assert [r.date for r in rates] == [date(2026, 1, 2), date(2025, 12, 31)]
        assert [r.url.params["field_tdr_date_value"] for r in seen] == ["2026", "2025"]
        assert seen[0].headers["User-Agent"].startswith("onefinance/")
        newest = rates[0]
        assert (newest.month_1, newest.month_2, newest.year_10, newest.year_30) == (
            4.30,
            4.39,
            4.89,
            5.27,
        )
        assert newest.source == "treasury"
        assert newest.month_1_5 is None and newest.month_4 is None
        assert (rates[1].month_1_5, rates[1].month_4) == (4.33, 4.48)

    def test_before_new_year_file_exists(self) -> None:
        # The mock serves no 2027 file. Jan 1–3 is a holiday followed by a weekend.
        rates = _provider([]).get_treasury_rates(date(2026, 1, 5), date(2027, 1, 3))
        assert [row.date for row in rates] == [date(2026, 1, 5)]

    def test_blank_cell_is_none(self) -> None:
        csv_text = _HEADER + "01/02/2026,,,,,,,,,,,,4.89,,\n"
        rate = _provider([], csv_text).get_treasury_rates(date(2026, 1, 2), date(2026, 1, 2))[0]
        assert rate.month_1 is None
        assert rate.year_10 == 4.89

    def test_unexpected_csv_raises(self) -> None:
        with pytest.raises(ProviderError, match="Unexpected Treasury CSV"):
            _provider([], "<html>\nnot csv\n").get_treasury_rates(
                date(2026, 1, 2), date(2026, 1, 2)
            )

    def test_real_curve_joins_exact_dates_and_maturities(self, tmp_path: Path) -> None:
        from onefinance.core.client import OneFinanceClient
        from tests.unit.test_cli_cache_metadata import invoke

        def handler(request: httpx.Request) -> httpx.Response:
            real = (
                'Date,"5 YR","7 YR","10 YR","20 YR"\n01/05/2026,1,,1.88,2.5\n01/06/2026,1,2,3,4\n'
            )
            body = (
                real
                if request.url.params["type"] == "daily_treasury_real_yield_curve"
                else _CSV[2026]
            )
            return httpx.Response(200, request=request, text=body)

        provider = TreasuryProvider(
            http_client=httpx.Client(transport=httpx.MockTransport(handler))
        )
        with OneFinanceClient(
            providers=[provider], cache_dir=tmp_path / "cache", audit=False
        ) as client:
            result = invoke(
                client,
                ["treasury", "--curve", "--real", "--start", "2026-01-02", "--end", "2026-01-06"],
            )
            series = result["data"]["inflation"]
            assert result["metadata"]["partial"] and series["local_interpolation"] is False
            real_only, paired, nominal_only = series["rows"]
            assert (
                real_only["date"] == "2026-01-06" and real_only["breakeven_pct"]["year_10"] is None
            )
            assert paired["breakeven_pct"]["year_10"] == 3.0
            assert paired["missing_real"] == ["year_7", "year_30"]
            assert paired["breakeven_pct"]["year_7"] is None
            assert nominal_only["real_pct"]["year_10"] is None
            assert client.get_treasury_curve("2026-01-02", "2026-01-06").inflation is None

    def test_real_curve_does_not_treat_nominal_csv_as_tips(self) -> None:
        with pytest.raises(ProviderError, match="Unexpected Treasury CSV"):
            _provider([]).get_real_treasury_rates(date(2026, 1, 2), date(2026, 1, 5))

    def test_supports_only_treasury_rates(self) -> None:
        assert set(_provider([]).supported_endpoints) == {"treasury_rates", "real_treasury_rates"}
