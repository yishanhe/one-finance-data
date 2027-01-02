"""Merger analysis inputs: sources & uses, accretion, break-even (R098).

Buyer and target earnings are aligned on a stated basis (LTM from
filed statements by default, annual, or caller-supplied NTM /
overrides) with fiscal period ends compared explicitly; a gap over
45 days marks the result partial, never silently aligned. Caller
terms — premium or offer price, cash/stock/debt financing mix, debt
rate, fees, refinanced and assumed debt, tax rate, synergies with
phase-in, incremental amortisation — drive a balanced sources &
uses table, pro forma EPS accretion/dilution against buyer
standalone EPS, the break-even synergy that makes EPS neutral, and
premium x synergy / financing-mix sensitivities. Missing core
inputs stay null and partial; nothing is zero-filled except caller
defaults stated in assumptions. No deal recommendation is made.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import Field, ValidationError

from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import FinanceError, InvalidArgumentError
from onefinance.core.models import FinanceModel, IncomeStatement

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

Label = Annotated[str, Field(min_length=1)]
type Status = Literal["ok", "partial", "unavailable"]
type Basis = Literal["ltm", "annual", "ntm", "caller"]


class PartyOverride(FinanceModel):
    net_income: float | None = None
    diluted_shares: float | None = Field(default=None, gt=0)
    shares_outstanding: float | None = Field(default=None, gt=0)
    share_price: float | None = Field(default=None, gt=0)
    period_end: str | None = None  # ISO date the earnings cover to
    source: Label | None = None


class MixInput(FinanceModel):
    cash_pct: float = Field(default=0.0, ge=0, le=1)
    stock_pct: float = Field(default=1.0, ge=0, le=1)
    debt_pct: float = Field(default=0.0, ge=0, le=1)
    label: str | None = None


class MergerInputs(FinanceModel):
    basis: Basis = "ltm"
    buyer: PartyOverride = Field(default_factory=PartyOverride)
    target: PartyOverride = Field(default_factory=PartyOverride)
    premium: float | None = Field(default=None, gt=-1)  # fraction, 0.3 = 30%
    offer_price: float | None = Field(default=None, gt=0)
    unaffected_price: float | None = Field(default=None, gt=0)
    mix: MixInput = Field(default_factory=MixInput)
    debt_rate: float | None = Field(default=None, ge=0, le=1)
    cash_yield: float = Field(default=0.0, ge=0, le=1)  # foregone on cash used
    fees: float = Field(default=0.0, ge=0)
    refinanced_debt: float = Field(default=0.0, ge=0)
    assumed_debt: float = Field(default=0.0, ge=0)
    target_interest_saved: float = 0.0  # pre-tax, on refinanced debt
    tax_rate: float = Field(default=0.21, ge=0, lt=1)
    synergies: float = 0.0  # annual run-rate, pre-tax unless flag below
    synergies_after_tax: bool = False
    synergy_phase_in: list[float] = Field(default_factory=list, max_length=10)
    incremental_amortization: float = Field(default=0.0, ge=0)  # pre-tax/yr
    expense_fees_in_eps: bool = False
    sensitivity_premiums: list[float] = Field(default_factory=list, max_length=9)
    sensitivity_synergies: list[float] = Field(default_factory=list, max_length=9)
    sensitivity_mixes: list[MixInput] = Field(default_factory=list, max_length=9)
    include_provider: bool = True
    illustrative: bool = False  # caller terms are illustrative, not agreed


class PartyRow(FinanceModel):
    symbol: str
    name: str | None
    basis: str
    period_end: str | None
    fiscal_period: str | None
    net_income: float | None
    diluted_shares: float | None
    shares_outstanding: float | None
    share_price: float | None
    eps: float | None
    reported_eps_diluted: float | None
    sources: dict[str, str]
    missing: list[str]


class Alignment(FinanceModel):
    basis: str
    buyer_period_end: str | None
    target_period_end: str | None
    gap_days: int | None
    aligned: bool | None  # null when a period end is unknown
    note: str


class MoneyRow(FinanceModel):
    label: str
    amount: float | None
    pct_of_total: float | None
    basis: str


class SourcesUses(FinanceModel):
    uses: list[MoneyRow]
    sources: list[MoneyRow]
    total_uses: float | None
    total_sources: float | None
    difference: float | None
    balanced: bool | None


class ProForma(FinanceModel):
    offer_price: float | None
    unaffected_price: float | None
    premium: float | None
    equity_purchase_price: float | None
    exchange_ratio: float | None  # buyer shares per target share, stock part
    new_shares_issued: float | None
    pro_forma_shares: float | None
    target_holder_ownership_pct: float | None
    buyer_standalone_eps: float | None
    target_standalone_eps: float | None
    synergy_after_tax_year1: float | None
    synergy_after_tax_run_rate: float | None
    interest_after_tax: float | None
    foregone_cash_yield_after_tax: float | None
    amortization_after_tax: float | None
    pro_forma_net_income_year1: float | None
    pro_forma_net_income_run_rate: float | None
    pro_forma_eps_year1: float | None
    pro_forma_eps_run_rate: float | None
    accretion_pct_year1: float | None
    accretion_pct_run_rate: float | None
    break_even_synergy_pretax_run_rate: float | None
    break_even_synergy_after_tax_run_rate: float | None
    break_even_note: str
    missing: list[str]


class SensitivityCell(FinanceModel):
    premium: float | None
    synergies: float | None
    mix_label: str | None
    accretion_pct_run_rate: float | None
    pro_forma_eps_run_rate: float | None


class MergerAnalysis(FinanceModel):
    buyer_symbol: str
    target_symbol: str
    status: Status
    buyer: PartyRow
    target: PartyRow
    alignment: Alignment
    sources_uses: SourcesUses
    pro_forma: ProForma
    sensitivity_premium_synergy: list[SensitivityCell]
    sensitivity_mix: list[SensitivityCell]
    assumptions: list[str]
    limitations: list[str]
    errors: dict[str, str]
    fetched_at: datetime | None

    def metadata(self) -> dict[str, Any]:
        return dict(
            sources=sorted({s for row in (self.buyer, self.target) for s in row.sources.values()}),
            rows=2,
            data_quality="complete" if self.status == "ok" and not self.errors else "partial",
        )


def _check_mix(mix: MixInput, where: str) -> None:
    total = mix.cash_pct + mix.stock_pct + mix.debt_pct
    if abs(total - 1.0) > 1e-6:
        raise InvalidArgumentError(
            f"{where} cash_pct+stock_pct+debt_pct must sum to 1, got {total:.4f}."
        )


class _Calc:
    """One accretion calculation at given premium/synergy/mix."""

    def __init__(self, inp: MergerInputs, buyer: PartyRow, target: PartyRow) -> None:
        self.inp = inp
        self.buyer = buyer
        self.target = target

    def run(
        self,
        *,
        premium: float | None,
        offer: float | None,
        synergies: float,
        mix: MixInput,
    ) -> dict[str, float | None]:
        inp, b, t = self.inp, self.buyer, self.target
        out: dict[str, float | None] = dict.fromkeys(
            [
                "offer",
                "premium",
                "equity_pp",
                "new_shares",
                "pf_shares",
                "interest_at",
                "foregone_at",
                "amort_at",
                "synergy_at",
                "pf_ni",
                "pf_eps",
                "accretion",
                "be_pretax",
                "be_after_tax",
                "cash_src",
                "debt_src",
                "stock_src",
                "funded_base",
            ]
        )
        unaffected = inp.unaffected_price or t.share_price
        if offer is None and premium is not None and unaffected:
            offer = unaffected * (1 + premium)
        if offer is not None and unaffected:
            premium = offer / unaffected - 1
        out["offer"], out["premium"] = offer, premium
        t_shares = t.shares_outstanding or t.diluted_shares
        if offer is None or not t_shares:
            return out
        equity_pp = offer * t_shares
        out["equity_pp"] = equity_pp
        funded = equity_pp + inp.refinanced_debt + inp.fees
        out["funded_base"] = funded
        out["cash_src"] = mix.cash_pct * funded
        out["debt_src"] = mix.debt_pct * funded
        out["stock_src"] = mix.stock_pct * funded
        if mix.stock_pct > 0:
            if not b.share_price:
                return out
            out["new_shares"] = out["stock_src"] / b.share_price  # type: ignore[operator]
        else:
            out["new_shares"] = 0.0
        if b.diluted_shares is None or b.net_income is None or t.net_income is None:
            return out
        pf_shares = b.diluted_shares + (out["new_shares"] or 0.0)
        out["pf_shares"] = pf_shares
        tax = inp.tax_rate
        if mix.debt_pct > 0 and inp.debt_rate is None:
            return out  # interest unknown, never zero-filled
        interest_at = (out["debt_src"] or 0.0) * (inp.debt_rate or 0.0) * (1 - tax)
        foregone_at = (out["cash_src"] or 0.0) * inp.cash_yield * (1 - tax)
        amort_at = inp.incremental_amortization * (1 - tax)
        saved_at = inp.target_interest_saved * (1 - tax)
        fees_at = inp.fees * (1 - tax) if inp.expense_fees_in_eps else 0.0
        synergy_at = synergies if inp.synergies_after_tax else synergies * (1 - tax)
        base_ni = (
            b.net_income + t.net_income - interest_at - foregone_at - amort_at + saved_at - fees_at
        )
        pf_ni = base_ni + synergy_at
        buyer_eps = b.net_income / b.diluted_shares
        pf_eps = pf_ni / pf_shares if pf_shares else None
        out.update(
            interest_at=interest_at,
            foregone_at=foregone_at,
            amort_at=amort_at,
            synergy_at=synergy_at,
            pf_ni=pf_ni,
            pf_eps=pf_eps,
            accretion=(pf_eps / buyer_eps - 1) if pf_eps is not None and buyer_eps > 0 else None,
        )
        needed_at = buyer_eps * pf_shares - base_ni
        out["be_after_tax"] = needed_at
        out["be_pretax"] = needed_at if inp.synergies_after_tax else needed_at / (1 - tax)
        return out


def _party(
    client: OneFinanceClient,
    symbol: str,
    override: PartyOverride,
    basis: Basis,
    include: bool,
    no_cache: bool,
    errors: dict[str, str],
    stamp: list[datetime | None],
) -> PartyRow:
    sources: dict[str, str] = {}
    missing: list[str] = []
    name = period_end = fiscal_period = None
    net_income = diluted = outstanding = price = reported_eps = None
    if include:
        try:
            info = client.get_info(symbol, no_cache=no_cache)
            name = info.name
            if info.shares_outstanding:
                outstanding = float(info.shares_outstanding)
                sources["shares_outstanding"] = f"provider info ({info.source})"
            stamp[0] = max(stamp[0], info.fetched_at) if stamp[0] else info.fetched_at
        except FinanceError as exc:
            errors[f"{symbol}_info"] = exc.effective_code
        try:
            quote = client.get_quote(symbol, no_cache=no_cache)
            price = quote.price
            sources["share_price"] = f"provider quote ({quote.source})"
            stamp[0] = max(stamp[0], quote.fetched_at) if stamp[0] else quote.fetched_at
        except FinanceError as exc:
            errors[f"{symbol}_quote"] = exc.effective_code
        if basis in ("ltm", "annual"):
            try:
                rows = client.get_financials(symbol, "income", basis, no_cache=no_cache)
                row = next((r for r in rows if isinstance(r, IncomeStatement)), None)
                if row is not None:
                    net_income = (
                        row.net_income_attributable
                        if row.net_income_attributable is not None
                        else row.net_income_common
                        if row.net_income_common is not None
                        else row.net_income
                    )
                    diluted = row.weighted_avg_shares_diluted
                    reported_eps = row.eps_diluted
                    period_end = row.fiscal_date.isoformat()
                    fiscal_period = row.period
                    sources["net_income"] = f"{basis} filed income ({row.source})"
                    sources["diluted_shares"] = f"{basis} weighted average ({row.source})"
                    stamp[0] = max(stamp[0], row.fetched_at) if stamp[0] else row.fetched_at
            except FinanceError as exc:
                errors[f"{symbol}_income"] = exc.effective_code
    proxy_note = None
    if diluted is None and net_income is not None and reported_eps:
        diluted = net_income / reported_eps
        sources["diluted_shares"] = "derived: net income / reported diluted EPS"
    elif diluted is None and outstanding:
        diluted = outstanding
        sources["diluted_shares"] = "shares-outstanding proxy (diluted not tagged)"
        proxy_note = "diluted_shares (outstanding proxy used)"
    label = override.source or "caller override"
    for field, value in [
        ("net_income", override.net_income),
        ("diluted_shares", override.diluted_shares),
        ("shares_outstanding", override.shares_outstanding),
        ("share_price", override.share_price),
    ]:
        if value is not None:
            sources[field] = label
    if override.net_income is not None:
        net_income = override.net_income
    if override.diluted_shares is not None:
        diluted = override.diluted_shares
    if override.shares_outstanding is not None:
        outstanding = override.shares_outstanding
    if override.share_price is not None:
        price = override.share_price
    if override.period_end:
        period_end = override.period_end
        sources["period_end"] = label
    if basis == "ntm" and override.net_income is None:
        missing.append("NTM net income is caller-supplied; none given")
    for field, value in [
        ("net_income", net_income),
        ("diluted_shares", diluted),
        ("shares_outstanding", outstanding),
        ("share_price", price),
    ]:
        if value is None:
            missing.append(field)
    if proxy_note and override.diluted_shares is None:
        missing.append(proxy_note)
    eps = net_income / diluted if net_income is not None and diluted else None
    return PartyRow(
        symbol=symbol,
        name=name,
        basis=basis,
        period_end=period_end,
        fiscal_period=fiscal_period,
        net_income=net_income,
        diluted_shares=diluted,
        shares_outstanding=outstanding,
        share_price=price,
        eps=eps,
        reported_eps_diluted=reported_eps,
        sources=sources,
        missing=missing,
    )


def build_merger_analysis(
    client: OneFinanceClient,
    buyer_symbol: str,
    target_symbol: str,
    *,
    inputs: dict[str, Any] | None = None,
    no_cache: bool = False,
) -> MergerAnalysis:
    buyer_symbol = normalize_symbol(buyer_symbol)
    target_symbol = normalize_symbol(target_symbol)
    if buyer_symbol == target_symbol:
        raise InvalidArgumentError("Buyer and target must differ.")
    try:
        inp = MergerInputs.model_validate(inputs or {})
    except ValidationError as exc:
        error = exc.errors(include_input=False, include_url=False)[0]
        path = ".".join(map(str, error["loc"])) or "inputs"
        raise InvalidArgumentError(f"Invalid {path}. {error['msg']}") from exc
    _check_mix(inp.mix, "mix")
    for i, mix in enumerate(inp.sensitivity_mixes):
        _check_mix(mix, f"sensitivity_mixes[{i}]")
    for frac in inp.synergy_phase_in:
        if not 0 <= frac <= 2:
            raise InvalidArgumentError("synergy_phase_in entries must be within 0..2.")

    errors: dict[str, str] = {}
    stamp: list[datetime | None] = [None]
    buyer = _party(
        client, buyer_symbol, inp.buyer, inp.basis, inp.include_provider, no_cache, errors, stamp
    )
    target = _party(
        client, target_symbol, inp.target, inp.basis, inp.include_provider, no_cache, errors, stamp
    )

    # Period alignment.
    gap = aligned = None
    note = "period end unknown for at least one party; alignment unverified"
    if buyer.period_end and target.period_end:
        from datetime import date as _date

        try:
            gap = abs(
                (
                    _date.fromisoformat(buyer.period_end) - _date.fromisoformat(target.period_end)
                ).days
            )
            aligned = gap <= 45
            note = f"{inp.basis} period ends {gap} days apart; " + (
                "aligned within 45 days"
                if aligned
                else "not aligned (>45 days): earnings cover different windows"
            )
        except ValueError:
            note = "period end not an ISO date; alignment unverified"
    alignment = Alignment(
        basis=inp.basis,
        buyer_period_end=buyer.period_end,
        target_period_end=target.period_end,
        gap_days=gap,
        aligned=aligned,
        note=note,
    )

    calc = _Calc(inp, buyer, target)
    base = calc.run(
        premium=inp.premium, offer=inp.offer_price, synergies=inp.synergies, mix=inp.mix
    )
    phase1 = inp.synergy_phase_in[0] if inp.synergy_phase_in else 1.0
    year1 = calc.run(
        premium=inp.premium, offer=inp.offer_price, synergies=inp.synergies * phase1, mix=inp.mix
    )

    # Sources & uses (assumed debt grossed up on both sides).
    total_uses = total_sources = difference = balanced = None
    uses: list[MoneyRow] = []
    sources_rows: list[MoneyRow] = []
    if base["equity_pp"] is not None:
        total_uses = base["equity_pp"] + inp.refinanced_debt + inp.fees + inp.assumed_debt
        total_sources = (
            (base["cash_src"] or 0)
            + (base["debt_src"] or 0)
            + (base["stock_src"] or 0)
            + inp.assumed_debt
        )
        difference = total_sources - total_uses
        balanced = abs(difference) < 1e-6 * max(1.0, total_uses)

        def row(label: str, amount: float, basis: str) -> MoneyRow:
            return MoneyRow(
                label=label,
                amount=amount,
                pct_of_total=amount / total_uses if total_uses else None,
                basis=basis,
            )

        uses = [
            row(
                "equity_purchase_price",
                base["equity_pp"],
                "offer price x target shares outstanding",
            ),
            row("refinanced_debt", inp.refinanced_debt, "caller input"),
            row("fees", inp.fees, "caller input"),
            row(
                "assumed_debt_gross_up",
                inp.assumed_debt,
                "non-cash gross-up matching assumed debt source",
            ),
        ]
        sources_rows = [
            row(
                "cash_on_hand",
                base["cash_src"] or 0,
                f"{inp.mix.cash_pct:.1%} of funded uses (equity price + refinanced + fees)",
            ),
            row("new_debt", base["debt_src"] or 0, f"{inp.mix.debt_pct:.1%} of funded uses"),
            row("stock_issued", base["stock_src"] or 0, f"{inp.mix.stock_pct:.1%} of funded uses"),
            row("assumed_debt", inp.assumed_debt, "caller input, stays outstanding"),
        ]

    missing_pf: list[str] = []
    if base["offer"] is None:
        missing_pf.append("offer price (give premium + unaffected price, or offer_price)")
    if base["equity_pp"] is None and base["offer"] is not None:
        missing_pf.append("target shares outstanding")
    if inp.mix.stock_pct > 0 and not buyer.share_price:
        missing_pf.append("buyer share price for stock consideration")
    if inp.mix.debt_pct > 0 and inp.debt_rate is None:
        missing_pf.append("debt_rate for new-debt interest (not zero-filled)")
    if buyer.net_income is None or target.net_income is None:
        missing_pf.append("buyer/target net income on the stated basis")
    if buyer.diluted_shares is None:
        missing_pf.append("buyer diluted shares")

    be = base["be_pretax"]
    be_note = (
        "break-even synergy is the run-rate pre-tax synergy at which pro forma "
        "EPS equals buyer standalone EPS"
        + (
            "; negative means accretive even with zero synergies"
            if be is not None and be < 0
            else "; positive means that much synergy is required for EPS neutrality"
            if be is not None
            else "; unavailable while inputs are missing"
        )
    )
    t_shares = target.shares_outstanding or target.diluted_shares
    ownership = None
    if base["new_shares"] is not None and buyer.shares_outstanding:
        denom = buyer.shares_outstanding + base["new_shares"]
        ownership = base["new_shares"] / denom if denom else None
    pro_forma = ProForma(
        offer_price=base["offer"],
        unaffected_price=inp.unaffected_price or target.share_price,
        premium=base["premium"],
        equity_purchase_price=base["equity_pp"],
        exchange_ratio=(base["new_shares"] / t_shares)
        if base["new_shares"] is not None and t_shares
        else None,
        new_shares_issued=base["new_shares"],
        pro_forma_shares=base["pf_shares"],
        target_holder_ownership_pct=ownership,
        buyer_standalone_eps=buyer.eps,
        target_standalone_eps=target.eps,
        synergy_after_tax_year1=year1["synergy_at"],
        synergy_after_tax_run_rate=base["synergy_at"],
        interest_after_tax=base["interest_at"],
        foregone_cash_yield_after_tax=base["foregone_at"],
        amortization_after_tax=base["amort_at"],
        pro_forma_net_income_year1=year1["pf_ni"],
        pro_forma_net_income_run_rate=base["pf_ni"],
        pro_forma_eps_year1=year1["pf_eps"],
        pro_forma_eps_run_rate=base["pf_eps"],
        accretion_pct_year1=year1["accretion"],
        accretion_pct_run_rate=base["accretion"],
        break_even_synergy_pretax_run_rate=be,
        break_even_synergy_after_tax_run_rate=base["be_after_tax"],
        break_even_note=be_note,
        missing=missing_pf,
    )

    premiums = inp.sensitivity_premiums or (
        [p for p in (0.0, 0.2, 0.4) if base["premium"] is not None] or []
    )
    synergies_grid = inp.sensitivity_synergies or [0.0, inp.synergies, inp.synergies * 2]
    grid: list[SensitivityCell] = []
    for prem in premiums:
        for syn in synergies_grid:
            cell = calc.run(premium=prem, offer=None, synergies=syn, mix=inp.mix)
            grid.append(
                SensitivityCell(
                    premium=prem,
                    synergies=syn,
                    mix_label=None,
                    accretion_pct_run_rate=cell["accretion"],
                    pro_forma_eps_run_rate=cell["pf_eps"],
                )
            )
    mix_cells: list[SensitivityCell] = []
    for mix in inp.sensitivity_mixes:
        cell = calc.run(
            premium=inp.premium, offer=inp.offer_price, synergies=inp.synergies, mix=mix
        )
        mix_cells.append(
            SensitivityCell(
                premium=cell["premium"],
                synergies=inp.synergies,
                mix_label=mix.label
                or f"cash {mix.cash_pct:.0%}/stock {mix.stock_pct:.0%}/debt {mix.debt_pct:.0%}",
                accretion_pct_run_rate=cell["accretion"],
                pro_forma_eps_run_rate=cell["pf_eps"],
            )
        )

    assumptions = [
        f"earnings basis {inp.basis}; {alignment.note}",
        f"financing mix cash {inp.mix.cash_pct:.1%} / stock {inp.mix.stock_pct:.1%} "
        f"/ debt {inp.mix.debt_pct:.1%} of funded uses "
        "(equity purchase price + refinanced debt + fees)",
        f"tax rate {inp.tax_rate:.1%} applied to synergies, interest, foregone "
        "cash yield and amortisation",
        f"synergies {inp.synergies:,.0f} annual run-rate "
        f"({'after' if inp.synergies_after_tax else 'pre'}-tax), "
        f"phase-in {inp.synergy_phase_in or [1.0]} (year 1 fraction {phase1})",
        f"fees {inp.fees:,.0f} {'expensed in' if inp.expense_fees_in_eps else 'excluded from'} "
        "run-rate EPS; refinanced debt "
        f"{inp.refinanced_debt:,.0f}, assumed debt {inp.assumed_debt:,.0f}, "
        f"target interest saved {inp.target_interest_saved:,.0f} pre-tax",
        f"incremental amortisation {inp.incremental_amortization:,.0f}/yr pre-tax; "
        f"foregone cash yield {inp.cash_yield:.2%}",
        "standalone EPS = net income / diluted shares on the stated basis; "
        "accretion vs buyer standalone EPS only",
    ]
    if inp.debt_rate is not None:
        assumptions.append(f"new debt rate {inp.debt_rate:.2%} on the debt source")
    if inp.illustrative:
        assumptions.append("caller terms are ILLUSTRATIVE, not agreed deal terms")
    limitations = [
        "arithmetic on stated assumptions only; no recommendation for or "
        "against the deal, and no view on price fairness, synergies realism, "
        "financing availability, ratings, covenants or approvals",
        "purchase-price allocation, goodwill, fair-value step-ups, one-off "
        "integration costs and tax structuring are excluded unless caller "
        "inputs state them (amortisation/fees fields)",
        "share counts and prices are as sourced per party; options, RSUs, "
        "convertibles and collars are not modelled",
    ]
    if aligned is False:
        limitations.append("buyer/target period ends are not aligned; treat EPS as partial")
    if buyer.eps is not None and buyer.eps <= 0:
        limitations.append("buyer standalone EPS is nonpositive; accretion % is null")

    if base["pf_eps"] is None:
        status: Status = "unavailable" if base["equity_pp"] is None else "partial"
    elif aligned is not True or missing_pf or errors:
        status = "partial"
    else:
        status = "ok"
    return MergerAnalysis(
        buyer_symbol=buyer_symbol,
        target_symbol=target_symbol,
        status=status,
        buyer=buyer,
        target=target,
        alignment=alignment,
        sources_uses=SourcesUses(
            uses=uses,
            sources=sources_rows,
            total_uses=total_uses,
            total_sources=total_sources,
            difference=difference,
            balanced=balanced,
        ),
        pro_forma=pro_forma,
        sensitivity_premium_synergy=grid,
        sensitivity_mix=mix_cells,
        assumptions=assumptions,
        limitations=limitations,
        errors=errors,
        fetched_at=stamp[0],
    )
