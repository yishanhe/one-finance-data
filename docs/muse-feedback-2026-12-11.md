# ofclient reliability plan from Muse’s December 11 feedback

**Status** — Implemented locally, December 13, 2026. The F numbers below refer to Muse’s report on onefinance 0.3.1.

Muse reported 8 failures in 1,260 requests, but successful responses sometimes contained misleading numbers. Fix those first. Price history accounted for 814 requests, so guard against extra network calls on that path. Preserve the JSON envelope, single-symbol response shapes, request IDs, cache diagnostics and offline discovery.

## Verification notes

- The live yfinance-only GOOG statement lacked total revenue and EPS. These fields now return null with a partial-quality flag. EDGAR returned populated revenue and EPS on the default route. Yahoo's raw 0.33 yield became 0.0033, while net margin stayed 0.50031.
- The live SNDK window included the 8-for-1 event on November 20. A subsequent indicator request used the cached history. Synthetic controls cover unadjusted and malformed inputs.
- The ticker news feed raised an outage error. Yahoo Search returned 20 matching articles for each of NVDA, CRDO, SNDK and NTSK. This alternate route shares the upstream service. Endpoint health reported degraded.
- With API keys unset, an unknown ticker returned a non-retryable symbol error. The following NVDA request succeeded. A restricted PATH produced a missing-launcher diagnostic.
- Offline tests cover a 19-symbol basket, partial and total failures, a rate-limited provider, recovery after a timeout, and cross-process cache semantics. See [caller migration guidance](../README.md#reading-data-quality-and-recovery-signals).

## Independent review follow-up

The review regressions are in [test_review_regressions.py](../tests/unit/test_review_regressions.py)
and [test_data_quality.py](../tests/unit/test_data_quality.py).

- Replayed a live one-year SNDK request in an isolated cache. It returned 250 bars with one provider attempt. A separate six-month indicator process reused 125 bars with no provider calls when run with `--no-quote`. The default dry run correctly predicted one missing quote.
- Covered a missing split-day bar, a still-forming one, an announcement cached before its effective date, and an older exact range requested again after an extension. A missing post-split close disables comparison with live prices.
- Injected timeouts and malformed JSON beneath the installed Yahoo adapter. An empty news response can be ambiguous. If the exact-ticker search also has no matches, the client can serve the last known good feed or report a retryable failure.
- Exercised partial and complete quote failures with native batching and concurrent single quotes. Confirmed that enrichment and primary calls share backoff, and a late success cannot clear a more recent 429. API-key providers were tested with fixtures.

## Baseline and reproduction

The checkout at `77446ba` differs from tag `v0.3.1` by one blank line. Both already fall through on empty news results in automatic routing. This cannot restore service when the only configured news source is down. The local audit file contains a different provider mix from Muse’s, so keep these observations separate.

Start with an isolated cache and audit log. Record the package and yfinance versions, effective tiers, selected provider, raw field names and sanitized responses. Exercise both a yfinance-only configuration and default keyless routing, which puts EDGAR first for financials. Capture the cases below as deterministic fixtures. Use synthetic inputs where the historical response is unavailable and label them as such.

| Case | What the reproduction must distinguish |
|---|---|
| `financials GOOG` | Absent row, changed provider label, NaN, genuine zero and contradictory reported figures |
| `ratios GOOG` | Raw field, unit and reporting period for each metric, including trailing P/E and dividend yield |
| `price SNDK` and `indicators SNDK` | The same window spanning the reported split, including gaps and already adjusted bars |
| `news NVDA`, `quote ZZZZQQ`, `quote NVDA`, `sentiment` | Outage, confirmed unknown symbol, transient failure followed by recovery and no configured provider |
| `capabilities --availability` and `doctor` | Configured coverage, recent observations and executable resolution under a cron-like PATH |

## P0 — Make successful results safe to interpret

### 1. Financial statements · F1

- Make unavailable numeric values nullable in all three statement models in `core/models.py`. Replace zero defaults in yfinance, EDGAR, FMP, Finnhub and Alpha Vantage. Preserve explicit zeros and EDGAR’s anchor checks. Only compute derived values such as free cash flow when every input is present. Add provider label aliases only after verifying their meaning.
- In `cli/app.py`, summarize the rows actually returned after filtering. Include `metadata.data_quality`, a deduplicated `missing_fields` list and issues keyed by fiscal date and field. Mark missing core values or contradictions as `partial`. List missing optional fields separately from the reasons for downgrading quality. Flag reported zero revenue with positive gross profit without rewriting it. If no row has usable core data, try the next eligible provider.
- **Pass when** a missing GOOG revenue or EPS is either recovered from a verified mapping or returned as null with a warning. A reported zero survives. A missing capex cannot produce a plausible free cash flow. Fresh, cached and stale responses agree on quality.

### 2. Ratio units and basis · F2

- Define a per-provider mapping for each field in `FinancialRatios`. Express yields, returns and margins as decimal fractions. Keep valuation multiples and per-share amounts in their own units. Verify debt-to-equity and dividend yield against raw fixtures before converting. Never infer the scale from magnitude.
- Expose each metric’s unit, actual basis, source field and, where relevant, `includes_nonrecurring` as true, false or unknown. Yahoo already labels the row TTM even for quarterly requests. Identify `trailingPE` explicitly and leave adjustments unknown unless supported. Do not infer a corrected P/E from the reported discrepancy.
- **Pass when** a verified percentage input of 0.33 becomes 0.0033, an already fractional 0.0033 stays unchanged and a margin of 0.50031 stays unchanged. Test all four ratio adapters and both period options.

### 3. Split-aware prices and indicators · F3

- Keep `price --adjusted` compatible. Its flag currently describes replacing close with adjusted close. Separately report the underlying OHLC split basis, the selected close field and `split_events_in_window` on both commands. Distinguish unknown coverage from a verified empty event list. Use provider history and cached corporate actions first.
- Build indicator metadata from the same settled bars used by `get_indicators`. Remove the CLI’s second history lookup. Detect invalid bars before they disappear from the series. If a known split crosses unadjusted or uncertain data, suppress affected calculations and report the reason. Never adjust twice or combine adjusted closes with incompatible highs and lows.
- **Pass when** a synthetic 8-for-1 series agrees with a continuous control for MA60, MACD and ATR when adjusted. Unsafe inputs produce an explicit warning and no misleading cross-split values. Cover NaNs, missing events, range reuse and extensions across a split. No extra provider call on an ordinary cache hit.

## P1 — Explain failures and recovery

### 4. Error classification and news recovery · F4, F5, F10

- In `core/errors.py` and `core/router.py`, preserve provider causes through aggregation. Keep the existing exception type for stale fallback and expose a specific machine-readable cause under the current stable error code. Reserve a top-level code change for a versioned contract. Align suggested actions, retry flags, audit events and CLI output.
- Distinguish confirmed `SYMBOL_NOT_FOUND`, `ENDPOINT_NOT_CONFIGURED`, plan restrictions, `PROVIDER_DOWN`, timeouts and rate limits. Keep mixed or ambiguous failures explicit. Empty payloads alone cannot establish an invalid ticker. A bad symbol must leave the next valid symbol routable. A transient failure remains retryable even without a known delay. Use actual retry hints or router cooldowns when available.
- Reproduce Yahoo news exceptions separately from empty results and parsing errors. Check the installed dependency and parser against captured payloads. Fix any adapter regression, exercise automatic fallback and label stale news with age. If a Yahoo outage persists, evaluate a second keyless source for coverage and reliability before enabling it.
- **Pass when** the four error examples in the baseline give distinct recovery advice. Test Yahoo alone, a successful secondary provider, stale recovery, a 429 with a delay and a timeout without one.

### 5. Endpoint health and request provenance · F4, F6

- Extend `capabilities --availability` and provider checks using persisted endpoint observations. Report last failure and success times. Use a documented observation window, expire old evidence to unknown and clear failure streaks on success. Separate configuration gaps from observed health. A single bad ticker cannot mark an endpoint down.
- Extend request-local capture in `audit/_capture.py` with `fallback_used`, provider attempts and `providers_skipped` with reasons. Distinguish unconfigured alternatives, actual skips, augmentation and stale serves. On a cache hit, report the stored source without inventing a live routing decision.
- **Pass when** repeated outages, partial recovery and expired observations are visible across CLI processes without live probes. Test with audit logging disabled and concurrent symbols to catch leaked state.

## P2 — Reduce caller work

| Change | Acceptance test |
|---|---|
| **6. Discoverable output · F7** — Extend `cli/_capabilities.py` with `data_shape`, field lists and nullability derived from models. Describe statement types, options modes and commands without a data envelope explicitly. | Compare manifest entries to CLI fixtures. Existing dict and list responses retain their shapes. |
| **7. Batch monitoring · F8** — Add explicit batch modes for prices and indicators. Reuse `client.batch` with bounded concurrency, per-symbol error capture, ordered results and provider cooldown handling. Report measured calls and known quota hints only. | Replay the 19-symbol workload with cold and warm caches and an injected 429. Compare provider calls, elapsed time and cache hits. Preserve successful symbols and respect backoff. |
| **8. Cron diagnostics · F9** — Have `doctor` compare PATH resolution with the running installation and print a usable absolute invocation. Document it for cron. | Test missing, shadowed and correct executables by invoking the installed CLI via absolute path. Leave system symlinks untouched. |

## Rollout and verification

The numbered sections describe the implementation and acceptance criteria. Version both daily and date-free last-known-good cache keys for changed financials and ratios so old zeros or old units cannot resurface. If price storage changes, migrate exact keys and range indexes together. Leave unrelated caches intact.

Treat nullable Python fields and normalized units as consumer-visible changes. Document the schema transition in the README and manifest, show before/after JSON and check pandas, CSV and table output. Keep new diagnostics additive. Preserve existing exit codes and test callers that branch on `ALL_PROVIDERS_FAILED`.

Run `uv run pytest tests/ -m "not integration"`, `uv run ruff check onefinance tests` and `uv run mypy onefinance tests`. Separately replay the baseline commands against an isolated installation. Record actual sources, cache outcomes and unresolved upstream limitations before retiring each workaround in Muse’s workflow.
