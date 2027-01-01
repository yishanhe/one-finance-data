import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from onefinance.core.errors import InvalidArgumentError
from onefinance.core.revisions import read_archive, save_snapshot
from onefinance.providers.alpha_vantage import AlphaVantageProvider
from tests.unit.test_cli_cache_metadata import invoke
from tests.unit.test_research import research_client


def row(day: str, eps: float, end: str = "2027-06-30", horizon: str = "0q") -> dict[str, Any]:
    return dict(
        symbol="ABC",
        period=end,
        fiscal_date=end,
        frequency="quarterly",
        horizon=horizon,
        eps_estimate=eps,
        eps_currency="USD",
        eps_basis="gaap",
        source="sample",
        fetched_at=day + "T16:00:00Z",
    )


def test_archive_and_roll(tmp_path: Path) -> None:
    with research_client(tmp_path) as client:
        for day, eps in [("2027-01-01", -2), ("2027-03-02", 0), ("2027-03-25", 3)]:
            past = client.get_revisions("ABC", estimates=[row(day, eps, horizon="+1q")])
            path = save_snapshot(tmp_path, past.snapshot)
            original = path.read_bytes()
            with pytest.raises(InvalidArgumentError):
                save_snapshot(tmp_path, past.snapshot)
            assert path.read_bytes() == original
        pre = client.get_revisions(
            "ABC", estimates=[row("2027-03-27", 1)], release_at="2027-03-28T16:00:00-04:00"
        )
        save_snapshot(tmp_path, pre.snapshot)
        history = read_archive(tmp_path, "abc")
        model = client.get_revisions("ABC", estimates=[row("2027-04-01", 4)], history=history)
        changes = model.revisions[0].changes
        assert changes["7d"].difference == 1 and changes["7d"].previous_horizon == "+1q"
        assert changes["30d"].difference == 4 and changes["30d"].change_pct is None
        assert changes["90d"].change_pct == 300
        assert changes["pre_release"].difference == 3
        rolled = client.get_revisions(
            "ABC", estimates=[row("2027-04-01", 4, "2027-09-30", "+1q")], history=history
        )
        assert rolled.revisions[0].changes["7d"].exclusion == "horizon_rolled"
        assert rolled.revisions[0].changes["7d"].difference is None


def test_cli_archive(tmp_path: Path) -> None:
    with research_client(tmp_path) as client:
        file = tmp_path / "estimate.json"
        file.write_text(json.dumps([row("2027-04-01", 4)]))
        out = invoke(
            client,
            ["revisions", "ABC", "--input", str(file), "--archive", str(tmp_path), "--record"],
        )
        assert (tmp_path / out["metadata"]["recorded"]).is_file()
        for release in ["2027-03-31T17:00:00Z", "2027-04-02T12:00:00"]:
            with pytest.raises(InvalidArgumentError):
                client.get_revisions("ABC", estimates=[row("2027-04-01", 4)], release_at=release)
        current = dict(row("2027-04-01", 4), fiscal_date=None)
        assert (
            client.get_revisions("ABC", estimates=[current]).revisions[0].changes["7d"].exclusion
            == "unknown_fiscal_period"
        )


def test_provider_lookback(tmp_path: Path) -> None:
    p = AlphaVantageProvider(api_key="test")
    payload = {
        "estimates": [
            dict(
                date="2027-12-31",
                horizon="fiscal year",
                eps_estimate_average="2.5",
                eps_estimate_average_7_days_ago="2",
                eps_estimate_average_30_days_ago="None",
            )
        ]
    }
    with patch.object(p, "_get", return_value=payload), research_client(tmp_path) as client:
        estimates = [r.model_dump(mode="json") for r in p.get_forward_estimates("ABC")]
        result = client.get_revisions("ABC", estimates=estimates)
        change = result.revisions[0].changes["7d"]
        assert change.baseline == "provider_lookback" and change.change_pct == 25
        assert result.revisions[0].changes["30d"].difference is None
