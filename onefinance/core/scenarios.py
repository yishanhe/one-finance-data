"""Multiple-based price ranges and an exact sequential target bridge."""

from __future__ import annotations

from datetime import datetime
from math import isfinite
from typing import TYPE_CHECKING, Any

from pydantic import ConfigDict, ValidationError

from onefinance.core._symbols import normalize_symbol
from onefinance.core.comps import PeerStats
from onefinance.core.errors import InsufficientDataError, InvalidArgumentError
from onefinance.core.models import FinanceModel

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient


class Case(FinanceModel):
    model_config = ConfigDict(strict=True, allow_inf_nan=False)
    earnings: float
    shares: float
    net_debt: float = 0
    multiple: float | None = None


class Target(FinanceModel):
    inputs: Case
    multiple_source: str
    price: float
    change: float
    attribution: dict[str, float]


class Scenarios(FinanceModel):
    symbol: str
    metric: str
    reference: str
    targets: dict[str, Target]
    low: float
    high: float
    peer_stats: PeerStats | None
    sources: list[str]
    fetched_at: datetime | None
    bridge_order: tuple[str, ...] = ("earnings", "multiple", "net_debt", "shares")

    def metadata(self) -> dict[str, Any]:
        return dict(
            sources=self.sources,
            data_quality="partial"
            if self.peer_stats and (self.peer_stats.excluded or self.peer_stats.count < 2)
            else "complete",
            **({} if self.peer_stats else {"cache_status": "bypass"}),
        )


def build_scenarios(
    client: OneFinanceClient,
    symbol: str,
    *,
    cases: dict[str, dict[str, float]],
    metric: str,
    peers: list[str] | None,
    no_cache: bool,
) -> Scenarios:
    symbol = normalize_symbol(symbol)
    quartiles = {"bear": "p25", "base": "median", "bull": "p75"}
    if metric not in {"pe_ratio", "ev_to_ebitda"}:
        raise InvalidArgumentError("Choose pe_ratio or ev_to_ebitda.")
    if not isinstance(cases, dict) or set(cases) - {"prior"} != set(quartiles):
        raise InvalidArgumentError("Include bear, base and bull, with optional prior.")
    try:
        parsed = {k: Case.model_validate(v) for k, v in cases.items()}
    except ValidationError as exc:
        raise InvalidArgumentError(
            "Provide numeric earnings, shares, net_debt and multiple."
        ) from exc
    for name, c in parsed.items():
        if c.earnings <= 0 or c.shares <= 0 or (c.multiple is not None and c.multiple <= 0):
            raise InvalidArgumentError("Use positive earnings, shares and multiples.")
        if metric == "pe_ratio" and c.net_debt != 0:
            raise InvalidArgumentError("Net debt does not enter P/E.")
        if metric == "ev_to_ebitda" and "net_debt" not in c.model_fields_set:
            raise InvalidArgumentError("Supply net_debt for every EV/EBITDA case.")
        if (name == "prior" or not peers) and c.multiple is None:
            raise InvalidArgumentError("Supply a multiple or peers. Prior always needs a multiple.")
    stats = None
    sources = ["caller"]
    stamp = None
    if any(c.multiple is None for c in parsed.values()):
        pack = client.get_comps(symbol, peers, no_cache=no_cache)
        stats = pack.statistics.get(metric)
        if stats is None or not stats.count:
            raise InsufficientDataError("No compatible peer multiples.")
        sources += pack.sources
        stamp = pack.fetched_at
    resolved = {}
    for name, c in parsed.items():
        if c.multiple is None:
            m = getattr(stats, quartiles[name])
            if m is None or not isfinite(m) or m <= 0:
                raise InsufficientDataError("Missing positive peer quartile.")
            c = c.model_copy(update={"multiple": m})
        resolved[name] = c
    reference = "prior" if "prior" in parsed else "base"
    old = resolved[reference]
    assert old.multiple is not None
    start = (old.earnings * old.multiple - old.net_debt) / old.shares
    targets = {}
    for name, c in resolved.items():
        assert c.multiple is not None
        equity = c.earnings * c.multiple - c.net_debt
        price = equity / c.shares
        effects = dict(
            earnings=(c.earnings - old.earnings) * old.multiple / old.shares,
            multiple=c.earnings * (c.multiple - old.multiple) / old.shares,
            net_debt=(old.net_debt - c.net_debt) / old.shares,
            shares=price - equity / old.shares,
        )
        if not all(isfinite(v) for v in [price, price - start, *effects.values()]):
            raise InvalidArgumentError("Scenario values exceed the supported numeric range.")
        targets[name] = Target(
            inputs=c,
            multiple_source="caller" if parsed[name].multiple is not None else quartiles[name],
            price=price,
            change=price - start,
            attribution=effects,
        )
    prices = [targets[k].price for k in quartiles]
    return Scenarios(
        symbol=symbol,
        metric=metric,
        reference=reference,
        targets=targets,
        low=min(prices),
        high=max(prices),
        peer_stats=stats,
        sources=sources,
        fetched_at=stamp,
    )
