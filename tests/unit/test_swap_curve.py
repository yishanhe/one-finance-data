"""Swap curves: hand-checked bootstrap, forwards, spreads, carry/roll."""

from __future__ import annotations

import math
from datetime import date
from types import SimpleNamespace
from typing import Any

import pytest

from onefinance.core.errors import InvalidArgumentError
from onefinance.core.swap_curve import build_swap_curve

FLAT_4 = [{"tenor_years": t, "par_rate_pct": 4.0} for t in (1, 2, 5, 10, 30)]


def caller(**overrides: Any) -> dict[str, Any]:
    inputs: dict[str, Any] = {
        "points": FLAT_4,
        "source": "caller_curve",
        "as_of": "2027-01-02",
        "licensing": "caller licensed",
        "treasury_points": [
            {"tenor_years": 1, "yield_pct": 3.5},
            {"tenor_years": 30, "yield_pct": 3.5},
        ],
        "treasury_source": "caller_treasury",
        "treasury_as_of": "2027-01-02",
        "floating_rate_pct": 3.0,
        "floating_source": "caller_floating",
    }
    inputs.update(overrides)
    return inputs


class TestBootstrap:
    def test_flat_par_curve_discount_factors(self) -> None:
        result = build_swap_curve(None, caller())
        by_tenor = {p.tenor_years: p for p in result.pillars}
        # Flat 4% semiannual par => DF(T) = 1.02^(-2T).
        assert by_tenor[10].discount_factor == pytest.approx(1.02**-20, abs=1e-9)
        assert by_tenor[1].discount_factor == pytest.approx(1.02**-2, abs=1e-9)
        # Continuous zero = 2*ln(1.02).
        assert by_tenor[10].zero_rate_pct_continuous == pytest.approx(
            2 * math.log(1.02) * 100, abs=1e-5
        )
        # Annuity from par identity: A = (1 - DF) / par.
        expected_annuity = (1 - 1.02**-20) / 0.04
        assert by_tenor[10].annuity_years == pytest.approx(expected_annuity, abs=1e-7)
        assert by_tenor[10].dv01_per_100_notional == pytest.approx(
            expected_annuity * 0.01, abs=1e-7
        )
        # 1y aged tenor (0.75y) is below the first pillar: roll null.
        assert result.status == "partial"
        assert "roll_down_aged_tenor_outside_curve:1y" in result.missing

    def test_two_pillar_annual_hand_bootstrap_and_forward(self) -> None:
        result = build_swap_curve(
            None,
            caller(
                points=[
                    {"tenor_years": 1, "par_rate_pct": 2.0},
                    {"tenor_years": 2, "par_rate_pct": 3.0},
                ],
                conventions={"fixed_frequency": 1},
                forwards=[{"start_years": 1, "tenor_years": 1}],
            ),
        )
        df1 = 1 / 1.02
        df2 = (1 - 0.03 * df1) / 1.03
        by_tenor = {p.tenor_years: p for p in result.pillars}
        assert by_tenor[1].discount_factor == pytest.approx(df1, abs=1e-9)
        assert by_tenor[2].discount_factor == pytest.approx(df2, abs=1e-9)
        forward = result.forwards[0]
        # 1y1y forward par = (DF1 - DF2) / DF2 (annual accrual 1).
        assert forward.forward_par_rate_pct == pytest.approx((df1 - df2) / df2 * 100, abs=1e-5)
        assert forward.annuity_years == pytest.approx(df2, abs=1e-8)

    def test_forward_beyond_curve_is_null_not_extrapolated(self) -> None:
        result = build_swap_curve(None, caller(forwards=[{"start_years": 25, "tenor_years": 10}]))
        assert result.forwards[0].forward_par_rate_pct is None
        assert result.forwards[0].reason is not None
        assert any("forward_outside_curve" in m for m in result.missing)
        assert result.status == "partial"


class TestSpreadCarryRoll:
    def test_swap_spread_and_carry(self) -> None:
        result = build_swap_curve(None, caller())
        by_tenor = {p.tenor_years: p for p in result.pillars}
        # 4.00 swap - 3.50 Treasury = +50bp at every tenor.
        assert by_tenor[10].swap_spread_bp == pytest.approx(50.0)
        assert by_tenor[10].treasury_yield_pct == pytest.approx(3.5)
        # Carry: (4 - 3)% x 0.25y = 25bp of notional.
        assert by_tenor[10].carry_bp_over_horizon == pytest.approx(25.0)
        # Flat curve: aged par equals par, roll-down is zero.
        assert by_tenor[10].aged_par_rate_pct == pytest.approx(4.0)
        assert by_tenor[10].roll_down_bp_of_notional == pytest.approx(0.0, abs=1e-9)
        assert by_tenor[10].carry_plus_roll_bp == pytest.approx(25.0)

    def test_roll_down_upward_curve(self) -> None:
        points = [
            {"tenor_years": 1, "par_rate_pct": 2.0},
            {"tenor_years": 5, "par_rate_pct": 4.0},
            {"tenor_years": 10, "par_rate_pct": 5.0},
        ]
        result = build_swap_curve(None, caller(points=points))
        by_tenor = {p.tenor_years: p for p in result.pillars}
        # Aged 9.75y par interpolates 5y->10y: 4 + (4.75/5)*1 = 4.95.
        assert by_tenor[10].aged_par_rate_pct == pytest.approx(4.95)
        # Receive-fixed roll-down positive on an upward curve.
        assert by_tenor[10].roll_down_bp_of_notional is not None
        assert by_tenor[10].roll_down_bp_of_notional > 0

    def test_treasury_date_mismatch_nulls_spread(self) -> None:
        result = build_swap_curve(None, caller(treasury_as_of="2026-01-02"))
        assert all(p.swap_spread_bp is None for p in result.pillars)
        assert any("date_mismatch" in m for m in result.missing)

    def test_no_floating_assumption_nulls_carry(self) -> None:
        result = build_swap_curve(
            None,
            caller(floating_rate_pct=None, fetch_sofr_floating=False),
        )
        assert all(p.carry_bp_over_horizon is None for p in result.pillars)
        assert result.floating.rate_pct is None
        assert "floating_rate" in result.missing


class TestSources:
    def test_supplement_origin_labelled(self) -> None:
        result = build_swap_curve(
            None,
            caller(
                points=[p for p in FLAT_4 if p["tenor_years"] != 5],
                supplement_points=[{"tenor_years": 5, "par_rate_pct": 4.1}],
            ),
        )
        origins = {p.tenor_years: p.origin for p in result.pillars}
        assert origins[5] == "caller_supplement"
        assert origins[10] == "caller_supplied"

    def test_caller_curve_requires_points(self) -> None:
        with pytest.raises(InvalidArgumentError, match="requires points"):
            build_swap_curve(None, {})

    def test_tenor_must_match_fixed_grid(self) -> None:
        with pytest.raises(InvalidArgumentError, match="whole number"):
            build_swap_curve(
                None,
                caller(
                    points=[
                        {"tenor_years": 1, "par_rate_pct": 4.0},
                        {"tenor_years": 2.25, "par_rate_pct": 4.0},
                    ]
                ),
            )

    def test_fred_dswp_discontinued_labelled(self) -> None:
        values = {"DSWP2": 1.10, "DSWP5": 1.36, "DSWP10": 1.71, "DSWP30": 2.07}

        class FakeClient:
            def get_macro_series(self, code: str, **kwargs: Any) -> Any:
                return SimpleNamespace(
                    observations=[SimpleNamespace(period=date(2016, 10, 28), value=values[code])]
                )

        result = build_swap_curve(
            FakeClient(),  # type: ignore[arg-type]
            {
                "curve_source": "fred_ice_dswp",
                "include_treasury_spread": False,
                "fetch_sofr_floating": False,
            },
        )
        assert result.curve.discontinued is True
        assert result.curve.as_of == date(2016, 10, 28)
        assert [p.tenor_years for p in result.pillars] == [2, 5, 10, 30]
        assert result.pillars[2].par_rate_pct == pytest.approx(1.71)
        assert result.pillars[2].origin == "fred:DSWP10"
        assert all(p.swap_spread_bp is None for p in result.pillars)
