import json
from datetime import UTC, date, datetime, timedelta
from unittest.mock import Mock, patch

import pytest
from typer.testing import CliRunner

from onefinance.cli.app import app
from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import OptionChain, OptionContract, Quote
from onefinance.options.surface import (
    Bracket,
    ExpirySurface,
    TermPoint,
    _constant_maturity,
    build_surface,
    expiry_surface,
    select_expirations,
    wing_iv,
)

NOW = datetime(2027, 1, 2, 17, tzinfo=UTC)
EXPIRY = date(2027, 1, 29)


def quote(price: float = 100.0, when: datetime | None = None) -> Quote:
    stamp = when or datetime(2026, 12, 31, 21, tzinfo=UTC)
    return Quote(
        symbol="SPY",
        timestamp=stamp,
        price=price,
        volume=1000,
        source="test",
        fetched_at=NOW,
    )


def contract(
    strike: float,
    *,
    call: bool,
    iv: float | None = 0.20,
    delta: float | None = None,
    bid: float | None = 1.0,
    ask: float | None = 1.1,
    multiplier: int | None = 100,
    quote_time: datetime | None = None,
) -> OptionContract:
    kind = "C" if call else "P"
    return OptionContract(
        contract_symbol=f"SPY{kind}{int(strike)}",
        strike=strike,
        bid=bid,
        ask=ask,
        volume=10,
        open_interest=100,
        implied_volatility=iv,
        delta=delta,
        multiplier=multiplier,
        quote_time=quote_time,
    )


def chain(calls: list[OptionContract], puts: list[OptionContract]) -> OptionChain:
    return OptionChain(
        symbol="SPY",
        expiration_date=EXPIRY,
        calls=calls,
        puts=puts,
        source="test",
        fetched_at=datetime(2027, 1, 2, 16, tzinfo=UTC),
    )


def surface(calls: list[OptionContract], puts: list[OptionContract]) -> ExpirySurface:
    return expiry_surface(
        quote(),
        chain(calls, puts),
        NOW,
        risk_free_rate=0.04,
        dividend_yield=0.0,
        max_spread_pct=50.0,
    )


def test_atm_wings_risk_reversal_butterfly_hand_calculated() -> None:
    calls = [
        contract(100, call=True, iv=0.20, delta=0.52),
        contract(105, call=True, iv=0.19, delta=0.30),
        contract(110, call=True, iv=0.18, delta=0.20),
        contract(115, call=True, bid=0.0),
        contract(120, call=True, bid=0.1, ask=1.0),
        contract(125, call=True, iv=None),
        contract(130, call=True, multiplier=10),
        contract(135, call=True, quote_time=datetime(2026, 12, 20, tzinfo=UTC)),
    ]
    puts = [
        contract(100, call=False, iv=0.22, delta=-0.48),
        contract(95, call=False, iv=0.24, delta=-0.30),
        contract(90, call=False, iv=0.26, delta=-0.20),
    ]
    row = surface(calls, puts)
    assert row.atm_strike == 100
    assert row.atm_iv_pct == pytest.approx(21.0)
    # Linear in |delta|: 0.25 is halfway between 0.30 and 0.20 on both sides.
    assert row.call_25d.iv_pct == pytest.approx(18.5)
    assert row.put_25d.iv_pct == pytest.approx(25.0)
    assert row.call_25d.method == "linear_in_abs_delta"
    assert [b.strike for b in row.call_25d.brackets] == [110, 105]
    assert row.risk_reversal_vol_points == pytest.approx(-6.5)
    assert row.butterfly_vol_points == pytest.approx(0.75)
    assert row.valid_calls == 3 and row.valid_puts == 3
    assert row.excluded["no_two_sided_quote"] == 1
    assert row.excluded["spread_above_maximum"] == 1
    assert row.excluded["invalid_iv"] == 1
    assert row.excluded["nonstandard_multiplier"] == 1
    assert row.excluded["stale_quote"] == 1
    assert row.stale_quotes_excluded == 1
    assert row.delta_sources == {"provider": 6}
    assert row.quote_time_unknown == 6
    assert "unknown_quote_time" in row.warnings


def test_black_scholes_delta_when_provider_delta_missing() -> None:
    calls = [contract(float(k), call=True, iv=0.25) for k in range(80, 135, 5)]
    puts = [contract(float(k), call=False, iv=0.25) for k in range(70, 125, 5)]
    row = surface(calls, puts)
    assert row.delta_sources == {"black_scholes_from_iv": len(calls) + len(puts)}
    # Every IV is 25%, so any bracket interpolation is exactly 25.
    assert row.call_25d.iv_pct == pytest.approx(25.0)
    assert row.put_25d.iv_pct == pytest.approx(25.0)
    assert row.risk_reversal_vol_points == pytest.approx(0.0)
    assert row.butterfly_vol_points == pytest.approx(0.0)
    lower, upper = row.call_25d.brackets
    assert abs(lower.delta) < 0.25 < abs(upper.delta)


def test_unavailable_wing_is_null_without_extrapolation() -> None:
    calls = [
        contract(100, call=True, iv=0.20, delta=0.52),
        contract(105, call=True, iv=0.19, delta=0.30),
    ]
    puts = [contract(100, call=False, iv=0.22, delta=-0.48)]
    row = surface(calls, puts)
    assert row.call_25d.available is False
    assert row.call_25d.iv_pct is None
    assert row.call_25d.reason == "delta_range_above_target_no_extrapolation"
    assert row.call_25d.observed_abs_delta_range == [0.30, 0.52]
    assert row.put_25d.reason == "delta_range_above_target_no_extrapolation"
    assert row.risk_reversal_vol_points is None
    assert row.butterfly_vol_points is None

    exact = wing_iv(
        [
            Bracket(
                contract_symbol="X",
                strike=105,
                delta=0.25,
                delta_source="provider",
                iv_pct=17.0,
                bid=1.0,
                ask=1.1,
                spread_pct=9.5,
                quote_time=None,
                last_trade_time=None,
            )
        ]
    )
    assert exact.method == "exact" and exact.iv_pct == 17.0
    assert wing_iv([]).reason == "no_valid_quotes"
    low = wing_iv(
        [
            Bracket(
                contract_symbol="Y",
                strike=120,
                delta=0.15,
                delta_source="provider",
                iv_pct=16.0,
                bid=1.0,
                ask=1.1,
                spread_pct=9.5,
                quote_time=None,
                last_trade_time=None,
            )
        ]
    )
    assert low.reason == "delta_range_below_target_no_extrapolation"


def test_constant_maturity_total_variance_and_no_extrapolation() -> None:
    points = [
        TermPoint(
            expiration=date(2027, 1, 12),
            days_to_expiry=10,
            atm_iv_pct=20.0,
            change_from_previous_vol_points=None,
            slope_vol_points_per_30d=None,
        ),
        TermPoint(
            expiration=date(2027, 2, 21),
            days_to_expiry=50,
            atm_iv_pct=24.0,
            change_from_previous_vol_points=4.0,
            slope_vol_points_per_30d=3.0,
        ),
    ]
    point = _constant_maturity(points, 30.0)
    assert point.method == "linear_total_variance"
    # sqrt(0.5*20^2*10/30 + 0.5*24^2*50/30) = sqrt(546.666...)
    assert point.atm_iv_pct == pytest.approx(546.6666667**0.5)
    assert _constant_maturity(points, 90.0).atm_iv_pct is None
    assert _constant_maturity(points, 90.0).reason is not None


def test_build_surface_and_cli() -> None:
    today = datetime.now(UTC)
    expiry = (today + timedelta(days=30)).date()
    calls = [contract(float(k), call=True, iv=0.25) for k in range(80, 135, 5)]
    puts = [contract(float(k), call=False, iv=0.27) for k in range(70, 125, 5)]
    live_chain = OptionChain(
        symbol="SPY",
        expiration_date=expiry,
        calls=calls,
        puts=puts,
        source="test",
        fetched_at=today,
    )
    client = Mock()
    client.get_options_expirations.return_value = [expiry]
    client.get_quote.return_value = quote(when=today - timedelta(hours=1))
    client.get_option_chain.return_value = live_chain
    result = build_surface(client, "SPY", max_expirations=4)
    assert result.status == "ok"
    assert result.term_structure[0].atm_iv_pct == pytest.approx(26.0)
    assert result.expiries[0].risk_reversal_vol_points == pytest.approx(-2.0)
    assert result.assumptions["risk_free_rate"] == 0.04
    assert "linear in absolute delta" in result.assumptions["interpolation"]

    cli_client = Mock()
    cli_client.get_volatility_surface.return_value = result
    with patch("onefinance.cli.app._make_client", return_value=cli_client):
        invoked = CliRunner().invoke(app, ["vol-surface", "SPY", "--max-expirations", "4"])
    assert invoked.exit_code == 0, invoked.stdout
    payload = json.loads(invoked.stdout)
    assert payload["command"] == "vol-surface"
    assert payload["data"]["symbol"] == "SPY"
    assert payload["metadata"]["status"] == "ok"


def test_surface_validation() -> None:
    client = Mock()
    with pytest.raises(InvalidArgumentError):
        build_surface(client, "SPY", max_spread_pct=0)
    with pytest.raises(InvalidArgumentError):
        build_surface(client, "SPY", dividend_yield=-0.01)
    with pytest.raises(InvalidArgumentError):
        build_surface(client, "SPY", max_expirations=99)


def test_select_expirations_spans_tenor_ladder() -> None:
    available = [date(2027, 1, 2) + timedelta(days=n) for n in range(1, 400)]
    picked = select_expirations(available, NOW, 8)
    assert len(picked) == 8
    assert picked[0] == date(2027, 1, 3)
    assert picked[-1] >= date(2027, 12, 30)
    assert select_expirations(available[:3], NOW, 8) == available[:3]
