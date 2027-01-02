"""Generate the machine-readable CLI manifest from the Typer registry."""

from __future__ import annotations

import datetime as dt
import enum
import types
import typing
from collections.abc import Iterator
from typing import Any

import typer
from typer._click.core import Command, Parameter
from typer.core import TyperGroup

from onefinance.cli._options import FORMATS

_FRESHNESS: dict[str, str] = {
    "chart": "B",
    "options-walls": "B",
    "structure": "A",
    "watchlist": "A",
    "scan": "A",
    "rank": "A",
    "breadth": "A",
    "regime": "A",
    "market-top": "A",
    "matrix": "A",
    "profile": "A",
    "frames": "A",
    "rotation": "A",
    "stage": "A",
    "ftd": "A",
    "patterns": "A",
    "vcp": "A",
    "price": "A",
    "financials": "A",
    "info": "A",
    "infos": "A",
    "insiders": "A",
    "indicators": "A",
    "news": "A",
    "actions": "A",
    "holders": "A",
    "analyst": "A",
    "dcf": "A",
    "peers": "A",
    "search": "A",
    "fund-holdings": "A",
    "fund-sectors": "A",
    "fund-lookthrough": "A",
    "ratings": "A",
    "filings": "A",
    "filing-section": "A",
    "ipos": "A",
    "splits": "A",
    "industry": "A",
    "market-status": "B",
    "brief": "B",
    "calendar": "A",
    "macro": "A",
    "macro-search": "A",
    "macro-series": "A",
    "treasury": "A",
    "bond-relative-value": "A",
    "fixed-income-portfolio": "A",
    "swap-curve": "A",
    "bond-futures-basis": "A",
    "fx-carry": "A",
    "event-expectations": "A",
    "funding-history": "A",
    "earnings-date": "A",
    "estimates": "A",
    "consensus-sources": "A",
    "quote": "B",
    "quotes": "B",
    "options": "B",
    "options-analytics": "B",
    "vol-surface": "B",
    "gex": "B",
    "identity": "A",
    "adjustments": "A",
    "trends": "A",
    "wacc": "A",
    "dcf-model": "A",
    "risk": "A",
    "portfolio": "A",
    "futures": "A",
    "allocation": "A",
    "scenarios": "A",
    "bands": "A",
    "ntm": "A",
    "revisions": "A",
    "earnings-preview": "A",
    "earnings-review": "A",
    "reactions": "A",
    "model-diff": "A",
    "guidance": "A",
    "exhibits": "A",
    "reconciliations": "A",
    "release-guidance": "A",
    "filing-diff": "A",
    "filing-tables": "A",
    "drivers": "A",
    "shares": "A",
    "statement-check": "A",
    "comps": "B",
    "research": "B",
    "ev": "B",
    "sector-valuation": "B",
    "sotp": "B",
    "transcript": "A",
    "analyst-sentiment": "A",
    "peer-read-through": "A",
    "unit-economics": "A",
    "proxy-governance": "A",
    "ownership-changes": "A",
    "short-positioning": "A",
    "accounting-events": "A",
    "theme-exposure": "A",
    "special-situations": "A",
    "credit-cost": "A",
    "deal-events": "A",
    "precedent-transactions": "A",
    "buyer-candidates": "A",
    "merger-analysis": "A",
    "lbo-scenarios": "A",
    "private-benchmark": "A",
    "article-detail": "A",
    "snapshot": "B",
    "maxpain": "B",
    "performance": "A",
    "volatility": "B",
    "ivrank": "B",
    "short-interest": "B",
    "sentiment": "B",
    "screen": "B",
    "sector": "B",
    "ratios": "C",
    "earnings": "C",
}

_EXAMPLES: dict[str, list[str]] = {
    "price": [
        "ofclient price AAPL --range 1y",
        "ofclient price AAPL,MSFT --range 1m --strict --adjusted-ohlc",
        "ofclient price NVDA --range 1m --provider twelve_data --strict",
        "ofclient price META --start 2022-06-08 --end 2022-06-10 --membership history.json",
        "ofclient price AAPL --interval 15m --range 5d --limit 26",
        "ofclient price NVDA --interval 1h --range 1m --provider twelve_data",
        "ofclient price NVDA,AMD --max-workers 2",
    ],
    "indicators": [
        "ofclient indicators AAPL --range 1y",
        "ofclient indicators NVDA,AMD --no-quote",
        "ofclient indicators AAPL --series ema10,ema50,macd --window 20 --cross ema10:ema50",
        "ofclient indicators AAPL --series atr5,rsi14,kdj9,cci14,zscore75,mfi14,vwma20,pvo",
        "ofclient indicators 7203.T,0700.HK --series rsi14 --cross rsi14:50",
    ],
    "chart": [
        "ofclient chart NVDA -o ./charts",
        "ofclient chart SOXX --intraday",
        "ofclient chart NVDA --stages --inspect",
        "ofclient chart SOXL --compact --no-walls --inspect",
        "ofclient chart NVDA --as-of 2026-12-18",
    ],
    "options-walls": ["ofclient options-walls NVDA --expirations 6"],
    "watchlist": [
        "ofclient watchlist create chips NVDA AMD",
        "ofclient watchlist import chips --etf SOXX",
    ],
    "scan": [
        "ofclient scan NVDA AMD --include vcp",
        "ofclient scan AAPL MSFT --stage 2 --min-net-margin-pct 15 --max-debt-equity 2",
        "ofclient scan AAPL --max-pb 40 --min-roic-pct 10 --min-revenue-growth-pct 5 --explain",
        "ofclient scan AAPL MSFT --min-dividend-yield-pct 1 --min-short-float-pct 2",
        "ofclient scan NVDA AMD MU --rs-min 60 --replay 60 --holding-days 10",
        "ofclient scan NVDA AMD MU --rs-min 60 --replay 120 --cost-bps 10 --oos-start 2026-10-01",
        "ofclient scan AAPL --exclude-earnings-days 5 --earnings-versions saved.json",
        "ofclient scan --membership history.json --replay 60 --holding-days 10",
        "ofclient scan NVDA AMD --stage 2 --diff 5",
        "ofclient scan NVDA AMD --stage 2 --patterns vcp,flat-base --matched-only",
        "ofclient scan NVDA AMD --stage 2 --rs-min 80 --explain --format table",
    ],
    "rank": ["ofclient rank NVDA AMD MU --benchmark SPY"],
    "breadth": ["ofclient breadth NVDA AMD MU"],
    "regime": ["ofclient regime XLK XLF XLE --benchmark SPY"],
    "market-top": [
        "ofclient market-top --benchmark SPY",
        "ofclient market-top XLK XLF XLE --benchmark QQQ --as-of 2026-12-29",
    ],
    "matrix": ["ofclient matrix QQQ SMH XLF --benchmark SPY", "ofclient matrix AAPL MSFT --strict"],
    "profile": ["ofclient profile AAPL --window 60 --bins 24 --value-area 70"],
    "frames": ["ofclient frames AAPL --as-of 2026-06-30"],
    "rotation": ["ofclient rotation XLK XLF XLE --benchmark SPY"],
    "stage": [
        "ofclient stage NVDA --history",
        "ofclient stage NVDA --to-stage 2 --stats --benchmark QQQ",
        "ofclient stage AAPL NVDA --from-stage 1 --to-stage 2 --within 12 --vcp",
        "ofclient stage AAPL AMD --stage 2 --vcp-state contracting",
        "ofclient stage AAPL NVDA --transition pending",
        "ofclient stage NVDA AMD --maturity early",
        "ofclient stage NVDA AMD --stage 2",
        "ofclient stage AAPL --as-of 2026-04-02",
    ],
    "structure": ["ofclient structure AAPL --benchmark SPY --as-of 2026-09-11"],
    "ftd": ["ofclient ftd", "ofclient ftd SPY --first-day 4 --last-day 10"],
    "patterns": [
        "ofclient patterns list --category base",
        "ofclient patterns NVDA --include vcp --fields symbol,patterns.vcp.state",
        "ofclient patterns describe vcp",
        "ofclient patterns NVDA --include vcp --explain --format table",
        "ofclient patterns NVDA --patterns vcp",
        "ofclient patterns AAPL --include earnings-gap --earnings-session 2026-11-02 "
        "--as-of 2026-11-10",
        "ofclient patterns NVDA --include breakout --within 60 --target-pct 8",
        "ofclient patterns NVDA --include vcp,tight-closes --require-all",
        "ofclient patterns NVDA AMD --stage 2 --include vcp --matched-only",
        "ofclient patterns AAPL --include breakout --stats --within 252 --benchmark QQQ",
        "ofclient patterns NVDA",
        "ofclient patterns NVDA --include vcp --within 756 --by-stage",
        "ofclient patterns AAPL NVDA --timeframe both --matched-only",
        "ofclient patterns AMD --include breakout --within 252 --lifecycle --stats",
        "ofclient patterns NVDA --timeframe weekly --category base --within 4",
        "ofclient patterns NVDA --include spring,upthrust --within 5 --matched-only",
        "ofclient patterns NVDA --category compression --matched-only",
        "ofclient patterns NVDA --category momentum --matched-only",
        "ofclient patterns NVDA --category levels --level 150",
        "ofclient patterns NVDA --category candlestick --matched-only",
        "ofclient patterns NVDA --category growth --matched-only",
        "ofclient patterns NVDA --category channel --pivot-width 3",
        "ofclient patterns NVDA --category volume",
        "ofclient patterns NVDA --category relative",
        "ofclient patterns NVDA --include anchored-vwap --anchor low",
        "ofclient patterns NVDA --include vcp,flat-base",
        "ofclient patterns NVDA --include triangle,rsi-divergence --as-of 2026-09-11",
    ],
    "vcp": [
        "ofclient vcp NVDA --pivot-basis range --min-contractions 3",
        "ofclient vcp NVDA --explain --format table",
    ],
    "quote": ["ofclient quote AAPL"],
    "quotes": ["ofclient quotes AAPL MSFT"],
    "financials": [
        "ofclient financials AAPL --statement income --period annual",
        "ofclient financials AAPL --citations --limit 1",
        "ofclient financials ANT --prospectus --period quarterly --limit 1",
        "ofclient financials ANT --prospectus --statement cashflow --period discrete --vintages",
        "ofclient financials NVDA --statement cashflow --provider edgar --citations --limit 1",
        "ofclient financials AAPL --provider fmp --statement cashflow --citations --limit 1",
        "ofclient financials AAPL --provider edgar --period quarterly --limit 4",
        "ofclient financials ASML --provider edgar --citations --limit 1",
        "ofclient financials AAPL --as-of 2024-11-01 --vintages --limit 2",
        "ofclient financials AAPL --statement cashflow --period discrete --citations --limit 4",
        "ofclient financials AAPL --period ltm --statement cashflow --as-of 2026-08-02 --citations",
    ],
    "info": ["ofclient info AAPL"],
    "infos": ["ofclient infos AAPL MSFT"],
    "insiders": [
        "ofclient insiders AAPL --since 2024-01-01",
        "ofclient insiders AAPL --activity --codes P,S --filings 10",
        "ofclient insiders AAPL --activity --as-of 2022-08-22 --filings 2 --max-archives 8",
    ],
    "ratios": [
        "ofclient ratios AAPL --period annual",
        "ofclient ratios AAPL --fresh",
        "ofclient ratios AAPL --provider finnhub",
    ],
    "earnings": ["ofclient earnings AAPL"],
    "options": [
        "ofclient options AAPL",
        "ofclient options AAPL --leg 2027-01-15:call:335:1 --leg 2027-01-15:call:340:-1",
        "ofclient options AAPL --expiration 2027-01-15",
        "ofclient options AAPL -e 2027-01-15 --greeks --risk-free-rate 0.04 --dividend-yield 0.005",
    ],
    "actions": [
        "ofclient actions AAPL",
        "ofclient actions AAPL --start 2020-07-01 --end 2020-09-30",
    ],
    "analyst": ["ofclient analyst AAPL"],
    "dcf": ["ofclient dcf AAPL"],
    "earnings-date": ["ofclient earnings-date AAPL"],
    "estimates": ["ofclient estimates AAPL"],
    "filing-section": [
        "ofclient filing-section AAPL --section financial_statements --max-chars 2000"
    ],
    "filings": [
        "ofclient filings AAPL --form 10-K,10-Q",
        "ofclient filings JPM --form 10-K --since 2025-01-01 --until 2025-03-31",
        "ofclient filings NVDA --form 10-K --limit 15 --archives",
    ],
    "fund-holdings": ["ofclient fund-holdings SPY"],
    "fund-sectors": ["ofclient fund-sectors SPY"],
    "fund-lookthrough": [
        "ofclient fund-lookthrough --input funds.json",
        "ofclient fund-lookthrough --input funds.json --fields overlaps,concentration",
    ],
    "gex": ["ofclient gex AAPL"],
    "holders": ["ofclient holders AAPL"],
    "industry": ["ofclient industry semiconductors"],
    "performance": [
        "ofclient performance AAPL MSFT --benchmark SPY --risk-free-rate 0.04",
        "ofclient performance QQQ --sessions 90 --rolling --fields rows.QQQ.rolling",
    ],
    "volatility": [
        "ofclient volatility AAPL",
        "ofclient volatility SPY --implied --fields implied.windows",
        "ofclient volatility SPY --adjusted --as-of 2026-12-30",
    ],
    "ivrank": ["ofclient ivrank AAPL"],
    "maxpain": ["ofclient maxpain AAPL --expiration 2027-01-15"],
    "news": [
        "ofclient news AAPL",
        "ofclient news --keyword earnings",
        'ofclient news AAPL --article-id "$ARTICLE_ID"',
        "ofclient news AAPL --history --since 2026-12-23 --until 2026-12-30",
    ],
    "options-analytics": ["ofclient options-analytics AAPL"],
    "vol-surface": [
        "ofclient vol-surface SPY",
        "ofclient vol-surface NVDA --max-expirations 6 --fields term_structure,expiries",
    ],
    "peers": ["ofclient peers AAPL"],
    "ratings": ["ofclient ratings AAPL"],
    "screen": ["ofclient screen sector=Technology"],
    "search": ["ofclient search apple"],
    "fixed-income-portfolio": [
        "ofclient fixed-income-portfolio --inputs portfolio.json",
        "ofclient fixed-income-portfolio --inputs portfolio.json "
        "--fields coverage_by_weight_pct,stress",
    ],
    "bond-relative-value": [
        "ofclient bond-relative-value --tenor-years 10",
        "ofclient bond-relative-value --inputs bond.json --fields clean_price,benchmark",
    ],
    "swap-curve": [
        "ofclient swap-curve --inputs swap.json",
        "ofclient swap-curve --fred-dswp --fields curve,pillars",
    ],
    "bond-futures-basis": [
        "ofclient bond-futures-basis --inputs basket.json",
        "ofclient bond-futures-basis --inputs basket.json --symbol ZN=F "
        "--fields basket,cheapest_to_deliver",
    ],
    "fx-carry": [
        "ofclient fx-carry USDJPY",
        "ofclient fx-carry EUR/USD --tenor-days 30",
        "ofclient fx-carry USDJPY --inputs fx.json",
    ],
    "event-expectations": [
        "ofclient event-expectations --inputs contracts.json --symbols AAPL --country US",
        "ofclient event-expectations --inputs contracts.json --as-of 2027-01-05T00:00:00Z",
    ],
    "funding-history": [
        "ofclient funding-history --inputs rounds.json",
        "ofclient funding-history --inputs rounds.json --as-of 2026-12-31",
    ],
    "treasury": [
        "ofclient treasury",
        "ofclient treasury --curve",
        "ofclient treasury --curve --real --fields inflation.rows.0",
        "ofclient treasury --curve --fields as_of,spreads_bp,changes.7d",
    ],
    "brief": [
        "ofclient brief AAPL MSFT --sector XLK",
        "ofclient brief --views indices,rates,credit",
        "ofclient brief --watchlist growth --views quotes,news,filings",
    ],
    "macro": [
        "ofclient macro",
        "ofclient macro --country US",
        "ofclient macro --start 2026-12-01 --end 2026-12-31 --country US",
    ],
    "macro-search": ["ofclient macro-search cpi", "ofclient macro-search payrolls"],
    "macro-series": [
        "ofclient macro-series CPIAUCSL --transform yoy_pct --limit 12",
        "ofclient macro-series PAYEMS --transform mom_change",
        "ofclient macro-series GDPC1 --vintage-date 2025-02-01",
    ],
    "calendar": [
        "ofclient calendar --symbol AAPL",
        "ofclient calendar --catalysts AAPL MSFT --country US",
        "ofclient calendar --catalysts --watchlist growth --previous earlier.json",
    ],
    "sector": [
        "ofclient sector technology",
        "ofclient sector tech --membership peers.json --years 2022,2023 --known-at 2024-04-30",
    ],
    "short-interest": ["ofclient short-interest AAPL"],
    "identity": [
        "ofclient identity GOOG GOOGL",
        "ofclient identity BABA TSM",
        "ofclient identity ANT",
    ],
    "adjustments": [
        "ofclient adjustments MSFT --limit 1",
        "ofclient adjustments CRM --release latest --with-guidance",
    ],
    "trends": [
        "ofclient trends MSFT --limit 1",
        "ofclient trends AAPL --limit 1 --fields periods.0.roic_debt",
        "ofclient trends MSFT --debt-notes --limit 2 --fields periods.*.roic_debt",
        "ofclient trends AAPL --quality --limit 4 --fields quality.quarters",
        "ofclient trends MSFT --quality --limit 4 --fields quality.periods.0.net_to_cash",
        "ofclient trends AAPL --allocation --fields allocation.0.metrics",
        "ofclient trends AAPL --allocation --limit 1 --fields allocation.-1.share_basis",
    ],
    "wacc": ["ofclient wacc MSFT --equity-premium 0.05"],
    "dcf-model": [
        "ofclient dcf-model MSFT --base-fcf 100 --growth 0.08 --growth 0.06 "
        "--wacc 0.1 --terminal-growth 0.02 --net-debt 50 --shares 10 --price 120"
    ],
    "consensus-sources": [
        "ofclient consensus-sources MSFT --provider fmp",
        "ofclient consensus-sources MSFT --inputs estimates.json --fields coverage",
    ],
    "social": [
        "ofclient social ABC --input posts.json",
        "ofclient social ABC --input posts.json --fields summary,unobserved_dates",
    ],
    "risk": [
        "ofclient risk --input risk.json",
        "ofclient risk --input trade.json --fields trade.fills",
        "ofclient risk --input risk.json --fields scenarios.0.contributions",
    ],
    "portfolio": [
        "ofclient portfolio --input portfolio.json",
        "ofclient portfolio --input portfolio.json --fields holdings,risk,concentration",
        "ofclient portfolio --input portfolio.json --fields money_weighted,attribution",
    ],
    "futures": [
        "ofclient futures --input futures.json",
        "ofclient futures --input futures.json --fields contracts,compatibility",
    ],
    "allocation": [
        "ofclient allocation --input allocation.json",
        "ofclient allocation --input allocation.json --fields scenarios,frontier",
    ],
    "scenarios": ["ofclient scenarios ABC --cases cases.json"],
    "bands": [
        "ofclient bands MSFT --months 12",
        "ofclient bands ADBE --metric ev_to_ebitda --months 24",
    ],
    "ntm": ["ofclient ntm MSFT"],
    "revisions": ["ofclient revisions MSFT --provider alpha_vantage"],
    "earnings-preview": [
        "ofclient earnings-preview MSFT --peer AAPL",
        "ofclient earnings-preview AAPL --fields event_risk,skipped_expiries",
    ],
    "earnings-review": ["ofclient earnings-review ABC --input release.json"],
    "reactions": ["ofclient reactions MSFT --benchmark SPY"],
    "model-diff": ["ofclient model-diff ABC --baseline before.json --current after.json"],
    "guidance": [
        "ofclient guidance ABC --input guidance.json",
        "ofclient guidance PLTR --release latest",
    ],
    "exhibits": ["ofclient exhibits NVDA --item 2.02 --exhibit EX-99.1"],
    "reconciliations": [
        "ofclient reconciliations CRM --period quarterly",
        "ofclient reconciliations KO --accession 0001628280-26-067403",
    ],
    "release-guidance": [
        "ofclient release-guidance PLTR",
        "ofclient release-guidance CRM --interval "
        "'Q4 FY27=2026-11-01/2027-01-31,FY27=2026-02-01/2027-01-31'",
    ],
    "filing-diff": ["ofclient filing-diff AAPL --section mda"],
    "filing-tables": [
        "ofclient filing-tables AAPL --form 10-K,10-Q --filings 2 --query sales --limit 5",
        "ofclient filing-tables AAPL --scope segments --filings 2",
        "ofclient filing-tables NVDA --scope segments --query operating_income",
        "ofclient filing-tables CRWD --scope metrics --query arr",
        "ofclient filing-tables SNOW --scope metrics --query rpo",
        "ofclient filing-tables MSFT --scope metrics --query rpo "
        "--fields metrics.0.narrative_values",
        "ofclient filing-tables AAPL --scope debt --shock-bps 150",
        "ofclient filing-tables PEP --scope debt --fields debt.0.foreign_face_amounts",
        "ofclient filing-tables DIS --scope debt --fields debt.0.swap_exposures",
        "ofclient filing-tables CMG --scope debt --fields debt.0.covenant_tests",
    ],
    "drivers": ["ofclient drivers MSFT --limit 1"],
    "shares": [
        "ofclient shares MSFT --limit 1",
        "ofclient shares NVDA --fields periods.0.dilution_pct",
    ],
    "statement-check": [
        "ofclient statement-check AAPL --secondary fmp --limit 1",
        "ofclient statement-check AAPL --secondary yfinance --limit 1",
    ],
    "comps-replay": ["ofclient comps-replay comparison.json"],
    "mcp": ["ofclient mcp", "ofclient mcp --profile research"],
    "comps": [
        "ofclient comps AAPL --peers MSFT --include-research",
        "ofclient comps AAPL --peers MSFT --manifest",
        "ofclient comps AAPL --peers MSFT,GOOGL",
        "ofclient comps AAPL --peers MSFT,GOOGL --fields statistics.pe_ratio",
    ],
    "research": ["ofclient research AAPL MSFT --benchmark QQQ"],
    "ev": ["ofclient ev AAPL"],
    "sector-valuation": [
        "ofclient sector-valuation JPM",
        "ofclient sector-valuation PLD --inputs nav.json --fields classification,metrics",
        "ofclient sector-valuation MSFT --classification software",
    ],
    "sotp": [
        "ofclient sotp GOOGL --inputs sotp.json",
        "ofclient sotp AMZN --inputs sotp.json --fields equity_value,sensitivity",
    ],
    "transcript": [
        "ofclient transcript MSFT --inputs call.json",
        "ofclient transcript MSFT --inputs call.json --query revenue --section qna",
    ],
    "analyst-sentiment": [
        "ofclient analyst-sentiment MSFT",
        "ofclient analyst-sentiment MSFT --inputs history.json --fields snapshots,coverage_changes",
    ],
    "peer-read-through": [
        'ofclient peer-read-through NVDA --peers AMD,AVGO --driver "AI accelerator demand"',
        "ofclient peer-read-through MSFT --inputs driver.json --fields release_order,comparison",
    ],
    "unit-economics": [
        "ofclient unit-economics CRM",
        "ofclient unit-economics SNOW --inputs cohorts.json --fields blended,cohorts,sensitivity",
    ],
    "proxy-governance": [
        "ofclient proxy-governance AAPL",
        "ofclient proxy-governance JPM --fields leadership,directors,board_independence",
    ],
    "ownership-changes": [
        "ofclient ownership-changes --manager-cik 1067983",
        "ofclient ownership-changes AAPL --cusip 037833100 --fields quarters,coverage",
    ],
    "short-positioning": [
        "ofclient short-positioning MSTR",
        "ofclient short-positioning GME --as-of 2026-12-20 --fields rows,coverage",
    ],
    "accounting-events": [
        "ofclient accounting-events SMCI --since 2024-01-01",
        "ofclient accounting-events AAPL --fields events,coverage",
    ],
    "theme-exposure": [
        "ofclient theme-exposure NVDA --inputs theme.json",
        "ofclient theme-exposure AAPL --fields themes,market_sizes,coverage",
    ],
    "special-situations": [
        "ofclient special-situations MMM --since 2024-01-01",
        "ofclient special-situations AAPL --fields events,coverage",
    ],
    "credit-cost": [
        "ofclient credit-cost F",
        "ofclient credit-cost AAPL --buckets AAA,IG --fields market_cost,accounting_cost",
    ],
    "deal-events": [
        "ofclient deal-events COF --since 2024-01-01",
        "ofclient deal-events CVX --since 2023-01-01 --fields deals,coverage",
    ],
    "precedent-transactions": [
        "ofclient precedent-transactions --inputs deals.json",
        "ofclient precedent-transactions --inputs deals.json --fields deals,summary",
    ],
    "buyer-candidates": [
        "ofclient buyer-candidates ACI --inputs buyers.json",
        "ofclient buyer-candidates ACI --inputs buyers.json --fields candidates,coverage",
    ],
    "merger-analysis": [
        "ofclient merger-analysis COF DFS --inputs deal.json",
        "ofclient merger-analysis COF DFS --inputs deal.json --fields pro_forma,sources_uses",
    ],
    "lbo-scenarios": [
        "ofclient lbo-scenarios --inputs lbo.json",
        "ofclient lbo-scenarios ACI --inputs lbo.json --fields schedule,exit",
    ],
    "private-benchmark": [
        "ofclient private-benchmark --inputs private.json",
        "ofclient private-benchmark --peers MSFT,GOOGL,CRM --inputs private.json "
        "--fields private_metrics,statistics,covenants",
    ],
    "article-detail": [
        'ofclient article-detail nasdaq "$PROVIDER_ID" --symbol AAPL',
        "ofclient article-detail licensed-wire wire-1 --inputs feed.json "
        "--fields status,article,versions,flags",
    ],
    "snapshot": [
        "ofclient snapshot AAPL",
        "ofclient snapshot AAPL --sections valuation,consensus",
        "ofclient snapshot AAPL --as-of 2026-12-30",
        "ofclient snapshot AAPL --as-of 2026-12-30 --thesis plan.json",
        "ofclient snapshot ANT --as-of 2026-12-30 --prospectus",
    ],
    "warm": ["ofclient warm AAPL MSFT --endpoints price,indicators"],
    "providers check": ["ofclient providers check", "ofclient providers check --ping"],
}

_ARGUMENT_OVERLAYS: dict[tuple[str, str], dict[str, Any]] = {
    ("stage", "--maturity"): {"type": "enum", "allowed": ["early", "middle", "late"]},
    ("patterns", "--timeframe"): {"type": "enum", "allowed": ["daily", "weekly", "both"]},
    ("patterns", "--pivot-basis"): {"type": "enum", "allowed": ["last", "range"]},
    ("vcp", "--pivot-basis"): {"type": "enum", "allowed": ["last", "range"]},
    ("watchlist", "action"): {
        "type": "enum",
        "allowed": ["list", "create", "show", "add", "remove", "import"],
    },
    ("profile", "--window"): {"minimum": 1, "maximum": 1260},
    ("profile", "--bins"): {"minimum": 2, "maximum": 200},
    ("profile", "--value-area"): {"exclusive_minimum": 0, "maximum": 100},
    ("scan", "--stage"): {"allowed": list(range(5))},
    ("scan", "--rs-min"): {"minimum": 0, "maximum": 100},
    ("scan", "--min-rvol"): {"minimum": 0},
    ("scan", "--max-pivot-distance"): {"minimum": 0, "requires": ["--patterns"]},
    ("scan", "--exclude-earnings-days"): {"minimum": 0},
    ("scan", "--max-pe"): {"exclusive_minimum": 0},
    ("scan", "--max-pb"): {"exclusive_minimum": 0},
    ("scan", "--min-dividend-yield-pct"): {"minimum": 0},
    ("scan", "--min-short-float-pct"): {"minimum": 0},
    ("scan", "--max-debt-equity"): {"minimum": 0},
    ("scan", "--sort"): {"type": "enum", "allowed": ["rs-percentile", "rvol", "symbol"]},
    ("scan", "--replay"): {"minimum": 2, "maximum": 252},
    ("options", "--greeks"): {
        "requires": ["--risk-free-rate", "--dividend-yield"],
        "requires_one_of": ["--expiration", "--leg"],
    },
    ("options", "--leg"): {
        "excludes": ["--expiration"],
        "repeatable": True,
        "syntax": "YYYY-MM-DD:call|put:STRIKE:QUANTITY",
    },
    ("actions", "--end"): {"requires": ["--start"]},
    ("actions", "--previous"): {"requires": ["--start"]},
    ("performance", "--sessions"): {"minimum": 20, "maximum": 1260},
    ("performance", "--beta-window"): {"minimum": 3, "maximum": 1260},
    ("volatility", "--implied"): {"excludes": ["--as-of"]},
    ("scan", "--earnings-versions"): {"requires": ["--exclude-earnings-days"]},
    ("scan", "--membership"): {"requires": ["--replay"]},
    ("scan", "--holding-days"): {"minimum": 1, "maximum": 252, "requires": ["--replay"]},
    ("scan", "--cost-bps"): {"minimum": 0, "maximum": 1000, "requires": ["--replay"]},
    ("scan", "--oos-start"): {"requires": ["--replay"]},
    ("scan", "--diff"): {"minimum": 1, "maximum": 252},
    ("chart", "--vwap"): {"negative_flag": "--no-vwap"},
    ("chart", "--oi-profile"): {"negative_flag": "--no-oi-profile"},
    ("chart", "--lang"): {"type": "enum", "allowed": ["zh", "en"]},
    ("chart", "--ascending"): {"nargs": 2},
    ("chart", "--descending"): {"nargs": 2},
    ("chart", "--rebound"): {"nargs": 2},
    ("chart", "--entry"): {"nargs": 2},
    ("chart", "--target"): {"multiple": True},
    ("price", "--range"): {
        "type": "enum",
        "allowed": ["1d", "5d", "1m", "3m", "6m", "1y", "2y", "5y"],
    },
    (
        "indicators",
        "--range",
    ): {"type": "enum", "allowed": ["1m", "3m", "6m", "1y", "2y", "5y"]},
    (
        "financials",
        "--statement",
    ): {"type": "enum", "allowed": ["income", "balance", "cashflow"]},
    (
        "financials",
        "--period",
    ): {"type": "enum", "allowed": ["annual", "quarterly", "ytd", "discrete", "ltm"]},
    ("ratios", "--period"): {"type": "enum", "allowed": ["annual", "quarterly"]},
}


def build_capabilities(
    app: typer.Typer, *, command: str | None = None, compact: bool = False
) -> dict[str, Any]:
    """Build capabilities from registered commands and supplemental semantics.

    ``command`` filters to one leaf command (``"quote"``, ``"providers
    check"``); unknown names raise ``ValueError``. ``compact`` keeps only
    name/description/arguments per command — the full manifest is ~900 KB
    pretty-printed, which agents should not pay to discover one command.
    The default (no filter, not compact) is unchanged.
    """
    root = typer.main.get_command(app)
    leaves = [(name, cmd) for name, cmd in _leaf_commands(root) if name != "capabilities"]
    if command is not None:
        wanted = " ".join(command.replace("_", "-").split())
        leaves = [(name, cmd) for name, cmd in leaves if name == wanted]
        if not leaves:
            raise ValueError(
                f"Unknown command: {command!r}. Run `ofclient capabilities --compact`."
            )
    commands = [_command_capability(name, cmd) for name, cmd in leaves]
    if compact:
        # Discovery-sized: first sentence of the description (full help runs
        # to thousands of chars) and argument name/type/required/default
        # without per-argument prose. `capabilities <command>` has the rest.
        commands = [
            {
                "name": cmd["name"],
                "description": cmd["description"].split(". ")[0][:160],
                "arguments": [
                    {k: v for k, v in arg.items() if k != "description"} for arg in cmd["arguments"]
                ],
            }
            for cmd in commands
        ]
    manifest: dict[str, Any] = {
        "schema_version": "1.0",
        "quality_version": 2,
        "commands": sorted(commands, key=lambda cmd: str(cmd["name"])),
    }
    if compact:
        manifest["compact"] = True
    return manifest


def registered_command_names(app: typer.Typer) -> set[str]:
    """Return every public leaf command represented by the manifest."""
    root = typer.main.get_command(app)
    return {name for name, _command in _leaf_commands(root) if name != "capabilities"}


def _leaf_commands(
    command: Command,
    prefix: tuple[str, ...] = (),
) -> Iterator[tuple[str, Command]]:
    if isinstance(command, TyperGroup):
        for name, child in command.commands.items():
            yield from _leaf_commands(child, (*prefix, name))
        return
    yield " ".join(prefix), command


_RELATIVE_STATS = dict(
    field="horizons.<weeks>.relative",
    default_benchmark="SPY",
    alignment="same start and horizon close dates",
    metrics=[
        "samples",
        "mean_return_pct",
        "mean_benchmark_return_pct",
        "mean_excess_return_pp",
        "outperformance_rate_pct",
    ],
)


def _command_capability(name: str, command: Command) -> dict[str, Any]:
    description = " ".join((command.help or command.short_help or "").split())
    hints = _callback_hints(command)
    capability: dict[str, Any] = {
        "name": name,
        "description": description,
        "freshness_type": _FRESHNESS.get(name, "N/A"),
        "arguments": [
            _parameter_capability(name, parameter, hints.get(parameter.name or ""))
            for parameter in command.params
        ],
        "examples": _EXAMPLES.get(name, [f"ofclient {name}"]),
    }
    capability.update(_output_contract(name))
    if any(arg["name"] == "--summary" for arg in capability["arguments"]):
        capability["field_selection"] = dict(
            root="data", separator=",", wildcard="*", after_summary=True, metadata="fields"
        )
        capability["summary"] = dict(
            metadata="summary",
            preserves=["errors", "warnings", "metadata"],
            full_output="omit --summary",
        )
        capability["examples"] = [
            *capability["examples"],
            capability["examples"][0] + " --summary"
            if name != "patterns"
            else "ofclient patterns NVDA --include vcp --summary",
        ]
    if name in {"scan", "stage"}:
        capability["explain"] = dict(
            flag="--explain",
            path="data.results[SYMBOL].explanation"
            + ("" if name == "scan" else " (or data.explanation)"),
            **(
                dict(
                    diff_path="data.diff.changed[SYMBOL].before|after.explanation",
                    replay_path="data.replay.cohorts[].explanations[SYMBOL]",
                )
                if name == "scan"
                else {}
            ),
            check_fields=["name", "passed", "actual", "threshold"],
            fields=["matched", "checks", "failed", "unknown", "evidence"]
            if name == "scan"
            else [
                "stage",
                "phase",
                "summary",
                "checks",
                "failed",
                "unknown",
                "supporting_checks",
                "evidence",
            ],
            note="passed is true, false or null (not evaluable). Omit --matched-only for failures.",
            table="--format table prints a checklist",
        )
    if name == "patterns":
        capability["explain"] = dict(
            flag="--explain",
            path="data.patterns[NAME].explanation",
            batch_path="data.results[SYMBOL].patterns[NAME].explanation",
            fields=[
                "state",
                "matched",
                "rule",
                "coverage",
                "checks",
                "failed",
                "unknown",
                "supporting_checks",
                "evidence",
            ],
            check_fields=["name", "passed", "actual", "threshold"],
            coverage=dict(
                rules="checks list the detector rules for all 91 built-in patterns",
                evidence_only="only unregistered or custom detectors omit rule checks",
            ),
            within=(
                "explanation describes the same snapshot as state and evidence; "
                "when current_state differs, explanation.current holds the cutoff checks"
            ),
            table="--format table prints a checklist",
        )
    if name == "vcp":
        capability["explain"] = dict(
            flag="--explain",
            path="data.explanation",
            fields=[
                "state",
                "matched",
                "rule",
                "coverage",
                "checks",
                "failed",
                "unknown",
                "supporting_checks",
                "evidence",
            ],
            check_fields=["name", "passed", "actual", "threshold"],
            table="--format table prints a checklist",
        )
    if name in {"rank", "breadth", "rotation", "regime", "frames", "ftd", "structure"}:
        capability["explain"] = dict(
            flag="--explain",
            path="data.results[SYMBOL].explanation"
            if name in {"rank", "rotation"}
            else "data.explanation",
            fields=["summary", "checks", "failed", "unknown", "evidence"],
            check_fields=["name", "passed", "actual", "threshold"],
            note="passed is true, false or null (not evaluable). Checks use each view's "
            "own rules; majority bands on breadth/regime are reference thresholds.",
            table="--format table prints a checklist",
        )
    if name in {"patterns", "stage"}:
        capability["examples"].append(f"ofclient {name} NVDA --batch --summary")
    if name in {"scan", "rank", "breadth", "regime", "market-top", "matrix", "rotation"}:
        capability["universe_metadata"] = ["requested", "covered", "partial", "by_symbol"]
        for arg in capability["arguments"]:
            if arg["name"] == "--max-workers":
                arg.update(minimum=1, maximum=8)
            if arg["name"] == "--min-interval-ms":
                arg.update(minimum=0, maximum=60000)
        capability["examples"] = [
            *capability["examples"],
            f"ofclient {name} NVDA AMD --max-workers 2 --min-interval-ms 250",
        ]
    if name == "brief":
        from onefinance.core.brief import MARKET, VIEWS, WATCHLIST

        capability.update(
            python_method="get_morning_brief",
            mcp_tool="get_morning_brief",
            views=VIEWS,
            default_market_views=MARKET,
            watchlist_views=WATCHLIST,
            max_symbols=25,
            rank_scope="watchlist regular session",
            news_counts="All observed stories in two seven-day windows, subject to archive limits.",
            news_archive="views.news.by_symbol.SYMBOL.history.archive",
            coverage="coverage.VIEW.status",
        )
    if name == "treasury":
        from onefinance.core.curve import (
            REAL_TENORS,
            TENORS,
            CurveChange,
            InflationDay,
            TreasuryCurve,
        )

        capability["curve"] = dict(
            python_method="get_treasury_curve",
            mcp_tool="get_treasury_curve",
            requires=["--curve"],
            output=list(TreasuryCurve.model_fields),
            maturities=TENORS,
            inflation=dict(
                requires=["--curve", "--real"],
                maturities=REAL_TENORS,
                fields=list(InflationDay.model_fields),
                unit="percent",
                path="inflation.rows",
            ),
            changes=["previous", "7d", "30d", "range"],
            change_fields=list(CurveChange.model_fields),
            units={
                "yields_pct": "percent",
                "spreads_bp": "basis points",
                "changes": "basis points",
            },
        )
    if name == "macro":
        capability["surprises"] = dict(
            signed_differences=["actual_minus_estimate", "actual_minus_prior", "prior_revision"],
            prior_basis=["revised", "original", "provider_unspecified", "missing"],
            prior_revision_status=["revised", "unchanged", "unreported", "unknown"],
            timezone_basis=["adapter_utc", "provider", "unknown", "date_only"],
            unit_basis=["provider", "unknown"],
            direction_interpretation="caller",
            zero_vs_null=(
                "null marks missing numbers, unknown units or unknown/unreported revisions. "
                "0.0 is an exact zero difference or revision"
            ),
        )
    if name == "calendar":
        from onefinance.core.catalysts import Catalyst, CatalystCalendar

        capability["catalysts"] = dict(
            python_method="get_catalyst_calendar",
            mcp_tool="get_catalyst_calendar",
            requires=["--catalysts"],
            excludes=["--provider", "--dry-run"],
            max_symbols=25,
            max_days=31,
            output=list(CatalystCalendar.model_fields),
            event_fields=list(Catalyst.model_fields),
        )
    if name == "sector":
        from onefinance.core.sector import LINES, SectorMembership

        capability["comparison"] = dict(
            python_method="get_sector_comparison",
            mcp_tool="get_sector_comparison",
            requires=["--membership", "--years", "--known-at"],
            membership=SectorMembership.model_json_schema(),
            metrics=LINES,
            output=[
                "known_at",
                "membership",
                "base_unit",
                "unit_group",
                "years[].statistics",
                "years[].concentration",
                "years[].rows",
                "years[].rows[].reported_value",
                "years[].rows[].reported_unit",
                "years[].rows[].conversion",
                "years[].rows[].conversion_formula",
                "years[].missing",
                "years[].unclassified",
                "years[].page_limited",
                "years[].next_offset",
            ],
        )
    if name == "scan":
        from onefinance.core.earnings_versions import EarningsVersion
        from onefinance.core.membership import Membership

        capability["earnings_versions"] = dict(
            row=EarningsVersion.model_json_schema(),
            cutoff="16:00 America/New_York",
            source="calendar --catalysts",
        )

        capability["membership"] = dict(
            input_schema=Membership.model_json_schema(),
            excludes=["symbols", "--watchlist", "--symbols-file"],
            dates="US close, effective_from inclusive, effective_to exclusive. "
            "Supply all exit fields together.",
            output=[
                "membership",
                "replay.cohorts[].membership",
                "replay.cohorts[].unavailable",
                "replay.cohorts[].listing_changes",
            ],
        )
        capability["replay_diagnostics"] = dict(
            path="data.replay.diagnostics",
            sections=["full", "in_sample", "out_of_sample"],
            section_fields=[
                "start",
                "end",
                "cohorts",
                "holdings",
                "gross_return_pct",
                "net_return_pct",
                "benchmark_return_pct",
                "net_excess_pp",
                "cost_drag_pp",
                "beat_benchmark",
                "exposure_pct",
                "traded_pct",
                "mean_traded_pct",
                "drawdown",
                "benchmark_drawdown",
            ],
            flags=[
                "fixed_universe_selection_bias",
                "unverified_membership",
                "unavailable_returns",
                "excluded_histories",
                "unknown_signals",
                "missing_dividends",
                "retrospective_earnings_dates",
                "zero_trading_cost",
                "unfinished_intervals",
            ],
        )
        live_filters = [
            "--min-roic-pct",
            "--min-revenue-growth-pct",
            "--min-dividend-yield-pct",
            "--min-short-float-pct",
        ]
        capability["fundamentals"] = dict(
            live_only=False,
            historical_basis="annual EDGAR facts public by cutoff close",
            field="results.SYMBOL.fundamentals",
            filters=[
                "--max-pe",
                "--max-pb",
                "--min-roe-pct",
                "--min-net-margin-pct",
                "--max-debt-equity",
                *live_filters,
            ],
            live_only_filters=live_filters,
            live_fields=["pb_ratio", "roic", "revenue_yoy", "dividend_yield", "short_float_pct"],
            live_basis="Vendor ratios, EDGAR FY ROIC and growth, short float in percent.",
            roic_debt="fundamentals.metadata.metrics.roic.debt_evidence",
            metadata=["fundamental_errors", "unknown_fundamentals", "fundamental_basis"],
        )
    if name in {
        "scan",
        "ftd",
        "structure",
        "vcp",
        "stage",
        "patterns",
        "regime",
        "rank",
        "rotation",
        "breadth",
        "matrix",
        "frames",
        "profile",
    }:
        capability["python_method"] = capability["mcp_tool"] = "get_" + name
    if name == "vol-surface":
        capability["python_method"] = capability["mcp_tool"] = "get_volatility_surface"
        capability["interpolation"] = (
            "25-delta IV linear in absolute delta between bracketing valid "
            "quotes; no extrapolation, unavailable wings null with reason"
        )
        capability["risk_reversal"] = "IV(25-delta call) - IV(25-delta put), vol points"
        capability["butterfly"] = "mean(IV25C, IV25P) - ATM IV, vol points"
    if name == "market-top":
        capability["python_method"] = capability["mcp_tool"] = "get_market_top"
        capability["cohort_version"] = "sector-etfs-v1"
        capability["thresholds_version"] = "market-top-thresholds-v1"
        capability["components"] = [
            "benchmark",
            "breadth",
            "leadership",
            "failed_breakouts",
            "distribution",
        ]
        capability["composite"] = (
            "equal-weighted mean of component flag rates; null unless every "
            "component is evaluable and the cohort fetched completely; "
            "evidence count only, no top call"
        )
    if name == "stage":
        from onefinance.indicators.stage import (
            MAX_TRANSITION_WEEKS,
            PHASES,
            TRANSITION_HORIZONS,
            TRANSITIONS,
            VCP_STATES,
        )

        for argument in capability["arguments"]:
            if argument["name"] == "--within":
                argument.update(minimum=1, maximum=MAX_TRANSITION_WEEKS)
            if argument["name"] == "--transition":
                argument.update(type="enum", allowed=list(TRANSITIONS))
            if argument["name"] in ("--vcp-state", "--transition-vcp-state"):
                argument.update(type="enum", allowed=list(VCP_STATES))
            if argument["name"] in ("--stage", "--from-stage", "--to-stage"):
                argument.update(allowed=list(PHASES))
        capability["transition_scan"] = dict(
            field="matched_transitions",
            unit="completed NYSE weeks",
            default_window=1,
            metadata=["filters", "by_symbol.SYMBOL.transition_weeks_available"],
            excludes_initial_classification=True,
            stats=dict(
                field="transition_stats",
                default_window=MAX_TRANSITION_WEEKS,
                horizons_weeks=list(TRANSITION_HORIZONS),
                fields=["benchmark", "count", "horizons", "by_pair"],
                relative=_RELATIVE_STATS,
                pair_example="0->2",
                metrics=["samples", "mean_return_pct", "positive_rate_pct", "worst_drawdown_pct"],
                complete_paths_only=True,
            ),
        )
        capability["with_vcp"] = dict(
            field="vcp",
            transition_field="matched_transitions[].vcp",
            fields=[
                "as_of",
                "bars_used",
                "state",
                "trend",
                "trend_checks",
                "contractions",
                "pivot_price",
                "range_high",
                "declining_leg_volume",
                "pocket_pivot_volume",
                "breakout",
                "from_pivot_pct",
                "tightness_pct",
                "volume_5_to_prior_50",
            ],
        )
        capability["stage_2"] = {
            "fields": ["base_count", "bases", "stage_2_maturity"],
            "base_fields": ["number", "date", "close", "setups", "volume_to_prior_20"],
            "maturity": {"early": "1–2", "middle": "3–4", "late": "5+"},
        }
        capability["stages"] = {str(k): v for k, v in PHASES.items()}
        capability["with_history"] = {
            "field": "history",
            "fields": [
                "date",
                "previous_stage",
                "stage",
                "phase",
                "close",
                "ma30w",
                "slope_4w_pct",
            ],
        }
        capability["batch"] = {
            "when": "multiple symbols, --stats or any stage, transition or VCP state filter",
            "fields": ["results", "errors"],
            "metadata": [
                "by_symbol",
                "requested",
                "covered",
                "partial",
                "stage_filter",
                "maturity_filter",
            ],
        }
    if name == "patterns":
        from onefinance.indicators.events import EARNINGS
        from onefinance.indicators.replay import EVENT_PATTERNS
        from onefinance.indicators.scanner import CATEGORIES, DAILY_ONLY, PATTERN_NAMES

        for argument in capability["arguments"]:
            if argument["name"] == "--within":
                argument.update(minimum=1, maximum=1260, maximum_without_stats=60)
            if argument["name"] == "--stage":
                argument.update(allowed=[0, 1, 2, 3, 4])
            if argument["name"] == "--category":
                argument.update(type="enum", allowed=list(CATEGORIES))
        capability["batch"] = dict(
            data_shape="dict",
            fields=["results", "errors"],
            metadata=["requested", "by_symbol", "covered", "partial"],
        )
        capability["catalog"] = dict(
            offline=True,
            commands={
                "patterns list": dict(
                    fields=["count", "patterns"], filters=["--category", "--timeframe"]
                ),
                "patterns describe": dict(
                    fields=[
                        "name",
                        "description",
                        "categories",
                        "timeframes",
                        "requires",
                        "scan_supported",
                        "example",
                        "result_path",
                        "defaults",
                        "states",
                    ]
                ),
            },
        )
        capability["patterns"] = {
            "earnings_context": dict(
                field="earnings-gap.context",
                fields=["before", "reaction", "latest", "gap_filled_on", "anchored_vwap"],
            ),
            "breakout_quality": dict(
                field="breakout.quality",
                prior_bars=20,
                volume_multiple=1.5,
                fields=[
                    "through",
                    "bars_observed",
                    "trigger_extension_pct",
                    "close_location_pct",
                    "volume_to_prior_20",
                    "volume_expansion",
                    "end_extension_pct",
                    "peak_extension_pct",
                    "bars_to_retest",
                    "retest_low_vs_pivot_pct",
                    "retest_volume_to_trigger",
                    "bars_to_failure",
                ],
            ),
            "combination": dict(
                flags=["--require-all", "--min-matches"],
                same_bar=True,
                fields=["selected", "required", "matched_on", "match_dates", "evidence", "stats"],
            ),
            "stage": {
                "at": "last completed NYSE week at cutoff",
                "metadata": ["cutoff_stage", "stage_matched"],
                "minimum_weeks": 35,
            },
            "by_stage": {
                "requires": "--within 2–1260",
                "implies": "--stats",
                "fields": ["stats.by_stage", "event_stages"],
                "groups": ["1", "2", "3", "4", "0", "unknown"],
            },
            "events": {
                "requires": "--within >= 2",
                "detectors": list(EVENT_PATTERNS),
                "field": "event_dates",
                "stats_fields": ["event_count", "event_horizons"],
            },
            "both": {"default": list(CATEGORIES["confluence"]), "within_unit": "daily sessions"},
            "lifecycle": {"requires": "--within >= 2", "fields": ["date", "state"]},
            "stats": {
                "requires": "--within 2–1260",
                "relative": {
                    **_RELATIVE_STATS,
                    "field": "horizons.<bars>.relative",
                    "event_field": "event_horizons.<bars>.relative",
                },
                "fields": [
                    "benchmark",
                    "matching_bars",
                    "evaluated_bars",
                    "match_rate_pct",
                    "runs",
                    "horizons",
                ],
                "horizons": [1, 5, 10, 20],
                "breakout_event_metrics": ["failure_samples", "failure_rate_pct"],
                "metrics": [
                    "samples",
                    "mean_return_pct",
                    "positive_rate_pct",
                    "worst_drawdown_pct",
                    "median_return_pct",
                    "mean_mfe_pct",
                    "mean_mae_pct",
                    "median_bars_to_peak",
                    "target_pct",
                    "target_hit_rate_pct",
                ],
            },
            "default": list(PATTERN_NAMES),
            "weekly": {
                "default": [n for n in PATTERN_NAMES if n not in DAILY_ONLY],
                "excluded": list(DAILY_ONLY),
                "within_unit": "completed NYSE weeks",
                "metadata": ["daily_bars_used"],
            },
            "categories": {key: list(names) for key, names in CATEGORIES.items()},
            "optional": {name: {"requires": "--earnings-session"} for name in EARNINGS}
            | {"level-hold": {"requires": "--level"}},
            "selection": "comma-separated --include",
            "within": {
                "min": 1,
                "max": 60,
                "max_with_stats": 1260,
                "default": 1,
                "selection": "For N > 1, latest match or cutoff result when unmatched.",
                "metadata": ["window_start", "unavailable_sessions"],
                "fields": ["matched_on", "match_dates", "current_state", "current"],
            },
        }
    if name == "indicators":
        from onefinance.indicators.series import GROUPS, PERIODS, SeriesOptions
        from onefinance.indicators.series_history import (
            Crossing,
            Divergence,
            Extremes,
            IndicatorDay,
            IndicatorHistory,
        )

        capability["indicators"] = _indicator_fields()
        capability["series"] = {
            "python_method": "get_indicator_series",
            "session_calendar": (
                "NYSE or verified local exchange code in metadata. Unknown calendars "
                "suppress crossings and divergence signals."
            ),
            "mcp_tool": "get_indicators",
            "groups": GROUPS,
            "periods": [k + "N" for k in PERIODS],
            "standalone": ["close", "pvo"],
            "atr_outputs": ["atrN", "atrN_pct", "atrN_pct_percentile"],
            "defaults": SeriesOptions().model_dump(),
            "fields": list(IndicatorHistory.model_json_schema(mode="serialization")["properties"]),
            "row_fields": list(IndicatorDay.model_fields),
            "crossing_fields": list(Crossing.model_fields),
            "extrema_fields": list(Extremes.model_fields),
            "divergence_fields": list(Divergence.model_fields),
            "cross": "Column against another column, close or finite level, e.g. rsi14:50.",
            "window": "Limits rows, extrema and crossing dates after warm-up. No quote.",
        }
    return capability


def _parameter_capability(
    command_name: str, parameter: Parameter, annotation: Any
) -> dict[str, Any]:
    name = _parameter_name(parameter)
    type_name, allowed = _annotation_type(annotation)
    if parameter.multiple or parameter.nargs != 1:
        type_name = type_name if type_name.startswith("list[") else f"list[{type_name}]"
    capability: dict[str, Any] = {
        "name": name,
        "required": bool(parameter.required),
        "type": type_name,
    }
    aliases = [
        flag for flag in getattr(parameter, "opts", ()) if flag.startswith("--") and flag != name
    ]
    if aliases:
        capability["aliases"] = aliases
    default = parameter.default
    if isinstance(default, enum.Enum):
        default = default.value
    if default is not None and not callable(default):
        capability["default"] = default
    help_text = getattr(parameter, "help", None)
    if help_text:
        capability["description"] = help_text
    if allowed is not None:
        capability["type"] = "enum"
        capability["allowed"] = allowed
    if name == "--format":
        capability.update(type="enum", allowed=list(FORMATS))
    if name == "--as-of":
        capability.update(type="date")
    capability.update(_ARGUMENT_OVERLAYS.get((command_name, name), {}))
    return capability


def _parameter_name(parameter: Parameter) -> str:
    opts = getattr(parameter, "opts", ())
    long_options = [option for option in opts if option.startswith("--")]
    if long_options:
        return str(long_options[0])
    if opts:
        return str(opts[0])
    return str(parameter.name)


def _callback_hints(command: Command) -> dict[str, Any]:
    """Return the Python annotations of a command callback, keyed by parameter name.

    The manifest reads types from the callback signature, not from Click
    parameter internals: Typer changed those (``Parameter.type`` is absent in
    0.29), while the annotations are the stable source both versions use.
    """
    callback = command.callback
    if callback is None:
        return {}
    try:
        return typing.get_type_hints(callback)
    except Exception:  # noqa: BLE001 - an unresolvable hint must not break discovery
        return {}


_SCALAR_TYPES: dict[Any, str] = {
    str: "string",
    int: "integer",
    float: "number",
    bool: "boolean",
    dt.date: "date",
    dt.datetime: "datetime",
}


def _annotation_type(annotation: Any) -> tuple[str, list[Any] | None]:
    """Map a parameter annotation to a manifest type and its allowed values."""
    origin = typing.get_origin(annotation)
    args = typing.get_args(annotation)
    if origin in (typing.Union, types.UnionType):
        non_null = [arg for arg in args if arg is not type(None)]
        if len(non_null) == 1:
            return _annotation_type(non_null[0])
        return "string", None
    if origin in (list, tuple, set) and args:
        inner, allowed = _annotation_type(args[0])
        return f"list[{inner}]", allowed
    if origin is typing.Literal:
        return "enum", list(args)
    if isinstance(annotation, type) and issubclass(annotation, enum.Enum):
        return "enum", [member.value for member in annotation]
    return _SCALAR_TYPES.get(annotation, "string"), None


def _output_contract(name: str) -> dict[str, Any]:
    from dataclasses import fields

    from pydantic import BaseModel

    from onefinance.audit.models import AuditEntry, AuditStats
    from onefinance.cli._audit_views import audit_stats_json
    from onefinance.core import models as m
    from onefinance.core.accounting_events import AccountingEvents
    from onefinance.core.adjustments import AdjustmentBridge, AdjustmentPeriod, RepeatedAdjustment
    from onefinance.core.analyst_sentiment import AnalystSentimentChanges
    from onefinance.core.article_detail import ArticleDetail
    from onefinance.core.bands import ValuationBands
    from onefinance.core.bond import BondRelativeValue
    from onefinance.core.bond_futures_basis import BondFuturesBasisReport
    from onefinance.core.bond_portfolio import FixedIncomePortfolio
    from onefinance.core.brief import MorningBrief
    from onefinance.core.buyer_candidates import BuyerCandidates
    from onefinance.core.comps import PeerComparison, PeerRow, PeerStats
    from onefinance.core.consensus_sources import ConsensusSources
    from onefinance.core.credit_cost import CreditDebtCost
    from onefinance.core.dcf_model import DiscountedCashFlow, Projection, Sensitivity
    from onefinance.core.deal_events import PublicDealEvents
    from onefinance.core.drivers import DriverHistory, DriverPeriod
    from onefinance.core.event_expectations import EventExpectationsReport
    from onefinance.core.evidence import (
        Claim,
        ClaimCheck,
        SnapshotEvidence,
    )
    from onefinance.core.evidence import (
        Observation as SnapshotObservation,
    )
    from onefinance.core.exhibits import Attachment, ExhibitPage
    from onefinance.core.filing_diff import FilingDiff, Passage, PassageChange, SectionSource
    from onefinance.core.filing_tables import FilingSource, FilingTables, TableCell, TextHit
    from onefinance.core.fund_lookthrough import LookthroughReport
    from onefinance.core.funding_history import FundingHistoryReport
    from onefinance.core.futures import FuturesReport
    from onefinance.core.fx_carry import FxCarryReport
    from onefinance.core.guidance import GuidanceHistory, GuidanceRevision, ReleaseRange, Residual
    from onefinance.core.identity import IdentityCheck, Listing
    from onefinance.core.lbo_scenarios import LboScenarios
    from onefinance.core.macro_series import MacroSearchResult, MacroSeries
    from onefinance.core.merger_analysis import MergerAnalysis
    from onefinance.core.model_diff import ModelCell, ModelChange, ModelDiff
    from onefinance.core.ntm import FourQuarterMetric, NextTwelveMonths
    from onefinance.core.ownership_changes import OwnershipChanges
    from onefinance.core.peer_readthrough import PeerReadThrough
    from onefinance.core.performance import Drawdown, Performance, PerformanceRow, Regression
    from onefinance.core.portfolio import PortfolioReport
    from onefinance.core.portfolio_allocation import AllocationReport
    from onefinance.core.precedent_transactions import PrecedentTransactions
    from onefinance.core.preview import EarningsPreview, EventRisk, QuarterPrint
    from onefinance.core.private_benchmark import PrivateBenchmark
    from onefinance.core.proxy_governance import ProxyGovernance
    from onefinance.core.reactions import Reaction, ReactionStudy, Window
    from onefinance.core.reconciliations import IssuerBridge
    from onefinance.core.release_guidance import Candidate, ReleaseGuidance
    from onefinance.core.research import ResearchBatch, ResearchRow
    from onefinance.core.review import EarningsReview, Reading, Variance
    from onefinance.core.revisions import Change, EstimateSnapshot, Revision, Revisions
    from onefinance.core.risk import Contribution, Position, RiskInput, RiskReport, Shock, Stress
    from onefinance.core.scenarios import Scenarios
    from onefinance.core.sector_valuation import SectorValuation
    from onefinance.core.shares import ShareBridge, SharePeriod
    from onefinance.core.short_positioning import ShortPositioning
    from onefinance.core.snapshot import TickerSnapshot
    from onefinance.core.social import SocialReport
    from onefinance.core.sotp import SumOfParts
    from onefinance.core.special_situations import SpecialSituations
    from onefinance.core.statement_check import CalendarLink, PeriodCheck, StatementCheck
    from onefinance.core.swap_curve import SwapCurveReport
    from onefinance.core.theme_exposure import ThemeExposure
    from onefinance.core.transcript import TranscriptEvidence
    from onefinance.core.trends import TrendHistory, TrendPeriod
    from onefinance.core.unit_economics import UnitEconomics
    from onefinance.core.valuation import EnterpriseValue
    from onefinance.core.volatility import WINDOWS, RealizedWindow, Volatility
    from onefinance.core.wacc import CostOfCapital
    from onefinance.indicators.core import TechnicalIndicators
    from onefinance.options.core import GEXSnapshot, IVRankResult, MaxPainResult
    from onefinance.options.surface import VolatilitySurface

    lists: dict[str, type[BaseModel]] = {
        "price": m.PriceBar,
        "quotes": m.Quote,
        "infos": m.CompanyInfo,
        "financials": m.IncomeStatement,
        "ratios": m.FinancialRatios,
        "insiders": m.InsiderTrade,
        "earnings": m.EarningsRecord,
        "news": m.NewsArticle,
        "actions": m.CorporateAction,
        "holders": m.InstitutionalHolder,
        "screen": m.ScreenerResult,
        "peers": m.PeerCompany,
        "calendar": m.EarningsCalendarEntry,
        "macro": m.EconomicEvent,
        "treasury": m.TreasuryRate,
        "estimates": m.ForwardEstimates,
        "search": m.SymbolMatch,
        "fund-holdings": m.FundHolding,
        "fund-sectors": m.FundSectorWeight,
        "ratings": m.RatingChange,
        "filings": m.SecFiling,
        "ipos": m.IpoCalendarEntry,
        "splits": m.SplitCalendarEntry,
    }
    objects: dict[str, type[BaseModel]] = {
        "brief": MorningBrief,
        "quote": m.Quote,
        "info": m.CompanyInfo,
        "indicators": TechnicalIndicators,
        "options-analytics": m.OptionsAnalytics,
        "vol-surface": VolatilitySurface,
        "gex": GEXSnapshot,
        "performance": Performance,
        "volatility": Volatility,
        "ivrank": IVRankResult,
        "maxpain": MaxPainResult,
        "short-interest": m.ShortInterest,
        "sentiment": m.MarketSentiment,
        "social": SocialReport,
        "consensus-sources": ConsensusSources,
        "sector": m.SectorInfo,
        "analyst": m.AnalystData,
        "dcf": m.DCFValuation,
        "filing-section": m.SecFilingSection,
        "market-status": m.MarketStatus,
        "industry": m.SectorInfo,
        "identity": IdentityCheck,
        "adjustments": AdjustmentBridge,
        "trends": TrendHistory,
        "wacc": CostOfCapital,
        "dcf-model": DiscountedCashFlow,
        "risk": RiskReport,
        "portfolio": PortfolioReport,
        "futures": FuturesReport,
        "fund-lookthrough": LookthroughReport,
        "macro-series": MacroSeries,
        "macro-search": MacroSearchResult,
        "allocation": AllocationReport,
        "scenarios": Scenarios,
        "bands": ValuationBands,
        "ntm": NextTwelveMonths,
        "revisions": Revisions,
        "earnings-preview": EarningsPreview,
        "earnings-review": EarningsReview,
        "reactions": ReactionStudy,
        "model-diff": ModelDiff,
        "guidance": GuidanceHistory,
        "exhibits": ExhibitPage,
        "reconciliations": IssuerBridge,
        "release-guidance": ReleaseGuidance,
        "filing-diff": FilingDiff,
        "filing-tables": FilingTables,
        "drivers": DriverHistory,
        "shares": ShareBridge,
        "statement-check": StatementCheck,
        "comps-replay": PeerComparison,
        "comps": PeerComparison,
        "research": ResearchBatch,
        "ev": EnterpriseValue,
        "sector-valuation": SectorValuation,
        "sotp": SumOfParts,
        "transcript": TranscriptEvidence,
        "analyst-sentiment": AnalystSentimentChanges,
        "peer-read-through": PeerReadThrough,
        "unit-economics": UnitEconomics,
        "proxy-governance": ProxyGovernance,
        "ownership-changes": OwnershipChanges,
        "short-positioning": ShortPositioning,
        "accounting-events": AccountingEvents,
        "theme-exposure": ThemeExposure,
        "special-situations": SpecialSituations,
        "credit-cost": CreditDebtCost,
        "deal-events": PublicDealEvents,
        "precedent-transactions": PrecedentTransactions,
        "buyer-candidates": BuyerCandidates,
        "merger-analysis": MergerAnalysis,
        "lbo-scenarios": LboScenarios,
        "private-benchmark": PrivateBenchmark,
        "bond-relative-value": BondRelativeValue,
        "fixed-income-portfolio": FixedIncomePortfolio,
        "swap-curve": SwapCurveReport,
        "bond-futures-basis": BondFuturesBasisReport,
        "fx-carry": FxCarryReport,
        "event-expectations": EventExpectationsReport,
        "funding-history": FundingHistoryReport,
        "article-detail": ArticleDetail,
        "snapshot": TickerSnapshot,
    }

    def describe(model: type[BaseModel]) -> dict[str, Any]:
        props = model.model_json_schema(mode="serialization")["properties"]
        nullable = [
            k for k, value in props.items() if "null" in _json_schema_type(value).split("|")
        ]
        return {"fields": list(props), "nullable_fields": nullable}

    if name in lists or name in objects:
        base = describe(lists[name] if name in lists else objects[name])
        base["data_shape"] = "list" if name in lists else "dict"
        if name in {"quote", "quotes"}:
            base["fields"].append("price_age_seconds")
        if name == "indicators":
            base["fields"].insert(0, "symbol")
        if name == "price":
            from onefinance.core.intraday import IntradayBar
            from onefinance.core.membership import Membership

            base["with_membership"] = dict(
                input_schema=Membership.model_json_schema(),
                fields=["issuer_id", "listed_symbol", "listed_exchange", "listing_status"],
                metadata_fields=["listing_history"],
                status_values=["match", "unverified", "conflict"],
            )
            base["intraday"] = dict(
                intervals=["15m", "1h"],
                providers=["yfinance", "twelve_data"],
                data_shape="list",
                **describe(IntradayBar),
                metadata_fields=[
                    "interval",
                    "source",
                    "session_calendar",
                    "start",
                    "end",
                    "history_start",
                    "page_start_utc",
                    "page_end_utc",
                    "next_before",
                    "truncation_reasons",
                    "bars",
                    "expected_bars",
                    "missing_starts_utc",
                    "provisional_starts_utc",
                    "data_quality",
                ],
            )
            base["fields"].extend(
                [
                    "missing_before",
                    "stale",
                    "split_safe",
                    "close_basis",
                    "cross_check",
                    "adjustment_mode",
                    "volume_basis",
                ]
            )
            base["nullable_fields"].extend(["missing_before", "stale", "cross_check"])
            base["comparison_metadata"] = [
                "provider_symbol",
                "exchange",
                "exchange_timezone",
                "currency",
                "quote_unit",
                "quote_scale",
                "missing_leading_sessions",
                "missing_sessions",
                "missing_trailing_sessions",
                "expected_last_session",
                "last_bar_final",
                "comparison_issues",
                "adjustment_mode",
                "adj_close_basis",
                "volume_basis",
            ]
        if name in {"price", "indicators"}:
            base["batch"] = {
                "syntax": "comma-separated symbols",
                "data_shape": "list",
                "fields": ["symbol", "status", "data", "error", "metadata"],
                "item_data_shape": base["data_shape"],
            }
        if name == "estimates":
            base["consensus_fields"] = describe(m.ConsensusMetric)["fields"]
        if name == "actions":
            from onefinance.core.action_history import ActionHistory, ActionPoint

            base["with_start"] = dict(
                data_shape="dict",
                **describe(ActionHistory),
                event_fields=describe(ActionPoint)["fields"],
                python_method="get_action_history",
                mcp_tool="get_action_history",
            )
        if name == "performance":
            base.update(
                python_method="get_performance",
                mcp_tool="get_performance",
                row_fields=describe(PerformanceRow)["fields"],
                regression_fields=describe(Regression)["fields"],
                drawdown_fields=describe(Drawdown)["fields"],
            )
        if name == "volatility":
            from onefinance.options.term import ImpliedPoint, VolatilitySpread

            base.update(
                implied_point_fields=describe(ImpliedPoint)["fields"],
                spread_fields=describe(VolatilitySpread)["fields"],
                python_method="get_volatility",
                mcp_tool="get_volatility",
                sessions=WINDOWS,
                window_fields=describe(RealizedWindow)["fields"],
            )
        if name == "consensus-sources":
            from onefinance.core.consensus_sources import (
                CallerEstimate,
                ConsensusEntry,
                Coverage,
            )

            base.update(
                python_method="get_consensus_sources",
                mcp_tool="get_consensus_sources",
                input_schema=CallerEstimate.model_json_schema(),
                entry_fields=describe(ConsensusEntry)["fields"],
                coverage_fields=describe(Coverage)["fields"],
                coverage="Dated provider rows plus caller DPS/margin/segment/"
                "contributor rows; absent categories are disclosed, and "
                "reported_stddev, computed_stddev and range_width are "
                "separate fields, never derived from each other.",
            )
        if name == "sector-valuation":
            from onefinance.core.sector_valuation import (
                SectorMetric,
                SectorValuationInputs,
            )

            base.update(
                python_method="get_sector_valuation",
                mcp_tool="get_sector_valuation",
                input_schema=SectorValuationInputs.model_json_schema(),
                metric_fields=describe(SectorMetric)["fields"],
                classifications=["bank", "reit", "software", "other"],
                metric_statuses=["ok", "partial", "unavailable", "unsuitable"],
                coverage="Bank price to tangible book and ROE, REIT FFO/AFFO/NAV, "
                "software EV/sales plus growth and margin. Classification source "
                "is stated; other classifications' metrics are unsuitable with a "
                "reason, missing components are listed and never zero, and AFFO "
                "and NAV require caller inputs instead of capex or book proxies.",
            )
        if name == "sotp":
            from onefinance.core.sotp import (
                NetDebt,
                Reconciliation,
                SegmentValue,
                SensitivityRow,
                SotpInputs,
            )

            base.update(
                python_method="get_sum_of_parts",
                mcp_tool="get_sum_of_parts",
                input_schema=SotpInputs.model_json_schema(),
                segment_fields=describe(SegmentValue)["fields"],
                reconciliation_fields=describe(Reconciliation)["fields"],
                net_debt_fields=describe(NetDebt)["fields"],
                sensitivity_fields=describe(SensitivityRow)["fields"],
                methods=[
                    "ev_to_sales",
                    "ev_to_operating_income",
                    "ev_to_ebitda",
                    "fixed_value",
                ],
                coverage="Filed annual business-segment revenue and operating "
                "income valued from caller peer multiples, ownership and "
                "assumptions. Segments without an assumption are null with a "
                "reason and the total is partial; corporate expense and net "
                "debt are deducted once, eliminations are reconciled and "
                "disclosed, and sensitivity scales segment multiples.",
            )
        if name == "transcript":
            from onefinance.core.transcript import (
                Promise,
                SearchHit,
                SectionIndex,
                Segment,
                SpeakerIndex,
                TranscriptInputs,
            )

            base.update(
                python_method="get_transcript_evidence",
                mcp_tool="get_transcript_evidence",
                input_schema=TranscriptInputs.model_json_schema(),
                segment_fields=describe(Segment)["fields"],
                speaker_fields=describe(SpeakerIndex)["fields"],
                section_fields=describe(SectionIndex)["fields"],
                search_hit_fields=describe(SearchHit)["fields"],
                promise_fields=describe(Promise)["fields"],
                sections=[
                    "prepared_remarks",
                    "qna",
                    "operator_instructions",
                    "preamble",
                    "unknown",
                ],
                verdicts=["met", "missed", "unresolved"],
                coverage="Caller-authorized transcript text or rows only; no "
                "transcript is fetched. Source, license and definition are "
                "preserved, prepared remarks and Q&A are separated with "
                "speakers, verbatim timestamps (null when unstated) and "
                "character spans. Caller promises cite a quote or span and "
                "explicit guidance-like sentences are extracted; verdicts "
                "require a matching outcome, unit and comparator, else "
                "unresolved with the reason.",
            )
        if name == "analyst-sentiment":
            from onefinance.core.analyst_sentiment import (
                CoverageChange,
                Distribution,
                FirmEvent,
                FirmTimeline,
                ReportedAggregate,
                SentimentInputs,
                Snapshot,
            )
            from onefinance.core.target_history import TargetCoverage

            base.update(
                python_method="get_analyst_sentiment_changes",
                mcp_tool="get_analyst_sentiment_changes",
                input_schema=SentimentInputs.model_json_schema(),
                firm_fields=describe(FirmTimeline)["fields"],
                event_fields=describe(FirmEvent)["fields"],
                snapshot_fields=describe(Snapshot)["fields"],
                distribution_fields=describe(Distribution)["fields"],
                coverage_change_fields=describe(CoverageChange)["fields"],
                reported_aggregate_fields=describe(ReportedAggregate)["fields"],
                target_vintage_fields=describe(TargetCoverage)["fields"],
                categories=[
                    "initiation",
                    "reinitiation",
                    "first_observed",
                    "drop",
                    "target_removed",
                    "rating_change",
                    "target_revision",
                    "reiteration",
                    "other",
                ],
                coverage="Provider rating-change rows plus caller history "
                "rows, classified per firm with coverage changes separate "
                "from rating/target revisions. Initiations and drops need "
                "explicit evidence; first_observed and stale disclose "
                "truncated history and data gaps. Snapshot distribution "
                "and computed dispersion cover observed active firms; "
                "reported aggregates and reported_stddev stay separate.",
            )
        if name == "peer-read-through":
            from onefinance.core.peer_readthrough import (
                CompanyEvidence,
                ComparisonGroup,
                EvidenceItem,
                Exposure,
                PeerReadThroughInputs,
                ReleaseSlot,
            )

            base.update(
                python_method="get_peer_read_through",
                mcp_tool="get_peer_read_through",
                input_schema=PeerReadThroughInputs.model_json_schema(),
                company_fields=describe(CompanyEvidence)["fields"],
                evidence_fields=describe(EvidenceItem)["fields"],
                exposure_fields=describe(Exposure)["fields"],
                release_order_fields=describe(ReleaseSlot)["fields"],
                comparison_fields=describe(ComparisonGroup)["fields"],
                evidence_kinds=[
                    "earnings",
                    "guidance",
                    "segment",
                    "operating_metric",
                    "transcript",
                    "caller",
                ],
                coverage="Disclosed evidence per company on one "
                "caller-defined driver: earnings actuals, latest 8-K "
                "guidance, filed segments and operating metrics, caller "
                "transcripts and caller rows, cited and ordered by "
                "release order with segment-revenue exposure when "
                "mapped. Comparison groups share one metric, unit and "
                "definition; unlike definitions never merge. No "
                "read-through conclusion is computed.",
            )
        if name == "unit-economics":
            from onefinance.core.unit_economics import (
                Assumption,
                CohortResult,
                ConcentrationRisk,
                Disclosed,
                Economics,
                SensitivityTable,
                UnitEconomicsInputs,
            )

            base.update(
                python_method="get_unit_economics",
                mcp_tool="get_unit_economics",
                input_schema=UnitEconomicsInputs.model_json_schema(),
                disclosed_fields=describe(Disclosed)["fields"],
                assumption_fields=describe(Assumption)["fields"],
                economics_fields=describe(Economics)["fields"],
                cohort_fields=describe(CohortResult)["fields"],
                sensitivity_fields=describe(SensitivityTable)["fields"],
                concentration_fields=describe(ConcentrationRisk)["fields"],
                statuses=["ok", "partial", "unavailable"],
                coverage="Disclosed gross margin and S&M from the "
                "latest annual income statement plus filed "
                "retention/ARR evidence; caller cohorts, churn, ARPU, "
                "CAC, customer counts and concentration with source "
                "and definition preserved. CAC payback, LTV and "
                "LTV/CAC on a monthly grid with churn/margin and "
                "CAC/ARPU sensitivity. Blended is never labeled "
                "cohort; concentration is flagged, not adjusted.",
            )
        if name == "proxy-governance":
            from onefinance.core.proxy_governance import (
                BoardIndependence,
                CompensationIncentives,
                Director,
                Leadership,
                ProxyInputs,
                RelatedParty,
                Stake,
            )

            base.update(
                python_method="get_proxy_governance",
                mcp_tool="get_proxy_governance",
                input_schema=ProxyInputs.model_json_schema(),
                leadership_fields=describe(Leadership)["fields"],
                director_fields=describe(Director)["fields"],
                independence_fields=describe(BoardIndependence)["fields"],
                compensation_fields=describe(CompensationIncentives)["fields"],
                stake_fields=describe(Stake)["fields"],
                related_party_fields=describe(RelatedParty)["fields"],
                statuses=["ok", "partial", "unavailable"],
                coverage="Latest DEF 14A (bounded submissions search, "
                "accession and filing date cited): leadership and "
                "CEO/Chair separation, named executives, director "
                "tenure/age, board independence in the proxy's own "
                "wording, pay-versus-performance, incentive mix, "
                "clawback/hedging policies, insider and 5% stakes, "
                "related-party disclosures with spans. Unstated fields "
                "stay null with a reason; caller supplements separate.",
            )
        if name == "ownership-changes":
            from onefinance.core.ownership_changes import (
                BeneficialFiling,
                OwnershipInputs,
                QuarterSummary,
            )
            from onefinance.core.ownership_changes import Change as OwnershipChange
            from onefinance.core.ownership_changes import Coverage as OwnershipCoverage
            from onefinance.core.ownership_changes import Position as OwnershipPosition

            base.update(
                python_method="get_ownership_changes",
                mcp_tool="get_ownership_changes",
                input_schema=OwnershipInputs.model_json_schema(),
                quarter_fields=describe(QuarterSummary)["fields"],
                position_fields=describe(OwnershipPosition)["fields"],
                change_fields=describe(OwnershipChange)["fields"],
                beneficial_fields=describe(BeneficialFiling)["fields"],
                coverage_fields=describe(OwnershipCoverage)["fields"],
                change_kinds=["entry", "exit", "increase", "decrease", "unchanged"],
                statuses=["ok", "partial", "unavailable"],
                coverage="Manager 13F-HR/A quarters from EDGAR "
                "submissions (bounded max_filings/archives, amendments "
                "resolved, holding vs filing dates separate, value "
                "unit/share type/put-call/discretion/voting kept) with "
                "concentration and entry/exit changes; issuer Schedule "
                "13D/13G timeline separately; optional CUSIP full-text "
                "13F sample with total hits and sampled managers "
                "disclosed. Caller rows stay labeled caller.",
            )
        if name == "short-positioning":
            from onefinance.core.short_positioning import Coverage as ShortCoverage
            from onefinance.core.short_positioning import (
                ShortPositioningInputs,
                TrendRow,
            )

            base.update(
                python_method="get_short_positioning",
                mcp_tool="get_short_positioning",
                input_schema=ShortPositioningInputs.model_json_schema(),
                row_fields=describe(TrendRow)["fields"],
                coverage_fields=describe(ShortCoverage)["fields"],
                statuses=["ok", "partial", "unavailable"],
                coverage="Settlement-dated short interest: Nasdaq public "
                "table (Nasdaq-listed, ~25 settlements) or Yahoo "
                "current/prior snapshot, caller rows labeled; FINRA "
                "files need its credentialed API and are not fetched. "
                "Publication is the Rule 4560 scheduled estimate (7th "
                "session) unless caller-stated; as_of is point-in-time. "
                "Float is caller point-in-time or implied from Yahoo "
                "short % and labeled; borrow fees null pending source.",
            )
        if name == "accounting-events":
            from onefinance.core.accounting_events import (
                AccountingInputs,
                Event,
            )
            from onefinance.core.accounting_events import Coverage as AccountingCoverage

            base.update(
                python_method="get_accounting_events",
                mcp_tool="get_accounting_events",
                input_schema=AccountingInputs.model_json_schema(),
                event_fields=describe(Event)["fields"],
                coverage_fields=describe(AccountingCoverage)["fields"],
                event_kinds=[
                    "auditor_change",
                    "nonreliance",
                    "management_transition",
                    "amendment",
                    "material_weakness",
                    "related_party_change",
                ],
                statuses=["ok", "partial", "unavailable"],
                coverage="EDGAR submissions (bounded archives) for "
                "8-K/10-K/10-Q/DEF 14A and amendments; auditor change "
                "(4.01), nonreliance (4.02) and management transition "
                "(5.02) from item codes with excerpts inside the "
                "max_documents bound; material-weakness and "
                "related-party states are the filings' own wording. "
                "Conclusion always null; caller supplements separate.",
            )
        if name == "theme-exposure":
            from onefinance.core.theme_exposure import Coverage as ThemeCoverage
            from onefinance.core.theme_exposure import (
                MarketSizeRow,
                ThemeExposureInputs,
                ThemeRow,
            )

            base.update(
                python_method="get_theme_exposure",
                mcp_tool="get_theme_exposure",
                input_schema=ThemeExposureInputs.model_json_schema(),
                theme_fields=describe(ThemeRow)["fields"],
                market_size_fields=describe(MarketSizeRow)["fields"],
                coverage_fields=describe(ThemeCoverage)["fields"],
                evidence_grades=[
                    "documented_dollar",
                    "text_mention_only",
                    "no_evidence",
                ],
                implied_statuses=["aligned", "partial", "unavailable"],
                statuses=["ok", "partial", "unavailable"],
                coverage="Caller-sourced market size/growth preserved "
                "verbatim, conflicts side by side, never merged; filed "
                "segment/geography revenue and customer concentration "
                "are documented dollars, keyword hits are text mentions "
                "with null amount/percent. Implied share of market only "
                "when year, geography, definition comparability and "
                "unit align. Relationships caller-supplied, checked "
                "for a filing mention, never inferred.",
            )
        if name == "special-situations":
            from onefinance.core.special_situations import Coverage as SpecialCoverage
            from onefinance.core.special_situations import (
                Event as SpecialEvent,
            )
            from onefinance.core.special_situations import (
                SpecialSituationsInputs,
            )

            base.update(
                python_method="get_special_situations",
                mcp_tool="get_special_situations",
                input_schema=SpecialSituationsInputs.model_json_schema(),
                event_fields=describe(SpecialEvent)["fields"],
                coverage_fields=describe(SpecialCoverage)["fields"],
                event_kinds=[
                    "spin_off",
                    "lockup_expiry",
                    "shareholder_vote",
                    "investor_day",
                    "conference",
                    "regulatory_decision",
                    "restructuring",
                ],
                date_statuses=["actual_terms", "labeled_estimate", "unknown_date"],
                statuses=["ok", "partial", "unavailable"],
                coverage="EDGAR 8-K, 10-12B, DEF 14A/DEFA14A and "
                "S-1/424B4 documents inside the max_documents bound; "
                "spin-off distribution terms, lockup terms and shares "
                "locked, meeting date and proposals, investor "
                "day/conference announcements, PDUFA dates and Item "
                "2.05 restructuring charges. Every date is actual "
                "terms or a labeled estimate; announced_date is "
                "separate and as_of is point-in-time. Caller events "
                "need terms or an estimate_basis for any date.",
            )
        if name == "credit-cost":
            from onefinance.core.credit_cost import (
                AccountingCostRow,
                BondTradeRow,
                CreditInputs,
                IndexProxy,
                RatingEvent,
            )
            from onefinance.core.credit_cost import Coverage as CreditCoverage

            base.update(
                python_method="get_credit_debt_cost",
                mcp_tool="get_credit_debt_cost",
                input_schema=CreditInputs.model_json_schema(),
                index_proxy_fields=describe(IndexProxy)["fields"],
                bond_trade_fields=describe(BondTradeRow)["fields"],
                accounting_cost_fields=describe(AccountingCostRow)["fields"],
                rating_event_fields=describe(RatingEvent)["fields"],
                coverage_fields=describe(CreditCoverage)["fields"],
                buckets=["AAA", "AA", "A", "BBB", "IG", "BB", "B", "CCC", "HY"],
                statuses=["ok", "partial", "unavailable"],
                coverage="ICE BofA index OAS/effective yields via FRED "
                "(copyrighted source, ICE attribution) are index proxies, "
                "never issuer yields; issuer_market_yield_pct is null "
                "without caller bond trades. Accounting cost is interest "
                "expense over average filed debt with debt basis stated. "
                "Ratings keep agency/scale/outlook as worded in bounded "
                "EDGAR documents; caller ratings/trades preserved "
                "separately; spreads need a same-tenor Treasury yield.",
            )
        if name == "deal-events":
            from onefinance.core.deal_events import (
                Consideration,
                Deal,
                DealInputs,
                DealStep,
            )
            from onefinance.core.deal_events import Coverage as DealCoverage

            base.update(
                python_method="get_public_deal_events",
                mcp_tool="get_public_deal_events",
                input_schema=DealInputs.model_json_schema(),
                deal_fields=describe(Deal)["fields"],
                step_fields=describe(DealStep)["fields"],
                consideration_fields=describe(Consideration)["fields"],
                coverage_fields=describe(DealCoverage)["fields"],
                step_kinds=[
                    "announced",
                    "amended",
                    "proxy_filed",
                    "tender_offer",
                    "communication",
                    "update",
                    "closed",
                    "terminated",
                ],
                statuses=["ok", "partial", "unavailable"],
                coverage="EDGAR 8-K (1.01/1.02/2.01/8.01), DEFM14A, "
                "SC TO-T/SC 14D9 and 425 documents inside the "
                "max_documents bound, grouped by counterparty. Roles, "
                "consideration, conditions and termination terms only "
                "as stated, cited by accession/excerpt; nulls carry "
                "missing_reasons. Total value never computed from "
                "per-share terms; status from latest decisive filing.",
            )
        if name == "precedent-transactions":
            from onefinance.core.precedent_transactions import (
                Component,
                DealRow,
                MetricStats,
                PrecedentInputs,
                SamplingBias,
            )
            from onefinance.core.precedent_transactions import (
                Coverage as PrecedentCoverage,
            )

            base.update(
                python_method="get_precedent_transactions",
                mcp_tool="get_precedent_transactions",
                input_schema=PrecedentInputs.model_json_schema(),
                deal_fields=describe(DealRow)["fields"],
                component_fields=describe(Component)["fields"],
                summary_fields=describe(MetricStats)["fields"],
                sampling_bias_fields=describe(SamplingBias)["fields"],
                coverage_fields=describe(PrecedentCoverage)["fields"],
                statuses=["ok", "partial", "unavailable"],
                coverage="Caller deal terms joined with unaffected "
                "price (close N sessions before announcement, "
                "announcement session excluded), premium vs "
                "unaffected and close-weighted VWAP proxy, and "
                "point-in-time LTM revenue/EBITDA/EPS filed before "
                "announcement (ticker or target_cik for delisted "
                "targets). Equity value/EV components keep "
                "basis/source/date, null when missing, never "
                "estimated; private targets list "
                "missing_private_terms. Summary median/quartiles "
                "over complete rows only with n; sampling_bias "
                "discloses partial-set and survivorship warnings.",
            )
        if name == "buyer-candidates":
            from onefinance.core.buyer_candidates import (
                AcquisitionRecord,
                BuyerInputs,
                CandidateRow,
                ComponentScore,
                TargetProfile,
            )
            from onefinance.core.buyer_candidates import (
                Coverage as BuyerCoverage,
            )

            base.update(
                python_method="get_buyer_candidates",
                mcp_tool="get_buyer_candidates",
                input_schema=BuyerInputs.model_json_schema(),
                candidate_fields=describe(CandidateRow)["fields"],
                component_fields=describe(ComponentScore)["fields"],
                acquisition_record_fields=describe(AcquisitionRecord)["fields"],
                target_fields=describe(TargetProfile)["fields"],
                coverage_fields=describe(BuyerCoverage)["fields"],
                candidate_sources=[
                    "disclosed_peer",
                    "adjacent",
                    "caller",
                    "provider_peer",
                ],
                statuses=["ok", "partial", "unavailable"],
                coverage="Caller-declared disclosed peers and "
                "adjacent companies (provider peers when served) "
                "scored separately on sector fit, balance-sheet "
                "capacity (cash plus leverage headroom at stated "
                "max leverage vs deal-size assumption) and "
                "verified prior acquisitions (caller records plus "
                "cited deal filings). Missing components null, "
                "never zero; no record found is unverified. "
                "Composite renormalises caller weights with "
                "completeness, reasons and missing factors; never "
                "a should-acquire conclusion.",
            )
        if name == "merger-analysis":
            from onefinance.core.merger_analysis import (
                Alignment,
                MergerInputs,
                MoneyRow,
                PartyRow,
                ProForma,
                SensitivityCell,
                SourcesUses,
            )

            base.update(
                python_method="get_merger_analysis",
                mcp_tool="get_merger_analysis",
                input_schema=MergerInputs.model_json_schema(),
                party_fields=describe(PartyRow)["fields"],
                alignment_fields=describe(Alignment)["fields"],
                sources_uses_fields=describe(SourcesUses)["fields"],
                money_row_fields=describe(MoneyRow)["fields"],
                pro_forma_fields=describe(ProForma)["fields"],
                sensitivity_fields=describe(SensitivityCell)["fields"],
                bases=["ltm", "annual", "ntm", "caller"],
                statuses=["ok", "partial", "unavailable"],
                coverage="Buyer/target earnings aligned on a stated "
                "basis (LTM filed, annual, caller NTM/overrides); "
                "period ends over 45 days apart are partial. Caller "
                "premium/offer, cash/stock/debt mix, debt rate, "
                "fees, refinanced/assumed debt, tax and synergies "
                "with phase-in give balanced sources & uses, pro "
                "forma EPS accretion/dilution, break-even synergies "
                "and premium x synergy / mix sensitivities. Missing "
                "inputs null, never zero-filled; illustrative terms "
                "labelled; no deal recommendation.",
            )
        if name == "lbo-scenarios":
            from onefinance.core.lbo_scenarios import (
                ExitBlock,
                LboInputs,
                TrancheYear,
                WaterfallRow,
                YearRow,
            )
            from onefinance.core.lbo_scenarios import MoneyRow as LboMoneyRow
            from onefinance.core.lbo_scenarios import (
                Reconciliation as LboReconciliation,
            )
            from onefinance.core.lbo_scenarios import (
                SensitivityCell as LboSensitivityCell,
            )
            from onefinance.core.lbo_scenarios import SourcesUses as LboSourcesUses

            base.update(
                python_method="get_lbo_scenarios",
                mcp_tool="get_lbo_scenarios",
                input_schema=LboInputs.model_json_schema(),
                sources_uses_fields=describe(LboSourcesUses)["fields"],
                money_row_fields=describe(LboMoneyRow)["fields"],
                schedule_fields=describe(YearRow)["fields"],
                tranche_year_fields=describe(TrancheYear)["fields"],
                exit_fields=describe(ExitBlock)["fields"],
                waterfall_fields=describe(WaterfallRow)["fields"],
                sensitivity_fields=describe(LboSensitivityCell)["fields"],
                reconciliation_fields=describe(LboReconciliation)["fields"],
                statuses=["ok", "partial", "unavailable"],
                coverage="Caller entry EV/multiple, debt tranches "
                "(amount or leverage x EBITDA, rate, PIK, "
                "amortisation, maturity), cash-flow build or caller "
                "levered FCF, sweep, fees, rollover/management "
                "equity and exit multiple give sources & uses, a "
                "debt schedule with coverage/DSCR/leverage, exit "
                "waterfall, sponsor IRR/MOIC, entry x exit and "
                "growth x exit sensitivities and reconciliation. "
                "Negative cash/unpayable maturity is infeasible "
                "partial; optional symbol supplies LTM EBITDA; no "
                "investment conclusion.",
            )
        if name == "bond-relative-value":
            from onefinance.core.bond import (
                BenchmarkCurve,
                BondInputs,
                CallAnalysis,
                CashFlow,
                KeyRateExposure,
                ShockResult,
            )

            base.update(
                python_method="get_bond_relative_value",
                mcp_tool="get_bond_relative_value",
                input_schema=BondInputs.model_json_schema(),
                cash_flow_fields=describe(CashFlow)["fields"],
                benchmark_fields=describe(BenchmarkCurve)["fields"],
                shock_fields=describe(ShockResult)["fields"],
                key_rate_fields=describe(KeyRateExposure)["fields"],
                call_fields=describe(CallAnalysis)["fields"],
                statuses=["ok", "partial"],
                coverage="Caller bond terms (identifier format/check-digit "
                "resolution only, coupon/frequency/maturity/day count/call "
                "schedule with source preserved) or an explicitly constructed "
                "semiannual Treasury par reference bond. Cash-flow schedule, "
                "clean/dirty prices solving both ways, accrued under 30/360, "
                "ACT/ACT, ACT/360 or ACT/365, Macaulay/modified/effective "
                "duration, convexity, DV01 and key-rate DV01, G-spread "
                "against the interpolated Treasury par curve (source/date "
                "stated, not a Z-spread/OAS), parallel and key-rate shocks "
                "by full repricing, yield-to-call/worst for a complete call "
                "schedule; OAS disclosed as not computed. Caller terms are "
                "not sent to providers or cached in the shared layer; no "
                "investment conclusion.",
            )
        if name == "fixed-income-portfolio":
            from onefinance.core.bond_portfolio import (
                BenchmarkDifferences,
                HoldingRow,
                KeyRateExposureRow,
                LadderBucket,
                MixBucket,
                PortfolioInputs,
                StressResult,
            )

            base.update(
                python_method="get_fixed_income_portfolio",
                mcp_tool="get_fixed_income_portfolio",
                input_schema=PortfolioInputs.model_json_schema(),
                holding_fields=describe(HoldingRow)["fields"],
                ladder_fields=describe(LadderBucket)["fields"],
                mix_fields=describe(MixBucket)["fields"],
                key_rate_fields=describe(KeyRateExposureRow)["fields"],
                benchmark_difference_fields=describe(BenchmarkDifferences)["fields"],
                stress_fields=describe(StressResult)["fields"],
                statuses=["ok", "partial"],
                coverage="Caller holdings (bond terms plus par amount, market "
                "value or weight) priced by the bond engine: annual/quarterly "
                "cash-flow ladder, rating-bucket/sector/maturity credit mix, "
                "key-rate DV01 exposure, market-value-weighted duration, "
                "convexity, yield and spread, benchmark differences against a "
                "caller benchmark portfolio or a labelled Treasury par-bond "
                "proxy, and stress P&L by full repricing under parallel, "
                "key-rate and spread-widening scenarios. Coverage by "
                "portfolio weight with unpriced holdings listed, never "
                "renormalised; caller holdings are not sent to providers or "
                "cached in the shared layer; no investment conclusion.",
            )
        if name == "swap-curve":
            from onefinance.core.swap_curve import (
                CurveSourceInfo,
                ForwardRow,
                PillarRow,
                SwapCurveInputs,
            )

            base.update(
                python_method="get_swap_curve",
                mcp_tool="get_swap_curve",
                input_schema=SwapCurveInputs.model_json_schema(),
                curve_fields=describe(CurveSourceInfo)["fields"],
                pillar_fields=describe(PillarRow)["fields"],
                forward_fields=describe(ForwardRow)["fields"],
                statuses=["ok", "partial"],
                coverage="Caller par swap curve with source/date/licensing "
                "preserved (supplements labelled by origin), or the "
                "discontinued FRED ICE DSWP history (ended 2016-10-28, "
                "never current); no free live swap curve is connected. "
                "Single-curve bootstrap, log-linear discount factors, no "
                "extrapolation beyond sourced pillars; forward par swaps, "
                "Treasury swap spreads only on matched dates, "
                "receive-fixed carry under a stated floating assumption "
                "(caller or date-matched overnight SOFR), unchanged-curve "
                "roll-down, annuity DV01, explicit fixed/floating "
                "conventions. Caller points are not sent to providers or "
                "cached in the shared layer; no investment conclusion.",
            )
        if name == "bond-futures-basis":
            from onefinance.core.bond_futures_basis import (
                BasketRow,
                BondFuturesInputs,
                FuturesInfo,
                HistoryRowOut,
            )

            base.update(
                python_method="get_bond_futures_basis",
                mcp_tool="get_bond_futures_basis",
                input_schema=BondFuturesInputs.model_json_schema(),
                futures_fields=describe(FuturesInfo)["fields"],
                basket_fields=describe(BasketRow)["fields"],
                history_fields=describe(HistoryRowOut)["fields"],
                statuses=["ok", "partial"],
                coverage="Caller delivery basket (bond terms priced by the "
                "bond engine, conversion factors with source preserved, "
                "never invented; labelled 6%-yield formula approximation "
                "only when selected, not the official CME factor). "
                "Futures price caller-supplied or fetched delayed "
                "continuous ZN=F/ZB=F with timestamp/underlying stated. "
                "Gross basis per 100 face always; net basis and implied "
                "repo only with a sourced repo rate (carry = coupon "
                "income to delivery minus ACT/360 financing), otherwise "
                "null with reason and CTD is a provisional lowest-gross "
                "ranking. Caller history gives basis history and CTD "
                "switches with factors held constant; delivery option "
                "disclosed, not modelled. Caller data is not sent to "
                "providers or cached in the shared layer; no investment "
                "conclusion.",
            )
        if name == "fx-carry":
            from onefinance.core.fx_carry import FxCarryInputs, RateQuote, SpotQuote

            base.update(
                python_method="get_fx_carry",
                mcp_tool="get_fx_carry",
                input_schema=FxCarryInputs.model_json_schema(),
                spot_fields=describe(SpotQuote)["fields"],
                rate_fields=describe(RateQuote)["fields"],
                statuses=["ok", "partial"],
                coverage="Official H.10 noon buying fixing via FRED DEX "
                "(fixing date/coverage, publication date null) separate "
                "from Yahoo market close; crosses derived from USD legs. "
                "Caller forward points/rate with source, else CIP-implied "
                "forward labelled implied with CIP deviation for caller "
                "forwards. Tenor-bucketed FRED short rates, discontinued "
                "series rejected, tenor mismatch disclosed. Unhedged "
                "carry = differential + spot scenarios; hedged locks "
                "forward premium. Option vol caller-only, else realized "
                "fixing vol. Convention explicit, inverted caller spot "
                "rejected; no investment conclusion.",
            )
        if name == "event-expectations":
            from onefinance.core.event_expectations import (
                ContractExpectation,
                EventExpectationsInputs,
            )

            base.update(
                python_method="get_event_expectations",
                mcp_tool="get_event_expectations",
                input_schema=EventExpectationsInputs.model_json_schema(),
                contract_fields=describe(ContractExpectation)["fields"],
                statuses=["ok", "partial"],
                coverage="Caller-authorized event-contract rows only "
                "(required source/license, verbatim resolution terms, "
                "observation time, bid/ask/last, liquidity null when "
                "unsupplied); no prediction-market feed connected or "
                "scraped. Market-implied odds labelled as such; vig "
                "only for caller-declared mutually exclusive groups. "
                "Quotes after the as_of cutoff excluded/counted with "
                "prices withheld; stale flagged. R066 matching needs "
                "same date plus symbol/name overlap; unmatched listed.",
            )
        if name == "funding-history":
            from onefinance.core.funding_history import (
                FundingHistoryInputs,
                FundingRound,
            )

            base.update(
                python_method="get_funding_history",
                mcp_tool="get_funding_history",
                input_schema=FundingHistoryInputs.model_json_schema(),
                round_fields=describe(FundingRound)["fields"],
                statuses=["ok", "partial"],
                coverage="Caller-authorized round rows only "
                "(required source/license; no funding database "
                "connected or scraped); verbatim investor/recipient "
                "roles, round type and terms, valuation pre/post "
                "basis, unknowns null. Dedup by dedup_key or "
                "recipient+date+round_type, conflicts side by side "
                "never averaged. Cumulative raised per currency over "
                "complete rounds; coverage gaps explicit. Optional "
                "Form D CIKs list EDGAR exemption notices separately, "
                "not as rounds.",
            )
        if name == "private-benchmark":
            from onefinance.core.private_benchmark import (
                AccountingFlag,
                BudgetVarianceRow,
                CovenantRow,
                ImpliedValuationRow,
                KpiRow,
                PrivateBenchmarkInputs,
            )

            base.update(
                python_method="get_private_benchmark",
                mcp_tool="get_private_benchmark",
                input_schema=PrivateBenchmarkInputs.model_json_schema(),
                accounting_flag_fields=describe(AccountingFlag)["fields"],
                budget_variance_fields=describe(BudgetVarianceRow)["fields"],
                covenant_fields=describe(CovenantRow)["fields"],
                kpi_fields=describe(KpiRow)["fields"],
                implied_valuation_fields=describe(ImpliedValuationRow)["fields"],
                statuses=["ok", "partial", "unavailable"],
                coverage="Caller private statements/KPIs/budget mapped "
                "to same-basis public-peer growth, margins, cash "
                "conversion, leverage and coverage (median/quartiles "
                "with n); EV multiples only from a caller valuation "
                "with as-of date, implied EV at peer medians labelled "
                "a reference. Accounting differences flagged (SBC, "
                "capitalized costs, non-recurring, related-party, "
                "fiscal misalignment), budget variance only on exact "
                "period match, covenant headroom with waiver/step-up "
                "exclusions, missing inputs listed never zero-filled. "
                "Private data is not sent to providers or cached in "
                "the shared layer; no investment conclusion.",
            )
        if name == "article-detail":
            from onefinance.core.article_detail import (
                PROVIDER_FEEDS,
                ArticleVersion,
                CallerFeedInputs,
                FeedArticleRow,
            )

            base.update(
                python_method="get_article_detail",
                mcp_tool="get_article_detail",
                input_schema=CallerFeedInputs.model_json_schema(),
                article_fields=describe(FeedArticleRow)["fields"],
                version_fields=describe(ArticleVersion)["fields"],
                provider_feeds=list(PROVIDER_FEEDS),
                statuses=[
                    "resolved_versioned",
                    "resolved_without_revisions",
                    "metadata_only_revisions_unavailable",
                    "not_found_in_feed",
                    "feed_unavailable",
                ],
                coverage="Feed-native article IDs resolve only within "
                "their own feed; cross-feed IDs and R123 article IDs "
                "are rejected and R123 caller extracts stay separate. "
                "No current provider has a licensed detail endpoint "
                "(Massive/Finnhub/Alpha Vantage/FMP/Nasdaq/Yahoo news "
                "are list/summary), so provider feeds return metadata "
                "flagged revisions_unavailable_from_publisher with "
                "license terms unavailable. Caller-authorized feed "
                "rows (source and license required) carry versioned "
                "evidence with revision, published/updated timestamps "
                "and publisher.",
            )
        if name == "social":
            from onefinance.core.social import SocialDay, SocialInput, ToneScore

            base.update(
                python_method="get_social_discussion",
                mcp_tool="get_social_discussion",
                input_schema=SocialInput.model_json_schema(),
                daily_fields=describe(SocialDay)["fields"],
                score_fields=describe(ToneScore)["fields"],
                coverage="Caller-supplied UTC sample. Missing days have unknown activity.",
            )
        if name == "portfolio":
            from onefinance.core import portfolio as p

            base.update(
                python_method="get_portfolio_performance",
                mcp_tool="get_portfolio_performance",
                input_schema=p.PortfolioInput.model_json_schema(),
                holding_fields=describe(p.HoldingResult)["fields"],
                performance_fields=describe(PerformanceRow)["fields"],
                money_weighted_fields=describe(p.MoneyWeighted)["fields"],
                concentration_fields=describe(p.WeightConcentration)["fields"],
                risk_fields=describe(p.RiskAttribution)["fields"],
                attribution_fields=describe(p.Attribution)["fields"],
                group_fields=describe(p.GroupEffect)["fields"],
            )
        if name == "futures":
            from onefinance.core import futures as f

            base.update(
                python_method="get_futures_reference",
                mcp_tool="get_futures_reference",
                input_schema=f.FuturesInput.model_json_schema(),
                contract_fields=describe(f.ContractResult)["fields"],
                spec_fields=describe(f.SpecView)["fields"],
                basis_fields=describe(f.Basis)["fields"],
                compatibility_fields=describe(f.Compatibility)["fields"],
                adjustment_methods=["none", "backward", "forward", "ratio", "unknown"],
                coverage=(
                    "Provider quote facts plus caller-supplied spec and roll "
                    "terms; unsupplied spec fields are null, never inferred."
                ),
            )
        if name == "fund-lookthrough":
            from onefinance.core import fund_lookthrough as fl

            base.update(
                python_method="get_fund_lookthrough",
                mcp_tool="get_fund_lookthrough",
                input_schema=fl.LookthroughInput.model_json_schema(),
                fund_fields=describe(fl.FundResult)["fields"],
                overlap_fields=describe(fl.Overlap)["fields"],
                concentration_fields=describe(fl.Concentration)["fields"],
                issuer_fields=describe(fl.IssuerRow)["fields"],
                sector_fields=describe(fl.SectorSummary)["fields"],
                coverage=(
                    "Provider top positions (Yahoo, undated) or dated caller "
                    "constituents; residual weight is unobserved and never "
                    "renormalized, overlap min basis is a lower bound."
                ),
            )
        if name == "macro-series":
            from onefinance.core import macro_series as ms

            base.update(
                python_method="get_macro_series",
                mcp_tool="get_macro_series",
                observation_fields=describe(ms.MacroObservation)["fields"],
                transforms=list(ms.TRANSFORMS),
                catalog_codes=[entry.code for entry in ms.CATALOG],
                coverage=(
                    "FRED/ALFRED keyless CSV; vintage_date reads values as "
                    "known then. Catalog carries unit, frequency, seasonal "
                    "adjustment and per-series licensing; ISM is "
                    "unavailable for licensing."
                ),
            )
        if name == "macro-search":
            from onefinance.core import macro_series as ms

            base.update(
                python_method="search_macro_series",
                mcp_tool="search_macro_series",
                match_fields=describe(ms.MacroSearchMatch)["fields"],
                catalog_codes=[entry.code for entry in ms.CATALOG],
                coverage="Ambiguous matches are listed, never auto-picked.",
            )
        if name == "allocation":
            from onefinance.core import portfolio_allocation as a

            base.update(
                python_method="get_portfolio_allocation",
                mcp_tool="get_portfolio_allocation",
                input_schema=a.AllocationInput.model_json_schema(),
                scenario_fields=describe(a.Scenario)["fields"],
                weight_fields=describe(a.ScenarioWeight)["fields"],
                realized_fields=describe(a.Realized)["fields"],
                frontier_fields=describe(a.FrontierPoint)["fields"],
                scenarios=[
                    "current",
                    "minimum_variance",
                    "risk_parity",
                    "maximum_sharpe",
                ],
                coverage=(
                    "In-sample estimates from one shared return history; "
                    "realized holdout performance reported separately. "
                    "Infeasible bounds return conflicts, not a solution."
                ),
            )
        if name == "risk":
            from onefinance.core.trade_plan import Entry, ExitScenario, Fill, Target, TradePlan

            base.update(
                trade_fields=describe(TradePlan)["fields"],
                entry_fields=describe(Entry)["fields"],
                target_fields=describe(Target)["fields"],
                fill_fields=describe(Fill)["fields"],
                exit_fields=describe(ExitScenario)["fields"],
                python_method="get_risk_scenarios",
                mcp_tool="get_risk_scenarios",
                input_fields=describe(RiskInput)["fields"],
                position_fields=describe(Position)["fields"],
                shock_fields=describe(Shock)["fields"],
                scenario_fields=describe(Stress)["fields"],
                contribution_fields=describe(Contribution)["fields"],
                factors=["equity_pct", "rates_bp", "fx_pct", "volatility_pp"],
            )
        if name == "snapshot":
            from onefinance.core.snapshot_research import SECTIONS
            from onefinance.core.target_history import TargetCoverage
            from onefinance.core.thesis import Assessment, Expectation, Plan

            base["quote_fields"] = describe(m.Quote)["fields"]
            base["indicator_fields"] = describe(TechnicalIndicators)["fields"]
            base["thesis_input_fields"] = describe(Plan)["fields"]
            base["thesis_rule_fields"] = describe(Expectation)["fields"]
            base["thesis_check_fields"] = describe(Assessment)["fields"]

            base["research_sections"] = {k: describe(v)["fields"] for k, v in SECTIONS.items()}
            base["target_coverage_fields"] = describe(TargetCoverage)["fields"]
            base["evidence_fields"] = describe(SnapshotEvidence)["fields"]
            base["observation_fields"] = describe(SnapshotObservation)["fields"]
            base["prospectus_coverage_fields"] = describe(m.ProspectusCoverage)["fields"]
            base["prospectus_citation_fields"] = describe(m.StatementCitation)["fields"]
            base["prospectus_cell_fields"] = describe(m.StatementCell)["fields"]
            base["claim_fields"] = describe(Claim)["fields"]
            base["check_fields"] = describe(ClaimCheck)["fields"]
        if name == "identity":
            base["row_fields"] = describe(Listing)["fields"]
        if name in {"reconciliations", "adjustments"}:
            from onefinance.core.adjustments import Disclosure

            base["disclosure_fields"] = describe(Disclosure)["fields"]
        if name == "adjustments":
            base["period_fields"] = describe(AdjustmentPeriod)["fields"]
            base["repeated_adjustment_fields"] = describe(RepeatedAdjustment)["fields"]
            base["release_fields"] = describe(IssuerBridge)["fields"]
            base["guidance_fields"] = describe(GuidanceHistory)["fields"]
        if name == "trends":
            from onefinance.core.allocation import AllocationPeriod
            from onefinance.core.allocation_shares import ShareBasis, ShareReconciliation
            from onefinance.core.borrowing_notes import (
                BorrowingNoteEvidence,
                LeaseLiabilityEvidence,
            )
            from onefinance.core.earnings_quality import (
                Bridge,
                EarningsQuality,
                QualityPeriod,
                QuarterRun,
            )
            from onefinance.core.filing_cash_adjustments import FILING_CASH_EFFECTS
            from onefinance.core.roic_debt import DebtBalanceEvidence, RoicDebtEvidence

            base["roic_debt_fields"] = describe(RoicDebtEvidence)["fields"]
            base["debt_balance_fields"] = describe(DebtBalanceEvidence)["fields"]
            base["borrowing_note_fields"] = describe(BorrowingNoteEvidence)["fields"]
            base["lease_liability_fields"] = describe(LeaseLiabilityEvidence)["fields"]
            base["period_fields"] = describe(TrendPeriod)["fields"]
            base["quality_fields"] = describe(EarningsQuality)["fields"]
            base["filing_cash_adjustments"] = list(FILING_CASH_EFFECTS)
            base["allocation_fields"] = describe(AllocationPeriod)["fields"]
            base["share_basis_fields"] = describe(ShareBasis)["fields"]
            base["share_reconciliation_fields"] = describe(ShareReconciliation)["fields"]
            base["quality_period_fields"] = describe(QualityPeriod)["fields"]
            base["bridge_fields"] = describe(Bridge)["fields"]
            base["quarter_run_fields"] = describe(QuarterRun)["fields"]
        if name == "dcf-model":
            base["projection_fields"] = describe(Projection)["fields"]
            base["sensitivity_fields"] = describe(Sensitivity)["fields"]
        if name == "ntm":
            base["metric_fields"] = describe(FourQuarterMetric)["fields"]
        if name == "revisions":
            base["revision_fields"] = describe(Revision)["fields"]
            base["change_fields"] = describe(Change)["fields"]
            base["snapshot_fields"] = describe(EstimateSnapshot)["fields"]
        if name == "news":
            from onefinance.core.news_evidence import ArticleExtract

            base["article_evidence"] = dict(
                input_schema=ArticleExtract.model_json_schema(),
                status_values=["metadata_only", "caller_extract", "not_found_in_feed"],
                metadata_path="metadata.article_evidence",
            )
            base["archive_window_fields"] = describe(m.NewsWindow)["fields"]
            base["archive"] = (
                "metadata.archive includes windows, request_limit, requests, unobserved_dates, "
                "unresolved_until, boundary_duplicates and revisions. Counts refer to articles."
            )
            base["topic_fields"] = describe(m.NewsTopic)["fields"]
            base["ticker_sentiment_fields"] = describe(m.TickerSentiment)["fields"]
            base["pagination"] = (
                "Repeat filters with --cursor metadata.next_cursor. History may be incomplete."
            )
        if name == "earnings-preview":
            from onefinance.options.atm import MAX_DISTANCE_PCT, MAX_SPREAD_PCT, LegMarket

            base["leg_fields"] = describe(LegMarket)["fields"]
            base["atm_max_distance_pct"] = MAX_DISTANCE_PCT
            base["leg_max_spread_pct"] = MAX_SPREAD_PCT
            base["quarter_fields"] = describe(QuarterPrint)["fields"]
            base["event_risk_fields"] = describe(EventRisk)["fields"]
        if name == "earnings-review":
            base["item_fields"] = describe(Reading)["fields"]
            base["comparison_fields"] = describe(Variance)["fields"]
        if name == "reactions":
            base["event_fields"] = describe(Reaction)["fields"]
            base["window_fields"] = describe(Window)["fields"]
        if name == "model-diff":
            base["change_fields"] = describe(ModelChange)["fields"]
            base["cell_fields"] = describe(ModelCell)["fields"]
        if name == "guidance":
            base["revision_fields"] = describe(GuidanceRevision)["fields"]
            base["release_fields"] = describe(ReleaseRange)["fields"]
            base["residual_fields"] = describe(Residual)["fields"]
        if name == "exhibits":
            base["attachment_fields"] = describe(Attachment)["fields"]
        if name in {"guidance", "adjustments", "release-guidance"}:
            from onefinance.core.guidance import GuidanceCell

            base["candidate_fields"] = describe(Candidate)["fields"]
            base["guidance_cell_fields"] = describe(GuidanceCell)["fields"]
            base["interval_format"] = "LABEL=YYYY-MM-DD/YYYY-MM-DD, separated by commas"
        if name == "filing-diff":
            base["change_fields"] = describe(PassageChange)["fields"]
            base["passage_fields"] = describe(Passage)["fields"]
            base["source_fields"] = describe(SectionSource)["fields"]
        if name == "filings":
            base.update(
                archive_python_method="get_sec_filing_history",
                coverage_fields=describe(m.SecSubmissionsCoverage)["fields"],
                unsearched_range_fields=describe(m.UnsearchedRange)["fields"],
            )
        if name == "insiders":
            from onefinance.core.insider_activity import (
                FormRow,
                InsiderActivity,
                InsiderCluster,
                OwnershipSnapshot,
                OwnershipTransaction,
                ReportingOwner,
            )

            base["activity_shape"] = "dict"
            base["activity_fields"] = describe(InsiderActivity)["fields"]
            base["activity_transaction_fields"] = describe(OwnershipTransaction)["fields"]
            base["row_reference_fields"] = describe(FormRow)["fields"]
            base["owner_fields"] = describe(ReportingOwner)["fields"]
            base["cluster_fields"] = describe(InsiderCluster)["fields"]
            base["ownership_snapshot_fields"] = describe(OwnershipSnapshot)["fields"]
            base["coverage_fields"] = describe(m.SecSubmissionsCoverage)["fields"]
            base["unsearched_range_fields"] = describe(m.UnsearchedRange)["fields"]
        if name == "filing-tables":
            from onefinance.core.debt import (
                ConversionShares,
                DebtFact,
                DebtInstrument,
                DebtPassage,
                DebtReport,
                FacilityExposure,
                ForeignFace,
                GrossExposure,
                Maturity,
                OfferingBalance,
                RateMix,
                ResetReconciliation,
                ResetTerms,
                SwapExposure,
            )
            from onefinance.core.debt_covenants import CovenantScheduleEntry, CovenantTest
            from onefinance.core.metric_prose import (
                MetricCellRef,
                NarrativeValue,
                RecognitionWindow,
            )
            from onefinance.core.operating_metrics import (
                METRICS,
                MetricPassage,
                MetricRow,
                MetricValue,
                OperatingMetric,
            )
            from onefinance.core.segments import SegmentFact, SegmentPeriod

            base["debt_fields"] = describe(DebtReport)["fields"]
            base["debt_fact_fields"] = describe(DebtFact)["fields"]
            base["maturity_fields"] = describe(Maturity)["fields"]
            base["instrument_fields"] = describe(DebtInstrument)["fields"]
            base["rate_mix_fields"] = describe(RateMix)["fields"]
            base["foreign_face_fields"] = describe(ForeignFace)["fields"]
            base["swap_exposure_fields"] = describe(SwapExposure)["fields"]
            base["covenant_test_fields"] = describe(CovenantTest)["fields"]
            base["covenant_schedule_fields"] = describe(CovenantScheduleEntry)["fields"]
            base["gross_exposure_fields"] = describe(GrossExposure)["fields"]
            base["facility_exposure_fields"] = describe(FacilityExposure)["fields"]
            base["reset_reconciliation_fields"] = describe(ResetReconciliation)["fields"]
            base["reset_terms_fields"] = describe(ResetTerms)["fields"]
            base["offering_balance_fields"] = describe(OfferingBalance)["fields"]
            base["conversion_share_fields"] = describe(ConversionShares)["fields"]
            base["debt_passage_fields"] = describe(DebtPassage)["fields"]
            base["metric_keys"] = list(METRICS)
            base["metric_fields"] = describe(OperatingMetric)["fields"]
            base["metric_row_fields"] = describe(MetricRow)["fields"]
            base["metric_value_fields"] = describe(MetricValue)["fields"]
            base["metric_passage_fields"] = describe(MetricPassage)["fields"]
            base["metric_cell_ref_fields"] = describe(MetricCellRef)["fields"]
            base["narrative_value_fields"] = describe(NarrativeValue)["fields"]
            base["recognition_window_fields"] = describe(RecognitionWindow)["fields"]

            base["segment_fields"] = describe(SegmentPeriod)["fields"]
            base["segment_fact_fields"] = describe(SegmentFact)["fields"]
            base["cell_fields"] = describe(TableCell)["fields"]
            base["snippet_fields"] = describe(TextHit)["fields"]
            base["filing_fields"] = describe(FilingSource)["fields"]
        if name == "drivers":
            base["period_fields"] = describe(DriverPeriod)["fields"]
        if name == "shares":
            base["period_fields"] = describe(SharePeriod)["fields"]
        if name == "statement-check":
            base["period_fields"] = describe(PeriodCheck)["fields"]
            base["calendar_link_fields"] = describe(CalendarLink)["fields"]
        if name in {"comps", "comps-replay"}:
            from onefinance.core.manifest import VERSION, Calculation, RunManifest

            base["calculation_version"] = VERSION
            base["manifest_fields"] = describe(RunManifest)["fields"]
            base["calculation_fields"] = describe(Calculation)["fields"]
            base["row_fields"] = describe(PeerRow)["fields"]
            base["statistics_fields"] = describe(PeerStats)["fields"]
            base["research_fields"] = describe(ResearchBatch)["fields"]
            base["research_row_fields"] = describe(ResearchRow)["fields"]
        if name == "research":
            base["row_fields"] = describe(ResearchRow)["fields"]
        if name == "financials":
            base["yfinance_equity"] = {
                "total_equity": "parent stockholders",
                "consolidated_equity": "includes minority interest",
            }
            base["history"] = {
                "provider": "edgar",
                "cutoff": "--as-of YYYY-MM-DD (completed US session, 16:00 ET)",
                "versions": "--vintages includes data[].vintages[FIELD] and citations",
            }
            base["citations"] = {
                "flag": "--citations",
                "path": "data[].citations[FIELD]",
                "fields": describe(m.StatementCitation)["fields"],
                "prospectus_cell": describe(m.StatementCell)["fields"],
                "prospectus_coverage": describe(m.ProspectusCoverage)["fields"],
                "prospectus_basis": (
                    "Month ends or explicit 52/53-week years. "
                    "Check period_days, currency and currency_confirmed."
                ),
                "description": "Source fields, raw values, units, filings and formulas.",
            }
            base["by_statement"] = {
                "income": describe(m.IncomeStatement),
                "balance": describe(m.BalanceSheet),
                "cashflow": describe(m.CashFlow),
            }
        return base
    if name == "options":
        from onefinance.options.strategy import OptionStrategy, StrategyLeg

        return {
            "data_shape": "list",
            "item_type": "date",
            "fields": [],
            "with_legs": {
                "data_shape": "dict",
                **describe(OptionStrategy),
                "leg_fields": describe(StrategyLeg)["fields"],
                "python_method": "get_option_strategy",
            },
            "with_expiration": {"data_shape": "dict", **describe(m.OptionChain)},
            "contract_fields": describe(m.OptionContract)["fields"],
            "greek_model_fields": describe(m.GreekModel)["fields"],
        }
    audit_fields = [f.name for f in fields(AuditEntry)]
    if name == "mcp":
        return {"data_shape": "mcp-stdio", "envelope": False, "fields": []}
    if name == "audit recent":
        return {"data_shape": "list", "fields": audit_fields}
    if name == "audit follow":
        return {"data_shape": "stream", "envelope": False, "fields": audit_fields}
    if name == "audit stats":
        return {
            "data_shape": "dict",
            "envelope": False,
            "fields": list(audit_stats_json(AuditStats(), period_days=1)),
        }
    technical_fields = "symbol as_of bars_used params warnings "
    custom = {
        "watchlist": "name symbols count names",
        "scan": "as_of benchmark ranked results errors diff replay",
        "rank": "as_of errors benchmark results ranked ranked_21_ago",
        "breadth": "as_of errors current previous changes_pp",
        "regime": "as_of errors benchmark ftd breadth rotation universe",
        "market-top": (
            "as_of errors benchmark cohort thresholds components composite "
            "history status limitations"
        ),
        "matrix": "as_of errors benchmark symbols pairs price_basis sources strict",
        "profile": "symbol as_of method bars_used bins poc vah val total_volume "
        + "value_area_pct covered_pct",
        "frames": "symbol as_of frames trend_alignment aligned_patterns",
        "rotation": "as_of errors benchmark results counts",
        "stage": technical_fields
        + (
            "weeks_used stage base_count bases stage_2_maturity phase previous_stage "
            "stage_since weeks_in_stage history matched_transitions transition_stats vcp "
            "transition candidate_phase candidate_weeks weinstein minervini relative_strength"
        ),
        "patterns": technical_fields + "patterns combination",
        "chart": (
            "requested_symbol symbol as_of close bars_used bars_displayed indicators "
            "summary volume intraday stages relative_strength walls entry warnings pivots swing "
            "levels trendlines file layout bars averages"
        ),
        "options-walls": (
            "symbol as_of close status call put secondary_call secondary_put profile "
            "max_pain gamma_flip expirations failed sources fetched_at warning"
        ),
        "vcp": technical_fields
        + (
            "state contractions pivot_price from_pivot_pct "
            "tightness_pct volume_5_to_prior_50 trend trend_checks relative_strength "
            "range_high declining_leg_volume pocket_pivot_volume breakout"
        ),
        "ftd": technical_fields
        + (
            "state rally_day rally_start rally_low events "
            "distribution_days_25 stalling_candidates_25 distribution_pressure"
        ),
        "structure": technical_fields
        + (
            "trend adr20_pct up_down_volume_50 volume_5_to_prior_50 "
            "relative_strength pivots open_gaps session atr14_pct tightness_pct "
            "prior_channels volume_to_prior_mean recent_patterns "
            "avg_dollar_volume_20 pocket_pivot_volume"
        ),
        "earnings-date": (
            "symbol report_date year quarter time_of_day date_is_estimate "
            "eps_estimate revenue_estimate"
        ),
        "warm": "warmed tasks failed total_ms endpoints_requested symbols",
        "providers check": (
            "providers tier_issues plan_gated summary "
            "plan_gate_recommendations endpoint_availability"
        ),
        "version": "version schema_version",
        "doctor": "healthy executable summary active_providers fallback_order findings",
        "audit path": "path enabled",
        "audit truncate": "status path",
        "cache stats": "entries size_mb size_limit_bytes hits misses hit_rate provider_usage",
        "config init": "status path",
        "config show": "tiers cache cooldown",
        "providers status": "<provider>",
        "providers budget": "day_start_utc audit_enabled providers",
    }
    return {
        "data_shape": "dict",
        "fields": custom[name].split(),
        "envelope": name
        in {
            "warm",
            "providers check",
            "earnings-date",
            "providers budget",
            "chart",
            "options-walls",
            "structure",
            "watchlist",
            "scan",
            "rank",
            "breadth",
            "regime",
            "market-top",
            "matrix",
            "profile",
            "frames",
            "rotation",
            "stage",
            "ftd",
            "patterns",
            "vcp",
        },
    }


def _indicator_fields() -> list[dict[str, Any]]:
    from onefinance.indicators.core import TechnicalIndicators

    schema = TechnicalIndicators.model_json_schema(mode="serialization")
    required = set(schema.get("required", []))
    return [
        {
            "name": name,
            "type": _json_schema_type(field_schema),
            "required": name in required,
            **(
                {"description": field_schema["description"]}
                if field_schema.get("description")
                else {}
            ),
        }
        for name, field_schema in schema.get("properties", {}).items()
    ]


def _json_schema_type(schema: dict[str, Any]) -> str:
    if "anyOf" in schema:
        return "|".join(_json_schema_type(item) for item in schema["anyOf"])
    if "enum" in schema:
        return "enum"
    kind = str(schema.get("type", "object"))
    if kind == "array":
        return f"list[{_json_schema_type(schema.get('items', {}))}]"
    return {
        "number": "float",
        "integer": "integer",
        "string": "string",
        "boolean": "boolean",
        "null": "null",
    }.get(kind, kind)
