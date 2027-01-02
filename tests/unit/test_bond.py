"""Bond relative value: hand-checked pricing, accrued, duration and spreads."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from typing import Any

import pytest

from onefinance.core.bond import IdentifierInput, build_bond_relative_value, resolve_identifier
from onefinance.core.errors import InvalidArgumentError

FLAT_4 = {
    "points": [
        {"tenor_years": 1, "yield_pct": 4.0},
        {"tenor_years": 30, "yield_pct": 4.0},
    ],
    "source": "caller_flat",
    "as_of": "2027-01-02",
}


def bond(**overrides: Any) -> dict[str, Any]:
    terms: dict[str, Any] = {
        "coupon_rate_pct": 5.0,
        "frequency": 2,
        "maturity_date": "2037-01-15",
        "settlement_date": "2027-01-15",
        "day_count": "ACT/ACT",
        "yield_pct": 5.0,
        "source": "caller_terms",
    }
    terms.update(overrides)
    return {"bond": terms, "benchmark": FLAT_4}


class TestPricing:
    def test_par_bond_on_coupon_date(self) -> None:
        result = build_bond_relative_value(None, bond())
        assert result.clean_price == pytest.approx(100.0, abs=1e-6)
        assert result.accrued_interest == 0.0
        assert result.dirty_price == pytest.approx(100.0, abs=1e-6)
        assert len(result.cash_flows) == 20
        assert result.cash_flows[-1].total == 102.5
        # Par Macaulay: ((1+y/m)/y) * (1 - (1+y/m)^-n), y=5%, m=2, n=20.
        expected = (1.025 / 0.05) * (1 - 1.025**-20)
        assert result.macaulay_duration_years == pytest.approx(expected, abs=1e-6)
        assert result.modified_duration == pytest.approx(expected / 1.025, abs=1e-6)
        assert result.dv01_per_100 == pytest.approx(expected / 1.025 * 100 * 0.0001, abs=1e-6)
        assert result.current_yield_pct == pytest.approx(5.0)
        assert result.status == "ok"

    def test_zero_coupon_hand_price_and_duration(self) -> None:
        result = build_bond_relative_value(
            None,
            bond(
                coupon_rate_pct=0.0,
                frequency=0,
                maturity_date="2032-01-15",
                yield_pct=4.0,
            ),
        )
        # 100 / 1.02^10 semiannual periods.
        assert result.clean_price == pytest.approx(100 / 1.02**10, abs=1e-5)
        assert result.accrued_interest == 0.0
        assert result.macaulay_duration_years == pytest.approx(5.0, abs=1e-5)
        assert result.modified_duration == pytest.approx(5 / 1.02, abs=1e-5)
        # Zero convexity: T(T + 1/m) / (1 + y/m)^2.
        assert result.convexity == pytest.approx(5 * 5.5 / 1.02**2, abs=1e-4)
        assert result.current_yield_pct is None
        assert len(result.cash_flows) == 1

    def test_premium_bond_and_yield_roundtrip(self) -> None:
        priced = build_bond_relative_value(
            None, bond(coupon_rate_pct=6.0, maturity_date="2032-01-15", yield_pct=4.0)
        )
        # 3 * a-angle-10 at 2% + 100/1.02^10.
        annuity = (1 - 1.02**-10) / 0.02
        assert priced.clean_price == pytest.approx(3 * annuity + 100 / 1.02**10, abs=1e-5)
        solved = build_bond_relative_value(
            None,
            bond(
                coupon_rate_pct=6.0,
                maturity_date="2032-01-15",
                yield_pct=None,
                clean_price=priced.clean_price,
            ),
        )
        assert solved.yield_to_maturity_pct == pytest.approx(4.0, abs=1e-5)
        assert solved.price_basis == "caller_clean_price"

    def test_discount_bond_below_par(self) -> None:
        result = build_bond_relative_value(None, bond(coupon_rate_pct=3.0, yield_pct=5.0))
        assert result.clean_price < 100
        assert result.current_yield_pct is not None
        assert result.current_yield_pct < result.yield_to_maturity_pct


class TestAccrued:
    def test_thirty_360_quarter(self) -> None:
        result = build_bond_relative_value(
            None, bond(day_count="30/360", settlement_date="2027-04-15")
        )
        # Previous coupon 2027-01-15; three 30/360 months at 5% on 100.
        assert result.previous_coupon_date == date(2027, 1, 15)
        assert result.accrued_interest == pytest.approx(1.25, abs=1e-9)
        assert result.dirty_price == pytest.approx(result.clean_price + 1.25, abs=1e-6)

    def test_act_act_actual_days(self) -> None:
        result = build_bond_relative_value(None, bond(settlement_date="2027-04-15"))
        # 90 actual days of the 181-day Jan 15 -> Jul 15 period, coupon 2.5.
        assert result.accrued_interest == pytest.approx(2.5 * 90 / 181, abs=1e-6)

    def test_act_360(self) -> None:
        result = build_bond_relative_value(
            None, bond(day_count="ACT/360", settlement_date="2027-04-15")
        )
        assert result.accrued_interest == pytest.approx(5.0 * 90 / 360, abs=1e-9)


class TestSpreadShocksCalls:
    def test_benchmark_spread_flat_curve(self) -> None:
        result = build_bond_relative_value(None, bond())
        assert result.benchmark is not None
        assert result.benchmark.interpolated_yield_pct == pytest.approx(4.0)
        assert result.benchmark.spread_bp == pytest.approx(100.0, abs=1e-4)
        assert result.benchmark.source == "caller_flat"
        assert result.benchmark.as_of == date(2027, 1, 2)

    def test_spread_input_prices_bond(self) -> None:
        result = build_bond_relative_value(None, bond(yield_pct=None, spread_bp=150.0))
        assert result.yield_to_maturity_pct == pytest.approx(5.5, abs=1e-9)
        assert result.price_basis == "benchmark_plus_caller_spread"
        assert result.benchmark is not None
        assert result.benchmark.spread_bp == pytest.approx(150.0, abs=1e-4)

    def test_parallel_shocks_full_reprice_vs_approx(self) -> None:
        inputs = bond()
        inputs["shocks_bp"] = [100.0, -100.0]
        result = build_bond_relative_value(None, inputs)
        up, down = result.shocks
        assert up.price_change_pct < 0 < down.price_change_pct
        # Convexity: gain on -100bp exceeds loss on +100bp.
        assert down.price_change_per_100 > -up.price_change_per_100
        assert up.duration_convexity_approx_pct == pytest.approx(up.price_change_pct, abs=0.05)
        assert up.method == "full_reprice"

    def test_key_rate_dv01_sums_to_dv01(self) -> None:
        result = build_bond_relative_value(None, bond())
        total = sum(k.dv01_per_100 for k in result.key_rate_dv01)
        assert total == pytest.approx(result.dv01_per_100, rel=0.02)
        shares = [k.share_of_dv01_pct or 0 for k in result.key_rate_dv01]
        assert sum(shares) == pytest.approx(100.0, abs=2.0)
        # A 10y bond loads mainly the 10y key tenor.
        by_tenor = {k.tenor_years: k.dv01_per_100 for k in result.key_rate_dv01}
        assert by_tenor[10.0] == max(by_tenor.values())
        assert result.key_rate_shocks
        assert all(s.price_change_pct <= 0 for s in result.key_rate_shocks)
        assert next(s for s in result.key_rate_shocks if s.tenor_years == 10.0).price_change_pct < 0

    def test_callable_yield_to_worst(self) -> None:
        result = build_bond_relative_value(
            None,
            bond(
                coupon_rate_pct=6.0,
                maturity_date="2032-01-15",
                clean_price=108.0,
                yield_pct=None,
                call_schedule=[{"date": "2029-01-15", "price": 100.0}],
            ),
        )
        assert len(result.calls) == 1
        assert result.calls[0].yield_to_call_pct < result.yield_to_maturity_pct
        assert result.yield_to_worst_pct == pytest.approx(result.calls[0].yield_to_call_pct)
        assert result.oas_bp is None
        assert any("OAS is not computed" in d for d in result.disclosures)


class TestIdentifierAndModes:
    def test_cusip_and_isin_check_digits(self) -> None:
        cusip = resolve_identifier(IdentifierInput(type="cusip", value="037833100"))
        assert cusip.format_valid and cusip.check_digit_valid
        assert cusip.cusip_issuer_number == "037833"
        assert cusip.reference_data_available is False
        isin = resolve_identifier(IdentifierInput(type="isin", value="US0378331005"))
        assert isin.format_valid and isin.check_digit_valid
        assert isin.country == "US"
        bad = resolve_identifier(IdentifierInput(type="cusip", value="037833101"))
        assert bad.format_valid and bad.check_digit_valid is False

    def test_invalid_identifier_flagged_not_fatal(self) -> None:
        result = build_bond_relative_value(
            None, bond(identifier={"type": "cusip", "value": "037833101"})
        )
        assert result.status == "partial"
        assert "identifier_check_digit" in result.missing
        assert result.clean_price == pytest.approx(100.0, abs=1e-6)

    def test_treasury_par_reference_constructed(self) -> None:
        result = build_bond_relative_value(
            None,
            {
                "mode": "treasury_par_reference",
                "tenor_years": 10,
                "settlement_date": "2027-01-15",
                "benchmark": FLAT_4,
            },
        )
        assert result.constructed is True
        assert result.coupon_rate_pct == pytest.approx(4.0)
        assert result.clean_price == pytest.approx(100.0, abs=1e-6)
        assert result.maturity_date == date(2037, 1, 15)
        assert any("not a traded security" in d for d in result.disclosures)

    def test_fetched_treasury_curve_benchmark(self) -> None:
        curve = SimpleNamespace(
            yields_pct={"year_2": 3.5, "year_10": 4.5, "year_30": 5.0},
            source="treasury",
            as_of=date(2027, 1, 2),
        )
        client = SimpleNamespace(get_treasury_curve=lambda no_cache=False: curve)
        inputs = bond()
        del inputs["benchmark"]
        result = build_bond_relative_value(client, inputs)  # type: ignore[arg-type]
        assert result.benchmark is not None
        assert result.benchmark.source == "treasury"
        # 10y maturity interpolates to the 10y point.
        assert result.benchmark.interpolated_yield_pct == pytest.approx(4.5, abs=0.05)
        assert result.benchmark.spread_bp == pytest.approx(50.0, abs=5.0)

    def test_missing_benchmark_is_partial_not_zero(self) -> None:
        inputs = bond()
        del inputs["benchmark"]
        result = build_bond_relative_value(None, inputs)
        assert result.benchmark is None
        assert result.status == "partial"
        assert any(m.startswith("benchmark_curve") for m in result.missing)

    def test_errors(self) -> None:
        with pytest.raises(InvalidArgumentError):
            build_bond_relative_value(None, bond(yield_pct=None))
        with pytest.raises(InvalidArgumentError):
            build_bond_relative_value(None, bond(settlement_date="2037-01-15"))
        with pytest.raises(InvalidArgumentError):
            build_bond_relative_value(None, {"mode": "caller_terms"})
        with pytest.raises(InvalidArgumentError):
            build_bond_relative_value(None, bond(frequency=3))
