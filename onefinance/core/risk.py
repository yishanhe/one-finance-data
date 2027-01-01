"""First-order stress on caller-supplied position sensitivities in one currency."""

from __future__ import annotations

from math import fsum, isfinite
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import Field, ValidationError, model_validator

from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import Currency, FinanceModel
from onefinance.core.trade_plan import TradePlan, TradeReview, review_trade

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient

type Factor = Literal["equity_pct", "rates_bp", "fx_pct", "volatility_pp"]
type Number = Annotated[float, Field(strict=True, allow_inf_nan=False)]


class Position(FinanceModel):
    id: str = Field(min_length=1, max_length=100)
    sensitivities: dict[Factor, Number | None]


class Shock(FinanceModel):
    name: str = Field(min_length=1, max_length=100)
    changes: dict[Factor, Number] = Field(min_length=1)

    @model_validator(mode="after")
    def valid_returns(self) -> Shock:
        if any(self.changes.get(f, 0) < -100 for f in ("equity_pct", "fx_pct")):
            raise ValueError("Relative shocks cannot fall below -100%.")
        return self


class RiskInput(FinanceModel):
    currency: Currency
    positions: list[Position] = Field(default_factory=list, max_length=500)
    shocks: list[Shock] = Field(default_factory=list, max_length=50)
    trade: TradePlan | None = None

    @model_validator(mode="after")
    def unique(self) -> RiskInput:
        if self.trade and self.currency != "USD":
            raise ValueError("Use USD for an equity trade.")
        if not self.trade and not self.positions:
            raise ValueError("Supply positions or a trade.")
        if self.positions and not self.shocks:
            raise ValueError("Supply shocks for the positions.")
        if len({p.id for p in self.positions}) != len(self.positions):
            raise ValueError("Duplicate position ID.")
        if len({s.name for s in self.shocks}) != len(self.shocks):
            raise ValueError("Duplicate shock name.")
        return self


class Contribution(FinanceModel):
    id: str
    by_factor: dict[Factor, float | None]
    missing: list[Factor]
    known_pnl: float
    pnl: float | None


class Stress(FinanceModel):
    name: str
    changes: dict[Factor, float]
    contributions: list[Contribution]
    known_pnl: float
    pnl: float | None


class Impact(FinanceModel):
    fill: str
    shock: str
    equity_sensitivity: float
    trade_pnl: float
    combined_pnl: float | None


class RiskReport(FinanceModel):
    currency: str
    positions: list[Position]
    scenarios: list[Stress]
    assumptions: list[str]
    trade: TradeReview | None
    impact: list[Impact]

    def metadata(self) -> dict[str, Any]:
        market = self.trade.market if self.trade else None
        partial = any(s.pnl is None for s in self.scenarios) or (market and market.error)
        return dict(
            sources=["caller", market.source] if market and market.source else ["caller"],
            **({"cache_status": "bypass"} if not market else {}),
            data_quality="partial" if partial else "complete",
        )


def _sum(values: list[float]) -> float:
    try:
        result = fsum(values)
    except (OverflowError, ValueError) as exc:
        raise InvalidArgumentError("Stress exceeds the numeric range.") from exc
    if not isfinite(result):
        raise InvalidArgumentError("Stress exceeds the numeric range.")
    return result


def contribution(position: Position, changes: dict[Factor, float]) -> Contribution:
    amounts: dict[Factor, float | None] = {}
    for factor, shock in changes.items():
        sensitivity = position.sensitivities.get(factor)
        if shock == 0:
            amounts[factor] = 0.0
        else:
            amounts[factor] = None if sensitivity is None else sensitivity * shock
    missing = [key for key, value in amounts.items() if value is None]
    known = _sum([v for v in amounts.values() if v is not None])
    return Contribution(
        id=position.id,
        by_factor=amounts,
        missing=missing,
        known_pnl=known,
        pnl=None if missing else known,
    )


def stress(positions: list[Position], shock: Shock) -> Stress:
    rows = [contribution(p, shock.changes) for p in positions]
    known = _sum([r.known_pnl for r in rows])
    return Stress(
        name=shock.name,
        changes=shock.changes,
        contributions=rows,
        known_pnl=known,
        pnl=None if any(r.missing for r in rows) else known,
    )


def build_risk(client: OneFinanceClient, inputs: dict[str, Any], no_cache: bool) -> RiskReport:
    try:
        packet = RiskInput.model_validate(inputs)
    except ValidationError as exc:
        error = exc.errors(include_input=False, include_url=False)[0]
        path = ".".join(map(str, error["loc"])) or "inputs"
        raise InvalidArgumentError(f"Invalid {path}. {error['msg']}") from exc
    scenarios = [stress(packet.positions, s) for s in packet.shocks]
    trade = review_trade(client, packet.trade, no_cache) if packet.trade else None
    impact = []
    assumptions = []
    if scenarios:
        assumptions.extend(
            [
                "Signed position P&L in the supplied currency per +1 factor unit.",
                "Equity and FX use %, rates use bp and volatility uses percentage points.",
                "Simultaneous linear changes exclude convexity, interactions and trading costs.",
                "Missing sensitivities under nonzero shocks leave total P&L unknown.",
            ]
        )
    if trade:
        assumptions.extend(
            [
                "Whole shares use each capital fraction independently in input order.",
                "Cash is unused gross allocation. Short proceeds are excluded.",
                "Slippage acts against fixed quantities at entry and exit. Gap uses its own exit.",
                "Independent targets exit the entire fill. Fees, borrow and margin are excluded.",
                "Use the provider's current split basis. Daily ranges do not prove execution.",
            ]
        )
        if scenarios:
            assumptions.append(
                "Planned fills move with equity only. Other factors affect prior holdings."
            )
        for fill in trade.fills:
            sensitivity = trade.plan.sign * fill.notional / 100
            for scenario in scenarios:
                pnl = _sum([sensitivity * scenario.changes.get("equity_pct", 0)])
                impact.append(
                    Impact(
                        fill=fill.name,
                        shock=scenario.name,
                        equity_sensitivity=sensitivity,
                        trade_pnl=pnl,
                        combined_pnl=_sum([pnl, scenario.pnl])
                        if scenario.pnl is not None
                        else None,
                    )
                )
    return RiskReport(
        currency=packet.currency,
        positions=packet.positions,
        scenarios=scenarios,
        assumptions=assumptions,
        trade=trade,
        impact=impact,
    )
