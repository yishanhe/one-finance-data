# Todo

Mark completed items with `[x]` when they ship, and add new items as they come up.
`FEEDBACK.md` stays the list of open user feedback.

## Investment research roadmap

Based on the [financial-services audit](https://github.com/anthropics/financial-services/tree/18162e3e891fc005e5e44523e392e73a1a202da8)
of 2026-12-31. R numbers keep the original audit IDs. Work top to bottom
within a priority. Check each item in its implementation commit.

- **Reuse** uses existing data or explicit caller inputs.
- **Adapter** needs provider mapping, validation or extraction.
- **History** needs versioned observations or historical inputs.
- **Source** needs additional coverage, permissions or supplied data.

The [TradingAgents research tools](https://github.com/TauricResearch/TradingAgents/blob/d25ed9596a620534371509bad36966af32d732e0/src/tools/catalog.ts)
are a reference for what an analyst can do with the data. Prefer extending
existing ofclient commands and sharing inputs across analyses.

### P0 · Data integrity and comparable companies

- [x] R001 **CLI and MCP parity** (Reuse)
  Share statement checks, missing fields, derived candidates, ratio units and
  basis. Test identical fixtures through both entry points.
- [x] R004 **Fallback on empty results** (Reuse)
  Validate earnings and estimate rows before accepting a provider. Distinguish
  no coverage, unsupported, stale, failed and genuinely empty.
- [x] R015 **Debt and cash definitions** (Adapter)
  Separate short debt, current maturities, long debt, leases, restricted cash
  and liquid investments. Prevent double counting. Reconcile against combined
  totals.
  - [x] Prefer a reported combined EDGAR debt total over noncurrent debt alone.
- [x] R012 **Fiscal calendar** (Adapter)
  Separate fiscal start and end, issuer FY and quarter, announcement, acceptance
  and fetch time. Handle non-December issuers, 53-week years and stub periods.
  - [x] Separate announcement dates from fiscal dates in FMP, Twelve Data and
    unmatched Yahoo earnings.
  - [x] Distinguish issuer and calendar labels, cumulative flows, transition
    periods and balance-sheet dates. Keep the original fiscal period when a
    later EDGAR filing supplies the selected comparative value.
- [x] R035 **Dated consensus** (Adapter)
  Expose fiscal dates, horizon, quarterly or annual frequency, GAAP or adjusted
  basis, source estimate time and retrieval time. Retain EPS-only rows.
  - [x] Keep Yahoo EPS-only periods and expose the union of EPS and revenue
    estimates.
- [x] R002 **Metric citations** (Adapter)
  Carry accession, filing URL, form, tag, original unit, period, source field
  and publication time. Link derived values to their input IDs and formula.
  - [x] Trace EDGAR facts and free cash flow to filings in Python, CLI and MCP.
  - [x] Match recent EDGAR acceptance timestamps to individual facts by accession.
  - [x] Extend citations to other providers and preserve publication times
    where available. Keep unzoned timestamps out of intraday cutoff checks.
- [x] R003 **Comparable units** (Reuse)
  Standardize currency scale, percent versus fraction, capex signs and split
  basis. Preserve raw values and reject incompatible joins.
- [x] R005 **Accounting checks** (Reuse)
  Extend gross-profit checks to balance sheet, cash movements, FCF and common
  EPS. Give discrepancies and tolerances alongside reported figures.
- [x] R016 **Statement vintages** (History)
  Preserve original, amended and restated observations per fact. Filter on
  availability before selecting a value. Use conservative session rules for
  date-only filings.
  - [x] EDGAR statements support `--as-of` and `--vintages` with isolated cache keys.
- [x] R013 **Discrete quarterly flows** (Adapter)
  Preserve cumulative observations. Derive compatible Q2 and Q3 by differencing
  YTD and Q4 by FY less nine months. Never subtract EPS, shares or balance
  sheets.
- [x] R014 **Last twelve months** (Reuse)
  Require four consecutive comparable quarters or FY plus current YTD less prior
  YTD. Report included dates, method and gaps per metric. Use ending balances.
- [x] R103 **Isolate forced ratio providers** (Reuse)
  Separate cache and last-known-good entries by requested provider. A failed
  forced request must never return another provider's ratios.
- [x] R026 **Enterprise value bridge** (Reuse)
  Show dated equity value, debt, preferred, minority interests and available
  cash. Expose missing components and compare the result with vendor EV.
- [x] R059 **Batch research calls** (Reuse)
  Reuse existing quote and profile batching. Add bounded concurrency, shared
  benchmark retrieval, explicit request budgets and per-symbol coverage for
  multi-part analyses.
- [x] R024 **Peer comparison** (Reuse)
  Take a target plus supplied or suggested peers. Return dated growth, margins,
  returns, leverage, P/E, P/B, EV/sales, EV/EBITDA and FCF yield with basis and
  exclusions.
- [x] R025 **Peer statistics** (Reuse)
  For each comparable metric show count, min, quartiles, median, max and target
  premium. Exclude the target from peer stats and mark nonmeaningful
  denominators.
- [x] R114 **News time and ticker integrity** (Adapter)
  Keep unknown publication time distinct from listing and retrieval. Replace
  the current-time fallback in Alpha Vantage and Massive and the epoch fallback
  in Finnhub and Yahoo. Check Alpha Vantage ticker associations before applying
  the limit. Test malformed dates, unrelated symbols and strict time windows
  with no publication evidence.
- [x] R126 **Consistent evidence across research sections** (Reuse)
  Extend R007 and R060 with a shared issuer, listing, currency, cutoff and
  reference session. Give each observation a source, effective date, time
  available, basis and evidence ID. Flag unresolved identity, conflicting
  issuers, stale or future inputs and comparisons across incompatible periods.
  Test a previous close and a swing high both mislabeled as the latest price,
  a quarterly flow compared with a full year and a missing intervening quarter.
  Keep unsupported comparisons unknown while returning verified observations.
- [x] R129 **Listing checks before the first annual filing** (Reuse)
  When annual evidence is absent, verify the requested ticker against a
  recent SEC filing cover and extract the issuer CIK from the SEC archive
  path. Preserve the form and filing date. Reject unrelated tickers,
  conflicting profile identifiers and ambiguous filing evidence. Keep
  financial statement coverage independent of identity.

### P1 · Equity research and monitoring

- [x] R006 **Independent source checks** (Reuse)
  Compare like-for-like statements from two independently fetched sources. Keep
  both values, dates and definitions when they disagree.
- [x] R007 **Issuer and security identity** (Adapter)
  Connect issuer, CIK, listing, currency, share class, ADR ratio and symbol
  aliases. Flag subsidiaries and ambiguous matches before batching.
- [x] R008 **Reproducible research runs** (Reuse)
  Return an immutable input manifest, calculation version, timestamps, source
  ages and warnings. Let another agent replay the same calculation offline.
  - [x] Capture normalized research inputs and replay comps rows and statistics.
- [x] R009 **Compact MCP results** (Reuse)
  Support selected metrics, period limits, pagination and evidence IDs for
  drill-down. Preserve exclusions and partial failures in compact responses.
- [x] R010 **Agent workflow templates** (Reuse)
  Publish read-only examples for peer research, earnings and morning notes with
  required fields, fallbacks and citation checks. Treat issuer text as untrusted
  data.
- [x] R011 **Workflow benchmarks** (Reuse)
  Run fixed cases through CLI, Python, Async and MCP. Track unsupported numbers,
  period mistakes, response size, calls, latency and cost per completed
  analysis.
- [x] R017 **Income statement depth** (Adapter)
  Add pretax earnings, tax, gross and net interest, operating expense totals,
  nonoperating items and preferred dividends. Distinguish EBIT from operating
  profit.
- [x] R018 **Balance sheet depth** (Adapter)
  Add receivables, payables, PP&E, intangibles, deferred revenue, tax balances,
  retained earnings, preferred equity and noncontrolling interests.
- [x] R019 **Cash-flow depth** (Adapter)
  Add acquisitions, disposals, investments, debt issuance and repayment, share
  issuance, FX effects and cash reconciliation. Broaden existing D&A, SBC and
  working-capital coverage.
  - [x] Map FMP stable netDividendsPaid and keep dividendsPaid as a fallback.
- [x] R102 **Broader capital expenditure disclosures** (Adapter)
  Check NVDA's PaymentsToAcquireProductiveAssets against the filed cash-flow
  line and separate broader productive assets from PP&E before deriving FCF.
- [x] R020 **Dilution and share bridge** (Adapter)
  Separate period-end, basic and diluted weighted shares. Trace buybacks,
  issuance, options, awards and splits. Flag potential EPS numerator
  adjustments.
- [x] R021 **Reported and adjusted bridge** (Adapter)
  Store GAAP and adjusted EPS, EBIT and EBITDA separately. Identify exceptional
  items, amortization, SBC and tax impacts with source citations.
- [x] R022 **Point-in-time fundamentals** (History)
  Build ratios from prices and filings available at each cutoff. Include the
  selection in cache keys. Enable historical scan, diff and replay only when
  inputs qualify. Use annual EDGAR facts at the cutoff close.
- [x] R027 **Growth and profitability trends** (Reuse)
  Compute YoY and sequential growth, acceleration, CAGR, margin changes in basis
  points, incremental margins, ROIC, ROE and cash conversion with denominator
  policies.
- [x] R028 **DCF driver history** (Reuse)
  Return three to five years of revenue, EBIT margins, tax, D&A, capex and
  operating working capital. Distinguish unlevered cash flow from operating cash
  less capex.
- [x] R029 **Cost of capital inputs** (Reuse)
  Show risk-free curve date, benchmark beta window, market weights, tax and
  debt-cost proxy. Require a supplied or sourced equity premium and identify
  assumptions.
- [x] R030 **DCF and reverse DCF** (Reuse)
  Expose annual projections, terminal share of EV, WACC versus growth grid and
  growth implied by price. Reject invalid terminal assumptions. Keep provider
  DCF as a cross-check.
- [x] R031 **Valuation scenarios** (Reuse)
  Translate peer quartiles or user multiples to implied price ranges. Attribute
  target changes to earnings, multiples, debt and shares. Preserve bull, base
  and bear inputs.
- [x] R032 **Historical valuation bands** (History)
  Align historical prices with then-known denominators. Show median, range,
  percentile and sample size. Require estimate vintages for forward bands.
- [x] R036 **Consensus breadth** (Adapter)
  Add high, low, mean, median, contributor count and dispersion by metric.
  Extend EPS and revenue to EBITDA, DPS, margins and segment estimates where
  available.
- [x] R037 **Next twelve months** (Adapter)
  Aggregate the next four distinct unreported quarters per metric. Show coverage
  and missing periods. Keep FY1 and FY2 separate and make incomplete NTM null.
- [x] R038 **Estimate revisions** (History)
  Archive immutable daily and pre-release snapshots. Compare the same fiscal
  period over 7, 30 and 90 days. Distinguish estimate changes from a horizon
  rolling forward.
- [x] R039 **Earnings preview** (Reuse)
  Combine next date, confirmation, session, consensus, prior surprises, eight-
  quarter trends, peer prints and event-risk inputs. Show how much history
  exists.
- [x] R040 **Earnings review** (Reuse)
  Return actual versus pre-print consensus, prior company range and supplied
  analyst model. Compute signed and percentage variance only on comparable
  definitions.
- [x] R041 **Reaction study** (Reuse)
  Align before-open and after-close reports to the correct trading session.
  Extend existing gap and drift logic across events with 1, 5 and 20-session
  benchmark-adjusted returns.
- [x] R042 **Model update diff** (History)
  Show which estimates became actuals and changes to the forecast, margins and
  valuation since a supplied or saved baseline. Link every changed cell to
  evidence.
- [x] R043 **Guidance history** (Adapter)
  Capture management ranges, period, definition, issue date and revisions from
  releases. Compare midpoint with aligned consensus. Derive residual quarters
  only for additive items.
- [x] R047 **8-K items and exhibits** (Adapter)
  Index material items and attachments, especially earnings releases. Return
  item, URL, acceptance time and paginated evidence. Full primary documents
  already exist.
- [x] R106 **Extract issuer reconciliations from release exhibits** (Adapter)
  Populate R021 disclosure inputs from R047 exhibits with table coordinates.
  Keep ambiguous definitions and units unverified.
- [x] R109 **Locate guidance in release exhibits** (Adapter)
  Use R047 exhibit links to populate R043 excerpts, fiscal intervals and
  citations. Keep ambiguous ranges and adjusted definitions for review.
- [x] R048 **Filing comparisons** (Reuse)
  Diff comparable MD&A, risks, litigation and market-risk sections across
  accessions. Return added, changed and removed passages with offsets on both
  sides.
- [x] R049 **Filing table extraction** (Adapter)
  Retain column periods, units, table titles, footnotes and cell locations from
  filing HTML or inline XBRL. Support text search across a bounded set of
  filings.
- [x] R112 **One earnings release per analysis** (Reuse)
  Let `adjustments` and `guidance` take an 8-K accession or latest release
  directly. Share the Item 2.02 index and exhibit per request across R106 and
  R109. Keep extract-only tools, saved inputs, citations and review reasons.
  Infer period from a saved bridge unless explicitly contradicted. Match
  disclosed fiscal ends before limiting the display. Test CRM quarterly EPS
  including the prior-year column outside the default three periods.
- [x] R113 **Agent tool selection and reuse** (Reuse)
  Benchmark a compact opt-in MCP tool set against the full catalog with R011.
  Update the earnings workflow to start with preview and request cited review
  inputs only for comparisons. Reuse the research inputs already fetched by
  comps. Keep raw evidence accessible and existing tool names compatible.
  Measure schema bytes, calls, duplicate reads and answer correctness.
- [x] R116 **Comparable price histories** (Adapter)
  Extend price comparisons to check listing, currency, quotation scale and
  session dates. Report missing sessions and whether the last bar is final.
  Distinguish close-only adjustment from consistent OHLC adjustment and label
  the volume basis separately. Offer strict comparisons with one data source
  and price basis for every leg. Flag or reject mixed-provider gap fills.
- [x] R117 **Filing continuity and cash flow evidence** (Adapter)
  Trace changes of filer across periods using CIK, predecessor and accession
  evidence. Flag incomplete histories. Support multi-form searches and direct
  retrieval of the financial statements section. Distinguish unavailable text
  from incorporation by reference. Reuse one document for sections, tables
  and comparisons. Add cited cash interest paid excluding capitalized interest
  and keep it separate from accrued interest expense.
- [x] R130 **Pre-IPO and first-year financial statements** (Adapter)
  Extend R117 to S-1, S-1/A and final 424B4 statements before the first
  periodic report. Cite the selected table, column, issuer and filing
  vintage. Separate actual from pro forma amounts and cumulative interim
  flows from discrete quarters. Test a quarterly income table alongside
  nine-month operating cash flow ending on the same date. Prefer explicit
  quarterly values. Derive Q3 from nine months only with a comparable first
  half. Avoid duplicates across amendments and later 10-Qs.
- [x] R118 **Searchable news feed** (Adapter)
  Extend `news` to market-wide, symbol and keyword searches with inclusive UTC
  windows, durable article IDs, newest-first ordering and filter-bound cursors.
  Deduplicate across pages and flag incomplete history. Preserve source topics,
  event types, ticker-specific versus overall sentiment, relevance and impact
  separately. Reject unavailable filters explicitly. Reuse R114 in R068.
- [x] R050 **Segment and geography series** (Adapter)
  Track sales, profit, mix and growth by disclosed division and geography.
  Preserve recasts and reconcile eliminations to consolidated figures.
- [x] R051 **Sector operating metrics** (Adapter)
  Map issuer disclosures for ARR, retention, remaining performance obligations,
  same-store sales, backlog, net interest margin, loan quality and volumes.
  Preserve company definitions.
- [x] R053 **Debt schedule** (Adapter)
  Extract contractual maturities, fixed or floating mix, coupon, revolvers,
  covenants and liquidity. Show refinancing dates, coverage and rate-shock
  exposure. Separate the carrying value of convertible notes from principal
  and cash interest. Show the effect of conversion at an IPO separately
  from the pre-offering balance and subsequent reported debt.
- [x] R055 **Insider activity** (Adapter)
  Classify Form 4 open-market trades versus grants, exercises and tax sales.
  Aggregate net dollars, distinct insiders and clusters over selectable windows.
  Preserve transaction codes, owner, derivative terms, shares after trade,
  filing acceptance and accession. Support date and code filters with paging.
- [x] R135 **Prospectus evidence in dated snapshots** (Reuse)
  Allow R126 callers to include R130 statements at the same cutoff when
  periodic filings are missing. Verify issuer, acceptance time and cell
  citations. Keep cumulative flows under separate evidence IDs. If the
  only cash flow covers nine months, return unknown for a Q3 claim and
  explain which comparable first half is missing. Test simultaneous Q3
  revenue, nine-month operating cash and conflicting session prices.
- [x] R060 **Research snapshot** (Reuse)
  Add opt-in financial history, valuation, consensus, ownership, earnings and
  catalyst sections to the current snapshot. Allow partial results and report
  section age.
  Separate reporting and listing currencies, date market cap and shares,
  and require both cash and debt for net debt. Combine target range, rating
  distribution, estimates, earnings date and last dividend with independent
  errors. Reuse the inputs and definitions in peer comparisons.
  Compare analyst targets with the dated reference close in the same currency
  and split basis. Keep comparisons to a moving average separately labeled.
- [x] R120 **Historical indicator series and crossings** (Reuse)
  Extend `indicators` with selected dated series, window extrema and crossings
  with explicit warm-up periods and missing-data flags. Preserve snapshot
  defaults. Label the MACD histogram multiplier and allow selectable periods
  and smoothing. Cover KDJ9, CCI14, ATR5, EMA10/50, 75-session z-score,
  one-session ROC, MFI14, VWMA20 and PVO12/26. Reuse existing calculations.
  Test short listing histories with explicit EMA and RSI initialization,
  sample versus population band widths and VWMA using close or typical price.
  Distinguish MACD line divergence from histogram divergence. Report dated
  price and indicator pivots, confirmation dates and insufficient history.
  Compare ATR as a percentage of price with its own historical percentile.
- [x] R061 **Fundamental screens** (Reuse)
  Extend live scan with value, quality, growth, income and short filters.
  Combine with existing technical checks and explain each pass, fail or unknown.
- [x] R062 **Earnings quality** (Reuse)
  Measure accruals, operating cash versus earnings, receivables and inventory
  growth versus revenue, cash cycle and persistent adjustments. Expose
  contributing observations.
  Reconcile operating profit to net income and net income to operating cash
  flow using cited noncash and working capital items. Show capex, residual
  free cash flow, R&D and SG&A intensity. Distinguish one positive quarter
  from a sustained change and flag missing quarters and unexplained residuals.
- [x] R063 **Capital allocation** (Reuse)
  Compare dividends, buybacks, net share change, SBC, reinvestment and debt
  reduction with FCF. Separate repurchase spending from actual dilution.
- [x] R064 **Sector comparison** (Reuse)
  Rank peers within an explicit industry universe. Give medians, dispersion and
  revenue concentration. Label peer revenue share as a proxy and report missing
  constituents.
  Support one line by fiscal-end calendar year and sector. Pin `known_at`
  across years and pages. Include R070 membership coverage, CIK, accession,
  base units, unit group, derivation, missing reasons and page-limit status.
- [x] R066 **Watchlist catalyst calendar** (Reuse)
  Merge earnings, macro, IPOs, splits and known dividends. Include event time,
  timezone, confirmation, revisions and coverage. Keep past actions separate
  from forecasts.
- [x] R068 **Morning brief with available sources** (Reuse)
  Combine changes since prior session close, timestamped extended quotes, sector
  ETFs, overnight news, ratings, filings, earnings and today’s macro calendar.
  Reuse R114 and R118. Deduplicate syndicated articles across publishers.
  Expose selectable views with session and coverage for indices, sectors,
  breadth, gainers, losers and most active. Reuse R085 and R088 for rates.
  The macro calendar uses R066. R087 tracks the pending series integration.
  Map supported volatility, credit, FX, commodity and crypto
  views with source and coverage. Identify unavailable views explicitly.
  Compare seven-day issuer news counts with a prior window, separating zero
  verified events from incomplete coverage. Show dated sector and benchmark
  excess returns, curve slope changes and volatility history for the same
  window. Distinguish observed co-movement from inferred causes.
- [x] R069 **Thesis monitoring** (History)
  Accept user expectations and invalidation thresholds. Return prior, latest,
  trend, breached or unknown, event and source. Keep investment decisions with
  the reviewer.
  Link supporting and conflicting observations to the same dated evidence.
  Save the original assumptions and evaluate later outcomes against them
  without incorporating later data into the original assessment.
  Use `snapshot --as-of --thesis` for the close and quarterly or annual
  flows. Flag historical replays where outcomes were public at capture.
- [x] R127 **Trade plan risk scenarios** (Reuse)
  Evaluate caller-supplied entry levels, capital fractions, stops, targets
  and risk budget. Show unallocated cash, shares, weighted cost, distance in
  ATR units, potential loss and reward-to-risk for partial and full fills.
  Compare with no fill, slippage and a gap through the stop. Record target
  rationale and time horizon. Flag ambiguous execution order on daily bars.
  Keep this a read-only calculation and reuse R084 for portfolio impact.
- [x] R070 **Historical membership** (History)
  Support dated user-supplied membership intervals first. Preserve removals,
  ticker changes, delistings, source and coverage before claiming survivorship
  control. Apply membership at each scan --replay cutoff.
  For R064 sector screens, distinguish the membership effective date from
  when a change became known. Test a late announcement and a delisted issuer.
- [x] R071 **Historical calendar versions** (History)
  Store when a scheduled date first became known, moved or was confirmed. Offer
  strict as-known earnings exclusion alongside existing retrospective report-
  date filtering. Chain saved `calendar --catalysts --previous` snapshots
  and pass `--earnings-versions` to `scan`.
- [x] R074 **Realized volatility** (Reuse)
  Return annualized close-to-close volatility over 20, 60 and 90 sessions with
  basis, sample size, missing sessions and corporate-action treatment.
- [x] R075 **Earnings implied move** (Reuse)
  Find a liquid same-strike ATM straddle expiring after the reaction session.
  Return midpoint over spot, bid-ask range, quote quality and time to expiry.
  This includes non-event time. Extend R039's existing event-risk calculation
  and share the quote checks with options analytics.
- [x] R076 **Implied versus realized** (Reuse)
  Match ATM IV maturity to a documented historical window. Show spread in
  volatility points, interpolation, sample size and tenor mismatch.
- [x] R078 **Modeled Greeks** (Reuse)
  Extend current gamma logic to delta, theta, vega and rho. Keep supplied Greeks
  and show model, exercise style, dividend, rate, time and units.
- [x] R079 **Multi-leg pricing** (Reuse)
  Accept signed legs and quantities. Return executable-side bounds, midpoint,
  net Greeks, expiry payoff, missing contracts, quote skew and multiplier
  uncertainty.
- [x] R081 **Return and risk comparisons** (Reuse)
  Compare securities and a benchmark on shared dates using R116. Include
  total returns, annualized volatility, drawdown depth and recovery, downside
  capture, historical VaR and expected shortfall, Sharpe, Sortino and Calmar.
  Give rolling beta, its standard error, alpha, R², tracking error, information
  ratio and a correlation matrix. Label levels versus returns, risk-free rate,
  confidence, horizon and sample size. Exclude incomparable or short series.
- [x] R085 **Treasury curve summary** (Reuse)
  Show latest maturities, 10Y less 2Y and 10Y less 3M in basis points, changes
  over dated windows and curve shape.
- [x] R086 **Macro surprises** (Reuse)
  Compute actual versus consensus and prior by release, with units, timestamps,
  country and revision flags. Leave direction interpretation to the agent.

### P2 · Specialized analysis and broader coverage

- [x] R146 **Holding returns across listing changes** (History)
  Extend R070 with verified successor exchanges, conversion ratios, settlement
  dates and cash proceeds. Keep realized losses and unavailable exits distinct.
  Test a cash acquisition, a ticker change and an unpaid delisting.
- [x] R145 **Quarterly share counts across filings** (History)
  Extend R063 where the opening and closing share counts come from separate
  filings. Require verified split coverage from R122 and account for later
  restatements, share classes and treasury shares. Compare any converted
  counts with a same-filing pair before using them in dilution analysis.
- [x] R144 **Filing-specific operating cash adjustments** (Adapter)
  Match issuer extension tags and displayed signs to the actual cash flow
  statement before replacing standard fact contributions in R062. Verify
  MSFT's combined depreciation, amortization and other line and the combined
  investment and derivative gains line. Keep partial totals and residuals
  visible when scope or labels cannot be matched.
- [x] R143 **Debt evidence for fiscal-year ROIC** (Adapter)
  Identify which opening or closing debt component is missing in `trends`
  and `scan`. Check issuer-specific short borrowings and commercial paper
  against reported totals and overlapping maturities. Keep ROIC unknown
  when the filing cannot establish a complete debt balance. Verify AAPL
  and MSFT, where the current mapping gives only part of the debt balance.
- [x] R142 **Exchange calendars for indicator history** (Adapter)
  Use verified listing calendars and local closing times for instruments
  outside XNYS coverage. Check holidays and missing sessions before reporting
  crossings. Keep calendar coverage unknown for unverified listings.
- [x] R147 **Calendar cache coverage on US holidays** (Reuse)
  Require full date coverage when reusing a cached event calendar. A US
  market closure does not rule out releases or announcements elsewhere.
  Test a narrower request that extends beyond the cached end on a holiday.
- [x] R141 **One quote across live snapshot sections** (Reuse)
  The live overview and indicators can refresh the same quote separately
  with `--no-cache`. Share the reference price, timestamp and source when
  classifying live levels. Preserve the settled close for target comparisons
  and the timestamp of any secondary source that provided market cap.
- [x] R148 **Borrowing scope in debt footnotes** (Adapter)
  Match debt notes to each balance date and accession. Verify whether
  commercial paper exhausts short borrowings or an issuer explicitly
  discloses no other borrowings. Preserve separate finance lease amounts
  and identify overlaps before offering lease-inclusive ROIC.
- [x] R149 **Unexplained operating cash movements** (Adapter)
  Compare NVDA's residual with its filed operating cash flow rows. Check
  other issuers for unmapped working capital and noncash adjustments.
  Extend R144 only where the displayed label, sign and scope reconcile.
  Preserve residuals for unsupported lines.
- [x] R140 **Analyst target vintages and split adjustments** (History)
  Extend R060 with individual target publication dates, quote units and
  source evidence for revisions over a split. Show the share of consensus
  covered by verified, current forecasts. Keep a matched reference quote
  separate from per-analyst confirmation.
- [x] R139 **Form 4 revisions and ownership overlap** (History)
  - [x] Link 4/A changes to original transactions before computing corrected
    totals. Detect duplicate reports across affiliated owners and separate
    plan-covered trades using row evidence.
  - [x] Use R132 to page older filings with a stable cutoff and disclose
    unsearched ranges. Check the ownership snapshot against revision status.
- [x] R138 **Debt exposure after hedging and foreign issuance** (Adapter)
  - [x] Keep non-USD face amounts and explicit FX conversions separate.
    Match swap direction to borrowing rows and calculate post-swap floating
    principal only for verified single-instrument terms.
  - [x] Verify gross exposure without combining overlapping facilities.
    Reconcile contract and hedge reset schedules, floors and caps.
  - [x] Cite covenant thresholds and issuer-defined test ratios before
    calculating headroom. Preserve strict comparisons and exclude conditional
    limits or mismatched test dates.
  - [x] Match covenant schedules in separate tables and paragraphs by
    agreement, facility and effective date. Test acquisition step-ups and
    waivers before selecting an applicable threshold.
- [x] R137 **Operating metrics disclosed only in prose** (Adapter)
  Extend R051 with cited values for explicit narrative disclosures. Separate
  company-wide and commercial RPO in the same paragraph. Distinguish current
  balances, changes and forecast conversion schedules. Require an unambiguous
  subject, unit and date, retaining the passage when any is unresolved.
- [x] R136 **Segment reconciliation detail** (Adapter)
  Extend R050 to separate expense schedules with issuer-specific tags.
  For example, NVDA's segment operating income reconciles through unallocated
  stock compensation and other costs before nonoperating items. Require
  matching periods, cited signed adjustments and a verified subtotal. Keep
  unexplained differences visible. Link repeated presentations to avoid
  counting the same breakdown twice.
- [x] R150 **Repeated and comparative operating metrics** (Adapter)
  Link repeated statements and rounded narrative figures to more precise
  table cells when units, dates and scope agree. Handle paired figures
  with shared month and day only when the issuer gives explicit ordering.
  Check SNOW's rounded RPO and ORCL's two-year comparison.
- [x] R131 **Additional comparable price feeds** (Adapter)
  Extend R116 beyond Yahoo where chart responses identify the listing,
  exchange, time zone and quotation unit. Verify adjusted close and volume
  treatment around known splits and dividends per source. Preserve unknown
  volume split basis when only the provider's original count is available.
  Test cross-listed securities, subunits and symbol changes without inferring
  historical listing identity from the current company profile.
- [x] R121 **Intraday price windows** (Adapter)
  Verify existing interval support end to end and expose 15m and 1h bars in
  `price` with UTC start, local session date, revision, coverage and truncation
  reasons. Page backwards without overlapping boundaries. Test DST, early
  closes and provider history limits.
- [x] R122 **Corporate action history and revisions** (History)
  Extend `actions` with effective ex-session, currency per share after later
  splits, split ratio direction, revision evidence, coverage through date and
  staleness. Distinguish empty coverage from a verified absence of actions.
- [x] R151 **Historical listing identity for price series** (History)
  Match dated exchange and ticker intervals from verified listing records
  or R070 and R146 inputs. Mark uncovered sessions and conflicts with
  provider aliases. Twelve Data returns one META label for the entire
  June 8–10, 2022 window. Test venue transfers and ticker reuse.
- [x] R134 **News archive coverage** (Adapter)
  R118 history follows Massive continuations, splits full Alpha Vantage
  windows and refills Finnhub dates. Report gaps, limits, revisions,
  overlap and issuer tags. Keep provider event types and unit-bearing
  impact separate from article counts and unverified issuer events.
- [x] R123 **Article evidence by ID** (Source)
  Resolve R118 IDs within the matching feed. Retain publisher links,
  missing fields and coverage. Bind caller-authorized listings, dated
  figures and attributed quotes to the observed link and revision.
- [x] R152 **Morning brief archive counts** (Reuse)
  Use all observed R134 articles for R068 weekly comparisons, including
  results beyond the first 1,000. Keep archive gaps visible and include
  the article revision for R123 lookups.
- [x] R128 **Social discussion evidence** (Source)
  `social` counts supplied issuer-tagged posts and known contributors by
  UTC date. Report duplicate removals, gaps and samples by source and tone
  method. Separate cited group mentions from unclassified posts. Keep
  social data independent of news, put/call ratios and ownership.
- [x] R133 **Prospectus coverage and quarter gaps** (Adapter)
  - [x] Extend R130 to 52/53-week calendars and explicit foreign currencies.
    Preserve the displayed scale, share basis and exact period length.
  - [x] Show the latest reported cumulative end and why a discrete quarter
    is unavailable when an older quarter is the newest usable result.
    Identify a comparable prior draft before using a first half absent from
    the final prospectus. Preserve both vintages and any restatements.
- [x] R132 **Archived SEC submissions** (History)
  When the recent submissions window cannot cover an earlier accession or
  requested period, query the dated SEC submission archives for that CIK.
  Bound requests, deduplicate accessions and disclose unsearched ranges.
  Test an active filer with fewer than five 10-Ks in the recent window.
- [x] R110 **Multi-period guidance tables** (Adapter)
  Use R049 headers to separate quarterly and annual outlook columns in R109.
  Preserve original units, explicit plus/minus tolerances and the source of
  each fiscal interval. Keep unresolved basis or date assignments in review.
- [x] R111 **Mixed EPS reconciliation tables** (Adapter)
  Use R049 coordinates to distinguish dollar amounts, basic EPS and diluted
  EPS in side-by-side R106 bridges. Verify each column independently against
  the issuer's endpoints before exporting any adjustments.
- [x] R105 **Replay upstream calculations** (History)
  Include raw balance components, price bars and adjustment history to rebuild
  EV and returns before applying the comparison calculation.
  Reuse dated, cited result fields in later risk and valuation calculations.
  Preserve units, input IDs and formulas so an agent can verify derived values
  without refetching the underlying observations.
- [x] R104 **Calendar month-end reconciliation** (Adapter)
  Yahoo dated AAPL FY2026 at September 30, while EDGAR reported September 26.
  Link calendar labels to issuer fiscal periods only with independent evidence.
  Preserve both dates and leave ambiguous pairs unmatched.

- [x] R154 **Parent and consolidated equity in statement checks** (Adapter)
  KO Q3 2026 shows Yahoo gross equity against EDGAR parent equity. Check
  source fields and compare the same ownership scope. Keep minority interest
  separate and preserve evidence for mismatched definitions.

- [x] R023 **Foreign issuer coverage** (Adapter)
  Extend fiscal units, IFRS concepts, 20-F and 6-K extraction where supported.
  Require explicit FX and listing conversions for cross-border comparisons.
- [x] R108 **Additional consensus sources** (Source)
  Find dated DPS, margin, segment and contributor-level estimates. Preserve
  source definitions and distinguish reported standard deviation from range.
- [x] R107 **Historical enterprise value bands** (History)
  Extend R032 to EV/Sales and EV/EBITDA when historical debt, preferred
  equity, minority interest, cash and EBITDA are supported by dated facts.
  Live check 2027-01-01: none of MSFT, AAPL, KO, CAT, NVDA, PEP, COST and ADBE
  has every EV component in annual EDGAR rows. Map the missing debt tags first.
  Assets less liabilities and parent equity can test for a zero minority
  interest. An untagged preferred amount is unknown, not zero.
- [x] R033 **Sector-specific valuation** (Reuse)
  Offer bank P/TBV and ROE, REIT FFO and NAV, software EV/sales and growth plus
  margin where supported. Mark unsuitable metrics explicitly.
- [x] R034 **Sum of the parts** (Reuse)
  Apply segment-specific peers, ownership and valuation assumptions. Reconcile
  corporate expenses, intercompany activity and net debt once.
- [x] R044 **Transcript evidence** (Source)
  Accept authorized files or feeds. Index prepared remarks, Q&A, speakers,
  timestamps and source spans. Compare prior promises with reported outcomes.
- [x] R045 **Analyst sentiment changes** (History)
  Track target distribution, dispersion, coverage, initiations and rating
  changes by firm. Separate changed coverage from revisions to an existing
  estimate.
- [x] R046 **Peer read-through** (Reuse)
  Compare what reporting peers have disclosed about the same product, demand or
  margin driver. Include release order and exposure evidence, leaving inference
  to the agent.
- [x] R052 **Unit economics** (Source)
  Use disclosed or supplied retention cohorts, churn, gross margin, acquisition
  spend, customer counts and concentration to compute payback and lifetime-value
  sensitivities.
- [x] R054 **Proxy and governance data** (Adapter)
  Extract DEF 14A leadership, tenure, board independence, compensation
  incentives, insider stakes and related-party disclosures with filing dates.
- [x] R056 **Ownership changes** (Adapter)
  Build timestamped 13F positions, concentration, entries and exits. Track 13D
  and 13G amendments separately. Keep holding dates distinct from filing dates.
  Page by quarter and manager with accession, amendments, value unit, share
  type, put/call and discretion. Report manager and quarter coverage.
- [x] R057 **Short positioning** (History)
  Trend settlement-dated short float, days to cover and changes against float
  and price. Show availability lag. Keep borrow fees separate pending a source.
- [x] R058 **Accounting and governance events** (Adapter)
  Index auditor switches, nonreliance notices, amendments, management
  transitions, material weaknesses and related-party changes. Distinguish
  evidence from conclusions.
- [x] R065 **Market size and theme exposure** (Source)
  Link sourced market size and growth to segment mix, customers, suppliers,
  competitors and geography. Distinguish documented dollar exposure from a text
  mention.
- [x] R067 **Special situations** (Source)
  Add spin-offs, lockups, shareholder votes, investor days, regulatory
  decisions, conferences and restructurings. Require actual terms or a labeled
  estimate for each date.
- [x] R072 **Market-top evidence** (Reuse)
  Compare benchmark highs with breadth, leadership returns, failed breakouts and
  distribution counts. Version the chosen cohort and thresholds. Show components
  before any composite. Build on existing ftd and regime distribution counts.
- [x] R073 **Replay diagnostics** (Reuse)
  Add benchmark-relative net returns, exposure, turnover, drawdowns, cohort
  counts and out-of-sample splits. Flag unavailable exits, missing dividends and
  selection bias.
- [x] R077 **Volatility surface** (Reuse)
  Calculate ATM term structure, 25-delta risk reversal and butterfly from valid
  quotes. Report interpolation rules and unavailable wings.
- [x] R080 **Contract and futures reference** (Source)
  Source adjusted deliverables, timestamped markets, futures roll logic and
  settlement basis. Keep incompatible continuous series distinct.
- [x] R082 **Portfolio performance and risk attribution** (Reuse)
  Use supplied weights, cash flows and benchmarks for allocation drift,
  performance attribution and time- versus money-weighted returns. Reuse
  R081 for the portfolio. Report each holding's contribution to variance,
  concentration by weight and risk, benchmark beta and uncovered positions.
  Make currency conversion and rebalancing assumptions explicit.
- [x] R124 **Portfolio allocation scenarios** (Reuse)
  Compare current weights with long-only minimum variance, risk parity and
  maximum Sharpe allocations using the same return history. Support weight
  caps, report infeasible constraints and show estimated risk, turnover and
  the efficient frontier. Disclose covariance and expected return assumptions
  and distinguish in-sample estimates from realized performance.
- [x] R083 **Fund look-through** (Reuse)
  Use dated fund constituents for overlap, issuer and sector concentration.
  Report residual and unobserved weights when holdings are partial.
- [x] R084 **Stress tests** (Reuse)
  Apply supplied equity, rates, FX and volatility shocks. Return position-level
  contributions, sensitivities, missing risk factors and model assumptions.
- [x] R087 **Macro time series** (Source)
  Add inflation, payrolls, GDP, policy rates, employment and survey data with
  release vintages, transformations, seasonality and licensing checks.
  Search by name, key or code, surface ambiguous matches and page observations
  by end date with unit, frequency, known-from time and missing-value states.
  Connect these series to the R068 `macro_series` view, which currently
  reports `NO_MACRO_SERIES_PROVIDER`. Keep release dates separate from periods.
- [x] R088 **Real rates and breakevens** (Source)
  Join matching nominal and inflation-linked yields by date and maturity. Show
  missing maturities and separate observed from interpolated rates.
- [x] R089 **Credit and debt cost** (Source)
  Collect issuer ratings, outlook changes, trade dates, bond yields and spreads.
  Separate market borrowing cost from interest expense over average debt.
- [x] R095 **Public deal events** (Adapter)
  Extract announcement, target, buyer, consideration, price, conditions,
  termination and close status from cited filings. Return changes as a timeline.
- [x] R096 **Precedent transactions** (Source)
  Join deal EV, unaffected price, premium and announcement-date LTM metrics.
  Identify missing private terms and sampling bias in partial deal sets.
- [x] R097 **Buyer candidates** (Reuse)
  Rank disclosed peers and adjacent companies by sector fit, balance-sheet
  capacity and verified prior acquisitions. Give reasons and missing factors.
- [x] R098 **Merger analysis inputs** (Reuse)
  Align buyer and target periods. Accept financing mix, premium, tax and
  synergies. Return sources and uses, dilution, EPS change and break-even
  synergies.
- [x] R099 **Leveraged buyout scenarios** (Reuse)
  Accept leverage, debt tranches, cash sweeps and exit multiples. Compute
  coverage, repayment, equity waterfall, IRR and MOIC sensitivities with
  reconciliation.
- [x] R101 **Private-company benchmarking** (Source)
  Allow supplied statements, operating KPIs and budgets to be mapped to public
  peers. Flag accounting differences, budget variance, covenant headroom and
  missing inputs.

### P3 · Additional markets and feeds

- [x] R153 **Provider article detail** (Source)
  When a licensed detail feed is available, resolve provider article IDs
  to that feed's versioned evidence. Keep it separate from R123 caller
  extracts and flag revisions unavailable from the publisher.

- [x] R090 **Bond relative value** (Source)
  Support identifier resolution, cash flows, clean and dirty prices, accrued
  interest, duration, convexity, benchmark spread and rate shocks.
- [x] R091 **Fixed-income portfolios** (Source)
  Aggregate cash-flow ladders, credit mix, key-rate exposure, benchmark
  differences and stress P&L with coverage by portfolio weight.
- [ ] R092 **Swap curves** (Source)
  Add par and forward swaps, swap spreads, carry, roll and DV01 under explicit
  conventions and sourced curves.
- [ ] R093 **Bond futures basis** (Source)
  Source delivery baskets, conversion factors, repo and settlement to compute
  cheapest-to-deliver, implied repo and basis history.
- [ ] R094 **FX carry** (Source)
  Combine current spot with forward points, rate differentials, currency
  conventions and option volatility. Report hedged and unhedged carry
  separately. Distinguish official reference rates from market closes and
  report the fixing source, publication dates and coverage.
- [ ] R125 **Event market expectations** (Source)
  Optionally enrich R066 with event contracts on economic releases and policy
  decisions. Preserve resolution terms, observation time, liquidity, bid/ask
  and source. Label implied odds and exclude current quotes from past cutoffs.
- [ ] R100 **Funding and investor history** (Source)
  Use authorized round-level data, investor and recipient roles, funding terms,
  parent links and deduplication. Report coverage gaps explicitly.

## Explainability (`--explain`)

Shipped: `patterns` (all 91 built-in detectors), `vcp`, `scan`, `stage`, `rank`,
`breadth`, `rotation`, `regime`, `frames`, `ftd`, `structure`.

Python, Async and MCP expose the same explanations via `explain=True` on the
matching `get_*` methods.

### Pattern rule checks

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
- [x] Candlestick detectors: `engulfing`, `hammer`, `shooting-star`,
  `morning-star`, `evening-star`, `outside-reversal`, `key-reversal`,
  `island-reversal`.
- [x] Nested-search detectors that need near-miss diagnostics, in the same
  style as `cup-with-handle` and `double-bottom`: `triangle`, `rising-wedge`,
  `falling-wedge`, `price-channel`, `channel-breakout`, `rectangle`,
  `trendline-breakout`, `head-and-shoulders`, `triple-top`, `triple-bottom`,
  `undercut-rally`, `ascending-base`, `base-on-base`, `spring`, `upthrust`,
  `bull-trap`, `bear-trap`, `failed-breakdown`, `exhaustion-hammer`,
  `rsi-divergence`, `macd-divergence`, `obv-divergence`, `swing-structure`,
  `anchored-vwap`.
- [x] Earnings and multi-timeframe detectors: `earnings-gap`,
  `earnings-power-gap`, `pead`, `trend-alignment`, `trend-conflict`,
  `weekly-base-daily-breakout`, `weekly-uptrend-daily-pullback`,
  `multi-timeframe-compression`, `multi-timeframe-rs`, `support-confluence`,
  `resistance-confluence`.

### Command coverage

- [x] `--explain` on the standalone `vcp` command, and `explain=True` on
  `get_vcp`. `patterns --include vcp --explain` already has the checks.
- [x] `scan --explain` on `--diff` and `--replay`. Include both
  historical and current snapshots.
- [x] Align `patterns --within N --explain` when a historical match
  (`matched_on`) has ended (`current_state != state`) so matched status and
  rule checks describe the same snapshot.

## Data and product

- [x] Attributable net income, weighted-average basic and diluted shares (open P0 in
  `FEEDBACK.md`). It blocks reliable EPS checks for fundamental screening.
  Probe each statement provider's raw field names before mapping: yfinance,
  EDGAR, FMP, Finnhub, Alpha Vantage.
- [x] Income available to common stockholders, so EPS checks can use the
  preferred-dividend numerator. JPM FY2025 attributable income is 57.048B;
  basic EPS 20.05 uses 55.681B available to common.
- [x] Historical `--exclude-earnings-days` for `--as-of`, `--diff` and `--replay`.
  Uses recorded report dates on each cutoff.
- [x] Replay returns that include dividends, next-session execution, and cost on
  weight drift inside a held name.

## Release

- [ ] Local `main` is ahead of `origin`. Nothing is pushed, tagged or published.
  Decide when to cut a release (only the user starts `/release`).
