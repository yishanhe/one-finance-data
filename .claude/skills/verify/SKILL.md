---
name: verify
description: Exercise a change against live providers through the real ofclient CLI, after unit tests pass. Use after any change to a provider, endpoint, CLI command, cache/TTL rule or data-quality field, and before saying a change works.
---

# Verify a change live

Unit tests use fakes. This skill shows that the change works against the real
APIs, through the same entry point users and agents use.

## Setup

- `uv sync --all-extras` (the MCP tests and `ofclient mcp` need the extra).
- API keys come from the shell environment (`FMP_API_KEY`, `FINNHUB_API_KEY`, ...).
  Never print them or put them in a command line. To test the keyless path, unset
  them for one command: `env -u FMP_API_KEY -u FINNHUB_API_KEY -u ALPHAVANTAGE_API_KEY -u TWELVE_DATA_API_KEY -u MASSIVE_API_KEY uv run ofclient ...`.

## For each change

1. Run the changed command with `--no-cache --format json`, for example
   `uv run ofclient price AAPL --range 1y --no-cache --format json`.
   `--no-cache` skips the cache read; the negative cache still applies.
2. Read the envelope, not only `data`: `status`, `metadata.provider_attempts`
   (which provider served it and which were skipped), `metadata.sources`,
   `error.effective_code`, and the data-quality fields of that endpoint
   (`data_quality`, `missing_sessions`, `missing_trailing_sessions`, `stale`,
   `split_coverage`, `cross_check`).
3. Try one case that should fail or degrade, and check that it does so clearly:
   - an unknown symbol (`ZZZZQQ`) gives `SYMBOL_NOT_FOUND`;
   - an ETF (`SPY`, `QQQ`) for fundamentals, where several providers have no data;
   - an index or futures symbol (`^VIX`, `NQ=F`) for providers that do not cover it;
   - a forced provider (`--provider nasdaq`) to see one provider alone.
4. If a provider changed, run `uv run python scripts/provider_audit.py <provider>`
   (one live call per supported endpoint, no cache; `AUDIT_SYMBOL` changes AAPL).
5. If the package surface or CLI wiring changed, run `uv run python tests/smoke_test.py`.
6. If the change depends on the time of day (session close at 16:00 ET, the UTC
   date rollover at 20:00 ET, weekends, holidays), the live run shows only the
   current time. Cover the other times with `freezegun` or `FixedClock` tests.

## Report

Show the commands you ran and the lines of output that prove the result. Say
which cases you could not exercise live (for example, a provider without a key).
