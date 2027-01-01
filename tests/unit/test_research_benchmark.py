"""Exercise fixed numeric, missing-data and period checks for each agent entry point."""

import pytest

from scripts.research_benchmark import benchmark, score


@pytest.mark.asyncio
async def test_research_benchmark() -> None:
    report = await benchmark(0.001)
    assert report["completed"] == report["attempts"] == 12
    assert report["cost_per_completed_analysis_usd"] == pytest.approx(0.005)
    for row in report["results"]:
        assert row["client_calls"] == (13 if row["case"] == "peers" else 1)
        assert row["latency_ms"] >= 0 and row["response_bytes"] > 0
    with pytest.raises(ValueError):
        await benchmark(-1)


def test_detect_invented_value_and_wrong_period() -> None:
    wrong = [
        {
            "eps_actual": 2.5,
            "revenue_actual": 0,
            "fiscal_date": "2025-10-22",
            "report_date": "2025-10-22",
        }
    ]
    assert score("earnings", wrong) == {
        "unsupported_numbers": 1,
        "missing_fields": 1,
        "period_mistakes": 1,
    }
