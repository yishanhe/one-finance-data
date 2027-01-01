"""Independent ending balances, EPS checks and split evidence."""

from datetime import date
from pathlib import Path
from unittest.mock import Mock

import pytest

from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import CorporateAction, StatementCitation
from onefinance.core.shares import share_period
from tests.unit.test_comps import row_fixture
from tests.unit.test_research import research_client
from tests.unit.test_valuation import NOW, SHEET


def test_split_basis_and_numerator_warning() -> None:
    fy = row_fixture().income[0]
    values = {
        "weighted_avg_shares_basic": 100.0,
        "weighted_avg_shares_diluted": 110.0,
        "eps_basic": 1.0,
        "eps_diluted": 0.98,
        "net_income_common": 100.0,
        "shares_new_issues": 4.0,
        "shares_repurchased": 2.0,
    }
    refs = {
        k: StatementCitation(
            unit="USD/shares"
            if k.startswith("eps_")
            else ("USD" if k == "net_income_common" else "shares"),
            end=fy.fiscal_date,
            raw_value=v,
            accession="abc",
            split_basis="abc",
        )
        for k, v in values.items()
    }
    fy = fy.model_copy(update={**values, "citations": refs, "fiscal_start": date(2024, 12, 16)})
    sheet = SHEET.model_copy(update={"shares_outstanding_end": 99.0})
    actions = [
        CorporateAction(
            symbol="ABC", date=d, action_type="split", split_ratio=2, source="test", fetched_at=NOW
        )
        for d in [date(2024, 12, 15), date(2025, 2, 1), date(2026, 1, 1)]
    ]
    row = share_period(fy, sheet, actions)
    assert row.shares_outstanding_end == 99
    assert row.incremental_diluted_shares == 10 and row.dilution_pct == 10
    assert row.splits == [actions[1]] and "split_in_period" in row.warnings
    assert "possible_diluted_numerator_adjustment_or_rounding" in row.warnings
    assert row.share_activity == {"shares_new_issues": 4, "shares_repurchased": 2}
    refs["weighted_avg_shares_basic"] = refs["weighted_avg_shares_basic"].model_copy(
        update={"split_basis": "other"}
    )
    excluded = share_period(fy, None, [])
    assert excluded.incremental_diluted_shares is None and excluded.dilution_pct is None
    assert "missing_ending_shares" in excluded.warnings
    assert "basic" not in excluded.eps_using_common


def test_no_ending_data_or_split_coverage(tmp_path: Path) -> None:
    with research_client(tmp_path) as client:
        assert isinstance(client.get_financials, Mock)
        client.get_financials.side_effect = [row_fixture().income, []]
        client.get_corporate_actions = Mock(return_value=[])  # type: ignore[method-assign]
        bridge = client.get_share_bridge("abc", limit=1)
        assert bridge.errors["actions"] == "NO_COVERAGE"
        assert len(bridge.periods) == 1 and bridge.periods[0].shares_outstanding_end is None
        assert bridge.metadata()["data_quality"] == "partial"
        with pytest.raises(InvalidArgumentError):
            client.get_share_bridge("ABC", limit=0)
