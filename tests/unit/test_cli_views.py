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
