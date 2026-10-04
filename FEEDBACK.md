# OneFinance / ofclient Feedback

Updated: 2026-10-04

## Included in v0.3.0

- [x] **Yahoo inclusive price-history boundary and cache reuse**

  Yahoo now receives the exclusive boundary `end + 1 day`; output is clamped to
  `[start, end]` before caching. Price-history keys and range indexes are versioned
  together, so earlier incomplete entries cannot be reused. Other endpoint caches
  and user configuration are preserved; old price entries expire normally.

  Range extension starts after the last returned settled bar, replacing an unfinished
  boundary bar and recovering a missing requested end. Missing completed-session data
  retries after at most 60 seconds. Daily results expire by the next relevant session
  boundary, including market close and pre-market/open; a TTL floor cannot span it.
  Indicators exclude unfinished daily bars now that Yahoo can return today's bar.
  Settlement uses the existing conservative US/Eastern 16:00 convention; this is not
  an exchange-specific completeness guarantee.

  Regression coverage: same-day and leap-day inclusion, exact/covering/extension
  migration, adjacent extensions, missing and unfinished boundary bars, empty results,
  weekends/holidays, and cache expiry across close. Live verification on 2026-10-03:
  QQQ with `start=end=2026-09-21` returned one genuine bar dated 2026-09-21.

  Original report (2026-09-21): a two-year request omitted the September 21 close.
  The downstream qqq-indicator workaround requests one extra calendar day and clamps
  the result. That downstream code and globally installed packages are unchanged.

- [x] **CLI cache metadata reported permission to cache instead of an actual hit**

  `price`, `quote`, and `indicators` now observe request-scoped cache activity, even
  with persistent audit logging disabled. `cache_hit` is true only for full reuse.
  `cache_status` and `cache_requests` distinguish exact reuse, covering-range reuse,
  extension, miss, bypass, and mixed/partial outcomes. Environment bypass is honored.
  Indicator metadata covers its calculation's history and quote requests, excluding
  the later metadata-only lookup. No global last-request state is used.

- [x] **Macro diagnostics and recovery advice**

  Per-provider failure details were fixed on 2026-08-25. Plan-gated failures now
  explain that API-key presence does not establish endpoint access, point to
  `ofclient providers check`, and describe the 24-hour negative-cache lifetime
  (`--no-cache` does not bypass it). Provider health supplies subscription guidance
  when no configured alternative supports the endpoint, and labels alternative
  access as unverified rather than claiming that it works.

## Open Issues

- [ ] **Macro data availability requires an entitled provider**

  Fresh verification on 2026-10-03, using an isolated empty cache and the configured
  credentials for October 5–9: Finnhub returned HTTP 403 and FMP HTTP 402. Both
  providers remain unavailable for this endpoint on the tested credentials.

  Next action: confirm economic-calendar access with the provider, configure an
  entitled provider, and retry after cached restrictions expire. Merely changing
  the requested dates or adding `--no-cache` does not resolve a plan restriction.

  Forex Factory was evaluated as a potential fallback. Its official
  [calendar](https://www.forexfactory.com/calendar) publishes a **weekly** JSON export;
  it does not establish coverage for arbitrary requested historical/future ranges.
  Its [terms](https://www.forexfactory.com/notices) restrict copying and redistribution
  of calendar data. No default adapter was added without an appropriate data-use
  agreement and a defined coverage/timezone contract. The existing downstream feed
  consumer is unchanged.

  Historical reproduction, before the diagnostic fix (2026-08-15):

  ```bash
  ofclient macro --start 2026-08-15 --end 2026-08-29 --country US --format json
  # Historical error: ALL_PROVIDERS_FAILED with no per-provider detail.
  ```

## Deferred

- **C3 (yfinance latency collapses under sequential burst — 400 ms → 6–17 s)** — the
  worst user-facing impact came through the augment path, which C2's budget now caps.
  The remaining slowness lives inside the yfinance library (likely Yahoo throttling /
  crumb refresh under rapid calls) and is not observable from our layer — no
  http_status or retry counts reach the audit log. Fixing blind risks regressions
  (e.g. switching `Ticker.info` → `fast_info` drops bid/ask).

  **Investigated 2026-08-15, not reproduced.** Ran `YFinanceProvider` directly
  (bypassing cache) against live Yahoo: 30 sequential `get_info` calls across a mixed
  large-cap/meme/ETF symbol set (190–415 ms each, no spikes), 12 sequential
  `get_quote` calls (190–400 ms each), and a 10-way concurrent `get_quote` burst via
  `ThreadPoolExecutor` (620–885 ms each, 885 ms wall clock for all 10 — no collapse).
  No 6–17 s outliers in any run. Likely a transient Yahoo-side throttling incident
  rather than a standing condition — or C2's augment-budget fix already masks most of
  the user-facing impact. Keep deferred; revisit only if a fresh occurrence is
  reported with a timestamp so it can be correlated with real traffic (a one-off
  burst test can't catch an intermittent condition).

## Closed — Not Reproduced

- **A2 (FMP silent volume corruption)** — investigated 2026-08-15 with a live
  FMP API key. FMP vs Yahoo daily volumes agreed within rounding (ratios 1.000–1.002)
  across large-cap, ETF, thinner, and meme symbols in three historical windows;
  six live quote-volume comparisons also agreed. No corruption was found.

  Per-symbol HTTP 402 restrictions were observed separately and already follow the
  negative-cache/fallback path. No uncalibrated volume rejection threshold was added.
  Reopen only with a concrete symbol, date, endpoint, and sanitized source payloads
  demonstrating the discrepancy. This is the historical investigation result,
  not a claim that every future provider response is correct.
