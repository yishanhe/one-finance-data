"""Bond futures basis: hand-checked gross/net basis, CTD, implied repo."""

from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from onefinance.core.bond_futures_basis import build_bond_futures_basis
from onefinance.core.errors import InvalidArgumentError


def basket_item(label: str, **overrides: Any) -> dict[str, Any]:
    item: dict[str, Any] = {
        "label": label,
        "bond": {
            "coupon_rate_pct": 4.0,
            "frequency": 2,
            "maturity_date": "2037-01-15",
            "day_count": "ACT/ACT",
            "clean_price": 98.0,
            "source": "caller_terms",
        },
        "conversion_factor": 0.92,
        "conversion_factor_source": "caller_cme_table",
        "repo_rate_pct": 4.0,
        "repo_source": "caller_repo",
    }
    item.update(overrides)
    return item


def inputs(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "contract_label": "ZNH27 illustrative",
        "futures_price": 105.0,
        "futures_price_source": "caller_settlement",
        "valuation_date": "2027-01-15",
        "delivery_date": "2027-04-15",
        "basket": [
            basket_item("A"),
            basket_item(
                "B",
                bond={
                    "coupon_rate_pct": 6.0,
                    "frequency": 2,
                    "maturity_date": "2037-01-15",
                    "day_count": "ACT/ACT",
                    "clean_price": 104.0,
                    "source": "caller_terms",
                },
                conversion_factor=0.98,
            ),
        ],
    }
    payload.update(overrides)
    return payload


class TestBasis:
    def test_hand_checked_gross_net_implied_and_ctd(self) -> None:
        result = build_bond_futures_basis(None, inputs())
        a, b = result.basket
        # A: gross = 98 - 105*0.92 = 1.4. Accrued at delivery:
        # coupon 2.0 x 90/181 days. Financing 98 x 4% x 90/360 = 0.98.
        accrued_a = 2.0 * 90 / 181
        carry_a = accrued_a - 0.98
        assert a.gross_basis_per_100 == pytest.approx(1.4)
        assert a.accrued_at_delivery == pytest.approx(accrued_a, abs=1e-6)
        assert a.carry_per_100 == pytest.approx(carry_a, abs=1e-6)
        assert a.net_basis_per_100 == pytest.approx(1.4 - carry_a, abs=1e-6)
        assert a.invoice_price_per_100 == pytest.approx(105 * 0.92 + accrued_a)
        proceeds = 105 * 0.92 + accrued_a
        assert a.implied_repo_pct == pytest.approx((proceeds / 98 - 1) * 360 / 90 * 100, abs=1e-5)
        # B: gross = 104 - 105*0.98 = 1.1; carry larger, net lowest.
        accrued_b = 3.0 * 90 / 181
        assert b.gross_basis_per_100 == pytest.approx(1.1)
        assert b.net_basis_per_100 == pytest.approx(
            1.1 - (accrued_b - 104 * 0.04 * 90 / 360), abs=1e-6
        )
        assert result.cheapest_to_deliver == "B"
        assert result.ctd_basis == "lowest_net_basis"
        assert b.is_cheapest_to_deliver is True
        assert result.days_to_delivery == 90
        assert result.status == "ok"
        # Futures DV01 = CTD DV01 / CF; hedge ratio of CTD = CF.
        assert result.futures_dv01_per_100_notional == pytest.approx(
            b.dv01_per_100 / 0.98, abs=1e-7
        )
        assert b.hedge_ratio_per_100_face == pytest.approx(0.98, abs=1e-6)

    def test_coupon_paid_before_delivery_in_carry(self) -> None:
        result = build_bond_futures_basis(
            None,
            inputs(delivery_date="2027-08-15", basket=[basket_item("A")]),
        )
        a = result.basket[0]
        # Jul 15 coupon 2.0 received; accrued Aug 15 = 2 x 31/184.
        assert a.coupons_to_delivery == pytest.approx(2.0)
        assert a.accrued_at_delivery == pytest.approx(2.0 * 31 / 184, abs=1e-6)

    def test_no_repo_nulls_net_and_implied_gross_ctd_provisional(self) -> None:
        payload = inputs()
        for item in payload["basket"]:
            item["repo_rate_pct"] = None
            item["repo_source"] = None
        result = build_bond_futures_basis(None, payload)
        assert all(r.net_basis_per_100 is None for r in result.basket)
        assert all(r.implied_repo_pct is None for r in result.basket)
        assert all(r.gross_basis_per_100 is not None for r in result.basket)
        assert result.cheapest_to_deliver == "B"  # lowest gross 1.1 < 1.4
        assert result.ctd_basis == "lowest_gross_basis_provisional_repo_missing"
        assert any("repo_rate" in m for m in result.missing)
        assert result.status == "partial"

    def test_missing_conversion_factor_never_invented(self) -> None:
        payload = inputs(basket=[basket_item("A", conversion_factor=None)])
        result = build_bond_futures_basis(None, payload)
        assert result.basket[0].conversion_factor is None
        assert result.basket[0].gross_basis_per_100 is None
        assert result.cheapest_to_deliver is None

    def test_formula_cf_labelled_not_official(self) -> None:
        item = basket_item(
            "A",
            conversion_factor=None,
            conversion_factor_source=None,
            cf_method="formula_approx_6pct",
            bond={
                "coupon_rate_pct": 6.0,
                "frequency": 2,
                "maturity_date": "2037-01-15",
                "day_count": "ACT/ACT",
                "clean_price": 104.0,
                "source": "caller_terms",
            },
        )
        result = build_bond_futures_basis(None, inputs(basket=[item]))
        row = result.basket[0]
        # 6% coupon priced at 6% yield: clean near par, CF near 1.
        assert row.conversion_factor is not None
        assert 0.99 < row.conversion_factor < 1.01
        assert row.conversion_factor_source is not None
        assert "not_cme_official" in row.conversion_factor_source


class TestHistoryAndFetch:
    def test_history_ctd_switch(self) -> None:
        payload = inputs(
            history=[
                {
                    "date": "2027-01-15",
                    "futures_price": 105.0,
                    "clean_prices": {"A": 98.0, "B": 104.0},
                    "contract_label": "ZNH27",
                },
                {
                    "date": "2027-02-15",
                    "futures_price": 100.0,
                    "clean_prices": {"A": 90.0, "B": 104.0},
                    "contract_label": "ZNH27",
                },
            ]
        )
        result = build_bond_futures_basis(None, payload)
        assert result.history[0].cheapest_to_deliver == "B"
        # Row 2 gross: A 90-92=-2, B 104-98=6 -> A cheapest.
        assert result.history[1].cheapest_to_deliver == "A"
        assert result.history_summary is not None
        assert result.history_summary.ctd_switches == 1
        assert result.history_summary.gross_basis_range_per_100["A"] == [-2.0, 1.4]

    def test_fetch_futures_price_timestamped(self) -> None:
        class FakeClient:
            def get_quote(self, symbol: str, **kwargs: Any) -> Any:
                assert symbol == "ZN=F"
                return SimpleNamespace(
                    price=104.796875,
                    source="yfinance",
                    timestamp=datetime(2026, 12, 31, 21, 59, 59, tzinfo=UTC),
                    underlying_contract="ZNH27.CBT",
                    contract_expiry=date(2027, 3, 19),
                )

        payload = inputs(
            futures_price=None,
            futures_price_source=None,
            futures_symbol="ZN=F",
            fetch_futures_price=True,
        )
        result = build_bond_futures_basis(FakeClient(), payload)  # type: ignore[arg-type]
        assert result.futures.price == pytest.approx(104.796875)
        assert result.futures.underlying_contract == "ZNH27.CBT"
        assert result.futures.timestamp is not None

    def test_delivery_must_follow_valuation(self) -> None:
        with pytest.raises(InvalidArgumentError, match="delivery_date"):
            build_bond_futures_basis(None, inputs(delivery_date="2027-01-15"))
