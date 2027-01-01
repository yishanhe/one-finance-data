from pathlib import Path
from typing import Any

import pytest

from onefinance.core.errors import InvalidArgumentError
from tests.unit.test_research import research_client


def packet() -> dict[str, Any]:
    base = dict(
        frequency="annual",
        metric="revenue",
        unit="USD",
        basis="gaap",
        fiscal_start="2026-01-01",
        fiscal_date="2026-12-31",
    )
    releases = [
        dict(
            base,
            excerpt="We expect revenue of $110 to $120 million.",
            as_of="2026-10-31T20:00:00Z",
            citation="Q3 release p2",
        ),
        dict(
            base,
            excerpt="Revenue between $100 million and $110 million.",
            as_of="2026-07-31T20:00:00Z",
            citation="Q2 release p2",
        ),
    ]
    consensus = [
        dict(base, value=112e6, as_of="2026-10-31T19:00:00Z", citation="consensus A"),
        dict(base, value=125e6, as_of="2026-10-31T20:01:00Z", citation="consensus B"),
    ]
    actuals = [
        dict(
            base,
            frequency="quarterly",
            fiscal_start=start,
            fiscal_date=end,
            as_of="2026-10-31T20:00:00Z",
            value=25e6,
            citation="Q3 supplement p4",
        )
        for start, end in [
            ("2026-01-01", "2026-03-31"),
            ("2026-04-01", "2026-06-30"),
            ("2026-07-01", "2026-09-30"),
        ]
    ]
    return dict(symbol="ABC", releases=releases, consensus=consensus, actuals=actuals)


def test_revisions_and_residual(tmp_path: Path) -> None:
    with research_client(tmp_path) as client:
        inputs = packet()
        a, b = client.get_guidance("ABC", inputs=inputs).history
        assert a.midpoint == 105e6 and a.consensus is None and a.residual is None
        assert b.midpoint_change == 10e6 and b.midpoint_minus_consensus == 3e6
        assert b.residual and b.residual.low == 35e6 and b.residual.high == 45e6
        inputs["actuals"][0]["basis"] = "adjusted"
        assert client.get_guidance("ABC", inputs=inputs).history[1].residual is None


def test_nonadditive_and_ambiguous_ranges(tmp_path: Path) -> None:
    with research_client(tmp_path) as client:
        inputs = packet()
        margin = dict(
            inputs["releases"][0],
            metric="margin",
            unit="fraction",
            excerpt="Operating margin 20%–22% and EPS $1.10 to $1.50.",
        )
        inputs["releases"] = [margin]
        with pytest.raises(InvalidArgumentError):
            client.get_guidance("ABC", inputs=inputs)
        margin["range_text"] = "20%–22%"
        r = client.get_guidance("ABC", inputs=inputs).history[0]
        assert r.midpoint == pytest.approx(0.21) and r.residual is None
        assert r.midpoint_change is None
        for invalid in ["20%", "21%–20%", "22%", "20%–2"]:
            margin["range_text"] = invalid
            with pytest.raises(InvalidArgumentError):
                client.get_guidance("ABC", inputs=inputs)
