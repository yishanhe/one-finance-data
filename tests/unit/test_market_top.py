import json
from datetime import UTC, date, datetime, timedelta
from unittest.mock import Mock, patch

import pytest
from typer.testing import CliRunner

from onefinance.cli.app import app
from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import PriceBar
from onefinance.core.series import build_price_series
from onefinance.indicators.market_top import market_top, resolve_thresholds

COHORT = dict(version="test-v1", source="caller", symbols=["A", "B", "C"])


def bars(closes: list[float], volumes: list[int] | None = None) -> list[PriceBar]:
    count = len(closes)
    return [
        PriceBar(
            symbol="SPY",
            date=date(2024, 1, 5) - timedelta(days=count - 1 - i),
            open=c,
            low=c - 0.1,
            high=c + 0.1,
            close=c,
            adj_close=c,
            volume=(volumes[i] if volumes else 100),
            source="test",
            split_adjusted=True,
            fetched_at=datetime(2025, 1, 1, tzinfo=UTC),
        )
        for i, c in enumerate(closes)
    ]


def rising(count: int = 280, slope: float = 0.5) -> list[PriceBar]:
    return bars([100 + slope * i for i in range(count)])


def test_components_before_composite_on_rising_market() -> None:
    ref = rising()
    rows = {name: rising() for name in "ABC"}
    out = market_top(rows, ref, benchmark="SPY", cohort=COHORT)
    assert list(out["components"]) == [
        "benchmark",
        "breadth",
        "leadership",
        "failed_breakouts",
        "distribution",
    ]
    bench = out["components"]["benchmark"]
    assert bench["new_high_252"] is True
    assert bench["near_high_context"] is True
    assert bench["sessions_since_high"] == 0
    assert bench["distance_from_high_pct"] == pytest.approx(100 * (239.5 / 239.6 - 1))
    breadth = out["components"]["breadth"]
    assert breadth["participation"]["above_ma50"]["pct"] == 100
    assert breadth["participation"]["above_ma200"]["pct"] == 100
    assert (breadth["advances"], breadth["declines"]) == (3, 0)
    leadership = out["components"]["leadership"]
    assert leadership["median_excess_63_pp"] == pytest.approx(0)
    assert leadership["positive_excess_63_share_pct"] == 0
    failed = out["components"]["failed_breakouts"]
    assert failed["failed_recent"] == 0 and failed["failed_share_pct"] == 0
    dist = out["components"]["distribution"]
    assert dist["distribution_pressure"]["d25_count"] == 0
    composite = out["composite"]
    assert composite["available"] is True
    assert sum(composite["weights"].values()) == pytest.approx(1)
    expected = sum(0.2 * comp["flag_rate"] for comp in out["components"].values())
    assert composite["score"] == pytest.approx(expected)
    assert composite["interpretation"] == "evidence_count_only_no_top_call"
    assert out["status"] == "ok"
    assert out["thresholds"]["version"] == "market-top-thresholds-v1"
    assert out["history"]["21"]["as_of"] == ref[-22].date
    assert out["history"]["63"]["composite"]["available"] is True


def test_deteriorating_cohort_flags_breadth_and_leadership() -> None:
    ref = rising()
    falling = bars([200 - 0.4 * i for i in range(280)])
    rows = {name: falling for name in "ABC"}
    out = market_top(rows, ref, benchmark="SPY", cohort=COHORT, history_lags=[])
    breadth = out["components"]["breadth"]
    assert breadth["participation"]["above_ma50"]["pct"] == 0
    assert breadth["participation"]["above_ma200"]["pct"] == 0
    assert breadth["participation"]["low_252"]["count"] == 3
    assert breadth["participation"]["high_252"]["count"] == 0
    checks = {c["name"]: c["triggered"] for c in breadth["checks"]}
    assert all(checks.values())
    leadership = out["components"]["leadership"]
    assert leadership["median_excess_63_pp"] < 0
    assert leadership["positive_excess_63_share_pct"] == 0
    # Breadth and leadership flag fully; benchmark, failures, distribution do not.
    assert out["composite"]["score"] == pytest.approx(0.4)


def test_failed_breakouts_and_distribution_counts() -> None:
    # Flat, a 5-session breakout to 110, then a close back under the pivot.
    closes = [100.0] * 270 + [110.0] * 5 + [99.0] * 5
    rows = {"A": bars(closes), "B": bars(closes), "C": rising()}
    # Benchmark: flat, then 30 sessions down 0.3% on rising volume.
    bench_closes = [100.0] * 250
    price = 100.0
    for _ in range(30):
        price *= 0.997
        bench_closes.append(price)
    volumes = [100] * 250 + [100 + 10 * i for i in range(30)]
    out = market_top(rows, bars(bench_closes, volumes), benchmark="SPY", cohort=COHORT)
    failed = out["components"]["failed_breakouts"]
    assert failed["per_symbol"]["A"]["failed_recent"] is True
    assert failed["failed_recent"] == 2
    assert failed["failed_share_pct"] == pytest.approx(200 / 3)
    dist = out["components"]["distribution"]
    assert dist["distribution_pressure"]["d5_count"] == 6
    assert dist["distribution_pressure"]["d25_count"] >= 25
    checks = {c["name"]: c["triggered"] for c in dist["checks"]}
    assert all(checks.values())


def test_partial_cohort_and_short_history_null_composite() -> None:
    rows = {name: rising() for name in "ABC"}
    out = market_top(rows, rising(), benchmark="SPY", cohort=COHORT, complete_cohort=False)
    assert out["composite"]["available"] is False
    assert out["composite"]["score"] is None
    assert out["composite"]["reason"] == "cohort_incomplete"
    assert out["status"] == "partial"

    short = {name: rising(60) for name in "ABC"}
    out = market_top(short, rising(60), benchmark="SPY", cohort=COHORT)
    assert out["components"]["benchmark"]["high_252"] is None
    assert out["components"]["benchmark"]["new_high_252"] is None
    assert out["components"]["breadth"]["participation"]["above_ma200"]["pct"] is None
    assert "leadership" in out["composite"]["missing_components"]
    assert out["composite"]["score"] is None
    assert out["history"]["63"]["available"] is False


def test_threshold_overrides_labeled_and_validated() -> None:
    values, meta = resolve_thresholds({"near_high_pct": 3})
    assert values["near_high_pct"] == 3
    assert meta["source"] == "caller_override"
    assert meta["version"] == "market-top-thresholds-v1+caller"
    assert meta["overridden"] == ["near_high_pct"]
    with pytest.raises(InvalidArgumentError):
        resolve_thresholds({"nope": 1})
    with pytest.raises(InvalidArgumentError):
        resolve_thresholds({"near_high_pct": 101})
    with pytest.raises(InvalidArgumentError):
        market_top({}, rising(), benchmark="SPY", cohort=COHORT, history_lags=[999])


def test_lag_snapshot_ignores_later_bars() -> None:
    base = {name: rising() for name in "ABC"}
    crashed = {
        name: bars([b.close for b in rows[:-21]] + [50.0] * 21) for name, rows in base.items()
    }
    ref = rising()
    ref_crashed = bars([b.close for b in ref[:-21]] + [50.0] * 21)
    first = market_top(base, ref, benchmark="SPY", cohort=COHORT, history_lags=[21])
    second = market_top(crashed, ref_crashed, benchmark="SPY", cohort=COHORT, history_lags=[21])
    assert first["history"]["21"] == second["history"]["21"]
    assert first["components"]["breadth"]["advances"] != second["components"]["breadth"]["advances"]


def test_market_top_cli() -> None:
    from onefinance.core.client import OneFinanceClient

    client = Mock()
    client.get_market_top.side_effect = OneFinanceClient.get_market_top.__get__(client)
    rows = rising()

    def fetch(name: str, *args: object, **kwargs: object) -> object:
        return build_price_series(name, rows, rows[0].date, rows[-1].date)

    client.get_price_series.side_effect = fetch
    with patch("onefinance.cli.app._make_client", return_value=client):
        result = CliRunner().invoke(
            app,
            [
                "market-top",
                "XLK",
                "XLF",
                "--benchmark",
                "SPY",
                "--history-lags",
                "21",
                "--as-of",
                "2024-01-05",
            ],
        )
    assert result.exit_code == 0, result.stdout
    payload = json.loads(result.stdout)
    assert payload["command"] == "market-top"
    assert payload["data"]["cohort"]["version"] == "caller-supplied"
    assert payload["data"]["cohort"]["symbols"] == ["XLK", "XLF"]
    assert set(payload["data"]["components"]) == {
        "benchmark",
        "breadth",
        "leadership",
        "failed_breakouts",
        "distribution",
    }
    assert payload["metadata"]["requested"] == ["XLK", "XLF"]
