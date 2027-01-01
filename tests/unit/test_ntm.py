from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from onefinance.core.errors import InvalidArgumentError
from tests.unit.test_research import research_client


def snapshot() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for i, d in enumerate(
        [
            "2025-12-31",
            "2026-03-31",
            "2026-06-30",
            "2026-09-30",
            "2026-12-31",
            "2027-03-31",
            "2026-12-31",
            "2027-12-31",
        ]
    ):
        rows.append(
            dict(
                period=d,
                symbol="ABC",
                source="example",
                fetched_at="2026-02-10T18:00:00Z",
                fiscal_date=d,
                frequency="quarterly" if i < 6 else "annual",
                eps_basis="GAAP",
                eps_currency="USD",
                eps_estimate=i - 1,
                revenue_estimate=i * 10 if i != 2 else None,
            )
        )
    return rows


def test_four_unreported(tmp_path: Path) -> None:
    with (
        research_client(tmp_path) as client,
        patch.object(client, "get_forward_estimates") as fetch,
    ):
        rows = snapshot()
        model = client.get_ntm(
            "ABC", last_reported="2025-12-31", estimates=[*reversed(rows), rows[1]]
        )
        fetch.assert_not_called()
        assert (
            model.fy1 and model.fy1.eps_estimate == 5 and model.fy2 and model.fy2.eps_estimate == 6
        )
        assert model.metrics["eps"].value == 6 and model.metrics["eps"].count == 4
        assert (
            model.metrics["revenue"].missing == ["Q+2"] and model.metrics["revenue"].value is None
        )
        del rows[3]
        gap = client.get_ntm("ABC", last_reported="2025-12-31", estimates=rows)
        assert gap.metrics["eps"].quarters == [0, 1, None, 3]
        with pytest.raises(InvalidArgumentError):
            client.get_ntm("ABC", estimates=rows)


def test_incompatible_rows(tmp_path: Path) -> None:
    with research_client(tmp_path) as client:
        rows = snapshot()
        rows[1]["eps_currency"] = "EUR"
        result = client.get_ntm("ABC", last_reported="2025-12-31", estimates=rows)
        assert result.metrics["eps"].exclusion == "incompatible_currency_or_basis"
        rows.append(dict(rows[1], eps_estimate=100))
        conflict = client.get_ntm("ABC", last_reported="2025-12-31", estimates=rows)
        assert (
            conflict.errors["Q+1"] == "ambiguous_period" and conflict.metrics["eps"].value is None
        )
        rows[1]["source"] = "another"
        with pytest.raises(InvalidArgumentError):
            client.get_ntm("ABC", last_reported="2025-12-31", estimates=rows)
