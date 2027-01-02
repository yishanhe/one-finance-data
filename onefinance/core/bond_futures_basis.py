"""Bond futures basis, cheapest-to-deliver and implied repo (R093).

No licensed CME delivery-basket or conversion-factor feed is
connected, so the basket is caller-supplied: bond terms (priced by the
R090 bond engine), conversion factors with their source preserved —
never invented — or, only when the caller explicitly selects it, a
labelled formula approximation (clean price at a 6% semiannual yield
to maturity, per 100; not the official CME factor, which rounds
maturity to whole quarters and has its own accrued conventions).
The futures price is caller-supplied or fetched as a delayed
continuous quote (e.g. ZN=F via Yahoo, verified live 2027-01-02) with
timestamp and underlying contract stated; a continuous series rolls,
so it is not a single contract's settlement. Gross basis needs only
clean price, futures price and conversion factor. Net basis and the
implied repo rate are reported only when a repo rate is sourced
(caller per bond or basket-wide, source preserved): without one they
stay null with the reason, and cheapest-to-deliver falls back to a
provisional gross-basis ranking. Carry is coupon income to delivery
minus ACT/360 financing of the dirty price at the repo rate; coupons
received before delivery are not reinvested. The delivery option
(wildcard, timing, quality) is disclosed, not modelled, so net basis
is not an option-adjusted basis. Caller basket and history are not
sent to providers or written to the shared cache. No investment
conclusion is made.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import Field, ValidationError, model_validator

from onefinance.core.bond import BondTerms, build_bond_relative_value
from onefinance.core.errors import FinanceError, InvalidArgumentError
from onefinance.core.models import FinanceModel

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

Amount = Annotated[float, Field(allow_inf_nan=False)]
type Status = Literal["ok", "partial"]


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------


class BasketItem(FinanceModel):
    label: str = Field(min_length=1)
    bond: BondTerms
    conversion_factor: Amount | None = Field(default=None, gt=0, lt=10)
    conversion_factor_source: str | None = None
    cf_method: Literal["caller", "formula_approx_6pct"] = "caller"
    repo_rate_pct: Amount | None = Field(default=None, gt=-10, lt=100)
    repo_source: str | None = None


class HistoryRow(FinanceModel):
    delivery_date: date | None = None
    date: date
    futures_price: Amount = Field(gt=0)
    clean_prices: dict[str, Amount]
    contract_label: str | None = None
    repo_rate_pct: Amount | None = Field(default=None, gt=-10, lt=100)


class BondFuturesInputs(FinanceModel):
    contract_label: str | None = None
    futures_symbol: str | None = None
    futures_price: Amount | None = Field(default=None, gt=0)
    futures_price_source: str | None = None
    fetch_futures_price: bool = False
    valuation_date: date
    delivery_date: date
    basket: list[BasketItem] = Field(min_length=1)
    repo_rate_pct: Amount | None = Field(default=None, gt=-10, lt=100)
    repo_source: str | None = None
    history: list[HistoryRow] = []
    illustrative: bool = False

    @model_validator(mode="after")
    def _check(self) -> BondFuturesInputs:
        if self.delivery_date <= self.valuation_date:
            raise ValueError("delivery_date must follow valuation_date")
        labels = [item.label for item in self.basket]
        if len(labels) != len(set(labels)):
            raise ValueError("basket labels must be unique")
        if len(self.basket) > 100 or len(self.history) > 1000:
            raise ValueError("basket at most 100 bonds, history at most 1000 rows")
        if self.fetch_futures_price and not self.futures_symbol:
            raise ValueError("fetch_futures_price requires futures_symbol")
        return self


# ---------------------------------------------------------------------------
# Outputs
# ---------------------------------------------------------------------------


class FuturesInfo(FinanceModel):
    contract_label: str | None
    symbol: str | None
    price: float | None
    source: str | None
    timestamp: datetime | None
    underlying_contract: str | None
    contract_expiry: date | None
    note: str


class BasketRow(FinanceModel):
    label: str
    issuer: str | None
    coupon_rate_pct: float
    maturity_date: date
    clean_price: float
    accrued_interest: float
    dirty_price: float
    accrued_at_delivery: float | None
    coupons_to_delivery: float
    conversion_factor: float | None
    conversion_factor_source: str | None
    cf_method: str
    invoice_price_per_100: float | None
    gross_basis_per_100: float | None
    carry_per_100: float | None
    net_basis_per_100: float | None
    implied_repo_pct: float | None
    repo_rate_pct: float | None
    repo_source: str | None
    dv01_per_100: float
    hedge_ratio_per_100_face: float | None
    is_cheapest_to_deliver: bool
    missing: list[str]


class HistoryBondRow(FinanceModel):
    label: str
    gross_basis_per_100: float | None
    net_basis_per_100: float | None
    implied_repo_pct: float | None


class HistoryRowOut(FinanceModel):
    date: date
    contract_label: str | None
    futures_price: float
    cheapest_to_deliver: str | None
    ctd_basis: str | None
    bonds: list[HistoryBondRow]


class BasisHistorySummary(FinanceModel):
    rows: int
    ctd_switches: int
    contract_labels: list[str]
    gross_basis_range_per_100: dict[str, list[float]]
    note: str


class BondFuturesBasisReport(FinanceModel):
    status: Status
    futures: FuturesInfo
    valuation_date: date
    delivery_date: date
    days_to_delivery: int
    basket: list[BasketRow]
    cheapest_to_deliver: str | None
    ctd_basis: str | None
    futures_dv01_per_100_notional: float | None
    history: list[HistoryRowOut]
    history_summary: BasisHistorySummary | None
    illustrative: bool
    missing: list[str]
    disclosures: list[str]

    def metadata(self) -> dict[str, Any]:
        return dict(
            sources=sorted({s for s in (self.futures.source,) if s}),
            rows=len(self.basket),
            partial=self.status != "ok",
        )


# ---------------------------------------------------------------------------
# Pricing helpers
# ---------------------------------------------------------------------------


def _price_bond(terms: BondTerms, settlement: date, clean_price: float | None = None) -> Any:
    payload = terms.model_dump(mode="json")
    payload["settlement_date"] = settlement.isoformat()
    if clean_price is not None:
        payload["clean_price"] = clean_price
        payload["yield_pct"] = None
    return build_bond_relative_value(None, {"bond": payload, "include_benchmark": False})


def _conversion_factor(
    item: BasketItem, delivery: date
) -> tuple[float | None, str | None, str | None]:
    """(factor, source, missing reason). Never invented."""
    if item.conversion_factor is not None:
        return (
            item.conversion_factor,
            item.conversion_factor_source,
            (None if item.conversion_factor_source else "conversion_factor_source"),
        )
    if item.cf_method == "formula_approx_6pct":
        try:
            priced = _price_bond(
                item.bond.model_copy(update={"yield_pct": 6.0, "clean_price": None}),
                delivery,
            )
        except InvalidArgumentError:
            return None, None, "conversion_factor_formula_failed"
        return (
            priced.clean_price / 100,
            "formula_approx:clean_price_at_6pct_yield_per_100_not_cme_official",
            None,
        )
    return None, None, "conversion_factor"


def _basis(
    *,
    clean: float,
    accrued: float,
    accrued_delivery: float | None,
    coupons: float,
    futures_price: float | None,
    conversion_factor: float | None,
    repo_rate_pct: float | None,
    days: int,
) -> dict[str, float | None]:
    """Gross/net basis, carry, implied repo and invoice per 100 face."""
    out: dict[str, float | None] = {
        "gross": None,
        "carry": None,
        "net": None,
        "implied_repo": None,
        "invoice": None,
    }
    if futures_price is None or conversion_factor is None:
        return out
    gross = clean - futures_price * conversion_factor
    out["gross"] = gross
    if accrued_delivery is not None:
        out["invoice"] = futures_price * conversion_factor + accrued_delivery
    if repo_rate_pct is None or accrued_delivery is None or days <= 0:
        # Net basis and implied repo are reported only with a sourced
        # repo rate; gross basis above still stands.
        return out
    dirty = clean + accrued
    financing = dirty * repo_rate_pct / 100 * days / 360
    carry = coupons + accrued_delivery - accrued - financing
    out["carry"] = carry
    out["net"] = gross - carry
    proceeds = futures_price * conversion_factor + accrued_delivery + coupons
    out["implied_repo"] = (proceeds / dirty - 1) * 360 / days * 100
    return out


def _ctd(rows: list[tuple[str, float | None, float | None]]) -> tuple[str | None, str | None]:
    """(label, basis) from (label, gross, net); net preferred when complete."""
    if rows and all(net is not None for _l, _g, net in rows):
        return min(rows, key=lambda r: r[2] or 0.0)[0], "lowest_net_basis"
    gross_rows = [(label, gross) for label, gross, _n in rows if gross is not None]
    if gross_rows:
        return (
            min(gross_rows, key=lambda r: r[1] or 0.0)[0],
            "lowest_gross_basis_provisional_repo_missing",
        )
    return None, None


# ---------------------------------------------------------------------------
# Builder
# ---------------------------------------------------------------------------


def build_bond_futures_basis(
    client: OneFinanceClient | None,
    inputs: dict[str, Any] | None = None,
    *,
    no_cache: bool = False,
) -> BondFuturesBasisReport:
    try:
        parsed = BondFuturesInputs.model_validate(inputs or {})
    except ValidationError as exc:
        first = exc.errors()[0]
        raise InvalidArgumentError(f"Invalid bond-futures inputs: {first['msg']}") from exc

    missing: list[str] = []
    disclosures: list[str] = []
    days = (parsed.delivery_date - parsed.valuation_date).days

    # Futures price: caller first, else fetched delayed continuous quote.
    futures_price = parsed.futures_price
    futures_source = parsed.futures_price_source
    timestamp: datetime | None = None
    underlying: str | None = None
    expiry: date | None = None
    if futures_price is None and parsed.fetch_futures_price:
        if client is None:
            missing.append("futures_price:NO_CLIENT")
        else:
            try:
                quote = client.get_quote(parsed.futures_symbol or "", no_cache=no_cache)
                futures_price = quote.price
                futures_source = f"{quote.source}:{parsed.futures_symbol}"
                timestamp = quote.timestamp
                underlying = quote.underlying_contract
                expiry = quote.contract_expiry
            except FinanceError as exc:
                missing.append(f"futures_price:{exc.effective_code}")
    if futures_price is None:
        missing.append("futures_price")
    elif futures_source is None:
        missing.append("futures_price_source")
    futures = FuturesInfo(
        contract_label=parsed.contract_label,
        symbol=parsed.futures_symbol,
        price=futures_price,
        source=futures_source,
        timestamp=timestamp,
        underlying_contract=underlying,
        contract_expiry=expiry,
        note=(
            "Fetched price is a delayed continuous front-contract quote "
            "that rolls; it is not a single contract's exchange "
            "settlement. Caller price is used as supplied."
            if parsed.fetch_futures_price
            else "Caller-supplied futures price, used as supplied."
        ),
    )

    rows: list[BasketRow] = []
    for item in parsed.basket:
        item_missing: list[str] = []
        if item.bond.clean_price is None and item.bond.yield_pct is None:
            raise InvalidArgumentError(
                f"Basket bond {item.label!r} needs clean_price or yield_pct."
            )
        priced = _price_bond(item.bond, parsed.valuation_date)
        accrued_delivery: float | None = None
        coupons = 0.0
        if parsed.delivery_date < item.bond.maturity_date:
            at_delivery = _price_bond(
                item.bond, parsed.delivery_date, clean_price=priced.clean_price
            )
            accrued_delivery = at_delivery.accrued_interest
            coupons = sum(cf.coupon for cf in priced.cash_flows if cf.date <= parsed.delivery_date)
        else:
            item_missing.append("delivery_on_or_after_maturity")
        factor, factor_source, factor_missing = _conversion_factor(item, parsed.delivery_date)
        if factor_missing:
            item_missing.append(factor_missing)
        repo = item.repo_rate_pct if item.repo_rate_pct is not None else parsed.repo_rate_pct
        repo_source = item.repo_source or (
            parsed.repo_source if item.repo_rate_pct is None else None
        )
        if repo is None:
            item_missing.append("repo_rate:net_basis_and_implied_repo_unavailable")
        elif repo_source is None:
            item_missing.append("repo_source")
        basis = _basis(
            clean=priced.clean_price,
            accrued=priced.accrued_interest,
            accrued_delivery=accrued_delivery,
            coupons=coupons,
            futures_price=futures_price,
            conversion_factor=factor,
            repo_rate_pct=repo,
            days=days,
        )
        rows.append(
            BasketRow(
                label=item.label,
                issuer=item.bond.issuer,
                coupon_rate_pct=item.bond.coupon_rate_pct,
                maturity_date=item.bond.maturity_date,
                clean_price=priced.clean_price,
                accrued_interest=priced.accrued_interest,
                dirty_price=priced.dirty_price,
                accrued_at_delivery=(
                    round(accrued_delivery, 6) if accrued_delivery is not None else None
                ),
                coupons_to_delivery=round(coupons, 6),
                conversion_factor=round(factor, 8) if factor is not None else None,
                conversion_factor_source=factor_source,
                cf_method=item.cf_method if item.conversion_factor is None else "caller",
                invoice_price_per_100=(
                    round(basis["invoice"], 6) if basis["invoice"] is not None else None
                ),
                gross_basis_per_100=(
                    round(basis["gross"], 6) if basis["gross"] is not None else None
                ),
                carry_per_100=(round(basis["carry"], 6) if basis["carry"] is not None else None),
                net_basis_per_100=(round(basis["net"], 6) if basis["net"] is not None else None),
                implied_repo_pct=(
                    round(basis["implied_repo"], 6) if basis["implied_repo"] is not None else None
                ),
                repo_rate_pct=repo,
                repo_source=repo_source,
                dv01_per_100=priced.dv01_per_100,
                hedge_ratio_per_100_face=None,
                is_cheapest_to_deliver=False,
                missing=item_missing,
            )
        )
        missing.extend(f"{item.label}:{m}" for m in item_missing)

    ctd_label, ctd_basis = _ctd(
        [(r.label, r.gross_basis_per_100, r.net_basis_per_100) for r in rows]
    )
    if ctd_label is None:
        missing.append("cheapest_to_deliver")
    # Cross-check: highest implied repo should agree with lowest net.
    implied = [(r.label, r.implied_repo_pct) for r in rows if r.implied_repo_pct is not None]
    if implied and ctd_basis == "lowest_net_basis":
        best_implied = max(implied, key=lambda r: r[1] or 0.0)[0]
        if best_implied != ctd_label:
            disclosures.append(
                f"Lowest net basis ({ctd_label}) and highest implied repo "
                f"({best_implied}) disagree, usually because repo rates "
                "differ per bond; CTD follows lowest net basis."
            )
    futures_dv01: float | None = None
    ctd_row = next((r for r in rows if r.label == ctd_label), None)
    if ctd_row is not None and ctd_row.conversion_factor:
        futures_dv01 = ctd_row.dv01_per_100 / ctd_row.conversion_factor
        rows = [
            row.model_copy(
                update={
                    "hedge_ratio_per_100_face": round(row.dv01_per_100 / futures_dv01, 8),
                    "is_cheapest_to_deliver": row.label == ctd_label,
                }
            )
            for row in rows
        ]

    # Caller history: same basket/CFs, row futures and clean prices.
    history_out: list[HistoryRowOut] = []
    factors = {r.label: r.conversion_factor for r in rows}
    items_by_label = {item.label: item for item in parsed.basket}
    for row in sorted(parsed.history, key=lambda r: r.date):
        delivery = row.delivery_date or parsed.delivery_date
        row_days = (delivery - row.date).days
        bond_rows: list[HistoryBondRow] = []
        triples: list[tuple[str, float | None, float | None]] = []
        for label, clean in row.clean_prices.items():
            hist_item = items_by_label.get(label)
            if hist_item is None:
                missing.append(f"history_unknown_bond:{label}")
                continue
            accrued = accrued_delivery = None
            coupons = 0.0
            if row.date < hist_item.bond.maturity_date:
                priced = _price_bond(hist_item.bond, row.date, clean_price=clean)
                accrued = priced.accrued_interest
                coupons = sum(cf.coupon for cf in priced.cash_flows if cf.date <= delivery)
            if delivery < hist_item.bond.maturity_date:
                accrued_delivery = _price_bond(
                    hist_item.bond, delivery, clean_price=clean
                ).accrued_interest
            repo = row.repo_rate_pct
            if repo is None:
                repo = (
                    hist_item.repo_rate_pct
                    if hist_item.repo_rate_pct is not None
                    else parsed.repo_rate_pct
                )
            basis = _basis(
                clean=clean,
                accrued=accrued or 0.0,
                accrued_delivery=accrued_delivery,
                coupons=coupons,
                futures_price=row.futures_price,
                conversion_factor=factors.get(label),
                repo_rate_pct=repo if accrued is not None else None,
                days=row_days,
            )
            bond_rows.append(
                HistoryBondRow(
                    label=label,
                    gross_basis_per_100=(
                        round(basis["gross"], 6) if basis["gross"] is not None else None
                    ),
                    net_basis_per_100=(
                        round(basis["net"], 6) if basis["net"] is not None else None
                    ),
                    implied_repo_pct=(
                        round(basis["implied_repo"], 6)
                        if basis["implied_repo"] is not None
                        else None
                    ),
                )
            )
            triples.append((label, basis["gross"], basis["net"]))
        hist_ctd, hist_basis = _ctd(triples)
        history_out.append(
            HistoryRowOut(
                date=row.date,
                contract_label=row.contract_label,
                futures_price=row.futures_price,
                cheapest_to_deliver=hist_ctd,
                ctd_basis=hist_basis,
                bonds=bond_rows,
            )
        )
    history_summary: BasisHistorySummary | None = None
    if history_out:
        switches = sum(
            1
            for prev, cur in zip(history_out, history_out[1:], strict=False)
            if prev.cheapest_to_deliver != cur.cheapest_to_deliver
        )
        ranges: dict[str, list[float]] = {}
        for hist in history_out:
            for bond_row in hist.bonds:
                if bond_row.gross_basis_per_100 is not None:
                    ranges.setdefault(bond_row.label, []).append(bond_row.gross_basis_per_100)
        history_summary = BasisHistorySummary(
            rows=len(history_out),
            ctd_switches=switches,
            contract_labels=sorted({h.contract_label for h in history_out if h.contract_label}),
            gross_basis_range_per_100={
                label: [min(values), max(values)] for label, values in ranges.items()
            },
            note=(
                "Caller history with the current basket conversion factors "
                "held constant; across a contract roll the delivery basket "
                "and factors change, so basis levels are not directly "
                "comparable. Delivery option value is not modelled."
            ),
        )

    disclosures.extend(
        [
            "Gross basis = clean price - futures price x conversion factor, "
            "per 100 face. Carry = coupons to delivery + accrued at "
            "delivery - accrued now - dirty price x repo rate x days/360 "
            "(ACT/360 financing, coupons not reinvested); net basis = "
            "gross basis - carry. Implied repo solves dirty price grown "
            "at the implied rate to invoice price plus coupons.",
            "Cheapest-to-deliver is the lowest net basis when every bond "
            "has a sourced repo rate; otherwise a provisional lowest "
            "gross basis, labelled as such. Net basis and implied repo "
            "stay null without a sourced repo rate.",
            "Conversion factors are caller-supplied with source preserved "
            "or a labelled 6%-yield formula approximation; neither is "
            "the official CME factor. The delivery option (quality, "
            "timing, wildcard) is disclosed, not modelled, so net basis "
            "is not option-adjusted.",
            "Hedge ratio per 100 face = bond DV01 / futures DV01, with "
            "futures DV01 approximated as CTD DV01 / CTD conversion factor.",
        ]
    )
    if parsed.illustrative:
        disclosures.append(
            "illustrative=true: caller basket/prices are not an actual delivery basket."
        )

    return BondFuturesBasisReport(
        status="ok" if not missing else "partial",
        futures=futures,
        valuation_date=parsed.valuation_date,
        delivery_date=parsed.delivery_date,
        days_to_delivery=days,
        basket=rows,
        cheapest_to_deliver=ctd_label,
        ctd_basis=ctd_basis,
        futures_dv01_per_100_notional=(
            round(futures_dv01, 8) if futures_dv01 is not None else None
        ),
        history=history_out,
        history_summary=history_summary,
        illustrative=parsed.illustrative,
        missing=missing,
        disclosures=disclosures,
    )
