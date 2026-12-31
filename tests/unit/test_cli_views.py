import json
from typing import Any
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


def test_summary_keeps_current_state_and_batch_errors() -> None:
    data: dict[str, Any] = dict(
        patterns=dict(
            vcp=dict(
                state="contracting",
                matched_on="2024-01-05",
                current_state="invalidated",
                contractions=[{}, {}],
            )
        ),
        warnings=["short history"],
    )
    with (
        patch("onefinance.cli.app._make_client"),
        patch("onefinance.cli.app.analyze", return_value=(data, dict(data_quality="partial"))),
    ):
        response = json.loads(runner.invoke(app, ["patterns", "SPY", "bad!", "--summary"]).stdout)
    assert response["metadata"]["partial"] and response["metadata"]["summary"]
    assert response["data"]["errors"]["BAD!"]
    row = response["data"]["results"]["SPY"]
    assert row["warnings"] == data["warnings"]
    assert row["patterns"]["vcp"] == dict(
        state="contracting",
        matched_on="2024-01-05",
        current_state="invalidated",
        contraction_count=2,
    )
    assert "contractions" in data["patterns"]["vcp"]


def test_summary_omits_large_arrays() -> None:
    from onefinance.cli.views import summarize

    result = summarize(
        "scan",
        dict(
            results={"SPY": dict(matched=None, evidence={"vcp": {}})},
            replay=dict(cohorts=[{}], complete=1),
        ),
    )
    assert result == dict(results={"SPY": {"matched": None}}, replay={"complete": 1})
    assert summarize("profile", dict(bins=[{}], poc=100)) == {"poc": 100}


@pytest.mark.parametrize("cmd", ["patterns", "stage"])
def test_force_batch_for_one_ticker(cmd: str) -> None:
    from unittest.mock import Mock

    from onefinance.cache.manager import _is_trading_day
    from onefinance.core.series import build_price_series
    from tests.unit.test_universe import series

    bars = [b for b in series(0, 500) if _is_trading_day(b.date)]
    client = Mock()
    client.get_price_series.return_value = build_price_series(
        "SPY", bars, bars[0].date, bars[-1].date
    )
    args = [cmd, "SPY", "--as-of", "2024-01-05", "--summary"]
    if cmd == "patterns":
        args.extend(["--include", "nr7"])
    with patch("onefinance.cli.app._make_client", return_value=client):
        single = json.loads(runner.invoke(app, args).stdout)
        batch = json.loads(runner.invoke(app, [*args, "--batch"]).stdout)
    assert batch["data"] == dict(results={"SPY": single["data"]}, errors={})
    assert batch["metadata"]["covered"] == 1
    assert batch["metadata"]["requested"] == ["SPY"]


def test_fields_handles_wildcards_lists_and_errors() -> None:
    from onefinance.cli.views import select_fields
    from onefinance.core.errors import InvalidArgumentError

    data = dict(
        results={
            "BRK.B": dict(stage=None, bases=[dict(depth=5, other=1)]),
            "SPY": dict(stage=2, bases=[]),
        },
        errors={"BAD": "error"},
    )
    assert select_fields(data, "results.*.stage,results.*.bases.depth") == dict(
        results={"BRK.B": dict(stage=None, bases=[dict(depth=5)]), "SPY": dict(stage=2, bases=[])},
        errors={"BAD": "error"},
    )
    assert select_fields(dict(results={}), "results.*.stage") == dict(results={})
    events = dict(events=[dict(gain_pct=1.0, other=9), dict(gain_pct=2.0, other=9)])
    assert select_fields(events, "events.0.gain_pct") == dict(events=[dict(gain_pct=1.0)])
    assert select_fields(events, "events.-1.gain_pct") == dict(events=[dict(gain_pct=2.0)])
    assert select_fields(events, "events.0.gain_pct,events.-1.gain_pct") == dict(
        events=[dict(gain_pct=1.0), dict(gain_pct=2.0)]
    )
    assert select_fields(events, "events.-1") == dict(events=[events["events"][1]])
    with pytest.raises(InvalidArgumentError):
        select_fields(events, "events.2.gain_pct")
    for fields in ("", "a..b", "results.*.unknown", "results.*.stage,"):
        with pytest.raises(InvalidArgumentError):
            select_fields(data, fields)


def test_fields_after_summary() -> None:
    with (
        patch("onefinance.cli.app._make_client"),
        patch(
            "onefinance.cli.app.analyze",
            return_value=(
                dict(
                    symbol="SPY",
                    patterns=dict(vcp=dict(state="contracting", contractions=[{}, {}])),
                ),
                dict(source="test"),
            ),
        ),
    ):
        args = ["patterns", "SPY", "--summary", "--fields", "patterns.vcp.contraction_count"]
        result = json.loads(runner.invoke(app, args).stdout)
        assert result["data"] == dict(patterns=dict(vcp=dict(contraction_count=2)))
        assert result["metadata"]["source"] == "test"
        assert runner.invoke(app, [*args[:-1], "patterns.vcp.contractions"]).exit_code == 1
