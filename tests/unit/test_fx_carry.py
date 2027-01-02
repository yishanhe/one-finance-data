"""FX carry: hand-checked CIP, hedged/unhedged carry, conventions."""

from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from onefinance.core.errors import InvalidArgumentError
from onefinance.core.fx_carry import build_fx_carry


def fake_client(
    series: dict[str, list[tuple[str, float | None]]], quote_price: float = 151.0
) -> Any:
    def get_macro_series(code: str, limit: int = 120, no_cache: bool = False) -> Any:
        rows = series.get(code, [])
        return SimpleNamespace(
            observations=[
                SimpleNamespace(period=date.fromisoformat(d), value=v) for d, v in rows[:limit]
            ]
        )

    def get_quote(symbol: str, provider: str | None = None, no_cache: bool = False) -> Any:
        return SimpleNamespace(
            price=quote_price, timestamp=datetime(2027, 1, 14, 22, 0, tzinfo=UTC)
        )

    return SimpleNamespace(get_macro_series=get_macro_series, get_quote=get_quote)


USDJPY_SERIES: dict[str, list[tuple[str, float | None]]] = {
    "DEXJPUS": [("2027-01-15", 150.0), ("2027-01-14", 149.5)],
    "DGS3MO": [("2027-01-15", 4.4)],
    "IR3TIB01JPM156N": [("2026-12-01", 0.9)],
}


def inputs(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "pair": "USDJPY",
        "tenor_days": 90,
        "valuation_date": "2027-01-15",
    }
    payload.update(overrides)
    return payload


class TestFxCarry:
    def test_cip_implied_forward_and_carry_hand_checked(self) -> None:
        result = build_fx_carry(fake_client(USDJPY_SERIES), inputs())
        assert result.status == "ok"
        assert result.spot_used.rate == pytest.approx(150.0)
        assert result.spot_used.basis == "official_reference"
        assert result.market_close_spot is not None
        assert result.market_close_spot.rate == pytest.approx(151.0)
        assert result.spot_basis_divergence_pct == pytest.approx(100 * (151 / 150 - 1))
        assert result.rate_differential_pct == pytest.approx(3.5)
        years = 90 / 360
        cip = 150.0 * (1 + 0.009 * years) / (1 + 0.044 * years)
        assert result.forward_basis == "cip_implied"
        assert result.forward_rate == pytest.approx(cip)
        assert result.forward_points_pips == pytest.approx((cip - 150.0) / 0.01)
        assert result.cip_deviation_bp is None
        assert result.unhedged_carry_pct_annualized == pytest.approx(3.5)
        horizon = 100 * ((1 + 0.044 * years) / (1 + 0.009 * years) - 1)
        assert result.unhedged_carry_horizon_pct == pytest.approx(horizon)
        assert result.breakeven_spot_move_pct == pytest.approx(
            100 * ((1 + 0.009 * years) / (1 + 0.044 * years) - 1)
        )
        # Hedged excess is zero by construction under CIP.
        assert result.hedged_carry_horizon_pct == pytest.approx(0.0, abs=1e-9)
        assert result.forward_premium_pct_annualized == pytest.approx(100 * (cip / 150 - 1) / years)
        zero_move = next(s for s in result.scenarios if s.spot_move_pct == 0.0)
        assert zero_move.unhedged_total_return_pct == pytest.approx(horizon)

    def test_caller_forward_points_and_cip_deviation(self) -> None:
        result = build_fx_carry(
            fake_client(USDJPY_SERIES),
            inputs(forward_points_pips=-100.0, forward_source="caller_bank"),
        )
        # -100 pips x 0.01 = -1.00 yen.
        assert result.forward_rate == pytest.approx(149.0)
        assert result.forward_basis == "caller_points"
        years = 90 / 360
        cip = 150.0 * (1 + 0.009 * years) / (1 + 0.044 * years)
        assert result.cip_deviation_bp == pytest.approx(10000 * (149.0 / cip - 1))
        hedged = 100 * ((149.0 / 150.0) * (1 + 0.044 * years) / (1 + 0.009 * years) - 1)
        assert result.hedged_carry_horizon_pct == pytest.approx(hedged)

    def test_eurusd_direction_and_pip(self) -> None:
        series: dict[str, list[tuple[str, float | None]]] = {
            "DEXUSEU": [("2027-01-15", 1.08)],
            "ECBDFR": [("2027-01-15", 2.75)],
            "DGS3MO": [("2027-01-15", 4.4)],
            "IR3TIB01EZM156N": [("2026-01-01", 2.03)],  # stale, rejected
        }
        result = build_fx_carry(fake_client(series, quote_price=1.081), inputs(pair="EUR/USD"))
        assert result.pair == "EURUSD"
        assert result.pip_size == pytest.approx(0.0001)
        assert result.spot_used.rate == pytest.approx(1.08)
        # Long EUR funded in USD: differential is EUR rate minus USD rate.
        assert result.base_rate.series_code == "ECBDFR"
        assert result.base_rate.tenor_mismatch is True
        assert result.rate_differential_pct == pytest.approx(2.75 - 4.4)

    def test_inverted_caller_spot_rejected(self) -> None:
        with pytest.raises(InvalidArgumentError, match="reciprocal"):
            build_fx_carry(
                fake_client(USDJPY_SERIES),
                inputs(spot_basis="caller", caller_spot=1 / 150.0),
            )

    def test_missing_rates_stay_null_not_zero(self) -> None:
        result = build_fx_carry(
            None,
            inputs(
                spot_basis="caller",
                caller_spot=150.0,
                caller_spot_source="caller",
                include_market_close=False,
            ),
        )
        assert result.status == "partial"
        assert result.rate_differential_pct is None
        assert result.forward_rate is None
        assert result.unhedged_carry_pct_annualized is None
        assert "usd_rate" in result.missing and "jpy_rate" in result.missing
        assert all(s.unhedged_total_return_pct is None for s in result.scenarios)

    def test_caller_rates_and_option_vol_carry_to_vol(self) -> None:
        result = build_fx_carry(
            None,
            inputs(
                spot_basis="caller",
                caller_spot=150.0,
                base_rate_pct=5.0,
                base_rate_source="caller",
                quote_rate_pct=1.0,
                quote_rate_source="caller",
                option_vol_pct=8.0,
                option_vol_source="caller_atm",
                include_market_close=False,
                illustrative=True,
            ),
        )
        assert result.rate_differential_pct == pytest.approx(4.0)
        assert result.carry_to_vol == pytest.approx(0.5)
        assert result.carry_to_vol_basis == "option_vol_caller"
        assert result.illustrative is True

    def test_cross_pair_derived_from_usd_legs(self) -> None:
        series: dict[str, list[tuple[str, float | None]]] = {
            "DEXUSEU": [("2027-01-15", 1.08)],
            "DEXJPUS": [("2027-01-15", 150.0)],
            "ECBDFR": [("2027-01-15", 2.75)],
            "IR3TIB01JPM156N": [("2026-12-01", 0.9)],
            "IR3TIB01EZM156N": [("2026-01-01", 2.03)],
        }
        result = build_fx_carry(fake_client(series), inputs(pair="EURJPY"))
        assert result.spot_used.basis == "derived_cross"
        assert result.spot_used.rate == pytest.approx(150.0 * 1.08)
        assert result.pip_size == pytest.approx(0.01)

    def test_invalid_pair_and_unsupported_currency(self) -> None:
        with pytest.raises(InvalidArgumentError):
            build_fx_carry(None, inputs(pair="USDUSD"))
        with pytest.raises(InvalidArgumentError, match="unsupported"):
            build_fx_carry(None, inputs(pair="USDXXX"))
