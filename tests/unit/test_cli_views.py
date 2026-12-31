import json
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from onefinance.cli._capabilities import build_capabilities
from onefinance.cli.app import app

runner = CliRunner()


@pytest.mark.parametrize(
    ("cmd", "primary", "alias"),
    [("scan", "--patterns", "--include"), ("patterns", "--include", "--patterns")],
)
def test_detector_alias(cmd: str, primary: str, alias: str) -> None:
    entry = next(c for c in build_capabilities(app)["commands"] if c["name"] == cmd)
    assert next(a for a in entry["arguments"] if a["name"] == primary)["aliases"] == [alias]
    with (
        patch("onefinance.cli.app._make_client") as factory,
        patch("onefinance.cli.app.analyze") as analyze,
    ):
        scan = factory.return_value.get_scan
        scan.return_value = {"data": {}, "metadata": {}}
        analyze.return_value = ({}, {})
        result = runner.invoke(app, [cmd, "SPY", primary, "nr7", alias, "vcp,flat-base"])
        assert json.loads(result.stdout)["status"] == "success"
        assert (scan if cmd == "scan" else analyze).call_args.kwargs[primary[2:]] == "vcp,flat-base"


def test_offline_catalog() -> None:
    from onefinance.cli.catalog import RULES, catalog
    from onefinance.indicators.scanner import CATEGORIES, PATTERN_NAMES

    assert set(RULES) == set().union(*CATEGORIES.values())
    with patch("onefinance.cli.app._make_client") as factory:
        listing = json.loads(runner.invoke(app, ["patterns", "list"]).stdout)["data"]
        assert listing["count"] == len(RULES)
        for row in listing["patterns"]:
            name = row["name"]
            assert row["scan_supported"] == (name in PATTERN_NAMES and name != "inside-week")
            assert catalog(["describe", name], None, None)["description"]
        base = json.loads(
            runner.invoke(
                app, ["patterns", "list", "--category", "base", "--timeframe", "weekly"]
            ).stdout
        )
        assert base["data"]["count"] == len(CATEGORIES["base"])
        vcp = json.loads(runner.invoke(app, ["patterns", "describe", "VCP"]).stdout)
        assert vcp["data"]["defaults"]["min_contractions"] == 2
        for args in [["describe"], ["describe", "bad"], ["list", "SPY"], ["list", "--within", "5"]]:
            assert runner.invoke(app, ["patterns", *args]).exit_code == 1
        factory.assert_not_called()
