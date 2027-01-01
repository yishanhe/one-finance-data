from datetime import date
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from onefinance.core.errors import InvalidArgumentError
from tests.unit.test_comps import row_fixture
from tests.unit.test_research import research_client


def disclosure() -> dict[str, Any]:
    return dict(
        symbol="ABC",
        fiscal_date="2025-12-15",
        currency="USD",
        metric="ebitda",
        reported=100,
        adjusted=106,
        citation="Annual release p5",
        items=[
            dict(category="sbc", label="Awards", amount=10, citation="p5 row 1"),
            dict(category="tax", label="Tax impact", amount=-4, citation="p5 row 2"),
        ],
    )


def test_adjustments(tmp_path: Path) -> None:
    with research_client(tmp_path) as client:
        fy = row_fixture().income[0].model_copy(update={"normalized_ebitda": 103})
        assert isinstance(client.get_financials, Mock)
        client.get_financials.side_effect = lambda s, k, *a, **kw: [fy] if k == "income" else []
        row = client.get_adjustments("abc", disclosures=[disclosure()]).periods[0]
        assert row.reported["ebitda"] == 100 and row.vendor_normalized["normalized_ebitda"] == 103
        assert row.issuer["ebitda"].status == "reconciled"
        assert row.issuer["ebitda"].calculated == 106 and row.issuer["ebitda"].residual == 0
        assert row.exclusions["issuer.ebit"] == "no_disclosure"
        for update, status in [
            ({"reported": 98}, "base_mismatch"),
            ({"adjusted": 107}, "unreconciled"),
        ]:
            out = client.get_adjustments("ABC", disclosures=[{**disclosure(), **update}])
            assert out.periods[0].exclusions["issuer.ebitda"] == status
        bad_input: dict[str, Any]
        for bad_input in (
            {"symbol": "BAD"},
            {"currency": "EUR"},
            {"items": []},
            {"citation": " "},
            {"fiscal_date": "2025-12-31"},
            {"adjusted": float("nan")},
        ):
            with pytest.raises(InvalidArgumentError):
                client.get_adjustments("ABC", disclosures=[{**disclosure(), **bad_input}])
        prior = fy.model_copy(update={"fiscal_date": date(2024, 12, 15)})
        client.get_financials.side_effect = lambda s, k, *a, **kw: (
            [fy, prior] if k == "income" else []
        )
        earlier = {**disclosure(), "fiscal_date": "2024-12-15"}
        for adjusted, expected in [(106, {"Awards", "Tax impact"}), (107, set())]:
            result = client.get_adjustments(
                "ABC", disclosures=[disclosure(), {**earlier, "adjusted": adjusted}]
            )
            assert {r.label for r in result.repeated_adjustments} == expected
