"""Peer comparison, public interfaces and exclusion rules."""

from datetime import date
from pathlib import Path
from unittest.mock import Mock

import pytest

from onefinance.core.comps import compare_row
from onefinance.core.errors import InsufficientDataError, InvalidArgumentError
from onefinance.core.models import PeerCompany
from onefinance.core.research import ResearchRow
from onefinance.core.valuation import bridge
from onefinance.providers.fmp import FMPProvider
from tests.unit.test_cli_cache_metadata import invoke
from tests.unit.test_research import research_client
from tests.unit.test_valuation import NOW, PROFILE, QUOTE, RATIOS, SHEET


def row_fixture() -> ResearchRow:
    provider = FMPProvider(api_key="test")
    current = dict(date="2025-12-15", period="FY", reportedCurrency="USD")
    fy = provider._normalise_income(
        dict(**current, revenue=500, netIncome=40, ebitda=100, operatingIncome=80, grossProfit=250),
        "ABC",
        NOW,
    )
    prior = provider._normalise_income(
        dict(current, date="2024-12-15", revenue=400, netIncome=-2), "ABC", NOW
    )
    cash = provider._normalise_cashflow(dict(**current, freeCashFlow=60), "ABC", NOW)
    ratios = RATIOS.model_copy(
        update=dict(
            pe_ratio=25,
            pb_ratio=-1,
            source_fields={"pe_ratio": "trailingPE", "pb_ratio": "priceToBook"},
        )
    )
    return ResearchRow(
        symbol="ABC",
        quote=QUOTE,
        profile=PROFILE,
        ratios=ratios,
        income=[fy, prior],
        cashflow=cash,
        ev=bridge("ABC", QUOTE, PROFILE, SHEET, ratios, {}),
        performance=None,
        excess_return_pp=None,
        covered=[],
        errors={},
    )


def test_fy_metrics_and_snapshot_basis() -> None:
    row = compare_row(row_fixture())
    assert row.fiscal_date == date(2025, 12, 15)
    assert row.metrics["pe_ratio"].basis == "TTM"
    assert row.metrics["revenue_growth"].value == 0.25
    assert row.metrics["fcf_margin"].value == 0.12
    assert row.metrics["ev_to_ebitda"].value == 11.65
    assert row.metrics["free_cash_flow_yield"].value == 0.06
    assert row.exclusions["net_income_growth"] == "nonpositive_denominator"
    assert row.exclusions["pb_ratio"] == "nonmeaningful_ratio"
    assert row.sources["balance"] == "fmp"
    assert row.fetched_at["ratios"] == NOW


def test_exclude_incompatible_joins() -> None:
    r = row_fixture()
    assert r.cashflow
    fy, prior = r.income
    mismatch = r.model_copy(
        update={
            "cashflow": r.cashflow.model_copy(update={"fiscal_date": date(2025, 1, 1)}),
            "income": [
                fy.model_copy(update={"currency": "EUR", "ebitda": -1}),
                prior.model_copy(update={"fiscal_date": date(2023, 12, 15)}),
            ],
        }
    )
    row = compare_row(mismatch)
    assert row.exclusions["revenue_growth"] == "nonconsecutive_fy"
    assert row.exclusions["ev_to_ebitda"] == "currency_mismatch"
    assert row.exclusions["free_cash_flow_yield"] == "period_mismatch"
    assert row.exclusions["ebitda_margin"] == "unit_mismatch"
    loss = compare_row(r.model_copy(update={"income": [fy.model_copy(update={"ebitda": 0})]}))
    assert loss.exclusions["ev_to_ebitda"] == "nonpositive_denominator"


def test_selection_limits_and_budget(tmp_path: Path) -> None:
    with research_client(tmp_path) as client:
        suggestions = [
            PeerCompany(symbol=s, source="test", fetched_at=NOW)
            for s in ["ABC", "P0", *(f"P{i}" for i in range(10))]
        ]
        client.get_peers = Mock(return_value=suggestions)  # type: ignore[method-assign]
        supplied = invoke(client, ["comps", "abc", "--peers", "DEF,abc,DEF"])
        assert [r["symbol"] for r in supplied["data"]["rows"]] == ["ABC", "DEF"]
        client.get_peers.assert_not_called()
        result = client.get_comps("abc", request_budget=2, no_cache=True)
        client.get_peers.assert_called_once_with("ABC", no_cache=True)
        assert result.selection == "suggested" and result.requests_used == 2
        assert len(result.rows) == 9 and result.omitted_peers == ["P8", "P9"]
        assert result.rows[4].errors["quote"] == "BUDGET_EXHAUSTED"
        with pytest.raises(InvalidArgumentError):
            client.get_comps("abc", ["ABC"])
        client.get_peers.return_value = []
        with pytest.raises(InsufficientDataError):
            client.get_comps("abc")


def test_peer_quartiles_exclude_target_and_incompatible_basis() -> None:
    from onefinance.core.comps import PeerRow, peer_stats

    target = compare_row(row_fixture())

    def peer(symbol: str, value: float, basis: str = "TTM") -> PeerRow:
        pe = target.metrics["pe_ratio"].model_copy(update={"value": value, "basis": basis})
        return target.model_copy(update={"symbol": symbol, "metrics": {"pe_ratio": pe}})

    peers = [
        target,
        peer("A", 10),
        peer("B", 40),
        peer("C", 20),
        peer("D", 50),
        peer("E", 70, "annual"),
    ]
    stats = peer_stats(target, peers)["pe_ratio"]
    assert stats.count == 4 and stats.included == list("ABCD")
    assert stats.excluded == {"E": "incompatible_basis_or_unit"}
    assert (stats.min, stats.p25, stats.median, stats.p75, stats.max) == (10, 17.5, 30, 42.5, 50)
    assert stats.target_premium_pct == pytest.approx(-100 / 6)
    empty = peer_stats(target, [peers[-1]])["pe_ratio"]
    assert (
        empty.count == 0
        and empty.median is None
        and empty.premium_exclusion == "no_comparable_peers"
    )
    missing = target.model_copy(update={"metrics": {}, "exclusions": {"pe_ratio": "missing_ratio"}})
    inferred = peer_stats(missing, peers[1:])["pe_ratio"]
    assert (
        inferred.basis == "TTM"
        and inferred.count == 4
        and inferred.premium_exclusion == "missing_target"
    )


def test_single_peer_and_nonpositive_median() -> None:
    from onefinance.core.comps import peer_stats

    target = compare_row(row_fixture())
    metrics = target.metrics.copy()
    metrics["net_margin"] = metrics["net_margin"].model_copy(update={"value": -0.2})
    other = target.model_copy(update={"symbol": "OTHER", "metrics": metrics})
    stats = peer_stats(target, [other])
    pe = stats["pe_ratio"]
    assert pe.min == pe.p25 == pe.median == pe.p75 == pe.max == 25
    assert pe.target_premium_pct == 0
    assert stats["net_margin"].target_premium_pct is None
    assert stats["net_margin"].premium_exclusion == "nonpositive_median"


def test_replay_integrity_and_version(tmp_path: Path) -> None:
    import json

    from onefinance.core.comps import replay_comps

    with research_client(tmp_path) as client:
        run = client.get_comps("ABC", ["BAD"], manifest=True)
        assert run.manifest and run.manifest.source_ages and run.manifest.warnings
        assert replay_comps(run.manifest) == run
        manifest = run.manifest.model_dump(mode="json")
        assert replay_comps(manifest) == run
        for key, value in (
            ("inputs_json", "{}"),
            ("calculation_version", "comps/1"),
            ("calculations", []),
            ("warnings", []),
        ):
            with pytest.raises(InvalidArgumentError):
                replay_comps({**manifest, key: value})
        partial = client.get_comps("ABC", ["BAD"], request_budget=2, manifest=True)
        assert partial.manifest and not partial.manifest.calculations
        assert replay_comps(partial.manifest) == partial
        out = invoke(client, ["comps", "ABC", "--peers", "BAD", "--manifest"])
        out["data"]["statistics"] = {}
        path = tmp_path / "comparison.json"
        path.write_text(json.dumps(out))
        assert isinstance(client.get_price_history, Mock)
        client.get_price_history.reset_mock()
        result = invoke(client, ["comps-replay", str(path)])
        client.get_price_history.assert_not_called()
        assert result["metadata"]["offline"] and result["data"]["statistics"]
        assert result["data"]["rows"] == out["data"]["rows"]


def test_replay_balance_and_price_evidence(tmp_path: Path) -> None:
    import json
    from datetime import timedelta

    from onefinance.core.comps import replay_comps

    with research_client(tmp_path) as client:
        assert isinstance(client.get_price_history, Mock)
        prices = client.get_price_history
        bars = prices("ABC")
        event = bars[0].date - timedelta(days=1)
        bars[0] = bars[0].model_copy(update={"adj_close": 8.0, "splits_before": ((event, 2.0),)})
        bars[-1] = bars[-1].model_copy(update={"cash_dividend": 0.25, "adj_close": 16.0})
        prices.side_effect = [prices("SPY"), bars]
        result = client.get_comps("ABC", ["SPY"], manifest=True, include_research=True)
        assert result.manifest
        pack = json.loads(result.manifest.inputs_json)["pack"]
        assert set(pack["prices"]) == {"ABC", "SPY"}
        assert pack["prices"]["ABC"][0]["splits_before"] == [[event.isoformat(), 2.0]]
        assert pack["prices"]["ABC"][-1]["cash_dividend"] == 0.25
        assert pack["rows"][0]["balance"]["total_debt"] == 200
        fields = {c.id: c for c in result.manifest.calculations}
        ev = fields["ABC.enterprise_value"]
        assert (ev.value, ev.unit, ev.balance_date) == (1165, "USD", SHEET.fiscal_date)
        assert "/pack/rows/0/balance/total_debt" in ev.input_ids
        assert fields["ABC.return_pct"].value == 100
        assert fields["ABC.excess_return_pp"].value == pytest.approx(-110)
        assert replay_comps(result.manifest, include_research=True) == result


def test_sector_ranks_before_paging_and_uses_known_members(tmp_path: Path) -> None:
    import json
    from typing import Any
    from unittest.mock import patch

    from onefinance.core.client import OneFinanceClient
    from onefinance.core.models import IncomeStatement, StatementCitation

    common = dict(
        sector="Tech", industry="Chips", effective_from="2022-01-01", known_from="2022-01-01"
    )
    entries = [
        dict(common, issuer_id=t, symbol=t) for t in ("A", "B", "C", "D", "E", "F", "G", "H", "I")
    ]
    entries[1].update(effective_to="2023-01-01", known_to="2024-05-01", exit_reason="removed")
    entries[2].update(known_from="2024-05-01")
    entries[3].update(cik="0000000099")
    entries[4].update(industry="Software")
    entries[5].pop("industry")
    roster = dict(
        source="test index",
        coverage_start="2022-01-01",
        coverage_end="2023-12-31",
        coverage="complete",
        intervals=entries,
    )
    path = tmp_path / "members.json"
    path.write_text(json.dumps(roster))

    def fetch(symbol: str, *args: Any, **kwargs: Any) -> list[IncomeStatement]:
        if symbol == "G":
            raise InsufficientDataError("No filing")
        value = {"A": 300.0, "B": 100.0, "D": 600.0, "H": 800.0, "I": 800.0}[symbol]
        first = date(2022, 10, 1)
        end = date(2023, 9, 30)
        cite = StatementCitation(
            cik=f"{ord(symbol if symbol != 'I' else 'H'):010d}",
            accession=f"acc-{symbol}",
            unit="USD",
            raw_value=value,
            start=first,
            end=end,
        )
        return [
            IncomeStatement(
                symbol=symbol,
                source="edgar",
                fetched_at=NOW,
                period="FY2024",
                fiscal_year=2024,
                period_kind="annual",
                fiscal_start=first,
                fiscal_date=end,
                revenue=value,
                cost_of_revenue=None,
                gross_profit=None,
                operating_income=None,
                net_income=None,
                eps_basic=None,
                eps_diluted=None,
                currency="USD",
                currency_confirmed=True,
                citations={"revenue": cite},
            )
        ]

    with OneFinanceClient() as client, patch.object(client, "get_financials", side_effect=fetch):
        args = [
            "sector",
            "tech",
            "--industry",
            "chips",
            "--membership",
            str(path),
            "--years",
            "2022,2023",
            "--known-at",
            "2024-04-30",
            "--limit",
            "1",
        ]
        first = invoke(client, args)
        second = invoke(client, [*args, "--offset", "1"])
    assert first["metadata"]["partial"] and first["data"]["known_at"] == "2024-04-30"
    empty, group = first["data"]["years"]
    assert empty["ranked"] == 0 and empty["statistics"]["median"] is None
    assert group["unclassified"] == ["F"]
    reasons = {r["symbol"]: r["missing_reason"] for r in group["missing"]}
    assert set(reasons) == {"D", "G", "H", "I"}
    assert reasons["D"] == "issuer_mismatch"
    assert reasons["H"] == reasons["I"] == "duplicate_cik"
    assert group["statistics"]["median"] == 200 and group["statistics"]["iqr"] == 100
    assert group["concentration"]["hhi"] == 6250 and group["ranked"] == 2
    assert group["page_limited"] and group["next_offset"] == 1
    assert group["rows"][0]["evidence"]["revenue"]["accession"] == "acc-A"
    assert group["rows"][0]["fiscal_year"] == 2024
    page = second["data"]["years"][1]
    assert page["statistics"] == group["statistics"] and page["next_offset"] is None
    assert page["rows"][0]["rank"] == 2 and page["rows"][0]["peer_revenue_share_pct"] == 25
