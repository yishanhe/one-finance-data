import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

import pytest
from typer.testing import CliRunner

from onefinance.cli.app import app
from onefinance.core.models import PriceBar
from onefinance.core.series import build_price_series
from onefinance.indicators.universe import ranking


def series(slope: float = 0, count: int = 280) -> list[PriceBar]:
    return [
        PriceBar(
            symbol="SPY",
            date=date(2024, 1, 5) - timedelta(days=count - 1 - i),
            open=c,
            low=c - 0.1,
            high=c + 0.1,
            close=c,
            adj_close=c,
            volume=100,
            source="test",
            split_adjusted=True,
            fetched_at=datetime(2025, 1, 1, tzinfo=UTC),
        )
        for i in range(count)
        if (c := 100 + slope * i) > 0
    ]


def test_rank_ties_short_history_and_alignment() -> None:
    ref = series()
    rising = series(1)
    result = ranking({"A": rising, "B": rising, "C": ref, "D": ref[-60:]}, ref)
    assert result["ranked"] == 3
    rows = result["results"]
    assert rows["A"]["rank"] == rows["B"]["rank"] == 1
    assert rows["C"]["percentile"] == 0
    assert rows["A"]["rank_change_21"] == 0
    assert rows["D"]["rank"] is None
    assert ranking({"A": rising}, ref[50:])["ranked"] == 0


def test_rank_cli_file(tmp_path: Path) -> None:
    from onefinance.core.client import OneFinanceClient

    path = tmp_path / "list.txt"
    path.write_text("spy, AMD\nSPY")
    client = Mock()
    client.get_rank.side_effect = OneFinanceClient.get_rank.__get__(client)
    bars = series()
    client.get_price_series.return_value = build_price_series(
        "SPY", bars, bars[0].date, bars[-1].date
    )
    with patch("onefinance.cli.app._make_client", return_value=client):
        result = CliRunner().invoke(
            app, ["rank", "--symbols-file", str(path), "--as-of", "2024-01-05"]
        )
    assert result.exit_code == 0, result.stdout
    assert json.loads(result.stdout)["metadata"]["requested"] == ["SPY", "AMD"]
    assert client.get_price_series.call_count == 2


def test_breadth_eligibility_and_changes() -> None:
    from onefinance.indicators.universe import breadth

    result = breadth({"A": series(1), "B": series(-0.2), "NEW": series(1, 21)})
    now = result["current"]
    assert now["advances"] == 2 and now["declines"] == 1
    assert now["participation"]["above_ma200"] == dict(count=1, eligible=2, pct=50)
    assert now["participation"]["above_ma20"]["eligible"] == 3
    assert result["previous"]["5"]["participation"]["above_ma20"]["eligible"] == 2
    assert now["participation"]["high_252"]["count"] == 1
    assert now["unknown_stage"] == 1
    assert result["changes_pp"]["20"]["above_ma200"] == 0
    assert breadth({"A": series(1, 3)})["current"]["advance_decline_ratio"] is None


def test_rotation_uses_prior_ranks_and_excludes_missing_history() -> None:
    import pytest

    from onefinance.indicators.universe import rotation

    ref = series()
    a = ref[:-1] + [series(1)[-1]]
    result = rotation({"A": a, "B": series(0.1), "C": ref, "D": ref[-10:]}, ref)
    assert result["counts"] == {"0": 3, "5": 3, "21": 3}
    rows = result["results"]
    assert rows["A"]["phase"] == "leading" and rows["A"]["rank_change"]["21"] == 1
    assert rows["B"]["phase"] == "weakening"
    assert rows["C"]["phase"] == "neutral"
    assert rows["D"]["phase"] == "unknown"
    assert rows["A"]["ratio"] == pytest.approx(a[-1].close / ref[-1].close)
    assert rows["A"]["ratio_roc_pct"]["63"] == pytest.approx(
        100 * (rows["A"]["ratio"] / (a[-64].close / ref[-64].close) - 1)
    )
    assert rows["A"]["ratio_z20"] is None  # past ROCs have zero variance
    assert rows["B"]["ratio_z20"] is not None
    assert rows["C"]["ratio"] == pytest.approx(1.0)
    assert rows["C"]["ratio_roc_pct"] == {"21": 0.0, "63": 0.0}
    assert rows["C"]["ratio_z20"] is None  # zero variance
    assert rows["D"]["ratio_roc_pct"]["63"] is None


def test_scan_ranks_before_filters_and_shares_history() -> None:
    from onefinance.cache.manager import _is_trading_day
    from onefinance.core.client import OneFinanceClient

    client = Mock()

    def fetch(name: str, *args: object, **kwargs: object) -> object:
        rows = [b for b in series(1 if name == "A" else 0, 500) if _is_trading_day(b.date)]
        return build_price_series(name, rows, rows[0].date, rows[-1].date)

    client.get_price_series.side_effect = fetch
    result = OneFinanceClient.get_scan(
        client, ["A", "B", "A"], as_of="2024-01-05", rs_min=70, matched_only=True
    )
    assert result["metadata"]["covered"] == 2
    assert result["metadata"]["by_symbol"]["SPY"]["fetched_at"] == "2025-01-01T00:00:00+00:00"
    assert result["data"]["ranked"] == 2
    assert list(result["data"]["results"]) == ["A"]
    assert client.get_price_series.call_count == 3
    client.get_scan.side_effect = OneFinanceClient.get_scan.__get__(client)
    with patch("onefinance.cli.app._make_client", return_value=client):
        r = CliRunner().invoke(
            app, ["scan", "A", "--as-of", "2024-01-05", "--patterns", "vcp,flat-base"]
        )
        assert r.exit_code == 0, r.stdout
        assert json.loads(r.stdout)["data"]["results"]["A"]["checks"]["pattern"] is not None
    assert client.get_price_series.call_count == 5


def test_local_lists(tmp_path: Path) -> None:
    with patch.dict("os.environ", OFCLIENT_WATCHLIST_DIR=str(tmp_path)):

        def run(*args: str) -> dict[str, Any]:
            return dict(json.loads(CliRunner().invoke(app, ["watchlist", *args]).stdout))

        assert run("create", "chips", "amd", "AMD")["data"]["count"] == 1
        assert run("add", "chips", "MU")["data"]["symbols"] == ["AMD", "MU"]
        assert run("add", "chips", "A", "bad!")["status"] == "error"
        assert run("remove", "chips", "amd")["data"]["symbols"] == ["MU"]
        assert run("list")["data"]["names"] == ["chips"]


def test_diff_replays_history_and_keeps_exits() -> None:
    from onefinance.cache.manager import _is_trading_day
    from onefinance.core.client import OneFinanceClient

    rows = [b for b in series(0, 500) if _is_trading_day(b.date)]
    rows[-6] = rows[-6].model_copy(update={"volume": 500})
    client = Mock()
    client.get_price_series.return_value = build_price_series(
        "SPY", rows, rows[0].date, rows[-1].date
    )
    data = OneFinanceClient.get_scan(
        client, ["SPY"], as_of="2024-01-05", diff=5, min_rvol=2, matched_only=True
    )["data"]
    assert data["results"] == {}
    assert data["diff"]["exited"] == ["SPY"]
    assert data["diff"]["as_of"] == rows[-6].date
    assert "explanation" not in data["diff"]["changed"]["SPY"]["before"]
    assert client.get_price_series.call_count == 1

    from onefinance.cli.explain import render_other

    explained = OneFinanceClient.get_scan(
        client,
        ["SPY"],
        as_of="2024-01-05",
        diff=5,
        min_rvol=2,
        matched_only=True,
        explain=True,
    )
    assert explained["metadata"]["explain"] is True
    changed = explained["data"]["diff"]["changed"]["SPY"]
    assert changed["before"]["explanation"]["matched"] is True
    assert changed["after"]["explanation"]["failed"] == ["Relative volume"]
    text = render_other("scan", explained["data"])
    assert (
        "Diff vs" in text and "SPY Before — Matched" in text and "SPY After — Not matched" in text
    )


def test_parallel_history_batch_deduplicates_and_preserves_context() -> None:
    from contextvars import ContextVar
    from threading import Barrier

    from onefinance.core.errors import InsufficientDataError
    from onefinance.indicators.universe import load_histories

    gate = Barrier(2)
    marker: ContextVar[str] = ContextVar("marker")
    marker.set("batch")

    def request(name: str, *args: object, **kwargs: object) -> object:
        assert marker.get() == "batch"
        if name == "BAD":
            raise InsufficientDataError("unavailable")
        gate.wait(timeout=5)
        rows = series()
        return build_price_series(name, rows, rows[0].date, rows[-1].date)

    client = Mock()
    client.get_price_series.side_effect = request
    data, errors = load_histories(
        client, ["B", "A", "BAD", "A"], "B", "2024-01-05", None, True, 460, 2, 0
    )
    assert list(data) == ["B", "A"]
    assert errors["BAD"]["code"] == "INSUFFICIENT_DATA"
    assert client.get_price_series.call_count == 3


def test_history_rate_limit() -> None:
    from onefinance.indicators.universe import load_histories

    client = Mock()
    rows = series()
    client.get_price_series.return_value = build_price_series(
        "SPY", rows, rows[0].date, rows[-1].date
    )
    with (
        patch("onefinance.indicators.universe.monotonic", return_value=10),
        patch("onefinance.indicators.universe.sleep") as wait,
    ):
        load_histories(client, ["A", "B"], None, "2024-01-05", None, True, 460, 1, 250)
    wait.assert_called_once_with(0.25)


def test_regime_separates_index_from_pool() -> None:
    from onefinance.indicators.patterns import ftd
    from onefinance.indicators.universe import regime

    ref = series()
    result = regime({"A": series(1)}, ref)
    assert result["ftd"] == ftd(ref, 1.25, 4, 10)
    assert result["breadth"]["current"]["covered"] == 1
    assert list(result["rotation"]["results"]) == ["A"]


def test_matrix_direction_and_missing_baseline() -> None:
    from onefinance.indicators.universe import matrix

    pairs = matrix({"A": series(1), "B": series(), "C": series(0, 20)})["pairs"]
    assert pairs["A"]["B"]["roc_pct"]["20"] > 0 > pairs["B"]["A"]["roc_pct"]["20"]
    assert pairs["A"]["B"]["z20"] is not None
    assert pairs["C"]["B"]["roc_pct"]["20"] is None
    assert "A" not in pairs["A"]


def test_profile_allocates_volume_and_handles_flat_prices() -> None:
    import pytest

    from onefinance.core.errors import InsufficientDataError
    from onefinance.indicators.price_views import profile

    a, b = series(0, 2)
    a = a.model_copy(update=dict(low=90, high=110))
    b = b.model_copy(update=dict(low=110, high=110, close=110, open=110))
    data = profile([a, b], 4, 70)
    assert [v["volume"] for v in data["bins"]] == [25, 25, 25, 125]
    assert (data["val"], data["vah"], data["poc"]) == (100, 110, 107.5)
    assert profile([b], 10, 70)["poc"] == 110
    with pytest.raises(InsufficientDataError):
        profile([a.model_copy(update={"volume": 0})], 4, 70)


def test_frames_drop_partial_month_and_week() -> None:
    from onefinance.cache.manager import _is_trading_day
    from onefinance.indicators.price_views import frames

    rows = [b for b in series(1, 1100) if _is_trading_day(b.date)]
    data = frames(rows[:-1])
    assert data["frames"]["monthly"]["as_of"] == date(2023, 12, 29)
    assert data["frames"]["weekly"]["as_of"] == date(2023, 12, 29)
    assert data["trend_alignment"] == "up"
    assert frames(rows[-10:])["trend_alignment"] == "unknown"


def test_replay_respects_signal_dates_and_censors_tail() -> None:
    import pytest

    from onefinance.cache.manager import _is_trading_day
    from onefinance.core.client import OneFinanceClient
    from onefinance.core.errors import InvalidArgumentError

    rows = [b for b in series(1, 500) if _is_trading_day(b.date)]
    client = Mock()
    client.get_price_series.return_value = build_price_series(
        "SPY", rows, rows[0].date, rows[-1].date
    )
    client.get_corporate_actions.return_value = []
    data = OneFinanceClient.get_scan(
        client, ["SPY"], as_of="2024-01-05", replay=12, holding_days=5
    )["data"]["replay"]
    assert data["complete"] == 2
    first, second, tail = data["cohorts"]
    assert first["as_of"] == rows[-12].date
    assert first["entry"] == rows[-11].date
    assert first["end"] == second["entry"] == rows[-6].date
    assert second["as_of"] == rows[-7].date
    assert second["end"] == rows[-1].date
    assert tail["return_pct"] is None
    assert data["compounded_return_pct"] == pytest.approx(
        100 * (rows[-1].close / rows[-11].close - 1)
    )
    assert data["cost_bps"] == 0
    assert data["net_compounded_return_pct"] == pytest.approx(data["compounded_return_pct"])
    assert client.get_price_series.call_count == 1

    gross = data["compounded_return_pct"]
    netted = OneFinanceClient.get_scan(
        client, ["SPY"], as_of="2024-01-05", replay=12, holding_days=5, cost_bps=10
    )["data"]["replay"]
    assert netted["cost_bps"] == 10
    first_net, second_net, _ = netted["cohorts"]
    assert first_net["traded_pct"] == pytest.approx(100)  # initial buy
    assert first_net["cost_pct"] == pytest.approx(0.1)
    assert second_net["traded_pct"] == pytest.approx(100)  # final liquidation
    assert netted["net_compounded_return_pct"] == pytest.approx(
        100 * ((1 + gross / 100) * 0.999 * 0.999 - 1)
    )
    assert all("explanations" not in c for c in data["cohorts"])
    from onefinance.cli.explain import render_other

    rep = OneFinanceClient.get_scan(
        client,
        ["SPY"],
        as_of="2024-01-05",
        replay=12,
        holding_days=5,
        matched_only=True,
        explain=True,
    )
    assert rep["metadata"]["explain"] is True
    assert all("SPY" in c["explanations"] for c in rep["data"]["replay"]["cohorts"])
    text = render_other("scan", rep["data"])
    assert "Replay (12 sessions, 5d hold)" in text and "SPY — Matched" in text
    with pytest.raises(InvalidArgumentError):
        OneFinanceClient.get_scan(client, ["SPY"], as_of="2024-01-05", cost_bps=10)


def test_live_ratio_screen_and_replay_guard() -> None:

    from onefinance.cache.manager import completed_sessions
    from onefinance.core.client import OneFinanceClient
    from onefinance.core.models import FinancialRatios
    from onefinance.core.series import daily_window

    end = daily_window(None, 400)[1]
    rows = [
        b.model_copy(update={"date": d, "fetched_at": datetime.now(UTC)})
        for b, d in zip(series(), completed_sessions(280), strict=True)
    ]
    client = Mock()
    client.get_price_series.return_value = build_price_series("SPY", rows, rows[0].date, end)
    row = FinancialRatios(
        symbol="SPY",
        period="TTM",
        source="test",
        pe_ratio=-2,
        net_margin=0.15,
        debt_to_equity=1,
        fetched_at=datetime.now(UTC),
    )
    client.get_ratios.return_value = [row]
    client.get_financials.return_value = []
    client.get_corporate_actions.return_value = []
    historical = OneFinanceClient.get_scan(client, ["SPY"], max_pe=30, max_pb=5, replay=10)
    client.get_ratios.assert_not_called()
    assert historical["metadata"]["fundamental_basis"] == "edgar_as_of_fy"
    assert historical["data"]["results"]["SPY"]["matched"] is None
    assert historical["data"]["results"]["SPY"]["checks"]["pb_ratio"] is None
    assert all(c["unavailable"] == ["SPY"] for c in historical["data"]["replay"]["cohorts"])
    payload = OneFinanceClient.get_scan(
        client, ["SPY"], max_pe=30, min_net_margin_pct=15, min_roe_pct=5, max_debt_equity=1
    )
    item = payload["data"]["results"]["SPY"]
    assert item["checks"] == dict(
        pe_ratio=False, return_on_equity=None, net_margin=True, debt_to_equity=True
    )
    assert item["fundamentals"]["source"] == "test"
    assert payload["metadata"]["unknown_fundamentals"] == {"SPY": ["return_on_equity"]}


def test_live_scan_combines_independent_periods_and_keeps_partial_evidence() -> None:
    from onefinance.cache.manager import completed_sessions
    from onefinance.core.client import OneFinanceClient
    from onefinance.core.errors import InsufficientDataError
    from onefinance.core.models import FinancialRatios, ShortInterest
    from onefinance.core.trends import TrendHistory, trend_period
    from tests.unit.test_trends import income

    now = datetime.now(UTC)
    rows = [
        b.model_copy(update={"symbol": "ABC", "date": d, "fetched_at": now})
        for b, d in zip(series(1), completed_sessions(280), strict=True)
    ]
    client = Mock()
    client.get_price_series.return_value = build_price_series(
        "ABC", rows, rows[0].date, rows[-1].date
    )
    client.get_ratios.return_value = [
        FinancialRatios(
            symbol="ABC",
            period="TTM",
            source="test",
            pb_ratio=2,
            dividend_yield=0.03,
            roic=0.9,
            fetched_at=now,
        )
    ]
    fy = trend_period([income(2025, 120), income(2024, 100)], {}, {})
    client.get_trends.return_value = TrendHistory(
        symbol="ABC",
        periods=[fy],
        errors={},
        sources=["edgar"],
        fetched_at=now,
    )
    client.get_short_interest.return_value = ShortInterest(
        symbol="ABC",
        source="test",
        short_float_pct=2.5,
        settlement_date=date(2025, 12, 15),
        fetched_at=now,
    )
    result = OneFinanceClient.get_scan(
        client,
        ["ABC"],
        benchmark="ABC",
        min_rvol=1,
        max_pb=2,
        min_dividend_yield_pct=3,
        min_short_float_pct=3,
        min_revenue_growth_pct=20.0,
        min_roic_pct=10,
        explain=True,
    )
    item = result["data"]["results"]["ABC"]
    assert item["checks"] == dict(
        rvol=True,
        pb_ratio=True,
        roic=None,
        revenue_yoy=True,
        dividend_yield=True,
        short_float_pct=False,
    )
    assert item["matched"] is False and result["metadata"]["unknown_fundamentals"] == {
        "ABC": ["roic"]
    }
    metrics = item["fundamentals"]["metadata"]["metrics"]
    assert metrics["short_float_pct"]["settlement_date"] == date(2025, 12, 15)
    assert metrics["revenue_yoy"]["prior_fiscal_date"] == date(2024, 12, 31)
    assert metrics["roic"]["exclusion"] == fy.exclusions["roic"]
    debt = metrics["roic"]["debt_evidence"]
    assert debt["opening"]["missing"] == ["balance_sheet"]
    assert debt["opening"]["fiscal_date"] == "2024-12-31"
    assert debt["closing"]["fiscal_date"] == "2025-12-31"
    checks = {c["name"]: c for c in item["explanation"]["checks"]}
    assert checks["FY revenue growth"]["actual"] == "20%"
    assert checks["FY revenue growth"]["threshold"] == "x >= 20%"
    assert checks["Short interest / float"]["actual"] == "2.5%"
    assert checks["FY ROIC"]["passed"] is None

    client.get_ratios.side_effect = InsufficientDataError("No ratios")
    mixed = OneFinanceClient.get_scan(
        client,
        ["ABC"],
        benchmark="ABC",
        max_pb=2,
        min_short_float_pct=2.5,
    )
    item = mixed["data"]["results"]["ABC"]
    assert item["checks"] == {"pb_ratio": None, "short_float_pct": True}
    assert item["matched"] is None
    assert mixed["metadata"]["fundamental_errors"]["ABC"]["ratios"]["code"] == "INSUFFICIENT_DATA"


@pytest.mark.parametrize(
    "options",
    [
        {"max_pb": 0},
        {"min_short_float_pct": -1},
        {"min_dividend_yield_pct": -1},
        {"min_roic_pct": float("nan")},
        {"as_of": "2025-01-02", "min_revenue_growth_pct": 0},
        {"replay": 20, "min_short_float_pct": 3},
        {"diff": 1, "min_dividend_yield_pct": 2},
    ],
)
def test_invalid_live_scan_bounds_and_historical_lookahead(options: dict[str, Any]) -> None:
    from onefinance.core.client import OneFinanceClient
    from onefinance.core.errors import InvalidArgumentError

    with pytest.raises(InvalidArgumentError):
        OneFinanceClient.get_scan(Mock(), ["ABC"], **options)


def test_earnings_exclusion_live_and_historical() -> None:
    import pytest

    from onefinance.cache.manager import completed_sessions
    from onefinance.core.client import OneFinanceClient
    from onefinance.core.errors import InvalidArgumentError
    from onefinance.core.models import EarningsCalendarEntry, EarningsRecord
    from onefinance.core.series import daily_window

    end = daily_window(None, 400)[1]
    rows = [
        b.model_copy(update={"date": d, "fetched_at": datetime.now(UTC)})
        for b, d in zip(series(count=400), completed_sessions(400), strict=True)
    ]
    client = Mock()
    client.get_price_series.return_value = build_price_series("SPY", rows, rows[0].date, end)
    client.get_corporate_actions.return_value = []
    client.get_next_earnings.return_value = EarningsCalendarEntry(
        symbol="SPY",
        report_date=end + timedelta(days=3),
        source="test",
        fetched_at=datetime.now(UTC),
    )
    live = OneFinanceClient.get_scan(client, ["SPY"], exclude_earnings_days=5)
    assert live["data"]["results"]["SPY"]["checks"]["earnings"] is False
    client.get_next_earnings.assert_called()
    client.get_earnings.assert_not_called()

    as_of = rows[-1].date
    client.get_earnings.return_value = [
        EarningsRecord(
            symbol="SPY",
            period="2023-Q4",
            fiscal_date=as_of - timedelta(days=40),
            report_date=as_of - timedelta(days=10),
            source="test",
            fetched_at=datetime.now(UTC),
        ),
        EarningsRecord(
            symbol="SPY",
            period="2024-Q1",
            report_date=as_of + timedelta(days=12),
            source="test",
            fetched_at=datetime.now(UTC),
        ),
    ]
    historical = OneFinanceClient.get_scan(
        client, ["SPY"], as_of=str(as_of), exclude_earnings_days=5
    )
    item = historical["data"]["results"]["SPY"]
    assert item["checks"]["earnings"] is True
    assert item["earnings"]["report_date"] == str(as_of + timedelta(days=12))
    client.get_earnings.assert_called()

    replay = OneFinanceClient.get_scan(
        client,
        ["SPY"],
        as_of=str(as_of),
        replay=12,
        holding_days=5,
        exclude_earnings_days=5,
    )
    assert replay["data"]["replay"]["cohorts"]
    assert client.get_earnings.call_count >= 1

    diffed = OneFinanceClient.get_scan(
        client, ["SPY"], as_of=str(as_of), diff=5, exclude_earnings_days=20
    )
    assert diffed["data"]["diff"]["as_of"] == rows[-6].date
    assert diffed["data"]["results"]["SPY"]["checks"]["earnings"] is False

    client.get_earnings.return_value = [
        EarningsRecord(
            symbol="SPY",
            period="2024-Q1",
            fiscal_date=as_of - timedelta(days=20),
            source="test",
            fetched_at=datetime.now(UTC),
        )
    ]
    unknown = OneFinanceClient.get_scan(client, ["SPY"], as_of=str(as_of), exclude_earnings_days=5)
    assert unknown["data"]["results"]["SPY"]["checks"]["earnings"] is None

    with pytest.raises(InvalidArgumentError):
        OneFinanceClient.get_scan(client, ["SPY"], exclude_earnings_days=-1)

    # A date moved one second after the earlier close must not change that day's check.
    from zoneinfo import ZoneInfo

    cutoff = datetime.combine(
        rows[-6].date, datetime.min.time(), ZoneInfo("America/New_York")
    ).replace(hour=16)
    first = dict(
        symbol="SPY",
        known_at=cutoff.isoformat(),
        report_date=str(rows[-6].date + timedelta(days=3)),
        confirmation="estimated",
        source="archive",
    )
    changed = dict(
        first,
        known_at=(cutoff + timedelta(seconds=1)).isoformat(),
        report_date=str(end + timedelta(days=20)),
        confirmation="confirmed",
    )
    versions = [changed, first]
    dated = OneFinanceClient.get_scan(
        client, ["SPY"], as_of=str(end), diff=5, exclude_earnings_days=5, earnings_versions=versions
    )
    assert dated["data"]["diff"]["previous_earnings"]["SPY"]["report_date"] == first["report_date"]
    assert dated["data"]["results"]["SPY"]["checks"]["earnings"] is True
    assert dated["data"]["diff"]["entered"] == ["SPY"]
    assert dated["metadata"]["earnings_sources"] == ["archive"]

    strict = OneFinanceClient.get_scan(
        client,
        ["SPY"],
        as_of=str(end),
        replay=12,
        holding_days=5,
        exclude_earnings_days=5,
        earnings_versions=versions,
    )
    earliest = strict["data"]["replay"]["cohorts"][0]
    assert earliest["earnings"]["SPY"]["reason"] == "not_observed"
    assert earliest["return_pct"] is None and strict["metadata"]["partial"]
    assert strict["data"]["replay"]["compounded_return_pct"] is None
    assert strict["data"]["replay"]["cohorts"][-1]["selected"] == ["SPY"]
    gaps: list[tuple[list[dict[str, Any]], str]] = [
        ([first], "expired"),
        ([], "not_observed"),
        ([first, dict(changed, report_date=None, confirmation="conflict")], "conflict"),
    ]
    for archive, reason in gaps:
        result = OneFinanceClient.get_scan(
            client, ["SPY"], exclude_earnings_days=5, earnings_versions=archive
        )
        row = result["data"]["results"]["SPY"]
        assert row["checks"]["earnings"] is None and row["earnings"]["reason"] == reason
    for invalid in [
        [first, first],
        [dict(first, known_at="2025-01-01")],
        [dict(first, fetched_at=changed["known_at"])],
    ]:
        with pytest.raises(InvalidArgumentError):
            OneFinanceClient.get_scan(
                client, ["SPY"], exclude_earnings_days=5, earnings_versions=invalid
            )
    with pytest.raises(InvalidArgumentError):
        OneFinanceClient.get_scan(client, ["SPY"], earnings_versions=versions)


def test_replay_dividends_and_weight_drift_costs() -> None:
    import pytest

    from onefinance.cache.manager import _is_trading_day
    from onefinance.core.client import OneFinanceClient
    from onefinance.core.models import CorporateAction

    spy = [b for b in series(0, 500) if _is_trading_day(b.date)]
    fast = [
        b.model_copy(update={"symbol": "FAST"}) for b in series(1, 500) if _is_trading_day(b.date)
    ]
    slow = [
        b.model_copy(update={"symbol": "SLOW"}) for b in series(0.1, 500) if _is_trading_day(b.date)
    ]
    client = Mock()

    def fetch(name: str, *args: object, **kwargs: object) -> object:
        rows = {"SPY": spy, "FAST": fast, "SLOW": slow}[name]
        return build_price_series(name, rows, rows[0].date, rows[-1].date)

    client.get_price_series.side_effect = fetch
    entry = spy[-11].date
    client.get_corporate_actions.side_effect = lambda symbol, **kwargs: (
        [
            CorporateAction(
                symbol=symbol,
                date=entry + timedelta(days=1),
                action_type="dividend",
                amount=1.0,
                source="test",
                fetched_at=datetime(2025, 1, 1, tzinfo=UTC),
            )
        ]
        if symbol == "SPY"
        else []
    )
    paid = OneFinanceClient.get_scan(
        client, ["SPY"], as_of="2024-01-05", replay=12, holding_days=5
    )["data"]["replay"]
    price_only = 100 * (spy[-6].close / spy[-11].close - 1)
    assert paid["cohorts"][0]["return_pct"] == pytest.approx(
        100 * ((spy[-6].close + 1.0) / spy[-11].close - 1)
    )
    assert paid["cohorts"][0]["return_pct"] > price_only

    drifted = OneFinanceClient.get_scan(
        client, ["FAST", "SLOW"], as_of="2024-01-05", replay=12, holding_days=5, cost_bps=10
    )["data"]["replay"]
    first, second, _ = drifted["cohorts"]
    assert first["selected"] == ["FAST", "SLOW"]
    assert first["traded_pct"] == pytest.approx(100)
    assert second["selected"] == ["FAST", "SLOW"]
    assert second["traded_pct"] > 100  # drift rebalance plus final liquidation


def test_replay_membership_uses_disclosure_dates_before_ranking() -> None:
    from onefinance.cache.manager import _is_trading_day
    from onefinance.core.client import OneFinanceClient
    from onefinance.core.membership import Membership

    rows = [b for b in series(1, 500) if _is_trading_day(b.date)]
    first, second, tail, end = (rows[i].date for i in (-12, -7, -2, -1))

    def prices(symbol: str, start: date, end: date, **kwargs: Any) -> Any:
        bars = [b.model_copy(update={"symbol": symbol}) for b in rows if b.date <= end]
        return build_price_series(symbol, bars, start, end)

    client = Mock()
    client.get_price_series.side_effect = prices
    client.get_corporate_actions.return_value = []
    entry = dict(effective_from=first, known_from=first)
    roster = dict(
        source="test index",
        coverage_start=first,
        coverage_end=end,
        coverage="complete",
        intervals=[
            dict(
                issuer_id="1",
                symbol="old",
                **entry,
                effective_to=second,
                known_to=first,
                exit_reason="ticker_change",
            ),
            dict(issuer_id="1", symbol="NEW", effective_from=second, known_from=second),
            dict(
                issuer_id="2",
                symbol="EXIT",
                **entry,
                effective_to=second,
                known_to=tail,
                exit_reason="removed",
            ),
            dict(
                issuer_id="3",
                symbol="LATE",
                effective_from=first,
                known_from=second,
                effective_to=end,
                known_to=end + timedelta(days=1),
                exit_reason="removed",
            ),
            dict(
                issuer_id="4",
                symbol="GONE",
                **entry,
                effective_to=second,
                known_to=second,
                exit_reason="delisted",
            ),
        ],
    )
    # The same effective date can have two different answers as reports arrive.
    history = Membership.parse(roster)
    assert "EXIT" in history.members_on(second, second)
    assert "EXIT" not in history.members_on(second, tail)
    result = OneFinanceClient.get_scan(
        client, membership=roster, as_of=str(end), replay=12, holding_days=5, cost_bps=10
    )
    data = result["data"]
    assert set(data["results"]) == {"NEW", "LATE"}
    assert data["membership"]["source"] == "test index"
    assert "exit_reason" not in data["membership"]["intervals"][3]
    replay = data["replay"]
    a, b, c = replay["cohorts"]
    assert a["membership"]["members"] == {"OLD": "1", "EXIT": "2", "GONE": "4"}
    assert a["ranked"] == 3 and set(a["selected"]) == {"OLD", "EXIT", "GONE"}
    assert set(a["unavailable"]) == {"OLD", "GONE"}
    assert set(a["returns_pct"]) == {"EXIT"}
    assert a["return_pct"] is None and a["net_return_pct"] is None
    assert set(b["selected"]) == {"NEW", "EXIT", "LATE"}
    assert b["return_pct"] is not None and b["traded_pct"] is None
    assert b["net_return_pct"] is None
    assert c["membership"]["members"] == {"NEW": "1", "LATE": "3"}
    assert replay["complete"] == 1 and replay["benchmark_return_pct"] is not None
    assert replay["compounded_return_pct"] is replay["net_compounded_return_pct"] is None
    assert result["metadata"]["partial"]


def test_replay_missing_history_is_not_an_empty_portfolio() -> None:
    from onefinance.cache.manager import _is_trading_day
    from onefinance.core.client import OneFinanceClient
    from onefinance.core.errors import InvalidArgumentError

    rows = [b for b in series(1, 500) if _is_trading_day(b.date)]
    start, end = rows[-12].date, rows[-1].date
    client = Mock()
    client.get_corporate_actions.return_value = []
    client.get_price_series.side_effect = lambda symbol, *args, **kwargs: build_price_series(
        symbol, rows if symbol == "SPY" else rows[:-9], rows[0].date, end
    )
    member = dict(issuer_id="1", symbol="A", effective_from=start, known_from=start)
    roster = dict(source="sample", coverage_start=start, coverage_end=end, intervals=[member])
    result = OneFinanceClient.get_scan(client, membership=roster, as_of=str(end), replay=12)
    data = result["data"]
    a, b, _ = data["replay"]["cohorts"]
    assert a["selected"] == ["A"] and a["missing_prices"] == ["A"]
    assert b["selected"] == [] and b["unavailable"] == ["A"]
    assert data["results"] == {} and data["membership"]["unavailable"] == ["A"]
    assert data["replay"]["compounded_return_pct"] is None
    for bad in (
        dict(coverage_start=end),
        dict(intervals=[member, member]),
        dict(intervals=[dict(member, effective_to=end)]),
        dict(intervals=[member, dict(member, issuer_id="other")]),
    ):
        with pytest.raises(InvalidArgumentError):
            OneFinanceClient.get_scan(
                client, membership={**roster, **bad}, as_of=str(end), replay=12
            )
    with pytest.raises(InvalidArgumentError):
        OneFinanceClient.get_scan(client, ["A"], membership=roster, replay=12)
