from datetime import timedelta
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from onefinance.cache.manager import completed_sessions
from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import PriceBar, TreasuryRate
from tests.unit.test_drivers import annual_data
from tests.unit.test_research import research_client
from tests.unit.test_valuation import NOW, PROFILE


def prices(symbol: str, *args: object, **kwargs: object) -> list[PriceBar]:
    return [
        PriceBar(
            symbol=symbol,
            date=d,
            open=10,
            high=300,
            low=10,
            close=10,
            adj_close=10 + i,
            volume=10,
            source="yfinance",
            fetched_at=NOW,
        )
        for i, d in enumerate(completed_sessions(253))
    ]


def test_cost_of_capital(tmp_path: Path) -> None:
    fy, sheets, _ = annual_data()
    end = completed_sessions(1)[0]
    curve = TreasuryRate(date=end, year_10=4.0, source="treasury", fetched_at=NOW)
    with (
        research_client(tmp_path) as client,
        patch.object(
            client,
            "get_treasury_rates",
            return_value=[
                curve,
                curve.model_copy(update={"date": end + timedelta(days=1), "year_10": 8.0}),
            ],
        ),
        patch.object(client, "get_info", return_value=PROFILE) as info,
    ):
        assert isinstance(client.get_financials, Mock)
        assert isinstance(client.get_price_history, Mock)
        client.get_financials.side_effect = [[fy], sheets] * 4
        client.get_price_history.side_effect = prices
        result = client.get_wacc("ABC", equity_premium=0.05, market_debt=100.0)
        assert result.beta == pytest.approx(1)
        assert result.curve_date == end and result.treasury_10y == 0.04
        assert result.pretax_debt_cost == 0.05 and result.effective_tax_rate == 0.25
        assert result.equity_weight == 0.9 and result.debt_basis == "caller_market_value"
        assert result.wacc == pytest.approx(0.9 * 0.09 + 0.1 * 0.05 * 0.75)
        proxy = client.get_wacc("ABC", equity_premium=0.05)
        assert proxy.debt_value == 110 and proxy.debt_basis == "year_end_book_proxy"
        client.get_price_history.side_effect = lambda s, *args, **kwargs: prices(s)[1:]
        gap = client.get_wacc("ABC", equity_premium=0.05)
        assert (
            gap.beta is None
            and gap.wacc is None
            and gap.errors["SPY"] == "INCOMPLETE_ADJUSTED_HISTORY"
        )
        client.get_price_history.side_effect = prices
        info.return_value = PROFILE.model_copy(update={"currency": "EUR"})
        assert client.get_wacc("ABC", equity_premium=0.05).wacc is None
        with pytest.raises(InvalidArgumentError):
            client.get_wacc("ABC", equity_premium=5.0)
