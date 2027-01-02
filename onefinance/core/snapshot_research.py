"""Selected live research sections for the existing single-ticker snapshot."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, time
from math import isclose
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from onefinance._clock import get_clock
from onefinance.cache.manager import completed_sessions, price_bar_is_settled
from onefinance.core.action_history import ActionHistory
from onefinance.core.comps import PeerMetric, compare_row
from onefinance.core.errors import FinanceError, InvalidArgumentError
from onefinance.core.models import (
    AnalystData,
    BalanceSheet,
    CashFlow,
    CorporateAction,
    EarningsCalendarEntry,
    EarningsRecord,
    FinanceModel,
    ForwardEstimates,
    IncomeStatement,
    InstitutionalHolder,
    RatingChange,
    StatementCitation,
)
from onefinance.core.preview import prints
from onefinance.core.research import ResearchRow, load_annual
from onefinance.core.series import quotation
from onefinance.core.target_history import (
    TargetCoverage,
    assess_target_coverage,
    target_action_window,
)
from onefinance.core.units import foreign_filing
from onefinance.core.valuation import EnterpriseValue, bridge, load_balance, load_ratios

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient
    from onefinance.core.snapshot import TickerSnapshot

_ET = ZoneInfo("America/New_York")


class Section(FinanceModel):
    sources: list[str]
    fetched_at: datetime | None
    age_seconds: float | None
    errors: dict[str, str]


class FinancialHistory(Section):
    income: list[IncomeStatement]
    cashflow: list[CashFlow]


class Valuation(Section):
    listing_currency: str | None
    reporting_currency: str | None
    ev: EnterpriseValue
    net_debt: float | None
    shares_outstanding_end: float | None
    shares_date: date | None
    shares_source: str | None
    shares_citation: StatementCitation | None
    fiscal_date: date | None
    prior_fiscal_date: date | None
    cashflow_date: date | None
    ratio_date: date | None
    metrics: dict[str, PeerMetric]
    exclusions: dict[str, str]


COVERAGE_ROWS = 8  # Newest rows shown. The coverage counts use every row.


class Consensus(Section):
    analyst: AnalystData | None
    estimates: list[ForwardEstimates]
    session: date | None
    close: float | None
    quote_unit: str | None
    split_adjusted: bool | None
    comparison_basis: str | None
    target_vs_close_pct: dict[str, float]
    ma50: float | None
    target_vs_ma50_pct: dict[str, float]
    target_coverage: TargetCoverage


class Ownership(Section):
    holders: list[InstitutionalHolder]
    insider_accessions: list[str]
    insider_codes: dict[str, int]
    insider_net_usd: float | None
    distinct_owners: int | None
    insider_history_complete: bool = False


class Earnings(Section):
    reports: list[EarningsRecord]


class Catalysts(Section):
    next_earnings: EarningsCalendarEntry | None
    last_dividend: CorporateAction | None
    upcoming_actions: list[CorporateAction]


SECTIONS: dict[str, type[Section]] = dict(
    financials=FinancialHistory,
    valuation=Valuation,
    consensus=Consensus,
    ownership=Ownership,
    earnings=Earnings,
    catalysts=Catalysts,
)
type ResearchSection = FinancialHistory | Valuation | Consensus | Ownership | Earnings | Catalysts


def select_sections(sections: str | None) -> set[str]:
    if sections is None:
        return set()
    if sections.strip().lower() == "all":
        return set(SECTIONS)
    names = {s.strip().lower() for s in sections.split(",")}
    if names - SECTIONS.keys():
        raise InvalidArgumentError(
            "Use all or comma-separated sections from " + ", ".join(SECTIONS)
        )
    return names


def _anchored_analyst(client: OneFinanceClient, symbol: str, no_cache: bool) -> AnalystData:
    """Prefer the target feed with a reference quote, retaining the usual fallback."""
    if "yfinance" in client.providers.candidates("analyst_data"):
        try:
            return client.get_analyst_data(symbol, provider="yfinance", no_cache=no_cache)
        except FinanceError:
            pass
    return client.get_analyst_data(symbol, no_cache=no_cache)


def research_jobs(
    client: OneFinanceClient, symbol: str, names: set[str], no_cache: bool
) -> dict[str, Callable[[], Any]]:
    jobs: dict[str, Callable[[], Any]] = {}
    if names & {"financials", "valuation"}:
        jobs["income"] = lambda: load_annual(client, symbol, "income", no_cache)[:3]
        jobs["cashflow"] = lambda: load_annual(client, symbol, "cashflow", no_cache)[:3]
    if "valuation" in names:
        jobs["balance"] = lambda: load_balance(client, symbol, no_cache)
        jobs["ratios"] = lambda: load_ratios(client, symbol, no_cache)
    if "consensus" in names:
        jobs["analyst"] = lambda: _anchored_analyst(client, symbol, no_cache)
        jobs["estimates"] = lambda: client.get_forward_estimates(symbol, no_cache=no_cache)
        jobs["rating_changes"] = lambda: client.get_rating_changes(symbol, no_cache=no_cache)
    if "ownership" in names:
        jobs["holders"] = lambda: client.get_institutional_holders(symbol, no_cache=no_cache)
        jobs["insiders"] = lambda: client.get_insider_activity(
            symbol, filings=5, limit=200, no_cache=no_cache
        )
    if "earnings" in names:
        jobs["reports"] = lambda: client.get_earnings(symbol, no_cache=no_cache)
    if "catalysts" in names:
        jobs["actions"] = lambda: client.get_corporate_actions(symbol, no_cache=no_cache)
    return jobs


def _comparison_issue(snapshot: TickerSnapshot) -> str | None:
    a, ind = snapshot.analyst, snapshot.indicators
    if not a or a.reference_price is None or not a.reference_at or not a.reference_at.tzinfo:
        return "missing_target_reference"
    if not ind or not ind.reference_bar:
        return "missing_reference_close"
    bar = ind.reference_bar
    if bar.symbol != snapshot.symbol or a.symbol != snapshot.symbol:
        return "symbol_mismatch"
    if bar.date != completed_sessions(1)[0] or not price_bar_is_settled(bar):
        return "stale_or_unsettled_close"
    if not bar.split_adjusted or ind.price_metadata.get("split_after_last_bar"):
        return "unverified_split_basis"
    currency, scale = quotation(bar.quote_unit)
    if (
        not currency
        or scale != 1
        or a.reference_unit != bar.quote_unit
        or (
            snapshot.company and snapshot.company.currency and snapshot.company.currency != currency
        )
    ):
        return "unconfirmed_or_mismatched_unit"
    stamp = a.reference_at.astimezone(_ET)
    if stamp.date() != bar.date or stamp.time() < time(16) or stamp > get_clock().now():
        return "reference_session_mismatch"
    if (
        bar.close <= 0
        or not bar.low <= bar.close <= bar.high
        or not isclose(a.reference_price, bar.close, rel_tol=0, abs_tol=0.005)
    ):
        return "reference_price_mismatch"
    return None


def _valuation(
    client: OneFinanceClient,
    snapshot: TickerSnapshot,
    sheet: BalanceSheet | None,
    income: list[IncomeStatement],
    cash: list[CashFlow],
    no_cache: bool,
) -> Valuation:
    symbol = snapshot.symbol
    q, profile, ratios = snapshot.quote, snapshot.company, snapshot.ratios
    share_sheet = sheet
    share_error = None
    if (
        not sheet or (sheet.shares_outstanding_end is None and sheet.source != "edgar")
    ) and "edgar" in client.providers.candidates("financials"):
        try:
            sheets = client.get_financials(
                symbol, "balance", "ltm", provider="edgar", no_cache=no_cache
            )
        except FinanceError as exc:
            share_error = exc.effective_code
        else:
            share_sheet = next(
                (
                    r
                    for r in sheets
                    if isinstance(r, BalanceSheet)
                    and r.symbol == symbol
                    and r.shares_outstanding_end is not None
                ),
                None,
            )
            # Ordinary shares can differ from the quoted depositary share.
            if share_sheet and foreign_filing(share_sheet):
                share_sheet, share_error = None, "listing_conversion_required"
    meta = _status(
        snapshot,
        [q, profile, ratios, sheet, share_sheet, *income[:2], *cash[:1]],
        "income",
        "cashflow",
        "balance",
        "quote",
        "company",
        "ratios",
        extra=[(q.market_cap_source, q.market_cap_fetched_at)]
        if q and q.market_cap_source and q.market_cap_fetched_at
        else None,
    )
    errors = meta["errors"]
    ev = bridge(
        symbol,
        q,
        profile,
        sheet,
        ratios,
        {k: v for k, v in errors.items() if k not in ("income", "cashflow")},
    )
    peer = compare_row(
        ResearchRow(
            symbol=symbol,
            quote=q,
            profile=profile,
            ratios=ratios,
            income=income[:2],
            cashflow=cash[0] if cash else None,
            ev=ev,
            performance=None,
            excess_return_pp=None,
            covered=[],
            errors=errors,
        )
    )
    exclusions = {k: v for k, v in peer.exclusions.items() if k != "excess_return_pp"}
    net = None
    if (
        sheet
        and sheet.currency_confirmed
        and ev.debt is not None
        and ev.available_cash is not None
        and "unit_mismatch" not in ev.exclusions
    ):
        net = ev.debt - ev.available_cash
    else:
        errors["net_debt"] = "missing_or_unverified_components"
    shares = share_sheet.shares_outstanding_end if share_sheet else None
    share_ref = share_sheet.citations.get("shares_outstanding_end") if share_sheet else None
    if share_ref and (
        share_ref.unit.lower() != "shares"
        or not share_sheet
        or share_ref.end != share_sheet.fiscal_date
    ):
        share_error = "unverified_share_count"
        shares = None
    if shares is None:
        errors["shares"] = share_error or "no_dated_share_count"
    if not ev.equity_timestamp:
        errors["market_cap"] = "no_dated_market_cap"
    if ev.enterprise_value is None:
        errors["enterprise_value"] = "incomplete_or_incompatible_inputs"
    return Valuation(
        **meta,
        listing_currency=ev.currency,
        reporting_currency=sheet.currency if sheet and sheet.currency_confirmed else None,
        ev=ev,
        net_debt=net,
        shares_outstanding_end=shares,
        shares_date=share_sheet.fiscal_date if share_sheet and shares is not None else None,
        shares_source=share_sheet.source if share_sheet and shares is not None else None,
        shares_citation=share_ref,
        fiscal_date=peer.fiscal_date,
        prior_fiscal_date=peer.prior_fiscal_date,
        cashflow_date=peer.cashflow_date,
        ratio_date=peer.ratio_date,
        metrics=peer.metrics,
        exclusions=exclusions,
    )


def _consensus(
    client: OneFinanceClient,
    snapshot: TickerSnapshot,
    estimates: list[ForwardEstimates],
    changes: list[RatingChange],
    no_cache: bool,
) -> Consensus:
    a, ind = snapshot.analyst, snapshot.indicators
    bar = ind.reference_bar if ind else None
    reference_session = (
        bar.date
        if bar and bar.date == completed_sessions(1)[0] and price_bar_is_settled(bar)
        else None
    )
    rating_changes_error = (
        snapshot.errors["rating_changes"].code if "rating_changes" in snapshot.errors else None
    )
    action_history: ActionHistory | None = None
    action_error: str | None = None
    if rating_changes_error is None:
        window, _ = target_action_window(snapshot.symbol, changes, reference_session)
        if window is not None:
            try:
                raw_history = client.get_action_history(
                    snapshot.symbol,
                    window[0].isoformat(),
                    window[1].isoformat(),
                    no_cache=no_cache,
                )
            except FinanceError as exc:
                action_error = exc.effective_code
            else:
                if isinstance(raw_history, ActionHistory):
                    action_history = raw_history
    extra: list[tuple[str, datetime]] = []
    if ind and ind.ma50_fetched_at:
        extra.append((ind.price_metadata["source"], ind.ma50_fetched_at))
    if action_history and action_history.fetched_at:
        extra.append((action_history.source, action_history.fetched_at))
    meta = _status(
        snapshot,
        [a, bar, *estimates, *changes, snapshot.company],
        "analyst",
        "indicators",
        "estimates",
        "rating_changes",
        extra=extra or None,
    )
    errors = meta["errors"]
    if not estimates:
        errors.setdefault("estimates", "no_estimates")
    targets = {
        k: v
        for k in ("low", "mean", "median", "high")
        if (v := getattr(a, "target_" + k, None)) is not None and v > 0
    }
    if len(targets) < 4:
        errors["targets"] = a.target_error if a and a.target_error else "incomplete_targets"
    if not a or any(
        getattr(a, "rating_" + k) is None
        for k in ("strong_buy", "buy", "hold", "sell", "strong_sell")
    ):
        errors["ratings"] = a.rating_error if a and a.rating_error else "incomplete_ratings"
    close_pct = {}
    ma_pct = {}
    if issue := _comparison_issue(snapshot):
        errors["comparison"] = issue
    elif bar and ind:
        close_pct = {k: 100 * (v / bar.close - 1) for k, v in targets.items()}
        if (
            ind.ma50
            and ind.ma50 > 0
            and ind.price_metadata.get("split_adjusted") is True
            and ind.price_metadata.get("missing_sessions") == []
        ):
            ma_pct = {k: 100 * (v / ind.ma50 - 1) for k, v in targets.items()}
        else:
            errors["ma50"] = "incomplete_or_unverified_window"
    coverage = assess_target_coverage(
        snapshot.symbol,
        a,
        changes,
        reference_session=reference_session,
        reference_quote_unit=bar.quote_unit if bar else None,
        company_currency=snapshot.company.currency if snapshot.company else None,
        reference_quote_confirmed=bool(close_pct),
        split_after_last_bar=bool(ind and ind.price_metadata.get("split_after_last_bar")),
        action_history=action_history,
        action_error=action_error,
        rating_changes_error=rating_changes_error,
    )
    if action_error:
        errors["action_history"] = action_error
    # Free sources never publish target dates or units. Keep that limit in the coverage
    # block. Reported as an error, it would mark every stock partial.
    coverage = coverage.model_copy(
        update=dict(
            targets=coverage.targets[:COVERAGE_ROWS],
            split_revisions=coverage.split_revisions[:COVERAGE_ROWS],
        )
    )
    return Consensus(
        **meta,
        analyst=a,
        estimates=estimates,
        session=bar.date if bar else None,
        close=bar.close if bar else None,
        quote_unit=bar.quote_unit if bar else None,
        split_adjusted=bar.split_adjusted if bar else None,
        comparison_basis="matched_regular_market_quote" if close_pct else None,
        target_vs_close_pct=close_pct,
        ma50=ind.ma50 if ind else None,
        target_vs_ma50_pct=ma_pct,
        target_coverage=coverage,
    )


def _status(
    snapshot: TickerSnapshot,
    rows: list[Any],
    *keys: str,
    extra: list[tuple[str, datetime]] | None = None,
) -> dict[str, Any]:
    now = get_clock().now()
    stamps = [(r.source, r.fetched_at) for r in rows if r is not None] + (extra or [])
    oldest = min((stamp for _, stamp in stamps), default=None)
    return dict(
        sources=sorted({source for source, _ in stamps}),
        fetched_at=oldest,
        age_seconds=max(0, (now - oldest).total_seconds()) if oldest else None,
        errors={k: snapshot.errors[k].code for k in keys if k in snapshot.errors},
    )


def build_sections(
    client: OneFinanceClient,
    snapshot: TickerSnapshot,
    names: set[str],
    inputs: dict[str, Any],
    no_cache: bool,
) -> dict[str, ResearchSection]:
    today = get_clock().now().astimezone(_ET).date()
    symbol = snapshot.symbol
    result: dict[str, ResearchSection] = {}

    income = [
        r for r in inputs.get("income", []) if isinstance(r, IncomeStatement) and r.symbol == symbol
    ]
    cash = [r for r in inputs.get("cashflow", []) if isinstance(r, CashFlow) and r.symbol == symbol]
    if "financials" in names:
        meta = _status(snapshot, [*income, *cash], "income", "cashflow")
        for key, rows in (("income", income), ("cashflow", cash)):
            if len(rows) < 2:
                meta["errors"].setdefault(key, "insufficient_history")
        result["financials"] = FinancialHistory(**meta, income=income, cashflow=cash)
    if "valuation" in names:
        result["valuation"] = _valuation(
            client, snapshot, inputs.get("balance"), income, cash, no_cache
        )
    if "consensus" in names:
        estimates = [r for r in inputs.get("estimates", []) if r.symbol == symbol][:8]
        raw_changes = inputs.get("rating_changes")
        changes = (
            [r for r in raw_changes if isinstance(r, RatingChange) and r.symbol == symbol]
            if isinstance(raw_changes, list)
            else []
        )
        result["consensus"] = _consensus(client, snapshot, estimates, changes, no_cache)
    if "ownership" in names:
        holders = sorted(
            (h for h in inputs.get("holders", []) if h.symbol == symbol),
            key=lambda h: h.shares,
            reverse=True,
        )[:5]
        activity = inputs.get("insiders")
        meta = _status(
            snapshot,
            holders,
            "holders",
            "insiders",
            extra=[("edgar", t.fetched_at) for t in activity.transactions] if activity else None,
        )
        if not holders:
            meta["errors"].setdefault("holders", "no_holders")
        if activity and (
            activity.failures
            or activity.amendments
            or not activity.scanned
            or activity.unpriced_transactions
        ):
            meta["errors"]["insiders"] = "incomplete_sample"
        result["ownership"] = Ownership(
            **meta,
            holders=holders,
            insider_accessions=activity.scanned if activity else [],
            insider_codes=activity.code_counts if activity else {},
            insider_net_usd=activity.net_usd if activity else None,
            distinct_owners=activity.distinct_owners if activity else None,
        )
    if "earnings" in names:
        reports = prints(inputs.get("reports", []), symbol, today)[:8]
        meta = _status(snapshot, reports, "reports")
        if not reports:
            meta["errors"].setdefault("reports", "no_actuals")
        result["earnings"] = Earnings(**meta, reports=reports)
    if "catalysts" in names:
        actions = [r for r in inputs.get("actions", []) if r.symbol == symbol]
        dividend = max(
            (r for r in actions if r.action_type == "dividend" and r.date <= today),
            key=lambda r: r.date,
            default=None,
        )
        upcoming = sorted((r for r in actions if r.date > today), key=lambda r: r.date)[:5]
        event = snapshot.next_earnings
        meta = _status(snapshot, [event, *actions], "next_earnings", "actions")
        if not event or event.report_date < today:
            meta["errors"].setdefault("next_earnings", "no_upcoming_date")
            event = None
        if "actions" not in meta["errors"] and not dividend:
            meta["errors"].setdefault("last_dividend", "not_observed")
        result["catalysts"] = Catalysts(
            **meta, next_earnings=event, last_dividend=dividend, upcoming_actions=upcoming
        )
    return result
