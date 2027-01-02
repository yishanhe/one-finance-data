# AGENTS.md

Guidance for coding agents in this repository. It holds only what the code does
not show. Read the code for structure; docstrings explain each module.

## Commands

```bash
uv sync --all-extras                          # dev setup (includes the mcp extra)
scripts/check.sh                              # every pre-commit/CI check: lockfile, ruff, format, mypy, pytest
uv run pytest tests/unit/test_client.py::TestGetQuote::test_returns_quote -v   # one test
uv run pytest tests -m "not integration"      # unit tests; integration tests call live APIs
uv run ofclient capabilities                  # every CLI command, argument and output shape
uv run ofclient providers check --ping        # key, tier and liveness status per provider
uv run python scripts/provider_audit.py <provider>   # one live call per endpoint, no cache
uv add <package>                              # runtime dependency (uv only; uv.lock is committed)
```

Python 3.12+ (3.14 in `.python-version`). CI runs `scripts/check.sh` on 3.12–3.14.

## Skills

- `/verify`: exercise a change live through `ofclient` after the unit tests pass.
- `/release`: tag and publish to PyPI. Only the user starts a release, because
  PyPI rejects a re-upload, so a pushed tag cannot be redone.
- `/add-data-provider`: the files to touch when you add a provider or endpoint.

## Rules and their reasons

- The version comes from the git tag through hatch-vcs. `onefinance/_version.py`
  is generated at build and install time, so edits to it are lost.
- `mcp` is the optional extra `onefinance[mcp]`. Import it only in
  `onefinance/mcp_server.py`, so the core package works without it (ruff TID251
  enforces this).
- Every public `OneFinanceClient.get_*` method needs an `AsyncOneFinanceClient`
  wrapper with the same signature (`tests/unit/test_async_client.py` checks it).
  Add an MCP tool in `mcp_server.py` when agents should reach a new endpoint.
- CLI stdout holds exactly one JSON document. An unexpected exception reports
  only its type, because provider messages can hold URLs with API keys.
- In CLI handlers, catch `FinanceError` before `ValueError`:
  `InsufficientDataError` is also a `ValueError`, and the order keeps its code.
- A provider raises `NotSupportedError` for "this provider cannot serve this"
  (the router negative-caches it for 24 h and does not bench the provider), and
  `ProviderError` for a failure (the router applies a cooldown). The wrong one
  either benches a healthy provider or retries a hopeless call.
- When one provider's empty answer must not hide another provider's data, wrap
  the fetch in `_require_rows` (client.py) so the router tries the next one.
- `CacheManager.price_scope` includes the forced price provider and known
  splits. Use this same scope for exact keys, overlapping ranges and dry
  runs. Independent cross-checks use `price_reference` keys.
- Session settlement uses the 16:00 US/Eastern close for every symbol. The US/
  Eastern date, not the UTC date, is the trading date: UTC rolls over at 20:00 ET.
- NYSE sessions: builtin holiday rules for 2015 onward (the hot path must not
  import pandas-heavy `exchange_calendars`), XNYS fallback for older dates.
  When NYSE announces a new closure, add it to `_BUILTIN_CLOSURES` in
  `cache/manager.py` and upgrade `exchange_calendars`.
- Put one-off and experimental scripts in `scripts/`.
- `README.md` is the user documentation, including the provider capability
  matrix. Update it when behavior, output fields or provider coverage change.
- Keep CLI usage in sync with each change. Check the top-level and command
  `--help`, `ofclient capabilities` (including examples and output fields),
  and README examples. For new patterns, document the category, thresholds,
  required inputs and result states in the same change.
- `FEEDBACK.md` lists only open items. When you fix one, remove it. The user
  edits this file too, so do not discard uncommitted changes in it.

## Provider behavior the code depends on

These are observed API facts, not visible from the code alone.

- **FMP** uses only `/stable` paths; the legacy v3 paths answer 404 there. The
  free plan answers 402 for insider search, the screener, ETF holdings, IPO and
  economic calendars and stock news (mapped to `NotSupportedError`), and returns
  only the last 5 dividends (so yfinance leads `corporate_actions`). It answers an
  ETF's ratios with `[]`.
- **Finnhub**: the free plan answers 403 for `/stock/candle`, and 403 per symbol
  for international listings while US symbols work. So a 403 benches the whole
  endpoint only when no recent success exists (`endpoint_ok` marker).
  `/stock/metric` has no period end, and returns an all-null row for an ETF.
  `/quote` has no volume (`KNOWN_MISSING_FIELDS`), so a filler call runs in parallel.
- **Alpha Vantage** answers HTTP 200 with only a `Note`, `Information` or
  `Error Message` body for problems.
- **Twelve Data** has no news; its free plan serves profile and earnings only for
  a few demo symbols.
- **Yahoo (yfinance)**:
  - It returns an all-NaN placeholder row for an exchange closure (`^VIX` on
    Christmas). Drop it; never interpolate a bad bar on a trading day.
  - At 20:49 ET on 2026-12-30 the Yahoo chart response for NVDA and SPY held
    a final row with null close and adjusted close despite valid OHL and volume.
    The invalid row is skipped and reported as a missing trailing session.
  - It has briefly omitted the just-closed session around 20:00 ET, and has
    served an all-NaN row for a full trading day for every symbol (2026-12-22,
    restored by 2026-12-24). `get_price_history` fills such interior gaps
    from the next provider (`_fill_session_gaps`).
  - The earnings calendar stops at 20 pages × 100 rows, and its query runs one
    day past `end`. It has returned no rows for long ranges, so an empty
    calendar result is never cached as covering a range.
  - It applies split and dividend adjustments overnight before an ex-date, so
    closed-market price caches expire at the 04:00 ET pre-market, not at 09:30.
  - It reports a bid of 0.0 for indices, so `quote.bid` is merge-only, not an
    augment trigger.
- **Nasdaq** (`api.nasdaq.com`, RSS feed) stalls every plain HTTP client, so it
  uses `curl_cffi` with `impersonate="chrome"`. `fromdate` is honored only when
  `todate` is today; at most 10 years are served; closes are split-adjusted, not
  dividend-adjusted; ETFs need `assetclass=etf`; class shares use a dot (BRK.B).
  Its history has held a placeholder row (no volume, flat bar at the previous
  close: SPY 2026-04-20) and a 9,999,999 volume sentinel; the provider drops the
  first and treats the second as unknown volume.
  The RSS feed returns general news for any symbol, so filter on `nasdaq:tickers`.
- **FRED/ALFRED** keyless CSV (`fredgraph.csv` / `alfredgraph.csv` with
  `vintage_date`) serves macro series; unknown or withdrawn codes (ISM's
  NAPM, removed for licensing) answer 404 HTML, mapped to
  `NotSupportedError`. It stalls unfamiliar User-Agent strings, so the
  provider sends none. The CSV has no per-observation release timestamp,
  so `known_from` is the vintage date or null, never invented. ICE BofA
  credit index OAS/effective-yield codes (BAMLC0A0CM, BAMLH0A0HYM2 and
  rating buckets, verified live 2027-01-02) are a copyrighted ICE Data
  Indices source and index proxies, never issuer yields. ICE swap
  rates (DSWP2/5/10/30) end 2016-10-28 on FRED (verified live
  2027-01-02): historical only, never a current swap curve; overnight
  SOFR and DGS Treasury yields remain current.
- **Cboe** serves delayed quotes for volatility indices only. Its daily
  statistics file answers 403 on a day with no file, so the provider looks back
  up to 7 days.
- **Massive** (formerly Polygon) options need an Options subscription (403
  without it). Expirations and chains paginate through `next_url`.
- **News detail**: no provider has a licensed article-detail endpoint
  (Massive/Finnhub/Alpha Vantage/FMP/Nasdaq/Yahoo news are list/summary
  feeds, checked 2027-01-02). `article-detail` therefore flags provider
  results `revisions_unavailable_from_publisher` and takes versioned
  evidence only from caller-authorized feed rows (source/license
  required), separate from R123 caller extracts.
- **SEC EDGAR** needs no key but requires a descriptive User-Agent
  (`EDGAR_USER_AGENT`) and allows 10 requests per second. It covers 10-K/10-Q
  filers, plus 20-F/6-K facts on explicit request. On 2027-01-01 the foreign facts
  ended at FY2024 for TSM and at June 2025 for AZN and SHEL quarters, so default
  routing skips them. Quarterly statements omit Q4, because Q4 is filed only inside the
  10-K full year.

## API keys

Keys come from environment variables (`FMP_API_KEY`, `FINNHUB_API_KEY`,
`TWELVE_DATA_API_KEY`, `ALPHAVANTAGE_API_KEY`, `MASSIVE_API_KEY`), never from
files in the repo. Do not print them or put them in a command line.

## Provider API references

- FMP: https://site.financialmodelingprep.com/developer/docs
- Finnhub: https://finnhub.io/docs/api
- Twelve Data: https://twelvedata.com/docs
- yfinance: https://github.com/ranaroussi/yfinance
- Alpha Vantage: https://www.alphavantage.co/documentation/
- Massive: https://massive.com/docs
- SEC EDGAR: https://www.sec.gov/search-filings/edgar-application-programming-interfaces
- FRED/ALFRED: https://fred.stlouisfed.org/docs/api/fred/ (keyless CSV graph downloads)
