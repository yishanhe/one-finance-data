"""Missing daily event columns and dated corporate action revisions."""

from pathlib import Path
from unittest.mock import patch

import pytest

from onefinance._clock import use_clock
from onefinance.core.client import OneFinanceClient
from onefinance.core.errors import InvalidArgumentError
from tests.unit.test_cli_cache_metadata import invoke
from tests.unit.test_clock import FixedClock
from tests.unit.test_price_comparisons import history
from tests.unit.test_price_series import AFTER_CLOSE, SESSIONS, SETTLED


@use_clock(FixedClock(instant=SETTLED))
@pytest.mark.parametrize("defect", ["none", "cash", "split", "gap", "mixed"])
def test_empty_action_history_requires_covered_sessions(tmp_path: Path, defect: str) -> None:
    bars = [b.model_copy(update=dict(cash_dividend=0)) for b in history()]
    if defect == "gap":
        bars.pop(1)
    elif defect != "none":
        field = {"cash": "cash_dividend", "split": "split_ratio", "mixed": "source"}[defect]
        bars[1] = bars[1].model_copy(update={field: "other" if defect == "mixed" else None})
    with (
        OneFinanceClient(cache_dir=tmp_path, audit=False) as client,
        patch.object(client, "get_price_history", return_value=bars),
    ):
        response = invoke(client, ["actions", "AAPL", "--start", str(SESSIONS[0])])
    data = response["data"]
    assert data["events"] == []
    assert (response["metadata"]["data_quality"] == "complete") == (defect == "none")
    assert (data["split_coverage"] == "none_reported") == (defect in {"none", "cash"})
    assert (data["dividend_coverage"] == "none_reported") == (defect in {"none", "split"})
    if defect == "gap":
        assert data["missing_sessions"] == [str(SESSIONS[1])] and data["through"] is None


@use_clock(FixedClock(instant=SETTLED))
def test_corrections_do_not_double_adjust_or_count_new_dates(tmp_path: Path) -> None:
    bars = [b.model_copy(update=dict(cash_dividend=0, fetched_at=AFTER_CLOSE)) for b in history()]
    bars[0] = bars[0].model_copy(update={"cash_dividend": 0.25})
    bars[1] = bars[1].model_copy(update={"split_ratio": 4})
    later = [b.model_copy(update=dict(fetched_at=SETTLED)) for b in bars]
    later[0] = later[0].model_copy(update={"cash_dividend": 0.2})
    later[1] = later[1].model_copy(update={"split_ratio": 0})
    later[-1] = later[-1].model_copy(update={"split_ratio": 0.2})
    start = str(SESSIONS[0])
    with (
        OneFinanceClient(cache_dir=tmp_path, audit=False) as client,
        patch.object(
            client, "get_price_history", side_effect=[bars[:-1], later, later[:-1], later]
        ),
    ):
        previous = client.get_action_history("AAPL", start, str(SESSIONS[-2])).model_dump(
            mode="json"
        )
        result = client.get_action_history("AAPL", start, previous=previous)
        stale = client.get_action_history("AAPL", start, previous=previous)
        reused = client.get_action_history("AAPL", start, previous=result.model_dump(mode="json"))
        assert reused.revisions is None and "overlapping_observation_times" in reused.issues
        with pytest.raises(InvalidArgumentError):
            client.get_action_history("AAPL", start, previous={**previous, "symbol": "MSFT"})
    assert result.compared_at == AFTER_CLOSE and result.revisions
    assert [p.value for p in result.events] == [0.2, 0.2]
    assert result.events[0].unit == "USD_per_split_adjusted_share"
    assert result.events[1].unit == "new_shares_per_old_share"
    change, removed = result.revisions
    assert change.before and change.before.value == 0.25 and change.after == result.events[0]
    assert removed.after is None and removed.before and removed.before.value == 4
    assert stale.stale and stale.revisions is None and stale.split_coverage == "unknown"
