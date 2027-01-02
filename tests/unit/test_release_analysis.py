"""Reuse one dated exhibit across the results and guidance analyses."""

import json
from datetime import date
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from onefinance.core.errors import InsufficientDataError, InvalidArgumentError
from onefinance.core.models import IncomeStatement
from tests.unit.test_cli_cache_metadata import invoke
from tests.unit.test_comps import row_fixture
from tests.unit.test_exhibits import FILING, HOME, doc
from tests.unit.test_reconciliations import HTML
from tests.unit.test_research import research_client

INDEX = doc(
    HOME + "index.html",
    "<table><tr><td>2</td><td>Release</td>"
    '<td><a href="release.htm">file</a></td><td>EX-99.1</td></tr></table>',
)
INTERVAL = "Q4 2026=2026-10-01/2026-12-31"
RELEASE = doc(
    HOME + "release.htm",
    HTML,
    text="For Q4 2026, we expect:\nRevenue of between $2.649 - $2.653 billion.\n"
    "Adjusted EPS $1 to $2.",
)


def income() -> list[IncomeStatement]:
    base = row_fixture().income[0]
    return [
        base.model_copy(
            update={
                "period_kind": "quarterly",
                "fiscal_date": date.fromisoformat(day),
                "eps_diluted": eps,
            }
        )
        for day, eps in [
            ("2026-06-30", 1),
            ("2026-03-31", 0.8),
            ("2025-12-31", 0.7),
            ("2025-09-30", 0.6),
            ("2025-06-30", 0.5),
        ]
    ]


def test_joint_analysis_and_saved_period(tmp_path: Path) -> None:
    with (
        research_client(tmp_path) as c,
        patch.object(c, "get_sec_filings", return_value=[FILING]) as rows,
        patch("onefinance.core.exhibits.document", side_effect=[INDEX, RELEASE]) as read,
    ):
        assert isinstance(c.get_financials, Mock)
        c.get_financials.side_effect = lambda s, k, *a, **kw: income() if k == "income" else []
        data = invoke(
            c, ["adjustments", "ABC", "--release", "latest", "--interval", INTERVAL, "--no-cache"]
        )["data"]
        assert rows.call_count == 1 and read.call_count == 2
        assert all(call.args[-1] is True for call in read.call_args_list)
        assert (
            data["release"]["filing"]["accession"]
            == data["guidance"]["release"]["accession"]
            == FILING.accession
        )
        assert data["guidance"]["history"][0]["midpoint"] == pytest.approx(2651000000)
        assert data["guidance"]["release"]["candidates"][-1]["review_reason"]
        periods = data["periods"]
        assert [p["fiscal_date"] for p in periods] == ["2026-06-30", "2026-03-31", "2025-06-30"]
        assert all(periods[i]["issuer"]["eps_diluted"]["status"] == "reconciled" for i in [0, 2])
        assert "column=2" in periods[2]["issuer"]["eps_diluted"]["disclosure"]["citation"]
        path = tmp_path / "saved.json"
        saved = dict(command="reconciliations", data=data["release"])
        path.write_text(json.dumps(saved))
        again = invoke(c, ["adjustments", "ABC", "--disclosures", str(path)])
        assert again["data"]["periods"] == periods and "caller" in again["metadata"]["sources"]
        limited = c.get_adjustments("ABC", disclosures=saved, limit=1)
        assert (
            len(limited.periods) == 1
            and limited.periods[0].issuer["eps_diluted"].status == "reconciled"
        )
        with pytest.raises(InvalidArgumentError):
            c.get_adjustments("ABC", disclosures=saved, period="annual")
        assert rows.call_count == 1 and read.call_count == 2


@pytest.mark.asyncio
async def test_select_release_and_review_reasons(tmp_path: Path) -> None:
    from onefinance.mcp_server import build_server

    with (
        research_client(tmp_path) as c,
        patch.object(c, "get_sec_filings", return_value=[FILING]),
        patch("onefinance.core.exhibits.document", side_effect=[INDEX, RELEASE] * 4),
    ):
        symbol = "ABC"
        assert FILING.accession
        accession = FILING.accession.replace("-", "")
        cli = invoke(c, ["guidance", symbol, "--release", accession, "--interval", INTERVAL])
        assert cli["metadata"]["sources"] == ["edgar"]
        server = build_server(c)
        mcp = await server.call_tool(
            "get_guidance", dict(symbol=symbol, release=accession, interval=INTERVAL)
        )
        assert hasattr(mcp, "structured_content") and mcp.structured_content
        assert mcp.structured_content["data"] == cli["data"]
        saved = c.get_guidance(
            symbol, inputs={"command": "release-guidance", "data": cli["data"]["release"]}
        )
        assert saved.history and saved.metadata()["sources"] == ["caller"]
        review = c.get_guidance(symbol, release="latest")
        assert not review.history and review.release and review.release.candidates[0].review_reason
        assert review.metadata()["data_quality"] == "partial"
        joint = await server.call_tool(
            "get_adjustments", dict(symbol=symbol, release=accession, with_guidance=True)
        )
        assert hasattr(joint, "structured_content") and joint.structured_content
        data = joint.structured_content["data"]
        assert data["release"]["disclosures"] and data["guidance"]["release"]["candidates"]
        assert data["errors"]["income"] == "INSUFFICIENT_DATA" and not data["periods"]


def test_conflicting_or_unmatched_release_inputs(tmp_path: Path) -> None:
    with (
        research_client(tmp_path) as c,
        patch.object(c, "get_sec_filings", return_value=[FILING]) as rows,
        patch.object(c, "get_sec_filing_history", return_value=Mock(filings=[])),
        patch("onefinance.core.exhibits.document", side_effect=[INDEX, RELEASE]) as read,
    ):
        with pytest.raises(InvalidArgumentError):
            c.get_guidance("ABC", release="latest", inputs={})
        with pytest.raises(InvalidArgumentError):
            c.get_adjustments("ABC", release="latest", disclosures=[])
        with pytest.raises(InvalidArgumentError):
            c.get_adjustments("ABC", with_guidance=True)
        with pytest.raises(InvalidArgumentError):
            c.get_guidance("ABC", interval=INTERVAL)
        with pytest.raises(InvalidArgumentError):
            c.get_guidance("ABC", release="malformed")
        with pytest.raises(InvalidArgumentError):
            c.get_adjustments("ABC", release="latest", interval="invalid")
        assert not rows.called
        with pytest.raises(InsufficientDataError):
            c.get_guidance("ABC", release="0000000123-26-000002")
        rows.return_value = [FILING.model_copy(update={"items": ["9.01"]})]
        with pytest.raises(InsufficientDataError):
            c.get_adjustments("ABC", release="latest")
        read.assert_not_called()
        rows.return_value = [FILING]
        assert isinstance(c.get_financials, Mock)
        c.get_financials.side_effect = [income()[:1], []]
        partial = c.get_adjustments("ABC", release="latest")
        assert partial.errors == {"income.2025-06-30": "MISSING_FISCAL_END"}
        assert partial.periods[0].issuer["eps_diluted"].status == "reconciled"
