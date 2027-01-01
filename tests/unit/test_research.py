"""Batch limits, coverage and shared inputs."""

from pathlib import Path
from unittest.mock import Mock

import pytest

from onefinance.cache.manager import completed_sessions
from onefinance.core.client import OneFinanceClient
from onefinance.core.errors import InvalidArgumentError, ProviderError
from onefinance.core.models import PriceBar
from tests.unit.test_cli_cache_metadata import invoke
from tests.unit.test_client import _FakeProvider
from tests.unit.test_valuation import NOW, PROFILE, QUOTE, RATIOS, SHEET


def research_client(tmp_path: Path) -> OneFinanceClient:
    client = OneFinanceClient(_FakeProvider(), cache_dir=tmp_path, audit=False)

    def prices(s: str, *args: object, **kwargs: object) -> list[PriceBar]:
        return [
            PriceBar(
                symbol=s,
                date=d,
                open=10,
                high=50,
                low=10,
                close=10 + i,
                adj_close=10 + i,
                volume=1,
                source="test",
                fetched_at=NOW,
            )
            for i, d in enumerate(completed_sessions(22))
        ]

    def batch(items: list[str], **kwargs: object) -> list[object]:
        return [
            QUOTE.model_copy(update={"symbol": s})
            if s != "BAD"
            else ProviderError("DATA_NOT_FOUND", "missing", provider="fake")
            for s in items
        ]

    client.get_quotes = Mock(side_effect=batch)  # type: ignore[method-assign]
    client.get_infos = Mock(  # type: ignore[method-assign]
        side_effect=lambda names, **kw: [PROFILE.model_copy(update={"symbol": s}) for s in names]
    )
    client.get_price_history = Mock(side_effect=prices)  # type: ignore[method-assign]
    client.get_ratios = Mock(return_value=[RATIOS])  # type: ignore[method-assign]
    client.get_financials = Mock(  # type: ignore[method-assign]
        side_effect=lambda s, kind, *a, **kw: [SHEET] if kind == "balance" else []
    )
    return client


def test_shared_benchmark_and_duplicates(tmp_path: Path) -> None:
    with research_client(tmp_path) as client:
        pack = client.get_research(["abc", "bad", "ABC", "spy"], max_workers=2)
        assert [r.symbol for r in pack.rows] == ["ABC", "BAD", "SPY"]
        assert pack.rows[1].errors["quote"] == "DATA_NOT_FOUND"
        assert pack.rows[0].excess_return_pp == 0
        assert pack.rows[2].performance == pack.benchmark_return
        assert isinstance(client.get_price_history, Mock)
        assert client.get_price_history.call_count == 3
        assert isinstance(client.get_infos, Mock)
        assert client.get_infos.call_count == 2
        assert pack.requests_used == 4 + 3 + 4 * 3
        assert "income" in pack.rows[1].errors
        assert "citations" not in pack.wire()["rows"][0]["ev"]


def test_budget_counts_and_cli(tmp_path: Path) -> None:
    with research_client(tmp_path) as client:
        out = invoke(client, ["research", "ABC,BAD", "--request-budget", "2"])
        assert out["metadata"]["data_quality"] == "partial"
        assert out["data"]["requests_used"] == 2
        assert out["data"]["benchmark_error"] == "BUDGET_EXHAUSTED"
        assert out["data"]["rows"][0]["covered"] == ["profile", "quote"]
        assert out["data"]["rows"][0]["errors"]["balance"] == "BUDGET_EXHAUSTED"
        assert isinstance(client.get_financials, Mock)
        client.get_financials.assert_not_called()
        with pytest.raises(InvalidArgumentError):
            client.get_research([], request_budget=1)
        with pytest.raises(InvalidArgumentError):
            client.get_research(["ABC"], max_workers=0)
