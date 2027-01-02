from unittest.mock import patch

from onefinance.providers._consensus import breadth
from onefinance.providers.alpha_vantage import AlphaVantageProvider
from onefinance.providers.finnhub import FinnhubProvider
from onefinance.providers.fmp import FMPProvider


def test_source_range() -> None:
    m = breadth(0, -1, 2, 0)
    assert m.mean == 0 and m.contributors == 0 and m.dispersion == 3 and m.median is None
    bad = breadth(0, 2, -1, 1.9)
    assert bad.issue == "inverted_range" and bad.dispersion is None and bad.contributors is None
    assert breadth(5, 1, 3, 1).issue == "center_outside_range"
    # A reported standard deviation is kept apart from the range.
    sd = breadth(2, 1, 3, 9, reported_stddev=0.4)
    assert sd.reported_stddev == 0.4 and sd.dispersion == 2
    assert breadth(2, 1, 3, 9).reported_stddev is None
    assert breadth(2, 1, 3, 9, reported_stddev=-0.4).reported_stddev is None


def test_av_breadth() -> None:
    p = AlphaVantageProvider(api_key="test")
    item = dict(
        date="2027-06-30",
        horizon="fiscal year",
        eps_estimate_average="0",
        eps_estimate_analyst_count="12",
        eps_estimate_high="0.5",
        eps_estimate_low="-0.4",
        revenue_estimate_average="None",
    )
    with patch.object(
        p, "_get", return_value={"estimates": [item, dict(item, horizon="fiscal quarter"), {}]}
    ):
        annual, quarter = p.get_forward_estimates("abc")
    assert annual.frequency == "annual" and quarter.frequency == "quarterly"
    assert annual.consensus["eps"].contributors == 12 and annual.consensus["eps"].dispersion == 0.9
    assert annual.eps_estimate == 0 and "revenue" not in quarter.consensus


def test_fmp_and_finnhub() -> None:
    fmp = FMPProvider(api_key="test")
    with patch.object(
        fmp,
        "_get",
        return_value=[
            dict(
                epsAvg=1,
                epsLow=0,
                epsHigh=3,
                numAnalystsEps=9,
                estimatedRevenueAvg=12,
                ebitdaAvg=7,
                ebitdaHigh=8,
                ebitdaLow=6,
                sgaExpenseAvg=5,
                sgaExpenseHigh=6,
                sgaExpenseLow=4,
            )
        ],
    ):
        row = fmp.get_forward_estimates("abc")[0]
    assert row.consensus["eps"].contributors == 9 and row.consensus["revenue"].mean == 12
    assert row.consensus["ebitda"].dispersion == 2 and row.consensus["ebitda"].contributors is None
    # FMP dates SG&A expense estimates but reports no contributor count for them.
    assert row.consensus["sga_expense"].mean == 5
    assert row.consensus["sga_expense"].contributors is None
    fh = FinnhubProvider(api_key="test")
    with patch.object(
        fh,
        "_get",
        side_effect=[
            {"data": [dict(period="2027-03-31", revenueAvg=4, numberAnalysts=8)]},
            {"data": [dict(period="2027-03-31", epsAvg=0.1, numberAnalysts=11)]},
        ],
    ):
        row = fh.get_forward_estimates("abc")[0]
    assert row.consensus["revenue"].contributors == 8 and row.consensus["eps"].contributors == 11
