"""Leveraged buyout scenarios: tranches, sweeps, exit returns (R099).

Caller terms drive the model: entry EV (or entry multiple x
EBITDA), debt tranches (amount or leverage x EBITDA, cash rate,
mandatory amortisation, maturity, PIK), cash-flow assumptions
(EBITDA growth, or revenue/margin/capex/working-capital/tax build,
or a caller levered-FCF series), cash sweep, fees, rollover and
management equity, and exit year/multiple. Output is a year-by-year
debt schedule with interest coverage, DSCR and leverage, an exit
equity waterfall, sponsor IRR/MOIC, entry x exit multiple and
EBITDA-growth x exit sensitivities, and reconciliation of
sources=uses, debt roll-forward and cash. Cash going negative or a
maturity that cannot be repaid marks the scenario infeasible
(partial), never silently floored. An optional symbol supplies LTM
EBITDA when the caller omits it. No investment conclusion is made.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import Field, ValidationError

from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import FinanceError, InvalidArgumentError
from onefinance.core.models import CashFlow, FinanceModel, IncomeStatement

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

Label = Annotated[str, Field(min_length=1)]
type Status = Literal["ok", "partial", "unavailable"]


class TrancheInput(FinanceModel):
    name: Label
    amount: float | None = Field(default=None, gt=0)
    leverage_x: float | None = Field(default=None, gt=0)  # x entry EBITDA
    rate: float = Field(ge=0, le=1)  # cash interest
    pik_rate: float = Field(default=0.0, ge=0, le=1)
    amortization_pct: float = Field(default=0.0, ge=0, le=1)  # of original/yr
    maturity_years: int | None = Field(default=None, ge=1, le=30)


class LboInputs(FinanceModel):
    entry_enterprise_value: float | None = Field(default=None, gt=0)
    entry_multiple: float | None = Field(default=None, gt=0)
    entry_ebitda: float | None = Field(default=None, gt=0)
    entry_revenue: float | None = Field(default=None, gt=0)
    assumed_net_debt: float = 0.0  # EV -> equity purchase price bridge
    refinanced_debt: float = Field(default=0.0, ge=0)
    fees: float = Field(default=0.0, ge=0)
    cash_on_balance_sheet_used: float = Field(default=0.0, ge=0)
    beginning_cash: float = Field(default=0.0, ge=0)
    tranches: list[TrancheInput] = Field(default_factory=list, max_length=12)
    sponsor_equity: float | None = Field(default=None, ge=0)  # plug if omitted
    rollover_equity: float = Field(default=0.0, ge=0)
    management_equity_pct: float = Field(default=0.0, ge=0, lt=1)  # fully diluted
    hold_years: int = Field(default=5, ge=1, le=15)
    ebitda_growth: float | list[float] = 0.0  # scalar or per-year fractions
    revenue_growth: float | list[float] | None = None
    ebitda_margin: float | list[float] | None = None  # fraction(s) of revenue
    capex_pct_revenue: float = Field(default=0.0, ge=0, le=1)
    depreciation_pct_revenue: float = Field(default=0.0, ge=0, le=1)
    working_capital_pct_revenue: float = Field(default=0.0, ge=-1, le=1)
    tax_rate: float = Field(default=0.25, ge=0, lt=1)
    caller_fcf: list[float] = Field(default_factory=list, max_length=20)
    cash_sweep_pct: float = Field(default=1.0, ge=0, le=1)
    exit_multiple: float | None = Field(default=None, gt=0)
    exit_ebitda: float | None = Field(default=None, gt=0)
    sensitivity_entry_multiples: list[float] = Field(default_factory=list, max_length=9)
    sensitivity_exit_multiples: list[float] = Field(default_factory=list, max_length=9)
    sensitivity_ebitda_growth: list[float] = Field(default_factory=list, max_length=9)
    include_provider: bool = True
    illustrative: bool = False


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
    sponsor_equity_is_plug: bool


class TrancheYear(FinanceModel):
    name: str
    beginning_balance: float
    pik_accrual: float
    mandatory_repayment: float
    sweep_repayment: float
    maturity_repayment: float
    ending_balance: float


class YearRow(FinanceModel):
    year: int
    revenue: float | None
    ebitda: float | None
    cash_interest: float
    cash_taxes: float | None
    capex: float | None
    working_capital_change: float | None
    fcf_before_principal: float | None  # after interest/tax/capex/WC
    mandatory_repayment: float
    sweep_repayment: float
    total_debt_beginning: float
    total_debt_ending: float
    cash_beginning: float
    cash_ending: float
    interest_coverage: float | None  # EBITDA / cash interest
    dscr: float | None  # EBITDA / (cash interest + mandatory)
    leverage_x: float | None  # ending debt / EBITDA
    tranches: list[TrancheYear]
    feasible: bool
    notes: list[str]


class WaterfallRow(FinanceModel):
    holder: str
    entry_equity: float | None
    ownership_pct: float | None
    exit_proceeds: float | None
    moic: float | None
    irr: float | None


class ExitBlock(FinanceModel):
    exit_year: int
    exit_ebitda: float | None
    exit_multiple: float | None
    exit_enterprise_value: float | None
    debt_at_exit: float | None
    cash_at_exit: float | None
    net_debt_at_exit: float | None
    equity_value: float | None
    equity_shortfall: float | None  # >0 when EV < net debt (equity wiped)
    waterfall: list[WaterfallRow]
    sponsor_irr: float | None
    sponsor_moic: float | None
    total_equity_irr: float | None
    total_equity_moic: float | None
    missing: list[str]


class SensitivityCell(FinanceModel):
    entry_multiple: float | None
    exit_multiple: float | None
    ebitda_growth: float | None
    sponsor_irr: float | None
    sponsor_moic: float | None
    feasible: bool | None


class Reconciliation(FinanceModel):
    sources_equals_uses: bool | None
    debt_roll_forward_ok: bool
    cash_roll_forward_ok: bool
    feasible: bool
    notes: list[str]


class LboScenarios(FinanceModel):
    symbol: str | None
    status: Status
    entry_enterprise_value: float | None
    entry_ebitda: float | None
    entry_ebitda_basis: str
    entry_multiple: float | None
    equity_purchase_price: float | None
    total_entry_leverage_x: float | None
    sources_uses: SourcesUses
    schedule: list[YearRow]
    exit: ExitBlock
    sensitivity_entry_exit: list[SensitivityCell]
    sensitivity_growth_exit: list[SensitivityCell]
    reconciliation: Reconciliation
    assumptions: list[str]
    limitations: list[str]
    errors: dict[str, str]
    fetched_at: datetime | None

    def metadata(self) -> dict[str, Any]:
        return dict(
            sources=["caller"] + (["provider"] if self.symbol else []),
            rows=len(self.schedule),
            data_quality="complete" if self.status == "ok" and not self.errors else "partial",
        )


def _series(value: float | list[float] | None, years: int, default: float) -> list[float]:
    if value is None:
        return [default] * years
    if isinstance(value, list):
        if len(value) < years:
            raise InvalidArgumentError(f"per-year list has {len(value)} entries, need {years}.")
        return value[:years]
    return [value] * years


class _Model:
    def __init__(self, inp: LboInputs, entry_ebitda: float | None) -> None:
        self.inp = inp
        self.entry_ebitda = entry_ebitda

    def run(
        self,
        *,
        entry_ev: float | None = None,
        growth: float | None = None,
        exit_multiple: float | None = None,
    ) -> dict[str, Any]:
        inp = self.inp
        years = inp.hold_years
        ebitda0 = self.entry_ebitda
        if entry_ev is None:
            entry_ev = inp.entry_enterprise_value
            if entry_ev is None and inp.entry_multiple and ebitda0:
                entry_ev = inp.entry_multiple * ebitda0
        equity_pp = entry_ev - inp.assumed_net_debt if entry_ev is not None else None
        tranche_amounts: list[float] = []
        for tranche in inp.tranches:
            if tranche.amount is not None:
                tranche_amounts.append(tranche.amount)
            elif tranche.leverage_x is not None and ebitda0:
                tranche_amounts.append(tranche.leverage_x * ebitda0)
            else:
                tranche_amounts.append(0.0)
        total_debt0 = sum(tranche_amounts)
        total_uses = equity_pp + inp.refinanced_debt + inp.fees if equity_pp is not None else None
        plug = inp.sponsor_equity is None
        sponsor = inp.sponsor_equity
        if plug and total_uses is not None:
            sponsor = (
                total_uses - total_debt0 - inp.rollover_equity - inp.cash_on_balance_sheet_used
            )
        total_sources = (
            total_debt0 + inp.rollover_equity + inp.cash_on_balance_sheet_used + sponsor
            if sponsor is not None
            else None
        )

        # EBITDA / revenue paths.
        growths = _series(growth if growth is not None else inp.ebitda_growth, years, 0.0)
        revenues: list[float | None] = [None] * years
        ebitdas: list[float | None] = [None] * years
        if inp.revenue_growth is not None or inp.ebitda_margin is not None:
            if inp.entry_revenue is None:
                raise InvalidArgumentError(
                    "entry_revenue is required with revenue_growth/ebitda_margin."
                )
            rev_growth = _series(inp.revenue_growth, years, 0.0)
            margins = _series(
                inp.ebitda_margin,
                years,
                (ebitda0 / inp.entry_revenue) if ebitda0 else 0.0,
            )
            revenue = inp.entry_revenue
            for i in range(years):
                revenue *= 1 + rev_growth[i]
                revenues[i] = revenue
                ebitdas[i] = revenue * margins[i]
        elif ebitda0 is not None:
            ebitda = ebitda0
            for i in range(years):
                ebitda *= 1 + growths[i]
                ebitdas[i] = ebitda
                if inp.entry_revenue:
                    revenues[i] = inp.entry_revenue * (ebitda / ebitda0)

        balances = list(tranche_amounts)
        cash = inp.beginning_cash
        schedule: list[YearRow] = []
        feasible_all = True
        debt_roll_ok = cash_roll_ok = True
        for i in range(years):
            year = i + 1
            notes: list[str] = []
            beginning = list(balances)
            cash_interest = sum(balances[j] * inp.tranches[j].rate for j in range(len(balances)))
            pik = [balances[j] * inp.tranches[j].pik_rate for j in range(len(balances))]
            ebitda_y = ebitdas[i]
            revenue_y = revenues[i]
            taxes: float | None = None
            capex: float | None = None
            wc_change: float | None = None
            if inp.caller_fcf:
                if len(inp.caller_fcf) < years:
                    raise InvalidArgumentError("caller_fcf shorter than hold_years.")
                fcf = inp.caller_fcf[i]
            elif ebitda_y is not None:
                base_rev = revenue_y if revenue_y is not None else 0.0
                capex = inp.capex_pct_revenue * base_rev
                depreciation = inp.depreciation_pct_revenue * base_rev
                prev = revenues[i - 1] if i else None
                prev_rev = prev if prev is not None else (inp.entry_revenue or base_rev)
                wc_change = inp.working_capital_pct_revenue * (base_rev - prev_rev)
                taxable = ebitda_y - depreciation - cash_interest
                taxes = inp.tax_rate * max(taxable, 0.0)
                if taxable < 0:
                    notes.append(
                        "taxable income negative; cash taxes floored at 0, "
                        "no loss carryforward modelled"
                    )
                fcf = ebitda_y - capex - wc_change - taxes - cash_interest
            else:
                fcf = None

            # Mandatory amortisation (capped at balance incl. PIK), then
            # maturity repayment, then sweep in tranche order.
            available_balances = [balances[j] + pik[j] for j in range(len(balances))]
            mandatory = [
                min(available_balances[j], inp.tranches[j].amortization_pct * tranche_amounts[j])
                for j in range(len(balances))
            ]
            maturity_due = [
                available_balances[j] - mandatory[j]
                if inp.tranches[j].maturity_years == year
                else 0.0
                for j in range(len(balances))
            ]
            required = sum(mandatory) + sum(maturity_due)
            cash_begin = cash
            feasible = True
            if fcf is None:
                feasible = False
                notes.append("FCF unavailable (no EBITDA path or caller FCF)")
                fcf_value = 0.0
            else:
                fcf_value = fcf
            cash_after_required = cash_begin + fcf_value - required
            if cash_after_required < -1e-9:
                feasible = False
                notes.append(
                    "cash after mandatory/maturity repayment is negative; "
                    "scenario infeasible as stated"
                )
            sweep_pool = max(cash_after_required, 0.0) * inp.cash_sweep_pct
            sweep: list[float] = []
            for j in range(len(balances)):
                remaining = available_balances[j] - mandatory[j] - maturity_due[j]
                pay = min(remaining, sweep_pool)
                sweep.append(pay)
                sweep_pool -= pay
            balances = [
                available_balances[j] - mandatory[j] - maturity_due[j] - sweep[j]
                for j in range(len(balances))
            ]
            cash = cash_begin + fcf_value - required - sum(sweep)
            if cash < -1e-9:
                feasible = False
            feasible_all = feasible_all and feasible
            for j in range(len(balances)):
                expected = beginning[j] + pik[j] - mandatory[j] - maturity_due[j] - sweep[j]
                if abs(expected - balances[j]) > 1e-6 * max(1.0, abs(expected)):
                    debt_roll_ok = False
            if abs(cash - (cash_begin + fcf_value - required - sum(sweep))) > 1e-6:
                cash_roll_ok = False
            schedule.append(
                YearRow(
                    year=year,
                    revenue=revenue_y,
                    ebitda=ebitda_y,
                    cash_interest=cash_interest,
                    cash_taxes=taxes,
                    capex=capex,
                    working_capital_change=wc_change,
                    fcf_before_principal=fcf,
                    mandatory_repayment=sum(mandatory) + sum(maturity_due),
                    sweep_repayment=sum(sweep),
                    total_debt_beginning=sum(beginning),
                    total_debt_ending=sum(balances),
                    cash_beginning=cash_begin,
                    cash_ending=cash,
                    interest_coverage=(ebitda_y / cash_interest)
                    if ebitda_y is not None and cash_interest > 0
                    else None,
                    dscr=(ebitda_y / (cash_interest + sum(mandatory)))
                    if ebitda_y is not None and cash_interest + sum(mandatory) > 0
                    else None,
                    leverage_x=(sum(balances) / ebitda_y)
                    if ebitda_y is not None and ebitda_y > 0
                    else None,
                    tranches=[
                        TrancheYear(
                            name=inp.tranches[j].name,
                            beginning_balance=beginning[j],
                            pik_accrual=pik[j],
                            mandatory_repayment=mandatory[j],
                            sweep_repayment=sweep[j],
                            maturity_repayment=maturity_due[j],
                            ending_balance=balances[j],
                        )
                        for j in range(len(balances))
                    ],
                    feasible=feasible,
                    notes=notes,
                )
            )

        exit_mult = exit_multiple if exit_multiple is not None else inp.exit_multiple
        exit_ebitda = inp.exit_ebitda or (ebitdas[-1] if ebitdas else None)
        exit_ev = (
            exit_ebitda * exit_mult if exit_ebitda is not None and exit_mult is not None else None
        )
        debt_exit = sum(balances)
        net_debt_exit = debt_exit - cash
        equity_value = shortfall = None
        if exit_ev is not None:
            raw = exit_ev - net_debt_exit
            equity_value = max(raw, 0.0)
            shortfall = max(-raw, 0.0)
        return dict(
            entry_ev=entry_ev,
            equity_pp=equity_pp,
            tranche_amounts=tranche_amounts,
            total_debt0=total_debt0,
            total_uses=total_uses,
            total_sources=total_sources,
            sponsor=sponsor,
            plug=plug,
            schedule=schedule,
            feasible=feasible_all,
            debt_roll_ok=debt_roll_ok,
            cash_roll_ok=cash_roll_ok,
            exit_ebitda=exit_ebitda,
            exit_multiple=exit_mult,
            exit_ev=exit_ev,
            debt_exit=debt_exit,
            cash_exit=cash,
            net_debt_exit=net_debt_exit,
            equity_value=equity_value,
            shortfall=shortfall,
            ebitdas=ebitdas,
        )


def _returns(
    entry: float | None, exit_value: float | None, years: int
) -> tuple[float | None, float | None]:
    if entry is None or exit_value is None or entry <= 0:
        return None, None
    moic = exit_value / entry
    irr = moic ** (1 / years) - 1 if moic >= 0 else None
    return irr, moic


def _provider_ebitda(
    client: OneFinanceClient,
    symbol: str,
    no_cache: bool,
    errors: dict[str, str],
    stamp: list[datetime | None],
) -> tuple[float | None, str]:
    try:
        rows = client.get_financials(symbol, "income", "ltm", no_cache=no_cache)
        row = next((r for r in rows if isinstance(r, IncomeStatement)), None)
        if row is None:
            return None, "no LTM income row"
        stamp[0] = max(stamp[0], row.fetched_at) if stamp[0] else row.fetched_at
        if row.ebitda is not None:
            return row.ebitda, f"LTM EBITDA as reported to {row.fiscal_date} ({row.source})"
        if row.operating_income is not None:
            cf_rows = client.get_financials(symbol, "cashflow", "ltm", no_cache=no_cache)
            cash = next((r for r in cf_rows if isinstance(r, CashFlow)), None)
            dna = cash.depreciation_and_amortization if cash else None
            if dna is not None and cash is not None and cash.fiscal_date == row.fiscal_date:
                return (
                    row.operating_income + dna,
                    f"LTM operating income + D&A to {row.fiscal_date} ({row.source})",
                )
        return None, "LTM EBITDA not tagged and D&A unavailable"
    except FinanceError as exc:
        errors["provider_ebitda"] = exc.effective_code
        return None, "provider EBITDA unavailable"


def build_lbo_scenarios(
    client: OneFinanceClient,
    symbol: str | None = None,
    *,
    inputs: dict[str, Any] | None = None,
    no_cache: bool = False,
) -> LboScenarios:
    symbol = normalize_symbol(symbol) if symbol else None
    try:
        inp = LboInputs.model_validate(inputs or {})
    except ValidationError as exc:
        error = exc.errors(include_input=False, include_url=False)[0]
        path = ".".join(map(str, error["loc"])) or "inputs"
        raise InvalidArgumentError(f"Invalid {path}. {error['msg']}") from exc
    for tranche in inp.tranches:
        if (tranche.amount is None) == (tranche.leverage_x is None):
            raise InvalidArgumentError(
                f"tranche {tranche.name}: give exactly one of amount/leverage_x."
            )
    errors: dict[str, str] = {}
    stamp: list[datetime | None] = [None]
    ebitda = inp.entry_ebitda
    basis = "caller entry_ebitda" if ebitda is not None else "unavailable"
    if ebitda is None and symbol and inp.include_provider:
        ebitda, basis = _provider_ebitda(client, symbol, no_cache, errors, stamp)

    model = _Model(inp, ebitda)
    base = model.run()
    years = inp.hold_years

    def money(label: str, amount: float | None, total: float | None, basis_text: str) -> MoneyRow:
        return MoneyRow(
            label=label,
            amount=amount,
            pct_of_total=(amount / total) if amount is not None and total else None,
            basis=basis_text,
        )

    total_uses, total_sources = base["total_uses"], base["total_sources"]
    difference = (
        total_sources - total_uses if total_sources is not None and total_uses is not None else None
    )
    balanced = (
        abs(difference) < 1e-6 * max(1.0, total_uses)
        if difference is not None and total_uses is not None
        else None
    )
    uses = [
        money(
            "equity_purchase_price", base["equity_pp"], total_uses, "entry EV - assumed net debt"
        ),
        money("refinanced_debt", inp.refinanced_debt, total_uses, "caller input"),
        money("fees", inp.fees, total_uses, "caller input"),
    ]
    sources = [
        money(
            f"debt:{t.name}",
            amt,
            total_sources,
            "caller amount" if t.amount is not None else f"{t.leverage_x}x entry EBITDA",
        )
        for t, amt in zip(inp.tranches, base["tranche_amounts"], strict=True)
    ] + [
        money(
            "cash_on_balance_sheet_used",
            inp.cash_on_balance_sheet_used,
            total_sources,
            "caller input",
        ),
        money("rollover_equity", inp.rollover_equity, total_sources, "caller input"),
        money(
            "sponsor_equity",
            base["sponsor"],
            total_sources,
            "plug: uses - debt - rollover - balance-sheet cash" if base["plug"] else "caller input",
        ),
    ]

    # Exit waterfall: pro-rata entry equity, management dilutes fully.
    sponsor, rollover = base["sponsor"], inp.rollover_equity
    equity_value = base["equity_value"]
    mgmt_pct = inp.management_equity_pct
    invested = (sponsor or 0) + rollover
    waterfall: list[WaterfallRow] = []
    for holder, entry in [("sponsor", sponsor), ("rollover", rollover)]:
        share = (entry / invested) * (1 - mgmt_pct) if entry is not None and invested > 0 else None
        proceeds = equity_value * share if equity_value is not None and share is not None else None
        irr, moic = _returns(entry, proceeds, years)
        waterfall.append(
            WaterfallRow(
                holder=holder,
                entry_equity=entry,
                ownership_pct=share,
                exit_proceeds=proceeds,
                moic=moic,
                irr=irr,
            )
        )
    if mgmt_pct > 0:
        proceeds = equity_value * mgmt_pct if equity_value is not None else None
        waterfall.append(
            WaterfallRow(
                holder="management",
                entry_equity=None,
                ownership_pct=mgmt_pct,
                exit_proceeds=proceeds,
                moic=None,
                irr=None,
            )
        )
    sponsor_row = waterfall[0]
    total_irr, total_moic = _returns(
        invested if invested > 0 else None,
        equity_value * (1 - mgmt_pct) if equity_value is not None else None,
        years,
    )
    missing_exit: list[str] = []
    if base["exit_multiple"] is None:
        missing_exit.append("exit_multiple")
    if base["exit_ebitda"] is None:
        missing_exit.append("exit EBITDA (entry EBITDA path or exit_ebitda)")
    if sponsor is None:
        missing_exit.append("sponsor equity (entry EV needed for the plug)")
    if sponsor is not None and sponsor < 0:
        missing_exit.append("sponsor equity plug is negative: debt/rollover exceed uses")
    exit_block = ExitBlock(
        exit_year=years,
        exit_ebitda=base["exit_ebitda"],
        exit_multiple=base["exit_multiple"],
        exit_enterprise_value=base["exit_ev"],
        debt_at_exit=base["debt_exit"],
        cash_at_exit=base["cash_exit"],
        net_debt_at_exit=base["net_debt_exit"],
        equity_value=equity_value,
        equity_shortfall=base["shortfall"],
        waterfall=waterfall,
        sponsor_irr=sponsor_row.irr,
        sponsor_moic=sponsor_row.moic,
        total_equity_irr=total_irr,
        total_equity_moic=total_moic,
        missing=missing_exit,
    )

    def cell(run: dict[str, Any], **kw: float | None) -> SensitivityCell:
        sp = run["sponsor"]
        share = (
            (sp / (sp + rollover)) * (1 - mgmt_pct)
            if sp is not None and sp + rollover > 0
            else None
        )
        proceeds = (
            run["equity_value"] * share
            if run["equity_value"] is not None and share is not None
            else None
        )
        irr, moic = _returns(sp, proceeds, years)
        return SensitivityCell(sponsor_irr=irr, sponsor_moic=moic, feasible=run["feasible"], **kw)

    entry_mults = inp.sensitivity_entry_multiples or (
        [m for m in (8.0, 10.0, 12.0)] if ebitda else []
    )
    exit_mults = inp.sensitivity_exit_multiples or (
        [base["exit_multiple"]] if base["exit_multiple"] else []
    )
    grid: list[SensitivityCell] = []
    for entry_mult in entry_mults:
        for exit_mult in exit_mults:
            run = model.run(
                entry_ev=entry_mult * ebitda if ebitda else None, exit_multiple=exit_mult
            )
            grid.append(
                cell(run, entry_multiple=entry_mult, exit_multiple=exit_mult, ebitda_growth=None)
            )
    growth_grid: list[SensitivityCell] = []
    growths = inp.sensitivity_ebitda_growth or [0.0, 0.05, 0.10]
    for growth in growths:
        for exit_mult in exit_mults:
            run = model.run(growth=growth, exit_multiple=exit_mult)
            growth_grid.append(
                cell(run, entry_multiple=None, exit_multiple=exit_mult, ebitda_growth=growth)
            )

    recon_notes: list[str] = []
    if balanced is False:
        recon_notes.append(
            f"sources - uses = {difference:,.0f}; caller sponsor equity does "
            "not balance the structure"
        )
    if not base["feasible"]:
        recon_notes.append(
            "at least one year is infeasible (negative cash or "
            "unpayable maturity); schedule shows the shortfall"
        )
    if base["shortfall"]:
        recon_notes.append(
            "exit EV is below net debt; equity value floored at 0 with the shortfall stated"
        )
    reconciliation = Reconciliation(
        sources_equals_uses=balanced,
        debt_roll_forward_ok=base["debt_roll_ok"],
        cash_roll_forward_ok=base["cash_roll_ok"],
        feasible=base["feasible"],
        notes=recon_notes,
    )

    assumptions = [
        f"entry EV {base['entry_ev']:,.0f}" if base["entry_ev"] else "entry EV unavailable",
        f"entry EBITDA {ebitda:,.0f} ({basis})" if ebitda else f"entry EBITDA {basis}",
        f"assumed net debt {inp.assumed_net_debt:,.0f}, refinanced "
        f"{inp.refinanced_debt:,.0f}, fees {inp.fees:,.0f}, balance-sheet cash "
        f"used {inp.cash_on_balance_sheet_used:,.0f}",
        "tranches: "
        + (
            "; ".join(
                f"{t.name} {amt:,.0f} at {t.rate:.2%} cash"
                + (f" + {t.pik_rate:.2%} PIK" if t.pik_rate else "")
                + f", amortisation {t.amortization_pct:.1%}/yr of original"
                + (f", matures year {t.maturity_years}" if t.maturity_years else "")
                for t, amt in zip(inp.tranches, base["tranche_amounts"], strict=True)
            )
            or "none"
        ),
        f"cash sweep {inp.cash_sweep_pct:.0%} of cash after mandatory/maturity "
        "repayment, applied in tranche order; interest on beginning balances",
        (
            "caller levered FCF series (after interest/tax/capex/WC, before "
            "principal) drives repayment"
            if inp.caller_fcf
            else f"FCF build: EBITDA - capex {inp.capex_pct_revenue:.1%} of revenue "
            f"- WC change ({inp.working_capital_pct_revenue:.1%} of revenue change) "
            f"- cash taxes at {inp.tax_rate:.1%} on EBITDA - D&A "
            f"({inp.depreciation_pct_revenue:.1%} of revenue) - cash interest"
        ),
        f"hold {years} years, exit multiple {base['exit_multiple']}, "
        f"rollover {rollover:,.0f}, management {mgmt_pct:.1%} fully diluted, "
        "exit equity split pro-rata entry equity after management dilution",
    ]
    if inp.illustrative:
        assumptions.append("caller terms are ILLUSTRATIVE, not an actual transaction")
    limitations = [
        "arithmetic on stated assumptions only; no investment conclusion, "
        "and no view on entry price, growth realism or financing availability",
        "no dividends, add-on acquisitions, fees on exit, tax loss "
        "carryforwards, interest-rate hedging or covenant tests modelled",
        "coverage uses EBITDA over cash interest (and mandatory "
        "amortisation for DSCR); lender definitions may differ",
    ]
    if base["entry_ev"] is None or ebitda is None:
        status: Status = "unavailable" if base["entry_ev"] is None else "partial"
    elif (
        not base["feasible"]
        or balanced is not True
        or missing_exit
        or errors
        or (sponsor is not None and sponsor < 0)
    ):
        status = "partial"
    else:
        status = "ok"
    return LboScenarios(
        symbol=symbol,
        status=status,
        entry_enterprise_value=base["entry_ev"],
        entry_ebitda=ebitda,
        entry_ebitda_basis=basis,
        entry_multiple=(base["entry_ev"] / ebitda) if base["entry_ev"] and ebitda else None,
        equity_purchase_price=base["equity_pp"],
        total_entry_leverage_x=(base["total_debt0"] / ebitda) if ebitda else None,
        sources_uses=SourcesUses(
            uses=uses,
            sources=sources,
            total_uses=total_uses,
            total_sources=total_sources,
            difference=difference,
            balanced=balanced,
            sponsor_equity_is_plug=base["plug"],
        ),
        schedule=base["schedule"],
        exit=exit_block,
        sensitivity_entry_exit=grid,
        sensitivity_growth_exit=growth_grid,
        reconciliation=reconciliation,
        assumptions=assumptions,
        limitations=limitations,
        errors=errors,
        fetched_at=stamp[0],
    )
