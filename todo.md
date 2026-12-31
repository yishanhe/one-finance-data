# Todo

Mark completed items with `[x]` when they ship, and add new items as they come up.
`FEEDBACK.md` stays the list of open user feedback.

## Explainability (`--explain`)

Shipped: `patterns` (vcp, tight-closes, three-weeks-tight, breakout, flat-base,
bull-flag, bear-flag, high-tight-flag, cup-with-handle, double-bottom, double-top,
rs-lead, pocket-pivot, ma-reclaim, ema-pullback, ma50-bounce, volume-dry-up, nr7,
nr4, inside-day, inside-week), `vcp`, `scan`, `stage`, `rank`, `breadth`, `rotation`,
`regime`, `frames`, `ftd`, `structure`.

The other 70 detectors still return `evidence_only`. Python, Async and MCP expose
the same explanations via `explain=True` on the matching `get_*` methods.

### Remaining pattern rule checks

Start with detectors that already return the facts a check needs. Add
`diagnostics` only when a miss currently drops those facts.

- [x] Threshold and event detectors whose result already holds the measured
  values: `first-pullback`, `power-trend`, `ma-cross`, `bb-squeeze`,
  `ttm-squeeze`, `atr-contraction`, `volatility-expansion`, `momentum-burst`,
  `52-week-high`, `gap-and-go`, `breakaway-gap`, `volume-climax`,
  `distribution-cluster`, `climax-top`, `buyable-gap-up`, `late-stage-failure`,
  `rs-divergence`, `rs-breakdown`, `bearish-rs-divergence`, `level-hold`.
- [x] Level detectors: `support-bounce`, `resistance-rejection`, `sr-flip`,
  `breakdown`, `breakdown-retest`, `gap-fill`, `gap-support`.
- [ ] Candlestick detectors: `engulfing`, `hammer`, `shooting-star`,
  `morning-star`, `evening-star`, `outside-reversal`, `key-reversal`,
  `island-reversal`.
- [ ] Nested-search detectors that need near-miss diagnostics, in the same
  style as `cup-with-handle` and `double-bottom`: `triangle`, `rising-wedge`,
  `falling-wedge`, `price-channel`, `channel-breakout`, `rectangle`,
  `trendline-breakout`, `head-and-shoulders`, `triple-top`, `triple-bottom`,
  `undercut-rally`, `ascending-base`, `base-on-base`, `spring`, `upthrust`,
  `bull-trap`, `bear-trap`, `failed-breakdown`, `exhaustion-hammer`,
  `rsi-divergence`, `macd-divergence`, `obv-divergence`, `swing-structure`,
  `anchored-vwap`.
- [ ] Earnings and multi-timeframe detectors: `earnings-gap`,
  `earnings-power-gap`, `pead`, `trend-alignment`, `trend-conflict`,
  `weekly-base-daily-breakout`, `weekly-uptrend-daily-pullback`,
  `multi-timeframe-compression`, `multi-timeframe-rs`, `support-confluence`,
  `resistance-confluence`.

### Remaining command coverage

- [x] `--explain` on the standalone `vcp` command, and `explain=True` on
  `get_vcp`. `patterns --include vcp --explain` already has the checks.
- [x] `scan --explain` on `--diff` and `--replay`. Explanations currently
  attach only to the latest `data.results` snapshot.
- [ ] Align `patterns --within N --explain` when a historical match
  (`matched_on`) has ended (`current_state != state`) so matched status and
  rule checks describe the same snapshot.

## Data and product

- [ ] Attributable net income, weighted-average basic and diluted shares (open P0 in
  `FEEDBACK.md`). It blocks reliable EPS checks for fundamental screening.
  Probe each statement provider's raw field names before mapping: yfinance,
  EDGAR, FMP, Finnhub, Alpha Vantage.
- [ ] Point-in-time fundamentals so `scan` fundamental filters can run with `--as-of`,
  `--diff` and `--replay`. Current ratio rows have `fiscal_date` and no
  publication date, so those flags reject the filters.
- [ ] Historical universes for `scan --replay`, to remove survivorship bias from the
  fixed watchlist. Needs a membership source and as-of date rule.
- [ ] Historical `--exclude-earnings-days` for `--as-of`, `--diff` and `--replay`.
  The live calendar cannot be replayed today.
- [ ] Replay returns that include dividends, next-session execution, and cost on
  weight drift inside a held name. Current replay uses same-close prices,
  ignores dividends, and charges only membership turnover.
- [ ] Market-top evidence (index divergence, distribution, leader deterioration).
  `ftd` and `regime` already count distribution days. The remaining piece needs
  a chosen definition for index-versus-leader divergence and leader failure.

## Release

- [ ] Local `main` is ahead of `origin`. Nothing is pushed, tagged or published.
  Decide when to cut a release (only the user starts `/release`).
