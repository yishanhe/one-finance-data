# Technical analysis CLI guide

[Choose a command](#choosing-a-command) for screening, pattern evidence or market comparisons.

Use `ofclient chart SYMBOL` to render a daily chart or inspect its inputs.
Use `ofclient options-walls SYMBOL` to query option concentrations alone.
Both commands return JSON by default.

## Quick start

Install the optional renderer once with `pip install 'onefinance[charts]'`.
From a checkout, use `uv run --extra charts ofclient chart NVDA`.

```bash
ofclient chart NVDA
ofclient chart NVDA --stages --inspect | jq .data.stages
ofclient chart NVDA --intraday              # add a forming daily candle during regular hours
ofclient chart SOXL --output-dir ./charts    # SOXX prices and options
ofclient chart TQQQ --lang en --window 120   # QQQ with English labels
ofclient chart SOXX --compact                # 1800 × 1200, price and volume
ofclient chart NVDA --benchmark SPY --sector SOXX
ofclient chart SOXX --vwap-anchor low
ofclient chart NVDA --no-vwap
ofclient chart NVDA --oi-profile --max-pain --gamma-flip
ofclient chart NVDA --as-of 2026-12-18       # historical prices only
ofclient chart NVDA --inspect                # OHLCV, curves and anchors, no file
ofclient options-walls NVDA --expirations 6
```

The default command writes a timestamped 2000 × 1500 PNG to the working
directory. The JSON response includes the absolute path in `data.file`, the
settled date and close, latest averages, confirmed pivots, main swing, levels,
trendlines, wall coverage, layout decisions and warnings. `--inspect` includes
the displayed `bars` and aligned `averages` instead of `file` and `layout`.
Both inspection and `options-walls` work without Matplotlib. Charts use Chinese
labels when a supported font is installed (Noto Serif CJK SC preferred) and
fall back to English with a warning.

## Daily indicator series

```bash
ofclient indicators AAPL --range 1y --series ema10,ema50,macd,rsi14 \
  --cross ema10:ema50,macd_dif:macd_dea,rsi14:50 --window 60
ofclient indicators 7203.T,0700.HK --series rsi14 --cross rsi14:50
ofclient indicators AAPL,AMD --series kdj9,cci14,atr5,zscore75,roc1,mfi14,vwma20,pvo,bands \
  --seed sma --ddof 1 --vwma-price typical --window 5 --format csv
```

Use `--range` or ISO `--start` and `--end`. The default input starts 180
calendar days before the last completed session for each supported market.
A historical end date rolls back to the last completed local session. The input sets the starting
point for recursive calculations. Keep it fixed when comparing cutoffs.
`--window` trims output after calculation. JSON includes settings and events.
CSV and table show daily rows. No live quote is requested.

Select up to 48 output columns. Periods N range from 2 to 500. The moving
averages, ATR and ROC also accept 1. Each row includes the close.

| Selection | Definition |
|---|---|
| `maN`, `emaN`, `rsiN`, `cciN` | Simple and exponential close averages, Wilder RSI and typical-price CCI. CCI uses the snapshot's two-decimal values. |
| `rocN`, `zscoreN`, `bands` | N-session percentage change, trailing close z-score including today, and 20-bar Bollinger upper/lower bands at two standard deviations with width as a percent of the mean. Use `--ddof 0` (population, default) or `1` (sample). |
| `atrN` | Wilder ATR, `atrN_pct` (100 × ATR / close) and `atrN_pct_percentile`. The percentile is the percentage of the prior `--atr-lookback` readings at or below today's ATR percent. All 60 prior readings are required by default. |
| `macd` | `macd_dif` (fast EMA less slow EMA), `macd_dea` (signal), `macd_bar` (multiplier × difference). Defaults are `--macd 12,26,9 --signal-smoothing ema --histogram-multiplier 2`. Use `sma` for a simple signal or `1` for an undoubled histogram. |
| `kdj9` | Nine-bar close position in the high-low range, with 50 for a flat range. K and D start at 50 and each take a third of the new input (position then K). J is 3K − 2D. |
| `vwmaN`, `mfiN`, `pvo` | Volume-weighted close or `--vwma-price typical` (mean high, low and close), [MFI](https://chartschool.stockcharts.com/table-of-contents/technical-indicators-and-overlays/technical-indicators/money-flow-index-mfi) from signed typical-price flows, and [PVO](https://chartschool.stockcharts.com/table-of-contents/technical-indicators-and-overlays/technical-indicators/percentage-volume-oscillator-pvo) as 100 × (volume EMA12 / EMA26 − 1). |

`--seed first` initializes EMA and Wilder smoothing with the first input,
including the first gain/loss and true range. `--seed sma` initializes each
from a full period mean. The default MACD signal starts with the first EMA
difference and appears after the slow period. An SMA signal or SMA seed
needs slow + signal − 1 bars. Check `warmup_bars` per column. Null values
have a reason in `rows[].missing`. Zero or missing volume restarts only the
volume calculations. A flat money flow or zero-variance z-score is undefined.

The series uses provider OHLC and volume, with `close` as the price input.
Inspect `metadata.split_adjusted` and `metadata.missing_sessions`. An unsafe
split drops earlier history. A known session gap or change in split basis
restarts calculations and sets `reset`. A short listing can return fewer
rows than requested with `window_short` and partial quality.

`metadata.session_calendar` identifies the schedule used to check continuity.
US listings retain the 16:00 Eastern settlement rule. For foreign Yahoo
listings, the returned symbol, venue and exchange timezone must agree on
every bar. Supported suffixes and calendars are `.T` (XTKS), `.HK` (XHKG),
`.SS` (XSHG), `.L` (XLON), `.TO` (XTSE), `.DE` (XETR), `.AX` (XASX),
`.KS` (XKRX), `.PA` (XPAR) and `.TW` (XTAI). Each uses the local
[exchange calendar](https://github.com/gerrymanoim/exchange_calendars)
including holidays and early closes. The `closing_buffer_minutes` field
shows the additional wait after the regular close for scheduled auctions
or closing extensions. It is 10 minutes in Hong Kong, London, Toronto,
Frankfurt and Paris, 11 minutes in Sydney and zero elsewhere in this set.
This check cannot confirm an unscheduled halt or a delayed vendor update.

When the listing or date range cannot be verified, `session_calendar` and
`missing_sessions` are null. The series retains values from available bars,
omits crossings and reports `unknown_calendar` for divergence checks. An
empty crossing list in this case gives no evidence about a signal.

`extrema` counts valid displayed observations and dates the earliest tied
minimum and maximum. Supply up to 16 `--cross` pairs. Compare selected
columns or `close` against each other or a finite threshold. Crossing above
requires a previous value at or below the reference and a current value
strictly above it. Crossing below reverses the inequalities. The first
displayed day can use the prior input bar. A reset breaks the comparison.

`divergences` checks MACD DIF, MACD histogram and each selected RSI separately.
It uses the last two confirmed highs and lows in the latest continuous input
run, even when the display window is shorter. A pivot is a strict extreme
with `--pivot-width` bars on each side (default 3). Outside bars that qualify
as both a high and a low are ignored. Each price pivot pairs with the closest
same-side oscillator pivot on that day or up to one width earlier. A higher
high with a lower oscillator high is bearish. A lower low with a higher
oscillator low is bullish. Missing pairs give `insufficient_data`.
For historical decisions use `confirmed_on`, when both pivots were knowable.

## Inspect a result

The examples below use `jq` to select JSON fields. Check `data.warnings` for
omitted overlays and `data.layout.hidden_labels` for labels hidden to avoid
collisions. With `--inspect`, the command still fetches option chains and
comparison prices unless you use `--no-walls` and `--compact`, respectively.

```bash
ofclient chart NVDA -o ./charts | jq '.data | {file, as_of, close, warnings}'
ofclient chart SOXL --inspect --no-walls --compact |
  jq '.data | {requested_symbol, symbol, swing, pivots, trendlines}'
ofclient chart SOXX --intraday --inspect |
  jq '.data | {as_of, close, observed: .summary.volume, rvol: .summary.rvol20, intraday, warnings}'
```

## Intraday volume and uncertainty

`--intraday` includes today's unfinished daily candle during the regular US
session. The candle counts toward `--window`. The time in ET is the fetch
time of a fresh daily OHLCV snapshot, which may be delayed. The price in
`close` is provisional. The JSON marks the session in `metadata.unsettled_bars`
and sets `metadata.stale` to `true` and `metadata.data_quality` to `partial`.
Outside regular hours or without a usable snapshot, the command returns
the settled chart with a warning and
`data.intraday: null`. Historical `--as-of` and `--intraday` are mutually exclusive.

The solid bar shows cumulative volume. Gold hatching above it represents the
projected remaining volume. A horizontal cap and an estimate badge mark the
estimated full-day total. When an 80% prediction interval is available,
white caps on the last bar mark the lower and upper estimates in shares.
A snapshot with fewer than five minutes of trading or no positive volume
has no forecast.

| JSON field | What it measures |
|---|---|
| `data.summary.volume` | Shares already traded |
| `data.summary.rvol20` | Observed volume divided by the prior 20-session average |
| `data.intraday.estimated_volume` | Projected full-day shares, including observed volume |
| `data.intraday.estimated_rvol20` | Projected full-day volume divided by the same average |
| `data.intraday.volume_interval_80` | Lower and upper bounds in shares, or `null` when unavailable |

### Forecast methods

- After one hour of a normal US session, `remaining_pace` adds predicted
  remaining shares to observed volume. A per-symbol log ridge regression
  uses cumulative volume and the last 12 closed five-minute bars. Inputs and
  the remaining-volume target are normalized by each day's preceding 20-day
  median daily volume. The model fits 60 usable prior sessions at the same
  time of day. Historical intrahour volumes are interpolated from hourly
  bars, with a 30-minute final bucket. The first hour boundary uses just
  one feature. Incomplete historical profiles, nonpositive buckets and
  intraday sums above the final daily volume are excluded. Yahoo volumes
  before splits are converted to the daily series' share basis.
- The **80% prediction interval** multiplies the forecast by the 10th and
  90th percentiles of actual-to-predicted volume ratios from up to 60 prior
  walk-forward predictions. Each fit uses only earlier sessions. The
  bounds never fall below observed volume. At least 20 calibration errors
  are needed. Historical coverage does not guarantee future coverage.
- During the first hour, on shorter sessions or when inputs are insufficient,
  `median_5m` divides observed volume by the median fraction traded by now
  across the previous 20 sessions. Only complete profiles of the same length
  qualify. With fewer than five usable profiles, `linear` uses elapsed trading
  time to the XNYS closing bell. Fallback estimates omit the interval.

`data.intraday` reports `fetched_at`, `session_close`, `estimated_volume`,
`method`, `sample_sessions`, `volume_fraction` (fallback methods only),
`recent_volume_60m`, `calibration_sessions` and `volume_interval_80`
([lower, upper] in shares or null). The estimate can be unreliable around
unusual activity or feed delays.

The gold badge shows projected RVOL. The header shows observed RVOL.
Both use full days for the baseline. Missing or zero volume in the baseline
suppresses both ratios. Without a projection, estimated RVOL is null.

The estimate never enters the OHLCV series, AVWAP, actual RVOL or volume MA.
The chart suppresses volume and VCP badges on a partial day. Pivots, trend
breaks and relative strength use completed sessions only. Moving averages,
price distances and option wall selection use the latest available price.

## Reading the chart

The header shows the last displayed OHLC, daily change, volume, RVOL, distance
to EMA9 and Wilder ATR14 as a percentage of close. Horizontal levels on the
left include signed distances to the close. On the right, dashed arrows
connect horizontal captions, status and anchor dates to the solid trendlines.
The arrows' actual session indices and prices are in `layout.trend_labels`.
Prices and contract counts for nearby levels stay distinct when labels merge.

- The pink diamond marks the start of anchored VWAP, by default the later
  endpoint of the confirmed main swing. This is a **daily estimate** using
  cumulative (high + low + close) / 3 weighted by volume from the anchor
  through each session. It cannot reproduce trade-by-trade intraday VWAP.
  Select `--vwap-anchor high`, `low`, `start` (window start), `swing` (default)
  or a displayed session date. `--no-vwap` hides the line. A date outside the
  displayed sessions returns `INVALID_ARGUMENT`. A missing swing or missing
  volume from the anchor onward omits the estimate with a warning.
  The result includes `indicators.avwap`, `summary.avwap` and the aligned
  series under `averages.avwap` in inspection mode.
- `--stages` adds a strip below price in both layouts. Each bar uses the
  latest completed US trading week, including holiday-shortened weeks.
  A provisional candle carries the last settled stage. Extra history supplies
  up to 260 weeks without changing daily indicator warm-up. Stage codes are
  strings, with 1 basing, 2 advancing, 3 topping, 4 declining, 0 transitional
  and `unknown` for fewer than 35 weeks. The strip hides the daily MA badge.
  `data.stages.segments` gives stage, phase, inclusive start/end dates and
  zero-based first_index/last_index within the displayed bars.
  `transitions` gives date, index, from_stage and to_stage for each dashed
  marker, including changes at the left edge if the prior stage is known.
  First available readings after unknown history have no marker.
- `summary` includes a simple MA stage heuristic. If MA50 exceeds MA200, stage
  2 requires a close above MA50 and a rising MA200 over 20 sessions, otherwise
  the tag is 3. If MA50 is at or below MA200, stage 4 requires a close below
  MA50 and a falling MA200, otherwise the tag is 1. The separate alignment
  badge compares EMA9, EMA21, EMA50 and MA200. A VCP badge uses the same
  default contraction rules as `ofclient vcp`. These are descriptive rules.
- `volume` contains a trailing 20-session mean including each bar. RVOL
  divides each bar's volume by the preceding 20 sessions, excluding that bar.
  Missing or zero inputs suppress the ratio. Bars below 0.5× are muted,
  1.5× or more are bright, 2× are blue and 3× are purple. Up to four
  separated spikes receive labels when space permits. The price/volume badge
  uses 0.8× and 1.5× thresholds for light and heavy volume.
- `relative_strength` divides closes on matching trading dates and rebases
  each ratio to 100 at the start of the display window. RS20 is the percentage
  change in that ratio over 20 sessions. The default market benchmark is SPY.
  Selected tickers also have a comparison ETF, including SOXX for NVDA
  and XLK for SOXX. Override these with `--benchmark` and `--sector`.
  Missing comparisons are omitted with warnings. `--compact` skips these
  requests and hides the extra panel, MA200 and secondary walls.

## Swing, levels and trendlines

- Show the last 90 completed NYSE sessions by default (`--window` accepts
  20–250). Compute EMA9/21/50 locally from the first close in the full fetch
  using alpha 2/(span+1), and MA20/MA200 as simple averages. Fetch at least 400
  calendar days, extending the lookback to 2 × window + 300 days when longer.
  Suppress values until their span is available. Exclude the open session by default.
  A missing expected close, interior gap, unsettled bar or unsafe split
  returns `INSUFFICIENT_DATA`.
- A high or low must be a strict extreme across three sessions on each side.
  The main swing is the largest absolute move between opposite confirmed
  pivots enclosing the intervening range. Ties favor the later endpoint.
  Retracements measure 38.2%, 50% and 61.8% back from the endpoint toward
  the start. Anchor indices count displayed sessions from zero.
- Group prior lows below and highs above the close within 30% of the median
  daily high-low range. Keep the nearest group on each side and one more
  by touch count, then distance. Each price comes from the latest group member.
- Anchor descending resistance and rising support at the main high and low.
  Candidates must be at least five sessions apart with a price change above
  the grouping tolerance. Allow intervening closes up to 0.2 ATR14 through
  the line in windows of 20 or more bars. Prefer endpoints in the main leg,
  then reversals of at least 3 ATR from the prior ten sessions within the
  leg, then the earliest qualifying pivot. Rising channels use a parallel
  through an intervening high that contains the intervening closes.
  Check the last two confirmed lows within 25 sessions for a distinct rising
  rebound line. Duplicate lines are drawn once. The first close through
  a line after the second anchor sets `broken_on`. Its extension fades
  through the latest bar. `beyond_now` reports the current side.
  Override an individual line with `--ascending DATE DATE`,
  `--descending DATE DATE` or `--rebound DATE DATE`. Use ordered ISO dates
  from the displayed confirmed pivots. Overrides bypass noise filters and
  retain direction and date checks.

To reproduce a set of anchors, keep the same symbol, window and cutoff
for both inspection and rendering. For example, these SOXX dates select
two falling highs and two pairs of rising lows.

```bash
ofclient chart SOXX --as-of 2026-12-29 --inspect | jq '.data.pivots'
ofclient chart SOXX --as-of 2026-12-29 \
  --descending 2026-10-02 2026-11-11 \
  --ascending 2026-11-25 2026-12-15 \
  --rebound 2026-12-15 2026-12-22
```

## Option walls

```bash
ofclient options-walls NVDA --expirations 6 |
  jq '.data | {status, as_of, close, call, put, secondary_call, secondary_put, warning}'
ofclient chart NVDA --no-oi-profile --max-pain --gamma-flip
```

- Aggregate positive call and put open interest separately by strike across
  the nearest six active expirations (`--expirations` accepts 1–24).
  Use the largest and second-largest call OI strictly above and put OI
  strictly below the reference price. Ties favor the nearer strike. Each
  wall has a `strike` and an `oi` count in contracts. Charts use the last
  displayed price, including a provisional price with `--intraday`. The
  standalone command always uses the latest completed close.
  `--as-of` and `--no-walls` skip current options. The standalone
  `options-walls` command uses the literal symbol supplied.
- The right OI profile mirrors puts on the left and calls on the right
  at their strikes, using a common scale over the visible price range.
  `walls.profile` contains all included strikes as [strike, call OI, put OI].
  Use `--no-oi-profile` to hide it or `--oi-profile` to enable it in compact
  mode. Optional `--max-pain` uses the nearest expiry. `--gamma-flip` estimates
  the nearest zero crossing from IV with the existing Black-Scholes model
  (4% rate, excluding same-day expirations). Both reuse the same chains.

Check `data.walls.status` on charts or `data.status` on standalone queries.
`ok` means both primary walls are present. `missing_side` retains the
available side. `unavailable`, `incomplete` and `unreliable` suppress the
walls. Inspect `warning`, `expirations` and `failed` for details.
`--no-walls` sets the chart status to `disabled`.

## Chart symbols and plan overlays

Chart proxies apply to candles, levels, option chains and any supplied plan.
Built-in mappings cover SOXL/SOXS → SOXX, TQQQ/SQQQ/QLD/QID/PSQ → QQQ,
SPXL/SPXS/UPRO/SPXU/SH/SSO/SDS → SPY, TNA/TZA → IWM,
NVDL/NVDU/NVD → NVDA and TSLL/TSLQ/TSLS → TSLA. Other symbols pass
through unchanged. Use `--underlying SYMBOL` to specify another proxy.
The JSON reports both `requested_symbol` and the chart `symbol`.

Optional plan overlays use caller-supplied prices in chart-symbol units.
Pass `--entry LOW HIGH` for a shaded band, `--stop PRICE` for a stop
and `--target PRICE` up to five times. The chart never generates orders
or chooses a trading plan.

```bash
# All prices in this example refer to SOXX, the proxy for SOXL.
ofclient chart SOXL --entry 130 135 --stop 125 --target 145 --target 155
```

## Reproduce the volume study from a checkout

```bash
uv run python scripts/backtest_volume.py --out /tmp/volume-study
uv run python scripts/backtest_volume.py --validation --out /tmp/volume-validation
```

The default study compares candidate estimators on SOXX and NVDA. The
validation run uses hourly data for SPY, QQQ, AAPL and MSFT. Each run writes
the input bars as JSONL plus `predictions.csv`, `metrics.csv` and
`price_fit.csv`. To reuse the saved bars, pass `--replay DIR` and the
original `--end YYYY-MM-DD` with the same choice of `--validation`.
The study approximates cumulative volume from historical intraday bars.
It does not measure live feed delays or validate the chart's 80% interval.

## Check outcomes after a weekly stage change

Use the same cutoff as the stage strip to examine confirmed changes.

```bash
ofclient chart AAPL --stages --as-of 2026-06-30 --inspect | jq .data.stages
ofclient stage AAPL --stats --as-of 2026-06-30 | jq .data.results.AAPL.transition_stats
```

The chart window counts daily bars. The stats window counts completed weeks
(default 225, override with `--within`). Use `--to-stage 2` for entries into
Stage 2. Check `by_pair["0->2"].horizons["13"].samples` for the number of
transitional-to-advancing changes with 13 full follow-up weeks. Recent
changes count toward `count` even when their follow-up is incomplete.

To compare those changes with QQQ instead of the default SPY, run

```bash
ofclient stage AAPL --stats --to-stage 2 --benchmark QQQ | jq '.data.results.AAPL.transition_stats.horizons["13"].relative'
```

Compare `relative.samples` with the horizon's absolute `samples`.
Only dates available for both symbols count toward the mean excess
return in percentage points and the percentage of strict wins. Missing
benchmark history leaves absolute returns available.

## Combine chart stages and patterns

```bash
ofclient patterns NVDA AMD --include vcp --stage 2 --matched-only
ofclient patterns AAPL --include breakout --within 252 --by-stage --benchmark QQQ
```

The first scan selects tickers in confirmed Stage 2 at the cutoff. The
second groups historical signals by the stage visible on each signal date.
For 20-bar performance relative to QQQ, inspect
`data.patterns.breakout.stats.by_stage["2"].event_horizons["20"].relative`.
Stage scans measure weeks. Pattern scans measure daily bars by default,
or completed weeks with `--timeframe weekly`.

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
mortgage rates) carries unit, frequency, seasonal adjustment, source
agency and licensing per series. Search matches by name, alias, key or
code and surfaces ambiguous matches; nothing is auto-picked, and an
ambiguous name passed to `get_macro_series` is rejected with its
candidates. Any other FRED code can be fetched directly, with metadata
and licensing unknown. ISM survey data is not on FRED for licensing
reasons and is listed as unavailable, not approximated. Federal-source
series are public domain with attribution; copyrighted-source series
(Michigan sentiment, Freddie Mac mortgage rates) are flagged.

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

## Use the same daily analysis outside the CLI

```python
from onefinance import OneFinanceClient

with OneFinanceClient() as client:
    events = client.get_ftd("SPY", first_day=4, last_day=10)
    setup = client.get_vcp("NVDA", pivot_basis="range")
    metrics = client.get_structure("NVDA", benchmark="QQQ")
    print(events["data"]["events"], setup["data"]["state"], metrics["metadata"])
```

AsyncOneFinanceClient accepts the same calls with await. Read-only MCP tools
use the same names and keyword arguments. Look up python_method and mcp_tool
in the capabilities entries for structure, ftd, vcp, patterns and stage.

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

## Historical listing checks

A chart may label years of history with one ticker. Use the same intervals
as `scan --membership` to compare that label with each session. For example,
[Meta announced the switch from FB to META](https://investor.atmeta.com/investor-news/press-release-details/2022/Meta-Platforms-Inc.-to-Change-Ticker-Symbol-to-META-on-June-9/default.aspx)
on May 31, 2022, effective June 9. This sample covers three sessions.

```json
{
  "source": "Meta ticker announcement, 2022-05-31",
  "coverage_start": "2022-06-08", "coverage_end": "2022-06-10",
  "intervals": [
    {"issuer_id":"meta","symbol":"FB","exchange":"NASDAQ",
     "effective_from":"2022-06-08","known_from":"2022-05-31",
     "effective_to":"2022-06-09","known_to":"2022-05-31","exit_reason":"ticker_change"},
    {"issuer_id":"meta","symbol":"META","exchange":"NASDAQ",
     "effective_from":"2022-06-09","known_from":"2022-05-31"}
  ]
}
```

Save this as `history.json` and run
`ofclient price META --start 2022-06-08 --end 2022-06-10 --membership history.json`.
Pass the JSON object as `membership` to Python or Async `get_price_series`
or MCP `get_price_history`. Daily and intraday pages keep the original
`provider_symbol`, `exchange` and prices. No extra price feeds are called.

- Each record adds `issuer_id`, `listed_symbol`, `listed_exchange` and
  `listing_status`. Inspect `metadata.listing_history.by_session` for dates,
  sources and issues. Review `conflicting_sessions` and `unverified_sessions`
  before computing returns. Either makes the series partial. Daily strict
  mode rejects either condition.
- A `match` means the chart labels agree with the evidence you provided.
  A `conflict` flags a different ticker, venue or contradictory evidence.
  Missing or late evidence yields `unverified`. A reported Nasdaq tier
  such as NMS confirms NASDAQ. A general NASDAQ label cannot confirm NMS.
- Use one issuer per ticker. To check a transfer with an unchanged ticker,
  use `exchange_change` and consecutive intervals with both exchange codes.
  For a ticker change, a documented successor exchange can supply the
  venue once settlement has occurred and the terms are known.
- This check is retrospective. The requested ticker identifies the issuer
  using intervals disclosed and effective by the query end. Each session
  requires a disclosed interval covering that day. The effective end date
  is exclusive. This does not establish when chart labels were revised.

## Intraday prices

```bash
ofclient price AAPL --interval 15m --range 5d --limit 26
ofclient price NVDA --interval 1h --range 1m --provider twelve_data
ofclient price AAPL,MSFT --interval 15m --range 1d --format csv
```

Use `--interval 15m` or `1h` for US regular hours. Yahoo is the default.
Use `--provider twelve_data` for an independent feed. Both use split-adjusted
prices. Volume stays as reported. A feed can revise historical bars or use
a different volume basis. No other feed fills gaps. Adjustment, cross-check
and strict comparison flags apply only to daily prices.

- Dates include both endpoints in New York. The default start is 30 calendar
  days before the end, which defaults to today. Use explicit dates to keep a
  range fixed across requests. The `1d` and `5d` ranges select the last one
  or five completed sessions. Use today's date explicitly for a live session.
- Each page selects the latest scheduled starts before the optional
  `--before` timestamp, which must include a UTC offset. `--limit` counts
  scheduled bars, including gaps, from 1 to 1000 (default 200). Output is
  chronological within each page. Send the same dates, interval and provider
  with `metadata.next_before` as `--before` until the cursor is null. A page
  can be empty while older data remains. Batch metadata is per symbol.
- `timestamp` is the UTC start. `date` is the local trading date. The last
  `end_utc` follows the actual XNYS close, including early closes. A normal
  session has 26 quarter-hour starts or seven hourly starts. The last hourly
  bar covers 30 minutes. Neither premarket nor after-hours bars are included.
- `complete_at_fetch` means that the scheduled end had passed at fetch time.
  This cannot guarantee that all trades have arrived. For the same provider,
  symbol, interval and start, a changed `revision` indicates changed bar
  content. This fingerprint excludes fetch time. Save previous observations
  to compare revisions and use `--no-cache` for a fresh observation.
- Compare `metadata.bars` with `expected_bars`. Check `page_start_utc`,
  `page_end_utc`, `missing_starts_utc` and `provisional_starts_utc`. Coverage
  counts scheduled starts through now. Missing bars stay missing.
  `truncation_reasons` can include `page_limit` or `provider_history_limit`.
  Yahoo checks the requested midnight against rolling 60-day (15m) and
  730-day (1h) limits. `history_start` gives the earliest full date requested
  under this policy. Twelve Data access depends on the subscription and
  has no assumed floor. A historical page does not reconstruct an earlier
  version of the feed.

```python
from onefinance.core.client import OneFinanceClient

with OneFinanceClient() as client:
    query = dict(symbol="AAPL", start="2026-11-25", end="2026-11-27", interval="1h", limit=4)
    page = client.get_price_series(**query)
    while True:
        print(page.metadata["missing_starts_utc"], page.records())
        if not (cursor := page.metadata["next_before"]):
            break
        page = client.get_price_series(**query, before=cursor)
```

Use the same arguments with Async `get_price_series` or MCP
`get_price_history`. In Python and Async, `get_price_series` supplies metadata and
`series_to_df` indexes intraday records by UTC start. The low-level Python
`get_price_history` continues to return provider bars without pagination.

## Comparing daily prices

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

### Earnings review inputs

`ofclient earnings-review MSFT` shows the latest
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

## Segment results

```bash
ofclient filing-tables AAPL --scope segments --filings 2
ofclient filing-tables MSFT --scope segments --form 10-Q --query geography
ofclient filing-tables DIS --scope segments --query revenue --limit 1
ofclient filing-tables NVDA --scope segments --query operating_income
```

Each `segments` group covers one accession, table, business or geographic
axis, metric, currency and exact date range. The query matches an axis,
metric or member and returns the entire group for reconciliation. Offset
and limit count groups. To inspect an amount, use its accession and
zero-based table, row and column with the default tables scope.

- Amounts use base currency units after applying the tagged sign and scale.
  Supported metrics include revenue, revenue net of interest, operating
  income and net income. Geography and reportable business segments are
  separate even when both use geographic names.
- `mix_pct` divides by a positive consolidated amount. Gross sales can
  include intersegment sales. `growth_pct` uses a positive prior-year base
  for the same member, measure, consolidation basis and currency within
  that filing. Both period boundaries must be about a year apart and
  durations must agree within seven days. Compare accessions to inspect
  recasts. When the same member values, consolidation bases, axis, tag,
  currency and dates appear again within a filing, `duplicate_of_table`
  points to the first table (including table 0). Count the breakdown once.
  The link can point outside the current page.
- `residual` is the consolidated amount less the member sum and signed
  adjustments. A combined elimination and reconciliation line takes
  precedence over its components. A standalone same-tag reconciliation
  requires its matching total. Conflicting values or missing totals can
  leave `reconciled` null. Inspect any nonzero residual before use.
- NVDA also reports operating costs in a separate pretax reconciliation.
  `segment_subtotal` cites the opening subtotal when it equals the member
  sum and exactly one complete schedule matches the period and currency.
  The three `adjustments` cite stock compensation, unallocated operating
  expenses and acquisition-related costs. Compare the signed `value` with
  the displayed cell (`displayed`) and scaled XBRL amount (`tagged_value`).
  The subtotal is a cross-check. Do not add it to the members. Interest
  and other nonoperating lines stay outside operating income.
- Coverage is partial. Extraction uses visible inline US GAAP facts with
  dated monetary contexts. Product breakdowns, cross-tab intersections,
  unsupported tags and untagged cells can be absent. An empty page does
  not establish that the issuer has only one segment.

## Operating metrics

```bash
ofclient filing-tables CRWD --scope metrics --query arr
ofclient filing-tables MSFT --scope metrics --query rpo --fields metrics.0.narrative_values
ofclient filing-tables SNOW --scope metrics --query rpo --fields metrics.0.narrative_values
ofclient filing-tables ORCL --scope metrics --query rpo --form 10-Q
ofclient filing-tables PNC --scope metrics --query net_interest_margin
```

Use `get_filing_tables` with `scope="metrics"` in Python, Async or MCP.
The optional query selects one key from `capabilities` under `metric_keys`.

| Coverage | Keys |
| --- | --- |
| Subscriptions and orders | `arr`, `retention`, `rpo`, `backlog` |
| Retail | `comparable_sales`, `merchandise_volume` |
| Banking | `net_interest_margin`, `net_interest_yield`, `net_charge_off_rate`, `nonperforming_loans` |
| Activity | `payment_volume`, `transaction_volume`, `deliveries` |

Each `metrics` group belongs to one accession and key. Paging counts groups.
A key identifies a topic. For example, the loan group can contain a balance,
a ratio and a subset of loans. Inspect the row label, section, title, notes,
column headers and unit labels. The same disclosure can appear in several
tables. Check the zero-based coordinates with the default tables scope.

`metadata.amount_basis=as_displayed` means a table in thousands retains that
scale and a percentage of 115% has amount 115. A marker records an explicit
currency symbol, percent sign or basis point label when detected. Never
infer a unit from a missing marker. Rows without usable year headers or
amounts can be absent. Table coverage is partial.

`narrative_values` holds explicit dated observations in the filing text.
Read `amount` with `unit`, `as_of`, `subject`, `scope` and `approximate`.
For example, a displayed $5.3 billion gives amount 5.3 and unit `$ billion`.
The dollar sign is preserved without inferring a currency code. Signed
`yoy_change_pct` is separate from the level. A value of −8 means an 8%
year-over-year decline. Use `text[start:end]` on the original filing text
to verify the cited passage.

Remaining performance obligations (RPO) can have company, commercial and
current balances. These can overlap. Never add them together. Each
`expected_recognition` entry gives the issuer's forecast percentage and
time window. A shared forecast requires explicit wording covering both
scopes. The parser leaves the remainder unallocated.

For RPO, ARR and backlog, check these links within each filing and metric.

- `duplicate_of` gives the zero-based index of the first narrative balance
  with the same date, scope, unit and amount. Count the balance once. Read
  each citation for forecasts and changes, even on repeated balances.
- `table_match` gives the table, row and column of a single more precise
  dollar amount consistent with the rounding of `reported_number`. For
  example, $9,771.5 million rounds to $9.8 billion. The row must identify
  the measure, scope and scale, with a full date in the column header.
  Ambiguous matches and exact half increments leave the link null.
- Two amounts can share a month and day when the issuer supplies two
  years and explicitly pairs them with “respectively”. Both observations
  cite the same sentence. Otherwise inspect the original passage.

`passages` offers up to three definition candidates and three nearby numeric
mentions with half-open offsets in filing text. Check `passage_matches` for
the count before limiting. These excerpts can contain estimates, changes in
definition or unrelated numbers. A text-only hit supplies no verified table
value. Ambiguous subjects, missing units and undated amounts can appear
here without a structured observation. Use the text scope for a wider review.
The table filter is unavailable
in metrics mode.

## Debt schedules

```bash
ofclient filing-tables AAPL --scope debt --shock-bps 150
ofclient filing-tables DIS --scope debt --fields debt.0.maturities
ofclient filing-tables PEP --scope debt --fields debt.0.foreign_face_amounts
ofclient filing-tables DIS --scope debt --fields debt.0.swap_exposures
ofclient filing-tables CMG --scope debt --fields debt.0.covenant_tests
ofclient filing-tables ANT --scope debt --form 10-Q,10-K,424B4 --filings 3
```

Use `get_filing_tables` with `scope="debt"` in Python, Async or MCP.
Offset and limit count filings. Omit the query and table filters.
Join each `debt` entry to `filings` by accession for the document URL and
filing date. Each entry uses one filing. A superseding filing can revise
prior figures. The scope is always partial. Check `issues`, dates, fact IDs,
contexts, table coordinates and dimensions before comparing figures.

- `maturities` uses consolidated USD amounts for the next twelve months,
  years two to five and thereafter. Check the filing's fiscal year labels.
  Only six unambiguous principal amounts yield `scheduled_principal`.
  `principal_residual` is the same-table reported total less that sum.
  `implied_interest` requires principal and combined payments for the same
  bucket in one table. Missing buckets stay unknown.
- `balances` shows reported cash, debt and credit amounts. Cash coverage
  divides cash and equivalents by next-twelve-month principal. It excludes
  unused facilities. `facilities` keeps dimensional facts separate because
  credit can back commercial paper and facilities can overlap.
  `gross_exposure` verifies each dimensional facility on its own terms
  (limit less used less unused is the `residual`; `status` is `verified`,
  `mismatch`, `incomplete` or `conflict`). Totals combine facilities only
  when their dimension sets do not overlap and every component is present;
  overlapping facilities stay separate with null totals and
  `overlapping_facilities_not_combined` in `issues`.
- `reset_reconciliation` cites contract and hedge reset schedules, floors
  and caps from filing sentences. One contract schedule reconciles against
  one hedge schedule field by field (benchmark, reset frequency, floor,
  cap); a field compares only when both sides state it. `status` is
  `matched`, `mismatch` with named `mismatches`, `incomplete` when a side
  is missing or ambiguous, or `unknown` with no cited terms. Shock
  scenarios still exclude reset timing, floors and caps.
- `flows` selects the longest current period per measure. Operating interest
  coverage divides operating income by the magnitude of nonoperating
  interest expense or, when absent, interest expense. Both intervals must
  match. Check signed expense rows and distinguish actual cash interest
  paid from interest expense and future payments.
- `face_amounts` may include original issuance amounts. They can differ
  from remaining principal and instrument carrying values. Rates are in
  percent. Rate ranges retain their endpoints. A stated coupon alone does
  not establish the reset terms. `rate_mix` groups explicitly fixed,
  floating and unclassified carrying amounts by table. Avoid summing tables.
- `foreign_face_amounts` keeps each non-USD face value in its own currency.
  A dollar equivalent requires a single foreign face and a tagged USD
  equivalent in the same row and context. `implied_usd_per_unit` divides
  that equivalent by positive face value. No market FX rate is substituted.
  These observations stay separate from the USD schedule and ratios.
- `swap_exposures` matches an interest rate swap notional and a borrowing
  in the same row and XBRL context. Read the pay direction from the column
  heading. Never add dimensional, parent and consolidated scopes together.
  `floating_face_after_swap` requires outstanding USD face value, a known
  contractual rate type and both legs of a single matching swap. For
  fixed-rate debt that pays floating and receives fixed, it equals the
  swap notional. For floating debt that pays fixed and receives floating,
  it equals principal less notional. Cross-currency swaps, carrying values
  and notionals greater than principal leave this field unknown.
- `shock_bps` defaults to +100 and accepts finite changes from −10,000 to
  +10,000 basis points. The annual refinancing change assumes all principal
  in that bucket rolls at the new spread for a full year. The floating
  proxy uses explicitly floating carrying amounts. Each change equals
  the respective amount times the shock divided by 10,000. These scenarios
  can overlap. They exclude hedges, caps, floors and reset timing.
- In a prospectus, `convertible_note_offering` compares actual and pro
  forma carrying amounts in the same dated dollar table. The change can
  include multiple assumptions. It does not establish a principal repayment.
  `pro_forma_conversion_shares` requires an explicit conversion row and
  outstanding common stock class. For subsequent reported balances inspect
  a later periodic filing separately.
- `covenant_tests` cites leverage and coverage limits expressed as multiples.
  Each entry includes the sentence, its half-open character interval and
  the comparison operator. A limit can appear in more than one disclosure.
  `actual_x` requires a unique issuer-reported test under the credit
  agreement in the same sentence, with the same metric name and the
  filing's period-end date. Conditional terms and ambiguous comparisons
  leave `headroom_x` unknown. Read `exclusion` for the reason.
  For a maximum, headroom equals the limit less the reported ratio.
  For a minimum, subtract the limit from the reported ratio. At zero,
  strict `<` and `>` tests still exclude equality. This measures distance
  to one limit. Check the full agreement for exceptions and other tests.
- `covenant_schedule` matches cited limits across separate tables and
  paragraphs by metric, agreement and facility, using heading context for
  table rows, and records each effective range. Identical limits repeated
  in a table and a paragraph appear once. An entry is `applicable` only
  when it is the single threshold covering the period end for its metric,
  agreement and facility. Waivers and acquisition step-ups are tested
  before selection: a waiver covering the period end
  (`waiver_in_effect`) or a step-up whose acquisition and window cannot be
  verified (`step_up_unverified`) leaves no applicable threshold and blocks
  headroom; an expired waiver or a step-up window that ended before the
  period end does not. Conflicting covering thresholds are
  `ambiguous_schedule`, and a schedule threshold that differs from the
  tested limit is `schedule_threshold_mismatch`.
- `passages` returns up to three excerpts per topic with half-open character
  offsets, including revolvers, covenants and conversion terms. Check the
  primary text for applicable dates, thresholds and exclusions before
  assessing compliance.

## Form 4 activity

```bash
ofclient insiders AAPL --activity --since 2026-10-01 --until 2026-12-30 --as-of 2026-12-31 --filings 20
ofclient insiders AAPL --activity --codes P,S --offset 0 --limit 10
ofclient insiders AAPL --activity --as-of 2022-08-22 --filings 2 --max-archives 8
```

Use `get_insider_activity` from Python, Async or MCP. The default CLI and
`get_insider_trades` retain their provider-based list. Activity searches
EDGAR submissions for the issuer CIK, paging older archive files (bounded by
`--max-archives`, default 8, at most 50) when the recent window cannot fill
the filing budget or reach `--since`. `--as-of` is the stable cutoff for that
paging: filings accepted after it never enter, so repeating a query with the
same `--as-of` returns the same window. The issuer CIK can include other
share classes. Check the reported security and symbol. Each row links to a
raw XML table by accession, `derivative` and zero-based `row`.
`coverage` (mirrored in `metadata.submissions_coverage`) reports the searched
scope and `unsearched_ranges` with reasons such as `target_satisfied` (older
filings beyond the budget) or `archive_fetch_failed`; an unsatisfied coverage
request leaves `net_usd` unknown.

- `--as-of` requires a known acceptance time and limits the filing date,
  acceptance and transaction through the end of the New York date, including
  after-hours filings. `--filings` examines the latest 1–50 eligible filings
  (default 10). `--since` and `--until` bound trade dates inclusively.
  A late filing can disclose an earlier trade. Inspect `more_filings`,
  `scanned` and `coverage.unsearched_ranges` even for an empty result.
  History is complete only when `metadata.history_complete` is true.
- A [Form 4/A correction](https://www.sec.gov/files/form4.pdf) can cover
  individual lines. The client requires the original filing date, issuer,
  owners, acceptance order, explicit correction text and a unique match for
  every revised line. `replaces` links to the original XML row and
  `correction_note` gives the explanation. Other original lines remain.
  Missing originals, ambiguous matches and unsupported changes appear in
  `unresolved_amendments`. When the original falls outside the sample, the
  client pages older filings by the original submission date through the
  archives (still under the `--as-of` cutoff) and lists fetched originals in
  `paged_originals`; those do not consume the filing budget. Originals and
  amendments inside the sample both use the filing budget.
- `ownership_snapshot` gives the latest reported post-trade balance per
  owner set, security and ownership nature, checked against revision status:
  `revised` when a matched 4/A line feeds it, `unresolved_amendment` when an
  unmatched 4/A covers the same owners and security, otherwise `as_filed`.
  `chain_status` reconciles consecutive `shares_after` values against the
  signed share counts (`consistent`, `gap` with `discrepancy_shares`, or
  `unverified`); a gap can also mean intervening filings outside the sample.
  `cross_checked` requires a known balance, no unresolved amendment and a
  consistent chain. An unknown balance stays null, never zero.
- Code and date filters precede aggregation and paging. Follow `next_offset`
  with unchanged filters (default 30 rows, maximum 200). The feed can change
  between requests. Counts and net cover the full filtered sample.
- Per [SEC Form 4 instruction 8](https://www.sec.gov/files/form4.pdf),
  P and S include private trades. `venue_mentions` records phrases in linked
  footnotes. The 10b5-1 checkbox applies to the filing and may cover only
  some rows. `plan_footnotes` lists linked IDs with affirmative transaction
  language. `plan_transactions` and `plan_net_usd` cover the qualifying
  priced subset with that evidence. Missing evidence leaves intent unknown.
- `net_usd` adds purchases and subtracts sales of non-derivative common or
  ordinary shares, using reported prices and shares. It excludes swaps,
  inconsistent directions, grants, exercises, F payments (tax or exercise)
  and S rows with explicit tax-cover wording in linked footnotes. Unmarked
  tax sales may remain. See `category`, `exclusion` and `signed_usd`.
  Missing eligible quantities or prices, failures, unresolved amendments
  or no qualifying trades leave the corresponding net unknown.
- `duplicate_of` links matching cross-filing trades with the same terms
  and post-trade shares, plus overlapping owner CIKs on the same position
  or a named indirect holding matching the direct owner. These rows remain
  visible in `code_counts` and `total_matches`. They count once in the net
  and cannot establish a cluster. `duplicate_reports` counts the excluded
  copies. Other affiliations can remain undetected.
- `distinct_owners` counts all matching owner CIKs. Buyers and sellers
  include unpriced qualifying trades. A joint row contributes its value
  once. A cluster requires at least two distinct single-owner filers on
  the same trade date and side. Joint rows cannot establish a cluster.

## Publication windows

`ofclient news AAPL --since 2026-12-23 --until 2026-12-30` filters the
recent feed before limiting results. Both UTC dates are inclusive. For a
session cutoff, use an offset such as `--until 2026-12-30T16:00:00-05:00`.
Only verified publication times qualify. Inspect `feed_rows` and
`excluded_undated`. An empty page cannot establish a news-free period.

Omit the symbol for market news from Nasdaq, Finnhub, Alpha Vantage or
Massive. `--keyword` matches a case-insensitive literal in titles, summaries,
keywords and topic names within that feed. Use `--history` to send a bounded
date request to Finnhub (ticker only), Alpha Vantage or Massive. Provider
access and row caps apply. An incompatible forced provider returns
`INVALID_ARGUMENT`. Python, Async and MCP use the same `get_news` arguments.

```bash
ofclient news --keyword earnings --limit 5
ofclient news AAPL --history --since 2026-12-24 --until 2026-12-30T16:00:00-05:00
ofclient news --keyword earnings --limit 5 --cursor "$NEXT_CURSOR"
```

Copy `metadata.next_cursor` into `NEXT_CURSOR` to continue. Keep the symbol,
provider, dates, keyword and history mode fixed. If the sequence changes
or a story is revised, restart from the first page. Cursors page through
a cached feed of up to 50 recent rows or a bounded archive. `coverage` is `recent_feed` or
`provider_window`. Filtered results have partial quality and
`history_complete` is always false. `matched_rows` counts all matches after
deduplication and before paging. `duplicates_removed` counts repeated article
IDs or IDs from the same provider. `article_id` uses a normalized publisher
URL when available, then a provider ID, then publisher, title and publication
time. Different URLs for syndicated copies may survive.

`related_symbols` lists provider tags. A tag alone does not establish that
the article is about the issuer. Alpha Vantage ticker queries require a
matching sentiment tag. Inspect `ticker_sentiment` for per-symbol scores,
relevance or reasoning. Article sentiment and topic relevance are separate.
`issuer_tag` is `matched`, `other`, `missing` or `market`. The metadata
counts tags and event-typed articles across matches before paging.
Only explicit provider fields populate `event_type` and the pair `impact`
and `impact_unit`. `verified_issuer_events` stays null.

For `--history`, inspect `metadata.archive` (Python `page.archive`).
A cache miss permits eight queries to the selected provider, each asking
for up to 1,000 rows where supported. Finnhub can truncate below 250 rows,
so the next request covers the oldest observed day and earlier days.
A single day may still be truncated. Alpha Vantage splits full windows
down to a minute, before ticker filtering. Massive follows provider cursors
and stops on a malformed or repeated continuation.

- `windows` lists UTC bounds, raw and parsed counts, rejected ticker tags,
  observed times, issues and any error code after a partial fetch.
- `unobserved_dates` lists UTC days without observed publications before
  keyword filtering. Silence and incomplete data can look alike.
  `unresolved_until` marks the upper bound of unfinished work. Retry with
  a narrower date range when paging or request limits intervene.
- `boundary_duplicates` counts stories repeated across provider requests.
  Archive deduplication precedes keyword search. For the same ID the latest
  response wins. `revisions` lists distinct content fingerprints observed
  per changed article during this fetch. A later refresh can invalidate a
  local cursor even when the publication time stays the same.

Multi-row tables show publication time, publisher and title by default.
Use JSON for pagination and the full record.

### Article evidence

Copy `article_id` from a news result. Keep the original symbol, provider
and search window. Omit `--cursor`. The lookup searches the filtered feed
before local pagination. It returns zero or one article in `data`. An ID
can leave the recent feed or fall outside a bounded archive.

```bash
ofclient news AAPL --article-id "$ARTICLE_ID"
ofclient news AAPL --article-id "$ARTICLE_ID" --evidence-file extract.json
```

Inspect `metadata.article_evidence.status`. A miss yields
`not_found_in_feed`. A hit returns `metadata_only` with `missing_fields`
unless you attach a `caller_extract`. The publisher link stays in
`data[0].link`. The command never follows that link. For Python and MCP,
pass `article_id=` and optional `evidence=` to `get_news`. Python exposes
`page.article_evidence`.

For a caller extract copy the exact `link` and `revision` from the row.
Supply at least one related symbol, dated figure or attributed quote
you are authorized to use. This synthetic example shows the JSON shape.

```json
{
  "link": "https://example.org/story",
  "revision": "0123456789abcdef0123456789abcdef",
  "related_symbols": ["ABC"],
  "figures": [{"label":"Revenue","value":12,"unit":"USD million","as_of":"2026-09-30"}],
  "quotes": [{"speaker":"CFO","text":"The plant opened in September."}]
}
```

A missing article or mismatched link or revision rejects the attachment.
The revision identifies the provider record, which can differ from the
publisher's latest text. The caller remains responsible for verifying the
extract. It appears only under `metadata.article_evidence.supplied`.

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

```bash
ofclient article-detail nasdaq "$PROVIDER_ID" --symbol AAPL
ofclient article-detail licensed-wire wire-1 --inputs feed.json
```

Top-level `data.status` is completeness (`ok`, `partial` or
`unavailable`); the domain value is `detail_status`:
`resolved_versioned`, `resolved_without_revisions`,
`metadata_only_revisions_unavailable`, `not_found_in_feed` or
`feed_unavailable`. A caller feed JSON declares `feed_id`,
`source`, `license`, optional `license_url` and
`revisions_available`, plus `rows` of article versions
(`article_id`, `revision`/`version`, `published_at`,
`updated_at`, `publisher`, `title`, `link`, optional `summary`,
`body`, `related_symbols`). Extract fields such as `figures` or
`quotes` are rejected here; they belong to the R123 evidence
file above.

## Social discussion

Use a sample you are authorized to analyze. Save this synthetic example
as `posts.json`. The date bounds are inclusive UTC days.

```json
{
  "since": "2026-12-29",
  "until": "2026-12-31",
  "posts": [
    {"symbol":"ABC","source":"forum","post_id":"1","published_at":"2026-12-28T18:00:00-08:00",
     "contributor_id":"c1","tone":"bullish","method":"author"},
    {"symbol":"ABC","source":"forum","post_id":"2","published_at":"2026-12-29T15:00:00Z",
     "contributor_id":"c1","tone":"neutral","method":"author"},
    {"symbol":"ABC","source":"forum","post_id":"3","published_at":"2026-12-31T12:00:00Z"}
  ]
}
```

```bash
ofclient social ABC --input posts.json
ofclient social ABC --input - --fields summary,unobserved_dates < posts.json
```

Python, Async and MCP expose `get_social_discussion(symbol, inputs=sample)`.
This local calculation bypasses the provider cache. It never retrieves
posts or opens links. Supply one record per tagged issuer, with a stable
source and post ID. Conflicting versions of an ID for the requested symbol
fail validation. Repeated copies count once. Optional `text` participates
in duplicate detection and stays out of the report.

- `daily` lists observed dates with original IDs by source. `summary`
  counts unique known accounts by source and contributor ID across days.
  Use pseudonymous IDs. `anonymous_mentions` counts posts without an ID
  for the author. Missing days have unknown activity. The sample above
  has three mentions, one known account and a gap on December 30.
- Supply `tone` and `method` together. For each source and method,
  `net_tone` equals bullish minus bearish counts divided by sample size,
  including neutral labels. The example gives 0.5 from two labels.
  Unscored posts contribute to mentions only. No classifier runs on text.
- Optional `group` values `retail` and `institutional` require a
  contributor ID and a supporting HTTP(S) `group_url` on each labeled
  post. Inspect `group_citations` to verify those caller claims.
  Conflicting labels for one account fail validation. Unlabeled posts
  remain unclassified. Without citations, `cited_group_mentions` is null.
  These counts measure observed posts and cannot establish ownership or
  trading activity.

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

## Reusing comparison inputs

Use `ofclient comps AAPL --peers MSFT --include-research` to return the
underlying batch under `data.research`. Add `--manifest` to capture full
inputs. Run `ofclient comps-replay comparison.json --include-research` to
rebuild the batch offline from balance sheets and daily price bars. The
`comps/2` manifest keeps 22 adjusted closes, original closes and available
split and dividend evidence per covered symbol. Events are not reapplied.
Inspect `manifest.calculations` for EV, return and excess return formulas.
Follow each `input_ids` entry to a calculation ID or resolve its JSON Pointer
against decoded `manifest.inputs_json`. Capture again for old `comps/1` files.
For peer comparison, earnings and
morning-note workflows use `ofclient mcp --profile research`. The default
`ofclient mcp` registers the full catalog.
To register only some tool categories, pass
`ofclient mcp --groups technicals,options` (or set
`OFCLIENT_MCP_GROUPS`). Categories match the `category` field in
`ofclient capabilities`, which also lists every command's
`python_method` and `mcp_tool` (null with a reason where there is
none).

Commands that take an `--inputs`/`--input` JSON packet publish its JSON schema as `input_schema` in `ofclient capabilities <command>`; `--compact` omits schemas. Unknown keys in a packet are rejected with `INVALID_ARGUMENT` naming the key, so a typo cannot silently fall back to a default. MCP tools carry the same schema on their typed `inputs` parameter. A saved `release-guidance` envelope passed to `guidance` may keep its envelope keys around the strict `data` payload.
Every capabilities entry lists `status_values`: the possible top-level `data.status` completeness values (`ok`/`partial`/`unavailable`, or `[]` when data has no status). The envelope `status` stays `success`/`error`/`dry_run`.
`ofclient --version` (or `-V`) prints the same JSON as
`ofclient version`.

## Checking the issuer

Run `ofclient identity ANT --fields rows.0.cik,rows.0.filing_form,rows.0.ticker_evidence,rows.0.warnings`.
When no 10-K, 20-F or 40-F document is listed, the newest available
10-Q or 8-K with an accession can supply the SEC identifier. The cover
must have a unique matching common equity row in the trading symbol table.
Look for `unverified_filing_ticker` when that check fails. Current profile
and filing checks do not establish historical ownership of a ticker.

## Live research sections

```bash
ofclient snapshot AAPL --sections financials,valuation,consensus --no-options
ofclient snapshot AAPL --sections ownership,earnings,catalysts
ofclient snapshot AAPL --sections all
```

Pass the same comma-separated string as `sections` to Python or Async
`get_snapshot` and MCP `get_ticker_snapshot`. Without this parameter, the
usual overview runs. Live sections cannot be combined with `--as-of`.
Each requested section under `data.research` has `sources`, the oldest
input `fetched_at`, `age_seconds` at assembly and `errors`. An unavailable
input leaves other sections intact. A null age means there is no timestamp.
Use the underlying endpoints for full histories and filing citations.

The overview, live indicator levels and GEX share one quote per snapshot,
even with `--no-cache`. Compare `indicators.reference_price`,
`reference_time` and `reference_source` with `quote.price`, `timestamp`
and `price_source`. A missing quote or a split after the last bar leaves
live levels unset. Analyst target comparisons still use the settled close.
When a second provider supplies market cap, `quote.market_cap_source`,
`market_cap_timestamp` and `market_cap_fetched_at` identify that input.
The EV calculation uses those timestamps for equity value.

| Section | Coverage |
| --- | --- |
| `financials` | Up to three regular annual income and cash flow statements. Each row keeps its fiscal dates, currency and confirmation flag. |
| `valuation` | Current market cap, balance sheet and EV bridge. Annual margins, growth and multiples use the same definitions and units as `comps`. Check `exclusions` before comparing. |
| `consensus` | Target range, mean and median, rating distribution and up to eight estimate rows. The analyst call prefers Yahoo for its accompanying reference quote. Inspect the source and estimate vintage on each row. |
| `ownership` | Five largest institutional positions by shares in the returned sample, plus codes, distinct owners and net dollars from up to five recent Form 4 filings. [Form 4 activity](#form-4-activity) explains exclusions. History is partial. |
| `earnings` | Up to eight past reports with EPS or revenue actuals. Keep fiscal dates separate from announcement dates. |
| `catalysts` | Next earnings date with confirmation status when known, most recent observed ex-dividend row and up to five future corporate actions if supplied. A missing dividend does not prove there was none. |

In valuation, `ev.equity_timestamp` dates the quote used for market cap.
For a profile-only cap this stays null and `equity_fetched_at` dates retrieval.
`shares_date` dates the reported period-end count, using EDGAR when the primary
balance lacks it. Current profile shares and weighted EPS shares cannot fill
that field. Net debt requires both total debt and available cash on one
verified balance sheet. It stays in `reporting_currency`. A different
`listing_currency` prevents the EV calculation.

Consensus computes `100 × (target / reference − 1)` for each available positive
target. `target_vs_close_pct` uses the most recent completed session's split-adjusted
close. `target_vs_ma50_pct` uses the separately labeled 50-session average.
The provider's regular quote must have the same unit and session, be timestamped
at or after the 16:00 New York close and match within 0.005 currency units.
An unresolved split after the close blocks the comparison. The matched quote
supports a common price basis for the aggregate. It cannot verify individual
analysts' publication dates or split adjustments. Check `errors.comparison`
and `errors.ma50` when comparisons are empty.

`target_coverage` keeps the matched quote separate from evidence for each
analyst. `verified_current_share` divides verified targets from the last 180
days by `consensus_analyst_count`. A verified target needs its own publication
date, quote unit and consensus membership, plus a split basis when a split
followed. Yahoo, FMP and Finnhub do not supply these fields on free plans, so the share is null for live data.
See `limitations` for the missing evidence. This limit does not change
`data_quality`. A rating date is not a target publication date.
`split_revisions` compares a firm's targets before and after a verified split.
`implied_post_split_change_pct` removes the split factor. The match uses price
ratios, so `unreconciled_post_split` rows stay unverified. Both lists show the
eight newest rows. The counts cover all rows.

## Monitor a thesis

Save a plan as `plan.json`. The session must match the first completed US
session you select. Example thresholds below are illustrative.

```json
{
  "symbol": "AAPL",
  "session": "2026-08-31",
  "rules": [
    {"name": "sales", "metric": "revenue", "basis": "quarterly", "currency": "USD",
     "direction": "at_least", "target": 130000000000, "invalidate": 100000000000},
    {"name": "close", "metric": "close", "basis": "session_close", "currency": "USD",
     "direction": "at_least", "target": 300, "invalidate": 240}
  ]
}
```

```bash
ofclient snapshot AAPL --as-of 2026-08-31 --thesis plan.json > original.json
ofclient snapshot AAPL --as-of 2026-12-30 --thesis original.json
```

Use `thesis=plan` with Python or async `get_snapshot` and MCP
`get_ticker_snapshot`. Pass the saved envelope or its `data.thesis` on each
later review. The caller keeps the file. The checksum detects changes to
the original plan, identity and dated observations. It cannot prove who
created a plan or when. The session cutoff differs from the actual capture
time. A later outcome with `known_at_capture=true` was already public when
the plan was saved. Treat that comparison as a historical reconstruction.

Use 1–50 distinct rule names. Use `session_close` for `close` and
`quarterly` or `annual` for `revenue`, `operating_income`, `net_income`,
`operating_cash_flow` or `capital_expenditure`. Enter amounts in base
currency units and retain the reported sign. With `at_least`, the target
is met at or above the supplied value. Only a value strictly below
`invalidate` breaches the rule. With `at_most`, the target is met at or
below it and only a value strictly above the boundary breaches the rule.

Read `data.thesis.checks`. Each row reports support or conflict with the
target, breach status and evidence ID. The first run establishes the
baseline. Later runs compare the latest observation to that original
value, even when an intermediate review is supplied. Trends compare
endpoints only. Each prior ID points into `thesis.original.observations`
and each latest ID into `evidence.observations`. Missing inputs, unchanged
fiscal periods, incompatible currencies, unresolved listings or a change
to the original split-adjusted price produce `unknown` with a reason.
The price check re-reads the original session from the same provider.

## Dated research evidence

Run `ofclient snapshot AAPL --as-of 2026-12-30` to obtain evidence IDs,
then `ofclient snapshot AAPL --as-of 2026-12-30 --claims checks.json`.
The file contains an array. Python and MCP take the same array as `claims`.

```json
[
  {"symbol":"AAPL","evidence_id":"AAPL.close.2026-12-30","value":339.98,"currency":"USD"},
  {"symbol":"AAPL","evidence_id":"AAPL.revenue.quarterly.2026-09-26","prior_id":"AAPL.revenue.quarterly.2026-06-27","value":10}
]
```

These are example claims. Use base currency units for amounts. Adding
`prior_id` requests percent change on a positive base across adjacent
quarters (75–105 days each) or fiscal years (350–380 days each).
Optional `issuer` (exact name ignoring case), `cik`, `exchange`, `currency`,
`effective_date` and timezone-aware `available_at` constrain the check.
An amount or percentage within 0.005 of the reference matches.
`data.evidence.checks[].matched` is false on a numerical discrepancy and
null for unresolved identity, missing evidence or incompatible inputs.
Inspect `reason`, observation issues and `data.evidence.issues`. Partial
results keep other observations.

Dated mode omits live snapshot sections, including options. The cutoff is
16:00 US Eastern on the last completed session through the supplied date.
For the close this is a session convention, not a measured publication
time. `split_adjusted` describes the returned close when known. Historical
prices and current listing checks can reflect later changes. EDGAR values
use filing vintages available at the cutoff. Unknown acceptance times
prevent verification. For derived flows the latest component acceptance
controls availability. Use `--no-cache` to refresh the underlying requests.

For a recent IPO, use `ofclient snapshot ANT --as-of 2026-12-30 --prospectus`
or set `prospectus=True` in Python, Async or MCP with `as_of`. The snapshot
checks issuer, accession and acceptance at the same cutoff. Inspect
`data.evidence.prospectus_coverage` for draft checks by statement. Periodic statements take precedence for the same
period end and basis. A `periodic.` issue refers to that source only.
Inspect `prospectus_citation.cell` for the zero-based table, row, column,
headers, displayed value and units. For a calculated quarter, inspect
`prospectus_citation.components` for both inputs.

Up to two cumulative interim periods per statement have their own `ytd`
IDs. For example, `ANT.operating_cash_flow.ytd.2026-09-30` checks a
cumulative amount. A claim for `ANT.operating_cash_flow.quarterly.2026-09-30`
requires a separate quarter. If only nine months are available,
`missing_comparable_first_half` identifies the missing interval and the
quarterly check returns null. A week-based calendar can leave the exact
half-year end unknown. Percent changes between cumulative
periods are unsupported.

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
