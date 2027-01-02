<p align="center">
  <img src="https://raw.githubusercontent.com/yishanhe/one-finance-data/main/assets/icon.png" alt="one-finance-data" width="112" height="112">
</p>

<h1 align="center">one-finance-data</h1>

<p align="center">
  <strong>A local, zero-cost financial data layer for AI agents and scripts.</strong><br>
  One interface over many free data tiers, with caching, automatic fallback, and provenance on every result.
</p>

<p align="center">
  <a href="https://pypi.org/project/onefinance/"><img src="https://img.shields.io/pypi/v/onefinance" alt="PyPI"></a>
  <a href="https://www.python.org/"><img src="https://img.shields.io/badge/python-3.12%2B-blue" alt="Python 3.12+"></a>
</p>

## Why onefinance

Free financial APIs each give a small quota, cover different data, and fail in different ways. onefinance combines them:

- **Free tiers, stacked.** Yahoo Finance, SEC EDGAR, Cboe, Nasdaq (news, daily prices, short-interest table), and the US Treasury yield curve work with no key. Add free keys for FMP, Finnhub, Twelve Data, Alpha Vantage, or Massive (formerly Polygon.io), and onefinance routes each request across all of them.
- **Fallback that remembers.** When a provider rate-limits, returns a plan error (402/403), or fails, the next provider answers. Plan-gated endpoints and cooldowns are cached, so later calls skip them with no wasted request.
- **Provenance on every result.** Each response says which provider answered, when it was fetched (`fetched_at`, `age_seconds`), and whether it came from cache or a last-known-good copy. Agents can check freshness before they act on a number.
- **Built for agents.** Stable JSON envelopes, stable error codes with `retry_safe`, documented exit codes, a machine-readable `capabilities` manifest, and an MCP server.
- **Smart local cache.** Market-calendar-aware TTLs, price-history range reuse, and a full audit log of every provider call.

When to use something else: if you only need Yahoo data, use [yfinance](https://github.com/ranaroussi/yfinance) directly. If you want a full research platform with a UI and many paid data sources, look at [OpenBB](https://github.com/OpenBB-finance/OpenBB).

## Built-in analytics

These are computed locally from free data, so they work with no API key:

| Command / MCP tool | What it gives you |
|---|---|
| `chart` (CLI) | Daily technical chart as a PNG, or inspect the underlying bars, levels and trendlines as JSON. |
| `options-walls` (CLI) | Primary and secondary call and put walls by strike, with open interest and expiration coverage. |
| `gex` / `get_gex` | Dealer gamma exposure by strike, total GEX, and the **gamma flip** level. When the provider has no greeks (Yahoo), gamma is estimated with Black-Scholes from each contract's IV, and `gamma_source` says so. |
| `maxpain` / `get_max_pain` | Max-pain strike for an expiration, with the pain curve. |
| `options --leg` / `get_option_strategy` | Signed multi-leg totals, net Greeks, quote timing and expiry payoff. |
| `performance` / `get_performance` | Total returns, drawdown, downside risk, rolling beta and correlations on shared dates. |
| `portfolio` / `get_portfolio_performance` | Time- and money-weighted returns, drift, benchmark attribution and variance by holding from supplied weights. |
| `futures` / `get_futures_reference` | Contract reference with caller-sourced specs, continuous-series roll identity and compatibility, and timestamp-aligned settlement basis; unsupplied specs stay null. |
| `allocation` / `get_portfolio_allocation` | Current vs long-only minimum-variance, risk-parity and maximum-Sharpe weights from one return history, with bounds, turnover, frontier and separate realized holdout performance. |
| `volatility` / `get_volatility` | Annualized realized volatility over 20, 60 and 90 US sessions. Add `--implied` for matched ATM IV spreads. |
| `vol-surface` / `get_volatility_surface` | ATM IV term structure and 25-delta risk reversal/butterfly per expiry, interpolated in absolute delta from valid quotes with no extrapolation; unavailable wings are null with reasons. |
| `ivrank` / `get_iv_rank` | ATM IV rank and percentile. No free API has IV history, so onefinance records one ATM IV reading per symbol per day and ranks against that history. |
| `fund-holdings` / `get_fund_holdings` | ETF and fund top holdings with weights. |
| `fund-sectors` / `get_fund_sector_weights` | ETF and fund sector breakdown with weights. |
| `fund-lookthrough` / `get_fund_lookthrough` | Dated constituents, pairwise overlap (min/sum bases), issuer and sector concentration; partial holdings report residual weight, never renormalized. |
| `macro-search` / `search_macro_series` | Search the macro catalog by name, alias, key or code; ambiguous matches surfaced, never auto-picked. |
| `macro-series` / `get_macro_series` | FRED/ALFRED macro observations with unit, frequency, seasonality, licensing, transforms and release vintages; paged by end date. |
| `credit-cost` / `get_credit_debt_cost` | ICE BofA index OAS/effective yields (index proxy, not issuer yield) separate from accounting interest cost over average filed debt; agency ratings/outlook timeline and caller bond trades. |
| `deal-events` / `get_public_deal_events` | Announcement-to-close deal timeline from cited 8-K/DEFM14A/SC TO/425 filings: parties, consideration structure, conditions, termination terms; total value never computed. |
| `precedent-transactions` / `get_precedent_transactions` | Caller deal terms joined with unaffected price, premium, point-in-time LTM metrics and EV multiples; summary over complete rows only, sampling-bias disclosure. |
| `buyer-candidates` / `get_buyer_candidates` | Disclosed peers and adjacent companies ranked by sector fit, balance-sheet capacity and verified prior acquisitions, with reasons and missing factors; never a should-acquire conclusion. |
| `merger-analysis` / `get_merger_analysis` | Buyer/target period alignment, balanced sources & uses, pro forma EPS accretion/dilution, break-even synergies and sensitivities; assumptions stated, no deal recommendation. |
| `lbo-scenarios` / `get_lbo_scenarios` | Debt tranches, cash sweeps, coverage/DSCR/leverage schedule, exit waterfall, IRR/MOIC sensitivities with reconciliation; infeasible years flagged. |
| `bond-relative-value` / `get_bond_relative_value` | Caller bond terms or a constructed Treasury par reference: cash flows, clean/dirty prices, accrued, duration, convexity, DV01/key-rate DV01, G-spread vs the Treasury par curve, full-reprice rate shocks, yield-to-call/worst; identifier format-only, OAS not computed. |
| `fixed-income-portfolio` / `get_fixed_income_portfolio` | Caller bond holdings aggregated: cash-flow ladder, rating/sector/maturity mix, key-rate DV01, weighted duration/yield/spread, benchmark differences, full-reprice stress P&L, coverage by weight with unpriced listed. |
| `swap-curve` / `get_swap_curve` | Caller par swap curve (source/date/licensing, supplements labelled) or discontinued FRED ICE DSWP history: single-curve bootstrap, forward par swaps, Treasury swap spreads on matched dates, carry/roll under stated assumptions, annuity DV01, explicit conventions; no extrapolation. |
| `event-expectations` / `get_event_expectations` | Caller-authorized event-contract rows (source/license required, resolution terms verbatim) enriching the R066 catalyst calendar: market-implied odds, vig for declared mutually exclusive groups, as-of cutoff exclusion, stale flags, unmatched listed. |
| `funding-history` / `get_funding_history` | Caller-authorized round rows (source/license required): verbatim investor/recipient roles, terms and parent links, deduplication with conflicts side by side, cumulative raised per currency, coverage gaps explicit; optional EDGAR Form D notices listed separately, not as rounds. |
| `fx-carry` / `get_fx_carry` | FX carry for a pair/tenor: official H.10 noon fixing (FRED DEX) kept separate from Yahoo market close, caller forward points/rate or CIP-implied forward (labelled, with CIP deviation), tenor-bucketed FRED short-rate differential, hedged vs unhedged carry with spot scenarios, carry-to-vol. |
| `bond-futures-basis` / `get_bond_futures_basis` | Caller delivery basket (conversion factors sourced, never invented) vs caller or fetched ZN=F/ZB=F price: gross/net basis, carry, implied repo, cheapest-to-deliver, invoice and hedge ratios, caller basis history; net/implied null without sourced repo. |
| `private-benchmark` / `get_private_benchmark` | Caller private statements/KPIs/budget mapped to same-basis public peers; accounting differences flagged, budget variance, covenant headroom, missing inputs listed; private data never sent to providers or shared cache. |
| `article-detail` / `get_article_detail` | Feed-native article ID resolved within its own feed; provider feeds are metadata-only with revisions-unavailable flag, caller-authorized licensed feed rows give versioned evidence; separate from R123 extracts. |
| `screen` / `screen_stocks` | Stock screener (sector, industry, market cap, price, volume, beta, country). |
| `sector`, `industry` | Market weight and largest companies. Use sector with dated membership for annual EDGAR ranks. |
| `filing-section` / `get_sec_filing_section` | One section of a 10-K, 10-Q, or 8-K as clean text (risk factors, MD&A, business, ...), paged, cached for a year. Agents cannot easily read SEC filings themselves: the SEC blocks generic fetchers, and a filing is several MB of HTML. |
| `snapshot` / `get_ticker_snapshot` | One-call overview: quote, company, indicators, ratios, analyst consensus, short interest, next earnings, and a GEX / max-pain summary. Each part keeps its source and age. Use `--as-of` for dated close and EDGAR evidence with optional claim and thesis checks. |
| `stage` / `get_stage` | Weekly stages, Stage 2 bases, transition outcomes and daily VCP checks. |
| `patterns` / `get_patterns` | Daily, weekly and cross-timeframe scans with state history and forward returns. The CLI also scans multiple tickers. |
| `providers budget` | Calls used today and in the last minute per provider, against free-tier limits. |

The CLI also supports [automatic charts](#automatic-daily-charts),
[daily technical analysis](#daily-technical-analysis-in-the-cli)
and [multi-pattern scans](#scan-several-price-patterns-at-once). Run
`ofclient patterns --help` to see the detectors in your installed version.

## Quick start (no API keys)

```bash
uvx --from onefinance ofclient quote AAPL --format table
uvx --from onefinance ofclient financials MSFT --format table     # from SEC EDGAR
uvx --from onefinance ofclient filings AAPL --form 10-K -n 3 --format table
```

## Use with AI agents (MCP)

Start with the [read-only agent workflows](docs/agent-workflows.md) for
peer comparisons, earnings previews and updates, or a morning note. Each
includes MCP calls, fallback steps and citation checks.

For an offline regression run in a development checkout, use
`uv run python -m scripts.research_benchmark` after `uv sync --all-extras`.
Three fixed cases (peer comparison, earnings dates and premarket quotes)
exercise Python, Async, CLI and MCP. The report scores selected values and
periods against fixtures, including fields that must stay null. It records
compact JSON bytes, in-process latency and client endpoint calls. A failed
case gives a nonzero exit. Optional `--cost-per-call` models USD per client
call (default zero). Total modeled cost includes failed attempts and is
divided by completed cases. The benchmark excludes network and model costs
and does not evaluate generated prose.

`mcp_profiles` compares the full and research catalogs using the same
fixtures. `schema_bytes` measures the UTF-8 JSON tool list including
descriptions and annotations. Both catalogs run separate calls and a
workflow reusing research and earnings preview results. Each reports
tool calls, client calls, repeated reads with identical arguments,
combined response bytes and correctness against fixed claims. These
are scripted calls, so they measure coverage and overhead only.

onefinance ships a read-only [MCP](https://modelcontextprotocol.io) server (optional extra: `pip install 'onefinance[mcp]'`) with tools for weekly stages, technical patterns, quotes, price history, fundamentals, filings, options, GEX, max pain, IV rank, fund holdings, the screener, analyst data, calendars, and provider status.

```bash
# Claude Code
claude mcp add onefinance -- uvx --from 'onefinance[mcp]' ofclient mcp
```

For a smaller catalog, run `ofclient mcp --profile research` or
`build_server(profile="research")` from `onefinance.mcp_server`. This
profile includes tools for peer comparisons, financial trends, earnings
updates, morning notes and supporting evidence. The default profile is `full`. Both use
the same names and schemas for shared tools.

Tools are also grouped by category — `market-data`, `technicals`,
`fundamentals`, `earnings-filings`, `options`, `funds-portfolio`,
`macro-rates`, `corporate-research` and `admin` — the same `category`
each command carries in `ofclient capabilities`, where every command
also lists its `python_method` and `mcp_tool` (null with a reason where
there is none). Register only some groups with
`ofclient mcp --groups technicals,options` (or `OFCLIENT_MCP_GROUPS`, or
`build_server(groups=[...])`); the default registers the full catalog.
Every `get_*` client method has a same-named MCP tool; the original
names `get_company_info` and `get_ticker_snapshot` remain as aliases of
`get_info` and `get_snapshot`.

Use `get_earnings_preview` first and request `get_earnings_review` with
cited inputs when comparing actuals to earlier expectations. On
`get_comps` and `replay_comps`, set `include_research=True` to return
the underlying research batch without repeating any data requests.
CLI and MCP use the compact `research` format. MCP pages include raw
inputs only for the displayed companies. The optional manifest always
captures the full comparison for offline replay. Use `get_financials`
with citations for original statement evidence.

For smaller MCP responses, pass `metrics`, `offset` and `limit` to
`get_financials` or `get_comps`. For example, call `get_financials` with
`{"symbol":"AAPL","metrics":["revenue","net_income"],"limit":2}`.
Use `metadata.next_offset` until it is null. Pages count fiscal periods
for statements and companies for comparisons. Underlying fetches, quality
checks and peer statistics still cover the full request. Exclusions stay
on peer rows and `metadata.errors_by_symbol` includes failures on other pages.

For full evidence, repeat the original query with the row's `evidence_id`
in place of metrics, offset and limit. Statement drill-down includes citations.
IDs refer to the full row including retrieval times. If the data has changed,
the ID is rejected. Request a new page or save a comparison manifest for
offline use.

For other MCP clients (Claude Desktop, Cursor, ...), add this server entry. Put the provider keys you have in `env` and remove the others. With no keys, the keyless providers still work.

```json
{
  "mcpServers": {
    "onefinance": {
      "command": "uvx",
      "args": ["--from", "onefinance[mcp]", "ofclient", "mcp"],
      "env": { "FMP_API_KEY": "your_fmp_key", "FINNHUB_API_KEY": "your_finnhub_key" }
    }
  }
}
```

Tools and commands that take a caller `inputs` packet publish its full JSON schema: `input_schema` in `ofclient capabilities <command>` (the compact manifest omits schemas to stay small) and the typed `inputs` parameter in each MCP tool's `inputSchema`. Unknown keys are rejected, never ignored: a misspelled key fails with `INVALID_ARGUMENT` naming the key, in Python, the CLI and MCP alike. The one exception is a saved `release-guidance` envelope passed to `guidance`, which may keep its envelope keys (`schema_version`, `metadata`) around the strict `data` payload.

Each tool returns `{"status", "data", "metadata"}`. `metadata` has `sources`, `fetched_at`, `age_seconds`, and `cache_status` (`stale` means every provider failed and a last-known-good copy was served). Quotes also have `price_age_seconds`, the age of the provider's own quote time. On failure, the tool error text is JSON with a stable `code` and `retry_safe`.

## Installation

```bash
pip install onefinance
pip install 'onefinance[charts]'  # optional PNG rendering
```

The `ofclient` CLI is included. If you're on a system with an externally-managed Python (e.g. Homebrew), install as a tool instead:

```bash
uv tool install onefinance   # installs ofclient on your PATH
uv tool upgrade onefinance   # upgrade later
```

### Development install

```bash
git clone https://github.com/yishanhe/one-finance-data
cd one-finance-data
uv sync --all-extras
```

## Setup

### API keys

Each provider requires its own API key. Set the relevant variables in your environment before running the client or CLI. Providers whose key is absent are skipped automatically — `YFinanceProvider` (no key needed) is always available as a fallback.

```bash
export FMP_API_KEY="your_key"           # https://financialmodelingprep.com/developer
export FINNHUB_API_KEY="your_key"       # https://finnhub.io
export TWELVE_DATA_API_KEY="your_key"   # https://twelvedata.com
export ALPHAVANTAGE_API_KEY="your_key"  # https://www.alphavantage.co
export MASSIVE_API_KEY="your_key"       # https://massive.com (formerly Polygon.io)
```

Persist them in your shell profile (`~/.zshrc`, `~/.bashrc`) or use a `.env` file with a tool like [`direnv`](https://direnv.net/).

| Variable | Provider | Free tier |
|---|---|---|
| `FMP_API_KEY` | Financial Modeling Prep | 250 req/day |
| `FINNHUB_API_KEY` | Finnhub | 60 req/min |
| `TWELVE_DATA_API_KEY` | Twelve Data | 800 req/day |
| `ALPHAVANTAGE_API_KEY` | Alpha Vantage | 25 req/day |
| `MASSIVE_API_KEY` | Massive (formerly Polygon.io) | Unlimited calls; 15-min delayed data. Legacy `POLYGON_API_KEY` still honored |
| _(none)_ | SEC EDGAR | No key; free. Optional `EDGAR_USER_AGENT` contact string; 10 req/s |

`ofclient providers budget` shows how much of these limits you used today. On a paid plan, change or remove a limit in your config file:

```yaml
providers:
  fmp:
    api_key_env: FMP_API_KEY
    daily_limit: null      # no daily limit
  twelve_data:
    daily_limit: 5000
```

### CLI environment overrides

| Variable | Effect |
|---|---|
| `OFCLIENT_OUTPUT` | Default output format (`json`, `table`, `csv`) |
| `OFCLIENT_NO_CACHE` | Set `1` to bypass cache reads on supported commands |
| `OFCLIENT_DRY_RUN` | Set `1` for commands supporting `--dry-run` |
| `OFCLIENT_CONFIG` | Path to a custom config YAML file |
| `OFCLIENT_VERBOSE` | Set `1` to write provider and library logs to stderr (same as `--verbose`) |

## Python usage

```python
from onefinance.core.client import OneFinanceClient
from datetime import date

# Reads API keys from environment; builds all available providers automatically
with OneFinanceClient() as client:
    # Price history — cached 30 days (historical) or 6 h (after market close)
    bars = client.get_price_history("AAPL", date(2024, 1, 1), date(2024, 12, 31))

    # Live quote — cached 30 seconds
    quote = client.get_quote("AAPL")

    # Batch quotes for multiple symbols — uses native batch endpoints where available
    quotes = client.get_quotes(["AAPL", "MSFT", "GOOG"])

    # Company info — cached 30 days
    info = client.get_info("AAPL")

    # Financial statements
    income = client.get_financials("AAPL", statement="income", period="annual")

    # Ratios — cached once per trading day (date-keyed); use fresh=True for intraday refresh
    ratios = client.get_ratios("AAPL", period="annual", fresh=True)
    # fiscal_date = end of the period the fundamentals cover (TTM: latest
    # reported quarter), None if the provider does not say; fetched_at = snapshot time

    # Earnings history. report_date is the announcement date when the provider
    # publishes it; fiscal_date is the period end when the provider publishes it.
    earnings = client.get_earnings("AAPL")

    # Insider trades
    trades = client.get_insider_trades("AAPL")

    # News
    articles = client.get_news("AAPL")

    # Options chain
    expirations = client.get_options_expirations("AAPL")
    chain = client.get_option_chain("AAPL", expiration=expirations[0])

    # Analyst data: consensus targets and rating counts
    analyst = client.get_analyst_data("AAPL")

    # Analyst upgrades/downgrades, newest first
    rating_changes = client.get_rating_changes("AAPL")

    # Find a ticker by company name
    matches = client.search_symbols("berkshire hathaway", limit=5)

    # ETF / fund top holdings with portfolio weights (percent)
    holdings = client.get_fund_holdings("SPY")

    # Top mutual-fund holders of a stock
    funds = client.get_mutual_fund_holders("AAPL")

    # SEC filings, newest first (EDGAR first; filter by form type)
    annual_reports = client.get_sec_filings("AAPL", form="10-K", limit=5)

    # IPO and stock-split calendars (default: the next 7 days)
    ipos = client.get_ipo_calendar()
    splits = client.get_splits_calendar(start=date(2026, 12, 1), end=date(2026, 12, 31))

    # Is the market open now? Cached 60 seconds
    status = client.get_market_status("US")

    # Industry overview: market weight and largest companies
    semis = client.get_industry_overview("semiconductors")

    # Earnings calendar
    calendar = client.get_earnings_calendar(start=date(2026, 7, 1), end=date(2026, 7, 31))

    catalysts = client.get_catalyst_calendar(["JPM", "AAPL"], country="US")

    # DCF valuation
    dcf = client.get_dcf("AAPL")

    # Options analytics (put/call ratio, open interest aggregates)
    analytics = client.get_options_analytics("AAPL")

    # Short interest and days-to-cover
    short = client.get_short_interest("AAPL")

    # Market-wide sentiment (put/call ratio)
    market_sentiment = client.get_market_sentiment()
```

### Annotated price series (distribution and backtest work)

`get_price_series` returns the same cached daily bars as `get_price_history`, with the
quality facts kept. Use it in place of a direct provider call, so gaps, provisional
bars and split breaks stay visible.

```python
from onefinance.pandas import series_to_df

with OneFinanceClient() as client:
    series = client.get_price_series("AAPL", "2021-01-01", adjusted=True)  # close = adj_close
    series.metadata["data_quality"]  # complete | partial | unknown
    series.metadata["stale"]  # True: a provisional bar or missing recent sessions
    df = series_to_df(series)  # one row per bar; df.attrs = series.metadata
    usable = df[df["split_safe"]]  # drop bars before an unverified split
```

Each row has the bar fields plus:

| Column | Meaning |
|---|---|
| `missing_before` | NYSE sessions with no bar between the previous bar and this one (`null` off the NYSE calendar) |
| `stale` | The bar was fetched before its session closed, or it is the last bar and later completed sessions are missing (`null` when unknown) |
| `split_safe` | `false` for bars before an unverified split: they are on a different price basis |
| `close_basis` | `adj_close` when `close` holds the adjusted close (`--adjusted` / `adjusted=True`), else `close` |
| `adjustment_mode` | `none`, `close_only` or `ohlc` |
| `volume_basis` | `provider_reported` |
| `cross_check` | With `--cross-check` / `cross_check=True`: `match`, `mismatch` (close differs from a second provider by more than 0.1%), `incompatible` (listing, units, split basis or invalid price), `missing` (no bar at the reference), or `null` (not compared: outside the reference's range or not yet settled) |

**Cross-check.** `cross_check=True` (CLI `--cross-check`, MCP `cross_check`) fetches the
same window from the next configured price provider that did not serve the bars (Nasdaq
when no key is set) and compares original settled closes before display adjustments. Known conflicts are skipped and recorded under `incompatible`. `metadata.cross_check` has `status`
(`agree` / `disagree` / `unavailable`), `reference_source`, `compared`, `mismatches`
(date, both closes, difference in %), `missing_in_reference`, `unchecked` and
`reference_failures`. The reference is cached under its own key, so a repeat costs no
request. In tests over 2 years for 5 symbols, yfinance and Nasdaq closes differed by at
most 0.0014%.

The CLI writes the same rows: `ofclient price AAPL,MSFT --range 5y --adjusted --format csv`
gives one row per symbol and date. In CSV mode, stdout has only the rows. Each failed
symbol goes to stderr as one JSON line. Series facts (`missing_sessions`,
`missing_trailing_sessions`, `unsettled_bars`, the split events) are in the JSON
`metadata`, in `series.metadata`, and in the MCP `get_price_history` metadata.

### Historical listing checks

Use `ofclient price META --start 2022-06-08 --end 2022-06-10 --membership history.json`
to compare each session with a dated ticker and exchange. The same JSON
works for scan replay. Inspect `listing_status` on each row and
`metadata.listing_history` for conflicts or uncovered dates. No price
or ticker is rewritten. Daily `--strict` rejects unresolved listings.
See the [input example and matching rules](docs/cli-usage.md#historical-listing-checks).

### Intraday prices

```bash
ofclient price AAPL --interval 15m --range 5d --limit 26
ofclient price NVDA --interval 1h --range 1m --provider twelve_data
```

For US regular sessions, `timestamp` is the UTC start and `date` is the New
York session date. Check `complete_at_fetch` before using a live bar and
`revision` when refreshing it. Look for gaps in `metadata.missing_starts_utc`.
Pass `metadata.next_before` as `--before` to fetch older bars. Python and
Async use `get_price_series`. MCP uses `get_price_history`.
See [intraday paging, coverage and limits](docs/cli-usage.md#intraday-prices).

### Comparing daily prices

```bash
ofclient price AAPL,MSFT --range 1m --strict --adjusted-ohlc
ofclient price NVDA --provider twelve_data --start 2024-06-07 --end 2024-06-12 --strict
ofclient price VOD.L --range 1m
```

`--adjusted` replaces only close. `--adjusted-ohlc` multiplies open,
high and low by each bar's positive `adj_close / close` factor and uses
`adj_close` as close. The second flag takes precedence. Python
`get_price_series` and MCP `get_price_history` accept `adjusted_ohlc=True`.
Python `series.bars` keeps original prices. The transformation applies to
`series.records()` and DataFrame exports. `volume_basis=provider_reported`
means no volume rescaling here. The feed's own volume split treatment
may be unknown. Check `adj_close_basis` for Yahoo's split and dividend
adjustment, a fallback to close, an inferred gap factor or null when
unverified. A provider can use identical close and adjusted close fields.

`--strict` or `strict=True` pins yfinance by default. Each requested
series must have one source, matching ticker, exchange and Eastern timezone
evidence, USD quotes at unit scale, a split-adjusted price basis and every
completed NYSE session in order. Adjusted output additionally requires a
verified adjusted close. Other providers can lack the listing or adjustment
evidence for strict mode. Explicit providers use isolated exact, range and
last-known-good caches. Automatic routing may fill gaps across feeds.

With `--provider twelve_data`, strict mode accepts complete split-adjusted
daily prices when the chart identifies a matching USD listing. When the feed
omits adjusted close, `adj_close_basis=close_fallback`. Neither adjustment
flag can pass strict checks on this feed. Volume stays as reported.
Chart metadata describes the returned series. A single ticker or exchange
label does not establish the historical listing on each date. Refresh
older cached histories with `--no-cache` to obtain the new fields.

Inspect `comparison_issues`, `missing_leading_sessions`, `missing_sessions`,
`missing_trailing_sessions` and `last_bar_final`. A bar fetched after the
16:00 Eastern cutoff can be final even when later sessions are absent.
The flag stays null outside the supported session calendar. A leading
gap can predate the listing. Yahoo and Twelve Data preserve the original
`quote_unit`. Multiply a price by `quote_scale` for units of `currency`.
For example, `GBp` is 0.01 GBP. Prices remain in the original quotation
unit. No FX conversion is performed.

### Per-call overrides

```python
bars = client.get_price_history(
    "AAPL",
    date(2024, 1, 1),
    date(2024, 12, 31),
    no_cache=True,  # bypass cache for this call
    provider="finnhub",  # force a specific provider
    ttl=3600,  # custom TTL in seconds
)
```

## CLI usage

For chart options, output examples and handling incomplete sessions, see
the [technical chart CLI guide](docs/cli-usage.md) or run `ofclient chart --help`.

```bash
# Discovery
ofclient search apple                       # find tickers by name or fragment
ofclient capabilities --availability  # local routes, plan gates, cooldowns
ofclient capabilities         # machine-readable command manifest (JSON)
ofclient capabilities quote   # one command's entry only
ofclient capabilities --compact  # name/description/arguments for every command
ofclient version              # package + schema version (JSON; --version/-V too)
ofclient mcp                  # run the MCP server over stdio (needs onefinance[mcp])
ofclient mcp --profile research  # peer, earnings and morning-note tools
ofclient mcp --groups technicals,options  # only those tool categories

# Market data
ofclient price AAPL --range 1y
ofclient price AAPL --range 5d              # 5 completed sessions + prior close (6 bars)
ofclient price AAPL --start 2024-01-01 --end 2024-12-31
ofclient quote AAPL
ofclient quote NQ=F                         # futures and FX (EURUSD=X) symbols
ofclient quotes AAPL MSFT GOOG              # batch quotes for multiple symbols
ofclient quotes AAPL,MSFT,GOOG              # comma-separated symbols also accepted
ofclient quotes AAPL MSFT --enrich          # fill missing fields via single-quote routes

# Fundamentals
ofclient financials AAPL --statement income --period annual
ofclient financials AAPL --statement balance --limit 1
ofclient financials AAPL --provider edgar --citations --limit 1
ofclient financials AAPL --provider fmp --statement cashflow --citations --limit 1
ofclient financials AAPL --provider edgar --period quarterly --limit 4
ofclient financials AAPL --as-of 2024-11-01 --vintages --limit 2
ofclient financials AAPL --statement cashflow --period discrete --citations --limit 4
ofclient financials AAPL --period ltm --statement cashflow --as-of 2026-08-02 --citations
ofclient financials MSFT --statement cashflow --provider yfinance --limit 1
ofclient info AAPL
ofclient shares NVDA --limit 3              # EDGAR dilution and split evidence
ofclient identity GOOG GOOGL                 # share classes and common issuer
ofclient identity BABA TSM                  # ordinary shares per ADS
ofclient infos AAPL MSFT
ofclient insiders AAPL --since 2024-01-01
ofclient insiders AAPL --activity --codes P,S --filings 10  # recent EDGAR transactions and clusters
ofclient ratios AAPL --period annual --fresh
ofclient earnings AAPL
ofclient estimates AAPL                     # forward-looking analyst estimates

# Technical analysis
ofclient chart NVDA -o ./charts              # daily PNG, absolute path in data.file
ofclient chart SOXX --intraday               # forming candle and volume forecast when available
ofclient chart NVDA --as-of 2026-12-18       # historical chart without current options
ofclient chart SOXL --compact --no-walls --inspect  # SOXX bars and overlays as JSON
ofclient structure AAPL --benchmark SPY
ofclient stage NVDA --history
ofclient stage AAPL NVDA --to-stage 2 --within 8 --vcp
ofclient ftd SPY
ofclient market-top --benchmark SPY   # top evidence components, no top call
ofclient vcp NVDA
ofclient patterns NVDA --include breakout,triangle,rsi-divergence
ofclient patterns NVDA --category reversal --within 5 --matched-only
ofclient indicators AAPL                    # MA5-MA200, MACD, RSI, ATR, bias, trend
ofclient indicators AAPL --range 1y
ofclient indicators AAPL --range 1y --series ema10,ema50,macd,rsi14 --cross ema10:ema50,rsi14:50 --window 60
ofclient price NVDA,AMD,AVGO --range 6m --max-workers 2
ofclient indicators NVDA,AMD,AVGO --range 6m --no-quote

# Alternative data
ofclient news AAPL
ofclient news --keyword earnings --limit 5
ofclient news AAPL --since 2026-12-23 --until 2026-12-30
ofclient news AAPL --history --since 2026-12-23 --until 2026-12-30
ofclient actions AAPL                       # dividends and splits
ofclient holders AAPL                       # institutional holders
ofclient holders AAPL --mutual-funds        # mutual-fund holders
ofclient filings AAPL --form 10-K           # SEC filings with document links
ofclient filing-section AAPL --section risk_factors   # one filing section as text
ofclient filing-section NVDA --form 10-Q --section mda --max-chars 20000
ofclient snapshot AAPL                      # one-call overview of a stock
ofclient snapshot AAPL --sections valuation,consensus --no-options
ofclient snapshot AAPL --sections all       # six live research sections
ofclient analyst AAPL                       # price targets and ratings
ofclient ratings AAPL                       # analyst upgrades/downgrades, newest first
ofclient fund-holdings SPY                  # ETF/fund top holdings and weights
ofclient options-analytics AAPL            # put/call ratio, open interest aggregates
ofclient short-interest AAPL               # short interest and days-to-cover
ofclient sentiment                          # market-wide put/call ratio
ofclient social ABC --input posts.json      # supplied, tagged social posts

# Options
ofclient options-walls NVDA --expirations 6  # aggregate OI by strike across six expirations
ofclient options AAPL                       # list available expiration dates
# Use an expiration returned by the command above for options and maxpain.
ofclient options AAPL --expiration 2027-01-15
ofclient maxpain AAPL --expiration 2027-01-15
ofclient gex AAPL
ofclient ivrank AAPL
ofclient vol-surface SPY                    # ATM term structure, 25-delta RR/butterfly
ofclient futures --input futures.json      # contract specs, roll identity, basis
ofclient fund-lookthrough --input funds.json # overlap, issuer/sector concentration
ofclient fund-sectors SPY                  # fund sector breakdown
ofclient allocation --input allocation.json # optimized allocation scenarios

# Market-wide
ofclient screen "sector=Technology"
ofclient sector technology
ofclient industry semiconductors
ofclient market-status                      # is the US market open now?
ofclient ipos                               # upcoming IPOs
ofclient splits --start 2026-12-01 --end 2026-12-31
ofclient macro --country US                 # macro releases, signed surprises and prior revisions, no key needed
ofclient macro-search cpi                   # find a macro series, ambiguity surfaced
ofclient macro-series CPIAUCSL --transform yoy_pct  # FRED observations, keyless
ofclient treasury --format table            # US Treasury yield curve, no key needed
ofclient treasury --curve                   # latest yields, spreads and changes
ofclient statement-check AAPL --limit 1     # compare two statement providers
ofclient comps AAPL --peers MSFT,GOOGL       # dated peer metrics and exclusions
ofclient research AAPL MSFT --benchmark QQQ  # shared performance and fundamentals
ofclient ev AAPL                            # enterprise value and vendor comparison
ofclient sector-valuation JPM               # bank P/TBV+ROE, REIT FFO/NAV, software EV/sales
ofclient sotp GOOGL --inputs sotp.json      # sum-of-the-parts from filed segments
ofclient transcript MSFT --inputs call.json # authorized transcript index + promises
ofclient analyst-sentiment MSFT             # coverage vs rating/target revisions
ofclient peer-read-through NVDA --peers AMD,AVGO --driver "AI demand"  # peer disclosure evidence
ofclient unit-economics CRM                 # CAC payback and LTV sensitivities
ofclient proxy-governance AAPL              # DEF 14A leadership, tenure, independence, stakes
ofclient ownership-changes --manager-cik 1067983  # 13F positions, concentration, entries/exits
ofclient short-positioning MSTR            # settlement-dated short interest trend + lag
ofclient accounting-events SMCI --since 2024-01-01  # auditor/nonreliance/mgmt/amendment evidence
ofclient theme-exposure NVDA --inputs theme.json  # market size vs documented theme dollars
ofclient special-situations MMM --since 2024-01-01  # spin-offs, lockups, votes, PDUFA, restructurings
ofclient credit-cost F                      # ICE BofA index spreads vs accounting debt cost + ratings
ofclient deal-events COF --since 2024-01-01 # deal announcement-to-close timeline, cited
ofclient precedent-transactions --inputs deals.json # deal EV, premium, LTM multiples
ofclient buyer-candidates ACI --inputs buyers.json # peers/adjacent ranked as buyers
ofclient merger-analysis COF DFS --inputs deal.json # S&U, accretion, break-even synergies
ofclient lbo-scenarios --inputs lbo.json # tranches, sweep, IRR/MOIC sensitivities
ofclient private-benchmark --peers MSFT,GOOGL,CRM --inputs private.json # private vs public peers
ofclient bond-relative-value --tenor-years 10 # constructed Treasury par reference bond
ofclient fixed-income-portfolio --inputs portfolio.json # bond portfolio ladder/mix/stress
ofclient swap-curve --inputs swap.json # par/forward swaps, spreads, carry/roll, DV01
ofclient bond-futures-basis --inputs basket.json --symbol ZN=F # basis/CTD/implied repo
ofclient fx-carry USDJPY               # FX carry: H.10 fixing vs market close, CIP forward
ofclient fx-carry EUR/USD --tenor-days 30
ofclient event-expectations --inputs contracts.json --symbols AAPL --country US
ofclient funding-history --inputs rounds.json # caller rounds, dedup, coverage gaps
ofclient article-detail nasdaq "$PROVIDER_ID" --symbol AAPL # feed-native ID, metadata-only flag
ofclient peers AAPL                         # comparable companies (FMP or Finnhub key)
ofclient dcf AAPL                           # DCF fair value (FMP key)
ofclient calendar                           # upcoming earnings releases
ofclient calendar --catalysts JPM AAPL --country US
ofclient earnings-date AAPL                 # next report date (date_is_estimate: Yahoo's estimate vs confirmed) + EPS/revenue estimates
ofclient calendar --start 2026-07-01 --end 2026-07-31

# Output formats
ofclient price AAPL --range 1m --format table
ofclient price AAPL --range 1m --format csv
ofclient price AAPL,MSFT --range 5y --adjusted --format csv   # long format + quality columns
ofclient price AAPL --range 1y --cross-check                  # compare closes with a second provider

# Dry-run: see cache key and whether a fetch would happen, without fetching
ofclient price AAPL --range 1y --dry-run

# Force a provider or bypass cache
ofclient quote AAPL --provider finnhub --no-cache

# Introspection
ofclient doctor
ofclient warm AAPL MSFT --endpoints price,indicators
ofclient cache stats
ofclient providers status
ofclient providers check                    # validate API keys, instantiation, tier refs
ofclient providers budget --format table    # calls used today vs free-tier limits
ofclient providers check --ping             # also ping each provider and report latency
ofclient config show
ofclient config init --output ./config.yaml

# Audit log
ofclient audit stats
ofclient audit recent --limit 20 --format table
ofclient audit recent --request-id REQUEST_ID --format table
ofclient audit recent --symbol AAPL --format table
ofclient audit path
ofclient audit follow                       # tail live entries (Ctrl-C to stop)
ofclient audit follow --status error        # stream errors only
ofclient audit truncate --confirm           # permanently clear all entries
```

### Automatic daily charts

Install the renderer with `pip install 'onefinance[charts]'`. From a checkout,
use `uv run --extra charts ofclient chart NVDA`.

```bash
ofclient chart NVDA -o ./charts
ofclient chart SOXX --intraday -o ./charts
ofclient chart AAPL --stages --window 150 --as-of 2026-06-30
ofclient chart SOXL --compact --inspect --no-walls
ofclient options-walls NVDA --expirations 6
```

By default, `chart` draws 90 completed US sessions with EMA9/21/50, MA20/200,
anchored VWAP, volume and relative strength. It selects the main swing from
confirmed pivots, draws Fibonacci retracements and support/resistance, and
connects trendlines to captions on the right. Option walls aggregate open
interest by strike across the nearest six expirations. Recognized leveraged
ETFs use a proxy for prices, plan levels and options (SOXL → SOXX, TQQQ → QQQ).
`options-walls` uses the symbol supplied and the latest completed close.

The JSON response includes the timestamped PNG path in `data.file`, the
displayed date and price in `data.as_of` and `data.close`, and any omissions
in `data.warnings`. Use `--inspect` for bars and overlays without writing a
file. Inspection and standalone option walls work without the renderer.

Use `--stages` for a weekly stage strip and dashed transition markers.
Both PNG and `--inspect` responses include `data.stages.segments` and
`data.stages.transitions`. Like `patterns --by-stage`, this uses only weeks
completed by each close. The strip replaces the daily MA badge while
`summary.stage` retains its daily calculation. Fewer than 35 complete weeks
give `unknown`, distinct from stage `0` (transitional).

During regular US hours, `--intraday` adds a provisional candle. The solid
volume bar shows shares traded so far. Gold hatching extends to the projected
full-day volume, and white caps show the **80% prediction interval** when
enough historical errors are available. The estimate badge shows projected
RVOL against the previous 20 completed sessions. Outside regular hours or
without a usable snapshot, the chart uses settled data and reports a warning.

See the [chart CLI guide](docs/cli-usage.md) for examples, forecast methods,
anchor selection, plan overlays and JSON fields.

### Daily technical analysis in the CLI

```bash
ofclient patterns NVDA --include triangle,rsi-divergence --as-of 2026-09-11
ofclient structure AAPL --benchmark SPY --as-of 2026-12-18
ofclient ftd '^GSPC' --gain-pct 1.25 --first-day 4 --last-day 10
ofclient vcp NVDA --pivot-basis range --min-contractions 3
ofclient vcp NVDA --pivot-width 3 --min-contractions 2 --max-final-depth-pct 10
```

The `patterns` and `stage` commands accept multiple symbols. The other three take one symbol.
All five expose matching synchronous, asynchronous and read-only MCP
operations. Use `get_structure`, `get_ftd`, `get_vcp`, `get_patterns` and
`get_stage`. Python returns `data` and `metadata`. MCP and CLI add the
standard JSON envelope. Each method takes one symbol and an optional ISO
`as_of` date. FTD defaults to ^GSPC. In a source checkout, use
`uv run ofclient` for the examples here. The published 0.6.0 release supports
`structure`, `ftd` and `vcp`. The combined scan, `stage` and `--pivot-basis` are newer.

Except for `stage`, the default scans use daily OHLCV from 400 calendar days before the selected
completed NYSE session through that session. `--as-of` sets the inclusive cutoff
(default today in US/Eastern). Weekends and holidays roll back to the previous
close. Future dates return `INVALID_ARGUMENT`. Each command returns the
actual session, bar count, parameters, warnings and price-series metadata. A
missing session, unsettled bar or detected unsafe split returns
`INSUFFICIENT_DATA`. A short history yields null for unavailable rolling
metrics. Zero volume makes the affected volume ratios unknown. Historical
runs use the provider's current revision of the price history.

- **structure** reports MA20/50/150/200, the 20-session percentage change in MA200,
  252-session highs/lows and distances, and ADR20 (mean daily high/low minus
  one, in percent). Volume measures compare the last 5 sessions with the
  preceding 50 and sum up-day versus down-day volume over 50 sessions.
  Relative strength divides the two closing prices on matching dates, showing
  the ratio line, its 63/126/252-session percentage changes and a 252-session
  high flag. An unavailable benchmark only affects relative strength.
  Strict swing extrema include the date the right-hand window confirmed them.
  Open gaps list original high/low boundaries until fully filled.

  Additional primitives in `structure` use the same settled window:

  | JSON field | Measurement |
  |---|---|
  | `recent_patterns` | Last 20 sessions of closes strictly outside prior 20/55-session ranges with volume ratios, and opposite-color candles whose real bodies cover the previous body (equal boundaries included). Counts show available comparisons for each lookback. |
  | `trend.ema21`, `trend.ema50`, `trend.ma50_change_5_pct` | SMA-seeded EMAs and five-session percentage change of the 50-session SMA. |
  | `avg_dollar_volume_20` | Mean of close × volume over 20 sessions in quote currency. |
  | `pocket_pivot_volume` | Up close with volume strictly above every down-close session in the previous 10 sessions. Null without a usable down-day comparison. Consolidation context is evaluated separately. |
  | `session` | Body and wick percentages of the daily range, opening gap and close-to-close change versus the previous close (%), and close location within today's low–high range (0–100%, null for a flat bar). |
  | `trend.from_ma{20,50,150,200}_pct` | Signed percentage distance from each simple moving average. |
  | `atr14_pct`, `tightness_pct` | Wilder ATR14 as a percentage of close, and the 5/10-session high-to-low span as a percentage of the window low. |
  | `prior_channels` | High, low and signed close distances (%) for the preceding 20/55 sessions. A positive distance from the prior high identifies a close above the channel. Today's bar is excluded from the boundaries. `undercut_reclaimed` requires a low below the channel and a close back above its lower edge. |
  | `volume_to_prior_mean` | Latest volume divided by the mean of the preceding 5/20/50 sessions. |
  | `relative_strength.excess_return_pp` | Symbol price return less benchmark price return over 63/126/252 sessions, in percentage points, using matched endpoints. |


- **ftd** evaluates one index or ETF per call (default `^GSPC`). A correction
  requires a 3% decline from a closing high in the prior 40 sessions and
  three down closes. After a correction low, an up close or an upper-half
  close starts the rally. A close below day one's low ends the attempt.
  Defaults qualify days 4–10 on a gain of at least 1.25% and higher volume
  than the prior session. Events record invalidation on a close below the
  FTD low or supersession by a fresh correction. The last 25 sessions include
  distribution days (loss of at least 0.2% on higher volume) and stalling
  candidates (0–0.4% gain on higher volume, closing in the lower half).
  `distribution_pressure` counts active events with age ≤5/15/25 sessions
  (today is zero, so age 25 includes one extra session versus `distribution_days_25`).
  A subsequent close at least 5% above the event close retires it permanently.
  Counts are null when history or volume is incomplete.
- **vcp** reports the latest consecutive high-to-low legs with decreasing
  depths and rising lows. By default two
  legs and a final depth at most 10% qualify. Subsequent closes above the pivot
  flag a breakout, and a breach of the final low flags invalidation. The
  report includes each leg's dates, depth, duration and volume relative to
  its preceding 50 sessions. Trend checks, relative strength versus
  `--benchmark`, 5/10-session tightness and volume dry-up are available as
  separate evidence for the caller's filters.
  `--pivot-basis range` uses the highest high from the first leg's high through
  the last leg's low. The default `last` uses the final leg's high. Each leg
  reports mean volume, its ratio to the prior leg and whether its lowest volume
  fell below the preceding 20-session minimum. `declining_leg_volume` checks
  strict sequential decreases. For a valid setup, `breakout` records the first
  close above the selected pivot from the final low's confirmation onward,
  volume vs the prior 20 sessions, close location and next close when available.
  The CLI reports price and volume evidence separately from market-wide rankings.

### Trading stage analysis

```bash
ofclient stage NVDA --history
ofclient stage AAPL --as-of 2026-04-02
ofclient stage NVDA AMD AAPL SPY --stage 2
ofclient stage NVDA AMD AAPL SPY --maturity middle
ofclient stage AAPL MSFT --benchmark QQQ --stage 0
```

The CLI uses up to 260 complete NYSE weeks. At least 35 weeks are required.
`as_of` is the last closed session of the most recent complete week through
the requested cutoff. The daily checks and benchmark use that same date.
`bars_used` counts daily bars and `weeks_used` counts full weeks.

The Weinstein-inspired estimate uses the weekly close and the percentage
change in the 30-week simple moving average over four weeks. These are
heuristic thresholds, not calibrated probabilities.

| Stage | Phase | Weekly candidate rule |
|---|---|---|
| 1 | `basing` | Flat and near the average after the last confirmed decline. |
| 2 | `advancing` | Close above the average and its four-week change above +1%. |
| 3 | `topping` | Flat and near the average after the last confirmed advance. |
| 4 | `declining` | Close below the average and its four-week change below −1%. |
| null | `transitional` | Other combinations, including flat prices without a known prior direction. |

Flat means a change within ±1%. Near means a close within ±10% of the
average. Two consecutive observations of the same candidate confirm a
change, including a move to transitional. On the first divergent week
`transition` is `pending` and `stage` retains the previous classification.
Inspect `candidate_phase` and `candidate_weeks`. Otherwise `transition` is
`confirmed` for stages 1–4 or `unresolved` for transitional.

`--history` adds the observed changes in chronological order. Dates mark
confirmation, including the first classification in the window. `previous_stage`,
`stage_since` and `weeks_in_stage` describe observed changes only. The initial
transition date and duration can be unknown. Earlier history outside the
window and subsequent provider corrections can affect historical comparisons.

- `weinstein` includes the price, average, slope, distance, last directional
  stage, 20-week range break, relative volume and confirmed weekly swings.
  Range, volume and swings provide context and do not change the label.
- `minervini.checks` uses the six daily price tests shared with VCP. These
  compare close > SMA50 > SMA150 > SMA200 as three separate tests, check
  that SMA200 rose over 20 sessions, require a close at least 30% above
  the 252-session low and within 25% of the high. Missing tests are null
  and excluded from `evaluated`. `passed` counts true tests.
- `relative_strength` compares closes to `--benchmark` (SPY by default).
  Missing benchmark data leaves the stage intact with a warning.
  `minervini.rs_rating` is null because no market-wide ranking is computed.

#### Stage transitions and daily VCP

```bash
# Entered Stage 2 from Stage 1 during the last 12 complete weeks
ofclient stage AAPL NVDA AMD --from-stage 1 --to-stage 2 --within 12 --vcp

# Entered Stage 2 recently and still in Stage 2
ofclient stage AAPL NVDA AMD --to-stage 2 --within 8 --stage 2

# Pending changes at the cutoff, including the candidate phase
ofclient stage AAPL NVDA AMD --transition pending

# Currently contracting in Stage 2
ofclient stage AAPL NVDA AMD --stage 2 --vcp-state contracting

# A breakout was visible when Stage 2 was confirmed
ofclient stage AAPL NVDA AMD --to-stage 2 --within 52 --transition-vcp-state broken_out
```

- `--within N` selects symbols with a confirmed change in the last 1–225
  complete NYSE weeks, including the cutoff week. The first classification
  has no known predecessor and is excluded. `--from-stage` and `--to-stage`
  filter the same change, with 0 representing transitional. Either option
  defaults to one week unless `--within` or `--stats` is set. A 1 → 0 → 2 path does
  not qualify as a direct 1 → 2 change.
- `matched_transitions` lists all qualifying changes, oldest first.
  `--history` additionally retains the unfiltered timeline. For coverage
  check `metadata.by_symbol[SYMBOL].transition_weeks_available`.
  `--stage`, `--maturity` and `--transition pending|confirmed|unresolved`
  independently restrict the current result. A pending candidate alone
  does not trigger a historical change.
- `--vcp` adds `vcp` at the cutoff and on each matched change. This uses
  daily bars through the respective week end, a trailing 400-calendar-day
  window, swing width 3, at least two contractions, a 10% final depth limit
  and the last leg high as pivot. The stock history is fetched once and
  extended when an older change needs more data. The weekly classification
  window stays unchanged. Relative strength remains a separate cutoff field.
- `--vcp-state` filters the cutoff. `--transition-vcp-state` filters the
  change date and also uses one week unless `--within` or `--stats` is set. Both imply
  `--vcp` and accept `contracting`, `broken_out`, `invalidated` or
  `no_pattern`. A `broken_out` state can persist after the trigger.
  Inspect `vcp.breakout.date` for the actual breakout session.

#### Returns after confirmed stage changes

```bash
ofclient stage AAPL --stats --as-of 2026-06-30
ofclient stage NVDA AMD --to-stage 2 --within 104 --stats --benchmark QQQ
ofclient stage NVDA --stats | jq '.data.results.NVDA.transition_stats.by_pair["0->2"]'
```

`--stats` scans the last 225 completed weeks by default. Set `--within`
to override this even when using transition filters. Only symbols with
matching changes appear in `data.results`. Each symbol's `transition_stats`
summarizes its `matched_transitions` overall and by direct pair in `by_pair`
(0 means transitional). Current-stage and current-VCP filters select symbols
at the cutoff, so they can bias a historical comparison.

`count` includes every matched change. Under `horizons`, keys `4`, `13`
and `26` measure weeks after the confirmation close. Each includes
`samples` with a complete path through the cutoff, arithmetic
`mean_return_pct`, the strictly positive share `positive_rate_pct`, and
`worst_drawdown_pct` (most negative peak-to-trough change in weekly closes
including the confirmation close). With zero samples these metrics are null.
Paths may overlap and continue through later stage changes. These price
returns exclude dividends and trading costs.

Each horizon also has a `relative` object, overall and under each pair.
`transition_stats.benchmark` defaults to SPY. Set `--benchmark` to change
both this comparison and cutoff relative strength. The benchmark does
not affect stage classification. Only exact confirmation and end dates
with validated benchmark coverage enter `relative.samples`. Its
`mean_return_pct` and `mean_benchmark_return_pct` use that same subset.
`mean_excess_return_pp` averages stock return minus benchmark return in
percentage points. `outperformance_rate_pct` counts strictly positive
differences as wins, including ties in the denominator. Missing benchmark
coverage raises a warning and leaves absolute statistics intact. Zero
paired samples give null comparison metrics.

#### Stage 2 base count

During the current confirmed Stage 2, `base_count` counts independent daily
consolidations that broke out on or after `stage_since`. Each entry in
`bases` has a sequence number, breakout date, close, volume relative to
the preceding 20 sessions and a list of `setups` with pattern, start date
and pivot. A single breakout can satisfy several patterns.

- The daily close must cross above the pivot of a flat base, bull flag,
  high tight flag, double bottom, cup with handle or VCP. Swing width is
  three. VCP uses at least two contractions, a final depth of at most 10%
  and the final leg high as pivot.
- Each scan uses up to 400 calendar days. The first setup can begin before
  stage confirmation. The scanner checks up to 400 calendar days of earlier
  breakouts to exclude follow-on highs. Each breakout resets the search
  to the next session. Same-day matches count once. A later failure does
  not remove a historically observed breakout.
- `stage_2_maturity` is `early` for 1–2 bases, `middle` for 3–4 and `late`
  for 5 or more. Zero observed bases leaves maturity null. Outside Stage 2
  both fields are null and `bases` is empty. These labels describe observed
  counts, which can be incomplete near the start of available history.
- `--maturity early|middle|late` implies `--stage 2`. Combining it with a
  different stage returns `INVALID_ARGUMENT`.

Multiple symbols or any stage, transition or VCP state filter return `data.results` and
`data.errors` by symbol. Filter on 1–4 or use 0 for transitional.
Filtering uses the retained stage during a pending change. A successful
scan with no matches returns empty results. `metadata.by_symbol` retains
coverage even for filtered symbols. Check `metadata.partial` for failures.
A single ticker with `--vcp` or `--history` alone keeps the single-symbol shape.

### Scan several price patterns at once

```bash
ofclient patterns NVDA
ofclient patterns NVDA --include vcp,flat-base --as-of 2026-09-11 --pivot-basis range --min-contractions 3
ofclient patterns AMD --include bull-flag,high-tight-flag
ofclient patterns NVDA --include breakout,double-bottom,cup-with-handle,undercut-rally
```

By default, `patterns` runs 79 detectors on one price history. Use comma-separated
names in `--include` to select a subset. VCP, relative strength and PEAD share a
benchmark (default SPY). The pivot width also applies to cups, double bottoms and swing analysis.
The VCP result shares its fields with `ofclient vcp`.

| JSON path | How to use it |
|---|---|
| `data.as_of`, `data.bars_used` | Check the actual session and available history. |
| `data.params.include` | See the selected names in output order. |
| `data.patterns[NAME].state` | Inspect each detector independently. Multiple patterns can match. `insufficient_data` indicates missing history. `no_pattern` means no qualifying setup was found. |
| `data.warnings`, `metadata` | Check volume and benchmark limitations, sources, filled sessions and split coverage. |

For example, list each detector and its state with `jq`:

```bash
ofclient patterns NVDA --format json | jq '.data.patterns | map_values(.state)'
```

| Pattern | Daily price rules |
|---|---|
| `flat-base` | 25–50 sessions, high-to-low depth ≤15%, overlapping price ranges in the first and last halves. |
| `bear-flag` | Closing loss ≥25% over 1–20 sessions, then a 5–25 session flag recovering at most half the decline. |
| `bull-flag` | Closing gain ≥25% over 1–20 sessions, then a 5–25 session flag retracing at most half of the advance. |
| `high-tight-flag` | Closing gain ≥100% over 20–40 sessions, then a 5–20 session flag with high-to-low depth ≤25%. |

For flat bases and flags, the longest qualifying trailing window wins.
A bullish flag starts at its pole's closing high. Its pole starts at the lowest
eligible close and no later flag close may exceed the starting close.
The scan compares today's close with yesterday's range first. A close above
the high gives `broken_out` and a close below the low gives `invalidated`
on that session. Bear flags reverse the rule, using the pole decline from a
closing high to a closing low and testing for a close below flag support.
Otherwise the scan reports `consolidating` or `no_pattern`
using today's window. The event includes volume relative to the prior 20
sessions. The setup includes dates, pivot, low, depth and mean volume in the
last half divided by the first half (middle bar omitted for odd lengths).
Volume is supporting evidence and missing volume ratios are null.

#### Categories and matches

```bash
ofclient patterns NVDA --category momentum --matched-only
ofclient patterns AMD --include double-top,bear-flag,falling-wedge
ofclient patterns NVDA --category pullback --matched-only
ofclient patterns AMD --category compression --as-of 2026-09-11
ofclient patterns AAPL --category trend --include power-trend,ma-cross
```

Choose one category. Combining it with `--include` takes the intersection.
An unknown name or empty selection returns `INVALID_ARGUMENT`. The optional
`earnings` category requires `--earnings-session`.
Discover the mapping under `patterns.categories` in the `patterns` entry
of `ofclient capabilities`.

| Category | Detectors |
|---|---|
| `confluence` | `trend-alignment`, `trend-conflict`, `weekly-base-daily-breakout`, `weekly-uptrend-daily-pullback`, `multi-timeframe-compression`, `multi-timeframe-rs`, `support-confluence`, `resistance-confluence` |
| `momentum` | `pocket-pivot`, `momentum-burst`, `52-week-high`, `gap-and-go`, `breakaway-gap` |
| `pullback` | `ema-pullback`, `ma50-bounce`, `ma-reclaim`, `volume-dry-up`, `first-pullback` |
| `levels` | `support-bounce`, `resistance-rejection`, `sr-flip`, `breakdown`, `breakdown-retest`, `gap-fill`, `gap-support`, `level-hold` (requires `--level`) |
| `candlestick` | `engulfing`, `hammer`, `shooting-star`, `morning-star`, `evening-star`, `outside-reversal`, `key-reversal`, `island-reversal` |
| `growth` | `three-weeks-tight`, `tight-closes`, `ascending-base`, `base-on-base`, `buyable-gap-up`, `climax-top`, `late-stage-failure`, `distribution-cluster` |
| `channel` | `price-channel`, `channel-breakout`, `rectangle` |
| `volume` | `obv-divergence`, `volume-climax` |
| `relative` | `rs-lead`, `rs-divergence`, `rs-breakdown`, `bearish-rs-divergence` |
| `earnings` | `earnings-gap`, `earnings-power-gap`, `pead` |
| `trend` | `swing-structure`, `anchored-vwap`, `power-trend`, `ma-cross` |
| `compression` | `nr4`, `nr7`, `inside-day`, `inside-week`, `bb-squeeze`, `ttm-squeeze`, `atr-contraction`, `volatility-expansion` |
| `base` | `vcp`, `flat-base`, `bull-flag`, `high-tight-flag`, `cup-with-handle`, `triangle`, `bear-flag`, `rising-wedge`, `falling-wedge` |
| `breakout` | `breakout`, `trendline-breakout` |
| `reversal` | `undercut-rally`, `double-bottom`, `double-top`, `triple-top`, `triple-bottom`, `bull-trap`, `bear-trap`, `failed-breakdown`, `exhaustion-hammer`, `spring`, `upthrust`, `head-and-shoulders`, `rsi-divergence`, `macd-divergence` |

`--matched-only` omits `no_pattern`, `insufficient_data`, `invalidated`,
`mixed` and `flat`. It retains developing setups and detected events such as
`failed_breakout`. An empty `data.patterns` object is a successful scan.
Check `metadata.insufficient_data` for skipped detectors and `data.params.include`
for all requested names.

#### Daily and weekly confluence

```bash
ofclient patterns NVDA --timeframe both
ofclient patterns AAPL AMD --category confluence --within 5 --matched-only
ofclient patterns NVDA --include support-confluence,resistance-confluence --pivot-width 2
```

`--timeframe both`, `--category confluence` or an explicit list of confluence
names selects cross-timeframe analysis. Run these eight checks separately
from single-timeframe scans. Each daily cutoff uses the same trailing
400-calendar-day history for daily and completed weekly bars. `weekly_as_of`
identifies the last complete week. Replay counts daily sessions. States are
`matched`, `no_pattern` and `insufficient_data`.

- `trend-alignment` requires both closes above their respective SMA10 above
  SMA30, or both below SMA10 below SMA30. `trend-conflict` requires opposite
  directions. Mixed ordering qualifies for neither.
- `weekly-base-daily-breakout` requires a daily close crossing above the pivot
  of a 25–50 week flat base completed before the breakout day.
- `weekly-uptrend-daily-pullback` requires the weekly uptrend above, a
  lower daily close and a daily low touching or crossing SMA20 with a close above it.
- `multi-timeframe-compression` requires the last five average high–low
  ranges to be at most 75% of the preceding 15-bar average on both scales.
- `multi-timeframe-rs` compares the stock/benchmark closing ratio over 20
  sessions and 13 weeks. Both percentage changes must have the same nonzero sign.
- `support-confluence` compares the nearest confirmed daily and weekly swing
  lows below the daily close. `resistance-confluence` compares the nearest
  highs above it. The daily price must be within 1% of the weekly price.
  `--pivot-width` applies independently to both scales.

#### Batch screens and historical outcomes

```bash
ofclient patterns AMD NVDA AAPL --category growth --matched-only
ofclient patterns NVDA --include breakout --within 60 --lifecycle
ofclient patterns AAPL --include breakout,vcp --within 252 --stats
ofclient patterns AAPL --include spring,upthrust --stats --within 756
```

Multiple arguments return `data.results[SYMBOL]` and `data.errors[SYMBOL]`.
Duplicate tickers run once. `metadata.requested` lists unique tickers,
`metadata.by_symbol` holds successful coverage and `metadata.partial`
flags errors. With `--matched-only`, symbols without matches are omitted
from results but retain metadata. A shared benchmark uses one history fetch.
If every symbol fails, the first error becomes the command error.

Use `--within` of at least 2 with either option below.

- `--lifecycle` adds a per-detector `lifecycle` list with the first observed
  `date` and `state`, then each state change. It preserves detector-specific
  states such as `broken_out`, `retested` and `failed_breakout`. It does not
  infer events before the window or identify distinct setups in one state.
- `--stats` allows up to 1,260 bars subject to provider and calendar coverage.
  Select a few detectors for long scans. `stats` counts `matching_bars`,
  `evaluated_bars` and consecutive matching `runs`. `match_rate_pct` is the
  share of evaluated bars matching, or null with no usable bars. The first observed close
  of each run anchors raw returns. Unavailable bars interrupt runs.
  `horizons` has keys 1, 5, 10 and 20 in the selected bar unit. Each reports
  `samples`, `mean_return_pct`, `positive_rate_pct` and `worst_drawdown_pct`
  (most negative peak-to-trough close change across complete paths).
  Incomplete paths are excluded and empty metrics are null. Paths can overlap.
  These descriptive statistics omit dividends, costs and trading rules.
  Source revisions can affect replays.

#### Dated events versus consecutive matches

For detectors listed in `patterns.events.detectors` in `ofclient capabilities`,
a window of at least two bars adds `event_dates`. A date counts only if the
detector reported the trigger on that very bar. A breakout already active
at the start of a replay contributes no new event until a fresh trigger.
A retest or failure does not repeat the original breakout. Dedicated
`first-pullback`, `breakdown-retest` and `late-stage-failure` scans count
their own retest or failure dates.

With `--stats`, `event_count` and `event_horizons` under `stats` use these
trigger closes. The existing `runs` and `horizons` still use consecutive
matches. For example, a breakout, failure and fresh breakout on adjacent
bars produce one run and two breakout events. Counts are per detector.
A rolling range can generate multiple trigger dates. Use `stage` for
non-overlapping Stage 2 bases across detectors. Detectors without a dated
trigger omit the event fields.

#### Benchmark comparisons and cutoff stage filters

```bash
ofclient patterns NVDA AMD --include vcp --stage 2 --matched-only
ofclient patterns AAPL --include breakout --within 252 --stats --benchmark QQQ
```

`patterns --stats` uses the same paired `relative` fields as
[`stage --stats`](#returns-after-confirmed-stage-changes). Check
`stats.benchmark` (default SPY). Each run horizon, event horizon and
corresponding `by_stage` group uses the exact same start and end closes
for both symbols. The extra benchmark history request is shared across a
batch. Missing coverage reduces `relative.samples`. A failed benchmark
leaves absolute outcomes available for detectors that can run without it.

`--stage` selects symbols by the latest confirmed weekly stage at the
cutoff. Use 1–4 or 0 for transitional. Fewer than 35 complete weeks gives
`unknown`, which matches no filter. A single excluded ticker returns an
empty `patterns` object. Batch scans omit it but keep `metadata.by_symbol`.
Check `cutoff_stage` (string) and `stage_matched` in the ticker's metadata.
This selects the entire replay by the final stage, which can bias historical
comparisons. Use `--by-stage` alone to group by the stage known on each
signal date across all tickers.

#### Historical outcomes by trading stage

```bash
ofclient patterns NVDA --include vcp,breakout --within 756 --by-stage
ofclient patterns AAPL AMD --category growth --within 252 --by-stage
```

`--by-stage` implies `--stats` and requires `--within 2–1260`. Python and
MCP accept `by_stage=True` and `"by_stage": true` respectively. Each detector
keeps its overall statistics and adds `stats.by_stage` keyed by the stages
observed in the window. Keys 1–4 follow `ofclient stage`, 0 means transitional
and `unknown` marks unavailable history (including fewer than 35 full weeks).

The label at each close uses only completed weeks through that date, up to
260 weeks. The additional daily history is used for staging only. Each bar
counts toward its own stage's match rate. A consecutive run belongs to its
first observed bar's stage, even across a later transition. For dated events,
`event_stages` maps trigger dates to stages. Compare
`stats.by_stage["2"].event_horizons["20"]` with the same field under
`"3"` for 20-bar returns after independent triggers. Check `samples` in
each group. Return paths may cross stages and are truncated only by the
overall cutoff, with incomplete horizons excluded.

#### Python and MCP stage and pattern scans

```python
from onefinance import OneFinanceClient

with OneFinanceClient() as client:
    snapshot = client.get_stage("NVDA", history=True)
    print(snapshot["data"]["stage"])
    changes = client.get_stage("NVDA", to_stage=2, stats=True, benchmark="QQQ")
    print(changes["data"]["results"].get("NVDA"))
    scan = client.get_patterns("NVDA", include="vcp", stage=2, within=60, stats=True)
    print(scan["data"]["patterns"], scan["metadata"])
```

Both methods take one ticker and ISO date strings. Use the same arguments
with `await` on `AsyncOneFinanceClient`. The read-only MCP tools `get_stage`
and `get_patterns` return the CLI envelope. Stage uses `with_vcp=True` for
`--vcp` and counts `within` in completed weeks. Filters or stats put stage
results under `data.results`, with errors under `data.errors`. Patterns uses
the selected bar timeframe and comma-separated `include`. For example, pass
`{"symbol":"AMD","include":"breakout","within":60,"stats":true}`.
Use `ofclient capabilities` for names, categories and output fields.

#### Weekly scans

```bash
ofclient patterns NVDA --timeframe weekly --category base --within 4
ofclient patterns AAPL --timeframe weekly --include inside-week,three-weeks-tight,52-week-high
ofclient patterns SPY --timeframe weekly --level 600 --include level-hold --as-of 2026-04-02
```

Only `patterns` accepts `--timeframe daily|weekly|both`. Daily is the default.
Weekly mode runs 78 detectors by default. Use `inside-week` in place of
`inside-day`. Earnings scans and earnings anchors require daily bars.
Explicitly requesting a daily-only detector on weekly data returns
`INVALID_ARGUMENT`. The optional `level-hold` works in either mode.

- The cutoff is the last session of the most recent complete NYSE week.
  A Wednesday cutoff normally rolls back to the previous Friday. A Thursday
  before a Friday market holiday counts as a week end. Use that final trading
  date for an explicit `--anchor`.
- Weekly bars use the first open, highest high, lowest low, last close and
  summed volume. One unavailable volume makes the weekly volume unknown.
  Price validation and gap checks run on the underlying daily history.
- Each scan uses up to 260 full weeks. The same aggregation applies to the
  benchmark. `data.params.timeframe` is `weekly`, `data.bars_used` counts
  weekly bars across the replay and `metadata.daily_bars_used` counts the
  underlying daily bars. Match dates use the final session of each week.
- Read bar counts in the rules below, including `--pivot-width`, moving
  averages and fields named `sessions`, as weeks. Fixed numeric windows
  retain their values, so VCP's `high_252` and the RS lead comparison use
  252 weeks. The `52-week-high` detector uses the preceding 52 weeks.
  High/low VWAP anchors use the latest 52 weeks including the cutoff.
  Weekly VWAP uses weekly typical prices. Daily thresholds carry over
  unchanged and have not been calibrated separately on weekly data.

#### Recent matches

```bash
ofclient patterns NVDA --include spring,upthrust --within 5 --matched-only
ofclient patterns AAPL --category growth --within 5 --as-of 2026-09-21
```

`--within N` scans 1–60 completed bars (up to 1,260 with `--stats`) ending at the inclusive
`--as-of` cutoff. The default of 1 preserves the single-session output.
For larger windows, `--matched-only` keeps any detector that matched at
least once. Each detector reports the following fields.

| Field | Meaning |
|---|---|
| `state` and evidence | Latest match in the window, or the cutoff result if none matched. |
| `matched_on` | Latest matching session, or null. |
| `match_dates` | All matching sessions, oldest first. An ongoing setup can appear on multiple dates. |
| `current_state` | State on the cutoff session, even if the previous match has since failed. |
| `current` | Cutoff evidence when `current_state` differs from `state`. |

A match date records when a scan qualified. Check the detector's event
dates for when a breakout or other underlying event began. Each cutoff
uses its own trailing 400-calendar-day or 260-week history. The CLI fetches the combined
window once per symbol and reuses benchmark and earnings data.
`data.bars_used` counts the combined symbol history. `metadata.window_start`
is the first scanned session. `metadata.unavailable_sessions` lists dates
with insufficient inputs per affected detector. A shorter trading history
than the requested session count returns `INSUFFICIENT_DATA`.

#### Growth setups

```bash
ofclient patterns NVDA --category growth --matched-only
ofclient patterns AAPL --category channel --pivot-width 3
ofclient patterns NVDA --category volume
ofclient patterns AMD --include triple-top,triple-bottom,rs-breakdown,bearish-rs-divergence
```

These daily screens use the following working definitions. Pattern names
describe price and volume conditions and carry no trade recommendation.

- `three-weeks-tight` requires each of the last two weekly close changes
  to be within ±1.5%. Only complete NYSE weeks count, including shortened
  holiday weeks. `tight-closes` requires the highest of five daily closes
  to be at most 2% above the lowest.
- `ascending-base` checks the last six confirmed pivots for three high-to-low
  declines of 5–20% with rising highs and rising lows. The latest close must
  hold the final low.
- `base-on-base` looks for a close above a 20-session range of at most 15%
  depth, then 10–30 sessions entirely above or at that level with depth
  ≤10%. The breakout and subsequent highs must stay within 20% of the level.
- `buyable-gap-up` tracks the latest opening gain ≥5% on at least 1.5 times
  prior 20-session mean volume for 20 subsequent sessions. Any low below
  the gap day's low changes `holding` to `invalidated`.
- `climax-top` requires a new 20-session high, a 20-session gain ≥25%,
  a five-session gain ≥10% exceeding the preceding five-session gain,
  and both volume and range at least twice their prior 20-session means.
- `late-stage-failure` uses the existing `breakout` window. The breakout
  close must be at least 30% above the preceding 50-session low. Today must
  be the failure session with a close below SMA50. This proxy does not count
  prior base stages.
- `distribution-cluster` counts declines of at least 0.2% on higher volume
  than the previous session. Three or more in ten sessions qualify.

#### Channels, triple reversals and volume

- `price-channel` projects lines through the last four alternating pivots
  confirmed before today. Both slopes must have the same sign and the
  final width must stay within 20% of the initial width. When each pair of
  highs and lows differs by at most 1%, use their outer extremes as horizontal
  boundaries. `rectangle` accepts only this horizontal case. Prior closes
  from the first pivot must stay inside. `channel-breakout` matches only
  the first close outside either boundary.
- `triple-top` and `triple-bottom` use five alternating confirmed pivots.
  Three tests must lie within 3% of one another, with intervening reversals
  of at least 5% from each preceding test. A close beyond both intervening
  extremes confirms the reversal. A close beyond the three tests in the
  opposite direction invalidates it.
- `obv-divergence` compares on-balance volume at the last two confirmed
  swing highs or lows. Higher highs with lower OBV are bearish, lower lows
  with higher OBV bullish. `volume-climax` requires at least three times the
  previous 20-session mean volume.
- `rs-breakdown` requires a new 252-session closing ratio low while price
  holds above its previous 252-session low. `bearish-rs-divergence` requires
  a new 20-session benchmark high while the stock stays below its own
  prior high. Both use `--benchmark` and require aligned dates.

#### Support, resistance and gaps

```bash
ofclient patterns NVDA --category levels
ofclient patterns NVDA --category levels --level 150
ofclient patterns NVDA --include level-hold --level 150
ofclient patterns SPY --category candlestick --matched-only
```

Use a positive, finite `--level` on the same price basis as the daily bars.
It overrides horizontal and breakdown levels and adds `level-hold` to the
default and `levels` scans. With an explicit `--include`, only listed names
run. Gap scans always use actual price gaps.

- `level-hold` reports `above` or `below` after at least three consecutive
  closes strictly on one side. An equal close resets the count. The streak
  is limited to the fetched history.
- `support-bounce` and `resistance-rejection` use the latest qualifying
  confirmed swing low or high with at least one earlier same-kind pivot
  within 1%. Both must be confirmed before today. A specified level skips
  the pivot requirement. Both yesterday and today must close on the held
  side. Today's low must reach within 1% of support or pierce it, or its
  high must do the equivalent at resistance.
- `sr-flip` requires the same test after crossing a former resistance or
  support on a closing basis in the preceding 20 sessions. The cross must
  occur on or after pivot confirmation.
- `breakdown` tracks a close below the prior 20-session low or specified
  price for up to 20 more sessions. The original level stays fixed. A close
  back at or above it invalidates the event. `breakdown-retest` matches
  only on the first subsequent high reaching the level with a close below.
- `gap-fill` lists the first penetration and first complete fill of each
  prior high–low gap in `events`. The newest affected gap sets the state.
  `gap-support` requires a test of an unfilled upside gap from above, a low
  strictly above the lower boundary and a close above the upper boundary.

#### Candlestick geometry

Matches include the candles, body and wick fractions of each range,
five-session price change before the formation and final volume relative
to the prior 20 sessions. Trend and volume are context only. Missing context
is null. All comparisons use completed daily bars.

- `engulfing` requires an opposite, strictly larger body covering the
  entire previous nonzero body.
- `hammer` and `shooting-star` require a nonzero body at most 30% of range,
  a lower or upper wick respectively at least twice the body, and an
  opposite wick at most 10% of range.
- `morning-star` starts with a down body at least half the range. The
  middle body is at most a third as large and lies at or below the first
  close. The final up candle closes above the first body's midpoint.
  `evening-star` reverses these comparisons.
- `outside-reversal` exceeds both prior extremes and closes outside the
  prior range. `key-reversal` undercuts the prior 20-session low and
  closes up, or exceeds the prior 20-session high and closes down.
- `island-reversal` isolates 1–10 sessions entirely above or below both
  flanking ranges. The shortest qualifying island wins.

#### Momentum and price reversals

These daily screens use explicit thresholds. Relative volume compares the
latest session with the prior 20-session mean unless specified otherwise.

- `pocket-pivot` requires an up close on volume above every down day's volume
  in the preceding ten sessions, a prior ten-session depth ≤15%, a close
  above SMA50 and a close from SMA10 through 5% above it. With no usable
  down-day volume comparison the result is `insufficient_data`.
- `momentum-burst` requires a gain ≥4%, a high–low range ≥1.5 times the
  prior 20-session mean range and relative volume ≥1.5.
- `52-week-high` compares the close with the highest high in the preceding
  252 sessions. Only a strictly higher close qualifies.
- `gap-and-go` requires an opening gain ≥2% over the previous close, a close
  above the open in the upper quarter of the day's range and relative volume ≥1.5.
- `breakaway-gap` requires the entire session above the prior 20-session
  high, prior range depth ≤15% and relative volume ≥1.5.
- `spring` requires a low below the prior 20-session range and a close
  strictly inside that range in the upper half of today's bar.
  `upthrust` requires a high above the range and a close back inside in
  the lower half. Both require two prior tests within 1% of the relevant
  boundary at least three sessions apart. A bar breaching both sides is
  excluded. Volume is evidence only. These rules do not assign Wyckoff phases.
- `bull-trap` and `bear-trap` detect today's first close back across a
  prior 20-session boundary within three sessions of a close above resistance
  or below support, respectively. `failed-breakdown` permits five sessions
  below support before recovery, including the recovery session. Rules can overlap.
- `exhaustion-hammer` requires a prior five-session loss ≥5%, lower wick
  ≥60% of today's range, upper wick ≤15% and relative volume ≥1.5.
- `double-top` mirrors double bottom with two highs within 5%, 10–65 sessions
  apart. The intervening low must be at least 10% below the lower peak.
  A close below that neckline confirms the breakdown. A close above both
  peaks invalidates the setup.
- `rising-wedge` and `falling-wedge` require four alternating confirmed
  swings with both projected boundaries rising or both falling. Their gap
  must shrink and remain positive. The event records which side broke on
  a closing basis. A newly confirmed swing preserves a same-day break of
  the preceding wedge.

#### Pullbacks and moving averages

Each rule evaluates the last completed session. EMAs start with an SMA seed.

- `ema-pullback` checks EMA10 and EMA21. The average must rise over five
  sessions, yesterday must close above it, and today's low must touch or
  cross it with the close back above.
- `ma50-bounce` requires a touch and close above SMA50 after ten sessions
  with lows above their respective SMA50.
- `ma-reclaim` lists EMA21, SMA50 and SMA200 crossed from a close at or
  below to a close above. It requires 201 closes for all three comparisons.
- `volume-dry-up` requires a negative five-session return and average volume
  below 75% of the preceding 20-session mean.
- `first-pullback` matches only on the first successful retest of the
  `breakout` level, with lower volume than on the breakout day.
- `power-trend` counts consecutive closes above EMA21 with EMA21 above
  SMA50 and SMA50 higher than five sessions earlier.
- `ma-cross` reports a `golden_cross` or `death_cross` when SMA50 crosses
  above or below SMA200 on the latest session.

#### Compression and expansion

- `nr4` and `nr7` require a strictly narrower high–low range than every
  other bar in the window. `inside-day` and `inside-week` require a lower
  high and higher low than the previous period. Weekly comparisons use
  the last two complete NYSE weeks, including holiday-shortened weeks.
- `bb-squeeze` compares 20-session Bollinger bandwidth (two population
  standard deviations on each side) with the previous 126 widths. At most
  10% may be as narrow or narrower.
- `ttm-squeeze` checks that both Bollinger bands lie strictly inside
  EMA20 ± 1.5 × Wilder ATR20.
- `atr-contraction` requires Wilder ATR5 ≤ 80% of ATR20.
  `volatility-expansion` requires that contraction yesterday and today's
  true range at least 1.5 times yesterday's ATR20.

#### Swing structure and momentum

```bash
ofclient patterns NVDA --include swing-structure,trendline-breakout,triangle
ofclient patterns AAPL --include head-and-shoulders,rsi-divergence,macd-divergence --pivot-width 3
```

The following scans share confirmed pivots. With the default width of three,
a strict high or low becomes available three sessions later. Use
`confirmed_on` for replay. Results describe the most recent qualifying
relationships between the latest anchors. New pivots can replace them.
Event prices use lines projected in trading sessions. Crossings use closes.

| Pattern | Daily screening rule |
|---|---|
| `swing-structure` | Compare the latest two highs and two lows. HH + HL means uptrend, LH + LL means downtrend. Equal highs/lows are EH/EL. Other combinations are mixed. |
| `trendline-breakout` | First close above descending resistance or below ascending support through the latest pair of highs or lows. Reject lines crossed before the second anchor was confirmed. Return the more recent crossing. |
| `triangle` | Four alternating swings with converging boundaries. Highs or lows within 1% define the horizontal side of ascending or descending triangles. Symmetrical triangles require both sides to move inward by more than 1%. |
| `head-and-shoulders` | Five alternating swings. Shoulders differ by at most 5%, the head extends at least 3% beyond each. Tops break below the neckline and bottoms above it. A close past the head before breakout invalidates the setup. |
| `rsi-divergence`, `macd-divergence` | Higher high with a lower oscillator reading is bearish. Lower low with a higher reading is bullish. Compare RSI14 or MACD DIF (EMA12 minus EMA26) on the two pivot dates, using unrounded values. |

#### Breakouts, reversals and earnings reactions

These are daily screening rules. The fixed history limits the length
of observable setups. Swing highs and lows need `--pivot-width` sessions on
both sides (default 3).

- `breakout` tracks the first close above the prior 20-session high for up to
  20 more sessions. The pivot stays fixed. A touch or undercut that closes at
  or above it is a retest. A close below it ends the breakout. A fresh breakout
  can replace a failed one.
- `undercut-rally` looks for the latest breach of a prior 20-session low in
  the latest six sessions. A close back above that level, even on the breach
  day, reclaims it. A later close below invalidates the reclaim.
- `double-bottom` pairs confirmed lows 10–65 sessions apart within 5% of
  each other. The intervening high must rise at least 10% above the higher low
  and sets the neckline. No intervening low can undercut both bottoms.
- `cup-with-handle` requires swing highs within 5% at least 29 sessions apart,
  depth of 12–35%, a trough in the middle half, and lows in the bottom fifth
  of the cup at least five sessions apart. The initial handle spans five
  sessions or the pivot width, whichever is longer. Its depth is capped at
  12% and one third of cup depth. The right rim sets the pivot.

Cups and double bottoms remain visible for 20 sessions after confirmation.
A close above the pivot records a breakout. A close below the handle low
or lower bottom invalidates the setup.

#### Anchored VWAP and relative strength

```bash
ofclient patterns NVDA --include anchored-vwap --anchor low
ofclient patterns NVDA --category relative --benchmark QQQ
ofclient patterns NVDA --include anchored-vwap --anchor earnings --earnings-session 2026-11-18
```

- `anchored-vwap` weights each session's (high + low + close) / 3 by daily
  volume, including the anchor. This approximates intraday VWAP. The default
  `high` and alternative `low` use the first occurrence of the extreme in
  the last 252 sessions. Other anchors are the current `breakout` event,
  `earnings` (the supplied reaction session), or a trading date in the
  400-calendar-day price window. A close crossing above or below the line
  returns `reclaimed` or `lost`. Missing volume prevents evaluation.
- `rs-lead` returns `leading` when the close-to-benchmark close ratio exceeds
  its prior 252-session high while today's high stays below the stock's
  prior 252-session high.
- `rs-divergence` returns `bullish` when the benchmark undercuts its prior
  20-session low and the stock stays strictly above its own. Both scans
  require aligned trading dates.

#### Earnings reactions and drift

```bash
ofclient patterns NVDA --category earnings --report-date 2026-11-17 --earnings-session 2026-11-18 --as-of 2026-12-18
```

For an earnings reaction, supply `--include earnings-gap --earnings-session YYYY-MM-DD`
with the first session opening after the announcement (the next trading day
for an after-close release). With neither `--include` nor `--category`, the date adds only this
analysis to the default scan. The caller supplies the event date. The CLI
measures the opening gap from the prior close and raw returns from the
reaction close through the cutoff and at 1/5/10/20 sessions. Horizons beyond
`--as-of` are null. These returns include overall market moves.

Select `--category earnings` for all three scans. Only the two additional
scans query the calendar for actual and estimated EPS. They require one
unambiguous report before the open or after the previous session's close.
When timing is missing, supply `--report-date` to assert that pairing, as in
the example above. Conflicting timing, estimated dates or missing EPS yield
`insufficient_data`. Historical EPS uses the provider's current records and
may reflect revisions since `--as-of`.

- `earnings-power-gap` matches an EPS beat with an opening gain of at least
  5% and reaction volume at least twice the prior 20-session average.
- `pead` reports raw returns and excess over the benchmark in percentage
  points at 1/5/10/20 sessions from the reaction close. It returns `positive`
  or `negative` when both five-session returns have the same nonzero sign
  as actual EPS minus estimated EPS. Without the five-session comparison
  the state is `insufficient_data`.

### Reading data quality and recovery signals

`ofclient capabilities` reports `quality_version: 2` alongside the existing 1.0
envelope version. Each command declares its default JSON `data_shape` and
`fields`. For model-backed results, `nullable_fields` lists values that may
be null. Check `by_statement`, `with_expiration` and `batch` for variants.
The `patterns` command entry includes `patterns.default` for daily detector names, `patterns.optional` for detectors requiring extra inputs and `patterns.within`
for the replay limits and output fields. See `patterns.weekly` for the weekly
defaults and exclusions.

Income rows include `net_income_attributable` (parent), `net_income_common`
(after preferred dividends) and `weighted_avg_shares_basic` /
`weighted_avg_shares_diluted` when the provider reports them. `eps_basic` and
`eps_diluted` stay the reported values. Check EPS against `net_income_common`
and the matching weighted share count. Alpha Vantage income statements have
neither common income nor weighted-share fields.

**Reported and adjusted results.** `ofclient adjustments MSFT --limit 1`
and `get_adjustments("MSFT", limit=1)` separate annual Yahoo base values
from vendor-normalized income and EBITDA. EBIT and EBITDA definitions
vary. Neither is a standardized GAAP subtotal. Context includes exceptional
items, tax effects, intangible amortization and same-period stock compensation
with field citations. These lines may overlap and are never added automatically.

To reconcile issuer figures, pass `--disclosures file.json` or a list as
`disclosures` in Python, Async or MCP. Each record must match the ticker,
exact fiscal end and confirmed currency. Use `eps_basic` or `eps_diluted`
per share and `net_income`, `ebit` or `ebitda` in whole currency units. This
fictional example shows signed amounts and source references.

```json
[{"symbol":"ABC","fiscal_date":"2025-12-31","currency":"USD","metric":"eps_diluted",
  "reported":2.0,"adjusted":2.12,"citation":"FY25 release, p. 5",
  "items":[{"category":"amortization","label":"Acquired technology","amount":0.15,"citation":"p. 5 row 2"},
           {"category":"tax","label":"Tax impact","amount":-0.03,"citation":"p. 5 row 3"}]}]
```

Categories are `exceptional`, `amortization`, `sbc`, `tax` and `other`.
Inspect `issuer`, `exclusions` and the residual (adjusted minus base and
signed items). `reconciled` checks arithmetic and the vendor base to half
a cent with a small floating point tolerance. Verify the supplied citations
separately. Missing disclosures stay missing.

**Growth and profitability.** `ofclient trends MSFT --limit 3` and
`get_trends("MSFT", limit=3)` return up to three regular fiscal years
followed by three discrete quarters from EDGAR. Read `periods[].metrics`
as fractions except YoY acceleration versus the preceding period in
percentage points (`_pp`) and margin changes in basis points (`_bps`).
Growth needs consecutive periods and a positive base. Three-year CAGR
needs two positive endpoints. Incremental margins divide the change in
profit by positive YoY revenue growth in currency units. Annual ROE and
cash conversion use parent income divided by average parent equity and
operating cash flow divided by positive parent income, respectively.
ROIC divides operating income after effective tax (0–100%) by average
parent equity plus debt less cash. Both capital endpoints must be
positive. See `comparisons`, `exclusions` and `errors` for coverage.

Check `ofclient trends AAPL --limit 1 --fields periods.0.roic_debt` for
the opening and closing debt balances, input citations and missing fields.
A reported total takes priority. A derived balance needs non-overlapping
components from the same filing and issuer. Current debt and long-term
debt can both include current maturities. Commercial paper alone cannot
establish total short-term borrowings. Separate lease liabilities are
not added to the reported debt scope. Comparable totals and component
sums use the statement check tolerance of 0.5%. Conflicting or incomplete
balances leave ROIC null. ROE can still be available.

Add `--debt-notes` or `debt_notes=True` to check the cited 10-K when debt
is incomplete. This can fetch full filings. `note_evidence` shows what the
debt note and balance sheet prove about short-term borrowings at that date.
Its `scope_status` covers short-term borrowings only. The balance stays
incomplete if long-term debt is missing or the filing does not exclude other
borrowings. A zero balance under one credit facility is not enough. Cited
filings outside the recent SEC window give `missing_document`.
`leases` reports finance and operating lease liabilities separately.
`disjoint` means the filing places them outside debt lines. `overlaps_debt`
means a debt line can already include them. ROIC never adds leases to debt.
`scan` does not read debt notes, so its ROIC can be null when `trends
--debt-notes` has a value.

**Earnings quality.** Use `ofclient trends AAPL --quality --limit 4` or
`get_trends("AAPL", quality=True, limit=4)` in Python, Async or MCP.
This adds quarterly balance sheets and discrete cash flows to the EDGAR
queries. To inspect a smaller result, use either command below.

```bash
ofclient trends AAPL --quality --limit 4 --fields quality.quarters
ofclient trends MSFT --quality --limit 4 --fields quality.periods.0.net_to_cash
```

Each `quality.periods[]` row identifies its dates, day count and currency.
`inputs` retains values and filing citations, including components of
derived quarters. Check `exclusions` for absent or incompatible evidence.

- `operating_to_net` starts at operating income, adds nonoperating income
  and subtracts tax expense. Separate net interest enters only when needed
  to reconcile to reported pretax income. `earnings_field` identifies the
  selected profit measure. Consolidated `ProfitLoss` takes priority when
  available. Otherwise verify the scope of the cited `net_income` fact.
- `net_to_cash` uses signed cash effects from matched facts. Increases in
  operating assets reduce cash and increases in operating liabilities add
  cash. The bridge reverses investment gains and other noncash income.
  Combined balances take precedence over overlapping components. A cash
  flow deferred tax adjustment takes precedence over deferred tax expense.
  If company facts leave a difference, the client can fetch the cited
  EDGAR filings to verify the rows listed under `filing_cash_adjustments`
  in `capabilities`. They cover combined depreciation, investment gains,
  impairment, prepaid assets, accrued liabilities, trade payables, income
  taxes and revenue share. The displayed cash flow signs determine their
  effects. Each statement must reconcile from net income to operating
  cash. Derived quarters require matching year-to-date lines in both
  filings. See `inputs` for the original cells and `exclusions` for
  overlapping contributions removed from the sum.
  Unverified lines leave the partial sum and residual visible. A verified
  row can increase the residual when other rows remain unmatched, because
  the missing amounts no longer offset each other.
  `exclusions.filing_cash_adjustments` reports `missing_document`,
  `provider_failure` or `parse_failure` when evidence cannot be retrieved
  or parsed.
  Both bridges show the residual as end less start less included effects.
  `balanced` means the observed arithmetic ties. A nonzero difference is
  `unexplained`. Missing endpoints give `unavailable`.
- Accruals equal earnings less operating cash. The accrual ratio uses
  average assets. Cash conversion needs positive earnings. Free cash flow
  subtracts nonnegative capex from operating cash. Margins, R&D and SG&A
  use revenue as denominator. SG&A can use both selling and marketing and
  general and administrative expenses when no combined amount is available.
- The [cash conversion cycle](https://corporatefinanceinstitute.com/resources/accounting/cash-conversion-cycle/)
  uses average opening and ending balances and actual fiscal days.
  Receivable days use revenue as the sales proxy. Inventory and payable
  days use cost of revenue. The cycle adds the first two and subtracts
  payable days. Growth spreads compare ending receivables and inventory
  growth with revenue growth in percentage points. Ratios are fractions.
- `quality.quarters` checks up to four latest contiguous quarters within
  `--limit`. Read both the levels and the sequential changes in currency
  units. Two or more consecutive positive observations give
  `consecutive_positive`. A prior zero or loss gives `single_positive`.
  A missing comparison gives `positive_unconfirmed`. A missing current
  observation gives `unknown`. Signed adjustments also show the nonzero
  count and streak. Check `coverage` and `gaps` before inferring persistence.

For issuer non-GAAP items, `adjustments` returns `repeated_adjustments`
when the same metric, currency, category and label have nonzero entries
at two or more distinct reconciled fiscal ends. Inspect each cited item.
These dates can be nonconsecutive. Missing disclosures give no evidence
about whether the expense recurred.

**Capital allocation.** Request `ofclient trends AAPL --allocation` or
`get_trends("AAPL", allocation=True)` in Python, Async or MCP. Combine with
`--quality` to use the same EDGAR statements for both analyses.

```bash
ofclient trends AAPL --allocation --fields allocation.0.metrics
ofclient trends AAPL --allocation --limit 1 --fields allocation.-1.share_basis
ofclient trends MSFT --quality --allocation --limit 4 --fields allocation.0.to_fcf
```

`allocation` follows the order of `periods` (annual then discrete quarterly).
Each row includes dated inputs with citations, metrics, exclusions and
`to_fcf` fractions. The denominator must be positive operating cash flow
less nonnegative PP&E capex, with a positive result. A broader productive
asset outlay can give `cash_after_productive_asset_purchases` separately.

- `distributions` adds cash dividends and common stock repurchase outlays.
  Both are required. Check the dividend citation for common or total scope.
  `fcf_after_distributions` can be negative. When common issuance proceeds
  are reported, `buybacks_less_issuance_proceeds` shows the net cash outlay.
- `net_share_change` is closing less opening common shares outstanding.
  `net_share_change_pct` uses opening shares. A positive change indicates
  net issuance on a comparable share basis. Check `share_basis.method`.
  A pair from one filing takes priority. For quarterly counts from separate
  filings, the client checks EDGAR filing dates and revisions, share class
  and treasury share evidence. It requests one shared Yahoo split history
  for the relevant dates. A conversion needs complete split coverage and
  agreement with counts observed together in a filing.
- Inspect `share_basis.reconciliation` for the control comparison,
  `splits_applied` for conversion events and `inputs` for the raw counts.
  Incomplete or conflicting evidence leaves the change null and records
  the reason in `exclusions.net_share_change`. Later filings can supply
  evidence, so these comparisons describe the latest available record.
  They cannot establish what was known at the quarter end.
- SBC, R&D, capex and business purchases net of acquired cash are separate
  comparisons. SBC is noncash. R&D runs through earnings. FCF already
  deducts capex. Do not add these fractions as a spending breakdown.
- `observed_net_repayment` subtracts issuance from principal repayments.
  Positive means net repayment within `debt_scope`. A long-term pair can
  include net short-term flows or commercial paper once. A pair over three
  months can include the complementary shorter bucket. Unmatched gross
  fields leave the result unknown. `debt_balance_reduction` compares the
  opening and closing total debt balances independently. The two measures
  can differ due to coverage, reclassifications and noncash changes.

In `financials --provider edgar --statement cashflow`, debt repayments
and acquisitions are signed cash movements. Common repurchases and dividends
are positive outlays. Citations preserve original XBRL values, including the
underlying cumulative amounts when a quarter is derived by subtraction.

**DCF drivers.** `ofclient drivers MSFT --limit 3` or
`get_drivers("MSFT", limit=3)` returns up to five Yahoo fiscal years
(default five). Missing years and inputs are flagged. Inspect citations
for source names and signed raw values. The unlevered cash flow estimate
uses EBIT × (1 − effective tax rate) + D&A − positive capex − change in
trade working capital (receivables + inventory − payables). The opening
balance must be 350–380 days earlier. Effective tax requires positive
pretax income and a rate within 0–100%. The broader provider working
capital cash effect and operating cash flow less capex are separate fields.
No missing balance is treated as zero.

**Cost of capital.** `ofclient wacc MSFT --equity-premium 0.05` or
`get_wacc("MSFT", equity_premium=0.05)` requires a caller assumption
(5% in this example). All rates are fractions. USD cost of equity uses
the latest ten-year Treasury yield within ten days of the completed
session plus beta × premium. Beta uses 252 aligned daily Yahoo adjusted
returns against SPY (override with `--benchmark`). Weights use current
USD market cap and `--market-debt` in USD or fiscal year-end book debt
as a proxy. Debt cost uses annual interest over average book debt, with
the annual effective tax rate for the shield. Check dates and sources
before combining inputs. Gaps in required evidence leave WACC null.

**DCF and reverse DCF.** For a hypothetical two-year scenario, run

```bash
ofclient dcf-model ABC --base-fcf 100 --growth 0.08 --growth 0.06 \
  --wacc 0.10 --terminal-growth 0.02 --net-debt 50 --shares 10 --price 120
```

Python, async and MCP expose `get_dcf_model` with `growth=[0.08, 0.06]`
and the other options in snake_case. Inputs come from the caller. Use
USD amounts and diluted shares at the same scale. Each growth fraction
projects one year of positive unlevered FCF from the preceding year.
Year-end flows are discounted at constant WACC. Terminal value equals
final FCF × (1 + perpetual growth) / (WACC − perpetual growth).
Require 0 < WACC < 1 and −1 < perpetual growth < WACC.
The nine sensitivity cells shift WACC by ±100 bp and perpetual growth by
±50 bp, leaving invalid combinations null. Reverse DCF solves for constant
forecast growth at the supplied price, holding terminal growth, WACC,
net debt and shares fixed. A nonpositive implied EV has no solution.
Only `--compare` calls the separate provider DCF. Provider errors leave
the scenario intact.

**Valuation scenarios.** `ofclient scenarios ABC --cases cases.json`
and `get_scenarios("ABC", cases=cases)` take the same object.

```json
{"bear":{"earnings":80,"shares":10,"multiple":8},
 "base":{"earnings":100,"shares":10,"multiple":10},
 "bull":{"earnings":120,"shares":12,"multiple":12}}
```

Use positive common earnings and diluted shares on the same scale for
`pe_ratio`. For `--metric ev_to_ebitda`, supply EBITDA as earnings and
include signed `net_debt` in each case. The simplified EV bridge subtracts
only net debt and leaves negative equity visible. Repeat `--peer AAPL
--peer NVDA` to fill missing multiples from comparable peer P25, median
and P75. Check peer basis and sample size against your forecast.
The price range excludes optional `prior`, which needs its own multiple.
Changes start at prior or, by default, base. Contributions replace earnings,
multiple, net debt then shares in that order, assigning interactions to the
later input.

**Historical valuation bands.** `ofclient bands MSFT --months 60`
and `get_bands("MSFT")` sample the last settled close of each month,
including the latest completed session for the current month. The
percentile is the percentage of valid observations at or below the
current value, including ties. Missing current data leaves it null.
Annual USD EDGAR facts public by each close supply diluted EPS for
`pe_ratio`, and fiscal year-end common shares for `price_to_sales`,
`pb_ratio` (parent equity) and `fcf_yield` (CFO less capex as a fraction
of estimated market cap). Yahoo split checks match historical scans.
Use US single-class issuers where the quoted share matches the filing.

`--metric ev_to_sales` and `--metric ev_to_ebitda` build enterprise value
as market cap plus debt, preferred equity and minority interest less cash
and equivalents, from the same then-public annual facts; EBITDA is
operating income plus depreciation and amortization (combined tag, or
depreciation plus intangible amortization when filed separately). Every
component must be supported by a dated fact or the observation is null
with `missing_ev_components` and the missing names in
`inputs.enterprise_value`. Debt is assembled from non-overlapping tagged
lines (combined total; current plus noncurrent; short-term borrowings or
commercial paper plus long-term debt; CAT-style short-term borrowings plus
noncurrent debt; KO-style lease-inclusive long-term total, labeled
`debt_includes_finance_leases`), because a live check on 2027-01-02 found
none of MSFT, AAPL, KO, CAT, NVDA, PEP, COST and ADBE tagging a combined
debt total. Preferred equity is the tagged amount (COST tags an explicit
zero) or zero when preferred shares outstanding are tagged zero; untagged
preferred is unknown, not zero, which leaves MSFT/AAPL/KO/CAT/NVDA without
an EV. Minority interest is the tagged amount, or zero when assets less
liabilities and parent equity leave no room for it within
max($2m, 0.05% of assets); the residual and tolerance are disclosed.

`--metric forward_pe --vintages estimates.json` requires an array of
same-session NTM estimates on the contemporaneous share basis. Example
row `{"symbol":"MSFT","as_of":"2025-01-31T15:00:00-05:00","ntm_eps":10,"currency":"USD","basis":"GAAP","source":"example"}`.
Use one source and basis. The latest observation by 16:00 ET on each
sample date qualifies. Missing dates are never filled from live data.

**Consensus breadth.** `ofclient estimates MSFT --provider alpha_vantage`
or `get_forward_estimates("MSFT", provider="alpha_vantage")` returns dated
quarterly and annual rows, including old periods. Yahoo, Finnhub and FMP
also expose per-metric `consensus`. The existing EPS and revenue estimates
remain means. Each metric carries its own contributor count, low, high,
mean, reported median, range (`dispersion` = high − low), a source-reported
standard deviation (`reported_stddev`, never derived from the range) and
consistency issue. Unreported fields stay null. FMP can also supply EBITDA,
EBIT, net income and SG&A expense. No DPS, segment or margin forecasts are
inferred from totals.

**Additional consensus sources.** `ofclient consensus-sources MSFT --provider fmp`
or `get_consensus_sources("MSFT", provider="fmp")` lists dated consensus per
source and definition, with a `coverage` block for dated, DPS, margin,
segment, contributor-level and reported-stddev categories. A live check on
2027-01-02 found no configured provider reporting dated DPS, margin or
segment estimates, contributor-level values or a standard deviation (FMP
dates annual EPS/revenue/EBITDA/EBIT/net income/SG&A; Alpha Vantage dates
EPS/revenue; Yahoo gives horizon labels only; Finnhub estimates answer 403
on the free plan; Twelve Data has none), so those arrive as caller rows:
`ofclient consensus-sources MSFT --inputs estimates.json` takes an array of
rows with `fiscal_date`, `frequency`, `metric` (`dps`, `gross_margin`,
`operating_margin`, `net_margin`, `segment_revenue`,
`segment_operating_income`, or a provider metric), `segment` for segment
metrics, offset-aware `as_of`, `source`, verbatim `definition` and `unit`.
Aggregate rows carry mean/median/low/high/`reported_stddev`/`contributors`;
contributor rows carry `contributor` and `value` and are aggregated with a
sample `computed_stddev`. `reported_stddev`, `computed_stddev` and
`range_width` are separate fields and are never derived from each other;
values are never rescaled between units, and absent categories are
disclosed in `coverage` instead of filled.

**Sector-specific valuation.** `ofclient sector-valuation JPM` or
`get_sector_valuation("JPM")` classifies the issuer as bank, REIT,
software or other from the profile sector/industry (override with
`--classification`), states `classification_source`, and returns every
sector metric: the applicable ones computed, the rest `unsuitable` with
a reason instead of forced. Banks get price to tangible book
(equity less preferred, goodwill and intangibles from one balance
sheet; unreported components are listed in `missing` and not deducted,
never zero), tangible book per share, ROE and return on tangible
common equity on average equity. REITs get FFO (net income to common
plus reported D&A, which is not real-estate-only), price to FFO, AFFO
and NAV per share with price to NAV. Software gets EV/sales from the
enterprise-value bridge (full EV, then equity plus net debt, then the
vendor snapshot, each labeled), annual revenue growth, operating
margin and their Rule-of-40-style sum with the formula stated. A live
check on 2027-01-02 found no configured provider reporting FFO gains
on sale, recurring capex or NAV asset values, so those arrive as
caller `--inputs` JSON (`ffo`, `affo`, `nav` objects, each with
`source` and verbatim `definition`); without them AFFO and NAV are
`unavailable`, never approximated from total capex or book value, and
FFO stays `partial` with the missing adjustments named.

**Sum of the parts.** `ofclient sotp GOOGL --inputs sotp.json` or
`get_sum_of_parts("GOOGL", inputs=...)` values the latest annual
business segments from the 10-K segment presentation (revenue and
operating income, reconciled to consolidated totals with adjustments
listed by kind). Each segment needs a caller assumption: `member`,
`method` (`ev_to_sales`, `ev_to_operating_income`, `ev_to_ebitda` on a
caller `base_value`, or `fixed_value`), `multiple` or `value`,
optional `ownership_pct` (full ownership is stated as assumed when
omitted), `peers`, `source` and verbatim `definition`. A segment
without an assumption is null with its reason and the total is
`partial`; a multiple on a loss-making filed base is refused. The
filed unallocated corporate expense is deducted once, capitalized at
a caller multiple or taken at a caller fixed value, and stays
undeducted with its amount disclosed when no treatment is supplied;
segment operating income that already reconciles to consolidated has
no second corporate charge. Intercompany eliminations are reconciled
and disclosed, never deducted again. Net debt is deducted once on the
enterprise-value basis (debt assembled from non-overlapping tagged
lines, plus preferred and minority, less cash and equivalents;
short-term investments are disclosed, not deducted), or replaced by a
caller `net_debt` override with its definition. `equity_value`,
implied value per share and upside versus market cap appear only when
every component is valued; otherwise `known_components_total` shows
the valued pieces. Sensitivity scales segment multiples by
0.8/0.9/1.1/1.2, leaving fixed-value segments unchanged.

**Transcript evidence.** `ofclient transcript MSFT --inputs call.json` or
`get_transcript_evidence("MSFT", inputs=...)` indexes a transcript the
caller is authorized to use; no transcript source is fetched. Inputs
require `source` and `license` (both preserved verbatim, with optional
`definition`, `title` and `call_date`) and exactly one of `text` or
structured `rows` (`speaker`, `speaker_title`, `section`, `timestamp` or
`start_seconds`, `text`). Turns separate `prepared_remarks` from `qna`
(plus `operator_instructions`, `preamble` and `unknown` before any
marker), carry speaker and title, keep timestamps only when stated
(otherwise null, never interpolated), and cite character spans that
slice back into the supplied text (for rows, into `constructed_text`).
Speaker and section indexes summarize the full document; `--query`
searches it with match spans, and `--speaker`/`--section` filter the
returned segments. Prior promises come from caller annotations citing a
verbatim `quote` or span, plus explicit guidance-like sentences
extracted with their sentence span and metric only when named. Each
promise is judged `met`, `missed` or `unresolved` against a caller
`outcomes` row for the same metric and period, or provider earnings
actuals when `use_provider_outcomes` is set and the promise carries
`period_end` (flagged `provider_unit_unstated`). A unit mismatch is
never rescaled, a bare point value without a comparator stays
unresolved, and every verdict carries its outcome evidence or the
reason it could not be judged.

**Analyst sentiment changes.** `ofclient analyst-sentiment MSFT` or
`get_analyst_sentiment_changes("MSFT", inputs=...)` merges provider
rating-change rows with caller `history` rows (`firm`, `date`, `rating`,
`target`, `action`/`coverage`, `unit`, `source`, `definition`) into a
timeline per firm. Changed coverage is separate from revisions: an
`initiation` or `drop` is claimed only on an explicit action, a caller
coverage marker, or a first appearance inside a caller-declared
`history_complete_from` window; otherwise a first row is
`first_observed` (provider histories are truncated) and a firm that
stops appearing goes `stale` after `stale_days` (default 180, the R140
window), disclosed as a data gap rather than coverage loss.
`rating_change` and `target_revision` carry direction and percent
change, with provider wording preserved. Snapshots (caller
`snapshot_dates`, else each event date or month-end) show active,
stale and dropped firms, the active target distribution (quantiles,
IQR, computed sample standard deviation; unit null when no source
states one) and rating counts/buckets. The provider aggregate and any
caller `reported` snapshots stay separate, `reported_stddev` is never
derived from the range, and the gap between the reported analyst count
and observed firms is disclosed. Between snapshots, coverage change
decomposes into initiations, first-observed entries, reinitiations and
returns from stale, minus explicit drops and stale exits, beside
continuing firms' revisions; the mean-target change splits into a
continuing-revision effect and a composition effect. R140 target
vintages ride along in `target_vintages`. Missing history is disclosed,
never backfilled.

**Peer read-through.** `ofclient peer-read-through NVDA --peers AMD,AVGO
--driver "AI accelerator demand"` or `get_peer_read_through("NVDA",
["AMD", "AVGO"], inputs=...)` compares what reporting peers disclosed
about one caller-defined product, demand or margin driver; the driver
`name`, `definition` and `keywords` are preserved verbatim. Per company
(target first, then peers) it gathers provider earnings actuals (unit
unstated by the provider, direction only against the consensus
estimate), the latest 8-K guidance release (parsed ranges plus
keyword-matching unparsed candidates), filed business-segment revenue
with share of consolidated and prior-year growth, filed operating
metrics mentioning a keyword, caller-authorized transcript turns and
promises (R044 inputs per symbol), and caller `evidence` rows with
source and definition kept. `release_order` sorts companies by latest
reported earnings date (then guidance release, then segment filing),
with days versus the target and the next scheduled report. Exposure is
`mapped` only when a caller `exposure` mapping names a filed segment
member, in which case `driver_revenue_share_pct` is that segment's
filed share; otherwise exposure is `unmapped`/`unavailable` and no
share is claimed. The `comparison` table groups only one metric, unit
and definition side by side with direction, period end and citation;
rows whose definitions differ stay in separate groups and are never
merged or averaged, and differing fiscal period ends are noted.
Keyword matching is textual and does not establish that a disclosure
is about the caller's driver definition. No read-through conclusion
is computed: `inference.status` is `left_to_agent` with a null
conclusion.

**Unit economics.** `ofclient unit-economics CRM` or
`get_unit_economics("CRM", inputs=...)` computes CAC payback and
lifetime-value sensitivities. Disclosed inputs come from the existing
surfaces: gross margin computed from the latest annual income
statement (gross profit over revenue on the same row, with statement
citations when carried), sales-and-marketing spend as reported (SG&A
shown separately, never substituted), a provider gross-margin ratio
kept apart as a cross-check, and filed retention/ARR operating-metric
evidence as displayed. Customer counts, churn, cohorts and
concentration are not in the structured statements, so they are
caller-supplied (`cohorts` with a retention curve or survivors,
`churn`/`retention` with basis and period, `arpu`, `cac` or
acquisition spend over new customers, `customer_count`,
`concentration`), each with source, definition and unit preserved;
filed retention passages are evidence and are never silently turned
into a churn rate. Payback (simple and churn/discount-adjusted), LTV
over the horizon and at infinite horizon when it converges, LTV/CAC
and expected lifetime use monthly gross profit per customer (ARPU x
gross margin) with geometric churn or the cohort curve, revenue at
the start of each month, and an explicit `discount_rate_annual`
(default 0, disclosed). Sensitivity grids cover churn x margin and
CAC x ARPU, caller-supplied or generated around the base and labeled
as such. A blended result is never labeled cohort, a cohort curve
that ends truncates LTV and stays partial unless a caller tail churn
is supplied, disclosed S&M becomes acquisition spend only on the
caller's explicit instruction, and concentration is flagged
(material/elevated/dominant at 10/25/50% of revenue) without
adjusting LTV. Missing inputs are listed, never filled with zero.

**Proxy governance.** `ofclient proxy-governance AAPL` or
`get_proxy_governance("AAPL", inputs=...)` extracts governance evidence
from the latest DEF 14A on EDGAR, located through the bounded
submissions search and cited by accession, filing date and span
(offsets into the whitespace-normalized filing text; `--accession`
pins one proxy, `--max-archives` bounds the archive search).
Leadership covers CEO, Chair, lead independent director, whether the
Chair and CEO roles are separated (explicit statement first, then the
titled names), and named executives from the summary compensation
table with the latest year's total as displayed. Directors carry age,
director-since year and tenure at filing (filing year minus since
year) from the nominee table. Board independence is reported only in
a verifiable form: an explicit count statement, a nominee table that
marks every nominee, or an explicit all-but-one statement over the
parsed nominees; otherwise the count stays null with a reason.
Compensation incentives cover pay-versus-performance (section plus
table rows as displayed), PSU/RSU/option/cash-incentive mentions with
excerpts, displayed mix percentages, and clawback, hedging, pledging
and stock-ownership policies. Beneficial-ownership tables split into
insider stakes, the directors/officers group row and 5% holders; a
displayed `*` percent stays non-numeric. Related-party disclosure
reports the section heading and excerpt, with
`has_disclosed_transactions` true only on a verifiable transaction
amount, false only on an explicit none statement, and null otherwise.
Caller `supplements` (kind, label, value, source, definition) are
preserved beside the filed evidence and never merged into it;
`include_provider: false` returns supplements only. Unstated fields
are listed in `missing`, never filled with zero or inferred.

**Ownership changes.** `ofclient ownership-changes --manager-cik
1067983`, `ofclient ownership-changes AAPL --cusip 037833100` or
`get_ownership_changes(symbol, manager_cik=..., cusip=...)` builds
timestamped ownership evidence from EDGAR. With a manager CIK, the
latest 13F-HR/13F-HR/A quarters (bounded by `--max-filings` and
`--max-archives`, paged by `--quarters`/`--limit`/`--offset`) are
parsed from the cover page and information-table XML: each aggregated
position keeps issuer, CUSIP, title of class, value with its unit
(USD from the 2022-12-31 period onward, USD thousands before, with
`value_usd` normalized), shares and share type (SH/PRN), put/call,
investment discretion, other managers and voting authority, plus
accession and form. Holding dates (`period_end`) stay distinct from
filing dates. Restatement amendments supersede earlier filings for a
period; new-holdings amendments add positions. Quarter summaries
carry total value, top-1/5/10 concentration and HHI, and changes
compare aggregated positions between the two most recent quarters as
entries, exits, increases, decreases and unchanged with share/value
deltas. With a symbol, Schedule 13D/13G filings (current SCHEDULE and
legacy SC forms, amendments included, bounded by
`--beneficial-limit`) form a separate timeline with event date,
reporting persons, aggregate shares, class percent, voting/dispositive
power and purpose excerpt. With a CUSIP and no manager, one bounded
EDGAR full-text search samples 13F information tables naming that
CUSIP for the latest period; `coverage` reports total hits, sampled
managers, managers/quarters searched and what was not searched, so
the sample is never read as a holder census. Caller `positions` and
`beneficial` rows (source and definition preserved) stay labeled
caller and can drive the same quarter comparison with
`include_provider: false`. 13F is quarter-end long holdings filed up
to 45 days later; shorts and intra-quarter trades are not shown.

**Short positioning.** `ofclient short-positioning MSTR`,
`ofclient short-positioning GME --as-of 2026-12-20` or
`get_short_positioning(symbol, as_of=..., limit=...)` trends
settlement-dated short interest: shares short, short % of float,
days to cover and average daily volume per FINRA settlement date,
with share/percent/days-to-cover changes, the settlement-day close
(price date shown when the prior session is used) and its change.
Nasdaq's public table leads for Nasdaq-listed symbols (about 25
settlement dates); Yahoo's current plus prior-month snapshot covers
the rest, so a non-Nasdaq trend is two points unless caller `rows`
(source and definition preserved, labeled caller) extend it.
FINRA's own files sit behind its credentialed Query API and are not
fetched. Each row carries a publication date and
`availability_lag_days`: caller rows may state the observed date,
otherwise it is the FINRA Rule 4560 scheduled estimate (7th XNYS
session after settlement), labeled `scheduled_estimate`. `--as-of`
is point-in-time and excludes rows not yet published by that date,
counted in coverage. Float is point-in-time from caller
`float_rows`, or implied from Yahoo's short % of float at its
settlement date and labeled implied when applied to other
settlements. Borrow fees have no keyless source: `borrow_fee_pct`
stays null with `borrow_fee_status: pending_source`, and caller
`borrow_fees` are listed separately, never merged into trend rows.

**Accounting and governance events.** `ofclient accounting-events
SMCI --since 2024-01-01`, `ofclient accounting-events AAPL` or
`get_accounting_events(symbol, since=..., limit=...)` indexes
accounting and governance evidence from EDGAR submissions (bounded
by `--max-archives`) and a bounded set of primary documents
(`--max-documents`): auditor switches (8-K Item 4.01), nonreliance
notices (Item 4.02), management transitions (Item 5.02), amendments
(8-K/A, 10-K/A, 10-Q/A, DEF 14A/A), material-weakness disclosure
state in 10-K/10-Q and related-party disclosure-state flips between
consecutive 10-K/DEF 14A filings. Every event cites accession,
form, item, filing date versus event/period date and a verbatim
excerpt with its span; `stated_wording` and `stated_severity` keep
only the filing's own terms, and `conclusion` is always null — the
index distinguishes evidence from conclusions and never states
that a company's accounting is or is not a problem. Events page
with `--limit`/`--offset`; coverage reports filings by form,
documents parsed/failed/skipped by the bound and categories
searched, so an unparsed document is disclosed, not hidden.
Caller `supplements` stay separate.

**Market size and theme exposure.** `ofclient theme-exposure NVDA
--inputs theme.json`, `ofclient theme-exposure AAPL` or
`get_theme_exposure(symbol, inputs=...)` links caller-sourced market
size and growth to filed segment mix, geography revenue and customer
concentration. Market rows are caller-sourced only: source, source
date, definition, geography and unit are preserved verbatim, rows
from different sources are never merged or averaged, and conflicting
rows for one theme/year/geography are disclosed side by side in
`conflicts`. Evidence grades stay separate: `documented_dollar`
(filed segment/geography revenue or a customer-concentration percent,
cited by accession) is the only grade that yields
`documented_share_pct`; a `text_mention_only` theme carries keyword
excerpts with `amount` and `exposure_pct` null and is never converted
into a percent. The theme-to-segment mapping
(`themes[].segment_members` / `geography_members`) is a caller
assertion, labeled `caller_mapping`; with no caller themes, one theme
per filed business segment is returned. `implied_share_pct`
(documented revenue / sourced market size) is computed only when
year, geography, caller-asserted definition comparability
(`comparable_to_segment_revenue`) and unit all align; otherwise the
row is `partial` with `reasons` and no share. Growth is preserved as
stated (`growth_pct` requires `growth_period`); a CAGR is derived
only from points sharing one source, definition, geography and unit.
Customers, suppliers and competitors are caller-supplied
relationships, graded `caller_sourced_dollar` or `caller_asserted`
and checked for a filing mention (`verified_in_filing`), never
inferred from text alone.

**Special situations.** `ofclient special-situations MMM --since
2024-01-01`, `ofclient special-situations AAPL` or
`get_special_situations(symbol, since=..., as_of=...)` is a
per-symbol, long-horizon calendar of spin-offs, lockup expiries,
shareholder votes, investor days, conferences, regulatory decisions
and restructurings, separate from the 31-day watchlist catalyst
calendar but using its confirmation vocabulary (`confirmed` /
`estimated` / `unknown`). Filing events are parsed from a bounded set
of EDGAR documents (8-K, 10-12B, DEF 14A/DEFA14A, S-1/424B4) and
cited by accession, form, item and excerpt: spin-off distribution
ratio with record, distribution and ex dates; lockup terms and
shares locked (percent of float stays null unless the caller states
it, and an expiry derived from the prospectus date plus the stated
lock-up term is a `labeled_estimate`); DEF 14A meeting date and
proposals; investor day and conference announcements; PDUFA target
action dates; and 8-K Item 2.05 restructuring charges and positions
affected. Every date carries actual terms or an `estimate_basis` —
caller events in `inputs.events` with a bare date are rejected, and a
keyword hit with no date or terms keeps `event_date` null.
`announced_date` (the filing date) stays separate from `event_date`,
and `--as-of` returns only events announced by that date, counting
later announcements in coverage instead of backdating their terms.

**Credit and debt cost.** `ofclient credit-cost F`,
`ofclient credit-cost AAPL --buckets AAA,IG` or
`get_credit_debt_cost(symbol, buckets=..., inputs=...)` keeps market
borrowing cost and accounting cost in separate fields that never
substitute for each other. Market cost is ICE BofA index
option-adjusted spreads and effective yields from FRED (buckets
AAA/AA/A/BBB/IG/BB/B/CCC/HY, default IG,HY,BBB,BB) with ICE Data
Indices attribution — a copyrighted source, and an index proxy that
is explicitly not issuer-specific, so `issuer_market_yield_pct`
stays null with a reason unless caller `inputs.bond_trades` carry a
yield. Caller trades keep trade date, CUSIP, maturity, coupon,
price, yield and volume; a spread over Treasuries is computed only
against a same-tenor Treasury yield (caller-stated, or the nearest
published tenor on/before the trade date with tenor/date gaps
disclosed), and a caller-stated spread stays separate with conflicts
flagged. Accounting cost is interest expense over average filed
debt per annual period, with the debt basis (which balance-sheet
fields were combined), period, currency and interest tag stated;
a changed basis or untagged interest leaves the cost null, never
zero. Issuer ratings keep agency, scale, rating and outlook exactly
as worded in bounded EDGAR 8-K/10-K documents (cited by accession
and excerpt) plus caller `inputs.ratings` preserved separately;
different agencies are never merged, and a change is described only
against the prior row of the same agency and scale. `--as-of` is
point-in-time.

**Public deal events.** `ofclient deal-events COF --since 2024-01-01`,
`ofclient deal-events CVX --since 2023-01-01` or
`get_public_deal_events(symbol, since=..., until=...)` returns
announcement (8-K Item 1.01), closing (2.01), termination (1.02),
amendments, DEFM14A merger proxies, SC TO tender offers and 425
communications as a chronological timeline grouped by counterparty
into deals. Buyer/target roles carry their textual basis;
consideration keeps its structure (cash per share, exchange ratio,
mix, collar as disclosed); conditions (regulatory, shareholder,
financing — including a stated absence of a financing condition)
and termination fee/outside date cite their excerpt. Anything not
extracted is null with `missing_reasons`, never inferred. Total
deal value is never computed from per-share terms, because the
shares-outstanding basis is usually unstated in the announcement;
an aggregate appears only when the filing states one. Deal status
follows the latest decisive filing in the searched window —
pending means announced with no closing/termination filing found,
never closed by silence. Documents are bounded by
`--max-documents`/`--max-archives` with coverage disclosed; caller
supplements stay separate.

**Precedent transactions.** `ofclient precedent-transactions
--inputs deals.json` or `get_precedent_transactions(inputs)` joins
caller deal terms (target/buyer, announcement date, status, cash per
share / exchange ratio / stated offer price, stated aggregate equity
value or shares basis, assumed net debt, caller LTM metrics — terms
may come from `deal-events`) with an unaffected price, premium and
announcement-date LTM metrics. The unaffected price is the close N
sessions before announcement (default 1; the announcement session is
always excluded), premium is also shown against a close-weighted
30-session VWAP proxy, and LTM revenue/EBITDA/EPS are point-in-time
EDGAR facts filed by the day before announcement — by ticker, or by
`target_cik` for delisted targets whose ticker has left the SEC
ticker file. EBITDA falls back to operating income plus depreciation
& amortisation and EPS to four discrete quarters, formulas stated.
Equity value is a stated aggregate or offer price times a stated
shares basis; EV adds assumed net debt (caller-stated or the latest
pre-announcement balance sheet). Missing components are null with
their basis, never estimated or zero-filled; private targets list
`missing_private_terms`. Summary median/quartiles cover complete
rows only with n disclosed, and `sampling_bias` reports selection
criteria, partial-set, survivorship (no terminated deals) and
closed-vs-announced warnings — a caller-supplied set is not a
census.

**Buyer candidates.** `ofclient buyer-candidates ACI --inputs
buyers.json` or `get_buyer_candidates(symbol, inputs)` ranks
caller-declared disclosed peers (filing peer group or comps set)
and adjacent companies — provider-suggested peers join when served,
and their absence is disclosed — on three separate components:
sector fit from the provider sector/industry taxonomy (same
industry 100, same sector 60, different sector 20, caller
segment-overlap evidence raising an adjacent candidate to 50),
balance-sheet capacity (cash plus leverage headroom at a stated
`max_leverage` x EBITDA, against a caller deal-size assumption or
the target's current equity value, basis stated), and verified
prior acquisitions (caller records with sources plus the
candidate's own cited deal filings where it was the buyer). A
component with missing inputs is null, never zero-filled: no
acquisition record found is unverified, not evidence of none. The
composite renormalises caller weights over present components and
discloses completeness, with reasons and missing factors per
candidate. It is a screening aid and never concludes that a
candidate should or will acquire the target; ratings, covenants,
antitrust and board intent stay missing factors unless supplied.

**Merger analysis.** `ofclient merger-analysis COF DFS --inputs
deal.json` or `get_merger_analysis(buyer, target, inputs)` aligns
buyer and target earnings on a stated basis (LTM filed by default,
annual, or caller NTM/overrides), comparing fiscal period ends —
over 45 days apart marks the result partial, never silently
aligned. Caller premium or offer price, cash/stock/debt financing
mix (fractions summing to 1, applied to equity price plus
refinanced debt and fees), debt rate, fees, assumed debt, tax
rate, synergies with phase-in and incremental amortisation drive
a balanced sources & uses table (assumed debt grossed up on both
sides), pro forma EPS accretion/dilution against buyer standalone
EPS (year-1 phased and run-rate), break-even run-rate synergies
for EPS neutrality, and premium x synergy / financing-mix
sensitivities. Missing inputs stay null — new-debt interest is
never zero-filled — assumptions are stated, `illustrative: true`
labels terms that are not agreed terms, and no deal
recommendation is made.

**Leveraged buyout scenarios.** `ofclient lbo-scenarios
--inputs lbo.json` (optional ticker supplies LTM EBITDA) or
`get_lbo_scenarios(symbol, inputs)` takes caller entry EV (or
entry multiple x EBITDA), debt tranches — amount or leverage x
EBITDA, cash rate, PIK, mandatory amortisation, maturity — cash
sweep, fees, rollover and management equity, and exit
year/multiple. Cash flow comes from EBITDA growth, a
revenue/margin/capex/working-capital/tax build, or a caller
levered-FCF series. It returns balanced sources & uses (sponsor
equity as plug unless caller-stated, imbalance flagged), a
year-by-year debt schedule with interest coverage, DSCR and
leverage, the exit equity waterfall (pro-rata entry equity after
management dilution; equity floored at zero with any shortfall
stated), sponsor IRR/MOIC, entry x exit multiple and
EBITDA-growth x exit sensitivities, and reconciliation of
sources=uses plus debt and cash roll-forwards. Negative cash or
an unpayable maturity marks the scenario infeasible and partial,
never silently floored; assumptions are stated,
`illustrative: true` labels non-actual terms, and no investment
conclusion is made.

**Private-company benchmarking.** `ofclient private-benchmark
--peers MSFT,GOOGL,CRM --inputs private.json` or
`get_private_benchmark(peers, inputs)` maps caller-supplied
private statements, operating KPIs and budgets (period, unit,
currency, accounting basis and source preserved) to same-basis
public-peer growth, margins, cash conversion, leverage and
coverage, with peer median/quartiles and n stated per metric.
EV multiples are computed only from a caller valuation with an
as-of date; implied EV at peer median multiples is a labelled
benchmarking reference, not a valuation opinion. Accounting
differences are flagged from caller declarations and field-level
evidence (stock compensation treatment, capitalized costs,
non-recurring items, related-party amounts, fiscal-period
misalignment, caller-adjusted EBITDA) and never adjusted away;
budget variance is computed only for a statement whose period
exactly matches the budget; covenant headroom preserves strict
operators and excludes waived or unverified step-up tests.
Missing inputs are listed explicitly and never zero-filled.
Private data is not sent to any provider and not written to the
shared cache — only peer symbols are fetched — and
`illustrative: true` labels non-actual figures. No investment
conclusion is made.

**Bond relative value.** `ofclient bond-relative-value
--inputs bond.json`, `ofclient bond-relative-value --tenor-years 10`
or `get_bond_relative_value(inputs)` prices caller-supplied bond
terms (identifier, coupon, frequency, maturity, day count, call
schedule and source preserved) or an explicitly constructed
semiannual Treasury par reference bond whose coupon is the
interpolated Treasury par yield at the tenor. Identifier resolution
is format and check-digit only — no bond reference feed is
connected, so issuer and terms are never inferred. The result
carries the cash-flow schedule, clean and dirty prices solving both
yield-to-price and price-to-yield, accrued interest under 30/360,
ACT/ACT, ACT/360 or ACT/365, Macaulay, modified and effective
duration, convexity, DV01 and key-rate DV01, a G-spread against the
interpolated Treasury par curve with source and date stated (par
yields are not spot rates, so it is not a Z-spread or OAS),
parallel and key-rate rate shocks by full repricing beside the
duration-convexity approximation, and yield-to-call/worst for a
complete call schedule; OAS is disclosed as not computed because no
volatility model is supplied. Caller terms are not sent to
providers or written to the shared cache, `illustrative: true`
labels non-actual terms, and no investment conclusion is made.

**Fixed-income portfolios.** `ofclient fixed-income-portfolio
--inputs portfolio.json` or `get_fixed_income_portfolio(inputs)`
aggregates caller holdings — bond terms plus par amount, market
value or weight — priced by the bond engine above. The report
carries the annual and quarterly cash-flow ladder (coupon and
principal separately), credit mix by rating bucket (S&P/Fitch and
Moody's grades mapped to AAA through CC/C/D, unrated stated),
sector and maturity bucket, key-rate DV01 exposure by tenor,
market-value-weighted modified duration, convexity, yield and
spread, differences against a caller benchmark portfolio or an
explicitly labelled Treasury par-bond proxy at the weighted-average
maturity (sector and rating differences are null under the proxy,
not zero), and stress P&L by full repricing under parallel,
key-rate and spread-widening scenarios. Coverage is stated by
portfolio weight: holdings that cannot be priced are listed with
their reason, priced weights sum to `coverage_by_weight_pct`
rather than being renormalised to 100, and ladder coverage is
stated separately when a holding has weight but no par scale.
Market values are dirty. Caller holdings are not sent to providers
or written to the shared cache, `illustrative: true` labels
non-actual positions, and no investment conclusion is made.

**Swap curves.** `ofclient swap-curve --inputs swap.json`,
`ofclient swap-curve --fred-dswp` or `get_swap_curve(inputs)` builds
par and forward swap analytics under explicit conventions. No free
live USD swap curve is connected: FRED's ICE swap rates
(DSWP2/5/10/30) ended 2016-10-28 for licensing (verified live
2027-01-02), so the par curve is caller-supplied with source, date
and licensing preserved and supplemental points labelled by origin,
or explicitly that discontinued FRED/ICE history, never presented
as current. Discount factors bootstrap from the par rates
single-curve (floating leg at par, no OIS/term basis), log-linear
between pillars, and nothing is extrapolated beyond the last
sourced tenor — forwards, spreads and roll-down there are null with
a reason. The report carries zero and forward-zero rates, forward
par swaps, swap spreads against the Treasury par curve only when
the curve dates match, receive-fixed carry under a stated floating
assumption (caller rate, or overnight SOFR from FRED when dates
align), roll-down assuming the par curve is unchanged as the swap
ages, and annuity DV01 per 100 notional and at the stated notional.
Fixed/floating frequency, day count, floating index (SOFR/term
SOFR/caller) and payment lag are explicit inputs; accruals are
tenor-grid fractions with no holiday calendar, disclosed as a
simplification. Caller points are not sent to providers or written
to the shared cache, `illustrative: true` labels non-market curves,
and no investment conclusion is made.

**Event market expectations.** `ofclient event-expectations
--inputs contracts.json [--symbols AAPL --country US] [--as-of
...]` or `get_event_expectations(inputs)` enriches the R066
catalyst calendar with event contracts on economic releases and
policy decisions. No prediction-market feed is connected or
scraped: contracts are caller-authorized rows only, each with a
required `source` and `license` (rows missing either are rejected),
verbatim resolution terms, observation time, bid/ask/last (quote
basis stated: probability, percent or cents) and volume/open
interest that stay null when unsupplied, never zero-filled.
Implied probabilities and decimal/American odds are labelled
market-implied, not true probabilities; the overround (vig) and
vig-normalized probabilities compute only for caller-declared
mutually exclusive `group_id` sets. Quotes observed after the
`as_of` cutoff are excluded and counted with prices withheld, so
current quotes never backfill a past cutoff, and quotes older than
`stale_after_hours` (default 24) at the cutoff are flagged stale.
Matching to the catalyst calendar (fetched with `--symbols`, or a
caller calendar object) requires the same event date plus a symbol
match or normalized event-name token overlap (Jaccard >= 0.5 or
containment); ambiguous and unmatched contracts are listed
separately with reasons, never force-matched. `illustrative: true`
labels non-market sample contracts, and no investment conclusion
is made.

**Funding and investor history.** `ofclient funding-history
--inputs rounds.json [--as-of YYYY-MM-DD]` or
`get_funding_history(inputs)` builds a round timeline from
caller-authorized round-level rows only: no funding database is
connected or scraped, and every row needs a `source` and `license`
(rows missing either are rejected). Recipient role and parent links,
investor roles, round type and funding terms are preserved verbatim
(a normalized role category rides alongside); amount/currency and
valuation with a stated pre/post-money basis stay null when
unsupplied, never zero-filled. Duplicate rows merge by caller
`dedup_key` or recipient+date+round_type — investors union, sources
accumulate, and conflicting amounts, valuations, roles or terms are
listed side by side with the merged value null, never averaged.
Cumulative raised sums complete non-conflicting amounts per currency
with missing/conflicting counts stated, investor history spans
recipients, parent chains disclose conflicts and cycles, and coverage
gaps (declared universe vs supplied rounds, missing
amount/valuation/investors/terms) are reported explicitly; a coverage
ratio computes only against a caller-declared universe. Optional
`form_d_ciks` lists EDGAR Form D/D/A filings as a filing-sourced
supplement: a Form D is a Regulation D exemption notice for an
offering, not a funding round, so it stays separate from the timeline
and amounts are not parsed from it. `illustrative: true` labels
sample rows, and no investment conclusion is made.

**FX carry.** `ofclient fx-carry USDJPY [--tenor-days 90]
[--inputs fx.json]` or `get_fx_carry(inputs)` reports carry for a
long-base / funded-in-quote position. Spot is shown on two labelled
bases that are never averaged: the official reference is the Federal
Reserve H.10 daily noon buying fixing via FRED `DEX*` series (JPY,
EUR, GBP, CHF, CAD, AUD, NZD, MXN, CNY, INR, KRW, TWD, NOK, DKK,
SEK, ZAR vs USD, verified live 2027-01-02) with fixing date and
coverage stated and publication date null, because the keyless FRED
CSV carries no publication timestamp; the market close is a Yahoo
currency quote (`JPY=X`, `EURUSD=X`) with timestamp, last price only
(Yahoo bid/ask fields can be stale). Cross pairs derive from the two
USD fixing legs with both dates shown. Forward points (pips, scaling
stated: JPY-quote pip 0.01, otherwise 0.0001) or a forward rate are
caller-supplied with source; without either, the forward is
covered-interest-parity implied from the rate differential and
labelled `cip_implied`, never a market forward, and a caller forward
also yields the CIP deviation in bp. Short rates are tenor-bucketed
FRED series (overnight/policy up to 31 days — SOFR, ECB deposit
facility, SONIA — and 3-month beyond) with code, label, frequency and
observation date preserved; a series whose latest observation is
over 180 days old is rejected as discontinued (euro-area/UK OECD
3-month interbank end 2026-01) and the fallback's tenor mismatch is
disclosed. Unhedged carry is the annualized rate differential plus a
separate spot-move scenario table and breakeven spot move; hedged
carry locks the forward premium/discount, so its excess over funding
is zero under CIP by construction. Option volatility is
caller-supplied only (no FX option feed is connected);
carry-to-vol otherwise uses realized volatility from the fixing
history, labelled realized. Quote convention is explicit (spot =
quote per one base) and a caller spot near the reciprocal of the
reference is rejected as inverted (USDJPY vs JPYUSD). Unknowns stay
null, never zero, and no investment conclusion is made.

**Bond futures basis.** `ofclient bond-futures-basis --inputs
basket.json [--symbol ZN=F]` or `get_bond_futures_basis(inputs)`
computes delivery-basket basis from caller inputs. No licensed CME
basket or conversion-factor feed is connected, so bond terms are
caller-supplied (priced by the bond engine above) and conversion
factors carry their source, never invented; only when explicitly
selected, a labelled formula approximation (clean price at a 6%
semiannual yield per 100) stands in, disclosed as not the official
CME factor. The futures price is caller-supplied or a fetched
delayed continuous quote (ZN=F/ZB=F, verified live 2027-01-02) with
timestamp and underlying contract stated — a continuous series
rolls and is not a single contract's settlement. Gross basis per
100 face (clean minus futures price times conversion factor) always
computes; net basis and implied repo are reported only with a
sourced repo rate, where carry is coupon income to delivery minus
ACT/360 financing of the dirty price and coupons are not
reinvested. Without a repo rate they stay null with the reason and
cheapest-to-deliver is a provisional lowest-gross-basis ranking
instead of lowest net basis. Invoice price, DV01 hedge ratios
(futures DV01 approximated as CTD DV01 over CTD factor), and caller
basis history with CTD switches and gross-basis ranges (conversion
factors held constant, so levels across a contract roll are not
directly comparable) are included. The delivery option is disclosed,
not modelled, so net basis is not option-adjusted. Caller data is
not sent to providers or written to the shared cache,
`illustrative: true` labels non-actual baskets, and no investment
conclusion is made.

**Next twelve months.** `ofclient ntm AAPL` or `get_ntm("AAPL")`
returns four forecast slots, coverage and missing slots by metric, plus
separate FY1 and FY2 rows. Yahoo's relative 0q is slot one. For dated
rows, supply the last announced fiscal quarter end with `--last-reported`
or use live Yahoo EPS actuals with announcement dates. Dated slots allow
16 days around regular quarter boundaries to accommodate 52/53-week years.
A stale anchor, conflicting rows or inconsistent units suppress affected
totals. Missing quarters stay empty even if a fifth quarter is available.

`ofclient ntm ABC --input estimates.json --last-reported 2025-12-31`
accepts an estimates envelope or a row array from one source and snapshot.
Python and MCP accept the row array as `estimates`. Use consistent share
units across forecasts. Unknown currency or EPS methodology remains null.
Yahoo often supplies only two quarters, yielding partial coverage.

**Estimate revisions.** `ofclient revisions MSFT --provider alpha_vantage`
compares means for the same source, metric, frequency and fiscal end.
Exact 7/30/90 calendar-day baselines use Eastern retrieval dates.
`difference` is current minus prior, and `change_pct` uses the absolute
prior value as denominator. A zero base leaves the percentage null.
When daily history is missing, Alpha Vantage can supply its own EPS
lookbacks, labeled `provider_lookback`. `estimates` also exposes these as
`prior_eps_means`. A changed horizon with the same fiscal end is comparable.
A rolled period or unknown date yields an exclusion. Yahoo relative labels
alone cannot establish period identity.

```bash
ofclient revisions MSFT --provider alpha_vantage --archive ./history --record
ofclient revisions MSFT --provider alpha_vantage --archive ./history
```

Each recording invocation appends one snapshot per issuer, source and
Eastern date. Live recording bypasses cache and rejects stale fallbacks.
Use `--input estimates.json` to import a saved estimates response. Add
`--release-at 2027-01-26T16:05:00-05:00` with `--record` for a separate
pre-release snapshot using a caller-supplied event time after retrieval.
Existing records are never replaced. Comparisons include the latest
pre-release observation once its event time has passed. No scheduler
is installed. Python, async and read-only MCP `get_revisions` accept
`history` as a list of prior `snapshot` objects. Python callers can use
`read_archive` and `save_snapshot` from `onefinance.core.revisions`.

**Earnings preview.** `ofclient earnings-preview MSFT --peer AAPL`
and `get_earnings_preview("MSFT", peers=["AAPL"])` combine the next
report date and confirmation flag, session if known, current consensus,
up to eight previous prints, eight EDGAR discrete quarters and the latest
print per peer. Repeat `--peer` up to eight times or use the default
three suggested peers. Coverage counts are independent across metrics.
Earnings history and EDGAR EPS can use different definitions.

Use `ofclient earnings-preview AAPL --fields event_risk,skipped_expiries`
to inspect the straddle. The first three expirations strictly after the
reaction session are tried in order. A before-open or during-session
report uses that session. After-close, unknown timing and closed dates
use the next US session. Check `timing_assumed` and the date's estimate
flag. If today's report could already be public, the move is withheld.

Select the closest same-strike standard 100-share call and put within
2% of spot, breaking ties at the lower strike. Both legs need a positive
two-sided market, spread at most 20% of midpoint and positive volume or
open interest. Duplicate standard legs are ambiguous. Spot, chain and
known quote times must be from the latest completed US session or later.
Yahoo has no quote times. Check `warnings` and `quote_skew_seconds`
before interpreting the bid and ask as simultaneous.

The move is the sum of the two midpoints divided by spot, in percent.
`bid_move_pct` and `ask_move_pct` use the two bids and two asks.
Time to expiry assumes 16:00 New York time. The price includes all
remaining time through expiry, including days after the reaction.

**Earnings review.** `ofclient earnings-review MSFT` shows the latest
provider print. It leaves comparisons empty when consensus timing or
definitions are unknown. For a full comparison, pass a quarterly release
to `ofclient earnings-review ABC --input release.json` or
`get_earnings_review("ABC", inputs=packet)`. Example with fictional inputs

```json
{"symbol":"ABC","fiscal_date":"2026-09-30","release_at":"2026-10-20T16:05:00-04:00","items":[
  {"metric":"eps","kind":"actual","value":2,"unit":"USD/share","basis":"gaap","as_of":"2026-10-20T16:05:00-04:00","citation":"Q3 release p1"},
  {"metric":"eps","kind":"guidance","low":1.6,"high":1.8,"unit":"USD/share","basis":"gaap","as_of":"2026-07-20T16:05:00-04:00","citation":"Q2 release p3"}
]}
```

Use the same point format for `model` and `consensus`. Optional `snapshot`
accepts the snapshot object from revisions. Match issuer and fiscal end,
and ensure the unit and basis capture share class and adjustments. Only
pre-release references qualify. Guidance uses the midpoint and additionally
reports position versus both bounds. Percent variance divides actual minus
reference by absolute reference, returning null at zero. Unknown definitions
leave the raw observations visible without calculating a variance.

**Earnings reaction study.** `ofclient reactions MSFT --benchmark SPY --limit 8`
and `get_reactions("MSFT", benchmark="SPY", limit=8)` use timezone-aware
Yahoo `earnings.report_at` timestamps and the XNYS trading calendar.
Before-open announcements use the same session. At or after the close
(including early closes), or on a closed day, use the next session.
Intraday, midnight placeholder and unknown timestamps yield exclusions.

The gap runs from the prior close to the reaction open. At 1, 5 and 20
sessions, `returns` starts at the prior close and `drift` starts at the
reaction close. Both use split-adjusted price returns without dividends.
`excess_pp` subtracts the benchmark return over identical dates. Missing
bars or unfinished windows stay null. Sample counts and median excess
returns summarize the valid `returns` observations for each horizon.

**Model changes.** `ofclient model-diff ABC --baseline before.json --current after.json`
or `get_model_diff("ABC", baseline=before, current=after)` compares two
dated versions. Either input can also be a saved model-diff result
(reuses its current version) or a dated estimate snapshot from revisions.
An example version for one quarterly estimate follows.

```json
{"symbol":"ABC","as_of":"2026-09-29T11:00:00Z","cells":[
  {"metric":"eps","frequency":"quarterly","fiscal_date":"2026-09-30","kind":"estimate","value":1.5,"unit":"USD/share","basis":"gaap","scenario":"base","as_of":"2026-09-28T11:00:00Z","citation":"model v3, EPS!C7"}
]}
```

Use `actual` for releases and `valuation` for price targets or multiples.
Use `frequency: snapshot` without fiscal_date for point values. Match by
metric, annual or quarterly fiscal end (or snapshot), and scenario.
A new horizon produces added and removed cells. A forecast becoming an
actual is reported even if its value is unchanged. Each change carries
both available citations. Differences use original units, including
fractions for margins entered as fractions. Percentage changes divide by
the absolute baseline. Incompatible definitions suppress arithmetic.

**Management guidance.** `ofclient guidance ABC --input guidance.json`
and `get_guidance("ABC", inputs=packet)` read cited release excerpts
supplied by the caller. The caller identifies the period, metric, basis,
units and issue time. A fictional example follows.

```json
{"symbol":"ABC","releases":[
  {"metric":"revenue","frequency":"annual","fiscal_start":"2026-01-01","fiscal_date":"2026-12-31","basis":"gaap","unit":"USD","as_of":"2026-10-21T16:15:00-04:00","citation":"Q3 release p2","excerpt":"We expect revenue of $110 to $120 million."}
]}
```

Use one range per excerpt or set `range_text` to the exact range within
it. Use explicit amounts in whole units, thousand, million or billion,
or percentages with unit `fraction`. Optional arrays `consensus` and
`actuals` use the same keys with numeric `value` in normalized units
in place of `excerpt`. Revisions compare consecutive like-for-like
ranges. The latest matching consensus strictly before the release is
used. Implied Q4 subtracts three contiguous disclosed quarters from each
annual bound. Supported USD flows are revenue, operating income, net
income, EBIT, EBITDA, capex (`capital_expenditure`), operating cash flow
and free cash flow. EPS, ratios and percentages are excluded. Verify
source definitions, timestamps and unit scales before use.

**8-K items and exhibits.** EDGAR `filings` rows include `items`.
`ofclient exhibits NVDA --item 2.02` returns the latest matching
8-K item and its SEC index with document types, descriptions and URLs.
Use `--accession` to pin a filing. Add `--exhibit EX-99.1` to read that
attachment instead. Only unique HTML or text exhibits linked within the
same accession qualify. Read `filing.accepted_at` for publication timing.
Pass `next_offset` to `--offset` with the same selectors until null.
Pages default to 4,000 characters, maximum 50,000. Python, async and MCP
use `get_exhibits("NVDA", item="2.02", exhibit="EX-99.1")`.

**Release reconciliations.** `ofclient reconciliations CRM --period quarterly`
or `get_reconciliations("CRM")` reads EX-99.1 of the latest Item 2.02
filing. Pin the accession and exhibit when comparing releases. The
extractor checks each dated column against its own GAAP and adjusted
endpoints. In mixed tables, `net_income`, `ebit` and `ebitda` use whole
dollars. `eps_basic` and `eps_diluted` use dollars per share. For example,
`ofclient reconciliations KO --accession 0001628280-26-067403` returns
separate net income and diluted EPS bridges. Citations use zero-based
table, row and logical column positions. Check `unverified` for ambiguous
units, combined EPS bases and signed items that fail to sum. A rejected
column does not invalidate its neighbors. Some tables yield no disclosures.

**One earnings release.** Use `--release latest` or an SEC accession
(with or without dashes) to select an Item 2.02 filing. Both commands
default to EX-99.1 and accept `--exhibit` for a different attachment.

```bash
ofclient adjustments CRM --release latest --with-guidance
ofclient guidance PLTR --release latest --interval 'Q4 2026=2026-10-01/2026-12-31'
ofclient reconciliations CRM > crm.json
ofclient adjustments CRM --disclosures crm.json
```

Python, Async and MCP accept `release="latest"` on `get_adjustments` and
`get_guidance`. For both analyses in one request, use
`get_adjustments("CRM", release="latest", with_guidance=True)`. This reads
the index and exhibit once. `interval` supplies a verified guidance period
and also enables guidance. Inspect `release.unverified` for reconciliation
issues and `guidance.release.candidates` for guidance excerpts and review
reasons. Standalone guidance places these under `release.candidates`.
Missing verified ranges yield an empty history with partial coverage.
Vendor statement gaps leave the cited release available in `release`.

Adjustments default to quarterly for a release, the saved period for a
reconciliations envelope, and annual for a raw disclosure list or vendor
data alone. An explicit conflicting period is rejected. The display limit
prioritizes disclosed fiscal ends, including the prior-year quarter, then
fills remaining slots with recent periods. A pinned accession fixes the
release only. Yahoo comparisons use currently available statements.
Choose either saved inputs or a live release per call.

**Guidance from releases.** `ofclient release-guidance PLTR --interval
'Q4 2026=2026-10-01/2026-12-31' > release.json` searches the latest Item 2.02
EX-99.1. Pin `--accession` or change `--exhibit`. Supply a verified fiscal
label and dates only when the text omits an explicit start and end.
`get_release_guidance` returns half-open character offsets for prose.
Table candidates have null character offsets and zero-based
`cell.table`, `cell.row` and `cell.columns`. Inspect the original
`headers`, `label` and `values`. The excerpt joins the relevant cells,
using `to` for an explicit Low and High pair.

Use one comma-separated `--interval` string for multiple labels. For
example, with independently confirmed fiscal dates for this release:

```bash
ofclient release-guidance CRM --accession 0001108524-26-000258 --interval 'Q4 FY27=2026-11-01/2027-01-31,FY27=2026-02-01/2027-01-31' > release.json
ofclient guidance CRM --input release.json
```

`period_source` records `release` or `caller`. SEC acceptance determines
availability. A year label alone cannot supply dates for a quarter.
`guidance` and `adjustments --with-guidance` use the same interval syntax.
In Python and MCP pass the string as `interval`.

`history[].range_text` retains the range or plus/minus expression.
`tolerance` gives the absolute half-width in normalized units.
For example, $10 million ± 3% has a $300,000 tolerance and 45% ± 50
basis points spans 0.445 to 0.455. A percentage tolerance on a margin
needs explicit basis or percentage points. Check `release.display_unit`
for a scale inherited from table headings. Unqualified dollar revenue
uses USD and basis `as_stated`. Unsupported, mixed, conflicting and
adjusted readings stay in candidates with review reasons. Only resolved
ranges enter `packet`. Add comparable actuals or consensus to the packet
as needed.

**Recent IPO statements.** Use `financials --prospectus` or
`get_financials("ANT", period="quarterly", prospectus=True)` in Python,
Async or MCP. This opt-in EDGAR query adds actuals from the most recent
eligible S-1, S-1/A or 424B4 in recent submissions. It requires a readable
prospectus and caches the combined result for four hours. The normal
financials query and its coverage cache remain separate.

```bash
ofclient financials ANT --prospectus --period quarterly --limit 1
ofclient financials ANT --prospectus --statement cashflow --period ytd --limit 1
ofclient financials ANT --prospectus --statement cashflow --period discrete --vintages --limit 1
ofclient financials ANT --prospectus --statement balance --period quarterly
ofclient financials ANT --prospectus --as-of 2026-10-28 --vintages
```

The cutoff is the completed US session at 16:00 ET. Date-only filings
become eligible the next session. The latest eligible prospectus supplies
the reported tables. Use earlier cutoffs to inspect prior drafts. Periodic reports take
precedence for the same statement and period end. `--vintages` includes
the selected prospectus alongside eligible periodic facts for matching
spans. Citations include CIK, accession, filing date, URL and
`citations[FIELD].cell` with zero-based table, row and column, headers,
displayed amount, unit label and multiplier. Use `filing-tables` with the
same form and accession to inspect the original cells.

Check `fiscal_start`, `fiscal_date` and `period_kind`. Quarterly revenue
and nine-month cash flow can end on the same date. `ytd` returns cumulative
flows. `discrete` prefers direct quarters. For a missing Q3, inspect
`data[0].prospectus_coverage`. When an older quarter comes first,
`latest_cumulative_end` and `gap_reason` explain the gap. The latest
cumulative citation retains the reported amount and multiplier.

If the newest nine-month total lacks a comparable first half in that
filing, `discrete` and dated snapshots can inspect up to six earlier
S-1 amendments or drafts. Each must have an earlier acceptance time,
matching CIK and the same SEC registration number on its filing index.
Subtraction requires a common fiscal start, confirmed currency, matching
line labels and equal amounts for the preceding full year. A changed
annual comparator or conflicting nine-month amount blocks the affected
field. Review `conflicts`, `excluded_fields`, `checked_drafts` and
`index_urls`. A failed lookup can also leave a gap.

The calculated quarter cites both versions under
`citations[FIELD].components.current` and `.previous`. With `--vintages`
inspect `vintages["FIELD.previous"]` for the earlier filing. This exception
applies to additive Q3 flows only. Untagged LTM inputs still require the
same accession. No draft supplies missing quarterly EPS or share counts.

Extraction covers selected lines in English statement tables with dated
headings, scales and a fiscal year-end. A disclosed 52/53-week year
anchors 13/14-week quarters, 26/27-week halves and 39/40-week cumulative
flows. Check the supplied dates and `period_days`. Calendar-month flows
still require month ends. Pro forma columns stay excluded.

Amounts retain the reporting currency without FX conversion. Explicit
codes include USD, CAD, AUD, HKD, CNY, EUR, GBP, JPY, CHF, INR, KRW, TWD,
MXN, BRL, SGD, NZD and SEK. A bare dollar sign leaves `currency_confirmed`
false. Conflicting units can prevent extraction. Unmapped fields stay
null. Use `filing-tables` for manual review.

**Filing history.** `ofclient filings ANT --form 10-K,10-Q,424B4,S-1/A,S-1`
filters recent submissions before applying the limit. Use a ticker or a
ten-digit SEC identifier prefixed with `CIK`, such as `CIK0000320193`.
EDGAR rows carry the issuer CIK even when an agent submitted the filing.
`metadata.filing_history` checks only the returned window. Warnings cover
short results, missing identifiers or periods, and gaps over 110 days for
combined 10-K and 10-Q results, 205 days for 10-Q alone or 385 days for
10-K alone. These checks cannot prove that the entire history is present.

**Older filings.** The default list is the recent SEC window of about 1,000
filings. A busy filer can fill it in one year: on 2027-01-01 JPM had one 10-K
there. Use `--since` and `--until`, `--accession` or `--archives` to read the
dated SEC archives as well:

```bash
ofclient filings JPM --form 10-K --since 2025-01-01 --until 2025-03-31
ofclient filings NVDA --form 10-K --limit 15 --archives
```

`get_sec_filing_history` in Python and the same arguments on the MCP tool
`get_sec_filings` return the same rows. `--archives` reads older files until
`--limit` is filled. `--max-archives` bounds the files read (default 8, at most
50). `metadata.submissions_coverage` lists `gaps`, `request_capped` and each
unread date range with its reason. `request_satisfied` is false when an archive
that the request needs was not read, and the result is then partial.
`filing-section`, `filing-tables`, `filing-diff` and 8-K exhibits search the
archives when a supplied accession is not in the recent window.

`ofclient filing-section AAPL --section financial_statements --max-chars 2000`
reads Item 8 of a 10-K or Item 1 of a 10-Q. Short explicit pointers to
another document return `availability=incorporated_by_reference` with the
pointer text. Missing headings return `INSUFFICIENT_DATA`. Comparisons
require readable sections. Sections, tables and comparisons share one
cached SEC document per symbol and URL.

`ofclient financials AVGO --provider edgar --statement cashflow --citations`
reports `cash_interest_paid_excluding_capitalized` from `us-gaap:InterestPaidNet`.
The value stays null if the filing provides only interest expense or cash
interest including capitalized amounts. EDGAR observations cite the issuer CIK.

**Filing comparisons.** `ofclient filing-diff AAPL --section mda --limit 5`
and `get_filing_diff` compare the latest two 10-K reports. Use `--form 10-Q`
for successive quarterly reports or pin `--before` and `--after` accessions
to compare specific filings of the same form. Sections are `mda`,
`risk_factors` (default), `legal_proceedings`, `market_risk` and `financial_statements`.
Use `--before-cik` with `--before` to look up an earlier accession under
another filer. Multiple CIKs trigger a partial result. Inspect both sources
and any `predecessor_excerpt` against the filing before linking issuers.
The excerpt is a text match and cannot verify legal succession.
Each changed, added or removed block has half-open character offsets in
each accession's `filing-section` text, including line breaks. Empty spans
mark insertions or deletions. The comparison is line-based, so reformatting
can create changes. Use `next_offset` as `--offset` to page by change.

**Table and document search.** `ofclient filing-tables MSFT --form 10-Q
--filings 2 --query revenue` returns nonempty cells in matching rows or
tables with matching titles. Use `--table 3` to select one table number.
`ofclient filing-tables AAPL --scope text --query tariff --filings 2`
returns snippets with half-open character offsets in the full filing text.
`get_filing_tables` searches one to five recent primary documents, or one
`--accession`. Combine forms with commas, for example
`ofclient filing-tables ANT --form 424B4,S-1/A,S-1 --query revenue --filings 2`.
Supported forms are 10-K, 10-Q, 8-K, S-1, S-1/A and 424B4. Check the form,
CIK and accession of each match. Text, cell and segment searches are literal and case-insensitive.
Page with `--offset` and `--limit` (up to 200 cells, snippets or groups).
Table, row and column numbers start at zero and account for merged cells.
Titles, notes, headers and unit labels use nearby text and may be incomplete.
Inline XBRL facts retain source scale, sign, dimensions, dates, units and
linked footnotes when available. Cell text is displayed as filed, without
applying numeric scaling.

**Business segments and geography.** Run
`ofclient filing-tables AAPL --scope segments --filings 2` or use
`get_filing_tables("AAPL", scope="segments", filings=2)` in Python, Async
or MCP. Inspect `segments` for revenue and profit by filed XBRL member,
share of the consolidated amount, year-over-year growth and reconciliation.
Check the accession, period dates, currency, adjustments and residual before
comparing. Use `duplicate_of_table` to skip repeated breakdowns in one filing.
For NVDA, `ofclient filing-tables NVDA --scope segments --query operating_income`
links a verified `segment_subtotal` to signed operating costs in a separate table.
[Segment coverage and examples](docs/cli-usage.md#segment-results) explain
how to interpret partial coverage and recast comparative figures.

**Operating metrics.** Try `ofclient filing-tables CRWD --scope metrics --query arr`
or `get_filing_tables("SNOW", scope="metrics", query="retention")`. Omit the
query for all supported measures. `metrics[].narrative_values` extracts
dated figures with their original sentences. For example, use
`ofclient filing-tables MSFT --scope metrics --query rpo` for company and
commercial balances and expected revenue recognition. For SNOW or ORCL,
check `duplicate_of` before counting a balance and `table_match` for a
more precise cell. Keep the issuer's measure, unit and period together.
Metric amounts use the table's display units. Inspect
`metadata.amount_basis` before combining them with segment figures.
See [operating metric keys and limits](docs/cli-usage.md#operating-metrics).

**Debt and refinancing.** Run
`ofclient filing-tables AAPL --scope debt --shock-bps 150` or
`get_filing_tables("AAPL", scope="debt", shock_bps=150)` in Python, Async
and MCP. Each filing has its own principal schedule, liquidity, interest
coverage, instrument terms and covenant excerpts. The default scenario
adds 100 basis points. Inspect `issues` before using any result.
Check `foreign_face_amounts` for non-USD issuance and any explicit
dollar equivalents. `swap_exposures` pairs swap notionals with the cited
borrowing in the same row. Consolidated and parent amounts can overlap.
Use `debt.0.covenant_tests` and `debt.0.covenant_schedule` for cited
leverage and coverage limits matched by agreement, facility and effective
date. Headroom requires an explicit period-end test under the credit
agreement, with no waiver in effect or unverified acquisition step-up.
`gross_exposure` combines credit facilities only when they provably do not
overlap, and `reset_reconciliation` compares contract and hedge reset
schedules, floors and caps.
`ofclient filing-tables ANT --scope debt --form 424B4` separates actual
convertible note balances from pro forma amounts and conversion shares.
See [debt schedules](docs/cli-usage.md#debt-schedules) for coverage and formulas.

**Live research sections.** Add `--sections financials,valuation,consensus`
or use `sections="all"` with Python or Async `get_snapshot` and MCP
`get_ticker_snapshot`. Other sections cover ownership, earnings and catalysts.
Each section reports sources, age and independent errors. Valuation uses the
same annual inputs and metric definitions as `comps`. Inspect
`research.consensus.target_vs_close_pct` for comparisons with the dated
close. Moving-average comparisons are separate. `target_coverage` shows
how many individual targets are verified and which target changes came
from a stock split. Free sources cannot verify the share. See
[live research](docs/cli-usage.md#live-research-sections) for units and coverage.

The overview, live indicator levels and GEX share one quote per snapshot,
even with `--no-cache`. Compare `indicators.reference_price`,
`reference_time` and `reference_source` with `quote.price`, `timestamp`
and `price_source`. A missing quote or a split after the last bar leaves
live levels unset. Analyst target comparisons still use the settled close.
When a second provider supplies market cap, `quote.market_cap_source`,
`market_cap_timestamp` and `market_cap_fetched_at` identify that input.
The EV calculation uses those timestamps for equity value.

**Insider transactions.** Use `ofclient insiders AAPL --activity --codes P,S`
to inspect matched Form 4/A corrections, duplicate reports and linked
10b5-1 footnotes. Older filings page through SEC archives under the
`--as-of` cutoff (`--max-archives` bounds the files read). Check
`coverage.unsearched_ranges`, `unresolved_amendments`, `more_filings` and
`ownership_snapshot` revision status before using `net_usd`. The
[Form 4 activity guide](docs/cli-usage.md#form-4-activity) explains the
difference between the full sample and `plan_net_usd`.

**Dated research evidence.** Use `ofclient snapshot AAPL --as-of 2026-12-30`,
`get_snapshot("AAPL", as_of="2026-12-30")` or MCP `get_ticker_snapshot`
to share one completed US session across a report. Reference
`data.evidence.observations[].evidence_id` in each section. The snapshot
contains the session close and up to two discrete quarters and two annual
periods of EDGAR revenue, operating income, net income, operating cash flow
and capital expenditure. Each observation carries its own currency, basis,
source and dates. Current identity evidence is for cross-checking only.
For recent IPOs, `ofclient snapshot ANT --as-of 2026-12-30 --prospectus`
adds cited S-1, S-1/A or 424B4 cells. Cumulative interim flows have
separate `ytd` evidence IDs. A quarterly claim needs an explicit quarter
or a supported difference between compatible periods.
Historical prices reflect the provider's current split basis. See
[claim checks](docs/cli-usage.md#dated-research-evidence) for availability,
comparisons and unknowns.

**Monitor a thesis.** Run
`ofclient snapshot AAPL --as-of 2026-08-31 --thesis plan.json > original.json`
and pass `--thesis original.json` on a later completed session. Python and
MCP take the same `thesis` object. [Define expectations and thresholds](docs/cli-usage.md#monitor-a-thesis)
for the close or dated quarterly and annual flows. Each rule links to
evidence and distinguishes missing a target from crossing the invalidation
threshold. Check `known_at_capture` before treating a historical review
as a forecast.

**Share bridge.** `ofclient shares NVDA --limit 3` and
`get_share_bridge("NVDA", limit=3)` compare annual EDGAR share counts.
`shares_outstanding_end` and `shares_issued_end` are ending balances.
Weighted basic and diluted shares cover the fiscal year. With matching
units and a common filing accession, `incremental_diluted_shares` equals
diluted minus basic and `dilution_pct` divides that difference by basic
shares and multiplies by 100. These measures describe EPS dilution.

`share_activity` lists available counts from the filing, including new
issues, employee purchases, repurchases, retirements, vested awards and
incremental dilution from options and warrants. Categories can overlap.
Inspect individual citations and split bases. Missing activity is unknown.
Splits are dated events from corporate actions. They are never automatically
reapplied to filed share counts. `eps_using_common` compares common net
income divided by weighted shares with reported EPS. A gap over half a cent
flags a possible numerator adjustment or rounding. Reported EPS is preserved.
The balance sheet share fields also appear in Finnhub when available.

**Income statement detail.** Inspect `pretax_income`, `income_tax_expense`,
`operating_expenses`, `interest_income`, `interest_expense` and
`net_interest_income` independently. A tax benefit may be negative.
`ebit` is supplied directly by FMP, Yahoo or Alpha Vantage when present.
Operating income is a separate measure. `nonoperating_income` covers the
reported net total. `other_nonoperating_income` preserves a narrower
provider line. Do not add gross and net lines together. Use
`ofclient financials MSFT --statement income --citations --limit 1`
to see the original source fields.

`preferred_dividends` uses the preferred dividend line from Yahoo or the
XBRL concept `DividendsPreferredStock` on EDGAR and Finnhub. It can include
declared dividends still unpaid. Common-income deductions may include
other adjustments. Missing fields stay null, including unavailable gross
interest amounts. EDGAR's discrete and LTM flows include compatible
additive fields with their component citations.

**Balance sheet detail.** `accounts_receivable` and `accounts_payable`
are narrower than `net_receivables` and `total_payables`. Keep them
separate. Inspect `gross_ppe`, `net_ppe` and `operating_lease_rou_asset`.
When the difference between two PP&E values equals a disclosed operating
lease right-of-use asset, `statement-check` flags possible lease inclusion
and excludes that pair. Neither value is adjusted. `intangible_assets`
excludes goodwill. `finite_lived_intangibles` can be a subset.

Use the current and noncurrent deferred revenue fields separately from
`deferred_revenue` (reported total). Alpha Vantage's `reported_ppe` and
`reported_deferred_revenue` retain unclassified amounts. Tax assets,
payables, income tax payable, net deferred balances and noncurrent
deferred balances retain distinct scopes. Retained earnings can be negative.
Inspect `--citations` for provider definitions. Missing fields stay null.

**Fiscal periods.** On statements and earnings, check `period_basis` before
joining on `period`. An `issuer` label uses reported fiscal identifiers
(`fiscal_year`, `fiscal_quarter`). For example, Apple's quarter ending
2025-12-27 is `2026-Q1`. Yahoo and Alpha Vantage derive `calendar` labels
from provider dates and leave issuer identifiers null. Dates may be rounded
to calendar month ends. An `unknown` label lacks enough evidence to assign a period.

Statement `fiscal_date` is the provider's period end. When both dates are
available, `period_days` includes `fiscal_start` and the end date. Check
`period_kind` before adding flows. Regular `annual` and `quarterly` periods
include 53-week years and 14-week quarters. With no start date, the kind
uses the provider's frequency. A quarterly request can return `ytd` amounts
from Finnhub. Keep these separate from discrete quarters. Short transition
periods are `stub`, balance sheets are `instant`, and unclassified spans
are `unknown`.

**Timing.** Earnings `report_date` records the announcement. Statements
separately expose `filing_date`, `accepted_at` (UTC) and `fetched_at`.
When the source omits a time zone, only `acceptance_time_raw` preserves the
acceptance time. EDGAR matches recent submissions by accession and can still
return facts without timestamps if submissions are unavailable. Without a
reported period end from submissions, EDGAR uses the latest statement end in
the filing to identify its fiscal period. It ignores labels filed more than
180 days after that end to reduce the risk of relabeling comparatives. The `filings`
command also exposes `accession`, `period_end` and `accepted_at` when available.

**Statement citations.** Use `financials --citations` or MCP
`get_financials(citations=True)`. In Python and Async, inspect
`row.citations` directly. All five providers key citations by the normalized field
name. For a reported value, `source_field` is the selected provider field,
including fallbacks, and `raw_value` retains the original numeric sign.
Check `unit`, `start` and `end` before comparing values. For a computed
value, follow `formula` and `inputs` on the same row. For example, Yahoo and
FMP report free cash flow directly, while EDGAR, Finnhub and Alpha Vantage
derive it from operating cash flow and capital expenditure.

EDGAR and Finnhub include XBRL tags, form, accession and the SEC filing
index URL when available. FMP includes filing dates when published. Missing
identifiers and time zones stay unknown. Only offset-aware timestamps can
populate `accepted_at`.

Comparative figures on one row can come from different filings. Row-level
filing times follow the selected revenue, total assets or operating cash flow
fact. Check each citation's `filed` and `accepted_at` for other fields.
A later filing can restate an earlier period. Forced statement queries
have their own cache.

**Productive asset purchases.** EDGAR and Finnhub expose
`PaymentsToAcquireProductiveAssets` as `productive_asset_purchases`.
The line can include intangible assets. For example, [NVIDIA's FY2026
10-K](https://www.sec.gov/Archives/edgar/data/1045810/000104581026000021/nvda-20260125.htm)
reports $6.042 billion for equipment, property and intangibles combined.
`cash_after_productive_asset_purchases` subtracts this positive outlay
from operating cash flow. This measure is separate from `free_cash_flow`,
which stays null on these sources when a compatible capital expenditure
line is missing. Never add the two outlays together. Use
`ofclient financials NVDA --statement cashflow --provider edgar --citations --limit 1`
to inspect the inputs. Derived quarters and LTM preserve the same distinction.

**Single-quarter flows.** For EDGAR income and cash flows, set `period="ytd"`
for Q1 and cumulative Q2/Q3 observations, or `period="discrete"` for
single-quarter amounts. The CLI uses `--period ytd` and `--period discrete`.
The existing `quarterly` mode continues to return provider observations.

Discrete mode prefers reported figures. Missing additive flows can be
calculated as current YTD less previous YTD, or annual less Q3 YTD for Q4.
Both inputs must share the start date, fiscal year, concept and units, and
their ends must be 80–100 days apart. If an earlier input was subsequently
revised, the calculation is skipped unless its original value agrees.
Check `citations[FIELD].components` for both source facts and use
`--vintages` for their histories. No subtraction is applied to EPS, share
counts or balances. Missing inputs can leave gaps or null fields.

**Last twelve months.** `financials --period ltm` and
`get_financials("AAPL", period="ltm")` return one EDGAR row at the latest
available statement end. Use `--as-of` to move the cutoff back. For each
mapped metric, `ltm_coverage` lists the method, included period ends and
gaps. `--citations` includes the source facts behind the arithmetic.

Flow calculations require four consecutive fiscal quarters spanning
350–380 days, including any compatible derived quarters. The alternative
uses the prior fiscal year plus current YTD less the same prior-year YTD.
Mismatched concepts, units and periods leave a gap. Missing windows stay
at the latest end with unavailable metrics set to null. EPS and weighted
share counts are non-additive and stay null. Balance sheets retain their
latest ending balances, dates and period labels.

**Historical statements.** Use `financials --as-of YYYY-MM-DD` for the last
completed US session through that date. Python, Async and MCP accept
`get_financials("AAPL", as_of="2024-11-01", vintages=True)`. The effective
session appears in `as_of`. Both options select EDGAR exclusively and have
separate cache keys. Unsupported companies and historical gaps return
errors without substituting a current snapshot.

The cutoff follows the project's fixed 16:00 New York convention, including
early-close days. A timestamped filing becomes eligible by that cutoff.
A date-only filing becomes eligible on the next session and sorts after
timed filings of the same date. Undated observations are excluded when a
cutoff is requested. Selection and cash flow calculations use eligible facts
only. `fetched_at` is still the retrieval time.

`--vintages` includes the selected citations and a `vintages[FIELD]` list
of reported facts in filing order, including amendments and subsequent
comparatives with matching periods. Repeated values do not necessarily
indicate a restatement. Derived fields reference their inputs. History is
limited to observations still present in SEC Company Facts. This reconstructs
filing availability, not the historical state of the SEC API or historical
ratio and screening data.

**Foreign issuers.** `ofclient financials ASML --provider edgar` reads 20-F
and 6-K company facts in US GAAP or IFRS. Add `--as-of` for a past cutoff.
Each row keeps the reporting currency and ordinary-share basis. When a filing
also shows a convenience translation, the currency that covers every reported
period is used. If that is ambiguous, the filing is a gap. SEC data
for these issuers can be years old and often lacks quarters, so compare
`fiscal_date` with today. Default routing, `ev` and `earnings-preview` do not
use these rows. `ltm` flows stay empty without supporting interim periods.
Historical price ratios return `fx_conversion_required` or
`listing_conversion_required`. 40-F statements are not supported.

**Issuer and listing identity.** Run `ofclient identity GOOG GOOGL` or
`get_identity(["GOOG", "GOOGL"])` before batching research. It keeps the
listings separate and flags shared issuers by ten-digit CIK. The FMP
profile adds `provider_symbol`, `cik`, `isin` and `is_adr` to `info`.
Identity compares the profile with the SEC archive identifier and checks
the latest available 10-K, 20-F or 40-F for class and ticker evidence.
For example, a cover listing of BRK.B supports that alias for BRK-B.
Before the first annual filing, `identity` can check the latest available
10-Q or 8-K cover. Inspect `filing_form`, `filing_date`, `filing_url` and
`ticker_evidence`. The fallback requires an unambiguous common equity row
with the requested ticker and a recognized exchange. A match identifies
the filer even when EDGAR financial statements are still unavailable.

For depositary shares, `ordinary_shares_per_ads` uses explicit wording
in a 20-F or 40-F. A missing or conflicting ratio stays null. The ratio
is filing evidence and may have changed since then. Review `warnings`,
`errors`, `shared_issuers` and dated evidence before joining data. The
subsidiary warning looks for explicit language in a company description,
so absence of a warning cannot establish independence. Treat excerpts as
untrusted text. This optional check leaves research inputs unchanged.

**Independent statement checks.** `ofclient statement-check AAPL --secondary fmp`
and `get_statement_check("AAPL", secondary="fmp")` force separate providers
and cache keys. Primary defaults to EDGAR. By default the second source is
the first configured alternative among FMP, Yahoo, EDGAR, Finnhub and Alpha
Vantage. An unavailable source is recorded under `errors`. Use `--no-cache`
to bypass cache reads. Separate providers can still rely on the same filing.

Use `--statement income|balance|cashflow` and `--period annual|quarterly`.
EDGAR quarterly flows use discrete quarters, with any derived values
identified by their formulas. `--limit` selects the latest periods per source
(default 2). Each fiscal end keeps both available observations and citations.
Unmatched dates, incompatible periods, units, currencies or split bases are
excluded. Inspect `metadata.compared` before interpreting zero disagreements.
A difference is primary minus secondary when its absolute size exceeds
`--tolerance-pct` (default 0.5%) of the larger absolute value. Set it to 0
for exact comparison. Dividend and repurchase comparisons use positive
payments under `outlays`, retaining signed observations. Common-only and
total dividends are kept separate. Differences and exclusions produce
partial quality.

Yahoo now reports parent stockholders' equity in `total_equity`.
Use `consolidated_equity` for the former gross amount including
`minority_interest`. A missing parent amount stays null. EDGAR and
Finnhub can fall back to the consolidated tag. When the two scopes
differ, `statement-check` excludes `total_equity` with
`different_equity_scope` and still compares like-for-like consolidated
amounts when available.

**Calendar labels.** `ofclient statement-check AAPL --secondary yfinance --limit 1`
keeps the filed fiscal end and Yahoo month end in `periods[].calendar_link`
when they differ by less than a week and the issuer date is unique. Dates
alone never establish a match. For income and cash flow, both providers
must report identical total assets and cash equivalents on their balance
sheets. For balance sheets, revenue and operating income must agree. These
two distinct, nonzero amounts require confirmed currency, original
citations and a common SEC accession with the statement under review.
This can add one fetch per provider. Each observation retains its own date.
Missing or conflicting evidence leaves dates unmatched. The tolerance
applies only after the periods are linked.

**Dated sector comparisons.** Supply the same membership JSON as for
`scan --membership`. Set `sector` on each interval. Add `industry` to filter
within a sector and `cik` to verify the historical issuer. For example, save
this illustrative roster as `peers.json`.

```json
{
  "source": "Example technology peers", "coverage": "partial",
  "coverage_start": "2022-01-01", "coverage_end": "2023-12-31",
  "intervals": [
    {"issuer_id":"1", "symbol":"AAPL", "cik":"0000320193", "sector":"Tech",
     "effective_from":"2022-01-01", "known_from":"2022-01-01"},
    {"issuer_id":"2", "symbol":"MSFT", "cik":"0000789019", "sector":"Tech",
     "effective_from":"2022-01-01", "known_from":"2022-01-01"}
  ]
}
```

```bash
ofclient sector tech --membership peers.json --years 2022,2023 --known-at 2024-04-30 --limit 1
ofclient sector tech --membership peers.json --years 2022,2023 --known-at 2024-04-30 --metric free_cash_flow
```

Python, Async and MCP expose `get_sector_comparison("tech", membership,
[2022, 2023], known_at="2024-04-30")`. Use one EDGAR metric per call.
See `sector.comparison.metrics` in capabilities for the list. The default is
`revenue`. Use up to 10 fiscal-end calendar years and 100 distinct tickers.
Membership is effective on December 31 of each year or the cutoff if earlier.
The same completed US session gates membership disclosures and filings for
every year. Repeat the returned `known_at` and roster on each page.

Within each year, ranks descend by value. Ties share rank. Quartiles and
interquartile range use all eligible peers before paging. Use `--offset`
and `--limit` (1–100 per year, default 25). Check `page_limited`, `next_offset`,
`missing` and `unclassified` in each year. Duplicate filing CIKs are excluded.
Each ranked row carries base-unit values, derivation and filing evidence.
Revenue shares and the sum of squared percentage shares (HHI, 0–10,000)
describe the covered peers only. Treat this as a proxy. A partial roster,
missing filings and different fiscal end dates can distort comparisons.

**Foreign issuer comparisons.** Values from 20-F filers need explicit
conversions. Add `conversions` to the same roster. This rate is illustrative.

```json
"conversions": [
  {"symbol":"ASML", "cik":"0000937966", "fiscal_date":"2024-12-31",
   "known_from":"2025-01-02", "source":"Example FX table", "currency":"EUR",
   "usd_per_unit":1.08, "fx_basis":"period_average", "shares_per_listed_unit":1.0}
]
```

Use `period_average` for income and cash flow, and `period_end` for balance
sheets. `shares_per_listed_unit` is the number of ordinary shares per listed
unit and applies to EPS and share counts only. Supply one entry per symbol
and fiscal date. An entry with `known_from` after the cutoff is ignored.
Converted rows keep `reported_value`, `reported_unit`, `conversion` and
`conversion_formula`. Rows without a usable conversion stay in `missing` as
`fx_conversion_required`, `listing_conversion_required` or
`conversion_identity_mismatch`. The client does not check the supplied rates.

**Peer comparison.** `ofclient comps AAPL --peers MSFT,GOOGL` or
`get_comps("AAPL", ["MSFT", "GOOGL"])` returns the target first, then
distinct peers in input order. Omit peers to use up to eight provider
suggestions. Check `selection_source` and `omitted_peers`. Suggestions can
span countries and industries. Selection costs one call from the same
budget as batch research. The benchmark and worker options also apply.

Each row lists dates, sources, retrieval times and 16 metrics or exclusion
reasons. Revenue and net income growth compare successive regular fiscal
years. Margins use the latest full FY, including FCF from a matching cash
flow statement. EV/sales and EV/EBITDA use current bridge EV over FY flows.
Bank debt warnings exclude both multiples. FCF yield uses FY FCF over
current equity value. Cross-currency joins and nonpositive denominators
are excluded. P/E, P/B, ROE, ROA and debt/equity carry the provider field
and its period basis. Read `unit` before formatting. For example, a margin
of 0.25 is 25%, while excess return is already in percentage points.
Compare fiscal end dates across issuers before interpreting differences.

**Peer statistics.** `ofclient comps AAPL --peers MSFT,GOOGL --fields statistics.pe_ratio`
returns the included symbols, exclusions, count, min, p25, median, p75 and max.
Each metric uses the target's basis and unit, excluding the target. If the
target has no value, the most frequent peer basis and unit win (first seen
breaks ties). Quartiles interpolate at `(count - 1) × p`. One observation
gives the same value throughout. Empty samples return null quantiles.
`target_premium_pct` is 100 × (target / median − 1) for a positive median
and an available target. Otherwise see `premium_exclusion`.

**Reproduce a comparison offline.** Opt in with `manifest=True` on
`get_comps` in Python, Async or MCP, or save the CLI JSON.

```bash
ofclient comps AAPL --peers MSFT,GOOGL --manifest > comparison.json
ofclient comps-replay comparison.json --fields statistics.pe_ratio
```

Pass the returned manifest to the MCP tool `replay_comps` or the Python
function `onefinance.core.comps.replay_comps`. CLI replay also accepts
`-` for stdin. The `comps/2` manifest stores normalized balance sheets,
market cap sources and 22 daily bars per covered symbol, including the
benchmark. Bars retain close, adjusted close, adjustment basis and any
reported splits and cash dividends. Replay uses adjusted closes as supplied
and never applies the events twice. Missing event coverage stays unknown.

Replay rebuilds enterprise value, 21-session returns, excess returns and
peer statistics offline. It preserves request counts and partial failures.
Use `manifest.calculations` for dated values, units and formulas. Each
`input_ids` entry points to another calculation ID or is a JSON Pointer
into the decoded `inputs_json`. For instance, the first company's debt can
come from `/pack/rows/0/balance/total_debt`. Replaying verifies calculated
values against the underlying inputs. Earlier `comps/1` snapshots lack
these inputs and require a new capture.

Inspect `metadata.offline`, `calculation_version`,
`captured_at`, per-source oldest fetch times and ages in seconds, and warnings.
The frozen manifest stores a JSON string and SHA-256 checksum. Keep it
unchanged. Unsupported versions and altered inputs are rejected. The
checksum detects corruption and does not authenticate the sender.

**Batch research.** `ofclient research AAPL MSFT --benchmark QQQ` and
`get_research(["AAPL", "MSFT"], benchmark="QQQ")` keep first-seen order and
deduplicate symbols. Each row includes a quote, profile, ratios, EV bridge,
up to two regular annual income statements, latest annual cash flow and a
21-session adjusted-close return. Excess return is in percentage points
against a single benchmark (default SPY) over the same 22 completed sessions.
Inspect `covered`, `errors`, `ev.missing` and `ev.exclusions` before using a row.
Coverage measures retrieved parts, not the availability of every field.

`--max-workers` bounds concurrent symbols (default 4, range 1–16).
`--request-budget` defaults to 64 client calls. Each quote or profile batch
costs one call per chunk of up to that many workers. Cache hits and explicit
provider retries count. Internal HTTP requests and router fallback can vary.
When the budget runs out, completed parts remain available and the rest
report `BUDGET_EXHAUSTED`. See `requests_used` and `benchmark_error`.
CLI and MCP omit full statement citations here. Use `financials` for details.

**Enterprise value.** `ofclient ev AAPL` and `get_enterprise_value("AAPL")`
in Python, Async and MCP use the quote market cap or the profile market cap
when unavailable. The profile supplies the listing currency. Check
`equity_fetched_at` when no quote timestamp exists. The latest FMP quarterly
balance is preferred for explicit preferred equity and minority interests,
then EDGAR's latest ending balance and routed quarterly data. All balance
inputs come from one sheet. Citations identify the selected lines.

The calculation adds debt, preferred equity and minority interests to
market cap and subtracts cash and equivalents. Restricted cash and
investments are excluded. Missing preferred or minority amounts leave
only `equity_plus_net_debt`. Check `missing`, `exclusions` and `errors`.
`difference` is computed EV less vendor EV and `difference_pct` uses a
positive vendor EV denominator. The comparison requires confirmed matching
currencies. Yahoo supplies the preferred snapshot. Dates and debt definitions
may differ, particularly for banks flagged with `bank_debt_definition`.

**Balance sheets.** EDGAR and Finnhub report `total_debt` only for a combined
debt fact. A lone long-term balance leaves it null. `current_debt` and
`long_term_debt` both include `current_maturities`. For a candidate total,
use current debt plus `noncurrent_debt`, or `short_term_borrowings` plus
long-term debt. Commercial paper can be part of short-term borrowings.
Lease liabilities stay separate. `cash_including_restricted` never substitutes
for available cash. Short-term investments include current marketable securities
when reported. Other providers retain their own reported totals.

The CLI and MCP expose complete component sums in `metadata.derived_candidates`
when a total is unavailable. Discrepancies above 0.5% of the larger absolute
amount appear in `metadata.quality_issues`. Reported amounts remain unchanged.

**Comparable units.** Statements use whole currency units. Yahoo uses
`financialCurrency` ahead of the listing currency. If the provider does
not establish the currency, `currency_confirmed` is false. A fallback
currency is for display only. A conflicting fact unit triggers
`metadata.quality_issues[].code = "unit_mismatch"`.

Python's `from onefinance import comparable_values` supports checks such as
`comparable_values(rows, "revenue")`. It returns values in input order for
one issuer and statement type. Missing evidence, incompatible units or
unconfirmed currencies raise `INSUFFICIENT_DATA`. EPS and share counts
also require a common `citations[FIELD].split_basis`. A matching filing
accession allows comparisons within that filing. Different filings may use
different share bases. No historical split or FX conversion is inferred.
Check period lengths and dates separately.

**Cash-flow detail.** Yahoo and FMP preserve signed cash movements for
acquisitions, investments, debt and common shares. Compare `acquisitions_net`
with the purchase and disposal breakdown, and `net_debt_issuance` with
`debt_issued` and `debt_repaid`. Avoid summing a net line with its components.
Gross debt flows can cover long-term instruments alone. Check
`net_short_term_debt_issuance` and `net_long_term_debt_issuance` before
reconciling them to the total. FMP reports net debt issuance and acquisitions
without the gross breakdown.
Its `dividends_paid` uses `netDividendsPaid` when available. Yahoo supplies
common dividends. Both expose working-capital changes, stock compensation
and repurchases where available. Other providers can have narrower coverage
and different outflow signs.

**Accounting checks.** CLI and MCP `financials` flag discrepancies in
`metadata.quality_issues` with `reported`, `expected`, signed `difference`
(reported minus expected) and absolute `tolerance`. These checks require
all inputs on the same row. Missing values remain unknown.

- Assets should equal liabilities plus `consolidated_equity` including
  noncontrolling interests. Parent equity alone is insufficient.
- Basic EPS uses `net_income_common / weighted_avg_shares_basic` with positive
  shares. The tolerance is at least 0.005 per share for rounding. Diluted EPS
  can require numerator adjustments and is excluded.
- Free cash flow uses operating cash minus `capital_expenditure` for every
  provider. **Migration** — Yahoo and FMP now expose spending as positive
  outlays and reversals as negative. Remove any caller-side sign inversion.
  Use `--citations` to recover the signed input in `raw_value`.
- Cash at period end uses beginning cash plus operating, investing, financing
  and FX cash flows. An absent FX amount skips the check.

These checks use 0.5% of the larger absolute amount. The existing gross-profit
check uses 0.5% of revenue. Differences are prompts to review the filing,
especially where providers use different definitions.

**Migration from 0.3.1.** Python statement values can now be `None`. In JSON,
a missing EPS previously returned as `{"eps_basic": 0.0}` becomes
`{"eps_basic": null}`. An explicit reported zero stays zero. Guard arithmetic
against missing inputs. The CLI and MCP flag missing core fields or contradictions
with `metadata.data_quality = "partial"`. Inspect `quality_issues` for the
affected fiscal dates. `missing_fields` also lists unavailable optional items.
Both expose computed values separately in `metadata.derived_candidates`.
Rows with no usable core data across the entire response trigger provider fallback.

`earnings` and `estimates` try the next provider on empty or all-null
answers. Earnings rows with only an announcement date remain useful for
event checks. FMP, Twelve Data and unmatched Yahoo announcements use
`report_date`, `fiscal_date: null` and `period: "unknown"`. Do not infer a
fiscal quarter from an announcement. Reported zeros count as data. A forced `--provider` can return
an empty list and uses a separate cache. With automatic routing, inspect
`metadata.cache_status` for stale results and `error.effective_code` for
`DATA_NOT_FOUND` when coverage is exhausted.

`estimates` includes independent EPS and revenue coverage. Yahoo provides
relative `horizon` labels such as `0q` and `+1y`, `eps_basis` when disclosed,
and separate `eps_currency` and `revenue_currency` fields. FMP returns annual
fiscal dates, which can include past periods. Finnhub rows keep their period
and parsed fiscal date. `frequency` is annual, quarterly or null. A fiscal end
does not establish an announcement date. `estimate_as_of` stays null when the
source omits the consensus timestamp. `fetched_at` only dates retrieval.

`ofclient ratios AAPL --provider finnhub` returns `enterprise_value` in
whole currency units. Remove any caller-side multiplication by a million.
`raw_values` preserves the selected provider numbers before scaling.
`metadata.metrics` identifies source units where conversions apply.

Ratios use fractions for yields, margins and returns. For example, a Yahoo
yield of 0.33 percentage points becomes `{"dividend_yield": 0.0033}`. Remove
any caller-side division by 100 for normalized fields. Yahoo debt/equity
also uses a multiple, so a raw 79.5 becomes 0.795. See CLI and MCP `metadata.metrics`
for units, basis and source fields, and `data[].source_fields` for each
row's exact mapping. A trailing P/E can include unusual items. An
`includes_nonrecurring` value of `unknown` means the provider did not establish
the treatment. Compare `metadata.requested_period` with the returned period.
Alpha Vantage reports trailing figures even on a quarterly request. Some
overview fields have a different or unknown basis.

Forced `ratios --provider` requests use separate cache and last-known-good
entries for each source. A stale response can only come from that source.
`--no-cache` skips the normal cache read but can still return a stale
response on failure. Check `metadata.cache_status` and the row's `source`.

Old statement, ratio and price cache entries expire naturally.
New reads bypass these entries, including financial last-known-good copies.

**Price and indicator windows.** `adjusted` identifies selection of
`adj_close` for display. Check `split_adjusted` separately for the OHLC
basis. Read `split_events_in_window` together with `split_coverage`.
Unknown coverage may conceal additional splits. History and locally cached
actions supply the evidence without extra actions requests. A known split
on an unsafe basis limits indicators to the bars since that split. Check
`bars_used`, `indicator_stale` and `stale_reason` for `unsafe_split_window`.
Yahoo's empty placeholder row for an exchange closure (for example `^VIX`
on Christmas) is dropped. A malformed bar on a trading day is skipped, never
interpolated, and the request fails only when no valid bar remains. For NYSE
symbols, a daily request without `--provider` fills a trading day that the
first provider lacks with the next provider's real bar (Yahoo once dropped a
full session). The filled bar keeps its own `source`, `metadata.filled_sessions`
lists it, and its `adj_close` uses the adjustment factor of the bars on both
sides; next to a dividend ex-date that factor is unknown, so the day stays
missing. `missing_sessions` lists trading days that still have no bar inside
the window, and `data_quality` is `partial` when there are any (`unknown` for
symbols on other calendars). The annotated series (`price`, `get_price_series`) also lists
completed sessions after the last bar that the window asks for in
`missing_trailing_sessions` and sets `data_quality` to `partial`; holidays and
a session that has not closed (16:00 ET) do not count. A partial series is cached for at most 60 seconds, and
indicators computed from it set `indicator_stale` with a `missing_sessions`
reason. The client refreshes the full range when a price extension reports a split. An announced split changes the cache
keys for all daily windows on its US/Eastern ex-date. When no completed bar
covers the new basis, `split_after_last_bar` is true. The pre-split indicators
remain available as historical values, and live comparisons return null.

**Error handling.** Branch on `error.effective_code`: the most specific
stable classification. `error.code` keeps the established aggregate value
(`ALL_PROVIDERS_FAILED`) for existing readers. When the providers disagree,
`effective_code` is `MIXED_FAILURES`; inspect `failures`. A provider that does
not serve the endpoint does not decide the cause. `retry_after_seconds` is the
earliest delay after which a route can be retried, rounded up; each cooling
entry in `providers_skipped` has its own `retry_after_seconds`. A null delay
means no exact wait is known. `error.by_symbol` and `metadata.error_details`
carry the same fields per symbol.

stdout always holds exactly one JSON document, also for an unexpected
exception (`INTERNAL_ERROR`, exit 2). Library logs stay off stderr unless you
pass `--verbose` or set `OFCLIENT_VERBOSE=1`. Read the two streams separately.

| Cause | Caller action |
|---|---|
| `SYMBOL_NOT_FOUND` | Verify the symbol before retrying. |
| `ENDPOINT_NOT_CONFIGURED`, `PLAN_RESTRICTED`, `ACCESS_DENIED` | Check configuration or access with `doctor` and `providers check`. |
| `RATE_LIMITED`, `COOLDOWN` | Respect the reported delay. |
| `PROVIDER_DOWN`, `TIMEOUT`, `NETWORK_ERROR` | Use another source or back off when retryable. |
| `ALL_PROVIDERS_FAILED` | Inspect the individual failures for mixed causes. |

`metadata.provider_attempts` includes request IDs for audit correlation.
`providers_skipped` lists missing keys and routing exclusions. Check
`fallback_used` and `stale_age_s` before citing an older response. A Yahoo
ticker news outage or empty feed can fall back to exact matches from Yahoo Search,
identified by `news_route: "yahoo_search"`. Both routes depend on Yahoo.
Quote volume of zero is ambiguous. Check `volume_status` for single quotes
and `zero_or_unavailable_volume` for a batch. Partial `quotes` responses keep
the successful rows and expose per-symbol causes and retry delays under
`metadata.error_details`. For a wholly failed multi-symbol request, use
`error.by_symbol`. Enrichment attempts count toward provider activity and
share cooldowns across clients using the same cache.

**Sessions, futures and options.** A quote's `price` is always the regular
session price. When yfinance answers or fills the quote, `market_state`,
`pre_market_price`/`pre_market_time` and `post_market_price`/`post_market_time`
report extended trading separately, with `exchange_timezone` and
`data_delay_minutes`. Futures quotes (`NQ=F`) add `contract_expiry` and
`underlying_contract` as Yahoo reports them; around a roll the two can refer
to different contracts. Daily bars and indicators use regular-session data only.
Each option contract has `quote_quality` (`two_sided`, `one_sided`, `zero`,
`crossed`), a `mid` only for a valid two-sided market, `last_trade_time`, and
`multiplier`. Massive also supplies `quote_time` and its published Greeks;
Yahoo leaves Greeks null by default. Chain metadata has `market_session`
and `quote_quality_counts`. Indicators list null fields in
`insufficient_fields`; MA200 needs `--range 1y` or longer.

`capabilities --availability` and `providers check` summarize the last four
hours of local provider observations. One failed attempt or a successful
Yahoo Search fallback marks a provider endpoint degraded. Two consecutive
failures mark it down. A normal success restores it. Missing symbols do
not count against endpoint health. Unknown means there is no recent evidence.
An endpoint is down only when every eligible provider is down.

**Monitoring baskets.** Pass comma-separated tickers to `price` or
`indicators`. Each distinct symbol produces one result in first-seen order,
with its own status, data, error and metadata. The default concurrency is two
workers. Use `--max-workers 1` for strict sequencing. Values up to eight
are supported. Partial results exit successfully, so check `metadata.failed`.
If all symbols fail, check `error.by_symbol`. The summary counts observed
provider attempts and full cache hits. Provider calls can include several
HTTP requests. Remaining quota is unknown. Reuse the same date range and
pass `--no-quote` to compute indicators from cached prices alone. Use
`indicators --dry-run` to inspect `would_fetch_history` and `would_fetch_quote`
separately. The forecast accounts for reusable ranges, compatible quotes
and explicit cache bypasses.

**Daily indicator history.** Use [`indicators --series`](docs/cli-usage.md#daily-indicator-series)
for dated values, window extrema, crossings and confirmed price and oscillator
pivots. Series use completed bars without a live quote. For example,
`ofclient indicators 7203.T,0700.HK --series rsi14 --cross rsi14:50`
uses each verified listing's local sessions and closing times. Check
`metadata.session_calendar`. An unknown calendar suppresses crossings and
marks divergences as insufficient. Check `warmup_bars`
and each row's `missing` before interpreting a short listing history.
MACD defaults to 12/26/9 with an EMA signal and a histogram of
`2 × (DIF − DEA)`. Python and Async use
`get_indicator_series("AAPL", "ema10,ema50,macd", window=60, cross="ema10:ema50")`.
MCP accepts the same series options on `get_indicators`. Omit `series`
on MCP or `--series` on the CLI for the original snapshot.

For cron, run `ofclient doctor` using the target environment's executable.
A shadowed PATH launcher (a different, possibly stale install) is an
error-level finding: reinstall so PATH matches (for a checkout,
`uv tool install --force <path-to-repo>`), or use the absolute command in
`executable.invocation`. The check leaves system links unchanged.

### Exit codes

| Code | Meaning |
|---|---|
| 0 | Success |
| 1 | Invalid argument (bad range, unknown statement, etc.) |
| 2 | Provider error, rate limit, or insufficient data for a derived metric (`INSUFFICIENT_DATA`) |
| 3 | Endpoint not supported by any configured provider |
| 4 | Configuration error (missing API key, bad config file) |

### Output compatibility

Agents and scripts can depend on the CLI and MCP output contract:

- The envelope fields (`schema_version`, `status`, `command`, `data`, `metadata`, `error`), error `code` strings, and exit codes do not change within a `schema_version`.
- Status has two vocabularies: the envelope `status` is `success`, `error` or `dry_run`; a top-level `data.status`, where present, is data completeness — `ok`, `partial` or `unavailable` (some endpoints only `ok`/`partial`). `ofclient capabilities` lists each command's `status_values` (`[]` when data carries no status). Domain values that used to sit in top-level `status` moved to named siblings: `detail_status` (article-detail), `catalog_status` (macro-series), `wall_status` (options-walls) and `action_status` (config init, audit truncate). Field-level statuses keep their domain values.
- New fields, new metadata keys, and new commands or tools can be added at any time. Ignore keys you do not know.
- A change that removes or renames a field, or changes its type or meaning, increments `schema_version`.

## Provider coverage

| Endpoint | FMP | Finnhub | Twelve Data | YFinance | Alpha Vantage | Massive | EDGAR | Cboe | Nasdaq | Treasury | FRED |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `get_price_history` | ✓ | ✓* | ✓ | ✓ | ✓ | ✓ | — | — | ✓¶ | — | — |
| `get_quote` | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | — | ✓ | — | — | — |
| `get_quotes` (native batch) | — | — | ✓ | — | — | — | — | — | — | — | — |
| `get_info` | ✓ | ✓ | — | ✓ | ✓ | ✓ | — | — | — | — | — |
| `get_financials` | ✓ | ✓ | — | ✓ | ✓ | — | ✓ | — | — | — | — |
| `get_ratios` | ✓ | ✓ | — | ✓ | ✓ | — | — | — | — | — | — |
| `get_earnings` | ✓ | ✓ | — | ✓ | ✓ | — | — | — | — | — | — |
| `get_insider_trades` | ✓§ | ✓ | — | ✓ | — | — | — | — | — | — | — |
| [`get_insider_activity`](docs/cli-usage.md#form-4-activity) | — | — | — | — | — | — | ✓ | — | — | — | — |
| `get_dcf` | ✓ | — | — | — | — | — | — | — | — | — | — |
| `get_news` | — | ✓ | — | ✓ | ✓ | ✓ | — | — | ✓ | — | — |
| `get_corporate_actions` | ✓ | ✓ | — | ✓ | — | ✓ | — | — | — | — | — |
| `get_institutional_holders` | — | — | — | ✓ | — | — | — | — | — | — | — |
| `get_analyst_data` | ✓ | ✓ | — | ✓ | — | — | — | — | — | — | — |
| `get_options_expirations` | — | — | — | ✓ | — | ✓ | — | — | — | — | — |
| `get_option_chain` | — | — | — | ✓ | — | ✓ | — | — | — | — | — |
| `screen_stocks` | ✓§ | — | — | ✓ | — | ✓ | — | — | — | — | — |
| `get_sector_overview` | — | — | — | ✓ | — | — | — | — | — | — | — |
| `get_earnings_calendar` | ✓ | ✓ | — | ✓ | ✓ | — | — | — | — | — | — |
| `get_next_earnings` | — | ✓ | — | ✓ | — | — | — | — | — | — | — |
| `get_forward_estimates` | ✓ | ✓ | — | ✓ | ✓ | — | — | — | — | — | — |
| `get_options_analytics` | — | — | — | ✓ (derived) | — | — | — | — | — | — | — |
| `get_short_interest` | — | — | — | ✓ | — | — | — | — | — | — | — |
| `get_market_sentiment` | — | — | — | — | — | — | — | ✓ | — | — | — |
| `search_symbols` | ✓ | ✓ | — | ✓ | — | — | — | — | — | — | — |
| `get_fund_holdings` | ✓§ | ✓§ | — | ✓ | — | — | — | — | — | — | — |
| `get_fund_sector_weights` | — | — | — | ✓ | — | — | — | — | — | — | — |
| `get_rating_changes` | ✓ | ✓§ | — | ✓ | — | — | — | — | — | — | — |
| `get_mutual_fund_holders` | — | — | — | ✓ | — | — | — | — | — | — | — |
| `get_sec_filings` | — | — | — | ✓ | — | — | ✓ | — | — | — | — |
| `get_sec_filing_section` | — | — | — | — | — | — | ✓ | — | — | — | — |
| `get_ipo_calendar` | ✓§ | ✓ | — | ✓ | — | — | — | — | — | — | — |
| `get_splits_calendar` | ✓§ | — | — | ✓ | — | — | — | — | — | — | — |
| `get_market_status` | — | ✓ | — | ✓ | — | — | — | — | — | — | — |
| `get_industry_overview` | — | — | — | ✓ | — | — | — | — | — | — | — |
| `get_economic_calendar` | ✓ | ✓ | — | ✓ | — | — | — | — | — | — | — |
| `get_treasury_rates` | ✓ | — | — | — | — | — | — | — | — | ✓ | — |
| Real yield input for `get_treasury_curve(real=True)` | — | — | — | — | — | — | — | — | — | ✓ | — |
| `get_macro_series` | — | — | — | — | — | — | — | — | — | — | ✓ |

> **Note on batch quotes:** `get_quotes` uses Twelve Data's native multi-symbol endpoint when available. For other providers, it fans out concurrent single `get_quote` calls automatically.

Batch quotes return provider fields without null-fill enrichment. They share the cache used by `get_quote(..., enrich=False)`. Both can reuse enriched single-quote entries without overwriting them. Enriched requests can also reuse lightweight entries when every configured enrichment trigger field is populated. Reuse preserves the original expiry; `no_cache=True` bypasses it. Use `get_quotes(symbols, enrich=True)` or `ofclient quotes AAPL MSFT --enrich` to fill missing fields through concurrent single-quote routes. Each unique symbol has its own audit request ID. Single quotes remain enriched by default. Client symbol inputs are trimmed, uppercased, and validated before routing; pass separate list elements to the Python batch API.

Enrichment records unsupported provider calls in the same negative cache as primary routing. A recent successful filler call prevents a later symbol-specific 402/403 from disabling that provider for every symbol. Providers that declare they cannot populate any missing trigger field are skipped. Invalidating quotes also clears their cached enrichment data.

`get_analyst_data` fills missing rating counts from the next provider in its tier. For example, when FMP returns only price targets, the counts come from yfinance and `source` is `fmp+yfinance`.
Yahoo includes the regular-market quote alongside its targets as
`reference_unit`, `reference_price` and `reference_at`. This time dates the
quote only. Check `target_error` and `rating_error` when only one feed answered.

`search_symbols` and `get_rating_changes` try the next provider when one returns no rows. Search results can include futures and currency pairs (`SAAPL=F`, `EURUSD=X`). Yahoo publishes only the largest fund positions, usually the top 10. `get_sec_filings` caches the full list per symbol, so `form` and `limit` filters do not cost another provider call. `split_ratio` is new shares per old share: 4.0 is a 4-for-1 split and 0.5 is a 1-for-2 reverse split.

§ Needs a paid plan: FMP insider trades, the FMP screener, FMP ETF holdings, the FMP IPO calendar, and FMP split-calendar ranges beyond the current week; Finnhub upgrades/downgrades and ETF holdings. On a free key these return HTTP 402/403, which is cached as "not supported", and the router uses the next provider.

¶ Nasdaq daily history: US stocks and ETFs only (no indices, futures, FX, crypto or foreign listings), at most the last 10 years, split-adjusted closes with no dividend adjustment (`adj_close` equals `close`) and no split events. It is the last price-history fallback and the default `--cross-check` reference when no key is set.

**News search.** Omit the symbol for market news. Use `--keyword` for a
case-insensitive literal match on the title, summary, topics or keywords.
The default searches one recent feed (up to 50 rows). Add `--history` with
both bounds for up to eight provider queries per cache miss. Finnhub
refills ticker history by date. Alpha Vantage splits full windows and
Massive follows continuations. Both also accept market windows when
authorized. Inspect `metadata.archive` for request limits, uncovered dates,
overlap and revisions. `issuer_tag` describes provider attribution.
`matched_rows` counts articles. `verified_issuer_events` stays null. Dates are inclusive UTC days. Timestamps
require an offset. Time filters exclude unknown publication times.
Yahoo's `listed_at` and retrieval time never replace `published_at`.

Pass `metadata.next_cursor` back with the same filters via `--cursor`.
In Python, `page = client.get_news(keyword="earnings", limit=5)` returns
a list with `page.next_cursor`. Use `cursor=` to continue. Each page
contains unique stories, newest first, with undated stories last.
`history_complete=false` applies even on the last page. A search with no
matches cannot establish that nothing happened. See
[publication windows](docs/cli-usage.md#publication-windows) for provenance,
deduplication and coverage.

Use `ofclient news AAPL --article-id "$ARTICLE_ID"` with the original feed
filters to look up a story across local pages. Inspect
`metadata.article_evidence` for missing fields. Supply authorized dated
figures or attributed quotes with [`--evidence-file`](docs/cli-usage.md#article-evidence).
The extract must match the observed link and revision. It stays separate
from provider fields and out of the shared news cache.

**Provider article detail.** `ofclient article-detail FEED
"$PROVIDER_ID" --symbol AAPL` or `get_article_detail(feed,
article_id)` resolves a feed-native provider article ID strictly
within its own feed; cross-feed IDs and R123 `article_id` hashes
are rejected, and R123 caller extracts stay separate evidence.
No current provider offers a licensed article-detail endpoint —
Massive, Finnhub, Alpha Vantage, FMP, Nasdaq and Yahoo news are
list/summary feeds (checked 2027-01-02) — so a provider feed
returns metadata only, flagged
`revisions_unavailable_from_publisher` with license terms
unavailable, never presented as versioned detail. Supplying
`--inputs feed.json` with a caller-authorized licensed feed
(`feed_id`, `source` and `license` required; rows carry
revision/version, published/updated timestamps, publisher and
body) returns that feed's versioned evidence with its license
terms and full version list.

**Social discussion.** Use `ofclient social ABC --input posts.json` or
`client.get_social_discussion("ABC", inputs=sample)` to summarize an
[authorized sample](docs/cli-usage.md#social-discussion) locally. Inspect
daily mentions, unique accounts, missing UTC dates and the sample size
for each source and scoring method. A retail or institutional breakdown
requires caller citations. Social evidence stays separate from news
sentiment, Cboe put/call ratios and filed holdings.

Keyless sources: Nasdaq serves news from its RSS feed (ticker queries require a matching tag). The US Treasury serves the daily yield curve. yfinance serves the macro calendar. Cboe serves put/call ratios from its daily statistics file (the latest published trading day; see `as_of_date`).

The screener returns US listings by default. Add `country=all` to include foreign listings (prices in local currency). Massive cannot filter by sector or by numbers, so it answers only `exchange`, `search`, and `limit` queries; other filters go to the next provider.

Not covered: Yahoo's ESG (sustainability) data returns HTTP 404 upstream, so no adapter can serve it.

> \* Finnhub free-tier returns HTTP 403 for price history; treated as plan restriction (NotSupportedError). Paid plans may work.

## Running tests

```bash
# Unit tests only (no network)
uv run pytest tests/ -m "not integration"

# All tests including live API calls (requires API keys in env)
uv run pytest tests/ -m integration

# Single test file
uv run pytest tests/unit/test_client.py -v
```

### Audit accounting and availability

`audit stats` separates `logical_requests` (unique dispatch request IDs) from
`provider_attempts`. Provider methods may make several HTTP requests internally,
so `http_calls` is unknown (`null`); `total_api_calls` remains an alias for provider
attempts. HTTP-backed unsupported responses and failed or unused enrichment calls
count as attempts. Timed-out enrichment workers record their attempt when they end.

`cache_hits` counts cached items; `cache_hit_rate` counts requests served entirely
from cache. A batch mixing cached items and provider calls is not fully cached.
Stale fallback shares the request ID of its failed provider attempts.
`request_complete` records dispatch latency and success, partial, or error;
`completed_requests` shows coverage because older logs lack completion records.
Composite operations can dispatch multiple requests.

For `price`, `quote`, and `indicators`, response `metadata.cache_hit` reports actual
full cache reuse, including covering-range reuse. A miss, bypass, or price-range
extension is not a full hit. `cache_status` summarizes the outcome; `cache_requests`
lists each calculation request's endpoint and outcome (including both history and
quote requests for indicators). These fields work with audit-file logging disabled.

Price-history date ranges are inclusive. Daily cache lifetimes are shortened when
the latest completed session is missing, and cannot cross the next relevant session
boundary. Extensions refresh unfinished boundary bars; indicators use completed
daily bars under the existing conservative US/Eastern 16:00 close convention.
The cache-key/index version change bypasses older price entries automatically.

Cache diagnostics record `bypass`, `absent_or_expired`, `range_reuse`,
`range_extension`, and `compatible_quote`, plus cache writes with their TTL.
Diskcache removes expired values, so a miss alone cannot distinguish expiry from absence or eviction.
Use `audit recent --request-id ...` to correlate decisions with provider attempts.

`capabilities --availability` and `providers check` report configured endpoint
routes as `unverified`, `plan_gated`, `cooldown`, or `no_provider`. They use local
configuration and cached failures; an eligible route is not proof of live access.
This makes macro-calendar subscription blocks explicit without adding a new feed.
`providers check --ping` checks provider liveness, not every endpoint.

## Watchlist relative strength

```bash
ofclient rank NVDA AMD MU --benchmark SPY
ofclient rank --symbols-file watchlist.txt --as-of 2026-12-29
```

Supply tickers or a comma/whitespace-separated UTF-8 file. Duplicates count once.
The scan uses validated US daily closes. Check metadata.by_symbol, covered and data.errors.
Returns span 21/63/126/189/252 sessions. score_pp weights excess over SPY
(or --benchmark) at 63/126/189/252 sessions by 40/20/20/20 percent.
A missing input leaves rank null. Equal scores share the best tied rank.
Percentile is 100 × (ranked − rank) / (ranked − 1), null for a single member.
Positive rank_change_21 means improvement since 21 sessions ago. Check
ranked and ranked_21_ago for changes in coverage. rs_high_252 compares
the current close ratio to its 252-session high. Ranks apply only to this list.

## Watchlist breadth

```bash
ofclient breadth NVDA AMD MU --as-of 2026-12-29
```

Accepts the same ticker list or --symbols-file as rank. current and previous
(5 and 20 completed sessions ago) show advances, declines, unchanged and
their advance/decline ratio (null without declines). participation gives
count, eligible and pct for closes above 20/50/150/200-session simple averages,
252-session highs/lows including ties, confirmed weekly stages 0–4 (35 weeks
minimum), and fresh breakout or failure events using the breakout detector.
Unknown stages are excluded. changes_pp subtracts earlier percentages from
current values. Check eligible at both dates because membership can differ.

## Simultaneous pattern matches

```bash
ofclient patterns NVDA AMD --include vcp,tight-closes --require-all --matched-only
ofclient patterns AAPL --category growth --min-matches 2 --within 60 --stats
```

Use either --require-all or --min-matches 1 through the number of selected
detectors. The same bar must satisfy the threshold using --matched-only
state rules. Missing inputs never qualify. combination.match_dates lists
qualifying bars and evidence holds the latest simultaneous readings.
With --stats, combination.stats counts consecutive qualifying runs.
Individual detector histories keep their own dates. No joint match yields
empty patterns or omission from batch results. Python and MCP use require_all
and min_matches. Use --timeframe both with the confluence category for
detectors that combine daily and weekly evidence.

## Breakout quality

```bash
ofclient patterns NVDA --include breakout --within 60
```

A close above the preceding 20-bar high fixes the pivot. Inspect
breakout.quality for trigger and ending close distance above that pivot,
peak high extension including the trigger, close position in the trigger range
and volume expansion (at least 1.5 times the preceding 20-bar mean).
The first low touching the pivot while closing at or above it records a
retest, its depth and volume relative to the trigger. A close below the pivot
ends measurement at failure. All elapsed times count bars after the trigger.
An active run expires after 20 subsequent bars. Unobserved events, zero-range
close positions and unavailable volume comparisons are null.

## Pattern path statistics

```bash
ofclient patterns AAPL --include breakout --within 252 --target-pct 8 --by-stage
```

--target-pct implies --stats and requires 2–1260 bars. The default target
with --stats is +5%. For complete paths, each horizon adds median_return_pct,
mean_mfe_pct (best high), mean_mae_pct (worst low), median_bars_to_peak
(first highest high) and target_hit_rate_pct. Measure from the signal close,
including zero as the starting excursion and excluding the signal bar's
earlier range. These are upside measurements even for bearish detectors.
For breakout event_horizons only, failure_rate_pct counts paths with any
subsequent close below the original pivot among failure_samples. A path
can both fail and reach its target. No execution or stop order is simulated.

## Sector rotation

```bash
ofclient rotation --benchmark SPY
ofclient rotation XLK XLF XLE --as-of 2026-12-29
```

Defaults to XLB XLC XLE XLF XLI XLK XLP XLRE XLU XLV XLY. Tickers or
--symbols-file replace the pool. Rank by 63-session excess return. Positive
rank_change means a rise since 5 or 21 sessions ago. counts gives comparable
tickers at each cutoff. momentum_pp is the change in 63-session excess over
21 sessions. Positive excess with rising/falling momentum is leading/weakening.
Negative excess with rising/falling momentum is improving/lagging. Zero on
either axis is neutral. Missing history gives unknown. These are ETF price
comparisons without dividend reinvestment. Each row also carries the
close/benchmark `ratio`, its 21- and 63-session `ratio_roc_pct`, and
`ratio_z20`, the 20-session ratio ROC z-scored against its prior 252 values
(null when history or variance is insufficient).

## Option sensitivities

```bash
ofclient options AAPL -e 2027-01-15 --greeks --risk-free-rate 0.04 --dividend-yield 0.005
```

Python, Async and MCP expose `get_option_chain(..., model_greeks=True,
risk_free_rate=0.04, dividend_yield=0.005)`. Both inputs are required annual
continuous fractions. The example assumes 4% interest and a 0.5% dividend yield.
The selected provider supplies the chain. Spot uses normal quote routing.
`--dry-run` checks both cache entries. The raw chain stays unchanged.

`greek_model` records the spot, timestamps, inputs and units. The
[Black–Scholes–Merton model](https://www.macroption.com/black-scholes-formula/)
uses each contract's IV and actual time to 16:00 Eastern on expiry divided by
365 days. This European approximation omits early exercise and discrete dividends.
Per-share delta and gamma use a unit spot change, theta uses a calendar day,
and vega and rho use one percentage point of IV and interest respectively.
Provider values, including zero, take precedence. Each contract lists
`modeled_greeks` and a `greek_exclusion` if gaps remain. Check these and
`metadata.excluded_contracts` for stale inputs, missing IV or an unverified
100-share multiplier. A complete calculation does not guarantee a live market.

## Multi-leg option quotes

```bash
ofclient options AAPL --leg 2027-01-15:call:335:1 --leg 2027-01-15:call:340:-1
```

Python, Async and full MCP expose `get_option_strategy("AAPL", legs=[...])`.
Supply 2–24 distinct legs with `expiration` (YYYY-MM-DD), `kind` (call or put),
`strike` and signed integer `quantity` (positive long, negative short).
Use the same optional modeling inputs as above. One spot quote serves all expiries.

- Prices and Greeks include quantities and the 100-share multiplier.
  `net_ask` buys long legs at ask and sells shorts at bid. A positive value
  is a debit. `net_bid` uses the opposite sides. `mid` needs both bounds.
  Separate quotes do not guarantee simultaneous execution or available size.
- Inspect each leg's `issues` and the underlying contract. Missing or ambiguous
  contracts and unverified multipliers block basket totals. A missing Greek
  blocks only its own total. Yahoo has no bid/ask timestamp, so
  `quote_skew_seconds` stays null and quality is partial even with prices.
- `payoff_by_expiry` shows signed intrinsic value and P&L after the midpoint
  premium at zero and every strike. Interpolate linearly between points, then
  use `slope_above_last_strike`. Each date covers only legs expiring that day.
  Groups with missing contracts or uncertain deliverables are omitted.
  These [expiry payoffs](https://www.optionseducation.org/strategies/all-strategies/bull-call-spread-debit-call-spread)
  exclude fees, financing, early exercise and assignment.

## Dated dividends and splits

```bash
ofclient actions AAPL --start 2020-07-01 --end 2020-09-30 > actions.json
ofclient actions AAPL --start 2020-07-01 --previous actions.json --no-cache
```

Without `--start`, `actions` returns the existing provider list. With a start
date it reads Yahoo daily history on completed US sessions. Python, Async and
both MCP profiles expose `get_action_history("AAPL", "2020-07-01", end="2020-09-30")`.
The end defaults to the last completed session. Check `through`, `stale`,
`missing_sessions` and `issues`. Old cached bars can lack `cash_dividend`.
Use `--no-cache` to refresh them.

Each event has an effective `ex_session`, observation time and unit. A 4-for-1
split has value 4 and a 1-for-5 reverse split has value 0.2. Yahoo dividends
are USD per share on the provider's split-adjusted basis at fetch time.
Later splits can change earlier amounts. Avoid adjusting twice. For example,
[Apple's dividend history](https://investor.apple.com/dividend-history/default.aspx)
shows the original August 2020 dividend. Yahoo reports USD 0.205 per share
after the 4-for-1 split.

Check `split_coverage` and `dividend_coverage` separately. `none_reported`
requires a complete, settled USD history with explicit daily zeros for that
field. This describes provider coverage only. A missing field or incomplete
series yields `unknown`. An empty event array alone cannot establish absence.

Pass the saved JSON or its data object with `--previous` (Python and MCP
accept the data object as `previous`). Use the same symbol, start and a
nondecreasing end. Only the overlap is compared. `revisions` contains
observed before/after differences, including removals and additions. A null
value means no comparison was possible or requested. An empty list means
a fresh observation matched. Differences do not establish the cause or the
original publication date.

## Benchmark performance and risk

```bash
ofclient performance AAPL MSFT --benchmark SPY --risk-free-rate 0.04
ofclient performance QQQ --sessions 90 --rolling --fields rows.QQQ.rolling
```

Python, Async and both MCP profiles expose `get_performance(["AAPL", "MSFT"],
benchmark="SPY", risk_free_rate=0.04)`. Use up to 25 securities plus one
benchmark. The default window ends at the last completed US session. Set
`--as-of` for an earlier cutoff and `--sessions` for 20–1260 daily returns
(default 252). All rows require the same N+1 settled Yahoo split and dividend
adjusted USD closes. Check `excluded` before comparing peers. Missing days,
mixed sources and unverified units disqualify a series. An unusable benchmark
fails the comparison.

- Start and end levels determine total return. Annualized return compounds
  over 252 sessions. Maximum drawdown is a positive loss from a prior high.
  Recovery is the first close back at that high. A null recovery can mean
  the decline is ongoing or there was no decline. Check `depth_pct`.
- Risk uses simple daily returns. Volatility and tracking error annualize
  sample deviations of returns and active returns by √252. Correlations use
  returns. Downside capture compares geometric mean returns on benchmark
  down days as a percent. Check `down_sessions`.
- `--risk-free-rate` is an effective annual fraction, default 0. The daily
  equivalent is the target for Sharpe and Sortino. Both annualize mean
  excess return over deviation by √252. Sortino uses the root mean square
  of negative excess returns with zeros on other days. Information ratio
  uses active returns and their sample deviation. Calmar divides annualized
  compounded return by maximum drawdown. Zero denominators yield null.
- `regression` fits daily excess returns on benchmark excess returns with
  an intercept, classical beta standard error, arithmetic annualized alpha
  and R². `rolling` contains the latest fit over `--beta-window` sessions
  (default 60 or the full sample if shorter). Add `--rolling` for all windows.
- One-day historical VaR is the nearest-rank quantile of signed losses at
  `--confidence` (default 0.95). Expected shortfall averages the worst
  `sample_size × (1 − confidence)` losses with fractional weight on the
  boundary. Gains are negative losses. Check `tail_observations` since a
  small sample can leave only one observation driving the estimate.

## Volatility

```bash
ofclient volatility AAPL
ofclient volatility SPY --implied --fields implied.windows
ofclient volatility SPY --adjusted --as-of 2026-12-30
```

Use `get_volatility("AAPL", adjusted=True)` from Python, async or MCP.
The cutoff is the last completed US session on or before the requested
date. Each of `realized.20`, `realized.60` and `realized.90` uses one
more close than returns. Annualized volatility in percent is the sample
standard deviation of daily log returns times 100 times the square root
of 252. The default uses split-adjusted Yahoo closes. `--adjusted` uses
closes adjusted for both splits and dividends.

Check `sample_size`, `missing_sessions`, `splits`, `split_coverage` and
`issues` for each window. A missing session, unsettled bar, inconsistent
listing or unverified price basis leaves that window's volatility null
with zero returns used. No gap is bridged. A shorter complete window
can still be used. Requires a verified US listing in USD.

### Compare live implied and realized volatility

Add `--implied` or set `implied=True` on `get_volatility`. Live option
chains cannot be combined with `--as-of`. The realized sample still ends
at the last completed session. `implied.valued_at` dates the option side.

The target tenor in calendar days is 365 times the session count divided
by 252. For each target, check up to two Yahoo expirations on either side,
sharing duplicate requests. Use the nearest valid pair on each side.
Each expiration uses the earnings preview's two-sided quote and liquidity
checks and the mean of positive call and put IVs at the same strike.
`implied.points` shows the markets, original decimal IVs and annualized
mean IV in percent. A missing quote timestamp leaves quality partial.

`implied.windows` gives each tenor's signed offsets in days, the weight
on the later expiry and the sample size. An exact tenor uses its own IV.
Otherwise interpolate total variance (squared IV times days) linearly,
divide by the target days and take the square root. No extrapolation is
used. `spread_vol_points` is implied minus realized in volatility points.
An absent bracket or an incomplete historical window leaves the spread
null. Inspect `exclusion` and `implied.errors`.

## Macro time series

Run `ofclient macro-search cpi` to find a series, then
`ofclient macro-series CPIAUCSL --transform yoy_pct`, or pass the same
arguments to `search_macro_series` / `get_macro_series` in Python, async
or MCP. The morning brief `macro_series` view shows the latest headline
values (CPI and core PCE year over year, payroll change, unemployment,
fed funds, real GDP growth) from the same source.

Observations come from FRED's public `fredgraph.csv` download, keyless.
A curated catalog (CPI/core CPI/PCE/core PCE/PPI, payrolls,
unemployment, participation, claims, JOLTS, GDP, fed funds and target
range, industrial production, retail sales, housing, Michigan sentiment,
mortgage rates, ICE BofA credit index OAS/effective yields) carries unit, frequency, seasonal adjustment, source
agency and licensing per series. Search matches by name, alias, key or
code and surfaces ambiguous matches; nothing is auto-picked, and an
ambiguous name passed to `get_macro_series` is rejected with its
candidates. Any other FRED code can be fetched directly, with metadata
and licensing unknown. ISM survey data is not on FRED for licensing
reasons and is listed as unavailable, not approximated. Federal-source
series are public domain with attribution; copyrighted-source series
(Michigan sentiment, Freddie Mac mortgage rates, ICE BofA indices) are flagged.

Observations page by end date, newest first: pass `next_page_end` as
`--end` for the next older page. Transforms (`level`, `mom_pct`,
`yoy_pct`, `mom_change`, `yoy_change`, `annualized_mom_pct`) apply once
from the published level with the formula shown; a percent transform of
an already-percent rate is rejected in favor of percentage-point
changes. Period (reference period start) and release timing stay
separate: `--vintage-date` (alias `--as-of`) reads ALFRED values as
known on that date for point-in-time work, with `known_from` set to the
vintage date; the current vintage leaves `known_from` null because the
keyless CSV has no per-observation release timestamp, and its values
may be revised. Missing values are null with distinct states
(`missing_reported` for a FRED `.` row, `missing_gap` for an expected
period with no row), never zero.

## Fund look-through

Run `ofclient fund-lookthrough --input funds.json` or pass the same object
to `get_fund_lookthrough(inputs=...)` in Python, async or MCP.
`ofclient fund-sectors SPY` / `get_fund_sector_weights` returns one fund's
sector breakdown alone.

```json
{"funds": [{"symbol": "QQQ", "weight_pct": 60},
           {"symbol": "SPY", "weight_pct": 40}],
 "direct_holdings": [{"symbol": "AAPL", "weight_pct": 5,
                      "sector": "Technology"}],
 "as_of": "2027-01-02", "stale_after_days": 45}
```

Omit every `weight_pct` for equal fund weights. Provider constituents are
the largest positions only — Yahoo publishes the top 10 with no as-of
date, so `stale` is null and freshness unknown; FMP ETF holdings need a
paid plan. Caller `constituents` (with `constituents_as_of` and
`constituents_source`) replace the provider list wholesale and are marked
`origin: caller`; a list older than `stale_after_days` against `as_of` is
flagged stale.

Partial holdings are never renormalized to look complete. Each fund
reports `observed_weight_pct` and `residual_weight_pct`
(100 − observed) as unobserved. Pairwise `overlaps` give the min basis
(sum of `min(left, right)` over common symbols — a lower bound while
either fund is partial), the sum basis (sum of `left + right`), and a
figure explicitly labeled normalized to the observed weight.
`concentration` aggregates look-through issuer weights (caller `issuer`
when given, else symbol; share classes combine only under a shared
issuer) plus direct holdings, with top-1/5/10, an HHI that is a lower
bound while any fund is partial, and the unobserved and unallocated
weights. Sector weights prefer the fund-level provider or caller
breakdown, else derive from constituent sectors; unknown-sector and
unobserved weights stay explicit and labels merge only when identical
after lowercase-underscore normalization.

## Futures contract reference

Run `ofclient futures --input futures.json` or pass the same object to
`get_futures_reference(inputs=...)` in Python, async or MCP.

```json
{"contracts": [{"symbol": "ES=F", "spot_symbol": "^GSPC",
  "spec": {"multiplier": 50, "tick_size": 0.25, "settlement": "cash",
           "currency": "USD", "exchange": "CME"},
  "roll": {"switch_rule": "5d_before_expiry", "adjustment_method": "backward"}}],
 "series": [{"label": "vendor-a", "symbol": "ES=F",
             "switch_rule": "5d_before_expiry", "adjustment_method": "backward"},
            {"label": "vendor-b", "symbol": "ES=F"}]}
```

Provider facts come from the quote: price, timestamp, data delay, expiry
and the current underlying contract of a continuous `=F` series (for
example `ESH27.CME`), kept raw — around a roll the expiry and underlying
can disagree, and a conflict with a caller `last_trade_date` is flagged,
not resolved. Dated symbols such as `ESH27.CME` parse root, delivery
month and year from the month code. Contract specifications the provider
does not publish — multiplier, tick size, cash/physical settlement,
deliverable, adjustment factor — are caller-supplied under `spec` and
sourced as such; anything unsupplied stays null and is listed in
`unknown_fields`. No exchange specification is inferred. Tick value and
notional per contract are derived only when the caller supplied the
multiplier (and tick). Dated `adjusted_deliverables` (for example after
a split changes what one contract delivers) are kept on caller terms,
with the currently effective one marked.

A continuous series is identified by its roll logic: the front-month
`switch_rule` and the `adjustment_method` (`none`, `backward`, `forward`,
`ratio` or `unknown`). The provider does not publish either, so both are
`unknown` unless the caller states them. `compatibility` compares every
pair of `series` (defaulting to one per contract): different roots,
different switch rules, different adjustment methods, or an unknown on
either side make the pair incompatible with `splice_allowed` false —
such histories must not be spliced or compared as one series.

Settlement basis is futures minus `spot_multiplier` times spot (default
multiplier 1), computed only when both quote timestamps align within
`max_basis_skew_seconds` (default 900). Otherwise basis is null with the
reason, both timestamps, the skew and each side's data delay disclosed.

## Portfolio allocation scenarios

Run `ofclient allocation --input allocation.json` or pass the same object
to `get_portfolio_allocation(inputs=...)` in Python, async or MCP.

```json
{"currency": "USD", "start": "2024-01-02", "end": "2026-12-31",
 "risk_free_rate": 0.04,
 "holdings": [{"symbol": "SPY", "weight": 0.4, "max_weight": 0.6},
              {"symbol": "QQQ", "weight": 0.3},
              {"symbol": "TLT", "weight": 0.2},
              {"symbol": "GLD", "weight": 0.1}],
 "covariance": {"method": "shrinkage", "shrinkage": 0.1},
 "expected_returns": {"method": "historical"},
 "holdout_fraction": 0.25, "frontier_points": 9}
```

Current weights are compared with long-only minimum-variance, risk-parity
(equal risk contribution) and maximum-Sharpe allocations, all estimated
from the same adjusted daily return history under per-holding
`min_weight`/`max_weight` bounds; `cash_weight` is held fixed and earns
`risk_free_rate`. Covariance is the sample covariance or, with
`method: shrinkage`, shrunk toward its diagonal by the stated intensity.
Expected returns are historical means or caller annual figures for every
holding. Both inputs are in-sample estimates — historical means especially
are noisy — and the report states the method, the per-asset expected
returns and volatilities, and whether a ridge was needed for a singular
covariance.

`holdout_fraction` (default 0.25) reserves the latest returns: scenarios
are estimated on the earlier part, and each scenario's realized holdout
return, volatility and Sharpe (fixed weights, daily rebalanced) are
reported separately from its in-sample estimated return, volatility and
Sharpe, so the two are never conflated. Each scenario also shows weight
changes and risk contributions per holding and one-way turnover versus
current (half the sum of absolute changes; costs and taxes excluded).
`frontier_points` sweeps risk aversion for efficient-frontier points with
their weights. Bounds that cannot hold — floors above or caps below the
amount to allocate, a floor above its cap, or an unpriced holding —
return `feasible: false` with the conflicting totals and no scenarios,
never a silently relaxed solution; current weights outside their bounds
are listed as violations. The scenarios are arithmetic comparisons under
the stated assumptions, not a recommendation.

## Portfolio performance

Run `ofclient portfolio --input portfolio.json` or pass the same object to
`get_portfolio_performance(inputs=...)` in Python, async or MCP.

```json
{
  "currency": "USD", "start": "2026-06-30", "end": "2026-12-30",
  "benchmark": "SPY", "rebalance": "quarterly",
  "cash_weight": 0.1, "annual_cash_rate": 0.04,
  "holdings": [
    {"symbol": "NVDA", "weight": 0.4, "group": "Technology"},
    {"symbol": "MSFT", "weight": 0.2, "group": "Technology"},
    {"symbol": "JPM", "weight": 0.3, "group": "Financials"}
  ],
  "initial_value": 100000,
  "flows": [{"date": "2026-09-15", "amount": 20000}],
  "benchmark_groups": [
    {"group": "Technology", "symbol": "XLK", "weight": 0.7},
    {"group": "Financials", "symbol": "XLF", "weight": 0.3}
  ]
}
```

- Weights are fractions of the portfolio at the `start` close. They must equal
  1 with `cash_weight`. Negative weights are short positions or borrowed cash.
  `start` and `end` must be completed NYSE sessions, 20–1260 returns apart.
  Supply up to 50 holdings and 20 benchmark groups.
- `rebalance` is required. `none` lets weights drift. `monthly` and
  `quarterly` restore the supplied weights at the last close of each calendar
  period. `rebalance_traded_pct` adds the buys and sells of holdings at these
  closes, as a percent of the portfolio on each date.
- `performance.total_return_pct` is the time-weighted return. Its level starts
  at 1. The other fields have the same rules as `ofclient performance`, with
  95% loss confidence. Cash earns `annual_cash_rate` (default 0), which is also
  the risk-free rate.
- `money_weighted` needs `initial_value`. Positive flows are deposits. Each flow
  follows the close of a session strictly inside the window and trades every
  holding and cash at current weights. `period_return_pct` is the internal rate
  of return over the window. The annualized value uses 365 days. Both are null
  when the cash flows have no single solution.
- `holdings[].contribution_pp` and `cash_contribution_pp` add up to the
  time-weighted return. `drift_pp` is the end weight less the supplied weight.
- `attribution` needs `benchmark_groups` and a `group` on each holding. Group
  effects add up to `excess_return_pp` against the weighted group benchmark, not
  against `benchmark`. Selection includes interaction. Effects are linked across
  rebalance periods with Carino factors. Cash is its own `cash` group.
- `variance_share_pct` is each holding's share of portfolio variance and adds up
  to 100. A hedge can be negative. `effective_holdings` is the inverse
  Herfindahl index of absolute weights. `effective_risk_holdings` uses variance
  shares and is null when a share is negative.
- A holding without a complete Yahoo USD history is in `excluded` with its
  reasons. Returns, drift, contributions and attribution are then null. `risk`
  covers only the priced holdings at supplied weights, without rescaling. Check
  `uncovered_weight_pct`.

No currency is converted, so listings outside USD are excluded. Trading costs,
taxes, borrow fees and margin interest are not included. Risk applies fixed
weights to past returns and is not a forecast.

## Portfolio stress

Run `ofclient risk --input risk.json` or pass the same object to
`get_risk_scenarios(inputs=...)` in Python, async or MCP. This read-only
calculation uses supplied position sensitivities in a single currency.

```json
{
  "currency": "USD",
  "positions": [
    {"id": "stock", "sensitivities": {"equity_pct": 100, "rates_bp": 0, "volatility_pp": 0}},
    {"id": "hedge", "sensitivities": {"equity_pct": -20, "rates_bp": -4, "volatility_pp": 30}}
  ],
  "shocks": [
    {"name": "selloff", "changes": {"equity_pct": -10, "rates_bp": 25, "volatility_pp": 5}},
    {"name": "currency", "changes": {"fx_pct": 2}}
  ]
}
```

Each sensitivity is the signed change in the whole position's value for
a +1 unit factor move. Enter equity and FX returns in percent, rate
changes in basis points and absolute volatility changes in percentage
points. Choose a consistent FX quote direction across positions.
The example selloff contributes −1,000 and +250 USD, for a total of −750.
There is no FX estimate. Set an exposure to zero only when it is known
to be zero. For a nonzero shock, missing or null sensitivities leave
`pnl` null. Inspect `known_pnl`, `contributions[].missing` and `by_factor`.

Supply up to 500 unique positions and 50 named shocks. Each scenario is
independent. The linear model excludes convexity, interactions and
execution costs. It does not estimate sensitivities from holdings.

### Trade plan scenarios

Use `ofclient risk --input trade.json` with a USD trade on its own or
alongside the portfolio. Example prices and thresholds are illustrative.

```json
{
  "currency": "USD",
  "trade": {
    "symbol": "AAPL", "side": "long", "as_of": "2026-08-31", "through": "2026-12-30",
    "capital": 10000, "risk_budget": 500,
    "entries": [{"price": 317, "fraction": 0.4}, {"price": 310, "fraction": 0.3}],
    "partial_shares": [8, 3], "stop": 300, "gap_price": 290, "slippage_bps": 15,
    "targets": [{"price": 330, "rationale": "Scenario level", "horizon_sessions": 20}]
  }
}
```

- Use `long` or `short`. Each entry buys or sells whole shares rounded
  down from its fraction of total capital. Fractions may sum to less
  than one. `trade.fills` compares no fill, each successive entry in input
  order, full execution and optional `partial_shares` by entry. Short
  positions consume gross allocation without adding short-sale proceeds.
- Each nonempty fill gives weighted cost, unused capital, stop loss,
  budget breach and reward per unit of loss at each alternative full exit.
  Slippage applies adversely on both legs with fixed shares. Check
  `cash_shortfall` for excess cost. The separate gap case exits at
  `gap_price` after a planned entry. Fees, margin and borrow are excluded.
  The example fills 21 shares for $6,594, with $294 loss at the stop
  and $504 at the gap price. Only the latter exceeds the $500 budget.
- `trade.market` uses split-adjusted US equity prices from Yahoo. Use
  the same share basis for levels. Wilder ATR(14) uses up to 400 calendar
  days through the completed `as_of` session. Optional `through` can extend
  the daily bar review by up to 366 calendar days. Flags mark gaps through
  the stop and ambiguous same-bar entry and exit or stop and target touches.
  Indexes start at zero. Horizons record the caller's intent. Daily bars
  cannot establish actual fills. A price error leaves ATR distances null
  and keeps the caller's arithmetic available.
- With shocks, `impact` combines each planned fill's signed equity move
  and the existing portfolio's P&L. The new position tracks the equity
  shock directly. Only existing sensitivities apply to rates, FX and
  volatility. These are separate from the stop and target scenarios.
  No orders are placed.

## Morning brief

```bash
ofclient brief AAPL MSFT --sector XLK
ofclient brief --views indices,rates,credit
ofclient brief --watchlist growth --views quotes,news,filings
```

Python, async and both MCP profiles expose
`get_morning_brief(["AAPL", "MSFT"], sector="XLK")`. Use a comma-separated
`views` string to request only selected sections. Inspect `coverage` for each
view's status, sources and oldest fetch. Empty calendars do not prove there
are no events. Failed sources and unavailable views leave other views usable.

- Defaults are `indices`, `sectors` (11 US ETFs), `volatility` (VIX and VIX3M),
  `rates` and today's US `macro` calendar. Optional `credit` shows HYG and LQD
  prices as proxies. FX (`fx`), continuous futures (`commodities`) and USD
  crypto pairs (`crypto`) use provider day changes. `macro_series` shows
  the latest headline FRED observations (CPI/core PCE year over year,
  payroll change, unemployment, fed funds, real GDP growth), periods
  dated, current vintage.
- Up to 25 tickers add `quotes`, `breadth`, `gainers`, `losers` and
  `most_active`. Rankings use only eligible watchlist regular-session
  changes or volume. Quotes use Yahoo timestamps. `since_close_pct` compares
  the regular print or a separately timed extended print to the latest
  completed 16:00 Eastern close. Inspect the print time and session. A
  prior post-market print can be the latest available before the open.
- Tickers also add `earnings` today, `filings`, `ratings` and `news`.
  Date-only records stay separate from filings accepted since the close.
  Overnight headlines run from just after the close through the earlier of
  now and the next regular open. Matching article IDs or matching normalized
  titles within 24 hours share a row. Each publication retains its link,
  article ID and revision for lookup with `news --article-id`. The headline
  limit defaults to 10 and applies only to overnight rows. Two seven-day
  windows ending at the close compare all observed stories per issuer.
  Inspect `views.news.by_symbol.SYMBOL.history.archive` for gaps and caps.
  Verified counts and the verified change stay null even for an observed zero.
- With tickers, `performance` compares split-adjusted close returns against
  `--benchmark` (SPY) and one optional `--sector` ETF for the whole list.
  Excess returns are percentage points. Weekly endpoints roll back to US
  sessions and include VIX history. `rates` uses the same dates for curve
  slope changes in basis points and shows nominal and real yields. Missing
  endpoint pairs leave changes null. Co-movement alone cannot establish cause.

## Treasury curve summary

```bash
ofclient treasury --curve
ofclient treasury --curve --start 2026-11-15 --end 2026-12-31
ofclient treasury --curve --fields as_of,spreads_bp,changes.7d
```

Python, Async and MCP expose `get_treasury_curve(start, end)`. Both dates
are optional. The default range starts 45 calendar days before the end date,
which defaults to today in New York. Use dates up to 366 days apart.
Plain `treasury` still returns the series. The Treasury CSV now includes
`month_1_5` and `month_4` when reported.

Check `as_of` and `lag_days` against the requested end. The latest row gives
`yields_pct` in percent and `spreads_bp` in basis points. Both spreads
subtract a shorter yield (2Y or 3M) from 10Y. The two spreads define
`shape`. Both positive gives `upward`, both negative gives `inverted`,
both zero gives `flat`, and other pairs give `mixed`. A missing spread
gives `unknown`. This label describes only these two slopes.

`changes` gives yield and spread changes in basis points since the prior
observation, 7 or 30 calendar days before `as_of`, and the first observation
in the range. Lookbacks use the last row on or before the target date within
the request. Each available window reports its target, actual baseline and
elapsed days. Missing windows and unmatched maturities stay null. Inspect
`missing_maturities` and `metadata.partial`. Use `--no-cache` to check
for a new publication within the day.

Add `--real` to `treasury --curve` or set `get_treasury_curve(real=True)`
to include `inflation.rows`, newest first. Use
`ofclient treasury --curve --real --fields inflation.rows.0` for the latest
date present in either series. Each row compares 5, 7, 10, 20 and 30 years.
`breakeven_pct` is the nominal yield minus the real yield in percentage points
on the same date and maturity. Treat the spread as a market measure of inflation
compensation. The [Treasury real par curve](https://home.treasury.gov/resource-center/data-chart-center/interest-rates/TextView?type=daily_treasury_real_yield_curve)
uses interpolated constant maturities. The client does no local interpolation.
Check `missing_nominal` and `missing_real` for absent inputs. If the real
feed fails, `inflation.error` gives the cause and nominal results remain
available. The two feeds have independent caches. Omit `--provider` or
choose `treasury` for this mode.

## Macro surprises

```bash
ofclient macro --country US
ofclient macro --start 2026-12-01 --end 2026-12-31 --country US
```

Python, Async and MCP return the same fields through
`get_economic_calendar(start, end, country=...)`. Calendar queries reuse
a cached range only when it covers every requested date. Releases can
occur on weekends and US market holidays.

- `actual_minus_estimate` and `actual_minus_prior` are signed differences
  in the release's reported unit. A positive value means the release was
  higher. The market impact depends on the indicator. Missing inputs give
  `null`. A difference of zero means the values matched.
- `previous` is the prior used in the comparison. Check `prior_basis` for
  `revised`, `original`, `provider_unspecified` or `missing`. Yahoo's
  `Last` gives the current prior. Its `Revised` column gives the original
  value. An original alone cannot establish the current prior.
- `prior_revision` is `previous_revised - previous_original`. An equal
  pair gives zero and `previous_is_revised=false`. Without evidence of a
  revision the flag is null. `prior_revision_status` distinguishes
  `revised`, `unchanged`, `unreported` and `unknown`.
- Check `country`, `unit` and `unit_basis` before comparing releases.
  Yahoo omits units and yfinance can replace reported zeros with missing
  values. FMP and Finnhub supply a single prior without revision history.
- `scheduled_at` requires a verified timezone. Yahoo event dates and times
  use UTC. FMP and Finnhub retain the reported clock time with an unknown
  timezone. Date-only releases have `timezone_basis="date_only"`.

## Watchlist catalyst calendar

```bash
ofclient calendar --catalysts JPM AAPL --country US
ofclient calendar --catalysts --watchlist growth --fields today,upcoming,coverage
ofclient calendar --catalysts JPM AAPL --country US --previous earlier.json
```

Use `get_catalyst_calendar(["JPM", "AAPL"], country="US")` from Python,
Async or MCP. Pass 1–25 tickers and up to 31 inclusive days. The default
window runs from today in New York through seven days later. Earnings,
splits and dividend ex-dates cover the watchlist. IPOs and macro releases
provide market context. `--country` filters macro releases only.
The combined view selects several feeds. Omit `--provider` and `--dry-run`.
Plain `calendar` still returns the earnings list.

- Read `past`, `today`, `upcoming` and `withdrawn` separately. These are date
  groups. A past scheduled date alone does not prove an event occurred.
  Corporate actions supply history. Yahoo quotes can supply one reported
  `ex_dividend_date` per ticker, which can be in the past. No future payout
  amount or recurrence is inferred.
- For Yahoo macro rows, `event_date` and `event_time` use New York time.
  `details` retains the UTC inputs. Other feeds can have an unknown
  `timezone`. Earnings `timing` can be `bmo`, `amc` or `dmh` without an exact
  clock time. The next-report feed can confirm a matching date. A unique
  same-day Yahoo row can supply missing timing. Inspect `details.next_earnings`
  and `details.timing_evidence` for independent estimates and timestamps.
- Yahoo macro rows retain `previous_original`, `previous_revised` and
  `reference_period` when available. Each event lists provider revisions
  and any changes observed against an earlier snapshot. Save the full JSON
  and use `--previous FILE`
  or pass its `data` object as `previous` with the same tickers and country.
  Comparison requires unique matches and a newer observation from the same
  source. Only earnings with a fiscal year and quarter can match across
  dates. Missing events do not imply cancellation. The tool does not
  reconstruct what was known on past dates.
- Inspect `coverage` for counts, sources, timestamps and errors.
  `metadata.partial` flags empty, unavailable or conflicting feeds. A
  successful feed can still omit events. Check `matched` before concluding
  that a ticker has a scheduled event.

## Earnings reaction context

```bash
ofclient patterns AAPL --include earnings-gap --earnings-session 2026-11-02 --as-of 2026-11-10
```

Supply the first trading session reacting to a report. The date here
illustrates the input format. This price-only scan does not verify a report.
earnings-gap.context compares the preceding session, reaction and latest
observed close. Each snapshot uses its own trailing 400 calendar days and
the configured VCP parameters, with insufficient_data for short histories.
gap_filled_on is the first touch of the prior close, including the opening
session. Flat or unfilled gaps give null. anchored_vwap uses daily typical
price weighted by volume starting on the reaction session.

## Discover patterns offline

```bash
ofclient patterns list --format table
ofclient patterns list --category base --timeframe weekly
ofclient patterns describe vcp
```

Use lowercase `list` and `describe` for local discovery. Uppercase `LIST` and
`DESCRIBE` remain tickers. No provider or API key is needed. The list returns
`data.count` and `data.patterns` with names, categories, supported timeframes,
required flags and `scan_supported`. Use `--timeframe both` for confluence.
Describe adds a rule overview, example and JSON result path. VCP also shows
the default thresholds and interpretation of each state.

## Choosing a command

| Goal | Example | Where to look in JSON |
|---|---|---|
| Discover tickers with an FMP query | `ofclient screen "marketCapMoreThan=1000000000"` | `data` |
| Filter a known list | `ofclient scan NVDA AMD --patterns vcp --matched-only` | `data.results` |
| Inspect the evidence for a setup | `ofclient patterns NVDA --include vcp` | `data.patterns.vcp` |
| Trace weekly stage changes | `ofclient stage NVDA --history` | `data.history` |
| Compare a pair of tickers | `ofclient matrix QQQ --benchmark SPY` | `data.pairs.QQQ.SPY` |
| Check participation across sectors | `ofclient regime` | `data.breadth` |

Use `--format json` to override `OFCLIENT_OUTPUT` in scripts. Commands with
`--format` accept `json`, `table` or `csv`. Invalid formats and CLI syntax
errors return a JSON error with `INVALID_ARGUMENT` and exit code 1 before
the command runs. Commands offering `--no-cache` also accept `OFCLIENT_NO_CACHE=1`.
Use `ofclient capabilities` for option names, defaults and constraints.

## Python, async and MCP technical queries

Use the same method name on `OneFinanceClient`, `AsyncOneFinanceClient` (with
`await`) and the read-only MCP server. Python returns `data` and `metadata`.
CLI and MCP wrap those in a JSON envelope. Pass `as_of` as YYYY-MM-DD.

| Methods | Input |
|---|---|
| `get_regime`, `get_rotation` | Omit `symbols` for 11 sector ETFs or supply a nonempty list |
| `get_rank`, `get_matrix`, `get_breadth`, `get_scan` | Nonempty `symbols` list |
| `get_profile`, `get_frames`, `get_stage`, `get_patterns`, `get_structure`, `get_vcp` | One `symbol` |
| `get_ftd` | One `symbol`, default `^GSPC` |

```python
from onefinance import OneFinanceClient

with OneFinanceClient() as client:
    market = client.get_regime(["XLK", "XLF"], benchmark="SPY")
    print(market["data"]["ftd"]["state"])
    print(client.get_matrix(["QQQ"])["data"]["pairs"]["QQQ"]["SPY"])
    print(client.get_profile("NVDA", window=60, bins=24, value_area=70)["data"]["poc"])
    print(client.get_frames("NVDA")["data"]["trend_alignment"])
```

`get_profile` estimates volume by price. Use Python `get_info` or MCP `get_company_info` for a company
profile. Watchlist files, offline catalog commands, `--summary`, `--fields`
and `--batch` are CLI conveniences. API clients receive full results.

## Stable batch output

```bash
ofclient patterns NVDA --batch --include vcp --summary
ofclient stage NVDA --batch
```

Use `--batch` with `patterns` and `stage` for the same `data.results[SYMBOL]`
and `data.errors[SYMBOL]` paths for one or many tickers. A filtered ticker
can be absent from results but still counted in `metadata.covered` and
present in `metadata.by_symbol`. All requests failing still returns an error.
Without this flag, the existing single-ticker output is unchanged. No other
multi-ticker command changes shape with the ticker count: `scan`, `rank` and
`rotation` always return `data.results`, `matrix` always returns `data.pairs`,
`breadth` and `regime` always return their single composite object, and
`quotes` and `infos` always return a list.

## Compact results

```bash
ofclient patterns NVDA --include vcp,breakout --within 20 --summary
ofclient scan NVDA AMD --stage 2 --summary
ofclient regime --summary
```

`--explain` on `patterns` adds `explanation` to each pattern: the state, a
`matched` flag, the rule text, `checks` (each with `passed` true/false/null,
`actual` and `threshold`), `failed` and `unknown` check names,
`supporting_checks` (the trend template, which does not decide the state) and
`evidence`. The explanation uses the same snapshot as `state` and evidence.
With `--within` greater than 1, that snapshot is the latest match. When the
match has ended, `explanation.current` holds the cutoff checks. All 91
built-in patterns report rule checks (`coverage: rules`);
`--format table` prints a checklist:

```bash
ofclient patterns NVDA --include vcp --explain --format table
ofclient patterns NVDA AMD --include vcp --explain --fields 'results.*.patterns.vcp.explanation.failed'
```

`--explain` also works on `scan` and `stage`. On `scan`, each ticker gets
`explanation.checks` with one entry per active filter (`passed`, `actual`,
`threshold`) and `failed` / `unknown` lists; omit `--matched-only` to see why a
ticker was filtered out. With `--diff` it also attaches `before.explanation` and
`after.explanation` under `diff.changed[SYMBOL]`, and with `--replay` it
attaches `explanations[SYMBOL]` to each cohort under `replay.cohorts[]`. On `stage`, `explanation.checks` evaluates the stage 2,
stage 4 and stage 1/3 candidate rules for the latest week and whether the
candidate has held for the confirmation weeks, so a pending change is visible.

`--explain` also works on `vcp`, `rank`, `breadth`, `rotation`, `regime`, `frames`, `ftd`
and `structure`, adding an `explanation` with a `summary`, per-rule `checks`
(`passed`, `actual`, `threshold`), `failed`/`unknown` lists and `evidence` —
per symbol on `rank` and `rotation`, once per view on the others. On `vcp` it
returns the same rule checklist as `patterns --include vcp --explain`; on `rotation`
the checks are the phase rules (63-session excess return positive, and improving
versus 21 sessions ago); on `regime` they combine the FTD, distribution-day,
breadth-majority and leading-sector checks; on `structure` they are the six trend
template checks plus pocket-pivot volume and the 252-session RS high. The matching
Python, Async and MCP methods accept `explain=True` (MCP: `explain=true`) and
return the same `explanation` in `data`.

```bash
ofclient scan NVDA AMD --stage 2 --rs-min 80 --explain --format table
ofclient stage NVDA --explain --format table
ofclient regime --explain --format table
ofclient rank NVDA AMD MU --explain --fields 'results.*.explanation.summary'
```

`--summary` reduces output after analysis. It preserves errors, warnings and
quality metadata and adds `metadata.summary=true`. It works on patterns, stage,
scan, structure, ftd, vcp, rank, rotation, breadth, regime, matrix, frames and
profile. Pattern rows retain state, pivot when available and, on historical
windows, `matched_on` and `current_state`. VCP shows `contraction_count`.
Stage and FTD retain only the latest matching transition or event. Replay
omits cohorts, matrix omits ROC series and profile omits price bins.
Omit the flag for full evidence and history. Use `--matched-only` separately
to filter results.

## Select output fields

```bash
ofclient patterns NVDA --include vcp --fields symbol,patterns.vcp.state
ofclient stage NVDA AMD --fields 'results.*.stage,results.*.phase'
ofclient scan NVDA AMD --fields 'as_of,results.*.rs_percentile'
ofclient vcp NVDA --fields state,contractions.depth_pct
```

The same 13 technical commands accept `--fields`. Specify paths relative to
`data` after any `--summary` projection. Quote `*` to select every key at one
level, including symbols containing dots. Array paths apply to each item in
order, unless a segment is a number: `events.0.date` picks the first item and
`events.-1.date` the last, and the result stays a list of the picked items.
An out-of-range index is an invalid path. Metadata and top-level errors remain
available. A path absent from every nonempty row returns `INVALID_ARGUMENT`.
Empty collections stay empty.
Selection reduces output size and does not reduce provider requests.

## Technical screening

Both `scan` and `patterns` accept `--include` and `--patterns` as aliases.
Use one comma-separated list, e.g. `ofclient scan NVDA AMD --include vcp,flat-base`.
If repeated, the last value wins. The available detectors still depend on the command.
Python and MCP keep `get_scan(patterns=...)` and `get_patterns(include=...)`.

```bash
ofclient scan NVDA AMD MU --stage 2 --rs-min 70 --trend-template --patterns vcp,flat-base --max-pivot-distance 5 --matched-only
ofclient scan --symbols-file watchlist.txt --min-rvol 1.5 --sort rvol --as-of 2026-12-29
```

scan ranks all eligible daily histories before filtering. The default benchmark
is SPY. Sort by rs-percentile, rvol or symbol. Checks combine with AND.
A false check fails the row. Otherwise a missing input gives null and
--matched-only keeps only true rows. Stage 0 means transitional. Trend
template uses the six stage price checks. RVOL compares with the preceding
20 sessions. Any selected daily pattern can qualify. Distance is signed
percent from the nearest matched pivot, filtered by absolute magnitude.
--exclude-earnings-days N excludes scheduled or estimated reports through N
calendar days after the cutoff, including the cutoff day. With no
`--earnings-versions` archive, a live scan uses
the next announced date. --as-of, --diff and --replay use the earliest
recorded report date on or after each cutoff. Those recorded dates can
include later revisions and estimates. Unknown dates stay null. A provider
that publishes only fiscal period ends leaves the check null. Inspect
results, checks, evidence, errors and metadata.by_symbol.
Sync, async and MCP get_scan accept a list of symbols and snake_case options.

## Local ticker groups

```bash
ofclient watchlist create chips NVDA AMD
ofclient watchlist add chips MU
ofclient watchlist import chips --etf SOXX
ofclient watchlist show chips
ofclient watchlist remove chips MU
ofclient watchlist list
ofclient scan --watchlist chips --patterns vcp
```

Named lists can represent sectors or custom universes. Stored in
~/.onefinance/watchlists.sqlite3 (override with OFCLIENT_WATCHLIST_DIR).
Import merges available ETF holdings and skips unsupported symbols.
Sources can report only top positions. Historical scans use today's saved
members, which can bias comparisons. Pass --watchlist to rank, breadth,
rotation, regime, matrix, stage, patterns or scan to include the saved tickers.

## Compare two screening dates

```bash
ofclient scan NVDA AMD --stage 2 --patterns vcp --diff 5 --matched-only --as-of 2026-12-29
```

--diff 1–252 reruns the same filters and ranks that many completed sessions
earlier. Both snapshots use the supplied universe. The comparison reports
entered, exited and changed (before/after checks, stage, percentile and
pattern states). Missing histories and indeterminate matches are unavailable.
--matched-only limits today's results while preserving exits. Current earnings
exclusions cannot be replayed. Python, async and MCP use diff.

## Watchlist request limits

```bash
ofclient scan NVDA AMD MU --max-workers 2 --min-interval-ms 250 --diff 5
```

`scan`, `rank`, `breadth`, `rotation`, `regime` and `matrix` share one history
per distinct ticker. In `metadata`, `requested` lists the input tickers and
`covered` counts successful histories before filtering. An extra benchmark
appears in `by_symbol` with its own `fetched_at` but does not increase `covered`.
Check `partial` and `data.errors` before interpreting an empty result.

Use 1–8 workers (default 2) and 0–60000 milliseconds
between history starts (default 0). Use one worker for serial requests.
These limits apply per invocation to history jobs. Provider fallback, retries
and earnings requests are separate. Scan API arguments are max_workers and
min_interval_ms. Failed tickers stay under errors. Missing required benchmark
data fails the comparison.

## Market regime evidence

```bash
ofclient regime XLK XLF XLE --benchmark SPY
```

regime defaults to SPY and the 11 rotation ETFs. Tickers, --watchlist or
--symbols-file replace the ETF pool. universe lists the successful members.
ftd applies the standard 1.25% gain and rally days 4–10 to the benchmark,
including distribution_pressure. breadth and rotation use the same cutoff
and member pool. Check errors and metadata.partial before comparing dates.
No combined trading score is assigned.

## Market-top evidence

```bash
ofclient market-top --benchmark SPY
ofclient market-top XLK XLF XLE --benchmark QQQ --as-of 2026-12-29
```

`get_market_top` compares benchmark highs with five components, shown
before any composite: benchmark distance from its 252-session high and
new-high confirmation, breadth (% above MA50/MA200, advances/declines,
252-session new highs/lows), leadership (63-session excess returns and
rotation phases), failed 20-session breakouts in the last 21 sessions,
and distribution-day counts in the ftd/regime definition (close down at
least 0.2% on higher volume, active until a 5% recovery). Omit tickers
for the versioned 11 sector-ETF cohort (`sector-etfs-v1`); a supplied
list is labeled `caller-supplied` unless `--cohort-label` names it.
Thresholds default to `market-top-thresholds-v1`;
`--thresholds '{"near_high_pct": 3}'` overrides individual values
and is labeled `caller_override`. Each component lists its checks with
actual values and thresholds. The composite is an equal-weighted mean
of the component flag rates (weights disclosed), reported only when
every component is evaluable and the cohort fetched completely;
otherwise it is null with a reason and the status is `partial`. It
counts deterioration evidence near benchmark highs and never asserts
a top; the conclusion stays with the caller. `--history-lags 21,63`
(default) replays point-in-time snapshots by truncating every history,
so no later bar enters a snapshot.

**Volatility surface.** `ofclient vol-surface SPY` or
`get_volatility_surface(symbol, max_expirations=8)` reports, per expiry,
the ATM IV term structure plus 25-delta risk reversal and butterfly.
ATM IV is the quoted ATM pair mean (nearest standard strike to spot
within 2%, both legs two-sided, spread at most 20%). Wings interpolate
IV linearly in absolute delta between the two bracketing valid quotes
(bid>0, ask>=bid, spread at most `--max-spread-pct` of mid, default
50%, IV in (0, 500%], standard multiplier, `quote_time` not stale when
known; unknown quote times are kept and flagged) and never
extrapolate — an unavailable wing is null with a reason and the
observed delta range. Provider delta wins; otherwise delta is
European Black-Scholes from contract IV with `--risk-free-rate`
(default 0.04) and `--dividend-yield` (default 0) as stated continuous
assumptions, not sourced values. Risk reversal is
IV(25-delta call) − IV(25-delta put) and butterfly is their mean minus
ATM, in volatility points. Default expiry selection takes the first expiry on/after each tenor
rung (0/7/14/30/60/90/180/365 days for eight slots) so daily
expiries cannot crowd out the long end. Constant-maturity
30/60/90-day ATM IV uses linear total variance between bracketing
expiries, with no extrapolation. Bracket contracts, exclusion counts, delta sources,
quote timestamps and spot age are disclosed per expiry.

## Pairwise strength matrix

```bash
ofclient matrix QQQ SMH XLF --benchmark SPY
```

matrix adds --benchmark (default SPY) once to the supplied symbols.
pairs[ROW][COLUMN] divides the row close by the column close. roc_pct
reports percentage changes in this ratio across 1/5/20/60/126/252 sessions.
z20 standardizes the latest 20-session change against the preceding 252
changes using population deviation. Short history or zero deviation gives
null. Nonmatching dates return unaligned. Output grows quadratically.

Use `ofclient matrix AAPL MSFT --strict` or
`get_matrix(["AAPL", "MSFT"], strict=True)` to require one provider,
verified USD listings, split-adjusted closes and identical completed NYSE
sessions across every leg, including the benchmark. The check covers the
full 460-calendar-day input window. A new listing can have enough history
for a short ROC while failing the full-window check. Inspect ordinary
`matrix` output for shorter comparisons. Known listing, quotation or split
conflicts suppress the affected pair. Check `data.sources`, `price_basis`
and `metadata.by_symbol[SYMBOL].comparison_issues` for unverified inputs.
The check uses chart metadata and the US session convention. It cannot
prove historical ticker ownership or guarantee exchange settlement.

## Estimated volume profile

```bash
ofclient profile AAPL --window 60 --bins 24 --value-area 70
```

profile spreads each completed daily bar's volume uniformly across its
low–high range. This approximates volume by price without tick data.
Flat bars use one bin. Missing volume or a short window prevents calculation.
POC is the busiest bin midpoint. Expand to the higher-volume neighbor
until the target percentage is covered, preferring lower prices on ties.
VAL and VAH are the outside edges. covered_pct reports actual coverage.

## Completed timeframes

```bash
ofclient frames AAPL --as-of 2026-06-30
```

frames compares settled daily bars with complete NYSE weeks and months.
Each frame has its own as_of. Up means close > MA20 > MA20 five bars
earlier, down reverses both inequalities, otherwise mixed. Under 25 bars
gives unknown. trend_alignment requires agreement. Each frame runs the
20-bar breakout and VCP (width 3, two contractions, 10% final depth).
aligned_patterns lists detectors active on all three frames, counting
broken_out, retested or contracting. Inspect individual states for details.

## Earnings schedules known at the cutoff

```bash
ofclient calendar --catalysts AAPL MSFT > first.json
ofclient calendar --catalysts AAPL MSFT --previous first.json > later.json
ofclient scan AAPL MSFT --earnings-versions later.json --exclude-earnings-days 5 --replay 20
```

Save each calendar when observed and pass it to the next capture with
`--previous`. The caller retains the archive. `data.earnings_versions`
records the first observed next date per ticker and changes in date,
confirmation or source, including conflicting or unavailable observations.
It can include a next date beyond the display window. A past-only calendar
cannot reconstruct prior schedules. `known_at` is when this archive
observed a version. The issuer may have announced it earlier. A change in
the next report date can also reflect a new quarter.

With `--earnings-versions`, the scan reads the last version observed by
16:00 New York time on **each** completed session. It never substitutes
later report dates. The CLI accepts a saved calendar, its data object or
the version array. Pass the array as `earnings_versions` to sync, async
or MCP `get_scan`. An external archive can supply rows like this one.

```json
[{"symbol":"ABC","known_at":"2026-12-30T15:00:00-05:00","report_date":"2027-01-04","confirmation":"estimated","source":"example"}]
```

Scheduled dates use `estimated`, `confirmed` or `unknown` confirmation.
Use a null date for `conflict` or `unavailable`. An expired, conflicting
or missing schedule leaves the check null. If eligibility is unknown,
the affected replay return and compounded return stay null. Inspect
`metadata.unknown_earnings`, `diff.previous_earnings` and
`replay.cohorts[].earnings`. Without the archive, historical screening
retains its retrospective report-date behavior.

## Historical screen replay

```bash
ofclient scan NVDA AMD MU --rs-min 60 --replay 60 --holding-days 10
```

scan --replay N starts at the oldest of N completed sessions (2–252).
Every --holding-days sessions (default 5), re-evaluate ranks and filters
using only bars through that close. Enter the selected names at the next
session close and exit --holding-days sessions later. Equal-weight the
names that have both closes. Empty selections hold cash at zero return.
A cash dividend counts when its ex-date is after entry and on or before
exit. Compound complete intervals only. An unfinished interval has null
returns. Pass `--cost-bps N` (0-1000, default 0) to charge N basis points
per side on traded weight: buys, sells, drift back to equal weight, and
the final liquidation. Each cohort reports `entry`, `traded_pct`,
`cost_pct` and `net_return_pct`. Missing dividend history leaves that
name on price return and lists the failure in `replay.dividend_errors`.
Today's fixed universe and missing histories can bias results. Inspect
errors and cohort unavailable lists. --diff cannot be combined with replay.
Earnings exclusion uses recorded report dates on each replay cutoff.
get_scan uses replay, holding_days and cost_bps.

**Replay diagnostics.** Read `replay.diagnostics` before you trust a result.

```bash
ofclient scan NVDA AMD MU --rs-min 60 --replay 120 --cost-bps 10 --oos-start 2026-10-01 --summary
```

`full` reports gross, net and benchmark returns, `net_excess_pp`, cost drag,
cohort counts and holdings per cohort. `exposure_pct` is the share of finished
intervals that held stock. `traded_pct` adds buys and sells, so a full switch
counts as 200. Drawdowns use daily closes. Each interval's cost is charged at
its entry. A portfolio drawdown is null when a return is unknown or a holding
changed its listing.

`--oos-start` (`oos_start` in Python and MCP) adds `in_sample` and
`out_of_sample`. An interval belongs to the first when it ends before the date,
and to the second when its signal is on or after the date. Other intervals are
in `excluded_from_split`. Choose filters on the first sample only. Repeated
checks of the second sample make it in-sample too.

| Flag | Meaning |
|---|---|
| `fixed_universe_selection_bias` | The list was chosen with today's knowledge |
| `unverified_membership` | The caller supplied the roster and its coverage |
| `unavailable_returns` | A selected name had no entry, exit or settlement value |
| `excluded_histories` | Incomplete price history removed these names from every cohort |
| `unknown_signals` | The filters could not be evaluated for these names |
| `missing_dividends` | These names use price return only |
| `retrospective_earnings_dates` | Recorded dates may not have been known then |
| `zero_trading_cost` | Net returns equal gross returns |
| `unfinished_intervals` | These signals have no exit yet |

An excluded name can be a delisted loser, so its absence can overstate the
result. Use a dated roster to keep former listings in the replay.

**Historical membership.** Pass a dated roster as the only ticker input.
For example, save this synthetic roster as `history.json` and run
`ofclient scan --membership history.json --as-of 2024-01-05 --replay 12`.
Python, Async and MCP accept the same object in `get_scan(membership=..., replay=12,
as_of="2024-01-05")`.

```json
{
  "source": "Example index",
  "coverage_start": "2023-12-01",
  "coverage_end": "2024-01-05",
  "coverage": "partial",
  "intervals": [
    {"issuer_id":"1", "symbol":"AAPL", "effective_from":"2023-12-01", "known_from":"2023-12-01"},
    {"issuer_id":"2", "symbol":"MSFT", "effective_from":"2023-12-01", "known_from":"2023-12-01",
     "effective_to":"2023-12-22", "known_to":"2023-12-28", "exit_reason":"removed"}
  ]
}
```

Coverage must include every signal and the final date, inclusive. The caller
declares `complete` or `partial` (default). The tool cannot verify completeness.
Use the first date a change was public by the US close for `known_from` or
`known_to`. Membership starts on `effective_from` and ends before `effective_to`.
Apply a change only after both dates have arrived. Here MSFT stays in the
December 27 ranking. Supply all three exit fields together. Use `removed`,
`ticker_change`, `exchange_change` or `delisted`. For a rename, start a new
interval with the same stable issuer ID. An exchange change requires the
same ticker and issuer in consecutive intervals with distinct `exchange`
codes. Use one ticker per issuer at a time. Do not reuse a ticker across
issuers. Optional fields are `exchange`, `sector`, `industry` and a
10-digit `cik` string.

`data.membership` shows the history visible at the final close. Each cohort
reports its own `membership.members` before ranking. In this mode, missing
signals or holding prices make the affected return and compounded portfolio
returns null. Inspect `unavailable`, `missing_prices` and individual
`returns_pct`. Later turnover requires known prior weights. Removal changes
future selections. Missing and incomplete inputs can still bias results.

A `ticker_change` or `delisted` interval can include a documented
`settlement`. This synthetic example exchanges each old share for 0.5 NEW
shares and USD 20. Use a filing or settlement notice as the source.

```json
{
  "source": "Example final notice",
  "known_from": "2026-12-18",
  "settled_on": "2026-12-22",
  "currency": "USD",
  "cash_per_share": 20,
  "successor": "NEW",
  "successor_exchange": "NMS",
  "conversion_ratio": 0.5
}
```

Use per-share terms on the same split-adjusted basis as the price histories.
For pure cash, omit the three successor fields. A final cash-only settlement
of zero documents a total loss before dividends. Omit settlement for unknown
proceeds. The caller supplies the evidence and terms. The engine checks
dates, listing identity, USD prices and the successor's provider exchange
code. A ticker change also requires a new interval for the same issuer
starting on the change date. An acquirer can stay outside the ranking.

Each cohort's `listing_changes` traces cash, shares, dividends and any
unavailable outcome. The old ticker needs an entry close. Terms must be
known and settled by exit. No unpaid receivable is valued. Dividend
entitlement switches to the new shares on the effective date. Fractional
shares carry forward. Cash proceeds stay in cash until rebalance. Only
remaining stock counts toward liquidation or subsequent trading costs.

## Combined technical and fundamental screens

```bash
ofclient scan AAPL MSFT --stage 2 --min-net-margin-pct 15 --max-debt-equity 2
ofclient scan WMT KO --min-roic-pct 10 --min-revenue-growth-pct 0 --explain
ofclient scan AAPL MSFT --min-dividend-yield-pct 1 --min-short-float-pct 2 --explain
ofclient scan AAPL --as-of 2026-11-05 --diff 5 --max-pb 50 --explain
```

Bounds are inclusive. Combine any technical and fundamental filters with AND.
`--explain` shows each check, actual and threshold. A failed check makes
`matched` false. If none fail and a value is missing, `matched` is null.

| Filters | Live input | Historical support |
|---|---|---|
| `--max-pe`, `--max-pb` | Positive P/E and P/B multiples | Yes |
| `--max-debt-equity`, `--min-roe-pct`, `--min-net-margin-pct` | Nonnegative leverage multiple, ROE and net margin | Yes |
| `--min-dividend-yield-pct` | Vendor dividend yield | Live only |
| `--min-roic-pct`, `--min-revenue-growth-pct` | Latest regular EDGAR fiscal-year ROIC and year-over-year revenue growth from `trends` | Live only |
| `--min-short-float-pct` | Short interest as a percent of float, with the provider's settlement date when available | Live only |

Enter percentage bounds in percentage points. In `fundamentals.values`,
`short_float_pct` is in percentage points. ROE, margin, yield, ROIC and
`revenue_yoy` are fractions. Vendor ratios use the latest fiscal row of the
annual request, which can contain TTM or snapshot fields. The vendor period
and source apply to those ratios. Check `fundamentals.metadata.metrics`
for field units, fiscal comparisons, exclusions and short settlement dates.
EDGAR trends use their own filing inputs even with a forced price provider.
Missing capital inputs leave ROIC unknown. Inspect
`fundamentals.metadata.metrics.roic.debt_evidence` for each balance date,
the calculation basis and missing components. A missing or nonpositive base
year leaves growth unknown. No live-only filter accepts `--as-of`, `--diff`
or `--replay`.

Missing fields remain in `metadata.unknown_fundamentals` even with
`--matched-only`. Check `metadata.fundamental_errors` for source failures.
Other sources can still contribute.

`ofclient scan AAPL --as-of 2026-11-05 --diff 5 --min-net-margin-pct 10`
uses annual USD EDGAR facts public by each 16:00 ET cutoff. Date-only
filings qualify from the next session. Historical ROE uses average parent
equity, margin uses parent income and leverage uses ending parent equity.
For US shares, P/E uses the cutoff close and positive diluted EPS. P/B uses
the cutoff close times fiscal year-end shares divided by positive parent
equity. Yahoo actions undo later split adjustments. Missing actions or a split between
year-end and cutoff leave P/E and P/B unknown. Inspect inputs and exclusions in
`results.SYMBOL.fundamentals`, `diff.previous_fundamentals` and
`replay.cohorts[].fundamentals`. Python, async and MCP get_scan accept snake_case names.
