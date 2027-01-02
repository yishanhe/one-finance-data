"""Credit and debt cost: market borrowing cost vs accounting cost (R089).

Three kinds of evidence stay in separate fields and never substitute
for one another:

* **Market borrowing cost** — ICE BofA index option-adjusted spreads
  (OAS) and effective yields from FRED (IG/HY and rating buckets).
  These are index proxies, explicitly *not* issuer-specific: no
  keyless provider serves issuer bond yields, so
  ``issuer_market_yield_pct`` stays null unless the caller supplies
  bond trades/yields. Caller bond trades keep their trade date,
  maturity, coupon, price and yield; a spread over Treasuries is
  computed only against a same-tenor Treasury yield (caller-stated,
  or the nearest published tenor on/before the trade date with the
  tenor and date gaps disclosed).
* **Accounting cost** — interest expense over average debt from
  filed annual statements, with the debt basis (which balance-sheet
  fields were combined), period and currency stated per row. It is
  a backward-looking book cost, not a market yield.
* **Issuer ratings** — agency, rating and outlook exactly as stated,
  from cited EDGAR filings (8-K/10-K wording) and from caller rows
  preserved separately. Ratings from different agencies or scales
  are never merged or averaged; a change is described only against
  the prior row of the same agency and scale, and notch distance is
  not inferred across scales.

ICE BofA series are a copyrighted source (ICE Data Indices via
FRED): attribution rides along on every index row.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import Field, ValidationError, field_validator

from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import FinanceError, InvalidArgumentError
from onefinance.core.exhibits import document
from onefinance.core.models import FinanceModel, SecFiling, SecSubmissionsCoverage

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

Label = Annotated[str, Field(min_length=1)]
type Status = Literal["ok", "partial", "unavailable"]

# bucket -> (label, OAS code, effective-yield code). Verified live
# 2027-01-02 against fredgraph.csv (latest obs 2026-12-30).
BUCKETS: dict[str, tuple[str, str, str]] = {
    "AAA": ("ICE BofA AAA US Corporate Index", "BAMLC0A1CAAA", "BAMLC0A1CAAAEY"),
    "AA": ("ICE BofA AA US Corporate Index", "BAMLC0A2CAA", "BAMLC0A2CAAEY"),
    "A": ("ICE BofA A US Corporate Index", "BAMLC0A3CA", "BAMLC0A3CAEY"),
    "BBB": ("ICE BofA BBB US Corporate Index", "BAMLC0A4CBBB", "BAMLC0A4CBBBEY"),
    "IG": ("ICE BofA US Corporate Index", "BAMLC0A0CM", "BAMLC0A0CMEY"),
    "BB": ("ICE BofA BB US High Yield Index", "BAMLH0A1HYBB", "BAMLH0A1HYBBEY"),
    "B": ("ICE BofA B US High Yield Index", "BAMLH0A2HYB", "BAMLH0A2HYBEY"),
    "CCC": ("ICE BofA CCC & Lower US High Yield Index", "BAMLH0A3HYC", "BAMLH0A3HYCEY"),
    "HY": ("ICE BofA US High Yield Index", "BAMLH0A0HYM2", "BAMLH0A0HYM2EY"),
}
DEFAULT_BUCKETS = ("IG", "HY", "BBB", "BB")
ATTRIBUTION = "ICE Data Indices via FRED (ICE BofA indices); copyrighted source"
_TREASURY_TENORS: tuple[tuple[float, str], ...] = (
    (1.0, "year_1"),
    (2.0, "year_2"),
    (3.0, "year_3"),
    (5.0, "year_5"),
    (7.0, "year_7"),
    (10.0, "year_10"),
    (20.0, "year_20"),
    (30.0, "year_30"),
)
_WS = re.compile(r"\s+")


class CallerRating(FinanceModel):
    agency: Label
    rating: Label | None = None
    outlook: Label | None = None
    rating_date: date
    scale: Label | None = None  # e.g. long-term issuer, senior unsecured
    action: Label | None = None  # as stated: downgrade/upgrade/affirm/...
    source: Label
    definition: Label | None = None


class CallerBondTrade(FinanceModel):
    trade_date: date
    cusip: Label | None = None
    description: Label | None = None
    maturity_date: date | None = None
    coupon_pct: float | None = None
    price: float | None = None  # per 100 par, as stated by caller
    yield_pct: float | None = None
    treasury_yield_pct: float | None = None  # caller-stated benchmark
    treasury_tenor_years: float | None = None
    spread_bp_stated: float | None = None  # caller-stated, kept separate
    volume: float | None = None
    currency: Label = "USD"
    source: Label

    @field_validator("yield_pct", "treasury_yield_pct", "coupon_pct")
    @classmethod
    def _sane_pct(cls, value: float | None) -> float | None:
        if value is not None and not -5.0 <= value <= 100.0:
            raise ValueError("percent values must be between -5 and 100")
        return value


class CreditInputs(FinanceModel):
    ratings: list[CallerRating] = Field(default_factory=list)
    bond_trades: list[CallerBondTrade] = Field(default_factory=list)
    include_provider: bool = True


class IndexProxy(FinanceModel):
    bucket: str
    index_name: str
    issuer_specific: bool = False  # always False: an index, not the issuer
    oas_code: str
    yield_code: str
    as_of: date | None  # latest observation date used
    oas_pct: float | None
    oas_bp: float | None
    effective_yield_pct: float | None
    oas_change_30d_bp: float | None
    oas_change_90d_bp: float | None
    yield_change_30d_bp: float | None
    window_start: date | None
    window_observations: int
    oas_window_min_pct: float | None
    oas_window_max_pct: float | None
    license: str = "copyrighted_source"
    attribution: str = ATTRIBUTION
    issues: list[str] = Field(default_factory=list)


class BondTradeRow(FinanceModel):
    trade_date: date
    cusip: str | None
    description: str | None
    maturity_date: date | None
    tenor_years: float | None
    coupon_pct: float | None
    price: float | None
    yield_pct: float | None
    treasury_yield_pct: float | None
    treasury_tenor_years: float | None
    treasury_date: date | None
    treasury_basis: str | None  # caller_stated / published_nearest_tenor
    tenor_gap_years: float | None
    spread_bp_computed: float | None  # (yield - treasury) * 100
    spread_bp_stated: float | None
    spread_conflict: bool
    volume: float | None
    currency: str
    source: str
    issues: list[str] = Field(default_factory=list)


class MarketCost(FinanceModel):
    index_proxies: list[IndexProxy]
    matched_bucket: str | None  # from latest caller rating, proxy only
    matched_bucket_basis: str | None
    issuer_market_yield_pct: float | None  # caller trades only, latest
    issuer_market_yield_date: date | None
    issuer_market_yield_reason: str | None  # why null, when null
    bond_trades: list[BondTradeRow]


class AccountingCostRow(FinanceModel):
    fiscal_date: date
    fiscal_start: date | None
    period_days: int | None
    currency: str
    interest_expense: float | None
    interest_tag: str | None
    interest_source: str | None
    debt_end: float | None
    debt_prior_end: float | None
    debt_prior_date: date | None
    debt_basis: str | None
    average_debt: float | None
    accounting_cost_pct: float | None  # interest / average debt * 100
    cash_interest_paid_excluding_capitalized: float | None = None
    issues: list[str] = Field(default_factory=list)


class RatingEvent(FinanceModel):
    agency: str
    rating: str | None
    outlook: str | None
    action: str | None  # filing/caller wording, verbatim-ish
    scale: str | None
    rating_date: date | None  # stated action date, else filing date
    date_basis: str  # stated / filing_date / caller
    source_kind: Literal["filing", "caller"]
    accession: str | None = None
    form_type: str | None = None
    filing_date: date | None = None
    excerpt: str | None = None
    span_start: int | None = None
    span_end: int | None = None
    url: str | None = None
    source: str | None = None  # caller source label
    prior_rating_same_agency: str | None = None
    prior_outlook_same_agency: str | None = None
    change_vs_prior: str | None = None  # described, never notch-counted


class Coverage(FinanceModel):
    buckets_requested: list[str]
    buckets_returned: int
    filings_scanned: int
    documents_parsed: int
    documents_failed: int
    documents_skipped_bounded: int
    statement_rows: int
    caller_ratings: int
    caller_bond_trades: int
    excluded_after_as_of: int
    notes: list[str]


class CreditDebtCost(FinanceModel):
    symbol: str
    status: Status
    as_of: date | None
    market_cost: MarketCost
    accounting_cost: list[AccountingCostRow]  # newest first
    ratings_timeline: list[RatingEvent]  # newest first, per agency kept apart
    caller_ratings: list[CallerRating]  # preserved verbatim, separate
    coverage: Coverage
    limitations: list[str]
    errors: dict[str, str]
    submissions_coverage: SecSubmissionsCoverage | None
    fetched_at: datetime | None

    def metadata(self) -> dict[str, Any]:
        sources = []
        if self.market_cost.index_proxies:
            sources.append("fred")
        if self.accounting_cost or self.coverage.filings_scanned:
            sources.append("edgar")
        return dict(
            sources=sources,
            rows=len(self.market_cost.index_proxies)
            + len(self.accounting_cost)
            + len(self.ratings_timeline),
            data_quality="complete" if self.status == "ok" and not self.errors else "partial",
        )


def _flat(text: str) -> str:
    return _WS.sub(" ", text).strip()


def _series_stats(observations: list[tuple[date, float]], as_of: date) -> dict[str, Any]:
    """Latest value plus 30/90-day changes from dated observations."""
    rows = sorted((d, v) for d, v in observations if d <= as_of)
    if not rows:
        return {"latest_date": None, "latest": None, "count": 0}
    latest_date, latest = rows[-1]

    def change_bp(days: int) -> float | None:
        target = latest_date - timedelta(days=days)
        prior = [v for d, v in rows if d <= target and (target - d).days <= 10]
        if not prior:
            return None
        return round((latest - prior[-1]) * 100.0, 2)

    values = [v for _, v in rows]
    return {
        "latest_date": latest_date,
        "latest": latest,
        "count": len(rows),
        "window_start": rows[0][0],
        "min": min(values),
        "max": max(values),
        "change_30d_bp": change_bp(30),
        "change_90d_bp": change_bp(90),
    }


def _index_proxy(
    client: OneFinanceClient,
    bucket: str,
    *,
    start: date,
    end: date,
    no_cache: bool,
    errors: dict[str, str],
) -> IndexProxy:
    name, oas_code, yield_code = BUCKETS[bucket]
    issues: list[str] = []
    stats: dict[str, dict[str, Any]] = {}
    for kind, code in (("oas", oas_code), ("yield", yield_code)):
        try:
            series = client.get_macro_series(
                code, start=start, end=end, limit=1000, no_cache=no_cache
            )
            stats[kind] = _series_stats(
                [(o.period, o.value) for o in series.observations if o.value is not None],
                end,
            )
        except FinanceError as exc:
            errors[f"index:{bucket}:{kind}"] = exc.effective_code
            stats[kind] = {"latest_date": None, "latest": None, "count": 0}
            issues.append(f"{kind}_series_unavailable")
    oas, yld = stats["oas"], stats["yield"]
    if oas["latest"] is None:
        issues.append("no_oas_observation_in_window")
    if yld["latest"] is None:
        issues.append("no_effective_yield_observation_in_window")
    if (
        oas["latest_date"] is not None
        and yld["latest_date"] is not None
        and oas["latest_date"] != yld["latest_date"]
    ):
        issues.append("oas_and_yield_latest_dates_differ")
    return IndexProxy(
        bucket=bucket,
        index_name=name,
        oas_code=oas_code,
        yield_code=yield_code,
        as_of=oas["latest_date"] or yld["latest_date"],
        oas_pct=oas["latest"],
        oas_bp=round(oas["latest"] * 100.0, 2) if oas["latest"] is not None else None,
        effective_yield_pct=yld["latest"],
        oas_change_30d_bp=oas.get("change_30d_bp"),
        oas_change_90d_bp=oas.get("change_90d_bp"),
        yield_change_30d_bp=yld.get("change_30d_bp"),
        window_start=oas.get("window_start"),
        window_observations=oas["count"],
        oas_window_min_pct=oas.get("min"),
        oas_window_max_pct=oas.get("max"),
        issues=issues,
    )


def _debt_balance(row: Any) -> tuple[float | None, str | None, list[str]]:
    """Debt total from one balance-sheet row, basis stated, no overlap.

    ``LongTermDebt`` scope varies by filer: AAPL's tag reconciles to
    noncurrent plus current maturities (live 2027-01-02), while T
    tags a current-debt amount beside it with no noncurrent split,
    so inclusion cannot be verified there and is flagged instead of
    assumed. ShortTermBorrowings may already include commercial
    paper, so CP is added only when short-term borrowings are absent.
    """
    issues: list[str] = []
    total = getattr(row, "total_debt", None)
    if total is not None:
        return total, "total_debt", issues
    short_term = getattr(row, "short_term_borrowings", None)
    if short_term is None:
        parts = [
            v
            for v in (
                getattr(row, "commercial_paper", None),
                getattr(row, "other_short_term_borrowings", None),
            )
            if v is not None
        ]
        short_term = sum(parts) if parts else None
    noncurrent = getattr(row, "noncurrent_debt", None)
    maturities = getattr(row, "current_maturities", None)
    if noncurrent is not None and maturities is not None:
        base = noncurrent + maturities
        if short_term is not None:
            return (
                base + short_term,
                "noncurrent_plus_current_maturities_plus_short_term",
                issues,
            )
        issues.append("short_term_borrowings_untagged_may_be_excluded")
        return base, "noncurrent_plus_current_maturities", issues
    long_term = getattr(row, "long_term_debt", None)
    if long_term is not None:
        current_debt = getattr(row, "current_debt", None)
        if current_debt is not None and noncurrent is None:
            issues.append("long_term_debt_scope_vs_current_debt_unverified")
        if short_term is not None:
            return (
                long_term + short_term,
                "long_term_debt_as_tagged_plus_short_term",
                issues,
            )
        issues.append("short_term_borrowings_untagged_may_be_excluded")
        return long_term, "long_term_debt_as_tagged", issues
    return None, None, ["no_debt_balance_fields_tagged"]


def accounting_cost_rows(
    income_rows: list[Any],
    balance_rows: list[Any],
    cash_rows: list[Any],
    limit: int = 8,
) -> list[AccountingCostRow]:
    """Interest expense / average debt per annual period, bases explicit."""
    balances: dict[date, tuple[float | None, str | None, list[str], str]] = {}
    for row in balance_rows:
        value, basis, balance_issues = _debt_balance(row)
        balances[row.fiscal_date] = (value, basis, balance_issues, row.currency)
    cash_interest = {
        row.fiscal_date: row.cash_interest_paid_excluding_capitalized for row in cash_rows
    }
    output: list[AccountingCostRow] = []
    for row in sorted(income_rows, key=lambda r: r.fiscal_date, reverse=True)[:limit]:
        issues: list[str] = []
        end_value, end_basis, end_issues, end_currency = balances.get(
            row.fiscal_date, (None, None, ["no_balance_sheet_for_period_end"], row.currency)
        )
        issues.extend(end_issues)
        prior_date = prior_value = prior_basis = None
        candidates = [d for d in balances if 300 <= (row.fiscal_date - d).days <= 400]
        if candidates:
            prior_date = max(candidates)
            prior_value, prior_basis, _, prior_currency = balances[prior_date]
            if prior_currency != row.currency or end_currency != row.currency:
                issues.append("currency_mismatch_between_statements")
        else:
            issues.append("no_prior_year_debt_balance")
        if end_basis is not None and prior_basis is not None and end_basis != prior_basis:
            issues.append("debt_basis_changed_between_period_ends")
        average = None
        if (
            end_value is not None
            and prior_value is not None
            and end_basis == prior_basis
            and "currency_mismatch_between_statements" not in issues
        ):
            average = (end_value + prior_value) / 2.0
        interest = row.interest_expense
        if interest is None:
            issues.append("interest_expense_untagged")
        cost = None
        if interest is not None and average is not None:
            if average <= 0:
                issues.append("average_debt_not_positive")
            else:
                cost = round(interest / average * 100.0, 4)
                if interest < 0:
                    issues.append("interest_expense_negative_as_reported")
        citation = (row.citations or {}).get("interest_expense")
        output.append(
            AccountingCostRow(
                fiscal_date=row.fiscal_date,
                fiscal_start=row.fiscal_start,
                period_days=row.period_days,
                currency=row.currency,
                interest_expense=interest,
                interest_tag=citation.tag if citation else None,
                interest_source=row.source,
                debt_end=end_value,
                debt_prior_end=prior_value,
                debt_prior_date=prior_date,
                debt_basis=end_basis,
                average_debt=average,
                accounting_cost_pct=cost,
                cash_interest_paid_excluding_capitalized=cash_interest.get(row.fiscal_date),
                issues=issues,
            )
        )
    return output


_AGENCIES = (
    "Moody's Investors Service",
    "Moody's",
    "S&P Global Ratings",
    "S&P Global",
    "Fitch Ratings",
    "Fitch",
    "DBRS Morningstar",
    "DBRS",
    "Kroll Bond Rating Agency",
    "KBRA",
    "Egan-Jones Ratings",
)
_AGENCY_RE = re.compile(
    "(" + "|".join(re.escape(a) for a in _AGENCIES) + r")\b[^.]{0,320}",
    re.I,
)
_RATING_TOKEN = (
    r"(?:Aaa|Aa[123]|A[123]|Baa[123]|Ba[123]|B[123]|Caa[123]|Ca|C|"
    r"AAA|AA[+-]?|A[+-]?|BBB[+-]?|BB[+-]?|B[+-]?|CCC[+-]?|CC|D)"
)
_ACTION_RE = re.compile(
    r"\b(downgraded|upgraded|affirmed|assigned|placed[^.]{0,60}?(?:review|watch)|"
    r"revised[^.]{0,40}?outlook|changed[^.]{0,40}?outlook|withdrew|withdrawn)\b",
    re.I,
)
_RATING_TO_RE = re.compile(rf"\b(?:to|at)\s+['\"]?({_RATING_TOKEN})['\"]?\b", re.I)
_RATING_FROM_RE = re.compile(rf"\bfrom\s+['\"]?({_RATING_TOKEN})['\"]?\b", re.I)
_RATING_ADJACENT_RE = re.compile(
    rf"\b({_RATING_TOKEN})\s+(?:issuer credit rating|long[- ]term[^.]{{0,30}}?rating|"
    r"senior unsecured[^.]{0,30}?rating|corporate family rating|rating)\b"
    rf"|\brating of\s+['\"]?({_RATING_TOKEN})['\"]?\b",
    re.I,
)
_OUTLOOK_RE = re.compile(
    r"\b(?:outlook\s+(?:is\s+|was\s+)?|with\s+(?:a\s+)?)(stable|positive|negative|developing)\b"
    r"|\b(stable|positive|negative|developing)\s+outlook\b",
    re.I,
)
_SCALE_RE = re.compile(
    r"\b(long[- ]term (?:issuer|senior unsecured|debt|corporate)[^.]{0,40}?rating|"
    r"senior unsecured[^.]{0,30}?rating|issuer credit rating|corporate family rating|"
    r"short[- ]term[^.]{0,30}?rating)\b",
    re.I,
)


def parse_rating_mentions(filing: SecFiling, text: str) -> list[RatingEvent]:
    """Agency rating actions as worded in one filing; nulls stay null."""
    flat = _flat(text)
    events: list[RatingEvent] = []
    seen: set[tuple[str, int]] = set()
    for match in _AGENCY_RE.finditer(flat):
        window = match.group(0)
        lowered = window.lower()
        if "rating" not in lowered and "outlook" not in lowered:
            continue
        agency = match.group(1)
        # One event per agency per sentence-ish window start bucket.
        key = (agency.lower(), match.start() // 400)
        if key in seen:
            continue
        seen.add(key)
        action_match = _ACTION_RE.search(window)
        rating_match = _RATING_TO_RE.search(window) or _RATING_ADJACENT_RE.search(window)
        rating_value = None
        if rating_match:
            rating_value = next((g for g in rating_match.groups() if g is not None), None)
        outlook_match = _OUTLOOK_RE.search(window)
        scale_match = _SCALE_RE.search(window)
        lo = max(0, match.start() - 100)
        hi = min(len(flat), match.end() + 200)
        events.append(
            RatingEvent(
                agency=agency,
                rating=rating_value,
                outlook=(
                    (outlook_match.group(1) or outlook_match.group(2)).lower()
                    if outlook_match
                    else None
                ),
                action=action_match.group(1).lower() if action_match else None,
                scale=scale_match.group(1).lower() if scale_match else None,
                rating_date=filing.period_end or filing.filing_date,
                date_basis="filing_event_date" if filing.period_end else "filing_date",
                source_kind="filing",
                accession=filing.accession,
                form_type=filing.form_type,
                filing_date=filing.filing_date,
                excerpt=flat[lo:hi].strip(),
                span_start=lo,
                span_end=hi,
                url=filing.url,
            )
        )
    return events


def _bucket_for_rating(rating: str | None) -> str | None:
    if not rating:
        return None
    text = rating.strip().upper().rstrip("+-")
    for prefix in ("AAA", "AA", "BBB", "BB", "CCC", "A", "B"):
        if text.startswith(prefix):
            return prefix
    if text.startswith(("BAA",)):
        return "BBB"
    if text.startswith(("AA",)):
        return "AA"
    if text.startswith("BA"):
        return "BB"
    if text.startswith("CAA"):
        return "CCC"
    return None


def _bond_trade_rows(
    client: OneFinanceClient,
    trades: list[CallerBondTrade],
    *,
    no_cache: bool,
    errors: dict[str, str],
) -> list[BondTradeRow]:
    rows: list[BondTradeRow] = []
    treasury_cache: dict[date, Any] = {}
    for trade in sorted(trades, key=lambda t: t.trade_date, reverse=True):
        issues: list[str] = []
        tenor = None
        if trade.maturity_date is not None:
            tenor = round((trade.maturity_date - trade.trade_date).days / 365.25, 3)
            if tenor < 0:
                issues.append("maturity_before_trade_date")
                tenor = None
        treasury_yield = trade.treasury_yield_pct
        treasury_tenor = trade.treasury_tenor_years
        treasury_date = None
        basis = "caller_stated" if treasury_yield is not None else None
        if treasury_yield is None and trade.yield_pct is not None and tenor is not None:
            # Nearest published tenor on/before the trade date.
            try:
                if trade.trade_date not in treasury_cache:
                    rates = client.get_treasury_rates(
                        trade.trade_date - timedelta(days=10),
                        trade.trade_date,
                        no_cache=no_cache,
                    )
                    treasury_cache[trade.trade_date] = rates
                rates = treasury_cache[trade.trade_date]
                usable = [r for r in rates if r.date <= trade.trade_date]
                if usable:
                    rate = max(usable, key=lambda r: r.date)
                    if (trade.trade_date - rate.date).days <= 7:
                        years, field = min(_TREASURY_TENORS, key=lambda item: abs(item[0] - tenor))
                        value = getattr(rate, field)
                        if value is not None:
                            treasury_yield = value
                            treasury_tenor = years
                            treasury_date = rate.date
                            basis = "published_nearest_tenor"
                        else:
                            issues.append("treasury_tenor_yield_missing")
                    else:
                        issues.append("no_treasury_yield_within_7_days_before_trade")
                else:
                    issues.append("no_treasury_yield_on_or_before_trade")
            except FinanceError as exc:
                errors[f"treasury:{trade.trade_date.isoformat()}"] = exc.effective_code
                issues.append("treasury_fetch_failed")
        gap = None
        if tenor is not None and treasury_tenor is not None:
            gap = round(abs(tenor - treasury_tenor), 3)
            if gap > 1.5:
                issues.append("treasury_tenor_gap_over_1_5_years_spread_not_computed")
        spread = None
        if (
            trade.yield_pct is not None
            and treasury_yield is not None
            and (gap is None or gap <= 1.5)
        ):
            spread = round((trade.yield_pct - treasury_yield) * 100.0, 2)
        elif trade.yield_pct is None:
            issues.append("yield_not_supplied_spread_not_computed")
        conflict = bool(
            spread is not None
            and trade.spread_bp_stated is not None
            and abs(spread - trade.spread_bp_stated) > 5.0
        )
        if conflict:
            issues.append("stated_spread_differs_from_computed_by_over_5bp")
        rows.append(
            BondTradeRow(
                trade_date=trade.trade_date,
                cusip=trade.cusip,
                description=trade.description,
                maturity_date=trade.maturity_date,
                tenor_years=tenor,
                coupon_pct=trade.coupon_pct,
                price=trade.price,
                yield_pct=trade.yield_pct,
                treasury_yield_pct=treasury_yield,
                treasury_tenor_years=treasury_tenor,
                treasury_date=treasury_date,
                treasury_basis=basis,
                tenor_gap_years=gap,
                spread_bp_computed=spread,
                spread_bp_stated=trade.spread_bp_stated,
                spread_conflict=conflict,
                volume=trade.volume,
                currency=trade.currency,
                source=trade.source,
                issues=issues,
            )
        )
    return rows


def _describe_changes(events: list[RatingEvent]) -> list[RatingEvent]:
    """Annotate each event vs the prior same-agency, same-scale row."""
    ordered = sorted(
        events,
        key=lambda e: (e.rating_date or date.min, e.filing_date or date.min),
    )
    prior: dict[tuple[str, str | None], RatingEvent] = {}
    annotated: list[RatingEvent] = []
    for event in ordered:
        key = (event.agency.lower(), event.scale)
        previous = prior.get(key)
        update: dict[str, Any] = {}
        if previous is not None:
            update["prior_rating_same_agency"] = previous.rating
            update["prior_outlook_same_agency"] = previous.outlook
            parts = []
            if event.rating and previous.rating and event.rating != previous.rating:
                parts.append(f"rating {previous.rating} -> {event.rating}")
            if event.outlook and previous.outlook and event.outlook != previous.outlook:
                parts.append(f"outlook {previous.outlook} -> {event.outlook}")
            if parts:
                update["change_vs_prior"] = "; ".join(parts)
            elif event.rating and previous.rating:
                update["change_vs_prior"] = "rating unchanged vs prior same-agency row"
        annotated.append(event.model_copy(update=update) if update else event)
        prior[key] = event
    return sorted(
        annotated,
        key=lambda e: (e.rating_date or date.min, e.filing_date or date.min),
        reverse=True,
    )


def build_credit_debt_cost(
    client: OneFinanceClient,
    symbol: str,
    *,
    as_of: date | None = None,
    since: date | None = None,
    buckets: tuple[str, ...] = DEFAULT_BUCKETS,
    history_days: int = 365,
    max_documents: int = 12,
    max_archives: int = 8,
    inputs: dict[str, Any] | None = None,
    no_cache: bool = False,
) -> CreditDebtCost:
    symbol = normalize_symbol(symbol)
    for name, value, lo, hi in (
        ("history_days", history_days, 30, 3650),
        ("max_documents", max_documents, 0, 30),
        ("max_archives", max_archives, 0, 50),
    ):
        if isinstance(value, bool) or not lo <= value <= hi:
            raise InvalidArgumentError(f"Use {name} between {lo} and {hi}.")
    unknown = [b for b in buckets if b not in BUCKETS]
    if unknown or not buckets:
        raise InvalidArgumentError(
            f"Unknown index bucket(s): {', '.join(unknown) or 'none'}. "
            f"Use any of {', '.join(BUCKETS)}."
        )
    try:
        parsed = CreditInputs.model_validate(inputs or {})
    except ValidationError as exc:
        error = exc.errors(include_input=False, include_url=False)[0]
        path = ".".join(map(str, error["loc"])) or "inputs"
        raise InvalidArgumentError(f"Invalid {path}. {error['msg']}") from exc

    end = as_of or date.today()
    start = end - timedelta(days=history_days)
    errors: dict[str, str] = {}
    notes: list[str] = []
    excluded = 0

    proxies: list[IndexProxy] = []
    accounting: list[AccountingCostRow] = []
    filing_events: list[RatingEvent] = []
    filings: list[SecFiling] = []
    submissions_coverage = None
    documents_parsed = documents_failed = documents_skipped = 0
    statement_rows = 0
    fetched_at: datetime | None = None

    if parsed.include_provider:
        proxies = [
            _index_proxy(client, bucket, start=start, end=end, no_cache=no_cache, errors=errors)
            for bucket in buckets
        ]
        # Accounting cost from filed annual statements (EDGAR first).
        try:
            income = client.get_financials(
                symbol, "income", "annual", provider="edgar", no_cache=no_cache
            )
            balance = client.get_financials(
                symbol, "balance", "annual", provider="edgar", no_cache=no_cache
            )
            try:
                cash = client.get_financials(
                    symbol, "cashflow", "annual", provider="edgar", no_cache=no_cache
                )
            except FinanceError:
                cash = []
            if as_of is not None:
                kept = [r for r in income if r.filing_date is None or r.filing_date <= as_of]
                excluded += len(income) - len(kept)
                income = kept
            statement_rows = len(income)
            accounting = accounting_cost_rows(income, balance, cash)
            if income:
                fetched_at = max(r.fetched_at for r in income)
        except FinanceError as exc:
            errors["statements"] = exc.effective_code
        # Rating wording in bounded 8-K / 10-K documents.
        try:
            found = client.get_sec_filing_history(
                symbol,
                form="8-K,8-K/A,10-K,10-K/A",
                since=since or end - timedelta(days=1825),
                until=as_of,
                max_archives=max_archives,
                no_cache=no_cache,
            )
            filings = [f for f in found.filings if as_of is None or f.filing_date <= as_of]
            submissions_coverage = found.coverage
        except FinanceError as exc:
            errors["submissions"] = exc.effective_code
        filings.sort(key=lambda f: (f.filing_date, f.accession or ""), reverse=True)
        candidates = [f for f in filings if f.url]
        chosen = candidates[:max_documents]
        documents_skipped = len(candidates) - len(chosen)
        for filing in chosen:
            try:
                doc = document(client, filing, filing.url or "", no_cache)
                documents_parsed += 1
                filing_events.extend(parse_rating_mentions(filing, doc.text))
            except FinanceError as exc:
                documents_failed += 1
                errors[f"document:{filing.accession or filing.form_type}"] = exc.effective_code
        if documents_skipped:
            notes.append(
                f"{documents_skipped} filings were outside the "
                f"max_documents={max_documents} bound and were not searched "
                "for rating wording"
            )
    else:
        notes.append("include_provider is false; only caller rows were returned")

    caller_ratings = [r for r in parsed.ratings if as_of is None or r.rating_date <= as_of]
    excluded += len(parsed.ratings) - len(caller_ratings)
    caller_trades = [t for t in parsed.bond_trades if as_of is None or t.trade_date <= as_of]
    excluded += len(parsed.bond_trades) - len(caller_trades)
    trade_rows = _bond_trade_rows(client, caller_trades, no_cache=no_cache, errors=errors)

    timeline = _describe_changes(
        filing_events
        + [
            RatingEvent(
                agency=r.agency,
                rating=r.rating,
                outlook=r.outlook,
                action=r.action,
                scale=r.scale,
                rating_date=r.rating_date,
                date_basis="caller",
                source_kind="caller",
                source=r.source,
            )
            for r in caller_ratings
        ]
    )

    matched_bucket = matched_basis = None
    if caller_ratings:
        latest_caller = max(caller_ratings, key=lambda r: r.rating_date)
        matched_bucket = _bucket_for_rating(latest_caller.rating)
        if matched_bucket:
            matched_basis = (
                f"latest caller rating {latest_caller.rating} "
                f"({latest_caller.agency}, {latest_caller.rating_date}) maps to "
                f"the {matched_bucket} index bucket; proxy only, not an issuer yield"
            )
            if matched_bucket not in buckets:
                notes.append(
                    f"matched bucket {matched_bucket} was not in the requested "
                    "buckets; request it explicitly for its index proxy"
                )
    latest_trade = next((t for t in trade_rows if t.yield_pct is not None), None)
    market = MarketCost(
        index_proxies=proxies,
        matched_bucket=matched_bucket,
        matched_bucket_basis=matched_basis,
        issuer_market_yield_pct=latest_trade.yield_pct if latest_trade else None,
        issuer_market_yield_date=latest_trade.trade_date if latest_trade else None,
        issuer_market_yield_reason=(
            None
            if latest_trade
            else "no issuer bond yield source: index proxies are not "
            "issuer-specific and no caller bond trade with a yield was supplied"
        ),
        bond_trades=trade_rows,
    )
    status: Status = (
        "unavailable"
        if parsed.include_provider and not proxies and not accounting and not timeline
        else "partial"
        if errors or documents_skipped or any(p.issues for p in proxies)
        else "ok"
    )
    return CreditDebtCost(
        symbol=symbol,
        status=status,
        as_of=as_of,
        market_cost=market,
        accounting_cost=accounting,
        ratings_timeline=timeline,
        caller_ratings=caller_ratings,
        coverage=Coverage(
            buckets_requested=list(buckets),
            buckets_returned=len(proxies),
            filings_scanned=len(filings),
            documents_parsed=documents_parsed,
            documents_failed=documents_failed,
            documents_skipped_bounded=documents_skipped,
            statement_rows=statement_rows,
            caller_ratings=len(caller_ratings),
            caller_bond_trades=len(trade_rows),
            excluded_after_as_of=excluded,
            notes=notes,
        ),
        limitations=[
            "index OAS/effective yields are ICE BofA index proxies via "
            "FRED (copyrighted source, attributed), never issuer yields; "
            "OAS is option-adjusted and is not recomputed as yield minus "
            "a Treasury yield",
            "accounting cost is interest expense over average filed "
            "debt for the stated annual period and debt basis; it is a "
            "book cost and must not be substituted for market borrowing "
            "cost, or the reverse",
            "ratings keep each agency and scale separate with the "
            "filing/caller wording; absence of rating wording in the "
            "bounded documents is not evidence of no rating action",
            "caller bond trades and ratings are preserved as supplied "
            "and labeled caller; computed spreads state their Treasury "
            "tenor/date basis and gaps",
        ],
        errors=errors,
        submissions_coverage=submissions_coverage,
        fetched_at=fetched_at,
    )
