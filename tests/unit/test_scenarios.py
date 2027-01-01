import json
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from onefinance.core.comps import PeerStats
from onefinance.core.errors import InvalidArgumentError
from tests.unit.test_cli_cache_metadata import invoke
from tests.unit.test_research import research_client


def test_scenario_bridge(tmp_path: Path) -> None:
    cases = {
        name: dict(earnings=100.0 + i * 10, shares=10.0 + i, multiple=8.0 + i, net_debt=20.0 + i)
        for i, name in enumerate(("bear", "base", "bull", "prior"))
    }
    path = tmp_path / "cases.json"
    path.write_text(json.dumps(cases))
    with research_client(tmp_path) as client:
        data = invoke(
            client, ["scenarios", "ABC", "--cases", str(path), "--metric", "ev_to_ebitda"]
        )["data"]
        assert data["low"] == 78 and data["high"] == pytest.approx((1200 - 22) / 12)
        for row in data["targets"].values():
            assert sum(row["attribution"].values()) == pytest.approx(
                row["price"] - data["targets"]["prior"]["price"]
            )
        with pytest.raises(InvalidArgumentError):
            client.get_scenarios("ABC", cases=cases)
        cases["base"]["shares"] = 0.0
        with pytest.raises(InvalidArgumentError):
            client.get_scenarios("ABC", cases=cases, metric="ev_to_ebitda")


def test_peer_fill(tmp_path: Path) -> None:
    stats = PeerStats(
        basis="TTM",
        unit="multiple",
        count=2,
        included=["A", "B"],
        excluded={},
        min=8,
        p25=9,
        median=10,
        p75=11,
        max=12,
        target_premium_pct=None,
        premium_exclusion=None,
    )
    cases = {k: dict(earnings=20.0, shares=10.0) for k in ["bear", "base", "bull"]}
    cases["bull"]["multiple"] = 15
    with (
        research_client(tmp_path) as client,
        patch.object(
            client,
            "get_comps",
            return_value=Mock(statistics={"pe_ratio": stats}, sources=["fmp"], fetched_at=None),
        ),
    ):
        model = client.get_scenarios("ABC", cases=cases, peers=["A", "B"])
        assert model.reference == "base" and (model.low, model.high) == (18.0, 30.0)
        assert model.targets["base"].multiple_source == "median"
        assert model.targets["bull"].multiple_source == "caller"
