"""Issuer trends over regular EDGAR fiscal years and discrete quarters."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any

from onefinance.core._symbols import normalize_symbol
from onefinance.core.action_history import ActionHistory
from onefinance.core.allocation import AllocationPeriod, allocation_period
from onefinance.core.allocation_shares import action_history_window
from onefinance.core.borrowing_notes import BorrowingNoteResolver
from onefinance.core.earnings_quality import EarningsQuality, build_quality
from onefinance.core.errors import FinanceError, InsufficientDataError, InvalidArgumentError
from onefinance.core.models import BalanceSheet, CashFlow, FinanceModel, IncomeStatement
from onefinance.core.roic_debt import RoicDebtEvidence, resolve_roic_debt
from onefinance.core.units import Statement, unit_matches
from onefinance.providers.edgar import reuse_statement_documents

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient


class TrendPeriod(FinanceModel):
    fiscal_date: date
    fiscal_start: date
    period_kind: str
    currency: str
    comparisons: dict[str, date]
    metrics: dict[str, float | None]
    exclusions: dict[str, str]
    roic_debt: RoicDebtEvidence | None = None


class TrendHistory(FinanceModel):
    symbol: str
    periods: list[TrendPeriod]
    errors: dict[str, str]
    sources: list[str]
    fetched_at: datetime
    quality: EarningsQuality | None = None
    allocation: list[AllocationPeriod] | None = None

    def metadata(self) -> dict[str, Any]:
        partial = (
            self.errors
            or any(p.exclusions for p in self.periods)
            or (self.quality and self.quality.partial())
            or any(p.exclusions for p in self.allocation or [])
        )
        return dict(sources=self.sources, data_quality="partial" if partial else "complete")


def amount(row: Statement | None, key: str) -> float | None:
    if not row or not row.currency_confirmed:
        return None
    ref = row.citations.get(key)
    if not ref or ref.end != row.fiscal_date or not unit_matches(key, ref.unit, row.currency):
        return None
    if ref.start != row.fiscal_start and not isinstance(row, BalanceSheet):
        return None
    value = getattr(row, key, None)
    return value if isinstance(value, float) else None


def divide(n: float | None, d: float | None) -> float | None:
    return n / d if n is not None and d is not None and d > 0 else None


def effective_tax(fy: IncomeStatement) -> float | None:
    tax = divide(amount(fy, "income_tax_expense"), amount(fy, "pretax_income"))
    return tax if tax is not None and 0 <= tax <= 1 else None


def _capital(sheet: BalanceSheet | None, debt: float | None) -> tuple[float | None, float | None]:
    equity = amount(sheet, "total_equity")
    if (
        not sheet
        or equity is None
        or sheet.citations["total_equity"].source_field != "StockholdersEquity"
    ):
        return None, None
    cash = amount(sheet, "cash_and_equivalents")
    capital = (
        equity + debt - cash
        if cash is not None and debt is not None and min(cash, debt) >= 0
        else None
    )
    return equity, capital


def _average(a: float | None, b: float | None) -> float | None:
    return (a + b) / 2 if a is not None and b is not None and min(a, b) > 0 else None


def trend_period(
    rows: list[IncomeStatement],
    sheets: dict[date, BalanceSheet],
    flows: dict[date, CashFlow],
    note_resolver: BorrowingNoteResolver | None = None,
) -> TrendPeriod:
    now = rows[0]
    assert now.fiscal_start
    annual = now.period_kind == "annual"
    step = 1 if annual else 4
    metrics: dict[str, float | None] = {}
    dates = {}
    exclusions: dict[str, str] = {}

    def put(key: str, v: float | None) -> None:
        metrics[key] = v
        if v is None:
            lag = (
                3
                if key.endswith("_cagr_3y")
                else step + 1
                if key.endswith("_acceleration_pp")
                else 1
                if "_qoq" in key
                else step
                if "_yoy" in key
                else 0
            )
            exclusions[key] = (
                "insufficient_contiguous_periods"
                if lag >= len(chain)
                else "missing_or_incompatible_inputs_or_nonpositive_base"
            )

    # A missing quarter must never shift the YoY or acceleration reference.
    chain = [now]
    for prior in rows[1:]:
        if (
            not prior.fiscal_start
            or prior.fiscal_date + timedelta(days=1) != chain[-1].fiscal_start
            or prior.currency != now.currency
            or prior.symbol != now.symbol
            or prior.period_kind != now.period_kind
        ):
            break
        chain.append(prior)
        if len(chain) > max(3, step + 1):
            break

    def val(key: str, i: int = 0) -> float | None:
        return amount(chain[i], key) if i < len(chain) else None

    def growth(key: str, i: int, lag: int) -> float | None:
        ratio = divide(val(key, i), val(key, i + lag))
        return ratio - 1 if ratio is not None else None

    def margin(key: str, i: int) -> float | None:
        return divide(val(key, i), val("revenue", i))

    for label, offset in ({"yoy": 1, "cagr_3y": 3} if annual else {"qoq": 1, "yoy": 4}).items():
        if offset < len(chain):
            dates[label] = chain[offset].fiscal_date
    for key in ("revenue", "operating_income", "net_income_attributable"):
        yoy = growth(key, 0, step)
        prev = growth(key, 1, step)
        put(key + "_yoy", yoy)
        put(
            key + "_yoy_acceleration_pp",
            100 * (yoy - prev) if yoy is not None and prev is not None else None,
        )
        if annual:
            ratio = divide(val(key), val(key, 3))
            put(key + "_cagr_3y", ratio ** (1 / 3) - 1 if ratio and ratio > 0 else None)
        else:
            put(key + "_qoq", growth(key, 0, 1))
    for label, key in (
        ("gross", "gross_profit"),
        ("operating", "operating_income"),
        ("net", "net_income_attributable"),
    ):
        current = margin(key, 0)
        put(label + "_margin", current)
        for suffix, lag in [("yoy", step)] if annual else [("yoy", step), ("qoq", 1)]:
            previous = margin(key, lag)
            put(
                label + "_margin_" + suffix + "_bps",
                10000 * (current - previous)
                if current is not None and previous is not None
                else None,
            )
        a, b, x, y = val(key), val(key, step), val("revenue"), val("revenue", step)
        put(
            "incremental_" + label + "_margin_yoy",
            divide(a - b, x - y)
            if a is not None and b is not None and x is not None and y is not None and y > 0
            else None,
        )
    debt = None
    if annual:

        def sheet_at(d: date) -> BalanceSheet | None:
            s = sheets.get(d)
            return s if s and s.currency == now.currency and s.symbol == now.symbol else None

        first = now.fiscal_start - timedelta(days=1)
        debt = resolve_roic_debt(
            sheets.get(first),
            sheets.get(now.fiscal_date),
            fiscal_start=now.fiscal_start,
            fiscal_date=now.fiscal_date,
            symbol=now.symbol,
            currency=now.currency,
            note_resolver=note_resolver,
            check_leases=note_resolver is not None,
        )
        opening, begin = _capital(sheet_at(first), debt.opening.value)
        ending, end = _capital(sheet_at(now.fiscal_date), debt.closing.value)
        profit = val("net_income_attributable")
        put("roe", divide(profit, _average(opening, ending)))
        tax = effective_tax(now)
        op = val("operating_income")
        put(
            "roic",
            divide(
                op * (1 - tax) if op is not None and tax is not None else None, _average(begin, end)
            ),
        )
        if debt.exclusion:
            exclusions["roic"] = debt.exclusion
        cf = flows.get(now.fiscal_date)
        if cf and (
            cf.fiscal_start != now.fiscal_start
            or cf.currency != now.currency
            or cf.symbol != now.symbol
        ):
            cf = None
        put("cash_conversion", divide(amount(cf, "operating_cash_flow"), profit))
    return TrendPeriod(
        fiscal_date=now.fiscal_date,
        fiscal_start=now.fiscal_start,
        period_kind=now.period_kind,
        currency=now.currency,
        comparisons=dates,
        metrics=metrics,
        exclusions=exclusions,
        roic_debt=debt,
    )


def build_trends(
    client: OneFinanceClient,
    symbol: str,
    limit: int,
    no_cache: bool,
    quality: bool = False,
    allocation: bool = False,
    debt_notes: bool = False,
) -> TrendHistory:
    symbol = normalize_symbol(symbol)
    if not 1 <= limit <= 20:
        raise InvalidArgumentError("Choose 1–20 periods per frequency.")
    errors = {}

    def fetch(kind: str, period: str = "annual") -> list[Statement]:
        try:
            result = client.get_financials(
                symbol,
                kind,
                period,
                provider="edgar",
                no_cache=no_cache,
                vintages=allocation and kind == "balance",
            )
        except FinanceError as exc:
            errors[kind + "_" + period] = exc.effective_code
            return []
        return sorted(
            [r for r in result if r.symbol == symbol and r.source == "edgar"],
            key=lambda r: r.fiscal_date,
            reverse=True,
        )

    with reuse_statement_documents():
        annual = fetch("income")
        quarters = fetch("income", "discrete")
        sheets = {
            r.fiscal_date: r
            for r in fetch("balance")
            if isinstance(r, BalanceSheet) and r.period_kind == "instant"
        }
        flows = {
            r.fiscal_date: r
            for r in fetch("cashflow")
            if isinstance(r, CashFlow) and r.period_kind == "annual"
        }
        quarter_flows: list[CashFlow] = []
        if quality or allocation:
            # Fiscal year-end instant balances come from 10-Ks.
            sheets.update(
                {
                    r.fiscal_date: r
                    for r in fetch("balance", "quarterly")
                    if isinstance(r, BalanceSheet)
                    and r.period_kind == "instant"
                    and r.fiscal_date not in sheets
                }
            )
            quarter_flows = [
                r
                for r in fetch("cashflow", "discrete")
                if isinstance(r, CashFlow) and r.period_kind == "quarterly"
            ]
    # One resolver reads each cited filing once for adjacent fiscal years.
    note_resolver = BorrowingNoteResolver(client, symbol, no_cache=no_cache) if debt_notes else None
    periods: list[TrendPeriod] = []
    incomes: list[IncomeStatement] = []
    uses: list[AllocationPeriod] = []
    allocation_targets: list[tuple[TrendPeriod, IncomeStatement, CashFlow | None]] = []
    quarter_by_end = {r.fiscal_date: r for r in quarter_flows}
    for rows, kind in ((annual, "annual"), (quarters, "quarterly")):
        regular = [
            r
            for r in rows
            if isinstance(r, IncomeStatement) and r.period_kind == kind and r.fiscal_start
        ]
        if len(regular) < limit:
            errors.setdefault(kind, "INSUFFICIENT_HISTORY")
        incomes.extend(regular)
        for i, row in enumerate(regular[:limit]):
            t = trend_period(regular[i:], sheets, flows, note_resolver)
            periods.append(t)
            if allocation:
                cash = flows if kind == "annual" else quarter_by_end
                allocation_targets.append((t, row, cash.get(t.fiscal_date)))
    if not periods:
        raise InsufficientDataError("No regular EDGAR income periods.")
    action_history: ActionHistory | None = None
    action_error: str | None = None
    if allocation:
        window = action_history_window(symbol, periods, sheets)
        if window is not None:
            start_d, end_d = window
            try:
                action_history = client.get_action_history(
                    symbol, start_d.isoformat(), end_d.isoformat(), no_cache=no_cache
                )
            except FinanceError as exc:
                action_error = exc.effective_code
                errors["action_history"] = action_error
        uses = [
            allocation_period(
                t, row, cf, sheets, action_history=action_history, action_error=action_error
            )
            for t, row, cf in allocation_targets
        ]
    sources = sorted({"edgar", action_history.source}) if action_history is not None else ["edgar"]
    stamps = [
        r.fetched_at
        for r in [*annual, *quarters, *sheets.values(), *flows.values(), *quarter_flows]
    ]
    if action_history is not None and action_history.fetched_at is not None:
        stamps.append(action_history.fetched_at)
    return TrendHistory(
        symbol=symbol,
        periods=periods,
        errors=errors,
        sources=sources,
        fetched_at=min(stamps),
        quality=build_quality(
            periods,
            incomes,
            sheets,
            [*flows.values(), *quarter_flows],
            client=client,
            no_cache=no_cache,
        )
        if quality
        else None,
        allocation=uses if allocation else None,
    )
