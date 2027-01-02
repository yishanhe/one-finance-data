"""Market size and theme exposure (R065).

Documented dollars (filed segment/geography revenue, customer
concentration) must stay separate from text mentions; only documented
dollars yield an exposure percent or an implied share of market, and
conflicting sourced market rows are disclosed, never merged.
"""

from datetime import UTC, date, datetime
from typing import Any, cast

import pytest

from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import SecFiling, SecFilingDocument
from onefinance.core.theme_exposure import build_theme_exposure

NOW = datetime(2027, 1, 2, tzinfo=UTC)
HOME = "https://www.sec.gov/Archives/edgar/data/123/000000012326000001/"

TEXT = (
    "Artificial intelligence demand grew through the year. Our AI "
    "accelerators serve cloud customers. Quantum computing remains an "
    "early research area. One customer accounted for 22% of total "
    "revenue in fiscal 2025. Taiwan Semiconductor Manufacturing "
    "Company manufactures our wafers."
)


def _html() -> str:
    contexts: list[str] = []
    cells: list[str] = []

    def amount(ref: str, value: int, axis: str = "", member: str = "") -> None:
        dims = ""
        if axis:
            dims = (
                f'<xbrldi:explicitMember dimension="us-gaap:{axis}Axis">'
                f"abc:{member}Member</xbrldi:explicitMember>"
            )
            if axis == "StatementBusinessSegments":
                dims += (
                    '<xbrldi:explicitMember dimension="us-gaap:ConsolidationItemsAxis">'
                    "us-gaap:OperatingSegmentsMember</xbrldi:explicitMember>"
                )
        contexts.append(
            f'<xbrli:context id="{ref}">{dims}<xbrli:period>'
            "<xbrli:startDate>2025-01-01</xbrli:startDate>"
            "<xbrli:endDate>2025-12-31</xbrli:endDate>"
            "</xbrli:period></xbrli:context>"
        )
        cells.append(
            f'<td><ix:nonFraction contextRef="{ref}" name="us-gaap:Revenues" '
            f'unitRef="usd" scale="6">{value}</ix:nonFraction></td>'
        )

    amount("compute", 80, "StatementBusinessSegments", "Compute")
    amount("graphics", 20, "StatementBusinessSegments", "Graphics")
    amount("us", 70, "StatementGeographical", "US")
    amount("china", 30, "StatementGeographical", "China")
    amount("total", 100)
    return (
        '<html><ix:header><xbrli:unit id="usd"><xbrli:measure>iso4217:USD'
        "</xbrli:measure></xbrli:unit>" + "".join(contexts) + "</ix:header>"
        "<table><tr>" + "".join(cells) + "</tr></table></html>"
    )


class _FakeClient:
    def get_sec_filings(self, symbol: str, **kwargs: Any) -> list[SecFiling]:
        return [
            SecFiling(
                symbol=symbol,
                filing_date=date(2026, 2, 25),
                form_type="10-K",
                accession="0000000123-26-000001",
                cik="0000000123",
                period_end=date(2025, 12, 31),
                url=HOME + "doc.htm",
                source="edgar",
                fetched_at=NOW,
            )
        ]

    def _cached_fetch(self, **kwargs: Any) -> SecFilingDocument:
        fetch = kwargs["fetch_fn"]

        class _Provider:
            def get_sec_filing_text(inner, filing: SecFiling) -> SecFilingDocument:
                return SecFilingDocument(
                    symbol=filing.symbol,
                    form_type=filing.form_type,
                    filing_date=filing.filing_date,
                    url=filing.url or "",
                    html=_html(),
                    text=TEXT,
                    source="edgar",
                    fetched_at=NOW,
                )

        return cast(SecFilingDocument, fetch(_Provider()))


def _market(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = dict(
        theme="AI",
        source="Example Research",
        source_date="2026-01-15",
        definition="AI accelerator revenue, vendor shipments",
        geography="global",
        unit="USD millions",
        year=2025,
        size=400,
        comparable_to_segment_revenue=True,
    )
    row.update(overrides)
    return row


def _inputs(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = dict(
        themes=[
            dict(
                name="AI",
                keywords=["artificial intelligence", "AI"],
                segment_members=["Compute"],
            ),
            dict(name="Quantum", keywords=["quantum computing"]),
        ],
        market_sizes=[_market()],
    )
    data.update(overrides)
    return data


def test_documented_dollars_separate_from_mentions() -> None:
    result = build_theme_exposure(_FakeClient(), "ABC", inputs=_inputs())  # type: ignore[arg-type]
    ai, quantum = result.themes
    assert ai.evidence_grade == "documented_dollar"
    assert ai.documented_total_amount == 80_000_000
    assert ai.documented_total_basis == "segment_revenue"
    assert ai.documented_share_pct == pytest.approx(80.0)
    assert ai.documented[0].accession == "0000000123-26-000001"
    assert ai.documented[0].mapping_basis == "caller_mapping"
    assert ai.mention_count_total >= 2
    assert all(m.amount is None and m.exposure_pct is None for m in ai.mentions)
    # A keyword-only theme never becomes a percent.
    assert quantum.evidence_grade == "text_mention_only"
    assert quantum.documented_total_amount is None
    assert quantum.documented_share_pct is None
    assert quantum.mentions and "Quantum" in quantum.mentions[0].excerpt
    assert result.status == "partial"


def test_implied_share_only_when_aligned() -> None:
    result = build_theme_exposure(_FakeClient(), "ABC", inputs=_inputs())  # type: ignore[arg-type]
    row = result.market_sizes[0]
    assert row.size_base == 400_000_000
    assert row.implied.status == "aligned"
    assert row.implied.implied_share_pct == pytest.approx(20.0)

    partial = build_theme_exposure(
        _FakeClient(),  # type: ignore[arg-type]
        "ABC",
        inputs=_inputs(
            market_sizes=[
                _market(year=2024),
                _market(geography="United States"),
                _market(comparable_to_segment_revenue=False),
                _market(unit="EUR millions"),
                _market(theme="Quantum"),
            ]
        ),
    )
    statuses = [r.implied.status for r in partial.market_sizes]
    assert statuses == ["partial", "partial", "partial", "partial", "unavailable"]
    assert all(r.implied.implied_share_pct is None for r in partial.market_sizes)
    assert "2024" in partial.market_sizes[0].implied.reasons[0]
    assert any("geography" in r for r in partial.market_sizes[1].implied.reasons)
    assert any("comparable" in r for r in partial.market_sizes[2].implied.reasons)


def test_conflicting_market_rows_kept_side_by_side() -> None:
    result = build_theme_exposure(
        _FakeClient(),  # type: ignore[arg-type]
        "ABC",
        inputs=_inputs(
            market_sizes=[
                _market(),
                _market(source="Other Firm", size=500, definition="AI systems incl. services"),
            ]
        ),
    )
    assert len(result.market_sizes) == 2
    assert len(result.conflicts) == 1
    conflict = result.conflicts[0]
    assert {r["source"] for r in conflict.rows} == {"Example Research", "Other Firm"}
    assert {r["size"] for r in conflict.rows} == {400, 500}
    assert all(r.conflict_group == conflict.conflict_group for r in result.market_sizes)


def test_growth_cagr_only_within_one_source() -> None:
    result = build_theme_exposure(
        _FakeClient(),  # type: ignore[arg-type]
        "ABC",
        inputs=_inputs(
            market_sizes=[
                _market(size=400, growth_pct=12.5, growth_period="2025 YoY"),
                _market(year=2027, size=484),
                _market(source="Other Firm", year=2027, size=900),
            ]
        ),
    )
    series = {s.source: s for s in result.growth_series}
    assert series["Example Research"].cagr_pct == pytest.approx(10.0)
    assert series["Example Research"].cagr_basis is not None
    assert series["Other Firm"].cagr_pct is None
    assert result.market_sizes[0].growth_pct == 12.5
    assert result.market_sizes[0].growth_period == "2025 YoY"


def test_customer_concentration_and_relationships() -> None:
    result = build_theme_exposure(
        _FakeClient(),  # type: ignore[arg-type]
        "ABC",
        inputs=_inputs(
            relationships=[
                dict(
                    kind="supplier",
                    name="Taiwan Semiconductor Manufacturing Company",
                    theme="AI",
                    source="caller research",
                    definition="wafer supplier",
                    dollar_amount=30_000_000,
                    currency="USD",
                    period_end="2025-12-31",
                ),
                dict(
                    kind="competitor",
                    name="Nonexistent Rival Inc",
                    source="caller research",
                    definition="accelerator competitor",
                ),
            ]
        ),
    )
    assert len(result.customer_concentration) == 1
    concentration = result.customer_concentration[0]
    assert concentration.share_of_consolidated_pct == 22.0
    assert concentration.amount is None
    assert concentration.derived_amount == pytest.approx(22_000_000)
    supplier, competitor = result.relationships
    assert supplier.evidence_grade == "caller_sourced_dollar"
    assert supplier.verified_in_filing is True
    assert supplier.filing_mention is not None
    assert competitor.evidence_grade == "caller_asserted"
    assert competitor.verified_in_filing is False
    assert competitor.filing_mention is None


def test_geography_theme_and_default_themes() -> None:
    result = build_theme_exposure(
        _FakeClient(),  # type: ignore[arg-type]
        "ABC",
        inputs=dict(
            themes=[dict(name="US sales", geography_members=["US"])],
            market_sizes=[_market(theme="US sales", geography="US", size=700)],
        ),
    )
    theme = result.themes[0]
    assert theme.documented_total_basis == "geography_revenue"
    assert theme.documented_total_amount == 70_000_000
    assert theme.documented_share_pct == pytest.approx(70.0)
    assert result.market_sizes[0].implied.status == "aligned"
    assert result.market_sizes[0].implied.implied_share_pct == pytest.approx(10.0)

    default = build_theme_exposure(_FakeClient(), "ABC")  # type: ignore[arg-type]
    assert {t.theme for t in default.themes} == {"Compute", "Graphics"}
    assert all(t.mapping_basis == "filed_segment_default" for t in default.themes)
    assert default.status == "ok"


def test_provider_off_and_validation() -> None:
    result = build_theme_exposure(
        _FakeClient(),  # type: ignore[arg-type]
        "ABC",
        inputs=_inputs(include_provider=False),
    )
    assert result.status == "partial"
    assert result.themes[0].evidence_grade == "no_evidence"
    assert result.market_sizes[0].implied.status == "unavailable"
    assert result.coverage.documents_parsed == 0

    with pytest.raises(InvalidArgumentError):
        build_theme_exposure(_FakeClient(), "ABC", form="8-K")  # type: ignore[arg-type]
    with pytest.raises(InvalidArgumentError):
        build_theme_exposure(
            _FakeClient(),  # type: ignore[arg-type]
            "ABC",
            inputs=_inputs(market_sizes=[_market(growth_pct=5.0)]),
        )
    with pytest.raises(InvalidArgumentError):
        build_theme_exposure(
            _FakeClient(),  # type: ignore[arg-type]
            "ABC",
            inputs=_inputs(
                relationships=[
                    dict(
                        kind="customer",
                        name="Big Buyer",
                        source="caller",
                        definition="buyer",
                        dollar_amount=10.0,
                    )
                ]
            ),
        )
    with pytest.raises(InvalidArgumentError):
        build_theme_exposure(
            _FakeClient(),  # type: ignore[arg-type]
            "ABC",
            inputs=_inputs(themes=[dict(name="AI"), dict(name="ai")]),
        )
