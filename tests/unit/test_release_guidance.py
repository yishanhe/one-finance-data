from datetime import date
from pathlib import Path
from unittest.mock import patch

import pytest

from onefinance.core.errors import InvalidArgumentError
from onefinance.core.release_guidance import ReleaseGuidance
from tests.unit.test_exhibits import FILING, HOME, doc
from tests.unit.test_research import research_client


def locate(path: Path, text: str, interval: str | None = None) -> ReleaseGuidance:
    release = doc(HOME + "release.htm", text=text)
    with (
        research_client(path) as client,
        patch(
            "onefinance.core.release_guidance.load_exhibit",
            return_value=(FILING, None, [], release),
        ),
    ):
        return client.get_release_guidance("ABC", interval=interval)


def test_handoff(tmp_path: Path) -> None:
    text = (
        "Results\nOutlook for three months from April 1, 2026 through June 30, 2026:\n"
        "•GAAP revenue of $2 to $3 million.\nAdjusted EPS $1 to $2."
    )
    r = locate(tmp_path, text)
    assert r.packet and len(r.packet.releases) == 1
    a, b = r.candidates
    assert text[a.start : a.end] == a.excerpt and a.period_source == "release"
    assert b.review_reason == "adjusted_or_mixed_definition"
    with research_client(tmp_path) as client:
        row = client.get_guidance("ABC", inputs=r.packet.model_dump(mode="json")).history[0]
        assert row.midpoint == 2500000 and row.release.fiscal_start == date(2026, 4, 1)
        assert row.release.citation == a.citation and row.release.as_of == FILING.accepted_at


def test_verified_period(tmp_path: Path) -> None:
    text = "For Q4 2026, we expect:\n•Revenue of between $2.649 - $2.653 billion."
    interval = "Q4 2026=2026-10-01/2026-12-31"
    assert not locate(tmp_path, text).packet
    r = locate(tmp_path, text, interval)
    assert r.packet and r.candidates[0].period_source == "caller"
    for example in (
        text.replace("Q4", "Q3"),
        text.replace("Revenue", "Product revenue"),
        text.replace(" - ", " ± "),
        text + "\n" + text,
        text.replace("billion", "billion or $3 to $4"),
    ):
        assert not locate(tmp_path, example, interval).packet
    with pytest.raises(InvalidArgumentError):
        locate(tmp_path, text, "Q4 2026=bad")
