"""Merger analysis (R098): alignment, S&U, accretion, break-even."""

from datetime import UTC, date, datetime
from typing import Any, cast

import pytest

from onefinance.core.errors import InvalidArgumentError
from onefinance.core.merger_analysis import build_merger_analysis
from onefinance.core.models import CompanyInfo, IncomeStatement, Quote

NOW = datetime(2027, 1, 2, tzinfo=UTC)


class FakeClient:
    """Buyer BUY: NI 1000, 500 diluted sh, price 50. Target TGT: NI 200,
    100 sh, price 10. Both LTM to 2026-09-30 unless overridden."""

    def __init__(self, target_end: date = date(2026, 9, 30)) -> None:
        self.target_end = target_end

    def get_info(self, symbol: str, no_cache: bool = False) -> CompanyInfo:
        shares = 500 if symbol == "BUY" else 100
        return CompanyInfo(
            symbol=symbol,
            name=f"{symbol} Inc",
            shares_outstanding=shares,
            source="fake",
            fetched_at=NOW,
        )

    def get_quote(self, symbol: str, no_cache: bool = False) -> Quote:
        return Quote(
            symbol=symbol,
            timestamp=NOW,
            price=50.0 if symbol == "BUY" else 10.0,
            volume=1,
            source="fake",
            fetched_at=NOW,
        )

    def get_financials(
        self, symbol: str, statement: str, period: str, no_cache: bool = False
    ) -> list[IncomeStatement]:
        end = date(2026, 9, 30) if symbol == "BUY" else self.target_end
        ni, sh = (1000.0, 500.0) if symbol == "BUY" else (200.0, 100.0)
        return [
            IncomeStatement(
                symbol=symbol,
                period="ltm",
                revenue=None,
                cost_of_revenue=None,
                gross_profit=None,
                operating_income=None,
                net_income=ni,
                eps_basic=None,
                eps_diluted=ni / sh,
                currency="USD",
                source="edgar",
                fetched_at=NOW,
                fiscal_date=end,
                period_kind="ltm",
                weighted_avg_shares_diluted=sh,
            )
        ]


def build(inputs: dict[str, Any], client: Any = None) -> Any:
    return build_merger_analysis(cast(Any, client or FakeClient()), "BUY", "TGT", inputs=inputs)


BASE = {
    "premium": 0.5,
    "mix": {"cash_pct": 0.2, "stock_pct": 0.5, "debt_pct": 0.3},
    "debt_rate": 0.05,
    "tax_rate": 0.25,
    "synergies": 100.0,
    "fees": 30.0,
    "refinanced_debt": 200.0,
    "assumed_debt": 100.0,
}


def test_hand_computed_sources_uses_and_accretion() -> None:
    # Offer 15, equity PP 1500; funded 1730; cash 346/debt 519/stock 865.
    # New shares 865/50=17.3; interest AT 519*5%*0.75=19.4625;
    # synergy AT 75; PF NI 1255.5375; PF EPS /517.3; buyer EPS 2.
    r = build(BASE)
    assert r.status == "ok"
    assert r.alignment.aligned is True and r.alignment.gap_days == 0
    su = r.sources_uses
    assert su.total_uses == pytest.approx(1830.0)
    assert su.total_sources == pytest.approx(1830.0)
    assert su.balanced is True and su.difference == pytest.approx(0.0)
    pf = r.pro_forma
    assert pf.offer_price == pytest.approx(15.0)
    assert pf.equity_purchase_price == pytest.approx(1500.0)
    assert pf.new_shares_issued == pytest.approx(17.3)
    assert pf.interest_after_tax == pytest.approx(19.4625)
    assert pf.pro_forma_net_income_run_rate == pytest.approx(1255.5375)
    assert pf.pro_forma_eps_run_rate == pytest.approx(1255.5375 / 517.3)
    assert pf.accretion_pct_run_rate == pytest.approx(1255.5375 / 517.3 / 2 - 1)
    # Break-even: needed NI 2*517.3=1034.6 vs base 1180.5375 -> negative.
    assert pf.break_even_synergy_after_tax_run_rate == pytest.approx(-145.9375)
    assert pf.break_even_synergy_pretax_run_rate == pytest.approx(-145.9375 / 0.75)
    assert "accretive even with zero" in pf.break_even_note
    assert r.sensitivity_premium_synergy  # default grid present


def test_dilutive_all_stock_break_even_positive() -> None:
    # Caller-only: buyer NI100/100sh@$10 EPS1; target NI10/100sh, offer20
    # all stock -> 200 new shares, PF EPS 110/300 dilutive; BE AT 190.
    r = build(
        {
            "basis": "caller",
            "include_provider": False,
            "offer_price": 20.0,
            "tax_rate": 0.25,
            "buyer": {
                "net_income": 100,
                "diluted_shares": 100,
                "shares_outstanding": 100,
                "share_price": 10,
                "period_end": "2026-09-30",
                "source": "hand example",
            },
            "target": {
                "net_income": 10,
                "diluted_shares": 100,
                "shares_outstanding": 100,
                "share_price": 10,
                "period_end": "2026-09-30",
                "source": "hand example",
            },
        }
    )
    pf = r.pro_forma
    assert pf.pro_forma_eps_run_rate == pytest.approx(110 / 300)
    assert pf.accretion_pct_run_rate == pytest.approx(110 / 300 - 1)
    assert pf.break_even_synergy_after_tax_run_rate == pytest.approx(190.0)
    assert pf.break_even_synergy_pretax_run_rate == pytest.approx(190 / 0.75)
    assert pf.exchange_ratio == pytest.approx(2.0)
    assert pf.target_holder_ownership_pct == pytest.approx(200 / 300)


def test_phase_in_year1_below_run_rate() -> None:
    r = build({**BASE, "synergy_phase_in": [0.5, 1.0]})
    assert r.pro_forma.synergy_after_tax_year1 == pytest.approx(37.5)
    assert r.pro_forma.pro_forma_eps_year1 < r.pro_forma.pro_forma_eps_run_rate


def test_misaligned_periods_partial() -> None:
    r = build(BASE, FakeClient(target_end=date(2025, 12, 31)))
    assert r.alignment.aligned is False
    assert r.status == "partial"
    assert any("not aligned" in x for x in r.limitations)


def test_missing_debt_rate_not_zero_filled() -> None:
    inputs = {k: v for k, v in BASE.items() if k != "debt_rate"}
    r = build(inputs)
    assert r.pro_forma.pro_forma_eps_run_rate is None
    assert r.pro_forma.interest_after_tax is None
    assert any("debt_rate" in m for m in r.pro_forma.missing)
    assert r.status == "partial"
    assert r.sources_uses.balanced is True  # S&U still computable


def test_mix_must_sum_to_one() -> None:
    with pytest.raises(InvalidArgumentError):
        build({**BASE, "mix": {"cash_pct": 0.5, "stock_pct": 0.5, "debt_pct": 0.5}})


def test_sensitivity_mix_and_grid_monotonic() -> None:
    r = build(
        {
            **BASE,
            "sensitivity_premiums": [0.0, 0.5],
            "sensitivity_synergies": [0.0, 100.0],
            "sensitivity_mixes": [
                {"cash_pct": 1.0, "stock_pct": 0.0, "debt_pct": 0.0, "label": "all cash"},
                {"cash_pct": 0.0, "stock_pct": 1.0, "debt_pct": 0.0, "label": "all stock"},
            ],
        }
    )
    grid = {
        (c.premium, c.synergies): c.accretion_pct_run_rate for c in r.sensitivity_premium_synergy
    }
    assert grid[(0.0, 100.0)] > grid[(0.5, 100.0)] > grid[(0.5, 0.0)]
    assert [c.mix_label for c in r.sensitivity_mix] == ["all cash", "all stock"]
    assert all(c.accretion_pct_run_rate is not None for c in r.sensitivity_mix)
