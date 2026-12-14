# one-finance-data

**A local, zero-cost financial data layer for AI agents and scripts.** One interface over many free data tiers, with caching, automatic fallback, and provenance on every result.

[![PyPI](https://img.shields.io/pypi/v/onefinance)](https://pypi.org/project/onefinance/)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue)](https://www.python.org/)

## Why onefinance

Free financial APIs each give a small quota, cover different data, and fail in different ways. onefinance combines them:

- **Free tiers, stacked.** Yahoo Finance, SEC EDGAR, Cboe, Nasdaq news, and the US Treasury yield curve work with no key. Add free keys for FMP, Finnhub, Twelve Data, Alpha Vantage, or Massive (formerly Polygon.io), and onefinance routes each request across all of them.
- **Fallback that remembers.** When a provider rate-limits, returns a plan error (402/403), or fails, the next provider answers. Plan-gated endpoints and cooldowns are cached, so later calls skip them with no wasted request.
- **Provenance on every result.** Each response says which provider answered, when it was fetched (`fetched_at`, `age_seconds`), and whether it came from cache or a last-known-good copy. Agents can check freshness before they act on a number.
- **Built for agents.** Stable JSON envelopes, stable error codes with `retry_safe`, documented exit codes, a machine-readable `capabilities` manifest, and an MCP server.
- **Smart local cache.** Market-calendar-aware TTLs, price-history range reuse, and a full audit log of every provider call.

When to use something else: if you only need Yahoo data, use [yfinance](https://github.com/ranaroussi/yfinance) directly. If you want a full research platform with a UI and many paid data sources, look at [OpenBB](https://github.com/OpenBB-finance/OpenBB).

## Built-in analytics

These are computed locally from free data, so they work with no API key:

| Command / MCP tool | What it gives you |
|---|---|
| `gex` / `get_gex` | Dealer gamma exposure by strike, total GEX, and the **gamma flip** level. When the provider has no greeks (Yahoo), gamma is estimated with Black-Scholes from each contract's IV, and `gamma_source` says so. |
| `maxpain` / `get_max_pain` | Max-pain strike for an expiration, with the pain curve. |
| `ivrank` / `get_iv_rank` | ATM IV rank and percentile. No free API has IV history, so onefinance records one ATM IV reading per symbol per day and ranks against that history. |
| `fund-holdings` / `get_fund_holdings` | ETF and fund top holdings with weights. |
| `screen` / `screen_stocks` | Stock screener (sector, industry, market cap, price, volume, beta, country). |
| `sector`, `industry` | Market weight and largest companies of a sector or industry. |
| `filing-section` / `get_sec_filing_section` | One section of a 10-K, 10-Q, or 8-K as clean text (risk factors, MD&A, business, ...), paged, cached for a year. Agents cannot easily read SEC filings themselves: the SEC blocks generic fetchers, and a filing is several MB of HTML. |
| `snapshot` / `get_ticker_snapshot` | One-call overview: quote, company, indicators, ratios, analyst consensus, short interest, next earnings, and a GEX / max-pain summary. Each part keeps its own source and age; a failed part does not fail the call. |
| `providers budget` | Calls used today and in the last minute per provider, against free-tier limits. |

## Quick start (no API keys)

```bash
uvx --from onefinance ofclient quote AAPL --format table
uvx --from onefinance ofclient financials MSFT --format table     # from SEC EDGAR
uvx --from onefinance ofclient filings AAPL --form 10-K -n 3 --format table
```

## Use with AI agents (MCP)

onefinance ships a read-only [MCP](https://modelcontextprotocol.io) server (optional extra: `pip install 'onefinance[mcp]'`) with tools for quotes, price history, fundamentals, filings, options, GEX, max pain, IV rank, fund holdings, the screener, analyst data, calendars, and provider status.

```bash
# Claude Code
claude mcp add onefinance -- uvx --from 'onefinance[mcp]' ofclient mcp
```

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

Each tool returns `{"status", "data", "metadata"}`. `metadata` has `sources`, `fetched_at`, `age_seconds`, and `cache_status` (`stale` means every provider failed and a last-known-good copy was served). Quotes also have `price_age_seconds`, the age of the provider's own quote time. On failure, the tool error text is JSON with a stable `code` and `retry_safe`.

## Installation

```bash
pip install onefinance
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
| `OFCLIENT_NO_CACHE` | Set `1` to bypass cache on all calls |
| `OFCLIENT_DRY_RUN` | Set `1` to dry-run all calls |
| `OFCLIENT_CONFIG` | Path to a custom config YAML file |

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

    # Earnings history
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

    # DCF valuation
    dcf = client.get_dcf("AAPL")

    # Options analytics (put/call ratio, open interest aggregates)
    analytics = client.get_options_analytics("AAPL")

    # Short interest and days-to-cover
    short = client.get_short_interest("AAPL")

    # Market-wide sentiment (put/call ratio)
    market_sentiment = client.get_market_sentiment()
```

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

```bash
# Discovery
ofclient search apple                       # find tickers by name or fragment
ofclient capabilities --availability  # local routes, plan gates, cooldowns
ofclient capabilities         # machine-readable command manifest (JSON)
ofclient version              # package + schema version
ofclient mcp                  # run the MCP server over stdio (needs onefinance[mcp])

# Market data
ofclient price AAPL --range 1y
ofclient price AAPL --start 2024-01-01 --end 2024-12-31
ofclient quote AAPL
ofclient quotes AAPL MSFT GOOG              # batch quotes for multiple symbols
ofclient quotes AAPL,MSFT,GOOG              # comma-separated symbols also accepted
ofclient quotes AAPL MSFT --enrich          # fill missing fields via single-quote routes

# Fundamentals
ofclient financials AAPL --statement income --period annual
ofclient info AAPL
ofclient insiders AAPL --since 2024-01-01
ofclient ratios AAPL --period annual --fresh
ofclient earnings AAPL
ofclient estimates AAPL                     # forward-looking analyst estimates

# Technical analysis
ofclient indicators AAPL                    # MA, MACD, RSI, ATR, bias, trend
ofclient indicators AAPL --range 1y

# Alternative data
ofclient news AAPL
ofclient actions AAPL                       # dividends and splits
ofclient holders AAPL                       # institutional holders
ofclient holders AAPL --mutual-funds        # mutual-fund holders
ofclient filings AAPL --form 10-K           # SEC filings with document links
ofclient filing-section AAPL --section risk_factors   # one filing section as text
ofclient filing-section NVDA --form 10-Q --section mda --max-chars 20000
ofclient snapshot AAPL                      # one-call overview of a stock
ofclient analyst AAPL                       # price targets and ratings
ofclient ratings AAPL                       # analyst upgrades/downgrades, newest first
ofclient fund-holdings SPY                  # ETF/fund top holdings and weights
ofclient options-analytics AAPL            # put/call ratio, open interest aggregates
ofclient short-interest AAPL               # short interest and days-to-cover
ofclient sentiment                          # market-wide put/call ratio

# Options
ofclient options AAPL                       # list available expiration dates
ofclient options AAPL --expiration 2026-06-20   # full options chain

# Market-wide
ofclient screen "sector=Technology"
ofclient sector technology
ofclient industry semiconductors
ofclient market-status                      # is the US market open now?
ofclient ipos                               # upcoming IPOs
ofclient splits --start 2026-12-01 --end 2026-12-31
ofclient macro --country US                 # macro releases (CPI, jobs, GDP), no key needed
ofclient treasury --format table            # US Treasury yield curve, no key needed
ofclient peers AAPL                         # comparable companies (FMP or Finnhub key)
ofclient dcf AAPL                           # DCF fair value (FMP key)
ofclient calendar                           # upcoming earnings releases
ofclient earnings-date AAPL                 # next report date + EPS/revenue estimates for one symbol
ofclient calendar --start 2026-07-01 --end 2026-07-31

# Output formats
ofclient price AAPL --range 1m --format table
ofclient price AAPL --range 1m --format csv

# Dry-run: see cache key and whether a fetch would happen, without fetching
ofclient price AAPL --range 1y --dry-run

# Force a provider or bypass cache
ofclient quote AAPL --provider finnhub --no-cache

# Introspection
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
- New fields, new metadata keys, and new commands or tools can be added at any time. Ignore keys you do not know.
- A change that removes or renames a field, or changes its type or meaning, increments `schema_version`.

## Provider coverage

| Endpoint | FMP | Finnhub | Twelve Data | YFinance | Alpha Vantage | Massive | EDGAR | Cboe | Nasdaq | Treasury |
|---|---|---|---|---|---|---|---|---|---|---|
| `get_price_history` | ✓ | ✓* | ✓ | ✓ | ✓ | ✓ | — | — | — | — |
| `get_quote` | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | — | ✓ | — | — |
| `get_quotes` (native batch) | — | — | ✓ | — | — | — | — | — | — | — |
| `get_info` | ✓ | ✓ | — | ✓ | ✓ | ✓ | — | — | — | — |
| `get_financials` | ✓ | ✓ | — | ✓ | ✓ | — | ✓ | — | — | — |
| `get_ratios` | ✓ | ✓ | — | ✓ | ✓ | — | — | — | — | — |
| `get_earnings` | ✓ | ✓ | — | ✓ | ✓ | — | — | — | — | — |
| `get_insider_trades` | ✓§ | ✓ | — | ✓ | — | — | — | — | — | — |
| `get_dcf` | ✓ | — | — | — | — | — | — | — | — | — |
| `get_news` | — | ✓ | — | ✓ | ✓ | ✓ | — | — | ✓ | — |
| `get_corporate_actions` | ✓ | ✓ | — | ✓ | — | ✓ | — | — | — | — |
| `get_institutional_holders` | — | — | — | ✓ | — | — | — | — | — | — |
| `get_analyst_data` | ✓ | ✓ | — | ✓ | — | — | — | — | — | — |
| `get_options_expirations` | — | — | — | ✓ | — | ✓ | — | — | — | — |
| `get_option_chain` | — | — | — | ✓ | — | ✓ | — | — | — | — |
| `screen_stocks` | ✓§ | — | — | ✓ | — | ✓ | — | — | — | — |
| `get_sector_overview` | — | — | — | ✓ | — | — | — | — | — | — |
| `get_earnings_calendar` | ✓ | ✓ | — | ✓ | ✓ | — | — | — | — | — |
| `get_next_earnings` | — | ✓ | — | ✓ | — | — | — | — | — | — |
| `get_forward_estimates` | ✓ | ✓ | — | ✓ | — | — | — | — | — | — |
| `get_options_analytics` | — | — | — | ✓ (derived) | — | — | — | — | — | — |
| `get_short_interest` | — | — | — | ✓ | — | — | — | — | — | — |
| `get_market_sentiment` | — | — | — | — | — | — | — | ✓ | — | — |
| `search_symbols` | ✓ | ✓ | — | ✓ | — | — | — | — | — | — |
| `get_fund_holdings` | ✓§ | ✓§ | — | ✓ | — | — | — | — | — | — |
| `get_rating_changes` | ✓ | ✓§ | — | ✓ | — | — | — | — | — | — |
| `get_mutual_fund_holders` | — | — | — | ✓ | — | — | — | — | — | — |
| `get_sec_filings` | — | — | — | ✓ | — | — | ✓ | — | — | — |
| `get_sec_filing_section` | — | — | — | — | — | — | ✓ | — | — | — |
| `get_ipo_calendar` | ✓§ | ✓ | — | ✓ | — | — | — | — | — | — |
| `get_splits_calendar` | ✓§ | — | — | ✓ | — | — | — | — | — | — |
| `get_market_status` | — | ✓ | — | ✓ | — | — | — | — | — | — |
| `get_industry_overview` | — | — | — | ✓ | — | — | — | — | — | — |
| `get_economic_calendar` | ✓ | ✓ | — | ✓ | — | — | — | — | — | — |
| `get_treasury_rates` | ✓ | — | — | — | — | — | — | — | — | ✓ |

> **Note on batch quotes:** `get_quotes` uses Twelve Data's native multi-symbol endpoint when available. For other providers, it fans out concurrent single `get_quote` calls automatically.

Batch quotes return provider fields without null-fill enrichment. They share the cache used by `get_quote(..., enrich=False)`. Both can reuse enriched single-quote entries without overwriting them. Enriched requests can also reuse lightweight entries when every configured enrichment trigger field is populated. Reuse preserves the original expiry; `no_cache=True` bypasses it. Use `get_quotes(symbols, enrich=True)` or `ofclient quotes AAPL MSFT --enrich` to fill missing fields through concurrent single-quote routes. Each unique symbol has its own audit request ID. Single quotes remain enriched by default. Client symbol inputs are trimmed, uppercased, and validated before routing; pass separate list elements to the Python batch API.

Enrichment records unsupported provider calls in the same negative cache as primary routing. A recent successful filler call prevents a later symbol-specific 402/403 from disabling that provider for every symbol. Providers that declare they cannot populate any missing trigger field are skipped. Invalidating quotes also clears their cached enrichment data.

`get_analyst_data` fills missing rating counts from the next provider in its tier. For example, when FMP returns only price targets, the counts come from yfinance and `source` is `fmp+yfinance`.

`search_symbols` and `get_rating_changes` try the next provider when one returns no rows. Search results can include futures and currency pairs (`SAAPL=F`, `EURUSD=X`). Yahoo publishes only the largest fund positions, usually the top 10. `get_sec_filings` caches the full list per symbol, so `form` and `limit` filters do not cost another provider call. `split_ratio` is new shares per old share: 4.0 is a 4-for-1 split and 0.5 is a 1-for-2 reverse split.

§ Needs a paid plan: FMP insider trades, the FMP screener, FMP ETF holdings, the FMP IPO calendar, and FMP split-calendar ranges beyond the current week; Finnhub upgrades/downgrades and ETF holdings. On a free key these return HTTP 402/403, which is cached as "not supported", and the router uses the next provider.

Keyless sources: Nasdaq serves news from its RSS feed (only items tagged with the symbol). The US Treasury serves the daily yield curve. yfinance serves the macro calendar. Cboe serves put/call ratios from its daily statistics file (the latest published trading day; see `as_of_date`).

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
