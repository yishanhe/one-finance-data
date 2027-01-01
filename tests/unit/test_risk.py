"""Read-only portfolio and trade scenario arithmetic."""

import json
from pathlib import Path
from typing import Any

import pytest

from onefinance.core.client import OneFinanceClient
from onefinance.core.errors import InvalidArgumentError
from tests.unit.test_cli_cache_metadata import invoke


def test_signed_contributions_and_incomplete_exposure(tmp_path: Path) -> None:
    packet = {
        "currency": "USD",
        "positions": [
            {
                "id": "stock",
                "sensitivities": {
                    "equity_pct": 100,
                    "rates_bp": 0,
                    "fx_pct": -5,
                    "volatility_pp": 0,
                },
            },
            {
                "id": "hedge",
                "sensitivities": {"equity_pct": -20, "rates_bp": -4, "volatility_pp": 30},
            },
        ],
        "shocks": [
            {
                "name": "selloff",
                "changes": {"equity_pct": -10, "rates_bp": 25, "volatility_pp": 5, "fx_pct": 0},
            },
            {"name": "fx", "changes": {"fx_pct": 2, "equity_pct": -1}},
        ],
    }
    path = tmp_path / "portfolio.json"
    path.write_text(json.dumps(packet))
    with OneFinanceClient(cache_dir=tmp_path / "cache", audit=False) as client:
        result = invoke(client, ["risk", "--input", str(path)])
    market, fx = result["data"]["scenarios"]
    assert market["pnl"] == -750
    assert market["contributions"][1]["by_factor"] == dict(
        equity_pct=200, rates_bp=-100, volatility_pp=150, fx_pct=0
    )
    assert fx["known_pnl"] == -90
    assert fx["pnl"] is None
    assert fx["contributions"][0]["pnl"] == -110
    assert fx["contributions"][1]["missing"] == ["fx_pct"]
    assert result["metadata"]["data_quality"] == "partial"


@pytest.mark.parametrize(
    "sensitivity,shock", [(True, 1), (1, -101), (1, float("nan")), (1e300, 1e300), (1, "-2")]
)
def test_invalid_stress_inputs(tmp_path: Path, sensitivity: Any, shock: Any) -> None:
    with (
        OneFinanceClient(cache_dir=tmp_path, audit=False) as client,
        pytest.raises(InvalidArgumentError),
    ):
        client.get_risk_scenarios(
            inputs={
                "currency": "USD",
                "positions": [{"id": "stock", "sensitivities": {"equity_pct": sensitivity}}],
                "shocks": [{"name": "shock", "changes": {"equity_pct": shock}}],
            }
        )
