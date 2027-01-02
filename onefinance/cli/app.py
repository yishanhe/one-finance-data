"""OneFinance CLI — agent-first financial data access.

Default output is JSON. Use --format table for human-readable tables.
See design doc §16 for CLI design conventions.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from datetime import UTC, date, datetime, timedelta
from typing import Any, Never

import typer
from typer._click.core import Context, ParameterSource
from typer._click.exceptions import UsageError
from typer.core import TyperGroup

from onefinance.audit._capture import capture_cache_activity, current_metadata
from onefinance.cache.manager import completed_sessions
from onefinance.cli._admin_commands import register_admin_commands
from onefinance.cli._audit_commands import register_audit_commands
from onefinance.cli._capabilities import build_capabilities
from onefinance.cli._history import history_response as _history_response
from onefinance.cli._options import fields_option, no_cache_option, output_option, summary_option
from onefinance.cli.format import (
    make_batch_error,
    make_dry_run_envelope,
    make_envelope,
    make_error_envelope,
    print_csv,
    print_json,
    print_table,
    statement_records,
)
from onefinance.cli.watchlists import manage, members
from onefinance.core._symbols import normalize_symbol
from onefinance.core.client import OneFinanceClient
from onefinance.core.errors import (
    ConfigError,
    FinanceError,
    InsufficientDataError,
    InvalidArgumentError,
    NotSupportedError,
)
from onefinance.core.quality import ratio_metadata, statement_quality
from onefinance.indicators.scanner import CATEGORIES, PATTERN_NAMES, analyze
from onefinance.options.core import chain_quote_summary

BANNER = r"""[bold cyan]
                 ╔═╗╔╗╔╔═╗                    
                 ║ ║║║║║╣                      
                 ╚═╝╝╚╝╚═╝                    
     ╔═╗╦╔╗╔╔═╗╔╗╔╔═╗╔═╗  ╔╦╗╔═╗╔╦╗╔═╗
     ╠╣ ║║║║╠═╣║║║║  ║╣    ║║╠═╣ ║ ╠═╣
     ╚  ╩╝╚╝╩ ╩╝╚╝╚═╝╚═╝  ═╩╝╩ ╩ ╩ ╩ ╩[/bold cyan]
[dim]       unified financial data client[/dim]
"""


def _configure_logging(verbose: bool) -> None:
    """Keep stderr free of library log noise unless the caller asks for it.

    Providers (yfinance in particular) log raw HTTP errors. Without a handler,
    Python's last-resort handler prints them to stderr. The JSON envelope
    already carries sanitized failures, so logs are opt-in.
    """
    root = logging.getLogger()
    if verbose:
        logging.basicConfig(
            level=logging.INFO,
            stream=sys.stderr,
            format="%(asctime)s %(levelname)s %(name)s: %(message)s",
            force=True,
        )
    elif not root.handlers:
        root.addHandler(logging.NullHandler())


def _version_payload() -> dict[str, str]:
    try:
        from importlib.metadata import version as pkg_version

        v = pkg_version("onefinance")
    except Exception:
        v = "0.1.0"
    return {"version": v, "schema_version": "1.0"}


def _banner_callback(
    ctx: typer.Context,
    version: bool = typer.Option(
        False,
        "--version",
        "-V",
        is_eager=True,
        help="Print the package and schema version as JSON and exit.",
    ),
    verbose: bool = typer.Option(
        False,
        "--verbose",
        "-v",
        envvar="OFCLIENT_VERBOSE",
        help="Write provider and library logs to stderr. Off by default (env: OFCLIENT_VERBOSE).",
    ),
) -> None:
    """Print ASCII banner when no subcommand is given or --help is used."""
    if version:
        # Same single JSON document as `ofclient version`, so stdout
        # stays machine-readable; --help is the only human-text output.
        print_json(_version_payload())
        raise typer.Exit()
    _configure_logging(verbose)
    ctx.with_resource(capture_cache_activity())
    if ctx.invoked_subcommand is None:
        from rich.console import Console

        Console(stderr=True).print(BANNER, highlight=False)


_HELP_OPTS = {"help_option_names": ["-h", "--help"]}

# Shared option help strings — every command help must be self-explanatory for
# agents that only ever see `--help` output.
_HELP_PROVIDER = (
    "Force one provider by name (e.g. yfinance, fmp, finnhub) instead of the tier list."
)
_HELP_TTL = "Override the cache TTL (seconds) for this call's result."
_HELP_CONFIG = "Path to a YAML config file (env: OFCLIENT_CONFIG)."
_HELP_DRY_RUN = "Do not call providers; report the cache key and whether a fetch would happen."


class _EnvelopeGroup(TyperGroup):
    """CLI group: a typed error that escapes a command still becomes an envelope."""

    @staticmethod
    def _usage_error(ctx: Context, exc: UsageError) -> Never:
        # Parser messages concern local arguments only. Never pass provider exceptions here.
        path = [ctx.info_name] if ctx.parent is not None and ctx.info_name else []
        if ctx.invoked_subcommand:
            path.append(ctx.invoked_subcommand)
        command = " ".join(path) or "ofclient"
        help_cmd = " ".join(["ofclient", *path, "--help"])
        _error_exit(
            command, InvalidArgumentError(f"{exc.format_message().rstrip('.')}. Try {help_cmd}.")
        )

    def parse_args(self, ctx: Context, args: list[str]) -> list[str]:
        try:
            return super().parse_args(ctx, args)
        except UsageError as exc:
            self._usage_error(ctx, exc)

    def invoke(self, ctx: Context) -> Any:
        try:
            return super().invoke(ctx)
        except UsageError as exc:
            self._usage_error(ctx, exc)
        except FinanceError as exc:
            parts = [ctx.invoked_subcommand or "ofclient"]
            if ctx.parent is not None and ctx.info_name:
                parts.insert(0, ctx.info_name)
            _error_exit(" ".join(parts), exc)


app = typer.Typer(
    name="ofclient",
    cls=_EnvelopeGroup,
    help="""OneFinance CLI — unified financial data access for agents and humans.

    OUTPUT CONTRACT (agents, read this)
      Data commands default to one JSON envelope on stdout:
      {"schema_version": "1.0", "status": "success|error", "command": ...,
       "data": ..., "metadata": {"source": provider, "rows": ...}}.
      On error, data is replaced by "error": {"code", "effective_code",
      "message", "retry_safe", "retry_after_seconds"} — branch on the stable
      "effective_code" (the most specific cause; "code" keeps the aggregate).

    DAILY ANALYSIS
      Use chart NVDA for a daily PNG or chart NVDA --inspect for JSON.
      Add --stages for weekly phases and transitions.
      Add --intraday for a provisional candle and projected volume.
      Use actions AAPL --start 2020-01-01 for dated dividend and split coverage.
      Use performance AAPL MSFT for total returns and benchmark risk.
      Use volatility NVDA for realized volatility. Add --implied for ATM IV spreads.
      Use options with --expiration for a chain or repeat --leg for a strategy.
      Add --greeks to estimate missing option sensitivities.
      Use options-walls NVDA for open interest by strike around the last close.
      Use screen to find tickers by FMP query, scan to filter your own list,
      and patterns to inspect the evidence for individual setups.
      Use stage or patterns with --batch for data.results even with one ticker.
      Select data paths with --fields symbol,patterns.vcp.state on technical scans.
      Add --summary to technical scans for compact results with quality metadata.
      Use --include or --patterns with either scan or patterns.
      Use watchlist create NAME AAPL AMD, then scan --watchlist NAME.
      Try scan AAPL MSFT --min-roe-pct 15 --max-pe 40 for live ratios.
      Try scan NVDA AMD --replay 60 --holding-days 5 for historical cohorts.
      Use scan --membership history.json --replay 60 for dated constituents and settlements.
      Use treasury --curve for yield and spread changes. Add --real for breakevens.
      Use social ABC --input posts.json to count issuer discussions by UTC day.
      Use guidance CRM --release latest for management outlook tables.
      Use risk --input risk.json for portfolio stress and trade plan scenarios.
      Use portfolio --input portfolio.json for returns, drift, attribution and risk.
      Use futures --input futures.json for contract specs, roll identity and basis.
      Use fund-lookthrough --input funds.json for overlap and concentration.
      Use allocation --input allocation.json for min-variance, risk-parity and max-Sharpe weights.
      Use brief AAPL MSFT --sector XLK for overnight events and market context.
      Use scan AAPL --exclude-earnings-days 5 --earnings-versions saved.json for dated schedules.
      Use calendar --catalysts AAPL MSFT for a watchlist with macro events and IPOs.
      Use macro --country US for scheduled releases, signed surprises and prior revisions.
      Use macro-search cpi, then macro-series CPIAUCSL --transform yoy_pct.
      Use sector NAME --membership FILE --years 2023 --known-at 2024-04-30 for peer ranks.
      Try scan NVDA AMD --stage 2 --diff 5 to compare membership.
      Try scan NVDA AMD --stage 2 --patterns vcp,flat-base --matched-only.
      Adjust --max-workers and --min-interval-ms for watchlist data requests.
      Use rank for weighted relative strength and 21-session rank changes.
      Use breadth for moving averages, weekly stages and breakout participation.
      Use regime for benchmark FTD, breadth and rotation across sector ETFs or a list.
      Use matrix for pairwise close ratios, relative returns and 20-day momentum z-scores.
      Use profile for estimated volume by price, POC, VAH and VAL.
      Use frames to compare trends, breakouts and VCP across days, weeks and months.
      Use rotation for sector ETF strength and changes in leadership.
      Discover detectors offline with patterns list and patterns describe vcp.
      Try patterns AAPL --include earnings-gap --earnings-session YYYY-MM-DD.
      Python and MCP expose get_<command> for all 13 technical scans (e.g. get_regime).
      Use structure for price and volume metrics, ftd for index events,
      vcp for contractions, or patterns for one or more symbols.
      Use --as-of YYYY-MM-DD for a completed NYSE session.
      Use stage NVDA --history for weekly stages, Stage 2 bases and daily trend checks.
      Use stage NVDA --stats for returns after stage changes versus SPY.
      Try stage NVDA AMD --to-stage 2 --within 8 --vcp for recent transitions.
      Use patterns NVDA --include breakout for volume, extension and retest quality.
      Try patterns NVDA --include breakout --within 60 --target-pct 5 for dated events.
      Try patterns NVDA --within 5 --matched-only for recent matches.
      Use --timeframe weekly for complete weeks or both for confluence.
      Try patterns NVDA AMD --stage 2 --include vcp --matched-only.
      Try patterns NVDA AMD --include breakout --by-stage --within 252.

    EXIT CODES
      0 success · 1 invalid arguments · 2 provider failure / rate limit ·
      3 endpoint not supported · 4 configuration error

    DISCOVERY
      `ofclient capabilities` returns a machine-readable manifest of every
      command, argument, type, and allowed values. `ofclient providers check`
      validates API keys; `ofclient doctor` diagnoses setup issues.

    ENVIRONMENT
      OFCLIENT_OUTPUT (json|table|csv) · OFCLIENT_CONFIG (config path) ·
      OFCLIENT_NO_CACHE=1 · OFCLIENT_DRY_RUN=1 · OFCLIENT_VERBOSE=1 (logs to
      stderr; JSON output stays on stdout) · provider API keys
      (FMP_API_KEY, FINNHUB_API_KEY, ... — see `ofclient providers check`).
    """,
    add_completion=False,
    invoke_without_command=True,
    callback=_banner_callback,
    context_settings=_HELP_OPTS,
)

config_app = typer.Typer(
    name="config", cls=_EnvelopeGroup, help="Configuration commands.", context_settings=_HELP_OPTS
)
cache_app = typer.Typer(
    name="cache", cls=_EnvelopeGroup, help="Cache inspection commands.", context_settings=_HELP_OPTS
)
providers_app = typer.Typer(
    name="providers",
    cls=_EnvelopeGroup,
    help="Provider status commands.",
    context_settings=_HELP_OPTS,
)
audit_app = typer.Typer(
    name="audit", cls=_EnvelopeGroup, help="Audit log commands.", context_settings=_HELP_OPTS
)

app.add_typer(config_app, name="config")
app.add_typer(cache_app, name="cache")
app.add_typer(providers_app, name="providers")
app.add_typer(audit_app, name="audit")


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _make_client(config_path: str | None = None) -> OneFinanceClient:
    return OneFinanceClient(config=config_path)


# Session ranges: the last N completed NYSE sessions plus the one before them,
# so an N-session return has its N + 1 closes. Today's open session is excluded.
_SESSION_RANGES = {"1d": 1, "5d": 5}


def _resolve_dates(
    start: str | None,
    end: str | None,
    range_: str | None,
    *,
    intraday: bool = False,
) -> tuple[date, date]:
    if intraday:
        from onefinance.core.intraday import market_date

        if range_ is not None and (start or end):
            raise InvalidArgumentError("Choose --range or explicit intraday dates.")
        today = market_date()
    else:
        today = date.today()
    if range_ in _SESSION_RANGES:
        sessions = completed_sessions(_SESSION_RANGES[range_] + (0 if intraday else 1))
        return sessions[0], sessions[-1]
    if range_:
        _range_map = {
            "1m": 30,
            "3m": 90,
            "6m": 180,
            "1y": 365,
            "2y": 730,
            "5y": 1825,
        }
        days = _range_map.get(range_)
        if days is None:
            raise InvalidArgumentError(
                f"Unknown range '{range_}'. Allowed: 1d, 5d, 1m, 3m, 6m, 1y, 2y, 5y"
            )
        return today - timedelta(days=days), today
    e = date.fromisoformat(end) if end else today
    default = e - timedelta(days=30) if intraday else today - timedelta(days=365)
    s = date.fromisoformat(start) if start else default
    return s, e


def _emit(
    envelope: dict[str, Any],
    fmt: str,
    *,
    summary: bool = False,
    fields: str | None = None,
    explain: bool = False,
    explain_filters: dict[str, Any] | None = None,
) -> None:
    if explain:
        from onefinance.cli import explain as ex

        command = envelope["command"]
        if command == "scan":
            if not envelope["metadata"].get("explain"):
                ex.add_scan_explanations(envelope["data"], explain_filters or {})
        elif command == "stage":
            ex.add_stage_explanations(envelope["data"])
        elif command == "vcp":
            ex.add_vcp_explanation(envelope["data"])
        elif command in ("rank", "breadth", "rotation", "regime", "frames", "ftd", "structure"):
            ex.add_view_explanations(command, envelope["data"])
        else:
            ex.add_explanations(envelope["data"])
        envelope["metadata"]["explain"] = True
        if fmt == "table" and not fields:
            text = (
                ex.render_text(envelope["data"])
                if command == "patterns"
                else ex.render_other(command, envelope["data"])
            )
            print(text)
            return
    if summary:
        from onefinance.cli.views import summarize

        envelope["data"] = summarize(envelope["command"], envelope["data"])
        envelope["metadata"]["summary"] = True
    if fields is not None:
        from onefinance.cli.views import select_fields

        envelope["data"] = select_fields(envelope["data"], fields)
        envelope["metadata"]["fields"] = [path.strip() for path in fields.split(",")]
    data = envelope.get("data", [])
    if fmt == "table":
        rows = data if isinstance(data, list) else [data]
        if envelope.get("command") == "news" and not fields and len(rows) > 1:
            columns = ("published_at", "publisher", "title")
            rows = [{key: row.get(key) for key in columns} for row in rows]
        print_table(rows, envelope.get("command", ""))
    elif fmt == "csv":
        rows = data if isinstance(data, list) else [data]
        print_csv(_flatten_batch(rows))
    else:
        print_json(envelope)


_BATCH_ROW_KEYS = {"symbol", "status", "data", "error", "metadata"}


def _flatten_batch(rows: list[Any]) -> list[Any]:
    """Turn per-symbol batch results into flat rows (long format) for CSV.

    A CSV has no place for an error, so each failed symbol goes to stderr as one
    JSON line; stdout keeps only the data rows.
    """
    if not rows or not all(isinstance(r, dict) and r.keys() == _BATCH_ROW_KEYS for r in rows):
        return rows
    flat: list[Any] = []
    for row in rows:
        if row["status"] != "success":
            error = {"symbol": row["symbol"], "error": row["error"]}
            print(json.dumps(error, default=str), file=sys.stderr)
            continue
        data = row["data"]
        items = data if isinstance(data, list) else [data]
        flat.extend({"symbol": row["symbol"], **item} for item in items)
    return flat


def _exit_code(error: FinanceError) -> int:
    if isinstance(error, InvalidArgumentError):
        return 1
    if isinstance(error, NotSupportedError):
        return 3
    if isinstance(error, ConfigError):
        return 4
    return 2


def _error_exit(command: str, error: FinanceError) -> Never:
    print_json(make_error_envelope(command, error))
    raise typer.Exit(_exit_code(error))


def _env_bool(var: str) -> bool:
    return os.environ.get(var, "").lower() in ("1", "true", "yes")


def _price_age_seconds(quote_timestamp: datetime) -> float:
    """Seconds between now and a quote's own timestamp — surfaces provider staleness.

    Some providers (yfinance during RTH, ADR quotes) serve a previous-close
    price with its own stale timestamp rather than erroring. Exposing this
    lets callers detect and react to staleness instead of trusting `price`
    at face value.
    """
    return round((datetime.now(UTC) - quote_timestamp).total_seconds(), 1)


def _dry_run_response(
    command: str,
    cache_key: str,
    client: OneFinanceClient,
    *,
    no_cache: bool,
    quote_symbol: str | None = None,
    enrich: bool = False,
) -> None:
    """Print dry-run envelope and return."""
    cached = None
    if not no_cache:
        cached = client.cache.get(cache_key)
        if cached is None and quote_symbol:
            cached = client._compatible_quote(quote_symbol, enrich)
    print_json(
        make_dry_run_envelope(
            command,
            {
                "would_fetch": cached is None,
                "cache_hit_predicted": cached is not None,
                "cache_key": cache_key,
            },
        )
    )


# ---------------------------------------------------------------------------
# price — Type A
# ---------------------------------------------------------------------------


@app.command()
def price(
    symbol: str = typer.Argument(..., help="Ticker or comma-separated tickers, e.g. NVDA,AMD"),
    max_workers: int = typer.Option(2, "--max-workers", min=1, max=8, help="Batch concurrency."),
    start: str | None = typer.Option(None, "--start", help="Start date YYYY-MM-DD"),
    end: str | None = typer.Option(None, "--end", help="End date YYYY-MM-DD"),
    range_: str | None = typer.Option(
        None,
        "--range",
        help=(
            "Shorthand range: 1d|5d|1m|3m|6m|1y|2y|5y. 1d/5d = last 1/5 completed NYSE "
            "sessions. Daily prices include the prior close for N-session returns."
        ),
    ),
    membership: str | None = typer.Option(
        None,
        "--membership",
        help="Check the historical ticker and exchange against dated membership JSON.",
    ),
    interval: str = typer.Option(
        "1d", "--interval", help="1d, 15m or 1h. Intraday uses US regular hours."
    ),
    before: str | None = typer.Option(
        None, "--before", help="Exclusive intraday start cutoff. Use metadata.next_before."
    ),
    limit: int | None = typer.Option(
        None, "--limit", help="Latest 1–1000 scheduled intraday bars, default 200."
    ),
    adjusted: bool = typer.Option(False, "--adjusted", help="Replace close with adj_close"),
    adjusted_ohlc: bool = typer.Option(
        False, "--adjusted-ohlc", help="Scale OHLC by adj_close/close. Keep provider volume."
    ),
    strict: bool = typer.Option(
        False,
        "--strict",
        help="Require complete comparable USD histories from one source (default yfinance).",
    ),
    cross_check: bool = typer.Option(
        False,
        "--cross-check",
        help="Compare each settled close with a second provider (one extra request, cached).",
    ),
    no_cache: bool = no_cache_option(),
    provider: str | None = typer.Option(None, "--provider", help=_HELP_PROVIDER),
    ttl: int | None = typer.Option(None, "--ttl", help=_HELP_TTL),
    fmt: str = output_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help=_HELP_DRY_RUN),
) -> None:
    """
    Fetch daily or intraday OHLCV price bars. Daily prices use a smart TTL
    (30d for historical, 6h after close, 1m during trading hours).

    WHEN TO USE
      Historical price analysis, backtesting, chart data.

    WHEN NOT TO USE
      For the current live price use `ofclient quote`.

    EXAMPLES
      ofclient price AAPL --range 1y
      ofclient price AAPL --range 5d     # 6 bars: five completed sessions + prior close
      ofclient price AAPL --start 2024-01-01 --end 2024-12-31
      ofclient price AAPL --range 1y --adjusted   # close = dividend-adjusted close
      ofclient price AAPL,MSFT --range 5y --adjusted --format csv
      ofclient price AAPL,MSFT --range 1m --adjusted-ohlc --strict
      ofclient price NVDA --range 1m --provider twelve_data --strict
      ofclient price META --start 2022-06-08 --end 2022-06-10 --membership history.json
      ofclient price AAPL --interval 15m --range 5d --limit 26
      ofclient price NVDA --interval 1h --range 1m --provider twelve_data
      ofclient price AAPL --range 1y --cross-check   # yfinance closes vs Nasdaq

    INTRADAY
      Regular sessions, oldest first. Choose yfinance (default) or twelve_data.
      timestamp is UTC start, date is local. Check end_utc, complete_at_fetch,
      revision and metadata.missing_starts_utc. Use --before to page backwards.
      1d and 5d ranges use completed sessions without a prior close.

    DAILY QUALITY COLUMNS (every row, also in CSV)
      missing_before  NYSE sessions missing before this bar (null: not NYSE)
      stale           fetched before the session closed, or last bar with later
                      completed sessions missing (null when unknown)
      split_safe      false before an unverified split (different price basis)
      close_basis     adj_close with either adjustment flag, else close
      adjustment_mode none, close_only, or ohlc
      volume_basis    provider_reported (unscaled)
      cross_check     match, mismatch, incompatible, missing or null when unchecked
    A multi-symbol CSV has one row per symbol and date; failed symbols go to
    stderr as JSON lines. Series facts are in the JSON metadata.
    """
    effective_dry_run = dry_run or _env_bool("OFCLIENT_DRY_RUN")

    try:
        s, e = _resolve_dates(start, end, range_, intraday=interval != "1d")
    except (InvalidArgumentError, ValueError) as exc:
        _error_exit("price", InvalidArgumentError(str(exc)))

    try:
        response = _history_response(
            _make_client(config),
            "price",
            symbol,
            (s, e),
            membership=_read_membership(membership) if membership is not None else None,
            no_cache=no_cache,
            provider=provider,
            ttl=ttl,
            max_workers=max_workers,
            dry_run=effective_dry_run,
            adjusted=adjusted,
            adjusted_ohlc=adjusted_ohlc,
            strict=strict,
            cross_check=cross_check,
            interval=interval,
            before=before,
            limit=limit,
        )
        if interval == "1d" and range_ in _SESSION_RANGES and response["status"] == "success":
            sessions = _SESSION_RANGES[range_]
            bars = response["metadata"].get("bars")  # absent for a multi-symbol batch
            response["metadata"].update(
                {
                    "sessions_requested": sessions,
                    "bars_expected": sessions + 1,
                    # Fewer bars than expected: a recent listing or a missing session.
                    "short_history": bars < sessions + 1 if bars is not None else None,
                }
            )
        if response["status"] == "error":
            print_json(response)
            raise typer.Exit(2)
        if effective_dry_run:
            print_json(response)
        else:
            _emit(response, fmt)
    except FinanceError as exc:
        _error_exit("price", exc)


# ---------------------------------------------------------------------------
# quote — Type B
# ---------------------------------------------------------------------------


@app.command()
def quote(
    symbol: str = typer.Argument(..., help="Ticker symbol, e.g. AAPL"),
    no_cache: bool = no_cache_option(),
    enrich: bool = typer.Option(
        True,
        "--enrich/--no-enrich",
        help="Fill missing quote fields from a secondary provider (enabled by default).",
    ),
    provider: str | None = typer.Option(None, "--provider", help=_HELP_PROVIDER),
    fmt: str = output_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help=_HELP_DRY_RUN),
) -> None:
    """
    Fetch the current market quote. Type B endpoint — always fetched with
    30-second TTL regardless of cache state.

    WHEN TO USE
      Real-time price checks, alerts, live monitoring.

    WHEN NOT TO USE
      For historical OHLCV bars use `ofclient price`.

    EXAMPLES
      ofclient quote AAPL
      ofclient quote TSLA --format table
    """
    if "," in symbol or any(c.isspace() for c in symbol):
        _error_exit(
            "quote",
            InvalidArgumentError(
                f"'{symbol}' looks like multiple symbols. "
                "Use `ofclient quotes SYM1 SYM2 ...` for batch quotes."
            ),
        )
        return

    effective_dry_run = dry_run or _env_bool("OFCLIENT_DRY_RUN")
    if effective_dry_run:
        from onefinance.cache.keys import make_key

        client = _make_client(config)
        _dry_run_response(
            "quote",
            make_key("quote" if enrich else "quote_unenriched", symbol=normalize_symbol(symbol)),
            client,
            no_cache=no_cache,
            quote_symbol=normalize_symbol(symbol),
            enrich=enrich,
        )
        return

    try:
        client = _make_client(config)
        q = client.get_quote(
            symbol,
            no_cache=no_cache,
            provider=provider,
            enrich=enrich,
        )
        data = q.model_dump(mode="json")
        data["price_age_seconds"] = _price_age_seconds(q.timestamp)
        envelope = make_envelope(
            "quote",
            data,
            {
                "source": q.source,
                "enriched": enrich,
                "volume_status": "reported" if q.volume else "zero_or_unavailable",
                "rows": 1,
            },
        )
        _emit(envelope, fmt)
    except FinanceError as exc:
        _error_exit("quote", exc)


@app.command()
def quotes(
    symbols: list[str] = typer.Argument(
        ..., help="Space- or comma-separated tickers, e.g. AAPL MSFT or AAPL,MSFT"
    ),
    enrich: bool = typer.Option(
        False,
        "--enrich/--no-enrich",
        help="Enrich each quote using single-symbol routing (extra calls).",
    ),
    no_cache: bool = no_cache_option(),
    provider: str | None = typer.Option(None, "--provider", help=_HELP_PROVIDER),
    fmt: str = output_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help=_HELP_DRY_RUN),
) -> None:
    """
    Fetch current market quotes for multiple symbols as a batch.

    EXAMPLES
      ofclient quotes AAPL MSFT GOOG
      ofclient quotes AAPL,MSFT,GOOG
      ofclient quotes AAPL MSFT TSLA --format table
    """
    try:
        symbols = [normalize_symbol(item) for arg in symbols for item in arg.split(",")]
    except InvalidArgumentError as exc:
        _error_exit("quotes", exc)

    effective_dry_run = dry_run or _env_bool("OFCLIENT_DRY_RUN")
    if effective_dry_run:
        from onefinance.cache.keys import make_key

        client = _make_client(config)
        for sym in symbols:
            _dry_run_response(
                "quotes",
                make_key("quote" if enrich else "quote_unenriched", symbol=sym),
                client,
                no_cache=no_cache,
                quote_symbol=sym,
                enrich=enrich,
            )
        return

    try:
        client = _make_client(config)
        results = client.get_quotes(
            symbols,
            no_cache=no_cache,
            provider=provider,
            enrich=enrich,
        )

        valid_data = []
        errors = {}
        details = {}
        for sym, res in zip(symbols, results):
            if isinstance(res, FinanceError):
                errors[sym] = res.message
                details[sym] = res.to_dict()
            else:
                item = res.model_dump(mode="json")
                item["price_age_seconds"] = _price_age_seconds(res.timestamp)
                valid_data.append(item)

        if not valid_data and errors:
            first = next(r for r in results if isinstance(r, FinanceError))
            if len(details) == 1:
                _error_exit("quotes", first)
            summary = current_metadata()
            envelope = make_batch_error("quotes", details, summary)
            if all(error == first.to_dict() for error in details.values()):
                envelope["error"].update(first.to_dict())
            print_json(envelope)
            raise typer.Exit(2)

        envelope = make_envelope(
            "quotes",
            valid_data,
            {
                "rows": len(valid_data),
                "error_details": details,
                "zero_or_unavailable_volume": [
                    row["symbol"] for row in valid_data if not row["volume"]
                ],
                "errors": errors if errors else None,
            },
        )
        _emit(envelope, fmt)
    except FinanceError as exc:
        _error_exit("quotes", exc)


# ---------------------------------------------------------------------------
# financials — Type A
# ---------------------------------------------------------------------------

_VALID_STATEMENTS = {"income", "balance", "cashflow"}
_VALID_PERIODS = {"annual", "quarterly", "ytd", "discrete", "ltm"}


@app.command()
def identity(
    symbols: list[str] = typer.Argument(..., help="Space- or comma-separated tickers."),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """Check issuer and listing identity before batching research or comparisons.
    Inspect shared CIKs, listing aliases, share classes, ADR ratios and warnings.
    Before the first annual filing, check the latest 10-Q or 8-K cover.

    EXAMPLES
      ofclient identity GOOG GOOGL
      ofclient identity BABA TSM --fields rows.0.ordinary_shares_per_ads
    """
    try:
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_identity(
                [s for arg in symbols for s in arg.split(",")], no_cache=no_cache
            )
        _emit(
            make_envelope(
                "identity",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("identity", exc)


@app.command()
def adjustments(
    symbol: str = typer.Argument(..., help="Ticker symbol."),
    limit: int = typer.Option(
        3, min=1, max=20, help="Maximum periods, prioritizing disclosed ends."
    ),
    period: str | None = typer.Option(
        None,
        "--period",
        help="Quarterly with --release, otherwise saved period or annual.",
    ),
    disclosure_file: str | None = typer.Option(
        None, "--disclosures", help="JSON file with signed, cited issuer reconciliations."
    ),
    release: str | None = typer.Option(
        None, "--release", help="Item 2.02 filing, latest or an SEC accession."
    ),
    exhibit: str | None = typer.Option(
        None, "--exhibit", help="Release exhibit name, defaults to EX-99.1."
    ),
    interval: str | None = typer.Option(
        None,
        "--interval",
        help="Comma-separated verified intervals, e.g. Q4 2026=2026-10-01/2026-12-31.",
    ),
    with_guidance: bool = typer.Option(
        False, "--with-guidance", help="Check guidance in the same exhibit. Implied by --interval."
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """Compare vendor data with optional issuer EPS, EBIT and EBITDA disclosures.
    Supply signed adjustments in whole currency units or per diluted share.
    Inspect exclusions, citations and residuals. Vendor normalization is separate.
    repeated_adjustments groups nonzero items across reconciled fiscal ends.

    EXAMPLES
      ofclient adjustments MSFT --limit 1
      ofclient adjustments CRM --release latest --with-guidance
    """
    try:
        from pathlib import Path

        disclosures = None
        if disclosure_file:
            try:
                disclosures = json.loads(Path(disclosure_file).read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise InvalidArgumentError("Cannot read disclosure JSON.") from exc
            if not isinstance(disclosures, (list, dict)):
                raise InvalidArgumentError("Supply a disclosure array or saved reconciliations.")
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_adjustments(
                symbol,
                limit=limit,
                period=period,
                disclosures=disclosures,
                no_cache=no_cache,
                release=release,
                exhibit=exhibit,
                interval=interval,
                with_guidance=with_guidance,
            )
        _emit(
            make_envelope(
                "adjustments",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("adjustments", exc)


@app.command()
def trends(
    symbol: str = typer.Argument(..., help="Ticker symbol."),
    limit: int = typer.Option(
        3, min=1, max=20, help="Latest fiscal years and discrete quarters per frequency."
    ),
    quality: bool = typer.Option(
        False,
        "--quality",
        help="Cited earnings and cash bridges, accruals, cash cycle and consecutive quarters. "
        "May fetch SEC filings to check cash adjustments.",
    ),
    allocation: bool = typer.Option(
        False,
        "--allocation",
        help="Compare cash uses to FCF. Check net share changes and split evidence.",
    ),
    debt_notes: bool = typer.Option(
        False,
        "--debt-notes",
        help="Check incomplete ROIC debt and lease overlap in the cited annual filings. "
        "May fetch SEC filings.",
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """Measure annual and quarterly growth, margins, returns and cash conversion.

    EXAMPLES
      ofclient trends MSFT --limit 1
      ofclient trends AAPL --limit 1 --fields periods.0.roic_debt
      ofclient trends MSFT --debt-notes --limit 2 --fields periods.*.roic_debt
      ofclient trends AAPL --quality --limit 4 --fields quality.quarters
      ofclient trends MSFT --quality --limit 4 --fields quality.periods.0.net_to_cash
      ofclient trends AAPL --allocation --limit 1 --fields allocation.-1.share_basis
    """
    try:
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_trends(
                symbol,
                limit=limit,
                no_cache=no_cache,
                quality=quality,
                allocation=allocation,
                debt_notes=debt_notes,
            )
        _emit(
            make_envelope(
                "trends", result.model_dump(mode="json"), {**activity.metadata, **result.metadata()}
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("trends", exc)


@app.command()
def wacc(
    symbol: str = typer.Argument(..., help="Ticker symbol."),
    equity_premium: float = typer.Option(
        ..., "--equity-premium", help="Required equity risk premium as a fraction."
    ),
    benchmark: str = typer.Option("SPY", "--benchmark", help="Market benchmark for daily beta."),
    market_debt: float | None = typer.Option(
        None, "--market-debt", help="Market value of debt in USD. Defaults to year-end book debt."
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """Estimate USD WACC with a supplied equity premium fraction and 252-session beta.

    EXAMPLES
      ofclient wacc MSFT --equity-premium 0.05
    """
    try:
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_wacc(
                symbol,
                equity_premium=equity_premium,
                benchmark=benchmark,
                market_debt=market_debt,
                no_cache=no_cache,
            )
        _emit(
            make_envelope(
                "wacc",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("wacc", exc)


@app.command()
def dcf_model(
    symbol: str = typer.Argument(..., help="Ticker symbol."),
    base_fcf: float = typer.Option(
        ..., "--base-fcf", help="Positive year-zero unlevered FCF in USD."
    ),
    growth: list[float] = typer.Option(
        ..., "--growth", help="Annual growth fraction. Repeat once per forecast year."
    ),
    wacc: float = typer.Option(..., "--wacc", help="Discount rate as a fraction."),
    terminal_growth: float = typer.Option(
        ..., "--terminal-growth", help="Perpetual growth fraction below WACC."
    ),
    net_debt: float = typer.Option(..., "--net-debt", help="Debt less cash in USD."),
    shares: float = typer.Option(
        ..., "--shares", help="Diluted share count on the same scale as FCF."
    ),
    price: float = typer.Option(
        ..., "--price", help="Observed price per share in USD for reverse DCF."
    ),
    compare: bool = typer.Option(
        False, "--compare", help="Also request the independent provider DCF."
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """Discount annual FCF, vary rates and solve for price-implied growth. Use fractions.

    EXAMPLES
      ofclient dcf-model MSFT --base-fcf 100 --growth 0.08 --growth 0.06 \
        --wacc 0.1 --terminal-growth 0.02 --net-debt 50 --shares 10 --price 120
    """
    try:
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_dcf_model(
                symbol,
                base_fcf=base_fcf,
                growth=growth,
                wacc=wacc,
                terminal_growth=terminal_growth,
                net_debt=net_debt,
                shares=shares,
                price=price,
                compare=compare,
                no_cache=no_cache,
            )
        _emit(
            make_envelope(
                "dcf-model",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("dcf-model", exc)


@app.command()
def risk(
    path: str = typer.Option(
        ..., "--input", help="JSON with currency, portfolio shocks and/or a trade."
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(None, envvar="OFCLIENT_CONFIG", help=_HELP_CONFIG),
) -> None:
    """Apply supplied shocks to signed position P&L per +1 factor unit.

    Use equity_pct, rates_bp, fx_pct and volatility_pp for sensitivities
    and changes. A missing exposure under stress leaves total pnl null.

    Include trade to compare partial fills, full fills, slippage and gap
    losses. Set as_of for ATR and optional through for daily order ambiguity.
    This is a read-only calculation.

    EXAMPLES
      ofclient risk --input risk.json
      ofclient risk --input trade.json --fields trade.fills
      ofclient risk --input risk.json --fields scenarios.0.contributions
    """
    from pathlib import Path

    try:
        inputs = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise InvalidArgumentError("Cannot read risk JSON.") from exc
    result = _make_client(config).get_risk_scenarios(inputs=inputs, no_cache=no_cache)
    _emit(
        make_envelope("risk", result.model_dump(mode="json"), result.metadata()), fmt, fields=fields
    )


@app.command()
def portfolio(
    path: str = typer.Option(
        ..., "--input", help="JSON with weights, window, rebalancing and optional cash flows."
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(None, envvar="OFCLIENT_CONFIG", help=_HELP_CONFIG),
) -> None:
    """Explain portfolio return, drift, benchmark attribution and risk in USD.

    Required: currency, start, end, rebalance (none, monthly or quarterly) and
    holdings with symbol and weight. Weights plus cash_weight equal 1.
    Add initial_value and flows for money-weighted returns. Add a group per
    holding and benchmark_groups for allocation and selection effects.

    Inspect excluded first. An unpriced holding leaves portfolio returns null.

    EXAMPLES
      ofclient portfolio --input portfolio.json
      ofclient portfolio --input portfolio.json --fields holdings,risk,concentration
      ofclient portfolio --input portfolio.json --fields money_weighted,attribution
    """
    from pathlib import Path

    try:
        inputs = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise InvalidArgumentError("Cannot read portfolio JSON.") from exc
    result = _make_client(config).get_portfolio_performance(inputs=inputs, no_cache=no_cache)
    _emit(
        make_envelope("portfolio", result.model_dump(mode="json"), result.metadata()),
        fmt,
        fields=fields,
    )


@app.command()
def futures(
    path: str = typer.Option(
        ..., "--input", help="JSON with contracts, optional series and basis tolerance."
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(None, envvar="OFCLIENT_CONFIG", help=_HELP_CONFIG),
) -> None:
    """Futures contract reference, roll identity and settlement basis.

    Required: contracts [{symbol}]. Add spot_symbol for basis, spec for
    caller-sourced multiplier/tick/settlement/deliverable terms, roll for
    the continuous-series switch rule and adjustment method, and
    adjusted_deliverables for dated deliverable changes. Unsupplied spec
    fields stay null; no exchange specification is inferred. Series with
    different or unknown roll logic are incompatible and must not be
    spliced. Basis needs aligned quote timestamps.

    EXAMPLES
      ofclient futures --input futures.json
      ofclient futures --input futures.json --fields contracts,compatibility
    """
    from pathlib import Path

    try:
        inputs = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise InvalidArgumentError("Cannot read futures JSON.") from exc
    result = _make_client(config).get_futures_reference(inputs=inputs, no_cache=no_cache)
    _emit(
        make_envelope("futures", result.model_dump(mode="json"), result.metadata()),
        fmt,
        fields=fields,
    )


@app.command("fund-lookthrough")
def fund_lookthrough(
    path: str = typer.Option(
        ..., "--input", help="JSON with funds, optional direct holdings and dates."
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(None, envvar="OFCLIENT_CONFIG", help=_HELP_CONFIG),
) -> None:
    """Fund look-through: overlap, issuer and sector concentration.

    Required: funds [{symbol, weight_pct}] (omit every weight_pct for
    equal weights). Add direct_holdings, as_of, stale_after_days and
    top_n. Provider constituents are top positions only (Yahoo top 10,
    undated); caller constituents with constituents_as_of replace them.
    Partial holdings report observed and residual weight and are never
    renormalized; overlap min basis is a lower bound.

    EXAMPLES
      ofclient fund-lookthrough --input funds.json
      ofclient fund-lookthrough --input funds.json --fields overlaps,concentration
    """
    from pathlib import Path

    try:
        inputs = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise InvalidArgumentError("Cannot read fund look-through JSON.") from exc
    result = _make_client(config).get_fund_lookthrough(inputs=inputs, no_cache=no_cache)
    _emit(
        make_envelope("fund-lookthrough", result.model_dump(mode="json"), result.metadata()),
        fmt,
        fields=fields,
    )


@app.command()
def allocation(
    path: str = typer.Option(
        ..., "--input", help="JSON with holdings, bounds, window and assumptions."
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(None, envvar="OFCLIENT_CONFIG", help=_HELP_CONFIG),
) -> None:
    """Compare current weights with optimized allocation scenarios.

    Required: currency USD, start and end sessions, holdings with symbol
    and weight (plus cash_weight they equal 1). Optional per-holding
    min_weight/max_weight bounds, risk_free_rate, covariance method
    (sample or shrinkage), expected returns (historical or caller),
    holdout_fraction and frontier_points. Estimates are in-sample;
    realized holdout performance is separate. Infeasible bounds report
    feasible=false with the conflicting totals and no scenarios.

    EXAMPLES
      ofclient allocation --input allocation.json
      ofclient allocation --input allocation.json --fields scenarios,frontier
    """
    from pathlib import Path

    try:
        inputs = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise InvalidArgumentError("Cannot read allocation JSON.") from exc
    result = _make_client(config).get_portfolio_allocation(inputs=inputs, no_cache=no_cache)
    _emit(
        make_envelope("allocation", result.model_dump(mode="json"), result.metadata()),
        fmt,
        fields=fields,
    )


@app.command()
def scenarios(
    symbol: str = typer.Argument(..., help="Ticker symbol."),
    path: str = typer.Option(
        ..., "--cases", help="JSON file containing bear, base, bull and optional prior."
    ),
    metric: str = typer.Option("pe_ratio", "--metric", help="pe_ratio or ev_to_ebitda."),
    peers: list[str] | None = typer.Option(
        None, "--peer", help="Repeat for peer quartiles when multiples are omitted."
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """Bridge bear, base and bull prices using total earnings, shares and multiples.

    EXAMPLES
      ofclient scenarios ABC --cases cases.json
    """
    try:
        from pathlib import Path

        try:
            cases = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise InvalidArgumentError("Cannot read scenario JSON.") from exc
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_scenarios(
                symbol, cases=cases, metric=metric, peers=peers, no_cache=no_cache
            )
        _emit(
            make_envelope(
                "scenarios",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("scenarios", exc)


@app.command()
def bands(
    symbol: str = typer.Argument(..., help="Ticker symbol."),
    metric: str = typer.Option(
        "pe_ratio",
        "--metric",
        help="pe_ratio, price_to_sales, pb_ratio, fcf_yield, forward_pe, "
        "ev_to_sales or ev_to_ebitda.",
    ),
    months: int = typer.Option(
        60, "--months", min=1, max=120, help="Monthly samples including the latest settled close."
    ),
    path: str | None = typer.Option(
        None, "--vintages", help="JSON file with same-session NTM EPS observations."
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """Compare monthly valuation samples using then-public facts or dated NTM EPS.

    EXAMPLES
      ofclient bands MSFT --months 12
    """
    try:
        from pathlib import Path

        try:
            vintages = json.loads(Path(path).read_text(encoding="utf-8")) if path else None
        except (OSError, ValueError) as exc:
            raise InvalidArgumentError("Cannot read estimate vintages.") from exc
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_bands(
                symbol, metric=metric, months=months, vintages=vintages, no_cache=no_cache
            )
        _emit(
            make_envelope(
                "bands",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("bands", exc)


@app.command()
def ntm(
    symbol: str = typer.Argument(..., help="Ticker symbol."),
    provider: str | None = typer.Option(None, "--provider", help=_HELP_PROVIDER),
    last_reported: str | None = typer.Option(
        None, "--last-reported", help="Last reported fiscal quarter end YYYY-MM-DD."
    ),
    path: str | None = typer.Option(
        None, "--input", help="Saved estimates JSON. Provide --last-reported for dated rows."
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """Sum four unreported quarters per metric and keep FY1 and FY2 separate.

    EXAMPLES
      ofclient ntm MSFT
    """
    try:
        from pathlib import Path

        estimates = None
        if path:
            try:
                raw = json.loads(Path(path).read_text(encoding="utf-8"))
                estimates = raw.get("data") if isinstance(raw, dict) else raw
            except (OSError, ValueError) as exc:
                raise InvalidArgumentError("Cannot read estimates JSON.") from exc
            if not isinstance(estimates, list):
                raise InvalidArgumentError("Expected estimates rows.")
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_ntm(
                symbol,
                provider=provider,
                last_reported=last_reported,
                estimates=estimates,
                no_cache=no_cache,
            )
        _emit(
            make_envelope(
                "ntm",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("ntm", exc)


@app.command()
def revisions(
    symbol: str = typer.Argument(..., help="Ticker symbol."),
    provider: str | None = typer.Option(None, "--provider", help=_HELP_PROVIDER),
    path: str | None = typer.Option(
        None, "--input", help="Saved estimates JSON for the current observation."
    ),
    archive: str | None = typer.Option(
        None, "--archive", help="Directory of immutable estimate snapshots."
    ),
    record: bool = typer.Option(False, "--record", help="Append the daily snapshot to --archive."),
    release_at: str | None = typer.Option(
        None, "--release-at", help="Record a pre-release snapshot for an ISO timestamp with offset."
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """Compare dated consensus for the same fiscal period over 7, 30 and 90 days.

    EXAMPLES
      ofclient revisions MSFT --provider alpha_vantage
    """
    try:
        from pathlib import Path

        from onefinance.core.revisions import read_archive, save_snapshot

        if record and not archive:
            raise InvalidArgumentError("--record requires --archive.")
        if release_at and not record:
            raise InvalidArgumentError("--release-at requires --record.")
        history = read_archive(Path(archive), symbol) if archive else None
        estimates = None
        if path:
            try:
                raw = json.loads(Path(path).read_text(encoding="utf-8"))
                estimates = raw.get("data") if isinstance(raw, dict) else raw
            except (OSError, ValueError) as exc:
                raise InvalidArgumentError("Cannot read estimates JSON.") from exc
            if not isinstance(estimates, list):
                raise InvalidArgumentError("Expected estimates rows.")
        if record:
            no_cache = True
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_revisions(
                symbol,
                provider=provider,
                estimates=estimates,
                history=history,
                release_at=release_at,
                no_cache=no_cache,
            )
        metadata = {**activity.metadata, **result.metadata()}
        data = result.model_dump(mode="json")
        if fields is not None:
            from onefinance.cli.views import select_fields

            data = select_fields(data, fields)
            metadata["fields"] = [key.strip() for key in fields.split(",")]
        if record and archive:
            if metadata.get("cache_status") == "stale":
                raise InvalidArgumentError("Cannot archive a stale fallback.")
            metadata["recorded"] = save_snapshot(Path(archive), result.snapshot).name
        _emit(make_envelope("revisions", data, metadata), fmt)
    except FinanceError as exc:
        _error_exit("revisions", exc)


@app.command()
def earnings_preview(
    symbol: str = typer.Argument(..., help="Ticker symbol."),
    peers: list[str] | None = typer.Option(
        None, "--peer", help="Repeat for up to eight peers. Defaults to three suggestions."
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """Preview the report date, consensus, eight quarters, peer prints and ATM risk.

    The straddle expires after the reaction session and includes non-event time.
    Inspect bid_move_pct, ask_move_pct, warnings and skipped_expiries.

    EXAMPLES
      ofclient earnings-preview MSFT --peer AAPL
      ofclient earnings-preview AAPL --fields event_risk,skipped_expiries
    """
    try:
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_earnings_preview(symbol, peers=peers, no_cache=no_cache)
        _emit(
            make_envelope(
                "earnings-preview",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("earnings-preview", exc)


@app.command()
def earnings_review(
    symbol: str = typer.Argument(..., help="Ticker symbol."),
    path: str | None = typer.Option(None, "--input", help="JSON file of dated, cited inputs."),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """Compare results to cited pre-release consensus, guidance and model inputs.

    EXAMPLES
      ofclient earnings-review ABC --input release.json
    """
    try:
        from pathlib import Path

        try:
            inputs = (
                json.loads(Path(path).read_text(encoding="utf-8")) if path is not None else None
            )
        except (OSError, ValueError) as exc:
            raise InvalidArgumentError("Cannot read input JSON.") from exc
        if path is not None and not isinstance(inputs, dict):
            raise InvalidArgumentError("Expected a JSON object.")
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_earnings_review(symbol, inputs=inputs, no_cache=no_cache)
        _emit(
            make_envelope(
                "earnings-review",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("earnings-review", exc)


@app.command()
def reactions(
    symbol: str = typer.Argument(..., help="Ticker symbol."),
    benchmark: str = typer.Option("SPY", "--benchmark", help="Benchmark ticker."),
    limit: int = typer.Option(8, "--limit", min=1, max=40, help="Latest dated reports."),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """Measure earnings gaps and 1, 5 and 20-session returns against a benchmark.

    EXAMPLES
      ofclient reactions MSFT --benchmark SPY
    """
    try:
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_reactions(
                symbol, benchmark=benchmark, limit=limit, no_cache=no_cache
            )
        _emit(
            make_envelope(
                "reactions",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("reactions", exc)


@app.command()
def model_diff(
    symbol: str = typer.Argument(..., help="Ticker symbol."),
    old: str = typer.Option(
        ..., "--baseline", help="Prior model, saved model-diff or dated estimates snapshot."
    ),
    new: str = typer.Option(..., "--current", help="Current model or dated estimates snapshot."),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """Trace model revisions, new actuals, margins and valuation to cited cells.

    EXAMPLES
      ofclient model-diff ABC --baseline before.json --current after.json
    """
    try:
        from pathlib import Path

        try:
            baseline, current = [
                json.loads(Path(p).read_text(encoding="utf-8")) for p in (old, new)
            ]
        except (OSError, ValueError) as exc:
            raise InvalidArgumentError("Cannot read model versions.") from exc
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_model_diff(
                symbol, baseline=baseline, current=current, no_cache=no_cache
            )
        _emit(
            make_envelope(
                "model-diff",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("model-diff", exc)


@app.command()
def guidance(
    symbol: str = typer.Argument(..., help="Ticker symbol."),
    path: str | None = typer.Option(None, "--input", help="JSON file of dated, cited inputs."),
    release: str | None = typer.Option(
        None, "--release", help="Item 2.02 filing, latest or an SEC accession."
    ),
    exhibit: str | None = typer.Option(
        None, "--exhibit", help="Release exhibit name, defaults to EX-99.1."
    ),
    interval: str | None = typer.Option(
        None,
        "--interval",
        help="Comma-separated verified intervals, e.g. Q4 2026=2026-10-01/2026-12-31.",
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """Extract cited guidance ranges, revisions, consensus gaps and residual quarters.

    EXAMPLES
      ofclient guidance ABC --input guidance.json
      ofclient guidance PLTR --release latest
    """
    try:
        from pathlib import Path

        inputs = None
        if path is not None:
            try:
                inputs = json.loads(Path(path).read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise InvalidArgumentError("Cannot read input JSON.") from exc
            if not isinstance(inputs, dict):
                raise InvalidArgumentError("Expected a JSON object.")
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_guidance(
                symbol,
                inputs=inputs,
                no_cache=no_cache,
                release=release,
                exhibit=exhibit,
                interval=interval,
            )
        _emit(
            make_envelope(
                "guidance",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("guidance", exc)


@app.command()
def exhibits(
    symbol: str = typer.Argument(..., help="Ticker symbol."),
    accession: str | None = typer.Option(
        None, "--accession", help="EDGAR accession, with or without dashes."
    ),
    item: str | None = typer.Option(None, "--item", help="Filter EDGAR item numbers, e.g. 2.02."),
    exhibit: str | None = typer.Option(
        None, "--exhibit", help="Exact exhibit type such as EX-99.1."
    ),
    offset: int = typer.Option(0, min=0, help="Start at this character offset."),
    max_chars: int = typer.Option(4000, min=1, max=50000, help="Maximum characters per page."),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """Index 8-K attachments and page through a primary item or named exhibit.

    EXAMPLES
      ofclient exhibits NVDA --item 2.02 --exhibit EX-99.1
    """
    try:
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_exhibits(
                symbol,
                accession=accession,
                item=item,
                exhibit=exhibit,
                offset=offset,
                max_chars=max_chars,
                no_cache=no_cache,
            )
        _emit(
            make_envelope(
                "exhibits",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("exhibits", exc)


@app.command()
def reconciliations(
    symbol: str = typer.Argument(..., help="Ticker symbol."),
    accession: str | None = typer.Option(
        None, "--accession", help="EDGAR accession, with or without dashes."
    ),
    exhibit: str = typer.Option(
        "EX-99.1", "--exhibit", help="Release exhibit type in an Item 2.02 filing."
    ),
    period: str = typer.Option("quarterly", "--period", help="Select quarterly or annual columns."),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """Verify basic EPS, diluted EPS, net income, EBIT and EBITDA bridges by column.

    EXAMPLES
      ofclient reconciliations CRM --period quarterly
      ofclient reconciliations KO --accession 0001628280-26-067403
    """
    try:
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_reconciliations(
                symbol, accession=accession, exhibit=exhibit, period=period, no_cache=no_cache
            )
        _emit(
            make_envelope(
                "reconciliations",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("reconciliations", exc)


@app.command()
def release_guidance(
    symbol: str = typer.Argument(..., help="Ticker symbol."),
    accession: str | None = typer.Option(
        None, "--accession", help="EDGAR accession, with or without dashes."
    ),
    exhibit: str = typer.Option(
        "EX-99.1", "--exhibit", help="Release exhibit type in an Item 2.02 filing."
    ),
    interval: str | None = typer.Option(
        None,
        "--interval",
        help="Comma-separated verified intervals, e.g. Q4 2026=2026-10-01/2026-12-31.",
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """Locate guidance in 8-K prose and tables. Inspect candidate cell coordinates.

    For multiple periods, supply --interval 'LABEL=START/END,LABEL=START/END'.

    EXAMPLES
      ofclient release-guidance PLTR
    """
    try:
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_release_guidance(
                symbol, accession=accession, exhibit=exhibit, interval=interval, no_cache=no_cache
            )
        _emit(
            make_envelope(
                "release-guidance",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("release-guidance", exc)


@app.command()
def filing_diff(
    symbol: str = typer.Argument(..., help="Ticker symbol."),
    form: str = typer.Option("10-K", "--form", help="Compare two 10-K or two 10-Q reports."),
    section: str = typer.Option(
        "risk_factors",
        "--section",
        help="risk_factors, mda, financial_statements, legal_proceedings or market_risk.",
    ),
    before: str | None = typer.Option(
        None, "--before", help="Earlier accession (defaults to preceding filing)."
    ),
    before_cik: str | None = typer.Option(
        None,
        "--before-cik",
        help="Earlier filer CIK. Requires --before. Check succession separately.",
    ),
    after: str | None = typer.Option(None, "--after", help="Later accession (defaults to latest)."),
    offset: int = typer.Option(0, "--offset", help="Zero-based first change."),
    limit: int = typer.Option(20, "--limit", help="Maximum changes per page (1 to 100)."),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """Compare passages in two 10-K or 10-Q filing sections.

    EXAMPLES
      ofclient filing-diff AAPL --section mda
    """
    try:
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_filing_diff(
                symbol,
                form=form,
                section=section,
                before=before,
                before_cik=before_cik,
                after=after,
                offset=offset,
                limit=limit,
                no_cache=no_cache,
            )
        _emit(
            make_envelope(
                "filing-diff",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("filing-diff", exc)


@app.command()
def filing_tables(
    symbol: str = typer.Argument(..., help="Ticker symbol."),
    accession: str | None = typer.Option(
        None, "--accession", help="EDGAR accession, with or without dashes."
    ),
    form: str = typer.Option(
        "10-K", "--form", help="Comma-separated forms from 10-K, 10-Q, 8-K, S-1, S-1/A, 424B4."
    ),
    filings: int = typer.Option(1, "--filings", help="Search the latest 1 to 5 reports."),
    query: str | None = typer.Option(
        None, "--query", help="Literal search, or an exact metric key for scope metrics."
    ),
    scope: str = typer.Option("tables", "--scope", help="tables, text, segments, metrics or debt."),
    table: int | None = typer.Option(
        None, "--table", help="Zero-based table number in the report."
    ),
    offset: int = typer.Option(0, "--offset", help="Skip cells, snippets or groups."),
    limit: int = typer.Option(30, "--limit", help="Return 1 to 200 cells, snippets or groups."),
    shock_bps: float | None = typer.Option(
        None, "--shock-bps", help="Debt only. Annual rate change in basis points (default +100)."
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """Search SEC tables, text, segments, operating metrics or debt with citations.

    EXAMPLES
      ofclient filing-tables AAPL --query sales --limit 5
      ofclient filing-tables AAPL --scope segments --filings 2
      ofclient filing-tables NVDA --scope segments --query operating_income
      ofclient filing-tables CRWD --scope metrics --query arr
      ofclient filing-tables SNOW --scope metrics --query rpo
      ofclient filing-tables MSFT --scope metrics --query rpo --fields metrics.0.narrative_values
      ofclient filing-tables AAPL --scope debt --shock-bps 150
      ofclient filing-tables PEP --scope debt --fields debt.0.foreign_face_amounts
      ofclient filing-tables DIS --scope debt --fields debt.0.swap_exposures
      ofclient filing-tables CMG --scope debt --fields debt.0.covenant_tests
    """
    try:
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_filing_tables(
                symbol,
                form=form,
                accession=accession,
                filings=filings,
                query=query,
                scope=scope,
                table=table,
                offset=offset,
                limit=limit,
                no_cache=no_cache,
                shock_bps=shock_bps,
            )
        _emit(
            make_envelope(
                "filing-tables",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("filing-tables", exc)


@app.command()
def drivers(
    symbol: str = typer.Argument(..., help="Ticker symbol."),
    limit: int = typer.Option(
        5, min=1, max=5, help="Latest annual periods, subject to Yahoo coverage."
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """Inspect annual EBIT, tax, reinvestment and unlevered free cash flow.

    EXAMPLES
      ofclient drivers MSFT --limit 1
    """
    try:
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_drivers(symbol, limit=limit, no_cache=no_cache)
        _emit(
            make_envelope(
                "drivers",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("drivers", exc)


@app.command()
def shares(
    symbol: str = typer.Argument(..., help="Ticker with annual EDGAR statements."),
    limit: int = typer.Option(3, min=1, max=20, help="Latest regular fiscal years."),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """Compare ending and weighted shares, dilution, split events and EPS checks.
    Share activity lines can overlap. Inspect warnings and accession evidence.

    EXAMPLES
      ofclient shares MSFT --limit 1
      ofclient shares NVDA --fields periods.0.dilution_pct
    """
    try:
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_share_bridge(symbol, limit=limit, no_cache=no_cache)
        _emit(
            make_envelope(
                "shares", result.model_dump(mode="json"), {**activity.metadata, **result.metadata()}
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("shares", exc)


@app.command()
def statement_check(
    symbol: str = typer.Argument(..., help="Ticker symbol."),
    statement: str = typer.Option("income", help="income|balance|cashflow"),
    period: str = typer.Option("annual", help="annual|quarterly"),
    primary: str = typer.Option("edgar", help="First forced statement provider."),
    secondary: str | None = typer.Option(
        None, help="Second provider. Prefer FMP then Yahoo when configured."
    ),
    limit: int = typer.Option(2, min=1, max=20, help="Latest periods per provider."),
    tolerance_pct: float = typer.Option(
        0.5, min=0, max=100, help="Percent of the larger absolute value."
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """Compare independent statements by fiscal end with source citations.
    Differences are primary minus secondary. Inspect unmatched periods and exclusions.
    Calendar links require matching evidence on a second EDGAR and Yahoo statement.

    EXAMPLES
      ofclient statement-check AAPL --secondary fmp --limit 1
      ofclient statement-check MSFT --statement balance --secondary yfinance
    """
    try:
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_statement_check(
                symbol,
                statement,
                period,
                primary=primary,
                secondary=secondary,
                limit=limit,
                tolerance_pct=tolerance_pct,
                no_cache=no_cache,
            )
        _emit(
            make_envelope(
                "statement-check",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("statement-check", exc)


@app.command()
def financials(
    symbol: str = typer.Argument(..., help="Ticker symbol, e.g. AAPL"),
    statement: str = typer.Option("income", "--statement", help="income|balance|cashflow"),
    period: str = typer.Option("annual", "--period", help="annual|quarterly|ytd|discrete|ltm"),
    limit: int | None = typer.Option(
        None, "--limit", "-n", help="Max number of periods to return (most recent first)"
    ),
    as_of: str | None = typer.Option(
        None, help="EDGAR facts available by the last completed US session through YYYY-MM-DD."
    ),
    vintages: bool = typer.Option(
        False,
        "--vintages",
        help="Include eligible EDGAR observations per field and selected citations.",
    ),
    prospectus: bool = typer.Option(
        False,
        "--prospectus",
        help="Add cited actuals from the latest eligible S-1, S-1/A or 424B4 to EDGAR reports.",
    ),
    citations: bool = typer.Option(
        False, "--citations", help="Include per-field provider sources, raw values and formulas."
    ),
    no_cache: bool = no_cache_option(),
    provider: str | None = typer.Option(None, "--provider", help=_HELP_PROVIDER),
    fmt: str = output_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help=_HELP_DRY_RUN),
) -> None:
    """
    Fetch financial statements (income, balance sheet, cash flow). Type A
    endpoint — cached 7 days.

    WHEN TO USE
      Fundamental analysis, DCF modeling, period-over-period comparisons.
      Income rows separate EBIT, operating income, pretax income, taxes,
      interest, preferred dividends and nonoperating items when available.
      Balance sheets distinguish receivable totals from trade accounts,
      gross and net PP&E, deferred revenue maturities and tax balances.
      Yahoo total_equity excludes minority interest. consolidated_equity includes it.
      EDGAR income and cash flows support ytd for cumulative data and
      discrete for individual quarters, including derived Q4 when possible.
      Use ltm for the latest twelve months or ending balances. Inspect
      ltm_coverage for included dates, methods and gaps per metric.
      --prospectus adds actual statement cells for recent IPOs. Use ytd
      for cumulative flows and quarterly for directly reported quarters.
      Check period_days for 52/53-week calendars and currency_confirmed for units.
      For discrete Q3 see prospectus_coverage for draft checks and gaps.
      Use --as-of for EDGAR facts known by 16:00 ET. Date-only filings
      enter the next session. --vintages includes revisions and citations.
      Use --provider edgar for 20-F and 6-K facts in the reporting currency
      and ordinary-share basis. These can be old, so check fiscal_date.
      Check period_basis for issuer vs calendar labels. Only sum discrete
      quarterly flows. A quarterly request can include period_kind=ytd.
      Productive asset purchases can include intangibles. Inspect
      cash_after_productive_asset_purchases separately from free_cash_flow.
      Capital expenditure is a positive outlay. Use --citations for original
      values and split basis. Check currency_confirmed and metadata.quality_issues.

    WHEN NOT TO USE
      For pre-computed ratios use `ofclient ratios`.

    EXAMPLES
      ofclient financials ANT --prospectus --period quarterly --limit 1
      ofclient financials AAPL --statement income --period annual
      ofclient financials AAPL --citations --limit 1
      ofclient financials AAPL --provider fmp --statement cashflow --citations --limit 1
      ofclient financials AAPL --provider edgar --period quarterly --limit 4
      ofclient financials AAPL --as-of 2024-11-01 --vintages --limit 2
      ofclient financials AAPL --statement cashflow --period discrete --citations --limit 4
      ofclient financials AAPL --period ltm --statement cashflow --as-of 2026-08-02 --citations
      ofclient financials MSFT --statement balance --period quarterly
    """
    if statement not in _VALID_STATEMENTS:
        _error_exit(
            "financials",
            InvalidArgumentError(
                f"Invalid statement '{statement}'. Allowed: income, balance, cashflow"
            ),
        )
    if period not in _VALID_PERIODS:
        _error_exit(
            "financials",
            InvalidArgumentError(
                f"Invalid period '{period}'. Allowed: annual, quarterly, ytd, discrete, ltm"
            ),
        )

    effective_dry_run = dry_run or _env_bool("OFCLIENT_DRY_RUN")
    if effective_dry_run:
        from onefinance.cache.keys import make_key
        from onefinance.core._statement_query import statement_query

        client = _make_client(config)
        try:
            params = statement_query(statement, period, provider, as_of, vintages, prospectus)
        except FinanceError as exc:
            _error_exit("financials", exc)
        key = make_key(
            "financials",
            symbol=normalize_symbol(symbol),
            date=date.today(),
            **params,
        )
        _dry_run_response("financials", key, client, no_cache=no_cache)
        return

    try:
        client = _make_client(config)
        results = client.get_financials(
            symbol,
            statement=statement,
            period=period,
            as_of=as_of,
            vintages=vintages,
            prospectus=prospectus,
            no_cache=no_cache,
            provider=provider,
        )
        if limit is not None and limit > 0:
            results = results[:limit]
        data = statement_records(results, citations or prospectus)
        source = results[0].source if results else "none"
        _emit(
            make_envelope(
                "financials",
                data,
                {"source": source, "rows": len(data), **statement_quality(results)},
            ),
            fmt,
        )
    except FinanceError as exc:
        _error_exit("financials", exc)


# ---------------------------------------------------------------------------
# info — Type A
# ---------------------------------------------------------------------------


@app.command()
def info(
    symbol: str = typer.Argument(..., help="Ticker symbol, e.g. AAPL"),
    no_cache: bool = no_cache_option(),
    provider: str | None = typer.Option(None, "--provider", help=_HELP_PROVIDER),
    fmt: str = output_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help=_HELP_DRY_RUN),
) -> None:
    """
    Fetch company profile, including CIK, ISIN and ADR status when available. Type A endpoint
    — cached 30 days.

    WHEN TO USE
      Company research, sector classification, metadata lookup.

    WHEN NOT TO USE
      For financial ratios use `ofclient ratios`. For live price use `ofclient quote`.

    EXAMPLES
      ofclient info AAPL
      ofclient info TSLA --format table
    """
    effective_dry_run = dry_run or _env_bool("OFCLIENT_DRY_RUN")
    if effective_dry_run:
        from onefinance.cache.keys import make_key

        client = _make_client(config)
        _dry_run_response(
            "info", make_key("info", symbol=normalize_symbol(symbol)), client, no_cache=no_cache
        )
        return

    try:
        client = _make_client(config)
        result = client.get_info(
            symbol,
            no_cache=no_cache,
            provider=provider,
        )
        _emit(
            make_envelope(
                "info",
                result.model_dump(mode="json"),
                {
                    "source": result.source,
                    "rows": 1,
                },
            ),
            fmt,
        )
    except FinanceError as exc:
        _error_exit("info", exc)


@app.command()
def infos(
    symbols: list[str] = typer.Argument(..., help="List of ticker symbols, e.g. AAPL MSFT"),
    no_cache: bool = no_cache_option(),
    provider: str | None = typer.Option(None, "--provider", help=_HELP_PROVIDER),
    fmt: str = output_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help=_HELP_DRY_RUN),
) -> None:
    """
    Fetch company profiles for multiple symbols as a batch.

    EXAMPLES
      ofclient infos AAPL MSFT GOOG
      ofclient infos AAPL MSFT TSLA --format table
    """
    effective_dry_run = dry_run or _env_bool("OFCLIENT_DRY_RUN")
    if effective_dry_run:
        from onefinance.cache.keys import make_key

        client = _make_client(config)
        for sym in symbols:
            _dry_run_response(
                "infos", make_key("info", symbol=normalize_symbol(sym)), client, no_cache=no_cache
            )
        return

    try:
        client = _make_client(config)
        results = client.get_infos(
            symbols,
            no_cache=no_cache,
            provider=provider,
        )

        valid_data = []
        errors = {}
        for sym, res in zip(symbols, results, strict=False):
            if isinstance(res, FinanceError):
                errors[sym] = res.message
            else:
                valid_data.append(res.model_dump(mode="json"))

        if not valid_data and errors:
            _error_exit("infos", next(r for r in results if isinstance(r, FinanceError)))

        envelope = make_envelope(
            "infos",
            valid_data,
            {
                "rows": len(valid_data),
                "errors": errors if errors else None,
            },
        )
        _emit(envelope, fmt)
    except FinanceError as exc:
        _error_exit("infos", exc)


# ---------------------------------------------------------------------------
# insiders — Type A
# ---------------------------------------------------------------------------


@app.command()
def insiders(
    symbol: str = typer.Argument(..., help="Ticker symbol, e.g. AAPL"),
    since: str | None = typer.Option(None, "--since", help="Filter from date YYYY-MM-DD"),
    activity: bool = typer.Option(
        False, "--activity", help="Review cited SEC XML transactions and clusters."
    ),
    until: str | None = typer.Option(
        None, "--until", help="Activity through this transaction date inclusive."
    ),
    as_of: str | None = typer.Option(
        None, "--as-of", help="Only filings accepted by end of date, New York time."
    ),
    codes: str | None = typer.Option(None, "--codes", help="Activity codes such as P,S or A,F,M."),
    filings: int | None = typer.Option(
        None, "--filings", help="Inspect 1 to 50 recent filings (default 10)."
    ),
    offset: int | None = typer.Option(None, "--offset", help="Activity row offset (default 0)."),
    limit: int | None = typer.Option(
        None, "--limit", help="Activity page size, 1 to 200 (default 30)."
    ),
    max_archives: int | None = typer.Option(
        None, "--max-archives", help="Activity SEC archive files to read, 0 to 50 (default 8)."
    ),
    no_cache: bool = no_cache_option(),
    provider: str | None = typer.Option(None, "--provider", help=_HELP_PROVIDER),
    fmt: str = output_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help=_HELP_DRY_RUN),
) -> None:
    """
    Fetch insider trades or inspect SEC Form 4 XML with --activity.

    Activity filters apply before paging. P/S can include private trades.
    Matched 4/A rows replace original transactions. Older filings page
    through SEC archives under the --as-of cutoff; check
    coverage.unsearched_ranges, more_filings, unresolved_amendments and
    ownership_snapshot revision status before interpreting the net.
    plan_net_usd includes only trades with linked 10b5-1 evidence.

    EXAMPLES
      ofclient insiders AAPL
      ofclient insiders AAPL --since 2024-01-01
      ofclient insiders AAPL --activity --codes P,S --filings 10
    """
    from onefinance.core.insider_activity import filters

    try:
        count = 10 if filings is None else filings
        skip = 0 if offset is None else offset
        size = 30 if limit is None else limit
        if not activity and any(
            v is not None for v in (until, as_of, codes, filings, offset, limit, max_archives)
        ):
            raise InvalidArgumentError("Use --activity for Form 4 filters and pagination.")
        if activity and provider not in (None, "edgar"):
            raise InvalidArgumentError("Form 4 activity requires EDGAR.")
        archives = 8 if max_archives is None else max_archives
        since_d, _, _, _ = filters(since, until, as_of, codes, count, skip, size, archives)
        client = _make_client(config)
        if dry_run or _env_bool("OFCLIENT_DRY_RUN"):
            from onefinance.cache.keys import make_key

            if activity:
                print_json(
                    make_dry_run_envelope(
                        "insiders",
                        {
                            "symbol": normalize_symbol(symbol),
                            "provider": "edgar",
                            "activity": True,
                            "max_documents": count,
                            "max_archives": archives,
                            "requests": ["sec_submissions", "sec_filing_text"],
                        },
                    )
                )
                return
            key = make_key("insider_trades", symbol=normalize_symbol(symbol), since=since_d)
            _dry_run_response("insiders", key, client, no_cache=no_cache)
            return
        if activity:
            with capture_cache_activity() as cache:
                page = client.get_insider_activity(
                    symbol,
                    since=since_d,
                    until=until,
                    as_of=as_of,
                    codes=codes,
                    filings=count,
                    offset=skip,
                    limit=size,
                    max_archives=archives,
                    no_cache=no_cache,
                )
            _emit(
                make_envelope(
                    "insiders", page.model_dump(mode="json"), {**cache.metadata, **page.metadata()}
                ),
                fmt,
            )
            return
        results = client.get_insider_trades(
            symbol,
            since=since_d,
            no_cache=no_cache,
            provider=provider,
        )
        data = [r.model_dump(mode="json") for r in results]
        source = results[0].source if results else "none"
        _emit(make_envelope("insiders", data, {"source": source, "rows": len(data)}), fmt)
    except FinanceError as exc:
        _error_exit("insiders", exc)


# ---------------------------------------------------------------------------
# ratios — Type C
# ---------------------------------------------------------------------------


@app.command()
def ratios(
    symbol: str = typer.Argument(..., help="Ticker symbol, e.g. AAPL"),
    period: str = typer.Option("annual", "--period", help="annual|quarterly"),
    fresh: bool = typer.Option(False, "--fresh", help="Bypass long-TTL cache, fetch latest"),
    no_cache: bool = no_cache_option(),
    provider: str | None = typer.Option(None, "--provider", help=_HELP_PROVIDER),
    fmt: str = output_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help=_HELP_DRY_RUN),
) -> None:
    """
    Fetch financial ratios (P/E, P/B, margins, ROE, etc.). Type C endpoint —
    use --fresh to force short-TTL fetch with premium providers first.

    WHEN TO USE
      Valuation screening, comparative analysis. Enterprise value is in whole
      currency units. See raw_values and metadata.metrics for source units.
      --provider isolates both fresh and stale cache entries by source.

    WHEN NOT TO USE
      For raw financial statements use `ofclient financials`.

    EXAMPLES
      ofclient ratios AAPL --period annual
      ofclient ratios AAPL --period annual --fresh
      ofclient ratios AAPL --provider finnhub
    """
    effective_dry_run = dry_run or _env_bool("OFCLIENT_DRY_RUN")
    if effective_dry_run:
        from onefinance.cache.keys import make_key

        client = _make_client(config)
        key = make_key(
            "ratios",
            symbol=normalize_symbol(symbol),
            period=period,
            provider=provider,
            date=date.today(),
        )
        _dry_run_response("ratios", key, client, no_cache=no_cache)
        return

    try:
        client = _make_client(config)
        results = client.get_ratios(
            symbol,
            period=period,
            fresh=fresh,
            no_cache=no_cache,
            provider=provider,
        )
        data = [r.model_dump(mode="json") for r in results]
        source = results[0].source if results else "none"
        _emit(
            make_envelope(
                "ratios",
                data,
                {
                    "source": source,
                    "rows": len(data),
                    "requested_period": period,
                    **ratio_metadata(results),
                },
            ),
            fmt,
        )
    except FinanceError as exc:
        _error_exit("ratios", exc)


# ---------------------------------------------------------------------------
# earnings — Type C
# ---------------------------------------------------------------------------


@app.command()
def earnings(
    symbol: str = typer.Argument(..., help="Ticker symbol, e.g. AAPL"),
    fresh: bool = typer.Option(False, "--fresh", help="Bypass long-TTL cache, fetch latest"),
    no_cache: bool = no_cache_option(),
    provider: str | None = typer.Option(None, "--provider", help=_HELP_PROVIDER),
    fmt: str = output_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help=_HELP_DRY_RUN),
) -> None:
    """
    Fetch earnings records (EPS actuals vs estimates). Type C endpoint.
    report_date is the announcement. fiscal_date is null when the quarter end
    is unavailable. Announcement-only records use period "unknown".
    Check period_basis before comparing issuer and calendar labels.

    WHEN TO USE
      Yahoo report_at preserves aware timestamps for reaction studies.
      Earnings surprise analysis, estimate tracking. Empty results fall through
      to other providers unless --provider is set.

    WHEN NOT TO USE
      For full income statement data use `ofclient financials`.

    EXAMPLES
      ofclient earnings AAPL
      ofclient earnings AAPL --fresh
    """
    effective_dry_run = dry_run or _env_bool("OFCLIENT_DRY_RUN")
    if effective_dry_run:
        from onefinance.cache.keys import make_key

        client = _make_client(config)
        key = make_key(
            "earnings",
            symbol=normalize_symbol(symbol),
            date=date.today(),
            provider=provider,
            timing=1,
        )
        _dry_run_response("earnings", key, client, no_cache=no_cache)
        return

    try:
        client = _make_client(config)
        results = client.get_earnings(
            symbol,
            fresh=fresh,
            no_cache=no_cache,
            provider=provider,
        )
        data = [r.model_dump(mode="json") for r in results]
        source = results[0].source if results else "none"
        _emit(make_envelope("earnings", data, {"source": source, "rows": len(data)}), fmt)
    except FinanceError as exc:
        _error_exit("earnings", exc)


# ---------------------------------------------------------------------------
# indicators — derived from price_history
# ---------------------------------------------------------------------------


@app.command()
def indicators(
    symbol: str = typer.Argument(..., help="Ticker or comma-separated tickers, e.g. NVDA,AMD"),
    max_workers: int = typer.Option(2, "--max-workers", min=1, max=8, help="Batch concurrency."),
    start: str | None = typer.Option(None, "--start", help="Start date YYYY-MM-DD"),
    end: str | None = typer.Option(None, "--end", help="End date YYYY-MM-DD"),
    range_: str | None = typer.Option(
        None,
        "--range",
        help="Shorthand range: 1m|3m|6m|1y|2y|5y (default 6m)",
    ),
    series: str | None = typer.Option(
        None,
        "--series",
        help="Dated columns, e.g. ema10,ema50,macd,rsi14,atr5. Skips the live quote.",
    ),
    window: int | None = typer.Option(
        None, "--window", help="Show the last N completed bars after calculating the full range."
    ),
    cross: str | None = typer.Option(
        None, "--cross", help="Crossings against a field or level, e.g. ema10:ema50,rsi14:50."
    ),
    macd: str | None = typer.Option(
        None, "--macd", help="MACD fast,slow,signal periods (default 12,26,9)."
    ),
    histogram_multiplier: int | None = typer.Option(
        None, "--histogram-multiplier", help="MACD histogram factor, 1 or 2 (default 2)."
    ),
    signal_smoothing: str | None = typer.Option(
        None, "--signal-smoothing", help="MACD signal smoother, ema (default) or sma."
    ),
    seed: str | None = typer.Option(
        None, "--seed", help="Initialize EMA, Wilder RSI and ATR from first input or sma."
    ),
    ddof: int | None = typer.Option(
        None, "--ddof", help="Variance for bands and z-scores, population 0 or sample 1."
    ),
    vwma_price: str | None = typer.Option(
        None, "--vwma-price", help="VWMA input, close (default) or typical."
    ),
    atr_lookback: int | None = typer.Option(
        None, "--atr-lookback", help="Prior sessions for ATR percent rank (default 60)."
    ),
    pivot_width: int | None = typer.Option(
        None, "--pivot-width", help="Bars on each side of a confirmed divergence pivot (default 3)."
    ),
    no_cache: bool = no_cache_option(),
    provider: str | None = typer.Option(None, "--provider", help=_HELP_PROVIDER),
    ttl: int | None = typer.Option(None, "--ttl", help=_HELP_TTL),
    no_quote: bool = typer.Option(
        False,
        "--no-quote",
        help="Skip the live-quote fetch (no *_current fields, no staleness flag)",
    ),
    fmt: str = output_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help=_HELP_DRY_RUN),
) -> None:
    """
    Compute daily technical indicators or request dated values with --series.

    SERIES MODE
      Select maN, emaN, rsiN, atrN, cciN, zscoreN, rocN, mfiN, vwmaN,
      kdj9, pvo, bands or macd. N is a period such as 14. Series options
      require --series. JSON includes warm-up, extrema and confirmed pivots.
      Table and CSV list the daily values. Use a longer input range to warm
      the indicators before limiting rows with --window.
      Check metadata.session_calendar. Verified foreign listings use local
      closes. Unknown calendars suppress crossings and divergence signals.

    SNAPSHOT MODE
    Derived from the same data as `price`; shares the price_history cache.

      All values are computed from the last COMPLETED daily bar (`as_of`,
      `last_close`) — intraday action is never included. A live quote is
      also fetched (30s-cached; disable with --no-quote) to populate the
      current-price-classified level fields and the staleness flag:
        reference_price            the live quote used for classification
        reference_time             timestamp of that quote
        reference_source           provider of that price
        support_levels_current     candidates strictly BELOW the live quote
        resistance_levels_current  candidates strictly ABOVE the live quote
        indicator_stale            true when bars are missing >=1 completed
                                   trading session relative to the quote
        stale_reason               human-readable explanation when stale

    INDICATORS RETURNED
      Moving averages (close-based, simple):
        ma5, ma10, ma20, ma60      None if not enough bars

      Bias (price deviation from MA, in %):
        bias_ma5, bias_ma10, bias_ma20
        bias_status                safe (<2%) | caution (<5%) | danger | unknown

      Trend:
        ma_alignment               bullish | bearish | mixed | unknown
        trend_status               STRONG_BULL | BULL | NEUTRAL | BEAR | STRONG_BEAR

      Momentum:
        macd_dif, macd_dea, macd_bar   MACD(12, 26, 9), bar = 2 * (DIF - DEA)
        rsi14                          RSI(14), Wilder smoothing, range 0-100
        rsi14_prev                     RSI(14) of the previous completed bar
        rsi14_change                   rsi14 - rsi14_prev, in RSI points
        rsi_direction                  rising (>+1pt) | falling (<-1pt) |
                                       flat | unknown (no prior RSI)

      Volatility:
        atr14                          ATR(14), Wilder smoothing
        atr_pct                        atr14 / close * 100

      Oscillators:
        stoch_k, stoch_d                Stochastic(14, 3), 0-100
        williams_r                      Williams %R(14), -100 (oversold) to 0
        cci20                           CCI(20); overbought >+100, oversold <-100

      Trend strength:
        adx14, plus_di14, minus_di14    ADX/DMI(14, Wilder)

      Volume:
        volume_ratio                   last volume / 5-day MA (excl. last bar)
        obv                            On-Balance Volume, cumulative over the bars

      Levels (classified vs the LAST BAR CLOSE — see *_current above for
      live-quote classification):
        support_levels                 MAs below last bar close (high to low)
        resistance_levels              Recent 20-bar highs above last bar close
                                       (low to high, top 3)

    DATA REQUIREMENTS
      Needs >=5 bars; MA20 needs >=20; MA60 needs >=60; MACD needs >=26;
      RSI14, ATR14, stoch_k/d, williams_r need >=15; rsi_direction needs
      >=16 (one extra bar for the prior RSI); CCI20 needs >=20; ADX14
      needs >=29 (2*period+1) for the Wilder smoothing to settle; OBV
      needs >=2. Default --range 6m covers all.

    WHEN TO USE
      Quick technical snapshot for a symbol.

    WHEN NOT TO USE
      For raw OHLCV bars use `ofclient price`.
      For fundamental ratios use `ofclient ratios`.

    EXAMPLES
      ofclient indicators AAPL
      ofclient indicators AAPL --range 1y
      ofclient indicators AAPL --start 2024-01-01 --end 2024-12-31
      ofclient indicators AAPL --format table
      ofclient indicators AAPL --series ema10,ema50,macd --cross ema10:ema50 --window 20
      ofclient indicators 7203.T,0700.HK --series rsi14 --cross rsi14:50
    """
    effective_dry_run = dry_run or _env_bool("OFCLIENT_DRY_RUN")

    options = {
        k: v
        for k, v in dict(
            cross=cross,
            window=window,
            macd=macd,
            histogram_multiplier=histogram_multiplier,
            signal_smoothing=signal_smoothing,
            seed=seed,
            ddof=ddof,
            vwma_price=vwma_price,
            atr_lookback=atr_lookback,
            pivot_width=pivot_width,
        ).items()
        if v is not None
    }
    try:
        if series is None and options:
            raise InvalidArgumentError("Use --series for historical indicator options.")
        if series is not None:
            if range_ and (start or end):
                raise InvalidArgumentError("Choose a range or explicit start and end dates.")
            from onefinance.indicators.series_calendar import indicator_dates

            days = 180
            if range_ and range_ not in _SESSION_RANGES:
                s, e = _resolve_dates(None, None, range_)
                days = (e - s).days

            def series_dates(sym: str) -> tuple[date, date]:
                return indicator_dates(sym, start, end, days, _SESSION_RANGES.get(range_ or ""))
        else:
            if not (start or end or range_):
                range_ = "6m"
            s, e = _resolve_dates(start, end, range_)
    except (InvalidArgumentError, ValueError) as exc:
        _error_exit("indicators", InvalidArgumentError(str(exc)))

    try:
        response = _history_response(
            _make_client(config),
            "indicators",
            symbol,
            series_dates if series is not None else (s, e),
            no_cache=no_cache,
            provider=provider,
            ttl=ttl,
            max_workers=max_workers,
            dry_run=effective_dry_run,
            with_quote=not no_quote and series is None,
            indicator_series=series,
            series_options=options,
        )
        if response["status"] == "error":
            print_json(response)
            raise typer.Exit(2)
        if series is not None and not effective_dry_run and fmt in ("csv", "table"):
            data = response["data"]
            blocks = _flatten_batch(data) if isinstance(data, list) else [data]
            response["data"] = [
                {
                    "symbol": block["symbol"],
                    "date": day["date"],
                    "close": day["close"],
                    **day["values"],
                    "reset": day["reset"],
                    "missing": day["missing"] or "",
                }
                for block in blocks
                for day in block["rows"]
            ]
        if effective_dry_run:
            print_json(response)
        else:
            _emit(response, fmt)
    except FinanceError as exc:
        _error_exit("indicators", exc)


# ---------------------------------------------------------------------------
# Alternative Data
# ---------------------------------------------------------------------------


@app.command()
def news(
    symbol: str | None = typer.Argument(None, help="Ticker, or omit for market-wide news."),
    limit: int = typer.Option(20, "--limit", "-n", help="Maximum number of entries to return."),
    since: str | None = typer.Option(
        None, "--since", help="Earliest publication, UTC date or ISO timestamp with offset."
    ),
    until: str | None = typer.Option(
        None, "--until", help="Latest publication, inclusive UTC date or ISO timestamp with offset."
    ),
    keyword: str | None = typer.Option(
        None, "--keyword", help="Case-insensitive literal in title, summary, topics or keywords."
    ),
    history: bool = typer.Option(
        False, "--history", help="Request a bounded archive window. Requires --since and --until."
    ),
    cursor: str | None = typer.Option(
        None, "--cursor", help="Use metadata.next_cursor with the same filters."
    ),
    article_id: str | None = typer.Option(
        None, "--article-id", help="Find one article_id in the matching feed before pagination."
    ),
    evidence_file: str | None = typer.Option(
        None,
        "--evidence-file",
        help="Authorized JSON extract for this article ID, link and revision.",
    ),
    no_cache: bool = no_cache_option(),
    provider: str | None = typer.Option(None, "--provider", help=_HELP_PROVIDER),
    fmt: str = output_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help=_HELP_DRY_RUN),
) -> None:
    """Search ticker or market news, newest first. Coverage is limited.

    Recent queries search one cached feed. --history queries provider dates
    with Finnhub (ticker only), Massive or Alpha Vantage. See metadata.archive
    for gaps and request limits. Repeat filters with --cursor to continue.
    Restart if the articles change. Use --article-id without a cursor to
    inspect metadata.article_evidence and any missing fields.

    EXAMPLES
      ofclient news --keyword earnings
      ofclient news AAPL --history --since 2026-12-23 --until 2026-12-30
    """
    from onefinance.core.news import NewsQuery, news_metadata

    try:
        evidence = None
        if evidence_file is not None:
            from pathlib import Path

            try:
                evidence = json.loads(Path(evidence_file).read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise InvalidArgumentError("Cannot read article evidence JSON.") from exc
            if not isinstance(evidence, dict):
                raise InvalidArgumentError("Supply a JSON object for article evidence.")
        client = _make_client(config)
        if dry_run or _env_bool("OFCLIENT_DRY_RUN"):
            query = NewsQuery.parse(
                symbol,
                since,
                until,
                keyword,
                history,
                provider,
                limit,
                cursor,
                article_id,
                evidence,
            )
            _dry_run_response("news", query.key(provider), client, no_cache=no_cache)
            return
        with capture_cache_activity() as activity:
            results = client.get_news(
                symbol,
                limit=limit,
                since=since,
                until=until,
                keyword=keyword,
                history=history,
                cursor=cursor,
                article_id=article_id,
                evidence=evidence,
                no_cache=no_cache,
                provider=provider,
            )
        data = [r.model_dump(mode="json") for r in results]
        metadata = {
            **activity.metadata,
            **news_metadata(results),
        }
        _emit(make_envelope("news", data, metadata), fmt)
    except FinanceError as exc:
        _error_exit("news", exc)


@app.command()
def actions(
    symbol: str = typer.Argument(..., help="Ticker symbol, e.g. AAPL"),
    start: str | None = typer.Option(None, help="YYYY-MM-DD. Use Yahoo daily action coverage."),
    end: str | None = typer.Option(None, help="Last requested date. Requires --start."),
    previous: str | None = typer.Option(None, help="Previous actions JSON file. Requires --start."),
    no_cache: bool = no_cache_option(),
    provider: str | None = typer.Option(None, "--provider", help=_HELP_PROVIDER),
    fmt: str = output_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help=_HELP_DRY_RUN),
) -> None:
    """Fetch dividends and splits. Use --start for a dated US history.

    Inspect split_coverage and dividend_coverage before interpreting empty results.
    Use --previous with a saved history to compare overlapping sessions.

    EXAMPLES
      ofclient actions AAPL
      ofclient actions AAPL --start 2020-07-01 --end 2020-09-30
    """
    if start is None and (end is not None or previous is not None):
        raise InvalidArgumentError("--end and --previous require --start.")
    if start is not None:
        from pathlib import Path

        from onefinance.cli._history import history_response
        from onefinance.core.action_history import action_request

        if provider not in (None, "yfinance"):
            raise InvalidArgumentError("Dated actions use --provider yfinance.")
        prior = None
        if previous is not None:
            try:
                saved = json.loads(Path(previous).read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise InvalidArgumentError("Cannot read previous actions JSON.") from exc
            if not isinstance(saved, dict) or not isinstance(saved.get("data", saved), dict):
                raise InvalidArgumentError("Expected a previous actions history.")
            prior = saved.get("data", saved)
        client = _make_client(config)
        if dry_run or _env_bool("OFCLIENT_DRY_RUN"):
            sym, first, last, _ = action_request(symbol, start, end, prior)
            plan = history_response(
                client,
                "price",
                sym,
                (first, last),
                no_cache=no_cache,
                provider="yfinance",
                ttl=None,
                max_workers=1,
                dry_run=True,
            )
            print_json(make_dry_run_envelope("actions", plan["plan"]))
            return
        history = client.get_action_history(symbol, start, end, previous=prior, no_cache=no_cache)
        _emit(make_envelope("actions", history.model_dump(mode="json"), history.metadata()), fmt)
        return
    if dry_run or _env_bool("OFCLIENT_DRY_RUN"):
        from onefinance.cache.keys import make_key

        client = _make_client(config)
        key = make_key("corporate_actions", symbol=normalize_symbol(symbol))
        _dry_run_response("actions", key, client, no_cache=no_cache)
        return

    try:
        client = _make_client(config)
        results = client.get_corporate_actions(symbol, no_cache=no_cache, provider=provider)
        data = [r.model_dump(mode="json") for r in results]
        source = results[0].source if results else "none"
        _emit(make_envelope("actions", data, {"source": source, "rows": len(data)}), fmt)
    except FinanceError as exc:
        _error_exit("actions", exc)


@app.command()
def holders(
    symbol: str = typer.Argument(..., help="Ticker symbol, e.g. AAPL"),
    mutual_funds: bool = typer.Option(
        False, "--mutual-funds", help="List top mutual-fund holders instead of institutions"
    ),
    no_cache: bool = no_cache_option(),
    provider: str | None = typer.Option(None, "--provider", help=_HELP_PROVIDER),
    fmt: str = output_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help=_HELP_DRY_RUN),
) -> None:
    """Fetch top institutional holders, or top mutual-fund holders with --mutual-funds."""
    endpoint = "mutual_fund_holders" if mutual_funds else "institutional_holders"
    if dry_run or _env_bool("OFCLIENT_DRY_RUN"):
        from onefinance.cache.keys import make_key

        client = _make_client(config)
        key = make_key(endpoint, symbol=normalize_symbol(symbol))
        _dry_run_response("holders", key, client, no_cache=no_cache)
        return

    try:
        client = _make_client(config)
        fetch = client.get_mutual_fund_holders if mutual_funds else client.get_institutional_holders
        results = fetch(symbol, no_cache=no_cache, provider=provider)
        data = [r.model_dump(mode="json") for r in results]
        source = results[0].source if results else "none"
        _emit(make_envelope("holders", data, {"source": source, "rows": len(data)}), fmt)
    except FinanceError as exc:
        _error_exit("holders", exc)


def _option_leg(value: str) -> dict[str, Any]:
    try:
        expiry, kind, strike, quantity = value.split(":")
        return dict(
            expiration=date.fromisoformat(expiry),
            kind=kind,
            strike=float(strike),
            quantity=int(quantity),
        )
    except ValueError as exc:
        raise InvalidArgumentError("Use --leg YYYY-MM-DD:call|put:STRIKE:QUANTITY.") from exc


@app.command()
def options(
    symbol: str = typer.Argument(..., help="Ticker symbol, e.g. AAPL"),
    expiration: str | None = typer.Option(
        None,
        "--expiration",
        "-e",
        help="YYYY-MM-DD for one chain. Omit with --leg.",
    ),
    leg: list[str] | None = typer.Option(
        None,
        "--leg",
        help="Repeat YYYY-MM-DD:call|put:STRIKE:QUANTITY. Positive long, negative short.",
    ),
    greeks: bool = typer.Option(
        False, "--greeks", help="Estimate missing Greeks on standard contracts."
    ),
    risk_free_rate: float | None = typer.Option(
        None, help="Continuous annual rate as a fraction. Required with --greeks."
    ),
    dividend_yield: float | None = typer.Option(
        None, help="Continuous annual yield as a fraction. Required with --greeks."
    ),
    no_cache: bool = no_cache_option(),
    provider: str | None = typer.Option(None, "--provider", help=_HELP_PROVIDER),
    fmt: str = output_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help=_HELP_DRY_RUN),
) -> None:
    """
    List expiration dates. Pass --expiration for one chain or repeat --leg
    for a signed basket. Use --greeks to fill missing sensitivities.

    EXAMPLES
      ofclient options AAPL                        # list expiration dates
      ofclient options AAPL --expiration 2026-06-19 # the actual chain
      ofclient options AAPL -e 2027-01-15 --greeks --risk-free-rate 0.04 --dividend-yield 0.005
      ofclient options AAPL --leg 2027-01-15:call:335:1 --leg 2027-01-15:call:340:-1
    """
    if leg and expiration:
        raise InvalidArgumentError("Each --leg has an expiry. Omit --expiration.")
    legs = [_option_leg(value) for value in leg or []]
    if greeks or risk_free_rate is not None or dividend_yield is not None:
        from onefinance.options.greeks import model_inputs

        model_inputs(greeks, risk_free_rate, dividend_yield)
        if not expiration and not legs:
            raise InvalidArgumentError("--greeks requires --expiration or --leg.")
    if dry_run or _env_bool("OFCLIENT_DRY_RUN"):
        from onefinance.cache.keys import make_key
        from onefinance.options.strategy import validate_legs

        client = _make_client(config)
        sym = normalize_symbol(symbol)
        if legs:
            expiries = sorted({row.expiration for row in validate_legs(legs)})
        elif expiration:
            try:
                expiries = [date.fromisoformat(expiration)]
            except ValueError as exc:
                raise InvalidArgumentError("Use --expiration YYYY-MM-DD.") from exc
        else:
            key = make_key("options_expirations", symbol=sym)
            _dry_run_response("options", key, client, no_cache=no_cache)
            return
        keys = [make_key("option_chain", symbol=sym, expiration=d) for d in expiries]
        if not legs and not greeks:
            _dry_run_response("options", keys[0], client, no_cache=no_cache)
            return
        hits = {key: not no_cache and client.cache.get(key) is not None for key in keys}
        if greeks:
            spot_key = make_key("quote", symbol=sym)
            hits[spot_key] = not no_cache and (
                client.cache.get(spot_key) is not None
                or client._compatible_quote(sym, True) is not None
            )
        hit = all(hits.values())
        print_json(
            make_dry_run_envelope(
                "options",
                {
                    "would_fetch": not hit,
                    "cache_hit_predicted": hit,
                    "cache_hits": hits,
                },
            )
        )
        return

    try:
        client = _make_client(config)
        if legs:
            strategy = client.get_option_strategy(
                symbol,
                legs=legs,
                no_cache=no_cache,
                provider=provider,
                model_greeks=greeks,
                risk_free_rate=risk_free_rate,
                dividend_yield=dividend_yield,
            )
            _emit(
                make_envelope(
                    "option_strategy", strategy.model_dump(mode="json"), strategy.metadata()
                ),
                fmt,
            )
        elif not expiration:
            dates = client.get_options_expirations(symbol, no_cache=no_cache, provider=provider)
            data = [d.isoformat() for d in dates]
            _emit(
                make_envelope(
                    "options_expirations", data, {"symbol": symbol.upper(), "count": len(dates)}
                ),
                fmt,
            )
        else:
            try:
                exp_d = date.fromisoformat(expiration)
            except ValueError:
                _error_exit(
                    "options",
                    InvalidArgumentError(f"Invalid expiration date: {expiration}. Use YYYY-MM-DD."),
                )
                return
            chain = client.get_option_chain(
                symbol,
                exp_d,
                no_cache=no_cache,
                provider=provider,
                model_greeks=greeks,
                risk_free_rate=risk_free_rate,
                dividend_yield=dividend_yield,
            )
            chain_data = chain.wire()
            _emit(
                make_envelope(
                    "option_chain",
                    chain_data,
                    {
                        "source": chain.source,
                        "calls": len(chain.calls),
                        "puts": len(chain.puts),
                        **chain_quote_summary(chain),
                    },
                ),
                fmt,
            )
    except FinanceError as exc:
        _error_exit("options", exc)


@app.command()
def options_analytics(
    symbol: str = typer.Argument(..., help="Ticker symbol, e.g. AAPL"),
    max_expirations: int = typer.Option(
        6, "--max-expirations", "-n", help="Max expiration dates to aggregate."
    ),
    no_cache: bool = no_cache_option(),
    provider: str | None = typer.Option(None, "--provider", help=_HELP_PROVIDER),
    fmt: str = output_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """Fetch aggregated put/call ratio and open interest for SYMBOL."""
    try:
        client = _make_client(config)
        result = client.get_options_analytics(
            symbol, max_expirations=max_expirations, no_cache=no_cache, provider=provider
        )
        data = result.model_dump(mode="json")
        _emit(
            make_envelope(
                "options_analytics",
                data,
                {
                    "symbol": symbol.upper(),
                    "expirations_used": result.expirations_used,
                    "source": result.source,
                },
            ),
            fmt,
        )
    except FinanceError as exc:
        _error_exit("options-analytics", exc)


@app.command("vol-surface")
def vol_surface(
    symbol: str = typer.Argument(..., help="Ticker symbol, e.g. SPY"),
    max_expirations: int = typer.Option(
        8, "--max-expirations", "-n", help="Expirations across the tenor ladder (1-24)."
    ),
    expirations: str | None = typer.Option(
        None, help="Comma-separated expiration dates (YYYY-MM-DD) instead of the tenor ladder."
    ),
    risk_free_rate: float = typer.Option(
        0.04, help="Continuous annual rate assumption for Black-Scholes delta."
    ),
    dividend_yield: float = typer.Option(
        0.0, help="Continuous annual dividend-yield assumption for Black-Scholes delta."
    ),
    max_spread_pct: float = typer.Option(
        50.0, help="Valid-quote spread cap, percent of mid ((0, 200])."
    ),
    no_cache: bool = no_cache_option(),
    provider: str | None = typer.Option(None, "--provider", help=_HELP_PROVIDER),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """Volatility surface: ATM term structure, 25-delta RR and butterfly.

    ATM IV per expiry is the quoted ATM pair mean (nearest standard
    strike to spot within 2%, both legs two-sided). 25-delta wings
    interpolate IV linearly in absolute delta between bracketing
    valid quotes (bid>0, spread at most --max-spread-pct of mid,
    IV in (0, 500%], quote_time not stale when known) and never
    extrapolate; unavailable wings are null with a reason. Provider
    delta wins; otherwise European Black-Scholes delta from IV with
    --risk-free-rate and --dividend-yield as stated assumptions.
    Risk reversal = IV25C - IV25P and butterfly =
    mean(IV25C, IV25P) - ATM, in volatility points. Constant-maturity
    30/60/90-day ATM IV uses linear total variance, no extrapolation.
    Python and MCP: get_volatility_surface.

    EXAMPLES
      ofclient vol-surface SPY
      ofclient vol-surface NVDA --max-expirations 6 --fields term_structure,expiries
    """
    try:
        parsed = None
        if expirations:
            parsed = [date.fromisoformat(part.strip()) for part in expirations.split(",")]
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_volatility_surface(
                symbol,
                max_expirations=max_expirations,
                expirations=parsed,
                risk_free_rate=risk_free_rate,
                dividend_yield=dividend_yield,
                max_spread_pct=max_spread_pct,
                no_cache=no_cache,
                provider=provider,
            )
        _emit(
            make_envelope(
                "vol-surface",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("vol-surface", exc)
    except ValueError:
        _error_exit(
            "vol-surface",
            InvalidArgumentError("Use comma-separated YYYY-MM-DD expirations."),
        )


@app.command(
    epilog=(
        "Examples\n\n"
        "ofclient chart NVDA -o ./charts\n\n"
        "ofclient chart SOXX --intraday\n\n"
        "ofclient chart SOXL --compact --no-walls --inspect"
    )
)
def chart(
    symbol: str = typer.Argument(..., help="US symbol or recognized leveraged ETF."),
    window: int = typer.Option(90, help="Daily bars to display (20–250)."),
    as_of: str | None = typer.Option(None, help="Replay through YYYY-MM-DD without live options."),
    intraday: bool = typer.Option(
        False,
        "--intraday",
        help="Add a forming candle during US regular hours. Cannot be used with --as-of.",
    ),
    stages: bool = typer.Option(
        False,
        "--stages",
        help="Show confirmed weekly phases and transition dates in the chart and data.stages.",
    ),
    underlying: str | None = typer.Option(None, help="Override the chart and options symbol."),
    no_walls: bool = typer.Option(False, "--no-walls", help="Skip all options requests."),
    expirations: int = typer.Option(6, help="Nearest option expirations to aggregate (1–24)."),
    compact: bool = typer.Option(
        False, "--compact", help="Skip RS comparisons and hide MA200 and secondary walls."
    ),
    vwap: bool = typer.Option(
        True, "--vwap/--no-vwap", help="Daily HLC3 estimate of anchored VWAP."
    ),
    vwap_anchor: str = typer.Option(
        "swing", help="AVWAP start: swing, high, low, start or displayed YYYY-MM-DD."
    ),
    benchmark: str = typer.Option("SPY", help="Market symbol for indexed relative strength."),
    sector: str | None = typer.Option(None, help="Second RS comparison, e.g. SOXX."),
    oi_profile: bool | None = typer.Option(
        None, "--oi-profile/--no-oi-profile", help="Show OI by strike (on unless compact)."
    ),
    max_pain: bool = typer.Option(False, "--max-pain", help="Show nearest expiry max pain."),
    gamma_flip: bool = typer.Option(False, "--gamma-flip", help="Show modeled gamma flip."),
    ascending: tuple[str, str] | None = typer.Option(None, help="Two confirmed rising low dates."),
    descending: tuple[str, str] | None = typer.Option(
        None, help="Two confirmed falling high dates."
    ),
    rebound: tuple[str, str] | None = typer.Option(None, help="Two confirmed rebound low dates."),
    entry: tuple[float, float] | None = typer.Option(
        None, help="Entry band LOW HIGH in chart-symbol prices."
    ),
    stop: float | None = typer.Option(None, help="Stop price on the chart symbol."),
    target: list[float] | None = typer.Option(None, help="Target price. Repeat up to five times."),
    lang: str = typer.Option("zh", help="Chart label language, zh or en."),
    output_dir: str = typer.Option(
        ".", "-o", "--output-dir", help="Destination for timestamped PNG."
    ),
    inspect: bool = typer.Option(
        False, "--inspect", help="Return bars, averages and overlays without rendering a PNG."
    ),
    provider: str | None = typer.Option(None, help=_HELP_PROVIDER),
    no_cache: bool = no_cache_option(),
    config: str | None = typer.Option(None, envvar="OFCLIENT_CONFIG", help=_HELP_CONFIG),
    fmt: str = output_option(),
) -> None:
    """Draw daily candles, confirmed swings, Fibonacci levels, trends and option walls.

    Uses completed sessions by default. Known leveraged ETFs use a proxy for
    prices, plan levels and options. PNG output requires the charts extra.
    Read data.file for the path and data.warnings for omitted overlays.

    With --intraday, gold hatching shows projected remaining volume. White caps
    mark the 80% prediction interval when available. Check data.intraday for
    estimated volume and RVOL, or null if only settled bars were available.
    """
    from pathlib import Path

    from onefinance.charts import render_chart

    data, meta = render_chart(
        _make_client(config),
        symbol,
        window=window,
        as_of=as_of,
        intraday=intraday,
        stages=stages,
        underlying=underlying,
        no_walls=no_walls,
        expirations=expirations,
        compact=compact,
        vwap=vwap,
        vwap_anchor=vwap_anchor,
        benchmark=benchmark,
        sector=sector,
        oi_profile=oi_profile,
        max_pain=max_pain,
        gamma_flip=gamma_flip,
        ascending=ascending,
        descending=descending,
        rebound=rebound,
        entry=entry,
        stop=stop,
        targets=tuple(target or ()),
        lang=lang,
        output_dir=Path(output_dir),
        inspect=inspect,
        provider=provider,
        no_cache=no_cache,
    )
    _emit(make_envelope("chart", data, meta), fmt)


@app.command(epilog="Example\n\nofclient options-walls NVDA --expirations 6")
def options_walls(
    symbol: str = typer.Argument(..., help="US options symbol."),
    expirations: int = typer.Option(6, help="Nearest option expirations to aggregate (1–24)."),
    provider: str | None = typer.Option(None, help=_HELP_PROVIDER),
    no_cache: bool = no_cache_option(),
    config: str | None = typer.Option(None, envvar="OFCLIENT_CONFIG", help=_HELP_CONFIG),
    fmt: str = output_option(),
) -> None:
    """Find the largest call OI above and put OI below the latest completed close.

    Aggregate open interest by strike for the supplied symbol without chart
    proxies. Check data.status (ok/partial/unavailable), data.wall_status
    and data.warning for missing or unreliable chains.
    """
    from dataclasses import asdict

    from onefinance.core.series import daily_prices
    from onefinance.options.walls import option_walls

    client = _make_client(config)
    symbol = normalize_symbol(symbol)
    series = daily_prices(client, symbol, None, provider, no_cache, days=14)
    if series.metadata["split_after_last_bar"]:
        raise InsufficientDataError(
            "No completed post-split close to compare with current options."
        )
    bar = series.bars[-1]
    walls = option_walls(
        client, symbol, bar.close, expirations, no_cache=no_cache, provider=provider
    )
    data = dict(symbol=symbol, as_of=bar.date, close=bar.close, **asdict(walls))
    _emit(make_envelope("options-walls", data, series.metadata), fmt)


@app.command()
def watchlist(
    action: str = typer.Argument(..., help="list, create, show, add, remove or import"),
    name: str | None = typer.Argument(None, help="Group name. Omit for list."),
    symbols: list[str] | None = typer.Argument(None, help="Tickers for create, add or remove."),
    etf: str | None = typer.Option(
        None, help="Import currently reported holdings, possibly partial."
    ),
    provider: str | None = typer.Option(None, help=_HELP_PROVIDER),
    no_cache: bool = no_cache_option(),
    config: str | None = typer.Option(None, envvar="OFCLIENT_CONFIG", help=_HELP_CONFIG),
    fmt: str = output_option(),
) -> None:
    """Manage local ticker groups. Import adds holdings to the named group.

    Try ofclient watchlist create chips NVDA AMD, then ofclient scan --watchlist chips.
    Use ofclient watchlist import chips --etf SOXX to include current holdings."""
    items = symbols or []
    meta: dict[str, Any] = {}
    if action == "import":
        if not etf or items or not name:
            raise InvalidArgumentError("Use watchlist import NAME --etf SYMBOL.")
        holdings = _make_client(config).get_fund_holdings(etf, provider=provider, no_cache=no_cache)
        for h in holdings:
            if h.symbol:
                try:
                    items.append(normalize_symbol(h.symbol))
                except InvalidArgumentError:
                    continue
        if not items:
            raise InsufficientDataError("No usable holdings.")
        meta.update(
            etf=etf,
            skipped=len(holdings) - len(items),
            sources=sorted({h.source for h in holdings}),
            warning="Holdings may be partial and reflect current membership.",
        )
    elif etf is not None:
        raise InvalidArgumentError("--etf requires import.")
    _emit(make_envelope("watchlist", manage(action, name, items), meta), fmt)


def _read_membership(membership: str) -> dict[str, Any]:
    from pathlib import Path

    try:
        roster = json.loads(Path(membership).read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise InvalidArgumentError("Cannot read --membership as UTF-8 JSON.") from exc
    if not isinstance(roster, dict):
        raise InvalidArgumentError("--membership requires a JSON object.")
    return roster


@app.command()
def scan(
    symbols: list[str] | None = typer.Argument(None, help="US tickers, separated by spaces."),
    watchlist: str | None = typer.Option(None, help="Include a local named ticker group."),
    max_workers: int = typer.Option(2, help="Concurrent histories (1–8)."),
    min_interval_ms: int = typer.Option(
        0, help="Minimum spacing between history starts in ms (0–60000)."
    ),
    symbols_file: str | None = typer.Option(
        None, help="UTF-8 tickers separated by commas or whitespace."
    ),
    config: str | None = typer.Option(None, envvar="OFCLIENT_CONFIG", help=_HELP_CONFIG),
    fields: str | None = fields_option(),
    summary: bool = summary_option(),
    explain: bool = typer.Option(
        False,
        "--explain",
        help="Add per-filter checks with actual values and thresholds. "
        "Use without --matched-only to see why tickers failed. --format table prints a checklist.",
    ),
    fmt: str = output_option(),
    as_of: str | None = typer.Option(
        None, help="Last completed US session on or before YYYY-MM-DD."
    ),
    benchmark: str = typer.Option("SPY", help="Relative strength benchmark."),
    stage: int | None = typer.Option(None, help="Weekly stage 1–4 or 0 for transitional."),
    rs_min: float | None = typer.Option(
        None, help="Minimum relative strength percentile within this list (0–100)."
    ),
    trend_template: bool = typer.Option(False, help="Require all six daily trend checks."),
    patterns: str | None = typer.Option(
        None,
        "--patterns",
        "--include",
        help="Match any listed daily pattern, e.g. vcp,flat-base. See patterns --include.",
    ),
    max_pivot_distance: float | None = typer.Option(
        None, help="Maximum absolute distance from a matched pivot in percent. Requires --patterns."
    ),
    min_rvol: float | None = typer.Option(
        None, help="Minimum volume multiple vs the previous 20 sessions, e.g. 1.5."
    ),
    earnings_versions: str | None = typer.Option(
        None, help="Saved catalyst calendar or schedule array for as-known earnings exclusion."
    ),
    exclude_earnings_days: int | None = typer.Option(
        None,
        help="Exclude reports within N calendar days, including the cutoff day.",
    ),
    sort: str = typer.Option("rs-percentile", help="Sort by rs-percentile, rvol or symbol."),
    replay: int | None = typer.Option(None, help="Replay the last 2–252 sessions."),
    membership: str | None = typer.Option(
        None, help="Dated roster and optional settlement terms for --replay. Omit tickers."
    ),
    holding_days: int | None = typer.Option(
        None, help="Nonoverlapping holding interval in sessions (default 5)."
    ),
    cost_bps: float = typer.Option(
        0,
        help="Trading cost in basis points per side for --replay "
        "(0-1000, default 0 = gross returns).",
    ),
    oos_start: str | None = typer.Option(
        None, help="Report --replay signals from YYYY-MM-DD separately as out-of-sample."
    ),
    max_pe: float | None = typer.Option(None, help="Maximum positive P/E."),
    min_roe_pct: float | None = typer.Option(None, help="Minimum ROE in percent."),
    min_net_margin_pct: float | None = typer.Option(None, help="Minimum net margin in percent."),
    max_debt_equity: float | None = typer.Option(
        None, help="Maximum nonnegative debt/equity multiple."
    ),
    max_pb: float | None = typer.Option(None, help="Maximum positive P/B."),
    min_roic_pct: float | None = typer.Option(
        None, help="Minimum EDGAR FY ROIC in percent. Inspect debt_evidence for gaps. Live only."
    ),
    min_revenue_growth_pct: float | None = typer.Option(
        None, help="Minimum EDGAR fiscal-year revenue growth in percent vs prior year. Live only."
    ),
    min_dividend_yield_pct: float | None = typer.Option(
        None, help="Minimum dividend yield in percent. Live only."
    ),
    min_short_float_pct: float | None = typer.Option(
        None, help="Minimum short interest as a percent of float. Live only."
    ),
    diff: int | None = typer.Option(None, help="Compare with the close 1–252 sessions earlier."),
    matched_only: bool = typer.Option(False, help="Show only tickers passing all filters."),
    provider: str | None = typer.Option(None, help=_HELP_PROVIDER),
    no_cache: bool = no_cache_option(),
) -> None:
    """Filter your own tickers by trend, relative strength, patterns and fundamentals.

    Rank the entire list before filtering. Combine filters with AND.
    Use patterns for detailed evidence or screen to discover tickers by FMP query.
    P/B also works at historical cutoffs. Live scans add FY ROIC, revenue growth,
    dividend yield and short interest as a percent of float.
    Historical ratios use annual EDGAR facts available at each cutoff.

    Example: ofclient scan NVDA AMD --stage 2 --patterns vcp,flat-base --matched-only
    """
    from onefinance.indicators.universe import read_symbols

    versions = None
    if earnings_versions is not None:
        from pathlib import Path

        try:
            versions = json.loads(Path(earnings_versions).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            raise InvalidArgumentError("Cannot read --earnings-versions JSON.") from exc
        if isinstance(versions, dict):
            versions = versions.get("data", versions)
        if isinstance(versions, dict):
            versions = versions.get("earnings_versions")
        if not isinstance(versions, list):
            raise InvalidArgumentError("Supply earnings_versions from a catalyst calendar.")
    roster = None
    if membership is not None:
        if symbols or watchlist or symbols_file:
            raise InvalidArgumentError("Use --membership without other ticker inputs.")
        roster = _read_membership(membership)
    result = _make_client(config).get_scan(
        None
        if roster is not None
        else read_symbols(members(symbols, watchlist, optional=True), symbols_file),
        membership=roster,
        earnings_versions=versions,
        as_of=as_of,
        benchmark=benchmark,
        stage=stage,
        rs_min=rs_min,
        trend_template=trend_template,
        patterns=patterns,
        max_pivot_distance=max_pivot_distance,
        min_rvol=min_rvol,
        exclude_earnings_days=exclude_earnings_days,
        sort=sort,
        max_workers=max_workers,
        min_interval_ms=min_interval_ms,
        replay=replay,
        holding_days=holding_days,
        cost_bps=cost_bps,
        oos_start=oos_start,
        max_pe=max_pe,
        min_roe_pct=min_roe_pct,
        min_net_margin_pct=min_net_margin_pct,
        max_debt_equity=max_debt_equity,
        max_pb=max_pb,
        min_roic_pct=min_roic_pct,
        min_revenue_growth_pct=min_revenue_growth_pct,
        min_dividend_yield_pct=min_dividend_yield_pct,
        min_short_float_pct=min_short_float_pct,
        diff=diff,
        matched_only=matched_only,
        provider=provider,
        no_cache=no_cache,
        explain=explain,
    )
    _emit(
        make_envelope("scan", result["data"], result["metadata"]),
        fmt,
        summary=summary,
        fields=fields,
        explain=explain,
        explain_filters=dict(
            stage=stage,
            rs_min=rs_min,
            min_rvol=min_rvol,
            max_pivot_distance=max_pivot_distance,
            exclude_earnings_days=exclude_earnings_days,
            max_pe=max_pe,
            min_roe_pct=min_roe_pct,
            min_net_margin_pct=min_net_margin_pct,
            max_debt_equity=max_debt_equity,
            max_pb=max_pb,
            min_roic_pct=min_roic_pct,
            min_revenue_growth_pct=min_revenue_growth_pct,
            min_dividend_yield_pct=min_dividend_yield_pct,
            min_short_float_pct=min_short_float_pct,
        ),
    )


@app.command()
def rank(
    symbols: list[str] | None = typer.Argument(None, help="US tickers, separated by spaces."),
    watchlist: str | None = typer.Option(None, help="Include a local named ticker group."),
    max_workers: int = typer.Option(2, help="Concurrent histories (1–8)."),
    min_interval_ms: int = typer.Option(
        0, help="Minimum spacing between history starts in ms (0–60000)."
    ),
    symbols_file: str | None = typer.Option(
        None, help="UTF-8 tickers separated by commas or whitespace."
    ),
    benchmark: str = typer.Option("SPY", help="Relative performance benchmark."),
    as_of: str | None = typer.Option(None, help="Cutoff YYYY-MM-DD, last completed US session."),
    provider: str | None = typer.Option(None, help=_HELP_PROVIDER),
    no_cache: bool = no_cache_option(),
    config: str | None = typer.Option(None, envvar="OFCLIENT_CONFIG", help=_HELP_CONFIG),
    fields: str | None = fields_option(),
    summary: bool = summary_option(),
    explain: bool = typer.Option(
        False,
        "--explain",
        help="Add weighted-score, percentile and RS-high checks with actual values "
        "and thresholds. --format table prints a checklist.",
    ),
    fmt: str = output_option(),
) -> None:
    """Use rank for weighted relative strength and 21-session rank changes.

    Example: ofclient rank NVDA AMD MU --benchmark SPY
    """
    from onefinance.indicators.universe import read_symbols

    tickers = members(symbols, watchlist, optional=True)
    result = _make_client(config).get_rank(
        read_symbols(tickers, symbols_file),
        benchmark=benchmark,
        max_workers=max_workers,
        min_interval_ms=min_interval_ms,
        as_of=as_of,
        provider=provider,
        no_cache=no_cache,
    )
    _emit(
        make_envelope("rank", result["data"], result["metadata"]),
        fmt,
        summary=summary,
        fields=fields,
        explain=explain,
    )


@app.command()
def breadth(
    symbols: list[str] | None = typer.Argument(None, help="US tickers, separated by spaces."),
    watchlist: str | None = typer.Option(None, help="Include a local named ticker group."),
    max_workers: int = typer.Option(2, help="Concurrent histories (1–8)."),
    min_interval_ms: int = typer.Option(
        0, help="Minimum spacing between history starts in ms (0–60000)."
    ),
    symbols_file: str | None = typer.Option(
        None, help="UTF-8 tickers separated by commas or whitespace."
    ),
    as_of: str | None = typer.Option(None, help="Cutoff YYYY-MM-DD, last completed US session."),
    provider: str | None = typer.Option(None, help=_HELP_PROVIDER),
    no_cache: bool = no_cache_option(),
    config: str | None = typer.Option(None, envvar="OFCLIENT_CONFIG", help=_HELP_CONFIG),
    fields: str | None = fields_option(),
    summary: bool = summary_option(),
    explain: bool = typer.Option(
        False,
        "--explain",
        help="Add majority-above-MA and advance/decline checks with actual values "
        "and thresholds. --format table prints a checklist.",
    ),
    fmt: str = output_option(),
) -> None:
    """Use breadth for moving averages, weekly stages and breakout participation.

    Example: ofclient breadth NVDA AMD MU
    """
    from onefinance.indicators.universe import read_symbols

    tickers = members(symbols, watchlist, optional=True)
    result = _make_client(config).get_breadth(
        read_symbols(tickers, symbols_file),
        max_workers=max_workers,
        min_interval_ms=min_interval_ms,
        as_of=as_of,
        provider=provider,
        no_cache=no_cache,
    )
    _emit(
        make_envelope("breadth", result["data"], result["metadata"]),
        fmt,
        summary=summary,
        fields=fields,
        explain=explain,
    )


@app.command()
def regime(
    symbols: list[str] | None = typer.Argument(None, help="US tickers, separated by spaces."),
    watchlist: str | None = typer.Option(None, help="Include a local named ticker group."),
    max_workers: int = typer.Option(2, help="Concurrent histories (1–8)."),
    min_interval_ms: int = typer.Option(
        0, help="Minimum spacing between history starts in ms (0–60000)."
    ),
    symbols_file: str | None = typer.Option(
        None, help="UTF-8 tickers separated by commas or whitespace."
    ),
    benchmark: str = typer.Option("SPY", help="Relative performance benchmark."),
    as_of: str | None = typer.Option(None, help="Cutoff YYYY-MM-DD, last completed US session."),
    provider: str | None = typer.Option(None, help=_HELP_PROVIDER),
    no_cache: bool = no_cache_option(),
    config: str | None = typer.Option(None, envvar="OFCLIENT_CONFIG", help=_HELP_CONFIG),
    fields: str | None = fields_option(),
    summary: bool = summary_option(),
    explain: bool = typer.Option(
        False,
        "--explain",
        help="Add FTD, distribution, breadth-majority and leading-sector checks. "
        "--format table prints a checklist.",
    ),
    fmt: str = output_option(),
) -> None:
    """Use regime for benchmark FTD, breadth and rotation across sector ETFs or a list.

    Omit tickers to use the 11 sector ETFs. A supplied list replaces them.

    Example: ofclient regime XLK XLF XLE --benchmark SPY
    """
    from onefinance.indicators.universe import read_symbols

    tickers = members(symbols, watchlist, optional=True)
    result = _make_client(config).get_regime(
        read_symbols(tickers, symbols_file) if tickers or symbols_file is not None else None,
        benchmark=benchmark,
        max_workers=max_workers,
        min_interval_ms=min_interval_ms,
        as_of=as_of,
        provider=provider,
        no_cache=no_cache,
    )
    _emit(
        make_envelope("regime", result["data"], result["metadata"]),
        fmt,
        summary=summary,
        fields=fields,
        explain=explain,
    )


@app.command("market-top")
def market_top(
    symbols: list[str] | None = typer.Argument(None, help="US tickers, separated by spaces."),
    watchlist: str | None = typer.Option(None, help="Include a local named ticker group."),
    max_workers: int = typer.Option(2, help="Concurrent histories (1–8)."),
    min_interval_ms: int = typer.Option(
        0, help="Minimum spacing between history starts in ms (0–60000)."
    ),
    symbols_file: str | None = typer.Option(
        None, help="UTF-8 tickers separated by commas or whitespace."
    ),
    benchmark: str = typer.Option("SPY", help="Benchmark for highs and relative returns."),
    cohort_label: str | None = typer.Option(
        None, help="Version label for a caller-supplied cohort."
    ),
    thresholds: str | None = typer.Option(
        None,
        "--thresholds",
        help='JSON object overriding market-top-thresholds-v1, e.g. {"near_high_pct": 3}.',
    ),
    history_lags: str | None = typer.Option(
        None,
        help="Comma-separated lag sessions for point-in-time snapshots (0-252; default 21,63).",
    ),
    as_of: str | None = typer.Option(None, help="Cutoff YYYY-MM-DD, last completed US session."),
    provider: str | None = typer.Option(None, help=_HELP_PROVIDER),
    no_cache: bool = no_cache_option(),
    config: str | None = typer.Option(None, envvar="OFCLIENT_CONFIG", help=_HELP_CONFIG),
    fields: str | None = fields_option(),
    summary: bool = summary_option(),
    fmt: str = output_option(),
) -> None:
    """Market-top evidence components before any composite; no top call.

    Omit tickers for the versioned 11 sector-ETF cohort
    (sector-etfs-v1); a supplied list, --watchlist or --symbols-file
    replaces it and is labeled caller-supplied unless --cohort-label
    names it. Components: benchmark distance from its 252-session
    high and new-high confirmation, breadth (% above MA50/MA200,
    advances/declines, new highs/lows), leadership excess returns,
    failed breakouts in 21 sessions, and ftd/regime distribution
    counts. Thresholds are market-top-thresholds-v1 unless
    --thresholds overrides them (labeled caller_override). The
    composite is an equal-weighted flag-rate mean, null unless every
    component is evaluable and the cohort fetched completely.
    --history-lags replays point-in-time snapshots.
    Python and MCP: get_market_top.

    Example: ofclient market-top --benchmark SPY
    Example: ofclient market-top XLK XLF XLE --benchmark QQQ --as-of 2026-12-29
    """
    from onefinance.indicators.universe import read_symbols

    try:
        parsed_thresholds = json.loads(thresholds) if thresholds else None
        lags = (
            [int(part) for part in history_lags.split(",") if part.strip()]
            if history_lags
            else None
        )
    except ValueError:
        raise InvalidArgumentError(
            "Use a JSON object for --thresholds and comma-separated integers for --history-lags."
        ) from None
    if parsed_thresholds is not None and not isinstance(parsed_thresholds, dict):
        raise InvalidArgumentError("--thresholds must be a JSON object.")
    tickers = members(symbols, watchlist, optional=True)
    result = _make_client(config).get_market_top(
        read_symbols(tickers, symbols_file) if tickers or symbols_file is not None else None,
        benchmark=benchmark,
        cohort_label=cohort_label,
        thresholds=parsed_thresholds,
        history_lags=lags,
        max_workers=max_workers,
        min_interval_ms=min_interval_ms,
        as_of=as_of,
        provider=provider,
        no_cache=no_cache,
    )
    _emit(
        make_envelope("market-top", result["data"], result["metadata"]),
        fmt,
        summary=summary,
        fields=fields,
    )


@app.command()
def matrix(
    symbols: list[str] | None = typer.Argument(None, help="US tickers, separated by spaces."),
    watchlist: str | None = typer.Option(None, help="Include a local named ticker group."),
    max_workers: int = typer.Option(2, help="Concurrent histories (1–8)."),
    min_interval_ms: int = typer.Option(
        0, help="Minimum spacing between history starts in ms (0–60000)."
    ),
    symbols_file: str | None = typer.Option(
        None, help="UTF-8 tickers separated by commas or whitespace."
    ),
    benchmark: str = typer.Option("SPY", help="Relative performance benchmark."),
    as_of: str | None = typer.Option(None, help="Cutoff YYYY-MM-DD, last completed US session."),
    provider: str | None = typer.Option(None, help=_HELP_PROVIDER),
    strict: bool = typer.Option(
        False,
        "--strict",
        help="Require all legs on one complete USD split-adjusted feed (default yfinance).",
    ),
    no_cache: bool = no_cache_option(),
    config: str | None = typer.Option(None, envvar="OFCLIENT_CONFIG", help=_HELP_CONFIG),
    fields: str | None = fields_option(),
    summary: bool = summary_option(),
    fmt: str = output_option(),
) -> None:
    """Use matrix for pairwise close ratios, relative returns and 20-day momentum z-scores.

    The benchmark is included once. Each pair divides the row close by the column close.

    Example: ofclient matrix QQQ SMH XLF --benchmark SPY --strict
    """
    from onefinance.indicators.universe import read_symbols

    tickers = members(symbols, watchlist, optional=True)
    result = _make_client(config).get_matrix(
        read_symbols(tickers, symbols_file),
        benchmark=benchmark,
        max_workers=max_workers,
        min_interval_ms=min_interval_ms,
        as_of=as_of,
        provider=provider,
        no_cache=no_cache,
        strict=strict,
    )
    _emit(
        make_envelope("matrix", result["data"], result["metadata"]),
        fmt,
        summary=summary,
        fields=fields,
    )


@app.command()
def rotation(
    symbols: list[str] | None = typer.Argument(None, help="US tickers, separated by spaces."),
    watchlist: str | None = typer.Option(None, help="Include a local named ticker group."),
    max_workers: int = typer.Option(2, help="Concurrent histories (1–8)."),
    min_interval_ms: int = typer.Option(
        0, help="Minimum spacing between history starts in ms (0–60000)."
    ),
    symbols_file: str | None = typer.Option(
        None, help="UTF-8 tickers separated by commas or whitespace."
    ),
    benchmark: str = typer.Option("SPY", help="Relative performance benchmark."),
    as_of: str | None = typer.Option(None, help="Cutoff YYYY-MM-DD, last completed US session."),
    provider: str | None = typer.Option(None, help=_HELP_PROVIDER),
    no_cache: bool = no_cache_option(),
    config: str | None = typer.Option(None, envvar="OFCLIENT_CONFIG", help=_HELP_CONFIG),
    fields: str | None = fields_option(),
    summary: bool = summary_option(),
    explain: bool = typer.Option(
        False,
        "--explain",
        help="Add per-sector phase checks (63-session excess return and its change) "
        "with actual values and thresholds. --format table prints a checklist.",
    ),
    fmt: str = output_option(),
) -> None:
    """Use rotation for sector ETF strength and changes in leadership.

    Omit tickers to use the 11 sector ETFs. A supplied list replaces them.

    Example: ofclient rotation XLK XLF XLE --benchmark SPY
    """
    from onefinance.indicators.universe import read_symbols

    tickers = members(symbols, watchlist, optional=True)
    result = _make_client(config).get_rotation(
        read_symbols(tickers, symbols_file) if tickers or symbols_file is not None else None,
        benchmark=benchmark,
        max_workers=max_workers,
        min_interval_ms=min_interval_ms,
        as_of=as_of,
        provider=provider,
        no_cache=no_cache,
    )
    _emit(
        make_envelope("rotation", result["data"], result["metadata"]),
        fmt,
        summary=summary,
        fields=fields,
        explain=explain,
    )


@app.command()
def profile(
    symbol: str = typer.Argument(..., help="Ticker symbol, e.g. AAPL"),
    window: int = typer.Option(60, help="Daily sessions 1–1260."),
    bins: int = typer.Option(24, help="Price bins 2–200."),
    value_area: float = typer.Option(70, help="Target volume percent (0,100]."),
    as_of: str | None = typer.Option(None, help="Completed US session through YYYY-MM-DD."),
    provider: str | None = typer.Option(None, help=_HELP_PROVIDER),
    no_cache: bool = no_cache_option(),
    config: str | None = typer.Option(None, envvar="OFCLIENT_CONFIG", help=_HELP_CONFIG),
    fields: str | None = fields_option(),
    summary: bool = summary_option(),
    fmt: str = output_option(),
) -> None:
    """Estimate volume by price from daily ranges, including the point of control and value area.

    Example: ofclient profile AAPL --window 60 --bins 24 --value-area 70
    """
    result = _make_client(config).get_profile(
        symbol,
        window=window,
        bins=bins,
        value_area=value_area,
        as_of=as_of,
        provider=provider,
        no_cache=no_cache,
    )
    _emit(
        make_envelope("profile", result["data"], result["metadata"]),
        fmt,
        summary=summary,
        fields=fields,
    )


@app.command()
def frames(
    symbol: str = typer.Argument(..., help="Ticker symbol, e.g. AAPL"),
    as_of: str | None = typer.Option(None, help="Completed US session through YYYY-MM-DD."),
    provider: str | None = typer.Option(None, help=_HELP_PROVIDER),
    no_cache: bool = no_cache_option(),
    config: str | None = typer.Option(None, envvar="OFCLIENT_CONFIG", help=_HELP_CONFIG),
    fields: str | None = fields_option(),
    summary: bool = summary_option(),
    explain: bool = typer.Option(
        False,
        "--explain",
        help="Add per-timeframe trend-up and pattern-alignment checks with actual "
        "values and thresholds. --format table prints a checklist.",
    ),
    fmt: str = output_option(),
) -> None:
    """Compare trends, breakouts and VCP across completed days, weeks and months.

    Example: ofclient frames AAPL --as-of 2026-06-30
    """
    result = _make_client(config).get_frames(
        symbol,
        as_of=as_of,
        provider=provider,
        no_cache=no_cache,
    )
    _emit(
        make_envelope("frames", result["data"], result["metadata"]),
        fmt,
        summary=summary,
        fields=fields,
        explain=explain,
    )


@app.command()
def structure(
    symbol: str = typer.Argument(..., help="One US ticker, e.g. NVDA."),
    benchmark: str = typer.Option("SPY", help="Relative-strength comparison symbol."),
    pivot_width: int = typer.Option(3, help="Bars on each side of a confirmed swing (1–30)."),
    as_of: str | None = typer.Option(None, help="Last completed session on or before YYYY-MM-DD."),
    provider: str | None = typer.Option(None, help=_HELP_PROVIDER),
    no_cache: bool = no_cache_option(),
    config: str | None = typer.Option(None, envvar="OFCLIENT_CONFIG", help=_HELP_CONFIG),
    fields: str | None = fields_option(),
    summary: bool = summary_option(),
    explain: bool = typer.Option(
        False,
        "--explain",
        help="Add trend-template, pocket-volume, RS-high and up/down-volume checks. "
        "--format table prints a checklist.",
    ),
    fmt: str = output_option(),
) -> None:
    """Daily trend, volatility, volume, relative strength, confirmed swings and open gaps.

    Compare closes on matching benchmark dates. Inspect recent_patterns for
    channel breaks and engulfing candles, and warnings for missing inputs.
    Python and MCP: get_structure.
    Example: ofclient structure AAPL --benchmark SPY --as-of 2026-09-11
    """
    data, meta = analyze(
        _make_client(config),
        "structure",
        symbol,
        as_of,
        provider,
        no_cache,
        benchmark=benchmark,
        width=pivot_width,
    )
    _emit(
        make_envelope("structure", data, meta), fmt, summary=summary, fields=fields, explain=explain
    )


@app.command()
def ftd(
    symbol: str = typer.Argument("^GSPC", help="One index or ETF, e.g. ^IXIC or SPY."),
    gain_pct: float = typer.Option(1.25, help="Minimum follow-through gain in percent."),
    first_day: int = typer.Option(4, help="First eligible rally day (at least 2)."),
    last_day: int = typer.Option(
        10, help="Last eligible rally day, inclusive (at least --first-day)."
    ),
    as_of: str | None = typer.Option(None, help="Last completed session on or before YYYY-MM-DD."),
    provider: str | None = typer.Option(None, help=_HELP_PROVIDER),
    no_cache: bool = no_cache_option(),
    config: str | None = typer.Option(None, envvar="OFCLIENT_CONFIG", help=_HELP_CONFIG),
    fields: str | None = fields_option(),
    summary: bool = summary_option(),
    explain: bool = typer.Option(
        False,
        "--explain",
        help="Add FTD confirmation, rally-window and distribution checks with actual "
        "values and thresholds. --format table prints a checklist.",
    ),
    fmt: str = output_option(),
) -> None:
    """Follow-through and distribution days for one index or ETF.

    A qualifying rally day needs a gain at or above --gain-pct on higher volume
    than the previous session. Read events for confirmations and invalidations,
    and distribution_pressure for active 5/15/25-session age counts.
    Python and MCP: get_ftd.
    Example: ofclient ftd SPY --first-day 4 --last-day 10
    """
    data, meta = analyze(
        _make_client(config),
        "ftd",
        symbol,
        as_of,
        provider,
        no_cache,
        gain_pct=gain_pct,
        first=first_day,
        last=last_day,
    )
    _emit(make_envelope("ftd", data, meta), fmt, summary=summary, fields=fields, explain=explain)


@app.command()
def vcp(
    symbol: str = typer.Argument(..., help="One US ticker, e.g. NVDA."),
    benchmark: str = typer.Option("SPY", help="Relative-strength comparison symbol."),
    pivot_width: int = typer.Option(3, help="Bars on each side of a confirmed swing (1–30)."),
    pivot_basis: str = typer.Option(
        "last", help="VCP pivot: final leg high (last) or consolidation high (range)."
    ),
    min_contractions: int = typer.Option(
        2, help="VCP minimum consecutive contractions (at least 2)."
    ),
    max_final_depth_pct: float = typer.Option(
        10.0, help="VCP final pullback limit in percent (above 0, up to 100)."
    ),
    as_of: str | None = typer.Option(None, help="Last completed session on or before YYYY-MM-DD."),
    provider: str | None = typer.Option(None, help=_HELP_PROVIDER),
    no_cache: bool = no_cache_option(),
    config: str | None = typer.Option(None, envvar="OFCLIENT_CONFIG", help=_HELP_CONFIG),
    fields: str | None = fields_option(),
    summary: bool = summary_option(),
    explain: bool = typer.Option(
        False,
        "--explain",
        help="Add per-rule checks with actual values and thresholds. "
        "--format table prints a checklist.",
    ),
    fmt: str = output_option(),
) -> None:
    """Identify successive shallower pullbacks with higher lows.

    Inspect contractions, trend_checks and breakout for price and volume evidence.
    Python and MCP: get_vcp.
    Example: ofclient vcp NVDA --pivot-basis range --min-contractions 3
    """
    data, meta = analyze(
        _make_client(config),
        "vcp",
        symbol,
        as_of,
        provider,
        no_cache,
        width=pivot_width,
        benchmark=benchmark,
        minimum=min_contractions,
        pivot_basis=pivot_basis,
        max_depth=max_final_depth_pct,
    )
    _emit(make_envelope("vcp", data, meta), fmt, summary=summary, fields=fields, explain=explain)


@app.command()
def stage(
    watchlist: str | None = typer.Option(None, help="Include a local named ticker group."),
    symbols: list[str] | None = typer.Argument(None, help="One or more US symbols, e.g. NVDA AMD."),
    within: int | None = typer.Option(
        None, help="Require a change in the last 1–225 completed weeks."
    ),
    stats: bool = typer.Option(
        False,
        "--stats",
        help="Returns and drawdowns after 4, 13 and 26 weeks. Defaults to --within 225.",
    ),
    from_stage: int | None = typer.Option(
        None, help="Previous stage (0–4). Default window is one week, or 225 with --stats."
    ),
    to_stage: int | None = typer.Option(
        None, help="Destination of a change (0–4). Use --stage for the current stage."
    ),
    transition: str | None = typer.Option(
        None, help="Current status: pending, confirmed or unresolved."
    ),
    with_vcp: bool = typer.Option(
        False, "--vcp", help="Add daily VCP at the cutoff and each matched transition."
    ),
    vcp_state: str | None = typer.Option(
        None, help="Cutoff VCP: contracting, broken_out, invalidated or no_pattern."
    ),
    transition_vcp_state: str | None = typer.Option(
        None, help="Filter by VCP state at the change. Same choices as --vcp-state."
    ),
    maturity: str | None = typer.Option(
        None, help="Stage 2 filter by observed base count. early 1–2, middle 3–4, late 5+."
    ),
    stage_filter: int | None = typer.Option(
        None,
        "--stage",
        help="Filter confirmed stages 1–4 or 0 for transitional. Returns batch output.",
    ),
    history: bool = typer.Option(
        False, "--history", help="Include changes dated at the confirming weekly close."
    ),
    as_of: str | None = typer.Option(
        None, help="Use the last complete NYSE week through YYYY-MM-DD."
    ),
    benchmark: str = typer.Option(
        "SPY", help="Compare relative strength and --stats returns. Does not determine stage."
    ),
    provider: str | None = typer.Option(None, help=_HELP_PROVIDER),
    no_cache: bool = no_cache_option(),
    config: str | None = typer.Option(None, envvar="OFCLIENT_CONFIG", help=_HELP_CONFIG),
    batch: bool = typer.Option(
        False, "--batch", help="Always return data.results and data.errors, even for one ticker."
    ),
    fields: str | None = fields_option(),
    summary: bool = summary_option(),
    explain: bool = typer.Option(
        False,
        "--explain",
        help="Add the stage rule checks, confirmation status and evidence. "
        "--format table prints a checklist.",
    ),
    fmt: str = output_option(),
) -> None:
    """Estimate the weekly trading stage and report six daily Minervini price checks.

    Stages 1–4 are basing, advancing, topping and declining. Two consecutive
    weeks confirm a change. A null stage means transitional. Inspect candidate_phase
    and transition for pending changes. The scan needs 35 complete weeks.

    Try ofclient stage NVDA --history or ofclient stage NVDA AMD --stage 2.
    Inspect base_count, bases and stage_2_maturity for non-overlapping daily
    base breakouts during the current Stage 2. With no observed base, maturity
    is null. Multiple symbols or any filter return data.results and data.errors.
    A transition scan skips the initial classification. Use 0 for transitional.
    --history retains the full timeline alongside matched_transitions.
    --stats returns transition_stats per symbol, overall and by_pair (e.g. 0->2).
    Each horizon counts only complete weekly paths from confirmation through --as-of.
    Check horizons.13.relative for paired samples, mean excess in percentage
    points and the share beating the benchmark. Ties do not count as wins.
    Example: ofclient stage NVDA --to-stage 2 --stats --benchmark QQQ
    Example: ofclient stage AAPL AMD --from-stage 1 --to-stage 2 --within 12 --vcp
    Example: ofclient stage NVDA AMD --maturity early
    """
    from onefinance.indicators.stage import scan_stages

    symbols = members(symbols, watchlist)
    data, meta = scan_stages(
        _make_client(config),
        symbols,
        force_batch=batch,
        as_of=as_of,
        benchmark=benchmark,
        history=history,
        stage=stage_filter,
        maturity=maturity,
        within=within,
        from_stage=from_stage,
        to_stage=to_stage,
        transition=transition,
        with_vcp=with_vcp,
        vcp_state=vcp_state,
        transition_vcp_state=transition_vcp_state,
        stats=stats,
        provider=provider,
        no_cache=no_cache,
    )
    _emit(make_envelope("stage", data, meta), fmt, summary=summary, fields=fields, explain=explain)


@app.command()
def patterns(
    ctx: typer.Context,
    watchlist: str | None = typer.Option(None, help="Include a local named ticker group."),
    symbols: list[str] | None = typer.Argument(None, help="One or more US tickers, e.g. NVDA AMD."),
    lifecycle: bool = typer.Option(
        False, "--lifecycle", help="Initial state and subsequent changes over --within N (N >= 2)."
    ),
    stage_filter: int | None = typer.Option(
        None, "--stage", help="Filter the last complete week by stage (1–4, 0 transitional)."
    ),
    target_pct: float | None = typer.Option(
        None, help="Positive upside threshold in percent (default 5). Implies --stats."
    ),
    by_stage: bool = typer.Option(
        False,
        "--by-stage",
        help="Group stats by weekly stage at each signal close. Implies --stats.",
    ),
    stats: bool = typer.Option(
        False, "--stats", help="Run counts, returns and close drawdowns over --within 2–1260 bars."
    ),
    category: str | None = typer.Option(
        None,
        help="Restrict --include or the default scan to one category: " + ", ".join(CATEGORIES),
    ),
    timeframe: str = typer.Option(
        "daily",
        help="daily, weekly or both (confluence). Weekly excludes inside-day and earnings.",
    ),
    within: int = typer.Option(
        1, help="Latest match in the last 1–60 completed bars, up to 1260 with --stats."
    ),
    require_all: bool = typer.Option(
        False, "--require-all", help="Require every selected detector on the same bar."
    ),
    min_matches: int | None = typer.Option(
        None, help="Minimum matching detectors on one bar. Exclusive with --require-all."
    ),
    matched_only: bool = typer.Option(
        False,
        "--matched-only",
        help="Show matches only. Unavailable detectors appear in metadata.insufficient_data.",
    ),
    level: float | None = typer.Option(
        None,
        help="Fixed horizontal or breakdown price. Enables level-hold (3 closes).",
    ),
    anchor: str | None = typer.Option(
        None, help="Anchored VWAP start: high (default), low, breakout, earnings or YYYY-MM-DD."
    ),
    report_date: str | None = typer.Option(
        None, help="EPS report date YYYY-MM-DD. Supply when calendar timing is missing."
    ),
    earnings_session: str | None = typer.Option(
        None,
        help="First session opening after the report (YYYY-MM-DD). Required for earnings scans.",
    ),
    include: str | None = typer.Option(
        None,
        "--include",
        "--patterns",
        help="Comma-separated names. Default daily scans: "
        + ", ".join(PATTERN_NAMES)
        + ". Optional with --level: level-hold. With --earnings-session: "
        + ", ".join(CATEGORIES["earnings"])
        + ". Both: "
        + ", ".join(CATEGORIES["confluence"]),
    ),
    benchmark: str = typer.Option(
        "SPY", help="Benchmark for relative strength and paired --stats returns."
    ),
    pivot_width: int = typer.Option(3, help="Bars on each side of a confirmed swing (1–30)."),
    pivot_basis: str = typer.Option(
        "last", help="VCP pivot: final leg high (last) or consolidation high (range)."
    ),
    min_contractions: int = typer.Option(
        2, help="VCP minimum consecutive contractions (at least 2)."
    ),
    max_final_depth_pct: float = typer.Option(
        10.0, help="VCP final pullback limit in percent (above 0, up to 100)."
    ),
    as_of: str | None = typer.Option(None, help="Last completed session on or before YYYY-MM-DD."),
    provider: str | None = typer.Option(None, help=_HELP_PROVIDER),
    no_cache: bool = no_cache_option(),
    config: str | None = typer.Option(None, envvar="OFCLIENT_CONFIG", help=_HELP_CONFIG),
    batch: bool = typer.Option(
        False, "--batch", help="Always return data.results and data.errors, even for one ticker."
    ),
    fields: str | None = fields_option(),
    summary: bool = summary_option(),
    explain: bool = typer.Option(
        False,
        "--explain",
        help="Add per-pattern rule checks (passed, actual, threshold) and evidence. "
        "With --format table, print a checklist.",
    ),
    fmt: str = output_option(),
) -> None:
    """Discover detectors offline with patterns list, patterns list --category base
    or patterns describe vcp. Uppercase LIST and DESCRIBE are ticker symbols.

    Scan one or more symbols. Read data.patterns[NAME] for one ticker or
    data.results[SYMBOL].patterns[NAME] and data.errors for a batch.

    Use --timeframe both or --category confluence for daily and completed
    weekly evidence. Try patterns AAPL NVDA --category confluence --within 5.
    With --stats each consecutive run counts once at its first observed close.
    Dated detectors also report event_dates for --within > 1. Inspect
    stats.event_count and stats.event_horizons for returns from trigger closes.
    --stats includes MFE, MAE, time to peak and upside hit rates.
    --stage filters symbols at the cutoff. --stats includes paired benchmark
    returns under each horizon's relative field. The default benchmark is SPY.
    Add --explain for rule checks behind each state.
    Use --by-stage with --within 2–1260 for stats.by_stage. Stage 0 means
    transitional. Unknown means insufficient history. Check event_stages
    for the stage at each trigger.

    Swing confirmation uses --pivot-width bars on each side. VCP, relative
    strength and PEAD use --benchmark. Use --category earnings with
    --earnings-session to include the EPS and drift screens. earnings-gap.context
    compares VCP and breakout states, the gap fill date and anchored VWAP.

    Weekly scans count --within and lookbacks in weeks. Use the final trading
    date of a completed week for a dated --anchor. Try
    ofclient patterns NVDA --timeframe weekly --category base --within 4

    Growth scans include three-weeks-tight (completed NYSE weeks only).
    Inspect breakout.quality for pivot extension, 1.5x volume and retest or failure timing.
    Channel breakouts use boundaries confirmed before the latest session.

    With --within greater than 1, state and evidence describe the latest
    match, or the cutoff if none matched. Check matched_on, match_dates and
    current_state. When the match has ended, current holds the cutoff
    evidence. --explain uses the same snapshot as state, and adds
    explanation.current for the cutoff. Ongoing setups can match on
    multiple dates. Check metadata.unavailable_sessions for gaps in
    detector coverage.

    Example: ofclient patterns NVDA --include spring,upthrust --within 5 --matched-only
    """
    if symbols and symbols[0] in ("list", "describe"):
        from onefinance.cli.catalog import catalog

        provided = {
            key
            for key in ctx.params
            if ctx.get_parameter_source(key) == ParameterSource.COMMANDLINE
        }
        if provided - {"symbols", "category", "timeframe", "fmt"}:
            raise InvalidArgumentError(
                "Catalog accepts only --format and list filters --category and --timeframe."
            )
        listing = catalog(symbols, category, timeframe if "timeframe" in provided else None)
        if fmt != "json" and symbols[0] == "list":
            table_rows = [
                dict(
                    name=row["name"],
                    category=",".join(row["categories"]),
                    frames=",".join(row["timeframes"]),
                    requires=",".join(row["requires"]),
                    scan=row["scan_supported"],
                )
                for row in listing["patterns"]
            ]
            _emit(make_envelope("patterns list", table_rows, dict(offline=True)), fmt)
            return
        _emit(make_envelope("patterns " + symbols[0], listing, dict(offline=True)), fmt)
        return
    client = _make_client(config)
    shared: dict[str, Any] = {}
    results: dict[str, Any] = {}
    errors: dict[str, Any] = {}
    sources: dict[str, Any] = {}
    symbols = members(symbols, watchlist)
    unique = list(dict.fromkeys(s.strip().upper() for s in symbols))
    first_error: FinanceError | None = None
    for symbol in unique:
        try:
            normalize_symbol(symbol)
        except InvalidArgumentError as exc:
            errors[symbol] = exc.to_dict()
            if first_error is None:
                first_error = exc
            continue
        try:
            data, meta = analyze(
                client,
                "patterns",
                symbol,
                as_of,
                provider,
                no_cache,
                include=include,
                category=category,
                matched_only=matched_only,
                require_all=require_all,
                min_matches=min_matches,
                series_cache=shared,
                stats=stats,
                by_stage=by_stage,
                target_pct=target_pct,
                stage=stage_filter,
                lifecycle=lifecycle,
                within=within,
                timeframe=timeframe,
                earnings_session=earnings_session,
                level=level,
                anchor=anchor,
                report_date=report_date,
                width=pivot_width,
                benchmark=benchmark,
                minimum=min_contractions,
                pivot_basis=pivot_basis,
                max_depth=max_final_depth_pct,
            )
        except FinanceError as exc:
            if len(symbols) == 1 or isinstance(exc, InvalidArgumentError):
                raise
            if first_error is None:
                first_error = exc
            errors[symbol] = exc.to_dict()
            continue
        if len(symbols) == 1 and not batch:
            _emit(
                make_envelope("patterns", data, meta),
                fmt,
                summary=summary,
                fields=fields,
                explain=explain,
            )
            return
        if symbol != benchmark.strip().upper():
            shared.pop(symbol, None)
        sources[symbol] = meta
        if (
            meta.get("stage_matched", True)
            and meta.get("combination_matched", True)
            and (not matched_only or data["patterns"])
        ):
            results[symbol] = data
    if not sources and first_error is not None:
        raise first_error
    _emit(
        make_envelope(
            "patterns",
            dict(results=results, errors=errors),
            dict(by_symbol=sources, requested=unique, covered=len(sources), partial=bool(errors)),
        ),
        fmt,
        summary=summary,
        fields=fields,
        explain=explain,
    )


@app.command()
def comps_replay(
    include_research: bool = typer.Option(
        False, "--include-research", help="Return the recorded research batch."
    ),
    path: str = typer.Argument(..., help="Saved JSON from comps --manifest, or - to read stdin."),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
) -> None:
    """Rebuild EV, returns and peer statistics from a saved comparison offline.
    Accepts the original CLI JSON, the data object, or its manifest alone.

    EXAMPLES
      ofclient comps-replay comparison.json --fields statistics.pe_ratio
    """
    from pathlib import Path

    from onefinance.core.comps import replay_comps

    try:
        payload = json.loads(
            sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
        )
        if not isinstance(payload, dict):
            raise InvalidArgumentError("Expected a JSON object.")
        data = payload.get("data", payload)
        if not isinstance(data, dict):
            raise InvalidArgumentError("Missing comparison data.")
        result = replay_comps(data.get("manifest", data), include_research=include_research)
        _emit(
            make_envelope(
                "comps-replay",
                result.wire(),
                {**result.metadata(), "offline": True},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("comps-replay", exc)
    except (OSError, ValueError):
        _error_exit("comps-replay", InvalidArgumentError("Cannot read comparison JSON."))


@app.command()
def comps(
    symbol: str = typer.Argument(..., help="Target ticker."),
    peers: str | None = typer.Option(
        None, help="Comma-separated peers. Default uses up to eight suggestions."
    ),
    benchmark: str = typer.Option("SPY", help="Shared benchmark for 21-session comparisons."),
    max_workers: int = typer.Option(4, min=1, max=16, help="Maximum concurrent symbols."),
    request_budget: int = typer.Option(
        64, min=1, help="Client calls, including batches, cache hits and explicit retries."
    ),
    manifest: bool = typer.Option(
        False, "--manifest", help="Save balances, price bars and formulas for offline comps-replay."
    ),
    include_research: bool = typer.Option(
        False, "--include-research", help="Return the research batch used for the comparison."
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """Compare FY growth, margins, returns, leverage and valuation by peer.
    Inspect rows[].metrics for basis and units, and exclusions for missing values.
    Statistics exclude the target. Premium compares target to positive peer median.

    EXAMPLES
      ofclient comps AAPL --peers MSFT,GOOGL
      ofclient comps AAPL --fields statistics.pe_ratio
      ofclient comps AAPL --peers MSFT --manifest
      ofclient comps AAPL --peers MSFT --include-research
    """
    try:
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_comps(
                symbol,
                peers.split(",") if peers is not None else None,
                benchmark=benchmark,
                max_workers=max_workers,
                request_budget=request_budget,
                manifest=manifest,
                no_cache=no_cache,
                include_research=include_research,
            )
        _emit(
            make_envelope("comps", result.wire(), {**activity.metadata, **result.metadata()}),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("comps", exc)


@app.command()
def research(
    symbols: list[str] = typer.Argument(..., help="Space- or comma-separated tickers."),
    benchmark: str = typer.Option("SPY", help="Shared benchmark for 21-session comparisons."),
    max_workers: int = typer.Option(4, min=1, max=16, help="Maximum concurrent symbols."),
    request_budget: int = typer.Option(
        64, min=1, help="Client calls, including batches, cache hits and explicit retries."
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """Batch company profiles, quotes, annual flows, ratios, EV and relative performance.
    Inspect rows[].covered and errors. Budgets count client calls, not HTTP requests.

    EXAMPLES
      ofclient research AAPL MSFT --benchmark QQQ
      ofclient research AAPL,MSFT --request-budget 5 --fields requests_used,rows.0.errors
    """
    try:
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_research(
                [s for arg in symbols for s in arg.split(",")],
                benchmark=benchmark,
                max_workers=max_workers,
                request_budget=request_budget,
                no_cache=no_cache,
            )
        _emit(
            make_envelope("research", result.wire(), {**activity.metadata, **result.metadata()}),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("research", exc)


@app.command()
def ev(
    symbol: str = typer.Argument(..., help="Ticker symbol"),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """
    Reconcile equity value, debt, preferred equity, minority interest and available cash.
    Compare with vendor EV only when currencies match. Missing inputs stay null.

    EXAMPLES
      ofclient ev AAPL
      ofclient ev JPM --fields equity_value,debt,preferred_equity,enterprise_value
    """
    try:
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_enterprise_value(symbol, no_cache=no_cache)
        _emit(
            make_envelope(
                "ev", result.model_dump(mode="json"), {**activity.metadata, **result.metadata()}
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("ev", exc)


@app.command("sector-valuation")
def sector_valuation(
    symbol: str = typer.Argument(..., help="Ticker symbol"),
    classification: str | None = typer.Option(
        None,
        "--classification",
        help="bank, reit, software or other. Default: read the profile sector/industry.",
    ),
    path: str | None = typer.Option(
        None,
        "--inputs",
        help="JSON object with caller ffo adjustments, affo recurring capex "
        "and nav assumptions, each with source and definition. Use - for stdin.",
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """
    Sector-specific valuation: bank P/TBV and ROE, REIT FFO/AFFO/NAV,
    software EV/sales plus growth and margin (Rule-of-40-style sum).
    Classification source is stated; metrics for other classifications
    are unsuitable with a reason, and missing components stay missing.
    AFFO and NAV need caller --inputs; they are never approximated
    from total capex or book value.

    EXAMPLES
      ofclient sector-valuation JPM
      ofclient sector-valuation PLD --inputs nav.json --fields classification,metrics
      ofclient sector-valuation MSFT --classification software
    """
    from pathlib import Path

    try:
        inputs = None
        if path:
            raw = json.loads(
                sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
            )
            inputs = raw.get("data") if isinstance(raw, dict) and "data" in raw else raw
            if not isinstance(inputs, dict):
                raise InvalidArgumentError("Expected a JSON object of caller inputs.")
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_sector_valuation(
                symbol, classification=classification, inputs=inputs, no_cache=no_cache
            )
        _emit(
            make_envelope(
                "sector-valuation",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("sector-valuation", exc)
    except (OSError, ValueError):
        _error_exit("sector-valuation", InvalidArgumentError("Cannot read sector valuation JSON."))


@app.command()
def sotp(
    symbol: str = typer.Argument(..., help="Ticker symbol"),
    path: str | None = typer.Option(
        None,
        "--inputs",
        help="JSON object with per-segment assumptions, corporate treatment, "
        "net_debt/other_assets overrides and period_end. Use - for stdin.",
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """
    Sum-of-the-parts from filed annual business-segment revenue and
    operating income. Each segment needs a caller assumption in
    --inputs (member, method, multiple or value, ownership_pct, peers,
    source, definition); segments without one are null with a reason
    and the total is partial. Corporate expense and net debt are
    deducted once; eliminations are reconciled, not deducted again.

    EXAMPLES
      ofclient sotp GOOGL --inputs sotp.json
      ofclient sotp AMZN --inputs sotp.json --fields equity_value,sensitivity
    """
    from pathlib import Path

    try:
        inputs = None
        if path:
            raw = json.loads(
                sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
            )
            inputs = raw.get("data") if isinstance(raw, dict) and "data" in raw else raw
            if not isinstance(inputs, dict):
                raise InvalidArgumentError("Expected a JSON object of caller inputs.")
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_sum_of_parts(symbol, inputs=inputs, no_cache=no_cache)
        _emit(
            make_envelope(
                "sotp",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("sotp", exc)
    except (OSError, ValueError):
        _error_exit("sotp", InvalidArgumentError("Cannot read sum-of-the-parts JSON."))


@app.command()
def transcript(
    symbol: str = typer.Argument(..., help="Ticker symbol"),
    path: str = typer.Option(
        ...,
        "--inputs",
        help="JSON object with source, license and text or rows, plus optional "
        "promises/outcomes. Use - for stdin.",
    ),
    query: str | None = typer.Option(None, "--query", help="Search the full transcript"),
    speaker: str | None = typer.Option(None, "--speaker", help="Only this speaker's turns"),
    section: str | None = typer.Option(
        None,
        "--section",
        help="prepared_remarks, qna, operator_instructions, preamble or unknown",
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """
    Index a caller-authorized earnings-call transcript. Inputs carry
    source, license and exactly one of text or structured rows; no
    transcript is fetched. Prepared remarks and Q&A are separated with
    speakers, verbatim timestamps (null when unstated) and character
    spans. Caller promises cite a quote or span, explicit guidance-like
    sentences are extracted, and each is judged met/missed/unresolved
    against caller outcomes (or provider earnings actuals) only with a
    matching unit and comparator.

    EXAMPLES
      ofclient transcript MSFT --inputs call.json
      ofclient transcript MSFT --inputs call.json --query revenue --section qna
    """
    from pathlib import Path

    try:
        raw = json.loads(
            sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
        )
        inputs = raw.get("data") if isinstance(raw, dict) and "data" in raw else raw
        if not isinstance(inputs, dict):
            raise InvalidArgumentError("Expected a JSON object of caller inputs.")
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_transcript_evidence(
                symbol,
                inputs=inputs,
                query=query,
                speaker=speaker,
                section=section,
                no_cache=no_cache,
            )
        _emit(
            make_envelope(
                "transcript",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("transcript", exc)
    except (OSError, ValueError):
        _error_exit("transcript", InvalidArgumentError("Cannot read transcript JSON."))


@app.command("analyst-sentiment")
def analyst_sentiment(
    symbol: str = typer.Argument(..., help="Ticker symbol"),
    path: str | None = typer.Option(
        None,
        "--inputs",
        help="JSON object with caller history rows, reported aggregates, "
        "history_complete_from, snapshot_dates and stale_days. Use - for stdin.",
    ),
    provider: str | None = typer.Option(None, "--provider", help="Force a provider"),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """
    Analyst sentiment changes by firm: coverage, initiations, drops,
    rating changes and target revisions, kept separate. Provider
    rating-change rows merge with caller --inputs history; initiations
    and drops are claimed only on explicit actions or a declared
    complete history, otherwise firms are first_observed or stale.
    Snapshots show the active target distribution and computed
    dispersion beside reported aggregates, and coverage change
    decomposes into entries, exits and continuing revisions.

    EXAMPLES
      ofclient analyst-sentiment MSFT
      ofclient analyst-sentiment MSFT --inputs history.json --fields snapshots,coverage_changes
    """
    from pathlib import Path

    try:
        inputs = None
        if path:
            raw = json.loads(
                sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
            )
            inputs = raw.get("data") if isinstance(raw, dict) and "data" in raw else raw
            if not isinstance(inputs, dict):
                raise InvalidArgumentError("Expected a JSON object of caller inputs.")
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_analyst_sentiment_changes(
                symbol, inputs=inputs, provider=provider, no_cache=no_cache
            )
        _emit(
            make_envelope(
                "analyst-sentiment",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("analyst-sentiment", exc)
    except (OSError, ValueError):
        _error_exit("analyst-sentiment", InvalidArgumentError("Cannot read analyst history JSON."))


@app.command("peer-read-through")
def peer_read_through(
    symbol: str = typer.Argument(..., help="Target ticker symbol"),
    peers: str | None = typer.Option(
        None, "--peers", help="Comma-separated peer tickers, e.g. AMD,AVGO"
    ),
    driver: str | None = typer.Option(
        None, "--driver", help="Driver name; definition and keywords go in --inputs"
    ),
    path: str | None = typer.Option(
        None,
        "--inputs",
        help="JSON object with driver (name, definition, keywords), peers, "
        "caller evidence rows, segment exposure mappings and transcripts. "
        "Use - for stdin.",
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """
    Peer read-through evidence: what reporting peers disclosed about
    one caller-defined product, demand or margin driver. Earnings
    actuals, latest 8-K guidance, filed segment results and operating
    metrics, caller transcripts and caller evidence rows are gathered
    per company with citations, ordered by release order, with
    segment-revenue exposure when a caller mapping matches. The
    comparison table groups only one metric, unit and definition;
    unlike definitions never merge. No read-through conclusion is
    computed: inference is left to the agent.

    EXAMPLES
      ofclient peer-read-through NVDA --peers AMD,AVGO --driver "AI accelerator demand"
      ofclient peer-read-through MSFT --inputs driver.json --fields release_order,comparison
    """
    from pathlib import Path

    try:
        inputs = None
        if path:
            raw = json.loads(
                sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
            )
            inputs = raw.get("data") if isinstance(raw, dict) and "data" in raw else raw
            if not isinstance(inputs, dict):
                raise InvalidArgumentError("Expected a JSON object of caller inputs.")
        peer_list = [p.strip() for p in peers.split(",") if p.strip()] if peers else None
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_peer_read_through(
                symbol, peer_list, driver=driver, inputs=inputs, no_cache=no_cache
            )
        _emit(
            make_envelope(
                "peer-read-through",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("peer-read-through", exc)
    except (OSError, ValueError):
        _error_exit(
            "peer-read-through", InvalidArgumentError("Cannot read peer read-through JSON.")
        )


@app.command("unit-economics")
def unit_economics(
    symbol: str = typer.Argument(..., help="Ticker symbol"),
    path: str | None = typer.Option(
        None,
        "--inputs",
        help="JSON object with cohorts, churn/retention, arpu, cac, "
        "customer counts, concentration, discount rate and sensitivity "
        "grids. Use - for stdin.",
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """
    Unit economics: CAC payback and lifetime-value sensitivities.
    Disclosed gross margin and sales-and-marketing spend come from
    the latest annual income statement, with filed retention/ARR
    evidence as displayed. Cohorts, churn, ARPU, CAC, customer
    counts and concentration are caller-supplied with source and
    definition preserved. Blended results are never labeled cohort,
    a truncated retention curve stays partial, and concentration is
    flagged without adjusting LTV.

    EXAMPLES
      ofclient unit-economics CRM
      ofclient unit-economics SNOW --inputs cohorts.json --fields blended,cohorts,sensitivity
    """
    from pathlib import Path

    try:
        inputs = None
        if path:
            raw = json.loads(
                sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
            )
            inputs = raw.get("data") if isinstance(raw, dict) and "data" in raw else raw
            if not isinstance(inputs, dict):
                raise InvalidArgumentError("Expected a JSON object of caller inputs.")
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_unit_economics(symbol, inputs=inputs, no_cache=no_cache)
        _emit(
            make_envelope(
                "unit-economics",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("unit-economics", exc)
    except (OSError, ValueError):
        _error_exit("unit-economics", InvalidArgumentError("Cannot read unit economics JSON."))


@app.command("proxy-governance")
def proxy_governance(
    symbol: str = typer.Argument(..., help="Ticker symbol"),
    path: str | None = typer.Option(
        None,
        "--inputs",
        help="JSON object with caller supplements (kind, label, value, "
        "source, definition). Use - for stdin.",
    ),
    accession: str | None = typer.Option(
        None, "--accession", help="Pin one DEF 14A accession instead of the latest."
    ),
    max_archives: int = typer.Option(
        8, "--max-archives", help="Most SEC archive files to read (0-50)."
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """
    Proxy governance from the latest DEF 14A on EDGAR.
    Leadership and CEO/Chair separation, named executives, director
    tenure and age, board independence in the proxy's own wording,
    pay-versus-performance, incentive mix, clawback and hedging
    policies, insider and 5% beneficial stakes, and related-party
    disclosures, cited by accession, filing date and span. Fields the
    proxy does not state verifiably stay null with a reason; caller
    supplements stay separate from filed evidence.

    EXAMPLES
      ofclient proxy-governance AAPL
      ofclient proxy-governance JPM --fields leadership,directors,board_independence
    """
    from pathlib import Path

    try:
        inputs = None
        if path:
            raw = json.loads(
                sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
            )
            inputs = raw.get("data") if isinstance(raw, dict) and "data" in raw else raw
            if not isinstance(inputs, dict):
                raise InvalidArgumentError("Expected a JSON object of caller inputs.")
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_proxy_governance(
                symbol,
                inputs=inputs,
                accession=accession,
                max_archives=max_archives,
                no_cache=no_cache,
            )
        _emit(
            make_envelope(
                "proxy-governance",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("proxy-governance", exc)
    except (OSError, ValueError):
        _error_exit("proxy-governance", InvalidArgumentError("Cannot read proxy governance JSON."))


@app.command("ownership-changes")
def ownership_changes(
    symbol: str | None = typer.Argument(
        None, help="Issuer ticker for the 13D/13G timeline (optional)"
    ),
    manager_cik: str | None = typer.Option(
        None, "--manager-cik", help="13F manager CIK, e.g. 1067983 (Berkshire Hathaway)."
    ),
    cusip: str | None = typer.Option(
        None,
        "--cusip",
        help="Issuer CUSIP: filter a manager portfolio, or sample 13F "
        "holders by bounded full-text search when no manager is given.",
    ),
    quarters: int = typer.Option(2, "--quarters", help="13F quarters to return (1-8)."),
    limit: int = typer.Option(50, "--limit", help="Positions/changes page size (1-200)."),
    offset: int = typer.Option(0, "--offset", help="Positions page offset."),
    max_filings: int = typer.Option(
        16, "--max-filings", help="Most 13F filings / sampled managers (1-50)."
    ),
    beneficial_limit: int = typer.Option(
        8, "--beneficial-limit", help="Most 13D/13G filings to parse (0-50)."
    ),
    max_archives: int = typer.Option(
        8, "--max-archives", help="Most SEC archive files to read (0-50)."
    ),
    path: str | None = typer.Option(
        None,
        "--inputs",
        help="JSON object with caller positions/beneficial rows. Use - for stdin.",
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """
    Ownership changes: 13F positions and 13D/13G timelines.
    With --manager-cik, the manager's latest 13F quarters are parsed
    from EDGAR (amendments resolved, holding dates distinct from
    filing dates, value unit/share type/put-call/discretion kept)
    with concentration and entry/exit/share changes. With a symbol,
    the issuer's bounded Schedule 13D/13G timeline is returned.
    With --cusip and no manager, a bounded full-text search samples
    13F holders; coverage discloses total hits and the sample.

    EXAMPLES
      ofclient ownership-changes --manager-cik 1067983
      ofclient ownership-changes AAPL --cusip 037833100 --fields quarters,coverage
    """
    from pathlib import Path

    try:
        inputs = None
        if path:
            raw = json.loads(
                sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
            )
            inputs = raw.get("data") if isinstance(raw, dict) and "data" in raw else raw
            if not isinstance(inputs, dict):
                raise InvalidArgumentError("Expected a JSON object of caller inputs.")
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_ownership_changes(
                symbol,
                manager_cik=manager_cik,
                cusip=cusip,
                quarters=quarters,
                limit=limit,
                offset=offset,
                max_filings=max_filings,
                beneficial_limit=beneficial_limit,
                max_archives=max_archives,
                inputs=inputs,
                no_cache=no_cache,
            )
        _emit(
            make_envelope(
                "ownership-changes",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("ownership-changes", exc)
    except (OSError, ValueError):
        _error_exit("ownership-changes", InvalidArgumentError("Cannot read ownership JSON."))


@app.command("short-positioning")
def short_positioning(
    symbol: str = typer.Argument(..., help="Ticker symbol, e.g. MSTR"),
    as_of: str | None = typer.Option(
        None,
        "--as-of",
        help="Only rows published on or before this ISO date (point-in-time).",
    ),
    limit: int = typer.Option(25, "--limit", help="Settlement dates to return (1-100)."),
    path: str | None = typer.Option(
        None,
        "--inputs",
        help="JSON object with caller rows/float_rows/borrow_fees. Use - for stdin.",
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """
    Short positioning: settlement-dated short-interest trend.
    Shares short, short % of float and days to cover per FINRA
    settlement date (Nasdaq table for Nasdaq-listed symbols, Yahoo
    current/prior snapshot otherwise, caller rows labeled), with
    changes, float basis, settlement-day close, publication date
    and availability lag. --as-of excludes unpublished rows.
    Borrow fees stay null pending a source.

    EXAMPLES
      ofclient short-positioning MSTR
      ofclient short-positioning GME --as-of 2026-12-20 --fields rows,coverage
    """
    from pathlib import Path

    try:
        inputs = None
        if path:
            raw = json.loads(
                sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
            )
            inputs = raw.get("data") if isinstance(raw, dict) and "data" in raw else raw
            if not isinstance(inputs, dict):
                raise InvalidArgumentError("Expected a JSON object of caller inputs.")
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_short_positioning(
                symbol, as_of=as_of, limit=limit, inputs=inputs, no_cache=no_cache
            )
        _emit(
            make_envelope(
                "short-positioning",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("short-positioning", exc)
    except (OSError, ValueError):
        _error_exit("short-positioning", InvalidArgumentError("Cannot read short JSON."))


@app.command("accounting-events")
def accounting_events(
    symbol: str = typer.Argument(..., help="Ticker symbol, e.g. SMCI"),
    since: str | None = typer.Option(None, "--since", help="Earliest filing date (ISO)."),
    until: str | None = typer.Option(None, "--until", help="Latest filing date (ISO)."),
    limit: int = typer.Option(50, "--limit", help="Events page size (1-200)."),
    offset: int = typer.Option(0, "--offset", help="Events page offset."),
    max_documents: int = typer.Option(
        12, "--max-documents", help="Most primary documents to parse (0-30)."
    ),
    max_archives: int = typer.Option(
        8, "--max-archives", help="Most SEC archive files to read (0-50)."
    ),
    path: str | None = typer.Option(
        None, "--inputs", help="JSON object with caller supplements. Use - for stdin."
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """
    Accounting and governance events: EDGAR evidence index.
    Auditor switches (8-K Item 4.01), nonreliance notices (4.02),
    management transitions (5.02), amendments (8-K/A, 10-K/A,
    10-Q/A, DEF 14A/A), material-weakness wording in 10-K/10-Q and
    related-party disclosure-state flips in 10-K/DEF 14A. Every
    event cites accession, item, filing vs event date and a
    verbatim excerpt span; conclusion stays null — evidence, not
    a verdict. Coverage states what was not parsed.

    EXAMPLES
      ofclient accounting-events SMCI --since 2024-01-01
      ofclient accounting-events AAPL --fields events,coverage
    """
    from pathlib import Path

    try:
        inputs = None
        if path:
            raw = json.loads(
                sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
            )
            inputs = raw.get("data") if isinstance(raw, dict) and "data" in raw else raw
            if not isinstance(inputs, dict):
                raise InvalidArgumentError("Expected a JSON object of caller inputs.")
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_accounting_events(
                symbol,
                since=since,
                until=until,
                limit=limit,
                offset=offset,
                max_documents=max_documents,
                max_archives=max_archives,
                inputs=inputs,
                no_cache=no_cache,
            )
        _emit(
            make_envelope(
                "accounting-events",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("accounting-events", exc)
    except (OSError, ValueError):
        _error_exit("accounting-events", InvalidArgumentError("Cannot read accounting JSON."))


@app.command("theme-exposure")
def theme_exposure(
    symbol: str = typer.Argument(..., help="Ticker symbol, e.g. NVDA"),
    form: str = typer.Option("10-K", "--form", help="Filing form: 10-K or 10-Q."),
    filings: int = typer.Option(1, "--filings", help="Most filings to parse (1-3)."),
    path: str | None = typer.Option(
        None,
        "--inputs",
        help="JSON object with themes, market_sizes and relationships. Use - for stdin.",
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """
    Market size and theme exposure: documented dollars vs mentions.
    Caller-sourced market size/growth (source, source date,
    definition, geography, unit preserved verbatim; conflicting
    sources disclosed side by side, never merged) linked to filed
    segment and geography revenue and customer concentration.
    Only documented dollars yield an exposure percent or an implied
    share of market, and the implied share requires year, geography,
    definition comparability and unit to align, else partial with
    reasons and no share. Text mentions carry excerpts with amount
    and exposure_pct null. Customers, suppliers and competitors are
    caller-supplied and checked for a filing mention, never inferred.

    EXAMPLES
      ofclient theme-exposure NVDA --inputs theme.json
      ofclient theme-exposure AAPL --fields themes,market_sizes,coverage
    """
    from pathlib import Path

    try:
        inputs = None
        if path:
            raw = json.loads(
                sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
            )
            inputs = raw.get("data") if isinstance(raw, dict) and "data" in raw else raw
            if not isinstance(inputs, dict):
                raise InvalidArgumentError("Expected a JSON object of caller inputs.")
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_theme_exposure(
                symbol, form=form, filings=filings, inputs=inputs, no_cache=no_cache
            )
        _emit(
            make_envelope(
                "theme-exposure",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("theme-exposure", exc)
    except (OSError, ValueError):
        _error_exit("theme-exposure", InvalidArgumentError("Cannot read theme JSON."))


@app.command("special-situations")
def special_situations(
    symbol: str = typer.Argument(..., help="Ticker symbol, e.g. MMM"),
    since: str | None = typer.Option(None, "--since", help="Earliest filing date (ISO)."),
    until: str | None = typer.Option(None, "--until", help="Latest filing date (ISO)."),
    as_of: str | None = typer.Option(
        None, "--as-of", help="Point-in-time: only events announced by this date (ISO)."
    ),
    limit: int = typer.Option(50, "--limit", help="Events page size (1-200)."),
    offset: int = typer.Option(0, "--offset", help="Events page offset."),
    max_documents: int = typer.Option(
        12, "--max-documents", help="Most primary documents to parse (0-30)."
    ),
    max_archives: int = typer.Option(
        8, "--max-archives", help="Most SEC archive files to read (0-50)."
    ),
    path: str | None = typer.Option(
        None, "--inputs", help="JSON object with caller events. Use - for stdin."
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """
    Special situations calendar: terms or labeled estimates.
    Spin-offs (10-12B/8-K distribution ratio, record, distribution
    and ex dates), lockup expiries (S-1/424B4 terms and shares
    locked; a derived expiry is a labeled estimate and percent of
    float stays null unless caller-stated), shareholder votes
    (DEF 14A meeting date and proposals), investor days and
    conferences, regulatory decisions (PDUFA target action dates)
    and restructurings (8-K Item 2.05 charges). Every date carries
    actual terms or an estimate_basis; caller events with a bare
    date are rejected and unknown dates stay null. announced_date
    stays separate from event_date; --as-of excludes events
    announced later. Separate from the 31-day watchlist catalyst
    calendar, with the same confirmation vocabulary.

    EXAMPLES
      ofclient special-situations MMM --since 2024-01-01
      ofclient special-situations AAPL --fields events,coverage
    """
    from pathlib import Path

    try:
        inputs = None
        if path:
            raw = json.loads(
                sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
            )
            inputs = raw.get("data") if isinstance(raw, dict) and "data" in raw else raw
            if not isinstance(inputs, dict):
                raise InvalidArgumentError("Expected a JSON object of caller inputs.")
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_special_situations(
                symbol,
                since=since,
                until=until,
                as_of=as_of,
                limit=limit,
                offset=offset,
                max_documents=max_documents,
                max_archives=max_archives,
                inputs=inputs,
                no_cache=no_cache,
            )
        _emit(
            make_envelope(
                "special-situations",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("special-situations", exc)
    except (OSError, ValueError):
        _error_exit(
            "special-situations", InvalidArgumentError("Cannot read special-situations JSON.")
        )


@app.command("credit-cost")
def credit_cost(
    symbol: str = typer.Argument(..., help="Ticker symbol, e.g. F"),
    as_of: str | None = typer.Option(
        None, "--as-of", help="Point-in-time date (ISO); later rows excluded."
    ),
    since: str | None = typer.Option(
        None,
        "--since",
        help="Earliest filing date searched for rating wording (ISO; default 5 years).",
    ),
    buckets: str | None = typer.Option(
        None,
        "--buckets",
        help="Comma list of ICE BofA buckets: AAA,AA,A,BBB,IG,BB,B,CCC,HY.",
    ),
    history_days: int = typer.Option(
        365, "--history-days", help="Index history window in days (30-3650)."
    ),
    max_documents: int = typer.Option(
        12, "--max-documents", help="Most filings to search for rating wording (0-30)."
    ),
    max_archives: int = typer.Option(
        8, "--max-archives", help="Most SEC archive files to read (0-50)."
    ),
    path: str | None = typer.Option(
        None,
        "--inputs",
        help="JSON object with caller ratings and bond_trades. Use - for stdin.",
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """
    Credit and debt cost: market borrowing cost vs accounting cost.
    Market cost is ICE BofA index OAS and effective yields from FRED
    (default buckets IG,HY,BBB,BB) with ICE attribution — index
    proxies, explicitly not issuer yields, so issuer_market_yield_pct
    stays null unless caller bond trades carry a yield. Caller trades
    keep trade date, maturity, coupon, price and yield; a spread is
    computed only against a same-tenor Treasury yield, with tenor and
    date gaps disclosed, and a caller-stated spread stays separate.
    Accounting cost is interest expense over average filed debt per
    annual period with its debt basis stated — a book cost, never a
    substitute for market cost. Ratings keep agency, scale and
    outlook exactly as worded in bounded EDGAR documents; caller
    ratings are preserved separately and agencies never merge.

    EXAMPLES
      ofclient credit-cost F
      ofclient credit-cost AAPL --buckets AAA,IG --fields market_cost,accounting_cost
      ofclient credit-cost T --inputs credit.json
    """
    from pathlib import Path

    try:
        inputs = None
        if path:
            raw = json.loads(
                sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
            )
            inputs = raw.get("data") if isinstance(raw, dict) and "data" in raw else raw
            if not isinstance(inputs, dict):
                raise InvalidArgumentError("Expected a JSON object of caller inputs.")
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_credit_debt_cost(
                symbol,
                as_of=as_of,
                since=since,
                buckets=buckets,
                history_days=history_days,
                max_documents=max_documents,
                max_archives=max_archives,
                inputs=inputs,
                no_cache=no_cache,
            )
        _emit(
            make_envelope(
                "credit-cost",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("credit-cost", exc)
    except (OSError, ValueError):
        _error_exit("credit-cost", InvalidArgumentError("Cannot read credit-cost JSON."))


@app.command("deal-events")
def deal_events(
    symbol: str = typer.Argument(..., help="Ticker symbol, e.g. COF"),
    since: str | None = typer.Option(None, "--since", help="Earliest filing date (ISO)."),
    until: str | None = typer.Option(None, "--until", help="Latest filing date (ISO)."),
    as_of: str | None = typer.Option(
        None, "--as-of", help="Point-in-time: only filings by this date (ISO)."
    ),
    limit: int = typer.Option(100, "--limit", help="Timeline page size (1-500)."),
    offset: int = typer.Option(0, "--offset", help="Timeline page offset."),
    max_documents: int = typer.Option(16, "--max-documents", help="Most filings to parse (0-40)."),
    max_archives: int = typer.Option(
        8, "--max-archives", help="Most SEC archive files to read (0-50)."
    ),
    path: str | None = typer.Option(
        None, "--inputs", help="JSON object with caller supplements. Use - for stdin."
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """
    Public deal events: announcement to close as a cited timeline.
    Announcement (8-K Item 1.01), closing (2.01), termination (1.02),
    amendments, DEFM14A merger proxies, SC TO tender offers and 425
    communications are grouped by counterparty. Buyer/target roles,
    consideration structure (cash per share, exchange ratio, mix,
    collar as disclosed), conditions (regulatory, shareholder,
    financing) and termination fee/outside date come only from the
    filing text, each step cited by accession and excerpt;
    unextracted fields are null with missing_reasons. Total deal
    value is never computed from per-share terms — an aggregate
    appears only when the filing states one. Status follows the
    latest decisive filing; silence never reads as a closing.

    EXAMPLES
      ofclient deal-events COF --since 2024-01-01
      ofclient deal-events CVX --since 2023-01-01 --fields deals,coverage
    """
    from pathlib import Path

    try:
        inputs = None
        if path:
            raw = json.loads(
                sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
            )
            inputs = raw.get("data") if isinstance(raw, dict) and "data" in raw else raw
            if not isinstance(inputs, dict):
                raise InvalidArgumentError("Expected a JSON object of caller inputs.")
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_public_deal_events(
                symbol,
                since=since,
                until=until,
                as_of=as_of,
                limit=limit,
                offset=offset,
                max_documents=max_documents,
                max_archives=max_archives,
                inputs=inputs,
                no_cache=no_cache,
            )
        _emit(
            make_envelope(
                "deal-events",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("deal-events", exc)
    except (OSError, ValueError):
        _error_exit("deal-events", InvalidArgumentError("Cannot read deal-events JSON."))


@app.command("precedent-transactions")
def precedent_transactions(
    path: str | None = typer.Option(
        None, "--inputs", help="JSON object with deals and selection. Use - for stdin."
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """
    Precedent transactions: deal EV, premium and LTM multiples.
    --inputs carries deals (target/buyer, announcement date, status,
    cash per share / exchange ratio / stated offer price, stated
    aggregate equity value or shares basis, assumed net debt, caller
    LTM metrics; delisted targets by target_cik) plus selection
    criteria. Each deal joins an unaffected price (close N sessions
    before announcement, announcement session excluded), premium vs
    unaffected and vs a close-weighted VWAP proxy, and point-in-time
    LTM revenue/EBITDA/EPS filed before announcement. Equity value
    and EV keep component basis/source/date and are null when a
    component is missing, never estimated. Private targets list
    missing_private_terms. Summary median/quartiles cover complete
    rows only with n disclosed; sampling_bias warns on partial
    sets, survivorship and closed-vs-announced mix.

    EXAMPLES
      ofclient precedent-transactions --inputs deals.json
      ofclient precedent-transactions --inputs deals.json --fields deals,summary
    """
    from pathlib import Path

    try:
        inputs = None
        if path:
            raw = json.loads(
                sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
            )
            inputs = raw.get("data") if isinstance(raw, dict) and "data" in raw else raw
            if not isinstance(inputs, dict):
                raise InvalidArgumentError("Expected a JSON object of caller inputs.")
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_precedent_transactions(inputs, no_cache=no_cache)
        _emit(
            make_envelope(
                "precedent-transactions",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("precedent-transactions", exc)
    except (OSError, ValueError):
        _error_exit(
            "precedent-transactions",
            InvalidArgumentError("Cannot read precedent-transactions JSON."),
        )


@app.command("buyer-candidates")
def buyer_candidates(
    symbol: str = typer.Argument(..., help="Target ticker symbol, e.g. ACI"),
    path: str | None = typer.Option(
        None,
        "--inputs",
        help="JSON object with candidates, deal size and weights. Use - for stdin.",
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """
    Buyer candidates: disclosed peers and adjacent companies, ranked.
    --inputs declares candidates (disclosed_peer from a filing peer
    group or comps set, adjacent, caller; optional segment-overlap
    evidence and caller-verified prior acquisitions), a deal-size
    assumption, component weights and max leverage. Provider peers
    join when served. Each candidate is scored separately on sector
    fit (sector/industry taxonomy), balance-sheet capacity (cash
    plus leverage headroom at max_leverage x EBITDA vs deal size)
    and verified prior acquisitions (caller records plus cited
    deal filings). Missing components are null, never zero — no
    record found is unverified, not none. Composite renormalises
    weights over present components with completeness, reasons and
    missing factors per candidate. Never concludes a candidate
    should or will acquire the target.

    EXAMPLES
      ofclient buyer-candidates ACI --inputs buyers.json
      ofclient buyer-candidates ACI --inputs buyers.json --fields candidates,coverage
    """
    from pathlib import Path

    try:
        inputs = None
        if path:
            raw = json.loads(
                sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
            )
            inputs = raw.get("data") if isinstance(raw, dict) and "data" in raw else raw
            if not isinstance(inputs, dict):
                raise InvalidArgumentError("Expected a JSON object of caller inputs.")
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_buyer_candidates(symbol, inputs=inputs, no_cache=no_cache)
        _emit(
            make_envelope(
                "buyer-candidates",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("buyer-candidates", exc)
    except (OSError, ValueError):
        _error_exit(
            "buyer-candidates",
            InvalidArgumentError("Cannot read buyer-candidates JSON."),
        )


@app.command("merger-analysis")
def merger_analysis(
    buyer_symbol: str = typer.Argument(..., help="Buyer ticker symbol, e.g. COF"),
    target_symbol: str = typer.Argument(..., help="Target ticker symbol, e.g. DFS"),
    path: str | None = typer.Option(
        None,
        "--inputs",
        help="JSON object with premium/offer, mix, tax and synergies. Use - for stdin.",
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """
    Merger analysis: period alignment, sources & uses, accretion.
    Buyer/target earnings align on a stated basis (LTM filed by
    default, annual, or caller NTM/overrides in --inputs); fiscal
    period ends over 45 days apart mark the result partial.
    --inputs sets premium or offer price, cash/stock/debt mix
    (fractions summing to 1), debt rate, fees, refinanced/assumed
    debt, tax rate, synergies with phase-in and amortisation.
    Returns balanced sources & uses, pro forma EPS
    accretion/dilution vs buyer standalone, break-even run-rate
    synergies, and premium x synergy / mix sensitivities.
    Missing inputs stay null; assumptions stated; set
    illustrative=true when terms are not agreed. No deal
    recommendation.

    EXAMPLES
      ofclient merger-analysis COF DFS --inputs deal.json
      ofclient merger-analysis COF DFS --inputs deal.json --fields pro_forma,sources_uses
    """
    from pathlib import Path

    try:
        inputs = None
        if path:
            raw = json.loads(
                sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
            )
            inputs = raw.get("data") if isinstance(raw, dict) and "data" in raw else raw
            if not isinstance(inputs, dict):
                raise InvalidArgumentError("Expected a JSON object of caller inputs.")
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_merger_analysis(
                buyer_symbol, target_symbol, inputs=inputs, no_cache=no_cache
            )
        _emit(
            make_envelope(
                "merger-analysis",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("merger-analysis", exc)
    except (OSError, ValueError):
        _error_exit(
            "merger-analysis",
            InvalidArgumentError("Cannot read merger-analysis JSON."),
        )


@app.command("lbo-scenarios")
def lbo_scenarios(
    symbol: str | None = typer.Argument(
        None, help="Optional ticker supplying LTM EBITDA, e.g. ACI"
    ),
    path: str | None = typer.Option(
        None,
        "--inputs",
        help="JSON object with entry, tranches, sweep and exit. Use - for stdin.",
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """
    Leveraged buyout scenarios: tranches, sweeps, exit returns.
    --inputs sets entry EV (or entry multiple x EBITDA), debt
    tranches (amount or leverage x EBITDA, cash rate, PIK,
    mandatory amortisation, maturity), cash-flow assumptions
    (EBITDA growth, revenue/margin/capex/WC/tax build, or caller
    levered FCF), cash sweep, fees, rollover/management equity
    and exit year/multiple. Optional SYMBOL supplies LTM EBITDA.
    Returns sources & uses, a year-by-year debt schedule with
    interest coverage, DSCR and leverage, exit equity waterfall,
    sponsor IRR/MOIC, entry x exit and growth x exit
    sensitivities, and reconciliation. Negative cash or an
    unpayable maturity is infeasible/partial, never floored.
    Assumptions stated; illustrative=true labels non-actual
    terms. No investment conclusion.

    EXAMPLES
      ofclient lbo-scenarios --inputs lbo.json
      ofclient lbo-scenarios ACI --inputs lbo.json --fields schedule,exit
    """
    from pathlib import Path

    try:
        inputs = None
        if path:
            raw = json.loads(
                sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
            )
            inputs = raw.get("data") if isinstance(raw, dict) and "data" in raw else raw
            if not isinstance(inputs, dict):
                raise InvalidArgumentError("Expected a JSON object of caller inputs.")
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_lbo_scenarios(symbol, inputs=inputs, no_cache=no_cache)
        _emit(
            make_envelope(
                "lbo-scenarios",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("lbo-scenarios", exc)
    except (OSError, ValueError):
        _error_exit(
            "lbo-scenarios",
            InvalidArgumentError("Cannot read lbo-scenarios JSON."),
        )


@app.command("private-benchmark")
def private_benchmark(
    peers: str | None = typer.Option(
        None, "--peers", help="Comma-separated public peer tickers, e.g. MSFT,GOOGL,CRM"
    ),
    path: str | None = typer.Option(
        None,
        "--inputs",
        help="JSON object with private statements/KPIs/budget/covenants. Use - for stdin.",
    ),
    benchmark: str = typer.Option("SPY", "--benchmark", help="Benchmark for peer returns."),
    max_workers: int = typer.Option(4, "--max-workers", help="Parallel peer fetches."),
    request_budget: int = typer.Option(64, "--request-budget", help="Provider request budget."),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """
    Private-company benchmarking against public peers.
    --inputs supplies private statements (period, unit, currency,
    accounting basis, source preserved), operating KPIs, budget,
    covenant terms, declared accounting differences and an
    optional valuation; --peers or inputs.peers lists public
    tickers. Same-basis growth, margins, cash conversion,
    leverage and coverage map to peer median/quartiles with n;
    EV multiples need a caller valuation with an as-of date, and
    implied EV at peer medians is a labelled reference.
    Accounting differences are flagged (SBC, capitalized costs,
    non-recurring, related-party, fiscal misalignment), budget
    variance needs an exactly matched period, covenant headroom
    excludes waived/unverified step-up tests, and missing inputs
    are listed, never zero-filled. Private data is not sent to
    providers or cached in the shared layer; illustrative=true
    labels non-actual figures. No investment conclusion.

    EXAMPLES
      ofclient private-benchmark --inputs private.json
      ofclient private-benchmark --peers MSFT,GOOGL,CRM --inputs private.json
    """
    from pathlib import Path

    try:
        inputs = None
        if path:
            raw = json.loads(
                sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
            )
            inputs = raw.get("data") if isinstance(raw, dict) and "data" in raw else raw
            if not isinstance(inputs, dict):
                raise InvalidArgumentError("Expected a JSON object of caller inputs.")
        peer_list = (
            [p.strip() for p in peers.split(",") if p.strip()] if peers is not None else None
        )
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_private_benchmark(
                peer_list,
                inputs=inputs,
                benchmark=benchmark,
                max_workers=max_workers,
                request_budget=request_budget,
                no_cache=no_cache,
            )
        _emit(
            make_envelope(
                "private-benchmark",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("private-benchmark", exc)
    except (OSError, ValueError):
        _error_exit(
            "private-benchmark",
            InvalidArgumentError("Cannot read private-benchmark JSON."),
        )


@app.command("article-detail")
def article_detail(
    feed: str = typer.Argument(
        ..., help="Feed that issued the ID (provider name or caller feed_id)"
    ),
    article_id: str = typer.Argument(..., help="Feed-native provider article ID"),
    symbol: str | None = typer.Option(
        None, "--symbol", help="Ticker whose provider feed to search, e.g. AAPL"
    ),
    path: str | None = typer.Option(
        None,
        "--inputs",
        help="Caller-authorized licensed feed JSON. Use - for stdin.",
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """
    Provider article detail evidence for a feed-native ID.
    IDs resolve only within the feed that issued them; cross-feed
    IDs and R123 news article IDs are rejected, and R123 caller
    extracts (news --article-id --evidence-file) stay separate.
    No current provider offers a licensed detail endpoint
    (Massive/Finnhub/Alpha Vantage/FMP/Nasdaq/Yahoo news are
    list/summary feeds), so a provider FEED returns metadata only,
    flagged revisions_unavailable_from_publisher with license
    terms unavailable. --inputs instead supplies an authorized
    licensed feed (source and license required) whose rows carry
    revision/version, published/updated timestamps, publisher and
    body as versioned evidence.

    EXAMPLES
      ofclient article-detail nasdaq "$PROVIDER_ID" --symbol AAPL
      ofclient article-detail licensed-wire wire-1 --inputs feed.json
    """
    from pathlib import Path

    try:
        inputs = None
        if path:
            raw = json.loads(
                sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
            )
            inputs = raw.get("data") if isinstance(raw, dict) and "data" in raw else raw
            if not isinstance(inputs, dict):
                raise InvalidArgumentError("Expected a JSON object of caller inputs.")
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_article_detail(
                feed, article_id, symbol=symbol, inputs=inputs, no_cache=no_cache
            )
        _emit(
            make_envelope(
                "article-detail",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("article-detail", exc)
    except (OSError, ValueError):
        _error_exit(
            "article-detail",
            InvalidArgumentError("Cannot read article-detail JSON."),
        )


@app.command()
def snapshot(
    symbol: str = typer.Argument(..., help="Ticker symbol, e.g. AAPL"),
    options: bool = typer.Option(
        True, "--options/--no-options", help="Include the GEX / max-pain summary."
    ),
    as_of: str | None = typer.Option(
        None, "--as-of", help="Dated evidence only, through this US session (YYYY-MM-DD)."
    ),
    prospectus: bool = typer.Option(
        False,
        "--prospectus",
        help="Include IPO statement cells and distinct YTD flows with --as-of.",
    ),
    thesis_file: str | None = typer.Option(
        None,
        "--thesis",
        help="JSON plan or saved snapshot for dated threshold checks with --as-of.",
    ),
    claims_file: str | None = typer.Option(
        None, "--claims", help="JSON array of claims to check against --as-of evidence."
    ),
    sections: str | None = typer.Option(
        None,
        "--sections",
        help="Live sections. financials,valuation,consensus,ownership,earnings,catalysts or all.",
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = typer.Option("json", "--format", help="Output format (json only)."),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """
    One-call overview: quote, company, indicators, ratios, analyst consensus,
    short interest, next earnings, and an options summary (GEX, gamma flip,
    max pain). JSON only. A failed part is null and listed in data.errors.
    Live indicator levels and GEX share the overview price, even with --no-cache.
    With --as-of, return only the reference close, issuer check, EDGAR flows
    and optional claim checks. Inspect data.evidence.issues for gaps.

    EXAMPLES
      ofclient snapshot AAPL
      ofclient snapshot MSFT --no-options
      ofclient snapshot AAPL --sections valuation,consensus
      ofclient snapshot AAPL --as-of 2026-12-30
      ofclient snapshot AAPL --as-of 2026-12-30 --thesis plan.json
      ofclient snapshot ANT --as-of 2026-12-30 --prospectus
    """
    try:
        from pathlib import Path

        if fmt != "json":
            raise InvalidArgumentError("Snapshot supports JSON only.")
        claims = None
        if claims_file is not None:
            try:
                claims = json.loads(Path(claims_file).read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise InvalidArgumentError("Cannot read claims JSON.") from exc
            if not isinstance(claims, list):
                raise InvalidArgumentError("Supply an array of claims.")
        thesis = None
        if thesis_file is not None:
            try:
                thesis = json.loads(Path(thesis_file).read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise InvalidArgumentError("Cannot read thesis JSON.") from exc
            if not isinstance(thesis, dict):
                raise InvalidArgumentError("Supply a thesis object.")
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_snapshot(
                symbol,
                include_options=options,
                as_of=as_of,
                prospectus=prospectus,
                sections=sections,
                claims=claims,
                thesis=thesis,
                no_cache=no_cache,
            )
        meta = {**activity.metadata, **result.metadata(), "failed_parts": sorted(result.errors)}
        print_json(make_envelope("snapshot", result.wire(), meta))
    except FinanceError as exc:
        _error_exit("snapshot", exc)


@app.command()
def gex(
    symbol: str = typer.Argument(..., help="Ticker symbol, e.g. AAPL"),
    max_expirations: int = typer.Option(
        6, "--max-expirations", "-n", help="Max expiration dates to aggregate."
    ),
    no_bs_gamma: bool = typer.Option(
        False,
        "--no-bs-gamma",
        help="Require real provider greeks; do not backfill missing gamma from IV.",
    ),
    risk_free_rate: float | None = typer.Option(
        None,
        "--risk-free-rate",
        help="Override the risk-free rate (decimal, e.g. 0.045) used for the Black-Scholes "
        "gamma fallback. Defaults to a fixed ~4% proxy.",
    ),
    no_cache: bool = no_cache_option(),
    provider: str | None = typer.Option(None, "--provider", help=_HELP_PROVIDER),
    fmt: str = output_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """Compute dealer gamma-exposure (GEX) profile for SYMBOL.

    Works with providers that supply real greeks (Massive) and with
    yfinance's IV-only chains: missing gamma is backfilled per-contract via
    Black-Scholes from implied volatility unless --no-bs-gamma is set.
    ``gamma_source`` in the result reports "provider", "black_scholes", or
    "mixed".
    """
    try:
        client = _make_client(config)
        result = client.get_gex(
            symbol,
            max_expirations=max_expirations,
            no_cache=no_cache,
            provider=provider,
            allow_black_scholes_gamma=not no_bs_gamma,
            risk_free_rate=risk_free_rate,
        )
        data = result.model_dump(mode="json")
        _emit(
            make_envelope(
                "gex",
                data,
                {
                    "symbol": symbol.upper(),
                    "expirations_used": result.expirations_used,
                    "gamma_source": result.gamma_source,
                    "source": result.source,
                },
            ),
            fmt,
        )
    except FinanceError as exc:
        _error_exit("gex", exc)
    except ValueError as exc:
        _error_exit("gex", InvalidArgumentError(str(exc)))


@app.command()
def performance(
    symbols: list[str] | None = typer.Argument(None, help="Up to 25 US tickers."),
    watchlist: str | None = typer.Option(None, help="Include a local ticker group."),
    benchmark: str = typer.Option("SPY", help="US listing for return comparisons."),
    sessions: int = typer.Option(252, help="Number of daily returns (20–1260)."),
    beta_window: int | None = typer.Option(
        None, help="Rolling sessions (3 to sample size). Defaults to min(60, sessions)."
    ),
    risk_free_rate: float = typer.Option(0.0, help="Effective annual fraction, e.g. 0.04."),
    confidence: float = typer.Option(
        0.95, help="One-day historical loss confidence, fraction between 0.5 and 1."
    ),
    as_of: str | None = typer.Option(None, help="Last completed session on or before YYYY-MM-DD."),
    rolling: bool = typer.Option(False, "--rolling", help="Include every rolling regression."),
    no_cache: bool = no_cache_option(),
    fields: str | None = fields_option(),
    fmt: str = output_option(),
    config: str | None = typer.Option(None, envvar="OFCLIENT_CONFIG", help=_HELP_CONFIG),
) -> None:
    """Compare total returns and risk on shared adjusted USD histories.

    Inspect excluded for missing or incomparable securities. By default each
    row contains the full regression and the latest rolling window.

    EXAMPLES
      ofclient performance AAPL MSFT --benchmark SPY --risk-free-rate 0.04
      ofclient performance QQQ --sessions 90 --rolling --fields rows.QQQ.rolling
    """
    result = _make_client(config).get_performance(
        members(symbols, watchlist),
        benchmark=benchmark,
        sessions=sessions,
        beta_window=beta_window,
        risk_free_rate=risk_free_rate,
        confidence=confidence,
        as_of=as_of,
        rolling=rolling,
        no_cache=no_cache,
    )
    _emit(
        make_envelope("performance", result.model_dump(mode="json"), result.metadata()),
        fmt,
        fields=fields,
    )


@app.command()
def volatility(
    symbol: str = typer.Argument(..., help="US ticker."),
    as_of: str | None = typer.Option(None, help="Last US session on or before YYYY-MM-DD."),
    adjusted: bool = typer.Option(False, "--adjusted", help="Include dividend adjustments."),
    implied: bool = typer.Option(
        False, "--implied", help="Match live ATM IV to each realized window. Excludes --as-of."
    ),
    no_cache: bool = no_cache_option(),
    fields: str | None = fields_option(),
    fmt: str = output_option(),
    config: str | None = typer.Option(None, envvar="OFCLIENT_CONFIG", help=_HELP_CONFIG),
) -> None:
    """Annualized realized volatility over 20, 60 and 90 sessions.

    Uses settled Yahoo closes, sample log-return deviation and 252 sessions.
    Inspect each window's missing sessions and issues.

    EXAMPLES
      ofclient volatility AAPL
      ofclient volatility SPY --implied --fields implied.windows
      ofclient volatility SPY --adjusted --as-of 2026-12-30
    """
    result = _make_client(config).get_volatility(
        symbol, as_of=as_of, adjusted=adjusted, implied=implied, no_cache=no_cache
    )
    _emit(
        make_envelope("volatility", result.model_dump(mode="json"), result.metadata()),
        fmt,
        fields=fields,
    )


@app.command()
def ivrank(
    symbol: str = typer.Argument(..., help="Ticker symbol, e.g. AAPL"),
    expiration: str | None = typer.Option(
        None, "--expiration", "-e", help="YYYY-MM-DD. Defaults to the nearest expiration."
    ),
    lookback_days: int = typer.Option(
        252, "--lookback-days", help="Trailing window (calendar days) to rank IV against."
    ),
    no_cache: bool = no_cache_option(),
    provider: str | None = typer.Option(None, "--provider", help=_HELP_PROVIDER),
    fmt: str = output_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """Compute IV rank for SYMBOL's at-the-money implied volatility.

    Each call also records today's ATM IV into a persistent per-symbol
    history, so rank/percentile improve in fidelity with daily use and stay
    ``null`` until at least 5 distinct days have been observed.
    """
    exp_d: date | None = None
    if expiration is not None:
        try:
            exp_d = date.fromisoformat(expiration)
        except ValueError:
            _error_exit(
                "ivrank",
                InvalidArgumentError(f"Invalid expiration date: {expiration}. Use YYYY-MM-DD."),
            )
            return

    try:
        client = _make_client(config)
        result = client.get_iv_rank(
            symbol,
            expiration=exp_d,
            lookback_days=lookback_days,
            no_cache=no_cache,
            provider=provider,
        )
        data = result.model_dump(mode="json")
        _emit(
            make_envelope(
                "ivrank",
                data,
                {
                    "symbol": symbol.upper(),
                    "iv_rank": result.iv_rank,
                    "history_points": result.history_points,
                    "source": result.source,
                },
            ),
            fmt,
        )
    except FinanceError as exc:
        _error_exit("ivrank", exc)
    except ValueError as exc:
        _error_exit("ivrank", InvalidArgumentError(str(exc)))


@app.command()
def maxpain(
    symbol: str = typer.Argument(..., help="Ticker symbol, e.g. AAPL"),
    expiration: str = typer.Option(..., "--expiration", "-e", help="YYYY-MM-DD."),
    no_cache: bool = no_cache_option(),
    provider: str | None = typer.Option(None, "--provider", help=_HELP_PROVIDER),
    fmt: str = output_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """Compute the max-pain strike for SYMBOL at EXPIRATION."""
    try:
        exp_d = date.fromisoformat(expiration)
    except ValueError:
        _error_exit(
            "maxpain",
            InvalidArgumentError(f"Invalid expiration date: {expiration}. Use YYYY-MM-DD."),
        )
        return

    try:
        client = _make_client(config)
        result = client.get_max_pain(symbol, exp_d, no_cache=no_cache, provider=provider)
        data = result.model_dump(mode="json")
        _emit(
            make_envelope(
                "maxpain",
                data,
                {
                    "symbol": symbol.upper(),
                    "max_pain_strike": result.max_pain_strike,
                    "source": result.source,
                },
            ),
            fmt,
        )
    except FinanceError as exc:
        _error_exit("maxpain", exc)
    except ValueError as exc:
        _error_exit("maxpain", InvalidArgumentError(str(exc)))


@app.command()
def short_interest(
    symbol: str = typer.Argument(..., help="Ticker symbol, e.g. AAPL"),
    no_cache: bool = no_cache_option(),
    provider: str | None = typer.Option(None, "--provider", help=_HELP_PROVIDER),
    fmt: str = output_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """Fetch short interest and days-to-cover for SYMBOL."""
    try:
        client = _make_client(config)
        result = client.get_short_interest(symbol, no_cache=no_cache, provider=provider)
        data = result.model_dump(mode="json")
        _emit(
            make_envelope(
                "short_interest",
                data,
                {"symbol": symbol.upper(), "source": result.source},
            ),
            fmt,
        )
    except FinanceError as exc:
        _error_exit("short-interest", exc)


@app.command()
def social(
    symbol: str = typer.Argument(..., help="Ticker tagged on the supplied posts."),
    path: str = typer.Option(
        ..., "--input", help="JSON file with since, until and posts. Use - for stdin."
    ),
    fields: str | None = fields_option(),
    fmt: str = output_option(),
) -> None:
    """Summarize caller-supplied social posts by UTC day, source and scoring method.

    Each post requires source, post_id, symbol and published_at with offset.
    Missing dates are unobserved. Group labels require a supporting URL.

    EXAMPLES
      ofclient social ABC --input posts.json
      ofclient social ABC --input posts.json --fields summary,unobserved_dates
    """
    from pathlib import Path

    from onefinance.core.social import build_social

    try:
        inputs = json.loads(
            sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
        )
    except (OSError, ValueError) as exc:
        raise InvalidArgumentError("Cannot read social discussion JSON.") from exc
    report = build_social(symbol, inputs)
    _emit(
        make_envelope("social", report.model_dump(mode="json"), report.metadata()),
        fmt,
        fields=fields,
    )


@app.command("consensus-sources")
def consensus_sources(
    symbol: str = typer.Argument(..., help="Ticker symbol."),
    path: str | None = typer.Option(
        None,
        "--inputs",
        help="JSON array of caller dated estimate rows (DPS, margin, segment, "
        "contributor-level). Use - for stdin.",
    ),
    provider: str | None = typer.Option(None, "--provider", help=_HELP_PROVIDER),
    no_cache: bool = no_cache_option(),
    fields: str | None = fields_option(),
    fmt: str = output_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """Dated consensus per source and definition, with coverage disclosure.

    Provider rows merge with caller rows for metrics no provider reports.
    Caller rows require fiscal_date, frequency, metric, as_of with offset,
    source, definition and unit; contributor rows carry contributor and
    value. reported_stddev, computed_stddev and range_width are separate
    and never derived from each other. Absent categories say so.

    EXAMPLES
      ofclient consensus-sources MSFT --provider fmp
      ofclient consensus-sources MSFT --inputs estimates.json --fields coverage
    """
    from pathlib import Path

    try:
        inputs = None
        if path:
            raw = json.loads(
                sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
            )
            inputs = raw.get("data") if isinstance(raw, dict) else raw
            if not isinstance(inputs, list):
                raise InvalidArgumentError("Expected an array of caller estimate rows.")
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_consensus_sources(
                symbol, inputs=inputs, provider=provider, no_cache=no_cache
            )
        _emit(
            make_envelope(
                "consensus-sources",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("consensus-sources", exc)


@app.command()
def sentiment(
    no_cache: bool = no_cache_option(),
    provider: str | None = typer.Option(None, "--provider", help=_HELP_PROVIDER),
    fmt: str = output_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """Fetch market-wide put/call ratio data."""
    try:
        client = _make_client(config)
        result = client.get_market_sentiment(no_cache=no_cache, provider=provider)
        data = result.model_dump(mode="json")
        _emit(
            make_envelope(
                "market_sentiment",
                data,
                {"source": result.source},
            ),
            fmt,
        )
    except FinanceError as exc:
        _error_exit("sentiment", exc)


@app.command()
def screen(
    query: str = typer.Argument(
        ..., help="Query string for screener (e.g. 'marketCapMoreThan=1000000000')"
    ),
    no_cache: bool = no_cache_option(),
    provider: str | None = typer.Option(None, "--provider", help=_HELP_PROVIDER),
    fmt: str = output_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help=_HELP_DRY_RUN),
) -> None:
    """
    Screen individual stocks with an FMP-style query string
    (marketCapMoreThan, sector, industry, etc. as URL-encoded params).

    WHEN NOT TO USE
      To filter a known list of tickers, use ofclient scan AAPL MSFT --stage 2.
      For a sector-level overview (aggregate stats for a whole sector),
      use `ofclient sector <name>` instead — this command returns a list
      of matching tickers, not a sector summary, and a sector-only query
      string here will typically 404 against the underlying screener API.

    EXAMPLES
      ofclient screen "marketCapMoreThan=1000000000&sector=Technology"
      ofclient sector technology   # sector-level overview, not this command
    """
    if dry_run or _env_bool("OFCLIENT_DRY_RUN"):
        from onefinance.cache.keys import make_key

        client = _make_client(config)
        key = make_key("screen_stocks", query=query)
        _dry_run_response("screen", key, client, no_cache=no_cache)
        return

    try:
        client = _make_client(config)
        results = client.screen_stocks(query, no_cache=no_cache, provider=provider)
        data = [r.model_dump(mode="json") for r in results]
        source = results[0].source if results else "none"
        _emit(make_envelope("screen_stocks", data, {"source": source, "rows": len(data)}), fmt)
    except FinanceError as exc:
        _error_exit("screen", exc)


@app.command()
def sector(
    name: str = typer.Argument(..., help="Sector name (e.g. 'technology')"),
    membership: str | None = typer.Option(
        None, help="Dated sector membership JSON, with optional FX and listing conversions."
    ),
    years: str | None = typer.Option(
        None, help="Comma-separated fiscal-end calendar years (1–10)."
    ),
    known_at: str | None = typer.Option(
        None, help="Fixed information cutoff YYYY-MM-DD for all pages."
    ),
    industry: str | None = typer.Option(None, help="Optional industry within the sector."),
    metric: str | None = typer.Option(None, help="EDGAR statement line, default revenue."),
    offset: int | None = typer.Option(None, help="Ranked rows to skip per year."),
    limit: int | None = typer.Option(None, help="Rows per year (1–100, default 25)."),
    no_cache: bool = no_cache_option(),
    provider: str | None = typer.Option(None, "--provider", help=_HELP_PROVIDER),
    fmt: str = output_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help=_HELP_DRY_RUN),
) -> None:
    """Fetch sector overview or compare annual EDGAR lines with --membership."""
    if any(x is not None for x in (membership, years, known_at, industry, metric, offset, limit)):
        if not membership or not years or not known_at:
            raise InvalidArgumentError("Use --membership, --years and --known-at together.")
        if provider not in (None, "edgar") or dry_run or _env_bool("OFCLIENT_DRY_RUN"):
            raise InvalidArgumentError(
                "Sector comparisons require EDGAR and do not support dry runs."
            )
        try:
            requested = [int(y) for y in years.split(",")]
        except ValueError as exc:
            raise InvalidArgumentError("Use comma-separated calendar years.") from exc
        report = _make_client(config).get_sector_comparison(
            name,
            _read_membership(membership),
            requested,
            known_at,
            industry=industry,
            metric=metric if metric is not None else "revenue",
            offset=offset if offset is not None else 0,
            limit=limit if limit is not None else 25,
            no_cache=no_cache,
        )
        _emit(make_envelope("sector", report["data"], report["metadata"]), fmt)
        return
    if dry_run or _env_bool("OFCLIENT_DRY_RUN"):
        from onefinance.cache.keys import make_key

        client = _make_client(config)
        key = make_key("sector_overview", sector=name.lower())
        _dry_run_response("sector", key, client, no_cache=no_cache)
        return

    try:
        client = _make_client(config)
        result = client.get_sector_overview(name, no_cache=no_cache, provider=provider)
        data = result.model_dump(mode="json")
        _emit(
            make_envelope(
                "sector_overview",
                data,
                {"source": result.source, "companies": len(result.top_companies or [])},
            ),
            fmt,
        )
    except FinanceError as exc:
        _error_exit("sector", exc)


@app.command()
def analyst(
    symbol: str = typer.Argument(..., help="Ticker symbol, e.g. AAPL"),
    no_cache: bool = no_cache_option(),
    provider: str | None = typer.Option(None, "--provider", help=_HELP_PROVIDER),
    fmt: str = output_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help=_HELP_DRY_RUN),
) -> None:
    """Fetch analyst price targets and ratings."""
    if dry_run or _env_bool("OFCLIENT_DRY_RUN"):
        from onefinance.cache.keys import make_key

        client = _make_client(config)
        key = make_key("analyst_data", symbol=normalize_symbol(symbol))
        _dry_run_response("analyst", key, client, no_cache=no_cache)
        return

    try:
        client = _make_client(config)
        result = client.get_analyst_data(symbol, no_cache=no_cache, provider=provider)
        data = result.model_dump(mode="json")
        _emit(make_envelope("analyst", data, {"source": result.source}), fmt)
    except FinanceError as exc:
        _error_exit("analyst", exc)


@app.command()
def dcf(
    symbol: str = typer.Argument(..., help="Ticker symbol, e.g. AAPL"),
    no_cache: bool = no_cache_option(),
    provider: str | None = typer.Option(None, "--provider", help=_HELP_PROVIDER),
    fmt: str = output_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """Fetch a discounted-cash-flow (DCF) fair value. Needs an FMP key. Cached 7 days."""
    try:
        client = _make_client(config)
        result = client.get_dcf(symbol, no_cache=no_cache, provider=provider)
        data = result.model_dump(mode="json")
        _emit(make_envelope("dcf", data, {"source": result.source}), fmt)
    except FinanceError as exc:
        _error_exit("dcf", exc)


@app.command()
def peers(
    symbol: str = typer.Argument(..., help="Ticker symbol, e.g. AAPL"),
    no_cache: bool = no_cache_option(),
    provider: str | None = typer.Option(None, "--provider", help=_HELP_PROVIDER),
    fmt: str = output_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """
    Fetch peer/comparable companies for a ticker. Type A endpoint — cached 7 days.

    WHEN TO USE
      Finding comparable companies for ratio analysis, peer benchmarking.

    WHEN NOT TO USE
      For fundamental ratios across peers, fetch each with `ofclient ratios`.

    EXAMPLES
      ofclient peers AAPL
      ofclient peers MSFT --format table
    """

    try:
        client = _make_client(config)
        result = client.get_peers(symbol, no_cache=no_cache, provider=provider)
        data = [p.model_dump(mode="json") for p in result]
        source = result[0].source if result else "none"
        envelope = make_envelope(
            "peers",
            data,
            {
                "source": source,
                "symbol": symbol.upper(),
                "count": len(data),
            },
        )
        _emit(envelope, fmt)
    except FinanceError as exc:
        _error_exit("peers", exc)


@app.command()
def search(
    query: str = typer.Argument(..., help="Company name or ticker fragment, e.g. 'apple'"),
    limit: int = typer.Option(10, "--limit", "-n", min=1, max=25, help="Max results (1-25)"),
    no_cache: bool = no_cache_option(),
    provider: str | None = typer.Option(None, "--provider", help=_HELP_PROVIDER),
    fmt: str = output_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """
    Find ticker symbols by company name or ticker fragment. Cached 7 days.

    WHEN TO USE
      You know the company name but not its ticker, or you need its other listings.

    EXAMPLES
      ofclient search apple
      ofclient search "berkshire hathaway" --limit 5 --format table
    """
    try:
        client = _make_client(config)
        result = client.search_symbols(query, limit, no_cache=no_cache, provider=provider)
        data = [m.model_dump(mode="json") for m in result]
        source = result[0].source if result else "none"
        meta = {"source": source, "query": query, "count": len(data)}
        _emit(make_envelope("search", data, meta), fmt)
    except FinanceError as exc:
        _error_exit("search", exc)


@app.command("fund-holdings")
def fund_holdings(
    symbol: str = typer.Argument(..., help="ETF or fund symbol, e.g. SPY"),
    no_cache: bool = no_cache_option(),
    provider: str | None = typer.Option(None, "--provider", help=_HELP_PROVIDER),
    fmt: str = output_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """
    Fetch an ETF's or fund's top holdings with portfolio weights. Cached 1 day.

    WHEN NOT TO USE
      For who owns a stock, use `ofclient holders`.

    EXAMPLES
      ofclient fund-holdings SPY
      ofclient fund-holdings QQQ --format table
    """
    try:
        client = _make_client(config)
        result = client.get_fund_holdings(symbol, no_cache=no_cache, provider=provider)
        data = [h.model_dump(mode="json") for h in result]
        source = result[0].source if result else "none"
        meta = {"source": source, "symbol": symbol.upper(), "count": len(data)}
        _emit(make_envelope("fund-holdings", data, meta), fmt)
    except FinanceError as exc:
        _error_exit("fund-holdings", exc)


@app.command("fund-sectors")
def fund_sectors(
    symbol: str = typer.Argument(..., help="ETF or fund symbol, e.g. SPY"),
    no_cache: bool = no_cache_option(),
    provider: str | None = typer.Option(None, "--provider", help=_HELP_PROVIDER),
    fmt: str = output_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """
    Fetch an ETF's or fund's sector breakdown with weights. Cached 1 day.

    EXAMPLES
      ofclient fund-sectors SPY
      ofclient fund-sectors QQQ --format table
    """
    try:
        client = _make_client(config)
        result = client.get_fund_sector_weights(symbol, no_cache=no_cache, provider=provider)
        data = [h.model_dump(mode="json") for h in result]
        source = result[0].source if result else "none"
        meta = {"source": source, "symbol": symbol.upper(), "count": len(data)}
        _emit(make_envelope("fund-sectors", data, meta), fmt)
    except FinanceError as exc:
        _error_exit("fund-sectors", exc)


@app.command()
def ratings(
    symbol: str = typer.Argument(..., help="Ticker symbol, e.g. AAPL"),
    limit: int = typer.Option(20, "--limit", "-n", min=1, help="Most recent N actions"),
    no_cache: bool = no_cache_option(),
    provider: str | None = typer.Option(None, "--provider", help=_HELP_PROVIDER),
    fmt: str = output_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """
    Fetch analyst upgrades, downgrades, and initiations, newest first. Cached 4 hours.

    WHEN NOT TO USE
      For the current consensus and price targets, use `ofclient analyst`.

    EXAMPLES
      ofclient ratings AAPL
      ofclient ratings NVDA --limit 5 --format table
    """
    try:
        client = _make_client(config)
        result = client.get_rating_changes(symbol, no_cache=no_cache, provider=provider)[:limit]
        data = [c.model_dump(mode="json") for c in result]
        source = result[0].source if result else "none"
        meta = {"source": source, "symbol": symbol.upper(), "count": len(data)}
        _emit(make_envelope("ratings", data, meta), fmt)
    except FinanceError as exc:
        _error_exit("ratings", exc)


@app.command()
def filings(
    symbol: str = typer.Argument(..., help="Ticker symbol, e.g. AAPL"),
    form: str | None = typer.Option(None, "--form", help="Comma-separated forms, e.g. 10-K,10-Q"),
    limit: int = typer.Option(20, "--limit", "-n", min=1, help="Most recent N filings"),
    archives: bool = typer.Option(
        False, "--archives", help="Search older SEC archives until --limit is filled."
    ),
    since: str | None = typer.Option(None, help="First filing date. Searches SEC archives."),
    until: str | None = typer.Option(None, help="Last filing date. Searches SEC archives."),
    accession: str | None = typer.Option(None, help="One accession. Searches SEC archives."),
    max_archives: int = typer.Option(8, min=0, max=50, help="Most SEC archive files to read."),
    no_cache: bool = no_cache_option(),
    provider: str | None = typer.Option(None, "--provider", help=_HELP_PROVIDER),
    fmt: str = output_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """
    List a company's SEC filings, newest first, with document links. Cached 4 hours.
    Use a ticker or CIK followed by ten digits.
    EDGAR includes cik, items, accession, period_end and accepted_at (UTC) when available.

    The default list is the recent window of about 1,000 filings. Use --archives,
    --since, --until or --accession for older filings. Then check gaps and
    unsearched_ranges in metadata.submissions_coverage.

    EXAMPLES
      ofclient filings AAPL
      ofclient filings AAPL --form 10-K --limit 5 --format table
      ofclient filings JPM --form 10-K --since 2025-01-01 --until 2025-03-31
      ofclient filings NVDA --form 10-K --limit 15 --archives
    """
    try:
        client = _make_client(config)
        from onefinance.core.filing_history import archive_history, filing_history

        with capture_cache_activity() as activity:
            if archives or since or until or accession:
                if provider not in (None, "edgar"):
                    raise InvalidArgumentError("SEC archives require the edgar provider.")
                wanted = None if accession else limit
                found = client.get_sec_filing_history(
                    symbol,
                    form=form,
                    since=since,
                    until=until,
                    accession=accession,
                    limit=wanted,
                    max_archives=max_archives,
                    no_cache=no_cache,
                )
                result, history = (
                    found.filings,
                    (archive_history(found, form, None if since else wanted)),
                )
            else:
                result = client.get_sec_filings(
                    symbol, form=form, limit=limit, no_cache=no_cache, provider=provider
                )
                history = filing_history(result, form, limit)
        data = [f.model_dump(mode="json") for f in result]
        source = result[0].source if result else "none"
        meta = {"source": source, "symbol": symbol.upper(), "count": len(data)}
        meta.update(activity.metadata)
        meta.update(history)
        _emit(make_envelope("filings", data, meta), fmt)
    except FinanceError as exc:
        _error_exit("filings", exc)


@app.command("filing-section")
def filing_section(
    symbol: str = typer.Argument(..., help="Ticker symbol, e.g. AAPL"),
    section: str = typer.Option(
        "risk_factors",
        "--section",
        "-s",
        help=(
            "10-K and 10-Q: financial_statements. "
            "10-K: business, risk_factors, legal_proceedings, mda, market_risk. "
            "10-Q: mda, market_risk, risk_factors, legal_proceedings. Any form: full."
        ),
    ),
    form: str = typer.Option("10-K", "--form", help="Form type: 10-K, 10-Q, 8-K, ..."),
    accession: str | None = typer.Option(
        None, "--accession", help="Accession number of a specific filing (default: newest)"
    ),
    offset: int = typer.Option(0, "--offset", min=0, help="Start character for paging"),
    max_chars: int | None = typer.Option(
        None, "--max-chars", min=1, help="Page size in characters (default: whole section)"
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """
    Read one section of an SEC filing as plain text (no API key). The document
    is cached for a year, because a filed document never changes.

    WHEN TO USE
      Read risk factors, MD&A, or the business description without loading
      the multi-MB filing HTML. Page with --max-chars and next_offset.

    EXAMPLES
      ofclient filing-section AAPL --section risk_factors
      ofclient filing-section NVDA --form 10-Q --section mda --max-chars 20000
      ofclient filing-section AAPL --form 8-K --section full
    """
    try:
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_sec_filing_section(
                symbol,
                section,
                form=form,
                accession=accession,
                offset=offset,
                max_chars=max_chars,
                no_cache=no_cache,
            )
        meta = {"source": result.source, **activity.metadata, "rows": 1}
        _emit(make_envelope("filing-section", result.model_dump(mode="json"), meta), fmt)
    except FinanceError as exc:
        _error_exit("filing-section", exc)


@app.command()
def ipos(
    start: str | None = typer.Option(None, "--start", help="Start date YYYY-MM-DD (default today)"),
    end: str | None = typer.Option(None, "--end", help="End date YYYY-MM-DD (default +7 days)"),
    no_cache: bool = no_cache_option(),
    provider: str | None = typer.Option(None, "--provider", help=_HELP_PROVIDER),
    fmt: str = output_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """
    List IPOs (expected, priced, withdrawn) in a date range. Cached 4 hours.

    EXAMPLES
      ofclient ipos
      ofclient ipos --start 2026-12-01 --end 2026-12-31 --format table
    """
    try:
        client = _make_client(config)
        result = client.get_ipo_calendar(start, end, no_cache=no_cache, provider=provider)
        data = [r.model_dump(mode="json") for r in result]
        source = result[0].source if result else "none"
        _emit(make_envelope("ipos", data, {"source": source, "count": len(data)}), fmt)
    except FinanceError as exc:
        _error_exit("ipos", exc)


@app.command()
def splits(
    start: str | None = typer.Option(None, "--start", help="Start date YYYY-MM-DD (default today)"),
    end: str | None = typer.Option(None, "--end", help="End date YYYY-MM-DD (default +7 days)"),
    symbol: str | None = typer.Option(None, "--symbol", "-s", help="Filter by ticker"),
    no_cache: bool = no_cache_option(),
    provider: str | None = typer.Option(None, "--provider", help=_HELP_PROVIDER),
    fmt: str = output_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """
    List scheduled stock splits in a date range. Cached 4 hours.

    split_ratio is new shares per old share: 4.0 is 4-for-1, 0.5 is a 1-for-2 reverse split.

    WHEN NOT TO USE
      For one company's past splits, use `ofclient actions`.

    EXAMPLES
      ofclient splits
      ofclient splits --start 2026-12-01 --end 2026-12-31 --format table
    """
    try:
        client = _make_client(config)
        result = client.get_splits_calendar(
            start, end, symbol=symbol, no_cache=no_cache, provider=provider
        )
        data = [r.model_dump(mode="json") for r in result]
        source = result[0].source if result else "none"
        _emit(make_envelope("splits", data, {"source": source, "count": len(data)}), fmt)
    except FinanceError as exc:
        _error_exit("splits", exc)


@app.command("market-status")
def market_status(
    market: str = typer.Option("US", "--market", "-m", help="Market, e.g. US, GB, EUROPE, ASIA"),
    no_cache: bool = no_cache_option(),
    provider: str | None = typer.Option(None, "--provider", help=_HELP_PROVIDER),
    fmt: str = output_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """
    Show whether a market is open now, with session times. Cached 60 seconds.

    EXAMPLES
      ofclient market-status
      ofclient market-status --market GB
    """
    try:
        client = _make_client(config)
        result = client.get_market_status(market, no_cache=no_cache, provider=provider)
        data = result.model_dump(mode="json")
        _emit(make_envelope("market-status", data, {"source": result.source}), fmt)
    except FinanceError as exc:
        _error_exit("market-status", exc)


@app.command()
def industry(
    name: str = typer.Argument(..., help="Industry key, e.g. 'semiconductors'"),
    no_cache: bool = no_cache_option(),
    provider: str | None = typer.Option(None, "--provider", help=_HELP_PROVIDER),
    fmt: str = output_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """
    Fetch an industry overview: market weight and largest companies. Cached 1 day.

    EXAMPLES
      ofclient industry semiconductors
      ofclient industry "consumer electronics"
    """
    try:
        client = _make_client(config)
        result = client.get_industry_overview(name, no_cache=no_cache, provider=provider)
        data = result.model_dump(mode="json")
        meta = {"source": result.source, "companies": len(result.top_companies or [])}
        _emit(make_envelope("industry", data, meta), fmt)
    except FinanceError as exc:
        _error_exit("industry", exc)


@app.command()
def brief(
    symbols: list[str] | None = typer.Argument(None, help="Up to 25 US watchlist symbols."),
    watchlist: str | None = typer.Option(None, help="Include a saved watchlist."),
    views: str | None = typer.Option(
        None, help="Comma-separated sections. See the view list above."
    ),
    benchmark: str = typer.Option("SPY", help="Benchmark for relative returns."),
    sector: str | None = typer.Option(None, help="Sector ETF for watchlist relative returns."),
    limit: int = typer.Option(10, help="Maximum overnight headlines (1–100)."),
    no_cache: bool = no_cache_option(),
    config: str | None = typer.Option(None, envvar="OFCLIENT_CONFIG", help=_HELP_CONFIG),
    fields: str | None = fields_option(),
    fmt: str = output_option(),
) -> None:
    """Combine US market context and overnight watchlist events.

    Default market views are indices, sectors, volatility, rates and macro.
    Tickers add quotes, breadth, gainers, losers, most_active, news,
    ratings, filings, earnings and performance. Rank only the supplied names.
    Optional views are credit, fx, commodities and crypto.

    EXAMPLES
      ofclient brief AAPL MSFT --sector XLK
      ofclient brief --views indices,rates,credit
      ofclient brief --watchlist growth --views quotes,news,filings
    """
    result = _make_client(config).get_morning_brief(
        members(symbols, watchlist, optional=True),
        views=views,
        benchmark=benchmark,
        sector=sector,
        limit=limit,
        no_cache=no_cache,
    )
    _emit(
        make_envelope("brief", result.model_dump(mode="json"), result.metadata()),
        fmt,
        fields=fields,
    )


@app.command()
def calendar(
    symbols: list[str] | None = typer.Argument(None, help="Watchlist tickers for --catalysts."),
    catalysts: bool = typer.Option(
        False, "--catalysts", help="Combine earnings, macro, IPOs, splits and ex-dates."
    ),
    watchlist: str | None = typer.Option(None, help="Saved watchlist for --catalysts."),
    country: str | None = typer.Option(None, help="Macro country filter for --catalysts, e.g. US."),
    previous: str | None = typer.Option(None, help="Previous catalyst calendar JSON to compare."),
    fields: str | None = fields_option(),
    start: str | None = typer.Option(None, "--start", help="Start date YYYY-MM-DD"),
    end: str | None = typer.Option(None, "--end", help="End date YYYY-MM-DD"),
    symbol: str | None = typer.Option(None, "--symbol", "-s", help="Filter by ticker"),
    no_cache: bool = no_cache_option(),
    provider: str | None = typer.Option(None, "--provider", help=_HELP_PROVIDER),
    fmt: str = output_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help=_HELP_DRY_RUN),
) -> None:
    """
    Fetch the earnings calendar for a date range. Returns scheduled
    earnings releases with EPS and revenue estimates. Type A endpoint
    — cached 4 hours.

    WHEN TO USE
      Discovering upcoming earnings events, earnings-season planning.
      Use --catalysts with --previous to keep earnings_versions for scan.

    WHEN NOT TO USE
      For historical per-symbol EPS actuals use `ofclient earnings`.

    EXAMPLES
      ofclient calendar
      ofclient calendar --start 2025-07-01 --end 2025-07-31
      ofclient calendar --symbol AAPL
      ofclient calendar --catalysts AAPL MSFT --country US
    """
    from onefinance.cache.keys import make_key

    effective_dry_run = dry_run or _env_bool("OFCLIENT_DRY_RUN")

    if catalysts:
        if effective_dry_run or provider is not None:
            raise InvalidArgumentError("Catalysts combine feeds. Omit --provider and --dry-run.")
        prior = None
        if previous is not None:
            from pathlib import Path

            try:
                prior = json.loads(Path(previous).read_text(encoding="utf-8-sig"))
            except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                raise InvalidArgumentError("Cannot read --previous as UTF-8 JSON.") from exc
            if not isinstance(prior, dict) or not isinstance(prior.get("data", prior), dict):
                raise InvalidArgumentError("Supply a previous catalyst calendar JSON object.")
            prior = prior.get("data", prior)
        tickers = members([*(symbols or []), *([symbol] if symbol is not None else [])], watchlist)
        report = _make_client(config).get_catalyst_calendar(
            tickers, start, end, country=country, previous=prior, no_cache=no_cache
        )
        _emit(
            make_envelope("calendar", report.model_dump(mode="json"), report.metadata()),
            fmt,
            fields=fields,
        )
        return
    if symbols or any(value is not None for value in (watchlist, country, previous)):
        raise InvalidArgumentError("Use --catalysts for watchlist inputs, --country or --previous.")

    start_d = date.fromisoformat(start) if start else date.today()
    end_d = date.fromisoformat(end) if end else date.today() + timedelta(days=7)

    if effective_dry_run:
        client = _make_client(config)
        key = make_key("earnings_calendar", start=start_d, end=end_d)
        _dry_run_response("calendar", key, client, no_cache=no_cache)
        return

    try:
        client = _make_client(config)
        results = client.get_earnings_calendar(
            start=start_d,
            end=end_d,
            symbol=symbol,
            no_cache=no_cache,
            provider=provider,
        )
        data = [r.model_dump(mode="json") for r in results]
        source = results[0].source if results else "none"
        _emit(
            make_envelope(
                "calendar",
                data,
                {
                    "source": source,
                    "rows": len(data),
                    "start": start_d.isoformat(),
                    "end": end_d.isoformat(),
                },
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("calendar", exc)


@app.command()
def macro(
    start: str | None = typer.Option(None, "--start", help="Start date YYYY-MM-DD"),
    end: str | None = typer.Option(None, "--end", help="End date YYYY-MM-DD"),
    country: str | None = typer.Option(None, "--country", "-c", help="ISO country code, e.g. US"),
    no_cache: bool = no_cache_option(),
    provider: str | None = typer.Option(None, "--provider", help=_HELP_PROVIDER),
    fmt: str = output_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help=_HELP_DRY_RUN),
) -> None:
    """
    Fetch macro releases such as CPI, GDP and payrolls. Signed differences
    actual_minus_estimate and actual_minus_prior use the reported unit.
    Check prior_basis, prior_revision, unit_basis and timezone_basis.
    Only verified timestamps populate scheduled_at. Missing inputs give
    null. Cached for four hours.

    WHEN TO USE
      Anticipating market-moving events, macro-overlay analysis, event-driven
      strategies, reviewing signed macro surprises and prior revisions.

    WHEN NOT TO USE
      For earnings events use `ofclient calendar`. For per-symbol historical
      EPS use `ofclient earnings`.

    EXAMPLES
      ofclient macro
      ofclient macro --start 2025-07-01 --end 2025-07-31
      ofclient macro --country US
    """
    from onefinance.cache.keys import make_key

    effective_dry_run = dry_run or _env_bool("OFCLIENT_DRY_RUN")

    start_d = date.fromisoformat(start) if start else date.today()
    end_d = date.fromisoformat(end) if end else date.today() + timedelta(days=7)

    if effective_dry_run:
        client = _make_client(config)
        key = make_key("economic_calendar", start=start_d, end=end_d)
        _dry_run_response("macro", key, client, no_cache=no_cache)
        return

    try:
        client = _make_client(config)
        results = client.get_economic_calendar(
            start=start_d,
            end=end_d,
            country=country,
            no_cache=no_cache,
            provider=provider,
        )
        data = [r.model_dump(mode="json") for r in results]
        source = results[0].source if results else "none"
        _emit(
            make_envelope(
                "macro",
                data,
                {
                    "source": source,
                    "rows": len(data),
                    "start": start_d.isoformat(),
                    "end": end_d.isoformat(),
                },
            ),
            fmt,
        )
    except FinanceError as exc:
        _error_exit("macro", exc)


@app.command()
def treasury(
    curve: bool = typer.Option(
        False, "--curve", help="Latest yields, curve shape and dated changes in bp."
    ),
    real: bool = typer.Option(
        False,
        "--real",
        help="Join real yields and breakevens by date and maturity. Requires --curve.",
    ),
    fields: str | None = fields_option(),
    start: str | None = typer.Option(None, "--start", help="Start date YYYY-MM-DD"),
    end: str | None = typer.Option(None, "--end", help="End date YYYY-MM-DD"),
    no_cache: bool = no_cache_option(),
    provider: str | None = typer.Option(None, "--provider", help=_HELP_PROVIDER),
    fmt: str = output_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help=_HELP_DRY_RUN),
) -> None:
    """
    Fetch US Treasury yield-curve observations. Type A endpoint — cached 7 days.

    EXAMPLES
      ofclient treasury
      ofclient treasury --curve --real --fields inflation.rows.0
      ofclient treasury --curve --fields as_of,spreads_bp,changes.7d
      ofclient treasury --start 2025-07-01 --end 2025-07-31
    """
    from onefinance.cache.keys import make_key

    effective_dry_run = dry_run or _env_bool("OFCLIENT_DRY_RUN")

    if real and (not curve or provider not in (None, "treasury")):
        raise InvalidArgumentError("Use --real with --curve and Treasury or no forced provider.")
    if curve:
        from onefinance.core.curve import curve_window

        start_d, end_d = curve_window(start, end)
    else:
        end_d = date.fromisoformat(end) if end else date.today()
        start_d = date.fromisoformat(start) if start else end_d - timedelta(days=30)

    if effective_dry_run:
        client = _make_client(config)
        key = make_key("treasury_rates", start=start_d, end=end_d)
        if real:
            keys = [key, make_key("real_treasury_rates", start=start_d, end=end_d)]
            missing = [k for k in keys if no_cache or client.cache.get(k) is None]
            print_json(
                make_dry_run_envelope(
                    "treasury",
                    dict(
                        would_fetch=bool(missing),
                        cache_hit_predicted=not missing,
                        cache_keys=keys,
                        missing_keys=missing,
                    ),
                )
            )
            return
        _dry_run_response("treasury", key, client, no_cache=no_cache)
        return

    try:
        client = _make_client(config)
        if curve:
            report = client.get_treasury_curve(
                start_d, end_d, provider=provider, no_cache=no_cache, real=real
            )
            _emit(
                make_envelope("treasury", report.wire(), report.metadata()),
                fmt,
                fields=fields,
            )
            return
        results = client.get_treasury_rates(
            start=start_d,
            end=end_d,
            no_cache=no_cache,
            provider=provider,
        )
        data = [r.model_dump(mode="json") for r in results]
        source = results[0].source if results else "none"
        _emit(
            make_envelope(
                "treasury",
                data,
                {
                    "source": source,
                    "rows": len(data),
                    "start": start_d.isoformat(),
                    "end": end_d.isoformat(),
                },
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("treasury", exc)


@app.command("bond-relative-value")
def bond_relative_value(
    path: str | None = typer.Option(
        None,
        "--inputs",
        help="JSON object with caller bond terms or par-reference tenor. Use - for stdin.",
    ),
    tenor_years: float | None = typer.Option(
        None,
        "--tenor-years",
        help="Construct a Treasury par reference bond at this tenor (no --inputs needed).",
    ),
    settlement: str | None = typer.Option(
        None, "--settlement", help="Settlement date YYYY-MM-DD for the par reference."
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """
    Bond relative value: cash flows, clean/dirty prices, accrued,
    duration, convexity, DV01, benchmark spread and rate shocks.
    --inputs supplies caller bond terms (identifier, coupon,
    frequency, maturity, day count 30/360, ACT/ACT, ACT/360 or
    ACT/365, call schedule, source preserved) priced from a clean
    price, a yield, or a spread over the Treasury curve;
    --tenor-years instead constructs an explicit semiannual
    Treasury par reference bond. Identifier resolution is
    format/check-digit only, never invented reference data. The
    benchmark spread is a G-spread against the interpolated
    Treasury par curve with source and date stated; parallel and
    key-rate shocks are full repricings; callable bonds get
    yield-to-call/worst and OAS is disclosed as not computed.
    Caller terms are not sent to providers or cached in the shared
    layer. No investment conclusion.

    EXAMPLES
      ofclient bond-relative-value --tenor-years 10
      ofclient bond-relative-value --inputs bond.json --fields clean_price,benchmark
    """
    from pathlib import Path

    try:
        inputs: dict[str, Any] | None = None
        if path:
            raw = json.loads(
                sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
            )
            inputs = raw.get("data") if isinstance(raw, dict) and "data" in raw else raw
            if not isinstance(inputs, dict):
                raise InvalidArgumentError("Expected a JSON object of caller inputs.")
        if tenor_years is not None:
            inputs = {
                **(inputs or {}),
                "mode": "treasury_par_reference",
                "tenor_years": tenor_years,
            }
            if settlement:
                inputs["settlement_date"] = settlement
        if inputs is None:
            raise InvalidArgumentError("Supply --inputs or --tenor-years.")
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_bond_relative_value(inputs, no_cache=no_cache)
        _emit(
            make_envelope(
                "bond-relative-value",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("bond-relative-value", exc)
    except (OSError, ValueError):
        _error_exit(
            "bond-relative-value",
            InvalidArgumentError("Cannot read bond-relative-value JSON."),
        )


@app.command("fixed-income-portfolio")
def fixed_income_portfolio(
    path: str | None = typer.Option(
        None,
        "--inputs",
        help="JSON holdings: bond terms plus par/market value/weight. Use - for stdin.",
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """
    Fixed-income portfolio aggregation over caller holdings.
    --inputs supplies holdings with bond terms plus par amount,
    market value or weight, an optional caller benchmark portfolio
    and stress scenarios. The report aggregates the annual and
    quarterly cash-flow ladder, credit mix by rating bucket, sector
    and maturity bucket, key-rate DV01 exposure, weighted duration,
    convexity, yield and spread, benchmark differences (caller
    benchmark or a labelled Treasury par-bond proxy) and stress P&L
    by full repricing under parallel, key-rate and spread-widening
    scenarios. Coverage is stated by portfolio weight: unpriced
    holdings are listed with reasons and priced weights sum to the
    coverage percentage, never renormalised to 100. Caller holdings
    are not sent to providers or cached in the shared layer. No
    investment conclusion.

    EXAMPLES
      ofclient fixed-income-portfolio --inputs portfolio.json
      ofclient fixed-income-portfolio --inputs portfolio.json --fields coverage_by_weight_pct,stress
    """
    from pathlib import Path

    try:
        if not path:
            raise InvalidArgumentError("Supply --inputs with caller holdings.")
        raw = json.loads(
            sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
        )
        inputs = raw.get("data") if isinstance(raw, dict) and "data" in raw else raw
        if not isinstance(inputs, dict):
            raise InvalidArgumentError("Expected a JSON object of caller inputs.")
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_fixed_income_portfolio(inputs, no_cache=no_cache)
        _emit(
            make_envelope(
                "fixed-income-portfolio",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("fixed-income-portfolio", exc)
    except (OSError, ValueError):
        _error_exit(
            "fixed-income-portfolio",
            InvalidArgumentError("Cannot read fixed-income-portfolio JSON."),
        )


@app.command("swap-curve")
def swap_curve(
    path: str | None = typer.Option(
        None,
        "--inputs",
        help="JSON caller par curve points, conventions and assumptions. Use - for stdin.",
    ),
    fred_dswp: bool = typer.Option(
        False,
        "--fred-dswp",
        help="Use the discontinued FRED ICE DSWP history (ends 2016-10-28), not current.",
    ),
    as_of: str | None = typer.Option(
        None, "--as-of", help="Curve date YYYY-MM-DD (DSWP: latest on/before it)."
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """
    Swap par/forward curve, spreads, carry, roll and DV01.
    No free live USD swap curve is connected: FRED's ICE swap
    rates (DSWP2/5/10/30) ended 2016-10-28 for licensing, so
    --inputs supplies a caller par curve with source, date and
    licensing preserved (supplemental points labelled by origin),
    or --fred-dswp reads that discontinued history, never shown as
    current. Discount factors bootstrap from the par rates
    single-curve, log-linear between pillars, never extrapolated
    beyond the last sourced tenor. The report carries forward par
    swaps, swap spreads against the Treasury par curve only when
    the dates match, receive-fixed carry under a stated floating
    assumption (caller rate or date-matched overnight SOFR),
    roll-down under an unchanged-curve assumption, and annuity
    DV01, all under explicit fixed/floating conventions (frequency,
    day count, index, payment lag stated). Caller points are not
    sent to providers or cached in the shared layer. No investment
    conclusion.

    EXAMPLES
      ofclient swap-curve --inputs swap.json
      ofclient swap-curve --fred-dswp --fields curve,pillars
    """
    from pathlib import Path

    try:
        inputs: dict[str, Any] | None = None
        if path:
            raw = json.loads(
                sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
            )
            inputs = raw.get("data") if isinstance(raw, dict) and "data" in raw else raw
            if not isinstance(inputs, dict):
                raise InvalidArgumentError("Expected a JSON object of caller inputs.")
        if fred_dswp:
            inputs = {**(inputs or {}), "curve_source": "fred_ice_dswp"}
        if as_of:
            inputs = {**(inputs or {}), "as_of": as_of}
        if inputs is None:
            raise InvalidArgumentError("Supply --inputs or --fred-dswp.")
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_swap_curve(inputs, no_cache=no_cache)
        _emit(
            make_envelope(
                "swap-curve",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("swap-curve", exc)
    except (OSError, ValueError):
        _error_exit(
            "swap-curve",
            InvalidArgumentError("Cannot read swap-curve JSON."),
        )


@app.command("bond-futures-basis")
def bond_futures_basis(
    path: str | None = typer.Option(
        None,
        "--inputs",
        help="JSON caller delivery basket, delivery date and prices. Use - for stdin.",
    ),
    symbol: str | None = typer.Option(
        None,
        "--symbol",
        help="Fetch a delayed continuous futures quote, e.g. ZN=F or ZB=F.",
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """
    Bond futures basis, cheapest-to-deliver and implied repo.
    --inputs supplies the caller delivery basket: bond terms
    (priced by the bond engine), conversion factors with their
    source preserved and never invented (a labelled 6%-yield
    formula approximation only when explicitly selected, not the
    official CME factor), repo rates with source, valuation and
    delivery dates, and optional caller basis history. The futures
    price is caller-supplied in the inputs or fetched with
    --symbol as a delayed continuous quote (ZN=F/ZB=F) with
    timestamp and underlying contract stated; a continuous series
    rolls and is not a single contract's settlement. Gross basis
    per 100 face always computes; net basis and implied repo only
    with a sourced repo rate (carry is coupon income to delivery
    minus ACT/360 financing), otherwise they stay null with the
    reason and cheapest-to-deliver is a provisional lowest-gross
    ranking. History reports basis levels and CTD switches with
    conversion factors held constant. The delivery option is
    disclosed, not modelled. Caller data is not sent to providers
    or cached in the shared layer. No investment conclusion.

    EXAMPLES
      ofclient bond-futures-basis --inputs basket.json
      ofclient bond-futures-basis --inputs basket.json --symbol ZN=F
    """
    from pathlib import Path

    try:
        if not path:
            raise InvalidArgumentError("Supply --inputs with the caller delivery basket.")
        raw = json.loads(
            sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
        )
        inputs = raw.get("data") if isinstance(raw, dict) and "data" in raw else raw
        if not isinstance(inputs, dict):
            raise InvalidArgumentError("Expected a JSON object of caller inputs.")
        if symbol:
            inputs = {
                **inputs,
                "futures_symbol": symbol,
                "fetch_futures_price": True,
            }
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_bond_futures_basis(inputs, no_cache=no_cache)
        _emit(
            make_envelope(
                "bond-futures-basis",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("bond-futures-basis", exc)
    except (OSError, ValueError):
        _error_exit(
            "bond-futures-basis",
            InvalidArgumentError("Cannot read bond-futures-basis JSON."),
        )


@app.command("fx-carry")
def fx_carry(
    pair: str = typer.Argument(..., help="Currency pair, e.g. USDJPY or EUR/USD."),
    tenor_days: int = typer.Option(90, "--tenor-days", min=1, max=1825, help="Carry tenor days."),
    inputs_path: str | None = typer.Option(
        None,
        "--inputs",
        help="Optional JSON caller inputs (forward points, rates, vol). Use - for stdin.",
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """
    FX carry: spot, forward points, rate differential, hedged/unhedged.
    Official reference spot is the Federal Reserve H.10 noon buying
    fixing via FRED DEX series (fixing date and coverage stated,
    publication date null); the Yahoo market close is separate and
    never averaged with the fixing. --inputs may supply forward
    points (pips, scaling stated) or a forward rate with source,
    caller rates, option vol and spot scenarios; without a caller
    forward the forward is CIP-implied from the tenor-bucketed FRED
    short-rate differential and labelled implied, not a market
    forward. Unhedged carry (long base, funded in quote) is the
    differential plus spot scenarios; hedged carry locks the
    forward premium/discount. Convention is explicit (spot = quote
    per base) and an inverted caller spot is rejected. Unknowns
    stay null. No investment conclusion.

    EXAMPLES
      ofclient fx-carry USDJPY
      ofclient fx-carry EUR/USD --tenor-days 30
      ofclient fx-carry USDJPY --inputs fx.json
    """
    from pathlib import Path

    try:
        inputs: dict[str, Any] = {}
        if inputs_path:
            raw = json.loads(
                sys.stdin.read()
                if inputs_path == "-"
                else Path(inputs_path).read_text(encoding="utf-8")
            )
            parsed_inputs = raw.get("data") if isinstance(raw, dict) and "data" in raw else raw
            if not isinstance(parsed_inputs, dict):
                raise InvalidArgumentError("Expected a JSON object of caller inputs.")
            inputs = parsed_inputs
        inputs = {**inputs, "pair": pair, "tenor_days": tenor_days}
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_fx_carry(inputs, no_cache=no_cache)
        _emit(
            make_envelope(
                "fx-carry",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("fx-carry", exc)
    except (OSError, ValueError):
        _error_exit("fx-carry", InvalidArgumentError("Cannot read fx-carry JSON."))


@app.command("event-expectations")
def event_expectations(
    inputs_path: str = typer.Option(
        ...,
        "--inputs",
        help="JSON caller event contracts (source/license required). Use - for stdin.",
    ),
    symbols: str | None = typer.Option(
        None, "--symbols", help="Comma-separated tickers to fetch the R066 catalyst calendar."
    ),
    start: str | None = typer.Option(None, "--start", help="Calendar start YYYY-MM-DD."),
    end: str | None = typer.Option(None, "--end", help="Calendar end YYYY-MM-DD."),
    country: str | None = typer.Option(None, "--country", help="Macro country filter, e.g. US."),
    as_of: str | None = typer.Option(
        None, "--as-of", help="Point-in-time cutoff ISO datetime; later quotes excluded."
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """
    Event-contract expectations enriching the catalyst calendar.
    Contracts are caller-authorized rows only (no prediction-market
    feed is connected or scraped), each with required source and
    license, verbatim resolution terms, observation time, bid/ask/
    last and liquidity (null when unsupplied). Implied odds are
    labelled market-implied, not true probabilities; vig/overround
    computes only for caller-declared mutually exclusive groups.
    Quotes observed after --as-of are excluded and counted with
    prices withheld, so current quotes never backfill a past
    cutoff; stale quotes are flagged. With --symbols the R066
    catalyst calendar is fetched and contracts match only on the
    same event date plus symbol or event-name overlap; ambiguous
    and unmatched contracts are listed with reasons.

    EXAMPLES
      ofclient event-expectations --inputs contracts.json --symbols AAPL --country US
      ofclient event-expectations --inputs contracts.json --as-of 2027-01-05T00:00:00Z
    """
    from pathlib import Path

    try:
        raw = json.loads(
            sys.stdin.read()
            if inputs_path == "-"
            else Path(inputs_path).read_text(encoding="utf-8")
        )
        parsed_inputs = raw.get("data") if isinstance(raw, dict) and "data" in raw else raw
        if not isinstance(parsed_inputs, dict):
            raise InvalidArgumentError("Expected a JSON object of caller inputs.")
        inputs: dict[str, Any] = dict(parsed_inputs)
        if symbols:
            inputs["symbols"] = [s.strip() for s in symbols.split(",") if s.strip()]
        if start:
            inputs["start"] = start
        if end:
            inputs["end"] = end
        if country:
            inputs["country"] = country
        if as_of:
            inputs["as_of"] = as_of
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_event_expectations(inputs, no_cache=no_cache)
        _emit(
            make_envelope(
                "event-expectations",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("event-expectations", exc)
    except (OSError, ValueError):
        _error_exit(
            "event-expectations",
            InvalidArgumentError("Cannot read event-expectations JSON."),
        )


@app.command("funding-history")
def funding_history(
    inputs_path: str = typer.Option(
        ...,
        "--inputs",
        help="JSON caller round rows (source/license required). Use - for stdin.",
    ),
    as_of: str | None = typer.Option(
        None, "--as-of", help="Point-in-time cutoff YYYY-MM-DD; later rounds excluded."
    ),
    no_cache: bool = no_cache_option(),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """
    Funding and investor history from authorized round rows.
    Rounds are caller-authorized rows only (no funding database is
    connected or scraped), each with required source and license,
    recipient role and parent links, verbatim investor roles, round
    type and funding terms, amount/currency and valuation with a
    stated pre/post-money basis; unknowns stay null. Duplicate rows
    merge by dedup_key or recipient+date+round_type with conflicts
    listed side by side, never averaged. Cumulative raised sums
    complete non-conflicting amounts per currency, investor history
    spans recipients, and coverage gaps are reported explicitly.
    Optional form_d_ciks in the inputs lists EDGAR Form D exemption
    notices separately — not rounds, amounts not parsed.

    EXAMPLES
      ofclient funding-history --inputs rounds.json
      ofclient funding-history --inputs rounds.json --as-of 2026-12-31
    """
    from pathlib import Path

    try:
        raw = json.loads(
            sys.stdin.read()
            if inputs_path == "-"
            else Path(inputs_path).read_text(encoding="utf-8")
        )
        parsed_inputs = raw.get("data") if isinstance(raw, dict) and "data" in raw else raw
        if not isinstance(parsed_inputs, dict):
            raise InvalidArgumentError("Expected a JSON object of caller inputs.")
        inputs: dict[str, Any] = dict(parsed_inputs)
        if as_of:
            inputs["as_of"] = as_of
        client = _make_client(config)
        with capture_cache_activity() as activity:
            result = client.get_funding_history(inputs, no_cache=no_cache)
        _emit(
            make_envelope(
                "funding-history",
                result.model_dump(mode="json"),
                {**activity.metadata, **result.metadata()},
            ),
            fmt,
            fields=fields,
        )
    except FinanceError as exc:
        _error_exit("funding-history", exc)
    except (OSError, ValueError):
        _error_exit(
            "funding-history",
            InvalidArgumentError("Cannot read funding-history JSON."),
        )


@app.command("macro-search")
def macro_search(
    query: str = typer.Argument(..., help="Name, alias, key or code, e.g. cpi"),
    limit: int = typer.Option(10, "--limit", "-n", min=1, max=50, help="Max matches."),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(None, envvar="OFCLIENT_CONFIG", help=_HELP_CONFIG),
) -> None:
    """Search the macro catalog by name, alias, key or code.

    Matches are listed with their basis; ambiguous queries surface every
    candidate and nothing is auto-picked. ISM survey data is listed as
    unavailable for licensing.

    EXAMPLES
      ofclient macro-search cpi
      ofclient macro-search payrolls
    """
    result = _make_client(config).search_macro_series(query, limit=limit)
    _emit(
        make_envelope(
            "macro-search",
            result.model_dump(mode="json"),
            {"ambiguous": result.ambiguous, "matches": len(result.matches)},
        ),
        fmt,
        fields=fields,
    )


@app.command("macro-series")
def macro_series(
    code: str = typer.Argument(..., help="Catalog or FRED code, e.g. CPIAUCSL"),
    start: str | None = typer.Option(None, "--start", help="First period YYYY-MM-DD."),
    end: str | None = typer.Option(None, "--end", help="Page end date YYYY-MM-DD."),
    transform: str = typer.Option(
        "level",
        "--transform",
        help="level, mom_pct, yoy_pct, mom_change, yoy_change, annualized_mom_pct.",
    ),
    vintage_date: str | None = typer.Option(
        None, "--vintage-date", help="ALFRED vintage YYYY-MM-DD (point-in-time)."
    ),
    as_of: str | None = typer.Option(None, "--as-of", help="Alias for --vintage-date."),
    limit: int = typer.Option(120, "--limit", "-n", min=1, max=1000, help="Observations per page."),
    no_cache: bool = no_cache_option(),
    provider: str | None = typer.Option(None, "--provider", help=_HELP_PROVIDER),
    fmt: str = output_option(),
    fields: str | None = fields_option(),
    config: str | None = typer.Option(None, envvar="OFCLIENT_CONFIG", help=_HELP_CONFIG),
) -> None:
    """Macro time series observations from FRED/ALFRED, keyless.

    Observations page by end date, newest first; pass next_page_end as
    --end for the next older page. Transforms apply once from the
    published level with the formula shown; percent transforms of a
    percent rate are rejected. --vintage-date reads ALFRED values as
    known on that date. Unit, frequency, seasonal adjustment and
    per-series licensing ride along; missing values are null with
    distinct states, never zero.

    EXAMPLES
      ofclient macro-series CPIAUCSL --transform yoy_pct --limit 12
      ofclient macro-series PAYEMS --transform mom_change
      ofclient macro-series GDPC1 --vintage-date 2025-02-01
    """
    result = _make_client(config).get_macro_series(
        code,
        start=start,
        end=end,
        transform=transform,
        vintage_date=vintage_date,
        as_of=as_of,
        limit=limit,
        no_cache=no_cache,
        provider=provider,
    )
    _emit(
        make_envelope("macro-series", result.model_dump(mode="json"), result.metadata()),
        fmt,
        fields=fields,
    )


@app.command()
def earnings_date(
    symbol: str = typer.Argument(..., help="Ticker symbol, e.g. AAPL"),
    no_cache: bool = no_cache_option(),
    provider: str | None = typer.Option(None, "--provider", help=_HELP_PROVIDER),
    fmt: str = output_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """
    Return the next scheduled earnings date for a symbol, with EPS and revenue
    estimates when the provider has them. One per-symbol request; cached 12 hours.

    EXAMPLES
      ofclient earnings-date AAPL
      ofclient earnings-date MSFT --format table
    """
    try:
        client = _make_client(config)
        next_entry = client.get_next_earnings(
            symbol,
            no_cache=no_cache,
            provider=provider,
        )
        data = {
            "symbol": next_entry.symbol,
            "report_date": next_entry.report_date.isoformat(),
            "year": next_entry.year,
            "quarter": next_entry.quarter,
            "time_of_day": next_entry.time_of_day,
            "date_is_estimate": next_entry.date_is_estimate,
            "eps_estimate": next_entry.eps_estimate,
            "revenue_estimate": next_entry.revenue_estimate,
            "source": next_entry.source,
            "fetched_at": next_entry.fetched_at.isoformat(),
        }
        _emit(make_envelope("earnings_date", data, {"source": next_entry.source}), fmt)
    except FinanceError as exc:
        _error_exit("earnings-date", exc)


@app.command()
def estimates(
    symbol: str = typer.Argument(..., help="Ticker symbol, e.g. AAPL"),
    no_cache: bool = no_cache_option(),
    provider: str | None = typer.Option(None, "--provider", help=_HELP_PROVIDER),
    fmt: str = output_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help=_HELP_DRY_RUN),
) -> None:
    """Fetch analyst estimates with fiscal dates or relative horizons.

    consensus gives per-metric means, ranges, high-low dispersion and analyst counts.
    frequency separates annual and quarterly rows. estimate_as_of is the source
    timestamp when published. fetched_at is retrieval time. Missing dates stay null.
    Empty results fall through to other providers unless --provider is set.
    """
    if dry_run or _env_bool("OFCLIENT_DRY_RUN"):
        from onefinance.cache.keys import make_key

        client = _make_client(config)
        key = make_key(
            "estimates",
            symbol=normalize_symbol(symbol),
            date=date.today(),
            provider=provider,
            breadth=1,
        )
        _dry_run_response("estimates", key, client, no_cache=no_cache)
        return

    try:
        client = _make_client(config)
        results = client.get_forward_estimates(symbol, no_cache=no_cache, provider=provider)
        data = [r.model_dump(mode="json") for r in results]
        # Get source from first result if any
        meta = {"source": results[0].source, "sources": [results[0].source]} if results else {}
        _emit(make_envelope("estimates", data, meta), fmt)
    except FinanceError as exc:
        _error_exit("estimates", exc)


# ---------------------------------------------------------------------------
# warm — prefetch watchlist into cache
# ---------------------------------------------------------------------------

_WARM_ENDPOINTS: set[str] = {"quote", "price", "indicators"}
_WARM_PRICE_RANGE = "1y"


@app.command()
def warm(
    symbols: list[str] = typer.Argument(..., help="One or more ticker symbols, e.g. AAPL MSFT SPY"),
    endpoints: str = typer.Option(
        "quote,price,indicators",
        "--endpoints",
        help="Comma-separated list of endpoints to warm. Supported: quote, price, indicators",
    ),
    range_: str = typer.Option(
        "1y", "--range", help="Date range for price bars: 1m|3m|6m|1y|2y|5y"
    ),
    workers: int = typer.Option(8, "--workers", help="Maximum concurrent provider calls"),
    no_cache: bool = no_cache_option(),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """Prefetch a watchlist into the cache.

    Warms the cache for *symbols* by fetching quote, daily price history, and
    technical indicators concurrently.  Run before market open to ensure intraday
    calls hit the cache rather than paying provider latency.

    Examples:
        ofclient warm AAPL MSFT SPY
        ofclient warm AAPL TSLA NVDA --endpoints quote,price --range 6m
        ofclient warm AAPL --no-cache --endpoints price
    """
    import concurrent.futures
    import time as _time

    requested = {ep.strip().lower() for ep in endpoints.split(",")}
    unknown = requested - _WARM_ENDPOINTS
    if unknown:
        typer.echo(
            f"Unknown endpoints: {', '.join(sorted(unknown))}. "
            f"Supported: {', '.join(sorted(_WARM_ENDPOINTS))}",
            err=True,
        )
        raise typer.Exit(1)

    syms = [s.upper() for s in symbols]
    start_d, end_d = _resolve_dates(None, None, range_)

    client = _make_client(config)

    tasks: list[tuple[str, str]] = []
    for sym in syms:
        if "quote" in requested:
            tasks.append((sym, "quote"))
        if "price" in requested:
            tasks.append((sym, "price"))
        if "indicators" in requested:
            tasks.append((sym, "indicators"))

    def _fetch_one(sym: str, ep: str) -> tuple[str, str, bool, float, str | None]:
        t0 = _time.perf_counter()
        err_msg: str | None = None
        success = False
        try:
            if ep == "quote":
                client.get_quote(sym, no_cache=no_cache)
            elif ep == "price":
                client.get_price_history(sym, start_d, end_d, no_cache=no_cache)
            elif ep == "indicators":
                client.get_price_history(sym, start_d, end_d, no_cache=no_cache)
                if hasattr(client, "get_indicators"):
                    client.get_indicators(sym, start_d, end_d, no_cache=no_cache)
            success = True
        except Exception as exc:  # noqa: BLE001
            err_msg = str(exc)
        elapsed = round((_time.perf_counter() - t0) * 1000)
        return sym, ep, success, elapsed, err_msg

    total_start = _time.perf_counter()
    symbol_stats: dict[str, dict[str, Any]] = {}
    failed = 0

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(workers, len(tasks) or 1)) as ex:
        futures = {ex.submit(_fetch_one, sym, ep): (sym, ep) for sym, ep in tasks}
        for fut in concurrent.futures.as_completed(futures):
            sym, ep, ok, ms, err = fut.result()
            if sym not in symbol_stats:
                symbol_stats[sym] = {"symbol": sym, "endpoints": {}}
            symbol_stats[sym]["endpoints"][ep] = {
                "ok": ok,
                "latency_ms": ms,
                **({"error": err} if err else {}),
            }
            if not ok:
                failed += 1

    total_ms = round((_time.perf_counter() - total_start) * 1000)
    summary = {
        "warmed": len(syms),
        "tasks": len(tasks),
        "failed": failed,
        "total_ms": total_ms,
        "endpoints_requested": sorted(requested),
        "symbols": list(symbol_stats.values()),
    }
    print_json(make_envelope("warm", summary, {}))


# ---------------------------------------------------------------------------
# M10 — capabilities and version
# ---------------------------------------------------------------------------


@app.command()
def capabilities(
    command: str | None = typer.Argument(
        None, help='Only this command, e.g. quote or "providers check".'
    ),
    compact: bool = typer.Option(
        False, "--compact", help="Only name, description and arguments per command."
    ),
    availability: bool = typer.Option(
        False, "--availability", help="Include local endpoint availability; no live probes."
    ),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """Return command manifest, optionally including observed endpoint restrictions.

    With no arguments this is the full manifest; pass a command name for
    one entry, or --compact for a discovery-sized list.
    """
    try:
        manifest = build_capabilities(app, command=command, compact=compact)
    except ValueError as exc:
        _error_exit("capabilities", InvalidArgumentError(str(exc)))
        return
    if availability:
        try:
            with _make_client(config) as client:
                manifest["endpoint_availability"] = client.check_providers()[
                    "endpoint_availability"
                ]
        except FinanceError as exc:
            _error_exit("capabilities", exc)
    print_json(manifest)


@app.command()
def version() -> None:
    """Return CLI version and schema version (same JSON as --version)."""
    print_json(_version_payload())


@app.command()
def mcp(
    profile: str = typer.Option(
        "full", "--profile", help="full or research (peer comparisons, earnings and morning notes)."
    ),
    groups: str | None = typer.Option(
        None,
        "--groups",
        envvar="OFCLIENT_MCP_GROUPS",
        help="Comma-separated tool categories to register (default: all). "
        "Categories match `ofclient capabilities`: market-data, technicals, "
        "fundamentals, earnings-filings, options, funds-portfolio, "
        "macro-rates, corporate-research, admin.",
    ),
    config: str | None = typer.Option(
        os.environ.get("OFCLIENT_CONFIG"), "--config", help=_HELP_CONFIG
    ),
) -> None:
    """
    Run an MCP server over stdio that exposes onefinance as read-only tools.

    Needs the optional extra: pip install 'onefinance[mcp]'.

    EXAMPLES
      uvx --from 'onefinance[mcp]' ofclient mcp
      ofclient mcp --profile research
      ofclient mcp --groups technicals,options
      claude mcp add onefinance -- uvx --from 'onefinance[mcp]' ofclient mcp
    """
    if profile not in ("full", "research"):
        _error_exit("mcp", InvalidArgumentError("Choose the full or research MCP profile."))
        return
    try:
        from onefinance.mcp_server import build_server
    except ImportError:
        error = ConfigError("The MCP server needs the optional 'mcp' extra.")
        error.suggested_action = "pip install 'onefinance[mcp]'"
        _error_exit("mcp", error)
        return
    try:
        client = _make_client(config)
    except FinanceError as exc:
        _error_exit("mcp", exc)
        return
    selected = [group.strip() for group in groups.split(",")] if groups else None
    try:
        server = build_server(
            client,
            profile="research" if profile == "research" else "full",
            groups=selected,
        )
    except InvalidArgumentError as exc:
        _error_exit("mcp", exc)
        return
    server.run()


register_admin_commands(
    app,
    cache_app=cache_app,
    providers_app=providers_app,
    config_app=config_app,
    make_client=lambda config: _make_client(config),
    emit=_emit,
    error_exit=_error_exit,
)

register_audit_commands(
    audit_app,
    emit=_emit,
    error_exit=_error_exit,
)


def _invoked_command(argv: list[str]) -> str:
    """Best-effort command name from argv, for the error envelope."""
    words = [arg for arg in argv if not arg.startswith("-")]
    if not words:
        return "ofclient"
    if words[0] in {"cache", "config", "providers", "audit"} and len(words) > 1:
        return f"{words[0]} {words[1]}"
    return words[0]


def main() -> None:
    """Console entry point: one JSON document on stdout, even for unexpected errors."""
    try:
        app()
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001 - last-resort contract boundary
        # The raw message can hold a provider URL with a key, so it goes only
        # to the opt-in log. The envelope names the exception type.
        logging.getLogger("onefinance.cli").exception("Unexpected error")
        error = FinanceError(
            "INTERNAL_ERROR",
            f"Unexpected {type(exc).__name__}; rerun with --verbose for details.",
            suggested_action="Report this as an ofclient bug if it repeats.",
        )
        print_json(make_error_envelope(_invoked_command(sys.argv[1:]), error))
        raise SystemExit(2) from None
