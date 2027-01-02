"""Fixed-income portfolios: ladder, mix, key-rate, stress and coverage."""

from __future__ import annotations

from typing import Any

import pytest

from onefinance.core.bond_portfolio import build_fixed_income_portfolio, rating_bucket
from onefinance.core.errors import InvalidArgumentError

FLAT_4 = {
    "points": [
        {"tenor_years": 1, "yield_pct": 4.0},
        {"tenor_years": 30, "yield_pct": 4.0},
    ],
    "source": "caller_flat",
    "as_of": "2027-01-02",
}


def portfolio(**overrides: Any) -> dict[str, Any]:
    inputs: dict[str, Any] = {
        "settlement_date": "2027-01-15",
        "benchmark": FLAT_4,
        "source": "caller_holdings",
        "holdings": [
            {
                "label": "par10",
                "par_amount": 1_000_000,
                "rating": "AA+",
                "sector": "financials",
                "bond": {
                    "coupon_rate_pct": 5.0,
                    "frequency": 2,
                    "maturity_date": "2037-01-15",
                    "yield_pct": 5.0,
                    "source": "caller",
                },
            },
            {
                "label": "zero5",
                "par_amount": 500_000,
                "rating": "BBB",
                "sector": "industrials",
                "bond": {
                    "coupon_rate_pct": 0.0,
                    "frequency": 0,
                    "maturity_date": "2032-01-15",
                    "yield_pct": 4.0,
                    "source": "caller",
                },
            },
        ],
    }
    inputs.update(overrides)
    return inputs


class TestAggregation:
    def test_weights_ladder_and_mix(self) -> None:
        result = build_fixed_income_portfolio(None, portfolio())
        zero_mv = 500_000 * (100 / 1.02**10) / 100
        total = 1_000_000 + zero_mv
        assert result.total_known_market_value == pytest.approx(total, abs=0.01)
        assert result.coverage_by_weight_pct == pytest.approx(100.0)
        assert result.priced_holdings == 2
        weights = {h.label: h.weight_pct for h in result.holdings}
        assert weights["par10"] == pytest.approx(1_000_000 / total * 100, abs=1e-3)
        # Ladder: 2027 has one semiannual coupon of 25k (Jul), 2032 zero
        # principal 500k plus par10 coupons, 2037 principal 1m.
        annual = {b.period: b for b in result.cash_flow_ladder_annual}
        assert annual["2027"].coupon == pytest.approx(25_000)
        assert annual["2028"].coupon == pytest.approx(50_000)
        assert annual["2032"].principal == pytest.approx(500_000)
        assert annual["2037"].principal == pytest.approx(1_000_000)
        assert annual["2037"].coupon == pytest.approx(25_000)
        quarterly = {b.period: b for b in result.cash_flow_ladder_quarterly}
        assert quarterly["2027Q3"].coupon == pytest.approx(25_000)
        assert result.ladder_coverage_pct == pytest.approx(100.0)
        rating = {b.bucket: b.weight_pct for b in result.rating_mix}
        assert rating["AA"] == pytest.approx(weights["par10"], abs=1e-3)
        assert rating["BBB"] == pytest.approx(weights["zero5"], abs=1e-3)
        sector = {b.bucket: b.weight_pct for b in result.sector_mix}
        assert set(sector) == {"financials", "industrials"}
        maturity = {b.bucket: b.weight_pct for b in result.maturity_mix}
        assert maturity["7-10y"] == pytest.approx(weights["par10"], abs=1e-3)
        assert maturity["3-5y"] == pytest.approx(weights["zero5"], abs=1e-3)

    def test_weighted_analytics_and_spread(self) -> None:
        result = build_fixed_income_portfolio(None, portfolio())
        zero_mv = 500_000 * (100 / 1.02**10) / 100
        w_par = 1_000_000 / (1_000_000 + zero_mv)
        par_mod = ((1.025 / 0.05) * (1 - 1.025**-20)) / 1.025
        expected_duration = w_par * par_mod + (1 - w_par) * (5 / 1.02)
        assert result.weighted_modified_duration == pytest.approx(expected_duration, abs=1e-4)
        assert result.weighted_yield_pct == pytest.approx(w_par * 5 + (1 - w_par) * 4, abs=1e-4)
        # Flat 4% benchmark: spreads 100bp and 0bp.
        assert result.weighted_spread_bp == pytest.approx(w_par * 100, abs=0.1)
        assert result.portfolio_dv01_amount is not None and result.portfolio_dv01_amount > 0
        key = {k.tenor_years: k for k in result.key_rate_exposure}
        assert key[10.0].dv01_amount is not None
        assert key[10.0].dv01_amount > (key[2.0].dv01_amount or 0)
        shares = sum(k.share_of_dv01_pct or 0 for k in result.key_rate_exposure)
        assert shares == pytest.approx(100.0, abs=2.0)

    def test_stress_full_reprice(self) -> None:
        result = build_fixed_income_portfolio(None, portfolio())
        stress = {s.name: s for s in result.stress}
        up = stress["parallel_+100bp"]
        down = stress["parallel_-100bp"]
        assert up.pnl_amount is not None and up.pnl_amount < 0
        assert down.pnl_amount is not None and down.pnl_amount > -up.pnl_amount
        # P&L magnitude tracks DV01 x 100bp within convexity slack.
        assert result.portfolio_dv01_amount is not None
        assert up.pnl_amount == pytest.approx(-result.portfolio_dv01_amount * 100, rel=0.08)
        assert stress["spread_widening_+50bp"].pnl_amount is not None
        assert stress["spread_widening_+50bp"].pnl_amount < 0
        assert stress["key_rate_10y_+50bp"].pnl_pct_of_priced_market_value is not None
        assert stress["key_rate_10y_+50bp"].pnl_pct_of_priced_market_value < 0


class TestCoverageAndBenchmark:
    def test_unpriced_holding_not_renormalised(self) -> None:
        inputs = portfolio()
        inputs["holdings"].append({"label": "mystery", "market_value": 200_000, "rating": "BB"})
        result = build_fixed_income_portfolio(None, inputs)
        assert result.unpriced_holdings == ["mystery"]
        assert result.status == "partial"
        zero_mv = 500_000 * (100 / 1.02**10) / 100
        expected_coverage = (1_000_000 + zero_mv) / (1_200_000 + zero_mv) * 100
        assert result.coverage_by_weight_pct == pytest.approx(expected_coverage, abs=1e-3)
        priced_weights = sum(h.weight_pct or 0 for h in result.holdings if h.priced)
        assert priced_weights == pytest.approx(expected_coverage, abs=1e-3)
        mystery = next(h for h in result.holdings if h.label == "mystery")
        assert mystery.unpriced_reason == "missing_bond_terms"
        assert mystery.clean_price is None
        # Rating mix still counts the unpriced BB weight.
        assert "BB" in {b.bucket for b in result.rating_mix}

    def test_caller_weight_basis(self) -> None:
        inputs = portfolio()
        for holding, weight in zip(inputs["holdings"], (70.0, 30.0), strict=True):
            del holding["par_amount"]
            holding["weight_pct"] = weight
        result = build_fixed_income_portfolio(None, inputs)
        assert result.weight_basis == "caller_weight_pct"
        assert result.coverage_by_weight_pct == pytest.approx(100.0)
        assert result.total_known_market_value is None
        assert result.portfolio_dv01_amount is None
        assert result.portfolio_dv01_per_100 is not None
        # No par scale: ladder amounts unknown, coverage zero not invented.
        assert result.cash_flow_ladder_annual == []
        assert result.ladder_coverage_pct == pytest.approx(0.0)
        assert all(s.pnl_amount is None for s in result.stress)
        assert all(s.pnl_pct_of_priced_market_value is not None for s in result.stress)

    def test_caller_benchmark_differences(self) -> None:
        inputs = portfolio(
            benchmark_portfolio={
                "label": "agg-like",
                "modified_duration": 6.0,
                "spread_bp": 40.0,
                "sector_mix_pct": {"financials": 50.0, "industrials": 50.0},
                "rating_mix_pct": {"AA": 50.0, "BBB": 50.0},
            }
        )
        result = build_fixed_income_portfolio(None, inputs)
        diff = result.benchmark_differences
        assert diff is not None and diff.basis == "caller_benchmark_portfolio"
        assert result.weighted_modified_duration is not None
        assert diff.modified_duration_diff == pytest.approx(
            result.weighted_modified_duration - 6.0, abs=1e-6
        )
        assert diff.sector_mix_diff_pct is not None
        assert diff.sector_mix_diff_pct["financials"] > 0
        assert diff.rating_mix_diff_pct is not None
        assert diff.rating_mix_diff_pct["BBB"] < 0

    def test_treasury_par_proxy_differences(self) -> None:
        result = build_fixed_income_portfolio(None, portfolio())
        diff = result.benchmark_differences
        assert diff is not None and diff.basis == "treasury_par_proxy"
        assert diff.sector_mix_diff_pct is None
        assert diff.spread_diff_bp == pytest.approx(result.weighted_spread_bp or 0, abs=1e-3)
        assert result.status == "partial"  # sector/rating benchmark mix missing
        assert "benchmark_sector_rating_mix" in result.missing

    def test_rating_buckets_and_errors(self) -> None:
        assert rating_bucket("AA+") == "AA"
        assert rating_bucket("Baa2") == "BBB"
        assert rating_bucket("Ba1") == "BB"
        assert rating_bucket("CCC-") == "CCC"
        assert rating_bucket(None) == "unrated"
        with pytest.raises(InvalidArgumentError):
            build_fixed_income_portfolio(None, {"holdings": []})
        mixed = portfolio()
        mixed["holdings"][1]["bond"]["currency"] = "EUR"
        with pytest.raises(InvalidArgumentError):
            build_fixed_income_portfolio(None, mixed)
