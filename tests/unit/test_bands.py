from datetime import UTC, date, datetime
from pathlib import Path
from unittest.mock import patch

import pytest

from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import CorporateAction, PriceBar
from tests.unit.test_research import research_client

DAYS = [date(2025, 1, 31), date(2025, 2, 28), date(2025, 3, 31)]
STAMP = datetime(2025, 4, 1, tzinfo=UTC)
BARS = [
    PriceBar(
        symbol="ABC",
        date=d,
        open=10,
        high=40,
        low=10,
        close=10 * (i + 1),
        adj_close=8,
        volume=5,
        source="yfinance",
        split_adjusted=True,
        fetched_at=STAMP,
    )
    for i, d in enumerate(DAYS)
]


def test_forward_cutoff(tmp_path: Path) -> None:
    actions = [
        CorporateAction(
            symbol="ABC", date=DAYS[0], source="yfinance", action_type="dividend", fetched_at=STAMP
        )
    ]
    vintages = [
        dict(
            symbol="ABC",
            as_of=str(d) + "T20:30:00Z",
            currency="USD",
            source="est",
            basis="GAAP",
            ntm_eps=2,
        )
        for d in DAYS
    ]
    with (
        research_client(tmp_path) as client,
        patch("onefinance.core.bands.completed_sessions", return_value=DAYS),
        patch.object(client, "get_price_history", return_value=BARS),
        patch.object(client, "get_corporate_actions", return_value=actions),
    ):
        with pytest.raises(InvalidArgumentError):
            client.get_bands("ABC", metric="forward_pe")
        model = client.get_bands("ABC", metric="forward_pe", vintages=vintages)
        assert model.count == 2 and model.median == 7.5 and model.current is None
        assert model.observations[-1].exclusion == "missing_same_session_vintage"
        vintages[-1]["as_of"] = "2025-03-31T20:00:00Z"
        vintages[-1]["ntm_eps"] = 6
        model = client.get_bands("ABC", metric="forward_pe", vintages=vintages)
        assert (
            model.percentile == pytest.approx(200 / 3)
            and model.maximum == 10
            and model.minimum == 5
        )
        with pytest.raises(InvalidArgumentError):
            client.get_bands("ABC", metric="forward_pe", vintages=vintages * 2)
