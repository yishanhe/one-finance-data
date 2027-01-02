import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from onefinance.cli.app import app
from onefinance.core.client import OneFinanceClient
from onefinance.core.errors import InvalidArgumentError
from onefinance.core.social import build_social

_WINDOW = dict(since="2026-12-29", until="2027-01-01")
_POST = dict(
    symbol="abc",
    source="forum",
    post_id="one",
    published_at="2026-12-28T17:30:00-08:00",
    contributor_id="c1",
    text="This private text stays local",
    tone="bullish",
    method="author",
)


@pytest.mark.asyncio
async def test_supplied_discussion_across_cli_and_mcp(tmp_path: Path) -> None:
    from onefinance.mcp_server import build_server

    inputs = dict(
        **_WINDOW,
        posts=[
            _POST,
            _POST | dict(published_at="2026-12-29T01:30:00Z"),
            _POST | dict(symbol="DEF"),
            _POST | dict(post_id="old", published_at="2026-12-28T12:00:00Z"),
            _POST | dict(post_id="two", tone="neutral"),
            _POST | dict(source="other", tone="bearish"),
            _POST
            | dict(
                post_id="three",
                method="reviewer",
                tone="bearish",
                group="institutional",
                group_url="https://example.org/disclosure",
            ),
            _POST
            | dict(
                post_id="four",
                tone=None,
                method=None,
                contributor_id=None,
                published_at="2026-12-31T23:30:00Z",
            ),
        ],
    )
    cli = CliRunner().invoke(app, ["social", "ABC", "--input", "-"], input=json.dumps(inputs))
    assert cli.exit_code == 0, cli.output
    assert _POST["text"] not in cli.output
    response = json.loads(cli.output)
    data = response["data"]
    assert response["metadata"]["data_quality"] == "partial"
    assert data["duplicates_removed"] == data["other_symbols"] == data["outside_window"] == 1
    assert data["missing_days"] == 2
    assert data["unobserved_dates"] == [
        dict(since=d, until=d) for d in ("2026-12-30", "2027-01-01")
    ]
    first, last = data["daily"]
    assert (first["mentions"], first["unique_contributors"]) == (4, 2)
    assert last["scores"] == [] and last["anonymous_mentions"] == last["unscored"] == 1
    assert data["summary"]["unclassified"] == 4
    assert (
        first["cited_group_mentions"] == {"institutional": 1}
        and last["cited_group_mentions"] is None
    )
    assert data["group_citations"][0]["post_id"] == "three"
    assert {
        (r["source"], r["method"]): (r["sample_size"], r["net_tone"]) for r in first["scores"]
    } == {
        ("forum", "author"): (2, 0.5),
        ("forum", "reviewer"): (1, -1),
        ("other", "author"): (1, -1),
    }
    with OneFinanceClient(cache_dir=tmp_path, audit=False) as client:
        result = await build_server(client).call_tool(
            "get_social_discussion", dict(symbol="ABC", inputs=inputs)
        )
        assert hasattr(result, "structured_content") and result.structured_content
        assert result.structured_content["data"] == data
        assert result.structured_content["metadata"]["sources"] == ["caller"]


@pytest.mark.parametrize(
    "change",
    [
        dict(published_at="2026-12-29T01:30:00"),
        dict(method=None),
        dict(group="retail"),
        dict(group="retail", group_url="not a URL"),
        dict(group="institutional", group_url="https://example.org/id", contributor_id=None),
    ],
)
def test_unattributed_records(change: dict[str, Any]) -> None:
    with pytest.raises(InvalidArgumentError, match="posts.0"):
        build_social("ABC", dict(**_WINDOW, posts=[_POST | change]))


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (dict(tone="bearish"), "post_id"),
        (
            dict(post_id="two", group="institutional", group_url="https://example.org/other"),
            "contributor",
        ),
    ],
)
def test_conflicting_records(change: dict[str, Any], reason: str) -> None:
    post = _POST | dict(group="retail", group_url="https://example.org/proof")
    with pytest.raises(InvalidArgumentError, match=reason):
        build_social("ABC", dict(**_WINDOW, posts=[post, post | change]))


def test_no_issuer_observations_does_not_imply_neutrality() -> None:
    report = build_social("XYZ", dict(**_WINDOW, posts=[_POST]))
    assert report.missing_days == 4 and not report.daily
    assert not report.summary.scores and report.summary.cited_group_mentions is None
