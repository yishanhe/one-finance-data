"""20-F and 6-K company facts: currency, period, routing and conversion rules."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

import pytest

from onefinance.core.client import OneFinanceClient
from onefinance.core.errors import AllProvidersFailedError, InvalidArgumentError
from onefinance.core.models import BalanceSheet, IncomeStatement
from onefinance.core.valuation import load_balance
from onefinance.indicators.historical import historical_rows
from onefinance.providers.edgar import SecEdgarProvider

CIK = "0000320193"
TICKERS = {"0": {"cik_str": 320193, "ticker": "AAPL", "title": "Example plc"}}
ANNUAL = dict(
    start="2024-01-01",
    end="2024-12-31",
    form="20-F",
    fp="FY",
    fy=2024,
    filed="2025-03-01",
    accn="0000320193-25-000001",
)
PRIOR = dict(ANNUAL, start="2023-01-01", end="2023-12-31")
INTERIM = dict(
    end="2025-06-30", form="6-K", fp="Q2", fy=2025, filed="2025-08-01", accn="0000320193-25-000002"
)


def _payload(currency: str = "CNY", *, comparative_usd: bool = False) -> Any:
    def money(current: float, prior: float) -> dict[str, Any]:
        units = {currency: [dict(ANNUAL, val=current), dict(PRIOR, val=prior)]}
        if currency != "USD":
            # A convenience translation normally covers the latest year only.
            units["USD"] = [dict(ANNUAL, val=current / 7)]
            if comparative_usd:
                units["USD"].append(dict(PRIOR, val=prior / 7))
        return {"units": units}

    def instant(current: float, prior: float) -> dict[str, Any]:
        units = money(current, prior)["units"]
        return {
            "units": {
                unit: [{k: v for k, v in fact.items() if k != "start"} for fact in facts]
                for unit, facts in units.items()
            }
        }

    revenue = money(700, 600)
    revenue["units"][currency] += [
        dict(INTERIM, start="2025-04-01", val=200),
        dict(INTERIM, start="2025-01-01", val=390),
    ]
    return {
        "facts": {
            "ifrs-full": {
                "Revenue": revenue,
                "Assets": instant(1000, 900),
                "EquityAttributableToOwnersOfParent": instant(500, 300),
                "ProfitLossAttributableToOwnersOfParent": money(70, 60),
                "DilutedEarningsLossPerShare": {
                    "units": {f"{currency}/shares": [dict(ANNUAL, val=0.7)]}
                },
                "AdjustedWeightedAverageShares": {"units": {"shares": [dict(ANNUAL, val=100)]}},
            }
        }
    }


def _provider(payload: Any) -> SecEdgarProvider:
    provider = SecEdgarProvider()

    def get(url: str) -> Any:
        if "company_tickers" in url:
            return TICKERS
        return {} if "submissions" in url else payload

    provider._get_json = Mock(side_effect=get)  # type: ignore[method-assign]
    return provider


def _client(tmp_path: Path, payload: Any) -> OneFinanceClient:
    return OneFinanceClient(_provider(payload), cache_dir=tmp_path, audit=False)


def test_reported_currency_and_periods() -> None:
    provider = _provider(_payload())
    latest, prior = provider.get_financials("AAPL", "income", "annual")
    assert isinstance(latest, IncomeStatement) and isinstance(prior, IncomeStatement)
    assert (latest.currency, latest.revenue, latest.eps_diluted) == ("CNY", 700, 0.7)
    assert prior.revenue == 600
    ref = latest.citations["revenue"]
    assert (ref.tag, ref.unit, ref.form) == ("ifrs-full:Revenue", "CNY", "20-F")
    assert latest.citations["eps_diluted"].split_basis == ANNUAL["accn"]
    (quarter,) = provider.get_financials("AAPL", "income", "quarterly")
    assert isinstance(quarter, IncomeStatement)
    assert quarter.revenue == 200 and quarter.fiscal_start == date(2025, 4, 1)


def test_ambiguous_currency_is_a_gap() -> None:
    provider = _provider(_payload(comparative_usd=True))
    (row,) = provider.get_financials("AAPL", "income", "quarterly")
    assert row.currency == "CNY"
    # Both currencies cover every annual period, so neither is the reporting unit.
    with pytest.raises(Exception, match="AAPL"):
        provider.get_financials("AAPL", "income", "annual")


def test_default_routing_never_prefers_foreign_facts(tmp_path: Path) -> None:
    with _client(tmp_path, _payload("USD")) as client:
        with pytest.raises(AllProvidersFailedError) as caught:
            client.get_financials("AAPL")
        assert caught.value.effective_code == "DATA_NOT_FOUND"
        # The refusal must not bench or negative-cache an explicit request.
        assert client.get_financials("AAPL", provider="edgar")[0].source == "edgar"
        assert client.get_financials("AAPL", as_of="2025-06-02")[0].source == "edgar"

        edgar_sheet = client.get_financials("AAPL", "balance", "ltm", provider="edgar")[0]
        assert isinstance(edgar_sheet, BalanceSheet)
        newer = edgar_sheet.model_copy(
            update=dict(source="yfinance", fiscal_date=date(2025, 9, 30), citations={})
        )
        with patch.object(
            client,
            "get_financials",
            side_effect=lambda *_, provider=None, **__: [edgar_sheet if provider else newer],
        ):
            assert load_balance(client, "AAPL", False) is newer


@pytest.mark.parametrize(
    ("currency", "reason"),
    [("CNY", "fx_conversion_required"), ("USD", "listing_conversion_required")],
)
def test_historical_price_ratios_need_conversions(
    tmp_path: Path, currency: str, reason: str
) -> None:
    end = date(2025, 6, 2)
    with (
        _client(tmp_path, _payload(currency)) as client,
        patch.object(client, "get_corporate_actions", return_value=[]),
    ):
        fields = {"net_margin", "return_on_equity", "pe_ratio"}
        row = historical_rows(client, "AAPL", [end], [], fields, False)[end]
    assert row["values"] == pytest.approx(
        dict(net_margin=0.1, return_on_equity=70 / 400, pe_ratio=None)
    )
    assert row["exclusions"]["pe_ratio"] == reason


CONVERSION = dict(
    symbol="AAPL",
    cik=CIK,
    fiscal_date="2024-12-31",
    known_from="2025-01-02",
    source="Example FX table",
    currency="CNY",
    usd_per_unit=0.14,
    fx_basis="period_average",
    shares_per_listed_unit=8.0,
)


@pytest.mark.parametrize(
    ("metric", "patch_", "value", "reason"),
    [
        ("revenue", {}, 98, None),
        ("eps_diluted", {}, 0.784, None),
        ("weighted_avg_shares_diluted", {}, 12.5, None),
        ("revenue", None, None, "fx_conversion_required"),
        ("revenue", {"known_from": "2025-07-01"}, None, "fx_conversion_required"),
        ("revenue", {"fx_basis": "period_end"}, None, "fx_conversion_required"),
        ("total_assets", {}, None, "fx_conversion_required"),
        ("total_assets", {"fx_basis": "period_end"}, 140, None),
        ("eps_diluted", {"shares_per_listed_unit": None}, None, "listing_conversion_required"),
        ("revenue", {"cik": "0000000001"}, None, "conversion_identity_mismatch"),
        ("revenue", {"currency": "EUR"}, None, "conversion_identity_mismatch"),
    ],
)
def test_sector_conversion(
    tmp_path: Path,
    metric: str,
    patch_: dict[str, Any] | None,
    value: float | None,
    reason: str | None,
) -> None:
    roster = _roster([] if patch_ is None else [CONVERSION | patch_])
    with _client(tmp_path, _payload()) as client:
        result = client.get_sector_comparison(
            "tech", roster, [2024], known_at="2025-06-02", metric=metric
        )
    (year,) = result["data"]["years"]
    if reason:
        assert not year["rows"]
        (gap,) = year["missing"]
        assert gap["missing_reason"] == reason and "reported_value" in gap
        return
    (row,) = year["rows"]
    assert row["value"] == pytest.approx(value)
    assert row["reported_value"] != row["value"] and row["conversion"]["source"]
    assert row["conversion_formula"].startswith("reported_value ")


def _roster(conversions: list[dict[str, Any]]) -> dict[str, Any]:
    return dict(
        source="Example",
        coverage="partial",
        coverage_start="2024-01-01",
        coverage_end="2025-12-31",
        intervals=[
            dict(
                issuer_id="1",
                symbol="AAPL",
                cik=CIK,
                sector="Tech",
                effective_from="2024-01-01",
                known_from="2024-01-01",
            )
        ],
        conversions=conversions,
    )


@pytest.mark.parametrize(
    "conversions",
    [
        [CONVERSION, CONVERSION],
        [CONVERSION | {"fx_basis": None}],
        [CONVERSION | {"currency": "USD"}],
        [CONVERSION | {"known_from": "2024-06-30"}],
        [CONVERSION | {"usd_per_unit": None, "fx_basis": None, "shares_per_listed_unit": None}],
    ],
)
def test_reject_invalid_conversions(tmp_path: Path, conversions: list[dict[str, Any]]) -> None:
    with _client(tmp_path, _payload()) as client, pytest.raises(InvalidArgumentError):
        client.get_sector_comparison("tech", _roster(conversions), [2024], known_at="2025-06-02")
