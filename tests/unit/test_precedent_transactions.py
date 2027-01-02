"""Precedent transactions (R096): EV, premium, LTM multiples, bias."""

from datetime import UTC, date, datetime, timedelta
from typing import Any, cast

import pytest

from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import BalanceSheet, CashFlow, IncomeStatement, PriceBar
from onefinance.core.precedent_transactions import build_precedent_transactions

NOW = datetime(2027, 1, 2, tzinfo=UTC)
ANN = date(2024, 2, 19)  # Monday; prior session Fri 2024-02-16


def bar(symbol: str, day: date, close: float, volume: int = 1000) -> PriceBar:
    return PriceBar(
        symbol=symbol,
        date=day,
        open=close,
        high=close,
        low=close,
        close=close,
        adj_close=close,
        volume=volume,
        source="fake",
        fetched_at=NOW,
    )


def sessions(symbol: str, end: date, closes: list[float]) -> list[PriceBar]:
    days: list[date] = []
    day = end
    while len(days) < len(closes):
        if day.weekday() < 5:
            days.append(day)
        day -= timedelta(days=1)
    return [bar(symbol, d, c) for d, c in zip(reversed(days), closes)]


def income(**kw: Any) -> IncomeStatement:
    base: dict[str, Any] = dict(
        symbol="TGT",
        period="ltm",
        revenue=10e9,
        cost_of_revenue=None,
        gross_profit=None,
        operating_income=2e9,
        net_income=1.5e9,
        eps_basic=None,
        eps_diluted=None,
        currency="USD",
        source="edgar",
        fetched_at=NOW,
        fiscal_date=date(2023, 12, 31),
        period_kind="ltm",
    )
    base.update(kw)
    return IncomeStatement(**base)


def balance(**kw: Any) -> BalanceSheet:
    base: dict[str, Any] = dict(
        symbol="TGT",
        period="ltm",
        total_assets=None,
        total_liabilities=None,
        total_equity=None,
        cash_and_equivalents=1e9,
        total_debt=4e9,
        currency="USD",
        source="edgar",
        fetched_at=NOW,
        fiscal_date=date(2023, 12, 31),
        shares_outstanding_end=100e6,
    )
    base.update(kw)
    return BalanceSheet(**base)


class FakeClient:
    def __init__(self, ltm_missing: bool = False) -> None:
        self.ltm_missing = ltm_missing
        self.price_calls: list[str] = []
        self.fin_calls: list[tuple[str, str, str, date | None]] = []

    def get_price_history(self, symbol: str, start: date, end: date, **kw: Any) -> list[PriceBar]:
        self.price_calls.append(symbol)
        if symbol == "TGT":
            return sessions("TGT", date(2024, 2, 16), [80.0] * 29 + [100.0])
        if symbol == "BUY":
            return sessions("BUY", date(2024, 2, 16), [50.0])
        raise AssertionError(symbol)

    def get_financials(
        self, symbol: str, statement: str, period: str, **kw: Any
    ) -> list[IncomeStatement | BalanceSheet | CashFlow]:
        self.fin_calls.append((symbol, statement, period, kw.get("as_of")))
        if statement == "income" and period == "ltm":
            return [income(revenue=None, operating_income=None)] if self.ltm_missing else [income()]
        if statement == "income" and period == "annual":
            return [income(period="2023-FY", period_kind="annual", eps_diluted=1.8)]
        if statement == "cashflow" and period == "annual":
            return [
                CashFlow(
                    symbol="TGT",
                    period="2023-FY",
                    operating_cash_flow=None,
                    capital_expenditure=None,
                    free_cash_flow=None,
                    dividends_paid=None,
                    currency="USD",
                    source="edgar",
                    fetched_at=NOW,
                    fiscal_date=date(2023, 12, 31),
                    depreciation_and_amortization=0.5e9,
                )
            ]
        if statement == "income" and period == "discrete":
            return [
                income(fiscal_date=date(2023, m, 28), eps_diluted=0.5, period_kind="quarterly")
                for m in (3, 6, 9, 12)
            ]
        if statement == "cashflow":
            return [
                CashFlow(
                    symbol="TGT",
                    period="ltm",
                    operating_cash_flow=None,
                    capital_expenditure=None,
                    free_cash_flow=None,
                    dividends_paid=None,
                    currency="USD",
                    source="edgar",
                    fetched_at=NOW,
                    fiscal_date=date(2023, 12, 31),
                    depreciation_and_amortization=0.5e9,
                )
            ]
        if statement == "balance":
            return [balance()]
        raise AssertionError((statement, period))


def build(inputs: dict[str, Any], client: Any = None) -> Any:
    return build_precedent_transactions(cast(Any, client or FakeClient()), inputs=inputs)


CASH_DEAL = {
    "target_name": "Target Co",
    "target_symbol": "TGT",
    "buyer_name": "Buyer Co",
    "buyer_symbol": "BUY",
    "announcement_date": "2024-02-19",
    "status": "closed",
    "cash_per_share": 130.0,
    "source": "8-K Item 1.01",
}


def test_complete_cash_deal_joins_ev_premium_and_multiples() -> None:
    result = build({"deals": [CASH_DEAL]})
    row = result.deals[0]
    assert row.offer_price_per_share.value == 130.0
    # equity = 130 x 100m filed shares; net debt = 4B - 1B; EV = 16B
    assert row.equity_value.value == 13e9
    assert "shares outstanding" in row.equity_value.basis
    assert row.assumed_net_debt.value == 3e9
    assert row.enterprise_value.value == 16e9
    assert row.unaffected_price.value == 100.0
    assert row.unaffected_date == date(2024, 2, 16)
    assert row.premium_pct == pytest.approx(30.0)
    assert row.vwap_sessions_used == 30
    assert row.premium_vwap_pct == pytest.approx((130 / ((80 * 29 + 100) / 30) - 1) * 100)
    assert row.ltm_revenue.value == 10e9
    assert row.ltm_ebitda.value == 2.5e9  # operating income + D&A, formula stated
    assert "operating income" in row.ltm_ebitda.basis
    assert row.ltm_eps_diluted.value == 2.0  # four discrete quarters
    assert row.ev_to_sales == pytest.approx(1.6)
    assert row.ev_to_ebitda == pytest.approx(6.4)
    assert row.price_to_earnings == pytest.approx(65.0)
    assert row.complete is True
    assert result.status == "ok"
    assert result.summary["premium_pct"].n == 1
    assert result.summary["premium_pct"].median == pytest.approx(30.0)


def test_ltm_is_point_in_time_day_before_announcement() -> None:
    client = FakeClient()
    build({"deals": [CASH_DEAL]}, client)
    assert all(as_of == date(2024, 2, 18) for *_, as_of in client.fin_calls)


def test_stock_deal_values_ratio_at_buyer_close() -> None:
    deal = {**CASH_DEAL, "cash_per_share": None, "exchange_ratio": 2.0}
    row = build({"deals": [deal]}).deals[0]
    assert row.offer_price_per_share.value == 100.0  # 2.0 x buyer close 50
    assert "exchange ratio" in row.offer_price_per_share.basis
    assert row.premium_pct == pytest.approx(0.0)


def test_private_target_lists_missing_terms_and_never_fills_zero() -> None:
    deal = {
        "target_name": "Private Co",
        "announcement_date": "2025-06-01",
        "status": "announced",
        "aggregate_equity_value": 2e9,
        "source": "press release",
    }
    result = build({"deals": [deal]})
    row = result.deals[0]
    assert row.target_public is False
    assert row.equity_value.value == 2e9
    assert row.enterprise_value.value is None  # net debt unknown, not zero
    assert set(row.missing_private_terms) == {
        "offer_price_per_share",
        "assumed_net_debt",
        "unaffected_price",
        "ltm_revenue",
        "ltm_ebitda",
        "ltm_eps_diluted",
    }
    assert row.complete is False
    assert result.summary["ev_to_sales"].n == 0
    assert result.summary["ev_to_sales"].median is None
    assert any("private" in w for w in result.sampling_bias.warnings)


def test_summary_uses_complete_rows_only_with_n_disclosed() -> None:
    incomplete = {
        "target_name": "Opaque Co",
        "announcement_date": "2025-01-01",
        "status": "closed",
        "aggregate_equity_value": 1e9,
        "assumed_net_debt": 0.0,
        "ltm_revenue": 1e9,
        "ltm_ebitda": 1e8,
    }
    result = build({"deals": [CASH_DEAL, incomplete]})
    stats = result.summary["ev_to_ebitda"]
    assert stats.n == 1  # incomplete row (no premium) excluded despite EV/EBITDA
    assert list(stats.excluded.values()) == ["incomplete_row"]
    assert result.sampling_bias.complete_rows == 1
    assert any("complete rows only" in w for w in result.sampling_bias.warnings)


def test_sampling_bias_discloses_partial_set_and_survivorship() -> None:
    result = build({"deals": [CASH_DEAL]})
    bias = result.sampling_bias
    assert bias.partial_set is True
    assert bias.by_status == {"closed": 1}
    assert any("partial deal set" in w for w in bias.warnings)
    assert any("survivorship" in w for w in bias.warnings)
    assert any("selection criteria not declared" in w for w in bias.warnings)


def test_declared_selection_and_terminated_deal_clear_warnings() -> None:
    deal = {**CASH_DEAL, "status": "terminated"}
    result = build(
        {
            "deals": [deal],
            "selection": {
                "criteria": "US bank mergers > $1B announced 2020-2025",
                "universe": "all such deals per caller screen",
                "partial": False,
            },
        }
    )
    warnings = result.sampling_bias.warnings
    assert not any("partial deal set" in w for w in warnings)
    assert not any("survivorship" in w for w in warnings)
    assert result.sampling_bias.selection_criteria is not None


def test_caller_only_mode_makes_no_provider_calls() -> None:
    client = FakeClient()
    deal = {
        **CASH_DEAL,
        "unaffected_price": 100.0,
        "aggregate_equity_value": 13e9,
        "assumed_net_debt": 3e9,
        "ltm_revenue": 10e9,
        "ltm_ebitda": 2.5e9,
        "ltm_eps_diluted": 2.0,
    }
    result = build({"deals": [deal], "include_provider": False}, client)
    assert client.price_calls == [] and client.fin_calls == []
    assert result.deals[0].complete is True
    assert result.coverage.provider_calls == 0


def test_delisted_target_uses_cik_for_financials_and_caller_price() -> None:
    client = FakeClient()
    deal = {
        "target_name": "Delisted Co",
        "target_cik": "CIK0001393612",
        "target_public": True,
        "buyer_symbol": "BUY",
        "announcement_date": "2024-02-19",
        "status": "closed",
        "exchange_ratio": 2.0,
        "unaffected_price": 80.0,
        "source": "merger 8-K",
    }
    row = build({"deals": [deal]}, client).deals[0]
    assert {c[0] for c in client.fin_calls} == {"CIK0001393612"}
    assert row.unaffected_price.value == 80.0
    assert row.unaffected_price.basis == "caller-stated unaffected price"
    assert row.premium_pct == pytest.approx(25.0)
    assert row.missing_private_terms == []


def test_lookback_sessions_moves_unaffected_date() -> None:
    row = build({"deals": [CASH_DEAL], "unaffected_lookback_sessions": 2}).deals[0]
    assert row.unaffected_price.value == 80.0
    assert row.unaffected_date == date(2024, 2, 15)


def test_invalid_inputs_raise() -> None:
    with pytest.raises(InvalidArgumentError):
        build({"deals": []})
    with pytest.raises(InvalidArgumentError):
        build({"deals": [CASH_DEAL], "unaffected_lookback_sessions": 0})
    with pytest.raises(InvalidArgumentError):
        build({})


def test_annual_fallback_when_ltm_unavailable_states_basis() -> None:
    row = build({"deals": [CASH_DEAL]}, FakeClient(ltm_missing=True)).deals[0]
    assert row.ltm_revenue.value == 10e9
    assert "latest annual" in row.ltm_revenue.basis
    assert "LTM unavailable" in row.ltm_revenue.basis
    assert row.ltm_ebitda.value == 2.5e9
    assert row.ltm_eps_diluted.value == 1.8
    assert row.complete is True
