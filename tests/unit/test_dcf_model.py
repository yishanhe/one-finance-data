from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from onefinance.core.errors import InvalidArgumentError, ProviderError
from onefinance.core.models import DCFValuation
from tests.unit.test_research import research_client
from tests.unit.test_valuation import NOW

PARAMS: dict[str, Any] = dict(
    base_fcf=100.0,
    growth=[0.08, 0.06],
    wacc=0.10,
    terminal_growth=0.02,
    net_debt=50.0,
    shares=10.0,
    price=120.0,
)


def test_model_and_reverse(tmp_path: Path) -> None:
    with research_client(tmp_path) as client, patch.object(client, "get_dcf") as vendor:
        d = client.get_dcf_model("abc", **PARAMS)
        vendor.assert_not_called()
        tv = 108 * 1.06 * 1.02 / 0.08
        ev = 108 / 1.1 + (108 * 1.06 + tv) / 1.21
        assert d.enterprise_value == pytest.approx(ev)
        assert d.terminal_share_of_ev == pytest.approx(tv / 1.21 / ev)
        assert d.value_per_share == pytest.approx((ev - 50) / 10)
        assert d.sensitivity[4].value_per_share == d.value_per_share
        assert d.implied_annual_growth is not None
        solved = client.get_dcf_model("abc", **dict(PARAMS, growth=[d.implied_annual_growth] * 2))
        assert solved.value_per_share == pytest.approx(120.0)
        vendor.side_effect = ProviderError("DATA_NOT_FOUND", "missing", provider="fmp")
        check = client.get_dcf_model("abc", **PARAMS, compare=True, no_cache=True)
        vendor.assert_called_once_with("ABC", no_cache=True)
        assert check.enterprise_value == d.enterprise_value
        assert check.provider_error == "DATA_NOT_FOUND"
        vendor.side_effect = None
        vendor.return_value = DCFValuation(
            symbol="ABC", dcf=99, stock_price=88, dcf_date=NOW.date(), fetched_at=NOW, source="fmp"
        )
        ok = client.get_dcf_model("abc", **PARAMS, compare=True)
        assert ok.provider_dcf and ok.provider_dcf.dcf == 99
        assert ok.value_per_share == d.value_per_share and ok.price == 120
        assert ok.metadata()["sources"] == ["caller", "fmp"]


def test_edge_cases(tmp_path: Path) -> None:
    with research_client(tmp_path) as client:
        result = client.get_dcf_model(
            "abc", **dict(PARAMS, net_debt=-1300.0, terminal_growth=0.099)
        )
        assert result.implied_annual_growth is None and result.reverse_exclusion
        assert result.sensitivity[0].value_per_share is None
        assert result.sensitivity[0].exclusion == "invalid_rate_pair"
        change: dict[str, Any]
        for change in (
            dict(base_fcf=0),
            dict(net_debt=float("nan")),
            dict(growth=[]),
            dict(growth=[-1.0]),
            dict(wacc=0.019),
            dict(terminal_growth=0.1),
            dict(shares=0),
            dict(price=-1),
        ):
            with pytest.raises(InvalidArgumentError):
                client.get_dcf_model("abc", **dict(PARAMS, **change))
