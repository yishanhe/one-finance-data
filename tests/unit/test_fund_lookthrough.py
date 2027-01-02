"""Fund look-through: partial holdings, overlap bases, concentration."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from onefinance.core.errors import InvalidArgumentError, ProviderError
from onefinance.core.fund_lookthrough import build_lookthrough
from onefinance.core.models import FundHolding, FundSectorWeight

NOW = datetime(2027, 1, 2, tzinfo=UTC)


class StubClient:
    """Provider top-10 style holdings: partial and undated."""

    holdings = {
        "QQQ": [("AAPL", 9.0), ("NVDA", 8.0), ("MSFT", 7.0)],
        "SPY": [("AAPL", 7.0), ("NVDA", 6.0), ("JPM", 2.0)],
    }
    sectors = {
        "QQQ": [("technology", 54.0), ("communication_services", 12.0)],
        "SPY": [("technology", 36.0), ("financial_services", 13.0)],
    }

    def get_fund_holdings(self, symbol: str, *, no_cache: bool = False) -> list[FundHolding]:
        if symbol not in self.holdings:
            raise ProviderError(code="NOT_SUPPORTED", message="no", provider="yfinance")
        return [
            FundHolding(
                fund_symbol=symbol,
                symbol=sym,
                name=sym,
                weight_pct=weight,
                source="yfinance",
                fetched_at=NOW,
            )
            for sym, weight in self.holdings[symbol]
        ]

    def get_fund_sector_weights(
        self, symbol: str, *, no_cache: bool = False
    ) -> list[FundSectorWeight]:
        return [
            FundSectorWeight(
                fund_symbol=symbol,
                sector=sector,
                weight_pct=weight,
                source="yfinance",
                fetched_at=NOW,
            )
            for sector, weight in self.sectors.get(symbol, [])
        ]


def build(inputs: dict[str, Any]) -> Any:
    return build_lookthrough(StubClient(), inputs, False)  # type: ignore[arg-type]


def test_partial_provider_holdings_report_residual_not_renormalized() -> None:
    report = build(
        {"funds": [{"symbol": "QQQ", "weight_pct": 60}, {"symbol": "SPY", "weight_pct": 40}]}
    )
    qqq, spy = report.funds
    assert qqq.constituents_origin == "provider"
    assert qqq.observed_weight_pct == 24.0
    assert qqq.residual_weight_pct == 76.0
    assert qqq.partial is True
    assert qqq.as_of is None and qqq.stale is None
    assert "provider_constituents_undated" in qqq.issues
    # Constituent weights stay as published; no renormalization to 100.
    assert qqq.constituents[0].weight_pct == 9.0
    assert qqq.constituents[0].portfolio_weight_pct == pytest.approx(5.4)
    assert spy.residual_weight_pct == 85.0
    assert report.metadata()["data_quality"] == "partial"


def test_overlap_min_and_sum_bases() -> None:
    report = build({"funds": [{"symbol": "QQQ"}, {"symbol": "SPY"}]})
    (overlap,) = report.overlaps
    assert overlap.common_count == 2
    assert overlap.overlap_min_pct == 13.0  # min(9,7) + min(8,6)
    assert overlap.overlap_sum_pct == 30.0  # (9+7) + (8+6)
    assert overlap.partial is True
    # Normalized only as a labeled figure: 13 / min(24, 15).
    assert overlap.overlap_min_normalized_to_observed_pct == pytest.approx(100 * 13 / 15)


def test_issuer_concentration_with_direct_holdings() -> None:
    report = build(
        {
            "funds": [{"symbol": "QQQ", "weight_pct": 50}, {"symbol": "SPY", "weight_pct": 30}],
            "direct_holdings": [{"symbol": "AAPL", "weight_pct": 5, "sector": "Technology"}],
        }
    )
    conc = report.concentration
    aapl = conc.issuers[0]
    assert aapl.issuer == "AAPL"
    assert aapl.portfolio_weight_pct == pytest.approx(0.5 * 9 + 0.3 * 7 + 5)
    assert aapl.direct_weight_pct == 5.0
    assert aapl.via_funds == {"QQQ": pytest.approx(4.5), "SPY": pytest.approx(2.1)}
    assert conc.unallocated_weight_pct == pytest.approx(15.0)
    # Unobserved = fund residuals (50*0.76 + 30*0.85) + unallocated 15.
    assert conc.unobserved_portfolio_weight_pct == pytest.approx(38 + 25.5 + 15)
    assert (
        conc.observed_portfolio_weight_pct + conc.unobserved_portfolio_weight_pct
        == pytest.approx(100)
    )
    assert conc.hhi_is_lower_bound is True
    assert conc.top_1_pct == pytest.approx(aapl.portfolio_weight_pct)


def test_sector_concentration_from_provider_breakdown() -> None:
    report = build(
        {
            "funds": [{"symbol": "QQQ", "weight_pct": 50}, {"symbol": "SPY", "weight_pct": 50}],
            "direct_holdings": [],
        }
    )
    sectors = {row.sector: row for row in report.sectors.sectors}
    assert sectors["technology"].weight_pct == pytest.approx(0.5 * 54 + 0.5 * 36)
    assert sectors["technology"].origin == "provider"
    # Sector residuals: QQQ 34, SPY 51, halved.
    assert report.sectors.unobserved_weight_pct == pytest.approx(0.5 * 34 + 0.5 * 51)
    assert report.sectors.unknown_sector_weight_pct == 0.0
    assert report.funds[0].sector_origin == "provider"


def test_caller_constituents_dated_stale_and_issuer_merge() -> None:
    report = build(
        {
            "as_of": "2027-01-02",
            "stale_after_days": 45,
            "funds": [
                {
                    "symbol": "FUNDX",
                    "weight_pct": 100,
                    "constituents_as_of": "2026-09-30",
                    "constituents_source": "issuer file",
                    "constituents": [
                        {
                            "symbol": "GOOGL",
                            "issuer": "Alphabet",
                            "sector": "Communication Services",
                            "weight_pct": 60,
                        },
                        {
                            "symbol": "GOOG",
                            "issuer": "Alphabet",
                            "sector": "communication_services",
                            "weight_pct": 40,
                        },
                    ],
                }
            ],
        }
    )
    fund = report.funds[0]
    assert fund.constituents_origin == "caller"
    assert fund.source == "issuer file"
    assert fund.age_days == 94
    assert fund.stale is True
    assert fund.partial is False
    assert fund.residual_weight_pct == 0.0
    (alphabet,) = report.concentration.issuers
    assert alphabet.issuer == "Alphabet"
    assert alphabet.symbols == ["GOOG", "GOOGL"]
    assert alphabet.portfolio_weight_pct == 100.0
    assert report.concentration.hhi_observed == 10000.0
    assert report.concentration.hhi_is_lower_bound is False
    # Sector derived from constituents; labels merged after normalization.
    assert fund.sector_origin == "constituents"
    assert report.sectors.sectors[0].sector == "communication_services"
    assert report.sectors.sectors[0].weight_pct == 100.0


def test_unknown_sector_and_missing_fund_are_explicit() -> None:
    report = build(
        {
            "funds": [
                {
                    "symbol": "FUNDY",
                    "weight_pct": 80,
                    "constituents": [{"symbol": "AAA", "weight_pct": 30}],
                },
                {"symbol": "NOPE", "weight_pct": 20},
            ],
            "direct_holdings": [{"symbol": "BBB", "weight_pct": 10}],
        }
    )
    fundy, nope = report.funds
    assert fundy.sector_origin == "none"
    assert nope.constituents_origin == "none"
    assert nope.observed_weight_pct == 0.0
    assert nope.residual_weight_pct == 100.0
    assert any(i.startswith("holdings_unavailable") for i in nope.issues)
    # Unknown sector: FUNDY observed 80*0.3 + direct 10 without sector.
    assert report.sectors.unknown_sector_weight_pct == pytest.approx(24 + 10)
    assert report.concentration.unallocated_weight_pct == pytest.approx(-10.0)


def test_equal_weights_only_when_none_given() -> None:
    report = build({"funds": [{"symbol": "QQQ"}, {"symbol": "SPY"}]})
    assert [f.portfolio_weight_pct for f in report.funds] == [50.0, 50.0]
    with pytest.raises(InvalidArgumentError):
        build({"funds": [{"symbol": "QQQ", "weight_pct": 50}, {"symbol": "SPY"}]})
    with pytest.raises(InvalidArgumentError):
        build({"funds": [{"symbol": "QQQ"}, {"symbol": "QQQ"}]})
    with pytest.raises(InvalidArgumentError):
        build({"funds": []})


def test_weights_over_100_flagged_not_hidden() -> None:
    report = build(
        {
            "funds": [
                {
                    "symbol": "FUNDZ",
                    "weight_pct": 100,
                    "constituents": [
                        {"symbol": "AAA", "weight_pct": 70},
                        {"symbol": "AAA", "weight_pct": 50},
                    ],
                }
            ]
        }
    )
    fund = report.funds[0]
    assert fund.observed_weight_pct == 120.0
    assert fund.residual_weight_pct == -20.0
    assert "constituent_weights_exceed_100" in fund.issues
    assert "duplicate_constituent_merged:AAA" in fund.issues
