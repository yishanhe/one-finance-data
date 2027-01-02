from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from onefinance.core.errors import InsufficientDataError, InvalidArgumentError, ProviderError
from onefinance.core.models import ConsensusMetric, ForwardEstimates
from tests.unit.test_research import research_client

STAMP = datetime(2027, 1, 2, tzinfo=UTC)
PROVIDER_ROW = ForwardEstimates(
    symbol="ABC",
    period="2027-FY",
    fiscal_date=date(2027, 12, 31),
    frequency="annual",
    consensus={
        "eps": ConsensusMetric(mean=2.0, low=1.8, high=2.3, contributors=9, dispersion=0.5),
        "sga_expense": ConsensusMetric(mean=100.0, low=90.0, high=110.0, dispersion=20.0),
    },
    eps_basis="normalized",
    eps_currency="USD",
    source="fmp",
    fetched_at=STAMP,
)

BASE = dict(
    fiscal_date="2027-12-31",
    frequency="annual",
    as_of="2027-01-02T12:00:00Z",
    source="example-bank",
    unit="USD/share",
)


def test_provider_and_caller_coverage(tmp_path: Path) -> None:
    inputs = [
        dict(
            BASE,
            metric="dps",
            definition="declared DPS incl. specials",
            mean=1.2,
            low=1.0,
            high=1.4,
            reported_stddev=0.1,
            contributors=7,
        ),
        dict(
            BASE,
            metric="operating_margin",
            definition="operating income / revenue",
            unit="fraction",
            mean=0.3,
            low=0.28,
            high=0.33,
        ),
        dict(
            BASE,
            metric="segment_revenue",
            segment="Cloud",
            definition="segment revenue as reported",
            unit="USD",
            contributor="Firm A",
            value=50.0,
        ),
        dict(
            BASE,
            metric="segment_revenue",
            segment="Cloud",
            definition="segment revenue as reported",
            unit="USD",
            contributor="Firm B",
            value=54.0,
        ),
        # Older vintage of Firm B is superseded by the row above.
        dict(
            BASE,
            metric="segment_revenue",
            segment="Cloud",
            definition="segment revenue as reported",
            unit="USD",
            as_of="2026-12-01T12:00:00Z",
            contributor="Firm B",
            value=99.0,
        ),
    ]
    with (
        research_client(tmp_path) as client,
        patch.object(client, "get_forward_estimates", return_value=[PROVIDER_ROW]),
    ):
        report = client.get_consensus_sources("ABC", inputs=inputs, provider="fmp")
    by_metric = {e.metric: e for e in report.entries}
    eps = by_metric["eps"]
    assert eps.origin == "provider" and eps.definition == "normalized" and eps.unit == "USD"
    # A range is not a standard deviation.
    assert eps.range_width == 0.5 and eps.reported_stddev is None
    assert eps.computed_stddev is None
    dps = by_metric["dps"]
    assert dps.definition == "declared DPS incl. specials"
    assert dps.reported_stddev == 0.1 and dps.range_width == pytest.approx(0.4)
    assert dps.computed_stddev is None
    margin = by_metric["operating_margin"]
    assert margin.unit == "fraction" and margin.mean == 0.3  # never rescaled
    segment = by_metric["segment_revenue"]
    assert segment.origin == "caller_contributors"
    assert segment.contributors == 2 and segment.mean == 52.0
    assert segment.contributor_values == {"Firm A": 50.0, "Firm B": 54.0}
    assert segment.superseded_contributor_rows == 1
    assert segment.computed_stddev == pytest.approx(2.8284271247461903)
    assert segment.reported_stddev is None and segment.range_width == 4.0
    coverage = {c.category: c for c in report.coverage}
    assert all(c.status == "present" for c in coverage.values())
    assert coverage["dps"].sources == ["example-bank"]
    assert report.metadata()["data_quality"] == "complete"


def test_absent_categories_disclosed(tmp_path: Path) -> None:
    undated = PROVIDER_ROW.model_copy(update={"fiscal_date": None, "horizon": "+1y"})
    with (
        research_client(tmp_path) as client,
        patch.object(client, "get_forward_estimates", return_value=[undated]),
    ):
        report = client.get_consensus_sources("ABC")
    coverage = {c.category: c for c in report.coverage}
    assert coverage["dated"].status == "absent"
    for category in ("dps", "margin", "segment", "contributor_level", "reported_stddev"):
        assert coverage[category].status == "absent" and coverage[category].reason
    assert report.metadata()["data_quality"] == "partial"


def test_provider_failure_keeps_caller_rows(tmp_path: Path) -> None:
    inputs = [dict(BASE, metric="dps", definition="declared DPS", mean=1.2)]
    error = ProviderError(code="PROVIDER_ERROR", message="down", provider="finnhub")
    with (
        research_client(tmp_path) as client,
        patch.object(client, "get_forward_estimates", side_effect=error),
    ):
        report = client.get_consensus_sources("ABC", inputs=inputs, provider="finnhub")
        assert [e.metric for e in report.entries] == ["dps"]
        assert report.errors == {"provider": error.effective_code}
        with pytest.raises(InsufficientDataError):
            client.get_consensus_sources("ABC", provider="finnhub")


def test_invalid_caller_rows(tmp_path: Path) -> None:
    bad_rows: list[list[dict[str, Any]]] = [
        [dict(BASE, metric="dps", definition="x")],  # no aggregate fields
        [dict(BASE, metric="dps", definition="x", mean=1, reported_stddev=-0.1)],
        [dict(BASE, metric="segment_revenue", definition="x", mean=1)],  # segment missing
        [dict(BASE, metric="dps", segment="Cloud", definition="x", mean=1)],
        [dict(BASE, metric="dps", definition="x", contributor="Firm A")],  # no value
        [dict(BASE, metric="dps", definition="x", contributor="Firm A", value=1, mean=1)],
        [dict(BASE, metric="unknown", definition="x", mean=1)],
        [dict(BASE, metric="dps", definition="x", mean=1, symbol="XYZ")],
        [  # conflicting aggregates, same key
            dict(BASE, metric="dps", definition="x", mean=1),
            dict(BASE, metric="dps", definition="x", mean=2),
        ],
        [  # conflicting same-vintage contributor values
            dict(BASE, metric="dps", definition="x", contributor="Firm A", value=1),
            dict(BASE, metric="dps", definition="x", contributor="Firm A", value=2),
        ],
    ]
    with research_client(tmp_path) as client:
        for rows in bad_rows:
            with pytest.raises(InvalidArgumentError):
                client.get_consensus_sources("ABC", inputs=rows)


def test_definitions_never_merged(tmp_path: Path) -> None:
    inputs = [
        dict(BASE, metric="dps", definition="declared DPS", mean=1.2),
        dict(BASE, metric="dps", definition="declared DPS incl. specials", mean=1.5),
    ]
    with (
        research_client(tmp_path) as client,
        patch.object(client, "get_forward_estimates", return_value=[]),
    ):
        report = client.get_consensus_sources("ABC", inputs=inputs)
    assert len(report.entries) == 2
    assert {e.definition for e in report.entries} == {
        "declared DPS",
        "declared DPS incl. specials",
    }
