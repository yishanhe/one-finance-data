# Todo

Planned work. Remove an item when it ships. `FEEDBACK.md` stays the list of open user feedback.

## Explainability (`--explain`)

Shipped: `patterns` (vcp, tight-closes, three-weeks-tight, breakout, flat-base,
bull-flag, bear-flag, high-tight-flag), `scan`, `stage`.

- [ ] `cup-with-handle` and `double-bottom` rule checks. The detectors search nested
  candidates, so record the step where each candidate is rejected (near-miss diagnostics).
- [ ] Rule checks for single-step detectors: `rs-lead`, `pocket-pivot`, `ma-reclaim`,
  `ema-pullback`, `ma50-bounce`, `volume-dry-up`, `nr7`, `inside-day`. The other
  ~80 detectors still return `evidence_only`.
- [ ] `--explain` for the remaining technical commands: `rank`, `breadth`, `rotation`,
  `regime`, `frames`, `ftd`, `structure`.
- [ ] Python, Async and MCP access to explanations (today `--explain` is CLI-only).

## API (from the API audit)

- [ ] Align single-symbol and multi-symbol result shapes on the commands that still differ
  (`--batch` covers only `patterns` and `stage`).
- [ ] Decide whether `--fields` should accept array indexes.

## Data and product

- [ ] Attributable net income, weighted-average basic and diluted shares (open P0 in
  `FEEDBACK.md`). It blocks reliable EPS checks for fundamental screening.
- [ ] Point-in-time fundamentals so `scan` fundamental filters can run with `--as-of`,
  `--diff` and `--replay`.
- [ ] Historical universes for `scan --replay`, to remove survivorship bias from the
  fixed watchlist.
- [ ] Trading costs in the replay return.
- [ ] Remaining roadmap ideas: sector-rotation ratio, ROC and Z-score; market-top evidence
  (index divergence, distribution, leader deterioration).

## Release

- [ ] Local `main` is 52 commits ahead of `origin`. Nothing is pushed, tagged or published.
  Decide when to cut a release (only the user starts `/release`).
