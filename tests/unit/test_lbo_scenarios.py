"""LBO scenarios (R099): schedule, coverage, waterfall, IRR, reconciliation."""

from typing import Any, cast

import pytest

from onefinance.core.errors import InvalidArgumentError
from onefinance.core.lbo_scenarios import build_lbo_scenarios


def build(inputs: dict[str, Any], symbol: str | None = None) -> Any:
    return build_lbo_scenarios(cast(Any, object()), symbol, inputs=inputs)


BASE = {
    "entry_enterprise_value": 1000.0,
    "entry_ebitda": 100.0,
    "tranches": [{"name": "term loan", "amount": 500.0, "rate": 0.10, "amortization_pct": 0.10}],
    "hold_years": 3,
    "caller_fcf": [100.0, 100.0, 100.0],
    "cash_sweep_pct": 1.0,
    "exit_multiple": 10.0,
}


def test_hand_computed_schedule_and_returns() -> None:
    # Sponsor plug 500. Each year FCF 100: mandatory 50 + sweep 50,
    # debt 500->400->300->200. Exit EV 100x10=1000, equity 800.
    r = build(BASE)
    assert r.status == "ok"
    assert r.entry_multiple == pytest.approx(10.0)
    assert r.total_entry_leverage_x == pytest.approx(5.0)
    assert r.sources_uses.balanced is True
    assert r.sources_uses.sponsor_equity_is_plug is True
    assert [y.total_debt_ending for y in r.schedule] == [400.0, 300.0, 200.0]
    y1 = r.schedule[0]
    assert y1.cash_interest == pytest.approx(50.0)
    assert y1.interest_coverage == pytest.approx(2.0)
    assert y1.dscr == pytest.approx(1.0)
    assert y1.leverage_x == pytest.approx(4.0)
    assert r.exit.equity_value == pytest.approx(800.0)
    assert r.exit.sponsor_moic == pytest.approx(1.6)
    assert r.exit.sponsor_irr == pytest.approx(1.6 ** (1 / 3) - 1)
    assert r.reconciliation.debt_roll_forward_ok is True
    assert r.reconciliation.cash_roll_forward_ok is True
    assert r.reconciliation.feasible is True


def test_pik_and_rollover_waterfall() -> None:
    r = build(
        {
            **BASE,
            "tranches": [{"name": "notes", "leverage_x": 4.0, "rate": 0.0, "pik_rate": 0.10}],
            "rollover_equity": 100.0,
            "caller_fcf": [0.0, 0.0, 0.0],
            "management_equity_pct": 0.10,
        }
    )
    # Debt 400 PIK 10% x3y = 532.4; sponsor plug 1000-400-100=500.
    assert r.schedule[-1].total_debt_ending == pytest.approx(400 * 1.1**3)
    assert r.exit.equity_value == pytest.approx(1000 - 400 * 1.1**3)
    holders = {w.holder: w for w in r.exit.waterfall}
    assert holders["sponsor"].ownership_pct == pytest.approx(500 / 600 * 0.9)
    assert holders["rollover"].ownership_pct == pytest.approx(100 / 600 * 0.9)
    assert holders["management"].ownership_pct == pytest.approx(0.10)
    total = sum(w.exit_proceeds for w in r.exit.waterfall)
    assert total == pytest.approx(r.exit.equity_value)


def test_infeasible_negative_cash_flagged() -> None:
    r = build({**BASE, "caller_fcf": [10.0, 10.0, 10.0]})
    # Mandatory 50/yr > FCF 10: cash goes negative, infeasible, partial.
    assert r.schedule[0].cash_ending == pytest.approx(-40.0)
    assert r.schedule[0].feasible is False
    assert r.reconciliation.feasible is False
    assert r.status == "partial"


def test_maturity_repayment_required() -> None:
    r = build(
        {
            **BASE,
            "tranches": [{"name": "bridge", "amount": 500.0, "rate": 0.05, "maturity_years": 2}],
            "caller_fcf": [600.0, 600.0, 0.0],
            "cash_sweep_pct": 0.0,
        }
    )
    assert r.schedule[1].tranches[0].maturity_repayment == pytest.approx(500.0)
    assert r.schedule[1].total_debt_ending == pytest.approx(0.0)
    assert r.reconciliation.feasible is True


def test_unbalanced_caller_sponsor_flagged() -> None:
    r = build({**BASE, "sponsor_equity": 400.0})
    assert r.sources_uses.difference == pytest.approx(-100.0)
    assert r.sources_uses.balanced is False
    assert r.status == "partial"


def test_derived_fcf_build() -> None:
    # Revenue 1000 flat, margin 20% -> EBITDA 200; capex 5% rev=50,
    # D&A 5%=50, interest 10% on 500=50, tax 25%*(200-50-50)=25,
    # FCF = 200-50-0-25-50 = 75.
    r = build(
        {
            "entry_enterprise_value": 2000.0,
            "entry_ebitda": 200.0,
            "entry_revenue": 1000.0,
            "revenue_growth": 0.0,
            "ebitda_margin": 0.20,
            "capex_pct_revenue": 0.05,
            "depreciation_pct_revenue": 0.05,
            "tax_rate": 0.25,
            "tranches": [{"name": "tl", "amount": 500.0, "rate": 0.10}],
            "hold_years": 1,
            "exit_multiple": 10.0,
        }
    )
    y1 = r.schedule[0]
    assert y1.ebitda == pytest.approx(200.0)
    assert y1.cash_taxes == pytest.approx(25.0)
    assert y1.fcf_before_principal == pytest.approx(75.0)
    assert y1.total_debt_ending == pytest.approx(425.0)  # 100% sweep


def test_sensitivities_monotonic() -> None:
    r = build(
        {
            **BASE,
            "sensitivity_entry_multiples": [8.0, 12.0],
            "sensitivity_exit_multiples": [8.0, 12.0],
            "sensitivity_ebitda_growth": [0.0, 0.10],
        }
    )
    grid = {(c.entry_multiple, c.exit_multiple): c.sponsor_irr for c in r.sensitivity_entry_exit}
    assert grid[(8.0, 12.0)] > grid[(12.0, 12.0)] > grid[(12.0, 8.0)]
    growth = {(c.ebitda_growth, c.exit_multiple): c.sponsor_irr for c in r.sensitivity_growth_exit}
    assert growth[(0.10, 12.0)] > growth[(0.0, 12.0)]


def test_tranche_amount_xor_leverage() -> None:
    with pytest.raises(InvalidArgumentError):
        build({**BASE, "tranches": [{"name": "x", "amount": 1.0, "leverage_x": 1.0, "rate": 0.1}]})


def test_exit_below_net_debt_equity_wiped() -> None:
    r = build(
        {
            **BASE,
            "exit_multiple": 1.0,
            "caller_fcf": [0.0, 0.0, 0.0],
            "tranches": [{"name": "tl", "amount": 500.0, "rate": 0.0}],
        }
    )
    assert r.exit.equity_value == pytest.approx(0.0)
    assert r.exit.equity_shortfall == pytest.approx(400.0)
    assert r.exit.sponsor_moic == pytest.approx(0.0)
    assert r.exit.sponsor_irr == pytest.approx(-1.0)
