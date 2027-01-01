from pathlib import Path
from typing import Any

import pytest

from onefinance.core.errors import InvalidArgumentError
from tests.unit.test_research import research_client
from tests.unit.test_revisions import row


def release() -> dict[str, Any]:
    stamp = "2027-07-20T16:10:00-04:00"
    base = dict(
        metric="eps",
        unit="USD/share",
        basis="gaap",
        as_of="2027-07-01T13:00:00Z",
        citation="model v1",
    )
    return dict(
        symbol="ABC",
        fiscal_date="2027-06-30",
        release_at=stamp,
        items=[
            dict(base, kind="actual", value=1.5, as_of=stamp, citation="release p1"),
            dict(base, kind="guidance", low=1.0, high=1.4, citation="Q1 release p2"),
            dict(base, kind="model", value=0),
            dict(base, kind="consensus", value=1.0, citation="forecast p3"),
        ],
    )


def test_review(tmp_path: Path) -> None:
    with research_client(tmp_path) as client:
        packet = release()
        result = client.get_earnings_review("ABC", inputs=packet)
        a, b, c = result.comparisons
        assert a.range_position == "above" and a.variance_pct == pytest.approx(25)
        assert b.difference == 1.5 and b.variance_pct is None
        assert c.difference == 0.5 and c.variance_pct == 50
        packet["items"][1]["basis"] = "adjusted"
        packet["items"][2]["as_of"] = packet["release_at"]
        packet["items"][3]["unit"] = "EUR/share"
        assert [
            x.exclusion for x in client.get_earnings_review("ABC", inputs=packet).comparisons
        ] == [
            "incompatible_definition_or_unit",
            "not_pre_release",
            "incompatible_definition_or_unit",
        ]


def test_archive_review(tmp_path: Path) -> None:
    with research_client(tmp_path) as client:
        packet = release()
        packet["items"].pop()
        snap = client.get_revisions("ABC", estimates=[row("2027-07-10", 1.2)]).snapshot
        packet["snapshot"] = snap.model_dump(mode="json")
        result = client.get_earnings_review("ABC", inputs=packet)
        assert result.comparisons[-1].difference == pytest.approx(0.3)
        packet["release_at"] = "2027-07-09T00:00:00Z"
        with pytest.raises(InvalidArgumentError):
            client.get_earnings_review("ABC", inputs=packet)
