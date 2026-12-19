# OneFinance / ofclient Feedback

Updated: 2026-12-18

Only unresolved items remain. Completed fixes and closed investigations have been
removed. Review on 2026-12-15: 1,566 non-integration tests passed. The CLI tests
also passed on Typer 0.26.0, 0.27.2 and 0.29.3.

## Invest Skills historical replay · 2026-12-18

- [ ] **Cause of the missing final session near 20:00 ET (open).** On 0.4.1 at
  20:01 ET on Dec 18, Yahoo returned AAPL bars through Dec 17 only, while
  19:53 ET returned Dec 18. Not reproduced at 02:36 ET on Dec 19. Detection is
  fixed after 0.5.0: the annotated series lists the session in
  `missing_trailing_sessions`, sets `data_quality=partial` and `stale=true`,
  and the result is cached for at most 60 seconds. Holidays and an open
  session do not count. If it occurs again, run the command with `--verbose
  --no-cache` and capture the UTC time and any skipped-row log line, to tell
  an omitted row from a malformed row.

## Muse follow-up · 2026-12-14 · open remainder

Muse reports 5,213 audit events and 1,499 requests from November 19 through
December 14. The reported 1,485 successes imply 14 other requests, while the
failure breakdown lists 13. Reconcile the remaining request before drawing
conclusions from the failure counts. Count process launches, per-symbol provider
attempts and user requests separately.

### P0 · Statement reconciliation

- [ ] **Expose attributable earnings and period-weighted share denominators.**
  Derived gross profit and cost of revenue are now separate candidates in
  `metadata.derived_candidates`, and conflicting totals are flagged. EPS is
  always the reported value. `IncomeStatement` has no attributable net income
  or weighted basic/diluted share fields. Adding them needs a model change and
  a mapping in each of the six statement providers.

### P1 · Derivatives and overnight data

- [ ] **Modeled Greeks and multi-leg pricing.** Contracts now carry
  `quote_quality`, a valid-market `mid`, `last_trade_time` and `multiplier`.
  Massive's published Greeks and `quote_time` are mapped. Still open:
  - modeled Greeks for Yahoo chains, with model, spot and time, IV, rate,
    dividend and units
  - a multi-leg request with signed size, net bid/ask, midpoint, net Greeks,
    missing legs and timestamp skew
  - adjusted deliverables (Yahoo reports only `REGULAR`)
  - per-contract quote age on Yahoo, which publishes no bid/ask time
  These need a design decision on the rate and dividend sources.
- [ ] **Futures roll convention and settlement basis.** `NQ=F` and `ES=F` now
  validate and quote. Quotes report `contract_expiry` and `underlying_contract`
  raw from Yahoo; on 2026-12-15 they disagreed (expiry 2026-12-18, contract
  NQH27). Yahoo does not publish its roll rule or the settlement basis. Pre- and
  post-market prices are separate quote fields. Daily bars stay regular-session
  only, so there is no `--prepost` flag for `price`.
- [ ] **Null retry hint with cooldown.** Not reproduced on the current code:
  single, batch and all-cooling batch errors carry the rounded cooldown, and
  each cooling route has its own `retry_after_seconds`. If it occurs again,
  capture the command, the envelope and the matching audit rows.

Muse also reported improvements in nullable fields, ratio units and mapping,
split metadata, news availability and bad-symbol guidance. Keep those regression
checks. A search fallback and the primary feed may share a provider.

## Deferred

- [ ] **C3: Intermittent yfinance latency under bursts (reported 6–17 seconds)**

  The augmentation budget (C2, default 2 seconds) limits time spent waiting for
  filler calls; it does not cap primary-provider latency. The cause of the
  reported delay remains unconfirmed.

  Prior live investigation on 2026-08-15 did not reproduce the issue: 30 sequential
  info calls, 12 sequential quote calls, and a 10-way concurrent quote burst all
  completed in under 900 ms per call.

  Review on 2026-10-27: augment-budget regression tests pass. The default local
  audit log contains 1,660 yfinance records dated October 6–27 (UTC), with a
  maximum recorded latency of 2,086.9 ms and no calls at or above 6 seconds.
  This does not establish that the intermittent issue is fixed; no new live
  burst reproduction was run.

  Next action: capture a slow request's UTC timestamp, symbol, endpoint, command,
  yfinance version, and matching audit rows (with credentials removed). Reproduce
  the same call sequence before changing the provider's quote/info fetch path.
