"""Fund look-through: dated constituents, overlap and concentration.

Constituents come from the provider (Yahoo publishes only the largest
positions, usually the top 10, with no as-of date) or from the caller, who
can supply a dated full list. Partial holdings are never renormalized to
look complete: every fund reports its observed weight and the residual
``100 - observed`` as unobserved, overlap on the observed names is a lower
bound, and any normalized figure is labeled as normalized to the observed
weight. Sector weights prefer a fund-level breakdown (provider or caller);
when neither exists they are derived from constituent sectors, with the
unknown-sector weight kept explicit.
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime
from itertools import combinations
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import Field, ValidationError, field_validator, model_validator

from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import FinanceError, InvalidArgumentError
from onefinance.core.models import FinanceModel

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

type Weight = Annotated[float, Field(strict=True, allow_inf_nan=False, gt=0, le=100)]

# Observed weight within this distance of 100 counts as a full list.
_FULL_TOLERANCE = 0.5


def _sector_key(sector: str) -> str:
    """Merge ``Technology``, ``technology`` and ``communication services``."""
    return re.sub(r"[\s\-]+", "_", sector.strip().lower())


class ConstituentInput(FinanceModel):
    symbol: str | None = None
    name: str | None = Field(default=None, min_length=1, max_length=200)
    issuer: str | None = Field(default=None, min_length=1, max_length=200)
    sector: str | None = Field(default=None, min_length=1, max_length=100)
    weight_pct: Weight

    @field_validator("symbol")
    @classmethod
    def normalized(cls, value: str | None) -> str | None:
        return None if value is None else normalize_symbol(value)


class SectorWeightInput(FinanceModel):
    sector: str = Field(min_length=1, max_length=100)
    weight_pct: Annotated[float, Field(strict=True, allow_inf_nan=False, ge=0, le=100)]


class FundInput(FinanceModel):
    symbol: str
    # Portfolio weight in percent. Omit on every fund for equal weights.
    weight_pct: Weight | None = None
    # Caller constituents replace the provider list wholesale; they are
    # dated by constituents_as_of and sourced by constituents_source.
    constituents: list[ConstituentInput] | None = Field(default=None, max_length=5000)
    constituents_as_of: date | None = None
    constituents_source: str | None = Field(default=None, min_length=1, max_length=200)
    sector_weights: list[SectorWeightInput] | None = Field(default=None, max_length=100)
    sector_as_of: date | None = None

    @field_validator("symbol")
    @classmethod
    def normalized(cls, value: str) -> str:
        return normalize_symbol(value)


class DirectHoldingInput(FinanceModel):
    symbol: str | None = None
    name: str | None = Field(default=None, min_length=1, max_length=200)
    issuer: str | None = Field(default=None, min_length=1, max_length=200)
    sector: str | None = Field(default=None, min_length=1, max_length=100)
    weight_pct: Weight  # percent of the whole portfolio

    @field_validator("symbol")
    @classmethod
    def normalized(cls, value: str | None) -> str | None:
        return None if value is None else normalize_symbol(value)


class LookthroughInput(FinanceModel):
    funds: list[FundInput] = Field(min_length=1, max_length=25)
    direct_holdings: list[DirectHoldingInput] = Field(default_factory=list, max_length=1000)
    as_of: date | None = None  # reference date for constituent age/staleness
    stale_after_days: Annotated[int, Field(strict=True, ge=0, le=3650)] = 45
    top_n: Annotated[int, Field(strict=True, ge=1, le=500)] = 25

    @model_validator(mode="after")
    def consistent(self) -> LookthroughInput:
        symbols = [f.symbol for f in self.funds]
        if len(set(symbols)) != len(symbols):
            raise ValueError("Duplicate fund symbol; merge its weights first.")
        given = [f.weight_pct is not None for f in self.funds]
        if any(given) and not all(given):
            raise ValueError("Give weight_pct for every fund or for none (equal weights).")
        return self


class ConstituentRow(FinanceModel):
    symbol: str | None
    name: str | None
    issuer: str | None
    sector: str | None
    weight_pct: float  # within the fund
    portfolio_weight_pct: float  # fund weight times weight_pct / 100


class SectorRow(FinanceModel):
    sector: str
    weight_pct: float  # within the fund, or of the portfolio in the summary
    origin: Literal["provider", "caller", "constituents", "direct", "mixed"]


class FundResult(FinanceModel):
    symbol: str
    portfolio_weight_pct: float
    constituents_origin: Literal["provider", "caller", "none"]
    source: str | None
    as_of: date | None  # constituent date; null when the provider undates it
    fetched_at: datetime | None
    age_days: int | None
    stale: bool | None  # null when as_of is unknown
    constituent_count: int
    observed_weight_pct: float
    residual_weight_pct: float  # 100 - observed; unobserved, never spread out
    partial: bool
    constituents: list[ConstituentRow]
    sector_origin: Literal["provider", "caller", "constituents", "none"]
    sector_source: str | None
    sector_as_of: date | None
    sector_observed_weight_pct: float
    sector_residual_weight_pct: float
    sector_weights: list[SectorRow]
    issues: list[str]


class OverlapName(FinanceModel):
    symbol: str
    left_weight_pct: float
    right_weight_pct: float
    min_weight_pct: float


class Overlap(FinanceModel):
    left: str
    right: str
    common_count: int
    # Sum over common names of min(left, right) within-fund weights. With
    # partial holdings this is a lower bound on the true overlap.
    overlap_min_pct: float
    # Sum over common names of left + right, for the sum convention.
    overlap_sum_pct: float
    # overlap_min_pct renormalized to the smaller observed weight. Labeled
    # because partial holdings must not pass as complete.
    overlap_min_normalized_to_observed_pct: float | None
    left_observed_weight_pct: float
    right_observed_weight_pct: float
    partial: bool
    common: list[OverlapName]


class IssuerRow(FinanceModel):
    issuer: str
    symbols: list[str]
    portfolio_weight_pct: float
    share_of_observed_pct: float | None  # normalized to observed, labeled
    via_funds: dict[str, float]
    direct_weight_pct: float


class Concentration(FinanceModel):
    observed_portfolio_weight_pct: float
    unobserved_portfolio_weight_pct: float  # fund residuals + unallocated
    unallocated_weight_pct: float  # 100 - funds - direct; cash if positive
    issuer_count: int
    top_1_pct: float | None
    top_5_pct: float | None
    top_10_pct: float | None
    # Sum of squared issuer portfolio weights (percent scale). A lower
    # bound while any fund is partial.
    hhi_observed: float
    hhi_is_lower_bound: bool
    issuers: list[IssuerRow]


class SectorSummary(FinanceModel):
    sectors: list[SectorRow]  # portfolio weights, unknown sector excluded
    unknown_sector_weight_pct: float
    unobserved_weight_pct: float
    taxonomy_note: str


class LookthroughReport(FinanceModel):
    as_of: date
    stale_after_days: int
    portfolio_weight_total_pct: float
    funds: list[FundResult]
    overlaps: list[Overlap]
    concentration: Concentration
    sectors: SectorSummary
    assumptions: list[str]
    fetched_at: datetime

    def metadata(self) -> dict[str, Any]:
        partial = (
            any(f.partial or f.issues or f.stale is not False for f in self.funds)
            or self.concentration.unobserved_portfolio_weight_pct > _FULL_TOLERANCE
        )
        return dict(
            sources=sorted(
                {f.source for f in self.funds if f.source}
                | {f.sector_source for f in self.funds if f.sector_source}
            ),
            data_quality="partial" if partial else "complete",
        )


def _freshness(
    as_of: date | None, reference: date, stale_after_days: int
) -> tuple[int | None, bool | None]:
    if as_of is None:
        return None, None
    age = (reference - as_of).days
    return age, age > stale_after_days


def _fund_constituents(
    client: OneFinanceClient, fund: FundInput, portfolio_weight: float, no_cache: bool
) -> tuple[
    list[ConstituentRow],
    Literal["provider", "caller", "none"],
    str | None,
    date | None,
    datetime | None,
    list[str],
]:
    """(rows, origin, source, as_of, fetched_at, issues) for one fund."""
    issues: list[str] = []
    raw: list[tuple[str | None, str | None, str | None, str | None, float]] = []
    if fund.constituents is not None:
        origin: Literal["provider", "caller", "none"] = "caller"
        source, as_of, fetched = (
            fund.constituents_source or "caller",
            fund.constituents_as_of,
            None,
        )
        raw = [(c.symbol, c.name, c.issuer, c.sector, c.weight_pct) for c in fund.constituents]
        if as_of is None:
            issues.append("caller_constituents_undated")
    else:
        origin, as_of = "provider", None
        try:
            holdings = client.get_fund_holdings(fund.symbol, no_cache=no_cache)
        except FinanceError as exc:
            return [], "none", None, None, None, [f"holdings_unavailable:{exc.effective_code}"]
        if not holdings:
            return [], "none", None, None, None, ["holdings_empty"]
        source = holdings[0].source
        fetched = max(h.fetched_at for h in holdings)
        issues.append("provider_constituents_undated")
        for holding in holdings:
            if holding.weight_pct is None:
                issues.append(f"constituent_weight_unknown:{holding.symbol or holding.name}")
                continue
            raw.append((holding.symbol, holding.name, None, None, holding.weight_pct))

    # Merge duplicate symbols (share classes stay separate symbols; the
    # issuer aggregation below is where they combine).
    merged: dict[str, list[Any]] = {}
    entries: list[list[Any]] = []
    for symbol, name, issuer, sector, weight in raw:
        if symbol is not None and symbol in merged:
            merged[symbol][4] += weight
            issues.append(f"duplicate_constituent_merged:{symbol}")
            continue
        entry = [symbol, name, issuer, sector, weight]
        if symbol is not None:
            merged[symbol] = entry
        entries.append(entry)
    result = [
        ConstituentRow(
            symbol=symbol,
            name=name,
            issuer=issuer,
            sector=sector,
            weight_pct=weight,
            portfolio_weight_pct=portfolio_weight * weight / 100,
        )
        for symbol, name, issuer, sector, weight in entries
    ]
    result.sort(key=lambda r: -r.weight_pct)
    return result, origin, source, as_of, fetched, issues


def _fund_sectors(
    client: OneFinanceClient,
    fund: FundInput,
    constituents: list[ConstituentRow],
    no_cache: bool,
) -> tuple[
    list[SectorRow],
    Literal["provider", "caller", "constituents", "none"],
    str | None,
    date | None,
    list[str],
]:
    """(rows, origin, source, as_of, issues); fund-level breakdown preferred."""
    if fund.sector_weights is not None:
        rows = [
            SectorRow(sector=_sector_key(s.sector), weight_pct=s.weight_pct, origin="caller")
            for s in fund.sector_weights
        ]
        return rows, "caller", "caller", fund.sector_as_of, []
    issues: list[str] = []
    try:
        weights = client.get_fund_sector_weights(fund.symbol, no_cache=no_cache)
    except FinanceError as exc:
        weights = []
        issues.append(f"sector_weights_unavailable:{exc.effective_code}")
    if weights:
        rows = [
            SectorRow(sector=_sector_key(w.sector), weight_pct=w.weight_pct, origin="provider")
            for w in weights
            if w.weight_pct is not None
        ]
        return rows, "provider", weights[0].source, None, issues
    derived: dict[str, float] = {}
    for row in constituents:
        if row.sector:
            key = _sector_key(row.sector)
            derived[key] = derived.get(key, 0.0) + row.weight_pct
    if derived:
        rows = [
            SectorRow(sector=sector, weight_pct=weight, origin="constituents")
            for sector, weight in sorted(derived.items(), key=lambda kv: -kv[1])
        ]
        return rows, "constituents", None, None, issues
    return [], "none", None, None, issues


def build_lookthrough(
    client: OneFinanceClient, inputs: dict[str, Any], no_cache: bool
) -> LookthroughReport:
    try:
        packet = LookthroughInput.model_validate(inputs)
    except ValidationError as exc:
        error = exc.errors(include_input=False, include_url=False)[0]
        path = ".".join(map(str, error["loc"])) or "inputs"
        raise InvalidArgumentError(f"Invalid {path}. {error['msg']}") from exc

    now = datetime.now(UTC)
    reference = packet.as_of or now.date()
    equal = packet.funds[0].weight_pct is None
    fund_weights = {
        f.symbol: (100.0 / len(packet.funds) if equal else float(f.weight_pct or 0))
        for f in packet.funds
    }

    funds: list[FundResult] = []
    for fund in packet.funds:
        weight = fund_weights[fund.symbol]
        rows, origin, source, as_of, fetched, issues = _fund_constituents(
            client, fund, weight, no_cache
        )
        observed = sum(r.weight_pct for r in rows)
        if observed > 100 + _FULL_TOLERANCE:
            issues.append("constituent_weights_exceed_100")
        sector_rows, sector_origin, sector_source, sector_as_of, sector_issues = _fund_sectors(
            client, fund, rows, no_cache
        )
        sector_observed = sum(r.weight_pct for r in sector_rows)
        age, stale = _freshness(as_of, reference, packet.stale_after_days)
        if stale:
            issues.append("constituents_stale")
        funds.append(
            FundResult(
                symbol=fund.symbol,
                portfolio_weight_pct=weight,
                constituents_origin=origin,
                source=source,
                as_of=as_of,
                fetched_at=fetched,
                age_days=age,
                stale=stale,
                constituent_count=len(rows),
                observed_weight_pct=observed,
                residual_weight_pct=100 - observed,
                partial=observed < 100 - _FULL_TOLERANCE,
                constituents=rows,
                sector_origin=sector_origin,
                sector_source=sector_source,
                sector_as_of=sector_as_of,
                sector_observed_weight_pct=sector_observed,
                sector_residual_weight_pct=100 - sector_observed,
                sector_weights=sorted(sector_rows, key=lambda r: -r.weight_pct),
                issues=[*issues, *sector_issues],
            )
        )

    overlaps: list[Overlap] = []
    for left, right in combinations(funds, 2):
        left_by = {r.symbol: r.weight_pct for r in left.constituents if r.symbol}
        right_by = {r.symbol: r.weight_pct for r in right.constituents if r.symbol}
        common = [
            OverlapName(
                symbol=symbol,
                left_weight_pct=left_by[symbol],
                right_weight_pct=right_by[symbol],
                min_weight_pct=min(left_by[symbol], right_by[symbol]),
            )
            for symbol in sorted(left_by.keys() & right_by.keys())
        ]
        common.sort(key=lambda c: -c.min_weight_pct)
        overlap_min = sum(c.min_weight_pct for c in common)
        smaller_observed = min(left.observed_weight_pct, right.observed_weight_pct)
        overlaps.append(
            Overlap(
                left=left.symbol,
                right=right.symbol,
                common_count=len(common),
                overlap_min_pct=overlap_min,
                overlap_sum_pct=sum(c.left_weight_pct + c.right_weight_pct for c in common),
                overlap_min_normalized_to_observed_pct=(
                    100 * overlap_min / smaller_observed if smaller_observed > 0 else None
                ),
                left_observed_weight_pct=left.observed_weight_pct,
                right_observed_weight_pct=right.observed_weight_pct,
                partial=left.partial or right.partial,
                common=common,
            )
        )

    # Issuer aggregation across funds and direct holdings. The issuer key is
    # the caller issuer when given, else the symbol; symbol-less rows stay
    # in an explicit unknown bucket instead of being dropped.
    issuers: dict[str, dict[str, Any]] = {}

    def add_issuer(
        key: str,
        symbol: str | None,
        portfolio_weight: float,
        via: str | None,
    ) -> None:
        entry = issuers.setdefault(key, dict(symbols=set(), total=0.0, via={}, direct=0.0))
        if symbol:
            entry["symbols"].add(symbol)
        entry["total"] += portfolio_weight
        if via:
            entry["via"][via] = entry["via"].get(via, 0.0) + portfolio_weight
        else:
            entry["direct"] += portfolio_weight

    for result_fund in funds:
        for row in result_fund.constituents:
            key = row.issuer or row.symbol or "unknown_issuer"
            add_issuer(key, row.symbol, row.portfolio_weight_pct, result_fund.symbol)
    direct_total = 0.0
    for holding in packet.direct_holdings:
        direct_total += holding.weight_pct
        key = holding.issuer or holding.symbol or "unknown_issuer"
        add_issuer(key, holding.symbol, holding.weight_pct, None)

    funds_total = sum(fund_weights.values())
    unallocated = 100 - funds_total - direct_total
    observed_portfolio = sum(e["total"] for e in issuers.values())
    unobserved = (
        sum(f.portfolio_weight_pct * f.residual_weight_pct / 100 for f in funds) + unallocated
    )
    ranked = sorted(issuers.items(), key=lambda kv: -kv[1]["total"])
    issuer_rows = [
        IssuerRow(
            issuer=key,
            symbols=sorted(entry["symbols"]),
            portfolio_weight_pct=entry["total"],
            share_of_observed_pct=(
                100 * entry["total"] / observed_portfolio if observed_portfolio > 0 else None
            ),
            via_funds=entry["via"],
            direct_weight_pct=entry["direct"],
        )
        for key, entry in ranked[: packet.top_n]
    ]
    totals = [entry["total"] for _, entry in ranked]

    def top(k: int) -> float | None:
        return sum(totals[:k]) if totals else None

    concentration = Concentration(
        observed_portfolio_weight_pct=observed_portfolio,
        unobserved_portfolio_weight_pct=unobserved,
        unallocated_weight_pct=unallocated,
        issuer_count=len(ranked),
        top_1_pct=top(1),
        top_5_pct=top(5),
        top_10_pct=top(10),
        hhi_observed=sum(t * t for t in totals),
        hhi_is_lower_bound=any(f.partial for f in funds),
        issuers=issuer_rows,
    )

    sector_totals: dict[str, dict[str, Any]] = {}
    unknown_sector = 0.0
    sector_unobserved = unallocated
    for result_fund in funds:
        scale = result_fund.portfolio_weight_pct / 100
        if result_fund.sector_origin == "constituents":
            # Derived rows cover only known-sector constituents; the rest of
            # the observed weight is unknown-sector, the residual unobserved.
            known = sum(r.weight_pct for r in result_fund.sector_weights)
            unknown_sector += scale * max(result_fund.observed_weight_pct - known, 0.0)
            sector_unobserved += scale * result_fund.residual_weight_pct
        elif result_fund.sector_origin == "none":
            unknown_sector += scale * result_fund.observed_weight_pct
            sector_unobserved += scale * result_fund.residual_weight_pct
        else:
            sector_unobserved += scale * result_fund.sector_residual_weight_pct
        for srow in result_fund.sector_weights:
            entry = sector_totals.setdefault(srow.sector, dict(total=0.0, origins=set()))
            entry["total"] += scale * srow.weight_pct
            entry["origins"].add(srow.origin)
    for holding in packet.direct_holdings:
        if holding.sector:
            key = _sector_key(holding.sector)
            entry = sector_totals.setdefault(key, dict(total=0.0, origins=set()))
            entry["total"] += holding.weight_pct
            entry["origins"].add("direct")
        else:
            unknown_sector += holding.weight_pct
    sector_rows = [
        SectorRow(
            sector=sector,
            weight_pct=entry["total"],
            origin=next(iter(entry["origins"])) if len(entry["origins"]) == 1 else "mixed",
        )
        for sector, entry in sorted(sector_totals.items(), key=lambda kv: -kv[1]["total"])
    ]

    return LookthroughReport(
        as_of=reference,
        stale_after_days=packet.stale_after_days,
        portfolio_weight_total_pct=funds_total + direct_total,
        funds=funds,
        overlaps=overlaps,
        concentration=concentration,
        sectors=SectorSummary(
            sectors=sector_rows,
            unknown_sector_weight_pct=unknown_sector,
            unobserved_weight_pct=sector_unobserved,
            taxonomy_note=(
                "Sector labels are normalized to lowercase underscores and "
                "merged only when identical after normalization; provider "
                "taxonomy (Yahoo) and caller labels may still differ in "
                "meaning. Unknown-sector and unobserved weights are "
                "reported separately and never spread across sectors."
            ),
        ),
        assumptions=[
            "Provider constituents are the largest positions only (Yahoo: "
            "usually the top 10) with no as-of date, so freshness is "
            "unknown and holdings are partial; FMP ETF holdings need a "
            "paid plan. Caller constituents replace the provider list and "
            "carry their own as_of and source.",
            "Residual weight is 100 minus observed weight per fund. It is "
            "reported as unobserved and never renormalized away; figures "
            "normalized to the observed weight are labeled as such.",
            "Overlap min basis sums min(left, right) over common symbols; "
            "sum basis sums left + right. With partial holdings the min "
            "basis is a lower bound on true overlap.",
            "Issuer concentration aggregates look-through portfolio "
            "weights by caller issuer when given, else by symbol, plus "
            "direct holdings. Share classes combine only under a shared "
            "caller issuer. HHI is a lower bound while any fund is partial.",
            "Equal fund weights are assumed only when no fund gives "
            "weight_pct. Unallocated weight (100 minus funds minus direct) "
            "is cash or leverage as signed; it is not invested for you.",
        ],
        fetched_at=now,
    )
