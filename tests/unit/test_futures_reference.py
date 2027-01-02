"""Futures reference: sourced specs, roll identity and aligned basis."""

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from onefinance.core.client import OneFinanceClient
from onefinance.core.errors import InvalidArgumentError, ProviderError
from onefinance.core.futures import FuturesReport, parse_symbol
from onefinance.core.models import Quote
from tests.unit.test_cli_cache_metadata import invoke

NOW = datetime(2027, 1, 2, 15, 0, tzinfo=UTC)


def quote(symbol: str, price: float, **changes: Any) -> Quote:
    fields: dict[str, Any] = dict(
        symbol=symbol,
        timestamp=NOW,
        price=price,
        volume=0,
        source="yfinance",
        fetched_at=NOW,
        quote_type="ALTSYMBOL",
        data_delay_minutes=10,
        contract_expiry=date(2027, 3, 19),
        underlying_contract="ESH27.CME",
    )
    return Quote(**(fields | changes))


QUOTES = {
    "ES=F": quote("ES=F", 7306.0),
    "^GSPC": quote("^GSPC", 7300.0, contract_expiry=None, underlying_contract=None),
    "CL=F": quote(
        "CL=F",
        80.64,
        timestamp=NOW - timedelta(hours=3),
        contract_expiry=date(2027, 1, 20),
        underlying_contract="CLG27.NYM",
    ),
    "USO": quote("USO", 79.0, contract_expiry=None, underlying_contract=None),
}


def run(tmp_path: Path, inputs: dict[str, Any]) -> FuturesReport:
    def fake(symbol: str, **_: Any) -> Quote:
        if symbol not in QUOTES:
            raise ProviderError("provider_error", "nope", provider="yfinance")
        return QUOTES[symbol]

    with (
        OneFinanceClient(cache_dir=tmp_path, audit=False) as client,
        patch.object(client, "get_quote", side_effect=fake),
    ):
        return client.get_futures_reference(inputs=inputs)


def test_continuous_contract_spec_basis_and_unknowns(tmp_path: Path) -> None:
    report = run(
        tmp_path,
        dict(
            contracts=[
                dict(
                    symbol="es=f",
                    spot_symbol="^GSPC",
                    spec=dict(
                        multiplier=50.0,
                        tick_size=0.25,
                        settlement="cash",
                        currency="USD",
                    ),
                )
            ]
        ),
    )
    (contract,) = report.contracts
    assert contract.kind == "continuous" and contract.root == "ES"
    assert contract.current_contract == "ESH27.CME"
    assert contract.provider_expiry == date(2027, 3, 19)
    assert contract.spec.tick_value == 12.5
    assert contract.notional_per_contract == 7306.0 * 50
    assert "deliverable" in contract.spec.unknown_fields
    assert contract.roll.adjustment_method == "unknown"
    assert contract.roll_source == "unknown"
    assert contract.basis is not None
    assert contract.basis.basis == pytest.approx(6.0)
    assert contract.basis.basis_pct == pytest.approx(100 * 6.0 / 7300.0)
    assert contract.basis.skew_seconds == 0
    assert report.metadata()["data_quality"] == "partial"


def test_misaligned_basis_is_null_with_timestamps(tmp_path: Path) -> None:
    report = run(
        tmp_path,
        dict(contracts=[dict(symbol="CL=F", spot_symbol="USO")]),
    )
    (contract,) = report.contracts
    assert contract.basis is not None
    assert contract.basis.basis is None
    assert contract.basis.reason == "timestamp_skew_exceeds_tolerance"
    assert contract.basis.skew_seconds == 3 * 3600
    assert contract.spec.source == "none"
    assert contract.spec.multiplier is None
    assert contract.notional_per_contract is None


def test_dated_symbol_parsing_and_expiry_conflict(tmp_path: Path) -> None:
    assert parse_symbol("ESH27.CME") == ("dated", "ES", 3, 2027)
    assert parse_symbol("CLG27.NYM") == ("dated", "CL", 2, 2027)
    assert parse_symbol("AAPL") == ("unknown", None, None, None)
    report = run(
        tmp_path,
        dict(
            contracts=[
                dict(
                    symbol="ES=F",
                    spec=dict(last_trade_date="2027-03-18"),
                    adjusted_deliverables=[
                        dict(
                            effective_date="2020-01-01",
                            description="split-adjusted basket",
                            adjustment_factor=0.5,
                        ),
                        dict(effective_date="2999-01-01", description="future terms"),
                    ],
                )
            ]
        ),
    )
    (contract,) = report.contracts
    assert contract.expiry_conflict is True
    assert "expiry_conflict_provider_vs_caller" in contract.issues
    assert contract.current_deliverable is not None
    assert contract.current_deliverable.description == "split-adjusted basket"


def test_roll_compatibility_refuses_unknown_and_different(tmp_path: Path) -> None:
    report = run(
        tmp_path,
        dict(
            contracts=[dict(symbol="ES=F")],
            series=[
                dict(
                    label="a",
                    symbol="ES=F",
                    switch_rule="5d_before_expiry",
                    adjustment_method="backward",
                ),
                dict(
                    label="b",
                    symbol="ES=F",
                    switch_rule="5d_before_expiry",
                    adjustment_method="backward",
                ),
                dict(
                    label="c",
                    symbol="ES=F",
                    switch_rule="expiry_day",
                    adjustment_method="none",
                ),
                dict(label="d", symbol="ES=F"),
                dict(
                    label="e",
                    symbol="CL=F",
                    switch_rule="5d_before_expiry",
                    adjustment_method="backward",
                ),
            ],
        ),
    )
    pairs = {(row.left, row.right): row for row in report.compatibility}
    assert pairs[("a", "b")].compatible and pairs[("a", "b")].splice_allowed
    assert not pairs[("a", "c")].compatible
    assert "different_switch_rule" in pairs[("a", "c")].reasons
    assert "different_adjustment_method" in pairs[("a", "c")].reasons
    assert "unknown_switch_rule" in pairs[("a", "d")].reasons
    assert "unknown_adjustment_method" in pairs[("a", "d")].reasons
    assert "different_root" in pairs[("a", "e")].reasons


def test_missing_quote_and_invalid_input(tmp_path: Path) -> None:
    report = run(tmp_path, dict(contracts=[dict(symbol="ZZ=F", spot_symbol="^GSPC")]))
    (contract,) = report.contracts
    assert contract.price is None
    assert any(issue.startswith("quote_unavailable") for issue in contract.issues)
    assert contract.basis is not None and contract.basis.basis is None
    assert contract.basis.reason == "missing_quote"
    with pytest.raises(InvalidArgumentError):
        run(tmp_path, dict(contracts=[]))
    with pytest.raises(InvalidArgumentError):
        run(
            tmp_path,
            dict(contracts=[dict(symbol="ES=F", spec=dict(multiplier=-1.0))]),
        )


def test_cli_futures(tmp_path: Path) -> None:
    path = tmp_path / "futures.json"
    path.write_text(
        json.dumps(dict(contracts=[dict(symbol="ES=F", spot_symbol="^GSPC")])),
        encoding="utf-8",
    )
    with OneFinanceClient(cache_dir=tmp_path, audit=False) as client:
        with patch.object(client, "get_quote", side_effect=lambda s, **_: QUOTES[s]):
            payload = invoke(client, ["futures", "--input", str(path)])
    assert payload["command"] == "futures"
    assert payload["data"]["contracts"][0]["basis"]["basis"] == pytest.approx(6.0)
