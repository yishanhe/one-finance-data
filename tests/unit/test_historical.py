from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from onefinance.core.client import OneFinanceClient
from onefinance.core.models import CorporateAction, PriceBar
from onefinance.indicators.historical import historical_rows
from onefinance.providers.edgar import SecEdgarProvider
from tests.unit.test_edgar_provider import _eps, _shares, _usd, _versions


def test_historical_cutoff_cache_and_amendments(tmp_path: Path) -> None:
    dates = [date(2024, 11, d) for d in (1, 4, 5)]
    provider = SecEdgarProvider()
    with (
        patch.object(provider, "_get_json", side_effect=_versions) as calls,
        OneFinanceClient(provider, cache_dir=tmp_path, audit=False) as client,
    ):
        rows = historical_rows(client, "AAPL", dates, [], {"net_margin"}, False)
        assert [rows[d]["values"]["net_margin"] for d in dates] == pytest.approx(
            [10 / 100, 11 / 102, 11 / 103]
        )
        assert sum("companyfacts" in c.args[0] for c in calls.call_args_list) == 1
        calls.reset_mock()
        assert historical_rows(client, "AAPL", dates, [], {"net_margin"}, False) == rows
        calls.assert_not_called()


def test_historical_ratios_and_splits(tmp_path: Path) -> None:
    def facts(url: str) -> Any:
        payload = _versions(url)
        if "companyfacts" in url:
            data = payload["facts"]["us-gaap"]
            base = dict(
                end="2024-09-28",
                form="10-K",
                fy=2024,
                fp="FY",
                filed="2024-11-01",
                accn="0000320193-24-000001",
            )
            data.update(
                Assets=_usd([dict(base, val=80), dict(base, end="2023-09-30", val=70)]),
                StockholdersEquity=_usd([dict(base, val=50), dict(base, end="2023-09-30", val=30)]),
                DebtLongtermAndShorttermCombinedAmount=_usd([dict(base, val=20)]),
                CommonStockSharesOutstanding=_shares([dict(base, val=10)]),
                EarningsPerShareDiluted=_eps([dict(base, start="2023-10-01", val=2)]),
            )
        return payload

    end = date(2024, 11, 1)
    stamp = datetime(2025, 1, 2, tzinfo=UTC)
    bar = PriceBar(
        symbol="AAPL",
        date=end,
        close=15,
        open=15,
        high=15,
        low=15,
        adj_close=14,
        volume=10,
        source="yfinance",
        split_adjusted=True,
        fetched_at=stamp,
    )
    split = CorporateAction(
        symbol="AAPL",
        action_type="split",
        split_ratio=2,
        date=date(2024, 12, 3),
        source="yfinance",
        fetched_at=stamp,
    )
    provider = SecEdgarProvider()
    with (
        patch.object(provider, "_get_json", side_effect=facts),
        OneFinanceClient(provider, cache_dir=tmp_path, audit=False) as client,
        patch.object(client, "get_corporate_actions", return_value=[split]) as actions,
    ):
        fields = {"pe_ratio", "return_on_equity", "debt_to_equity", "net_margin"}
        row = historical_rows(client, "AAPL", [end], [bar], fields, False)[end]
        assert row["values"] == pytest.approx(
            dict(pe_ratio=15, return_on_equity=0.25, debt_to_equity=0.4, net_margin=0.1)
        )
        cap = historical_rows(client, "AAPL", [end], [bar], {"price_to_sales", "pb_ratio"}, False)[
            end
        ]
        assert cap["values"] == pytest.approx(dict(price_to_sales=3, pb_ratio=6))
        actions.return_value = [split.model_copy(update={"date": date(2024, 10, 1)})]
        row = historical_rows(client, "AAPL", [end], [bar], fields, False)[end]
        assert row["exclusions"]["pe_ratio"] == "split_basis_uncertain"
