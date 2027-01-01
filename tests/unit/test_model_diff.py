from pathlib import Path
from typing import Any

import pytest

from onefinance.core.errors import InvalidArgumentError
from tests.unit.test_research import research_client
from tests.unit.test_revisions import row


def version(new: bool) -> dict[str, Any]:
    stamp = "2027-07-25T12:00:00Z" if new else "2027-06-25T12:00:00Z"
    base = dict(
        as_of=stamp,
        citation="release page 1" if new else "model v1",
        frequency="quarterly",
        fiscal_date="2027-06-30",
        basis="gaap",
        kind="estimate",
    )
    return dict(
        symbol="ABC",
        as_of=stamp,
        cells=[
            dict(
                base,
                metric="eps",
                unit="USD/share",
                kind="actual" if new else "estimate",
                value=2.5 if new else 2,
            ),
            dict(
                base,
                metric="margin",
                unit="fraction",
                value=0.25 if new else 0.24,
                fiscal_date="2027-09-30",
            ),
            dict(
                base,
                metric="price_target",
                unit="USD/share",
                kind="valuation",
                frequency="snapshot",
                fiscal_date=None,
                value=40 if new else 30,
            ),
            dict(
                base,
                metric="revenue",
                unit="USD",
                fiscal_date="2028-03-31" if new else "2027-03-31",
                value=12,
            ),
        ],
    )


def test_changes(tmp_path: Path) -> None:
    with research_client(tmp_path) as client:
        result = client.get_model_diff("abc", baseline=version(False), current=version(True))
        assert result.counts == dict(added=1, removed=1, reported=1, revalued=1, revised=1)
        by_status = {r.status: r for r in result.changes}
        assert by_status["reported"].change_pct == 25
        assert by_status["revised"].difference == pytest.approx(0.01)
        assert by_status["revalued"].difference == 10 and by_status["removed"].after is None
        newer = version(True)
        newer["as_of"] = "2027-08-01T12:00:00Z"
        same = client.get_model_diff(
            "ABC", baseline={"data": result.model_dump(mode="json")}, current=newer
        )
        assert same.counts == {"unchanged": 4} and not same.changes


def test_snapshot_and_guardrails(tmp_path: Path) -> None:
    with research_client(tmp_path) as client:
        snap = client.get_revisions("abc", estimates=[row("2027-06-25", 2.0)]).snapshot
        new = version(True)
        new["cells"][0]["basis"] = "adjusted"
        result = client.get_model_diff("ABC", baseline=snap.model_dump(mode="json"), current=new)
        assert result.changes[0].exclusion == "incompatible_definition_or_unit"
        assert result.changes[0].difference is None
        new["cells"].append(new["cells"][0])
        with pytest.raises(InvalidArgumentError):
            client.get_model_diff("ABC", baseline=version(False), current=new)
        with pytest.raises(InvalidArgumentError):
            client.get_model_diff("ABC", baseline=version(True), current=version(False))
