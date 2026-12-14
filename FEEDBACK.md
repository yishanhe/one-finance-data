# OneFinance / ofclient Feedback

Updated: 2026-10-27

Only unresolved items remain. Completed fixes and closed investigations have been
removed. Review on 2026-10-27: 315 non-integration tests passed across routing,
provider health, diagnostics, errors, and the Finnhub/FMP adapters.

## Open Issues

- [ ] **Macro data availability requires an entitled provider**

  Live verification on 2026-10-27: direct provider calls for October 26–30,
  bypassing the client cache, returned HTTP 403 from Finnhub and HTTP 402 from
  FMP. Both API keys resolve in this session. The built-in economic-calendar
  tier remains Finnhub followed by FMP; access remains blocked for the tested
  credentials. Provider diagnostics and recovery guidance are already implemented.

  Next action: confirm economic-calendar access with the provider, configure an
  entitled provider, and retry after cached restrictions expire (24 hours).
  Changing dates or adding `--no-cache` does not resolve a plan restriction;
  `--no-cache` also does not bypass cached provider restrictions.

  Prior fallback evaluation: no Forex Factory adapter was added. Revisit only
  with an appropriate data-use agreement and defined date coverage and timezone
  behavior.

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
