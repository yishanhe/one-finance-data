"""Central registry for caller-supplied ``inputs`` packets.

Every ``OneFinanceClient.get_*`` method that takes an ``inputs`` dict parses
it through one pydantic model. Those models inherit
``extra="forbid"`` from :class:`~onefinance.core.models.FinanceModel`, so a
misspelled key is an error, never a silently dropped field. This module is
the single place that maps each such method (and its CLI command) to its
model, exports the model's JSON schema for ``ofclient capabilities`` and
MCP tool definitions, and formats validation failures so unknown keys are
named first in an ``INVALID_ARGUMENT`` error.

The one deliberate exception is the saved ``release-guidance`` envelope
accepted by ``get_guidance``: a caller may paste a whole saved CLI envelope
(``schema_version``/``command``/``data``/``metadata``), so that wrapper
tolerates extra envelope keys while its ``data`` payload stays strict.
"""

from __future__ import annotations

import importlib
from typing import Any

from pydantic import BaseModel, TypeAdapter, ValidationError

from onefinance.core.errors import InvalidArgumentError

# method -> (module, model class). ``get_consensus_sources`` takes a list of
# CallerEstimate rows; ``get_guidance`` also accepts the saved envelope.
INPUT_MODELS: dict[str, tuple[str, str]] = {
    "get_risk_scenarios": ("onefinance.core.risk", "RiskInput"),
    "get_portfolio_performance": ("onefinance.core.portfolio", "PortfolioInput"),
    "get_fund_lookthrough": ("onefinance.core.fund_lookthrough", "LookthroughInput"),
    "get_futures_reference": ("onefinance.core.futures", "FuturesInput"),
    "get_portfolio_allocation": ("onefinance.core.portfolio_allocation", "AllocationInput"),
    "get_earnings_review": ("onefinance.core.review", "Release"),
    "get_guidance": ("onefinance.core.guidance", "GuidanceInputs"),
    "get_sector_valuation": ("onefinance.core.sector_valuation", "SectorValuationInputs"),
    "get_sum_of_parts": ("onefinance.core.sotp", "SotpInputs"),
    "get_transcript_evidence": ("onefinance.core.transcript", "TranscriptInputs"),
    "get_analyst_sentiment_changes": ("onefinance.core.analyst_sentiment", "SentimentInputs"),
    "get_peer_read_through": ("onefinance.core.peer_readthrough", "PeerReadThroughInputs"),
    "get_unit_economics": ("onefinance.core.unit_economics", "UnitEconomicsInputs"),
    "get_proxy_governance": ("onefinance.core.proxy_governance", "ProxyInputs"),
    "get_ownership_changes": ("onefinance.core.ownership_changes", "OwnershipInputs"),
    "get_short_positioning": ("onefinance.core.short_positioning", "ShortPositioningInputs"),
    "get_accounting_events": ("onefinance.core.accounting_events", "AccountingInputs"),
    "get_theme_exposure": ("onefinance.core.theme_exposure", "ThemeExposureInputs"),
    "get_special_situations": ("onefinance.core.special_situations", "SpecialSituationsInputs"),
    "get_credit_debt_cost": ("onefinance.core.credit_cost", "CreditInputs"),
    "get_public_deal_events": ("onefinance.core.deal_events", "DealInputs"),
    "get_precedent_transactions": ("onefinance.core.precedent_transactions", "PrecedentInputs"),
    "get_buyer_candidates": ("onefinance.core.buyer_candidates", "BuyerInputs"),
    "get_merger_analysis": ("onefinance.core.merger_analysis", "MergerInputs"),
    "get_lbo_scenarios": ("onefinance.core.lbo_scenarios", "LboInputs"),
    "get_private_benchmark": ("onefinance.core.private_benchmark", "PrivateBenchmarkInputs"),
    "get_article_detail": ("onefinance.core.article_detail", "CallerFeedInputs"),
    "get_social_discussion": ("onefinance.core.social", "SocialInput"),
    "get_consensus_sources": ("onefinance.core.consensus_sources", "CallerEstimate"),
    "get_bond_relative_value": ("onefinance.core.bond", "BondInputs"),
    "get_fixed_income_portfolio": ("onefinance.core.bond_portfolio", "PortfolioInputs"),
    "get_swap_curve": ("onefinance.core.swap_curve", "SwapCurveInputs"),
    "get_bond_futures_basis": ("onefinance.core.bond_futures_basis", "BondFuturesInputs"),
    "get_fx_carry": ("onefinance.core.fx_carry", "FxCarryInputs"),
    "get_event_expectations": ("onefinance.core.event_expectations", "EventExpectationsInputs"),
    "get_funding_history": ("onefinance.core.funding_history", "FundingHistoryInputs"),
}

# CLI command -> client method, for the same 36 inputs packets.
COMMAND_INPUT_METHODS: dict[str, str] = {
    "risk": "get_risk_scenarios",
    "portfolio": "get_portfolio_performance",
    "fund-lookthrough": "get_fund_lookthrough",
    "futures": "get_futures_reference",
    "allocation": "get_portfolio_allocation",
    "earnings-review": "get_earnings_review",
    "guidance": "get_guidance",
    "sector-valuation": "get_sector_valuation",
    "sotp": "get_sum_of_parts",
    "transcript": "get_transcript_evidence",
    "analyst-sentiment": "get_analyst_sentiment_changes",
    "peer-read-through": "get_peer_read_through",
    "unit-economics": "get_unit_economics",
    "proxy-governance": "get_proxy_governance",
    "ownership-changes": "get_ownership_changes",
    "short-positioning": "get_short_positioning",
    "accounting-events": "get_accounting_events",
    "theme-exposure": "get_theme_exposure",
    "special-situations": "get_special_situations",
    "credit-cost": "get_credit_debt_cost",
    "deal-events": "get_public_deal_events",
    "precedent-transactions": "get_precedent_transactions",
    "buyer-candidates": "get_buyer_candidates",
    "merger-analysis": "get_merger_analysis",
    "lbo-scenarios": "get_lbo_scenarios",
    "private-benchmark": "get_private_benchmark",
    "article-detail": "get_article_detail",
    "social": "get_social_discussion",
    "consensus-sources": "get_consensus_sources",
    "bond-relative-value": "get_bond_relative_value",
    "fixed-income-portfolio": "get_fixed_income_portfolio",
    "swap-curve": "get_swap_curve",
    "bond-futures-basis": "get_bond_futures_basis",
    "fx-carry": "get_fx_carry",
    "event-expectations": "get_event_expectations",
    "funding-history": "get_funding_history",
}


def input_model(method: str) -> type[BaseModel]:
    """Return the pydantic model that parses *method*'s ``inputs`` packet."""
    module_name, class_name = INPUT_MODELS[method]
    model = getattr(importlib.import_module(module_name), class_name)
    assert isinstance(model, type) and issubclass(model, BaseModel)
    return model


def input_json_schema(method: str) -> dict[str, Any]:
    """JSON schema for *method*'s ``inputs`` packet, as callers supply it."""
    model = input_model(method)
    if method == "get_consensus_sources":
        # The packet is a list of caller estimate rows, not one row.
        return TypeAdapter(list[model]).json_schema()  # type: ignore[valid-type]
    if method == "get_guidance":
        from onefinance.core.guidance import SavedReleaseGuidanceInput

        return TypeAdapter(model | SavedReleaseGuidanceInput).json_schema()
    return model.model_json_schema()


def format_validation_error(exc: ValidationError, label: str = "inputs") -> str:
    """One-line summary naming unknown keys before any other problem.

    A typo'd key often arrives with the correctly spelled required field
    missing; reporting only the first pydantic error would hide the typo.
    """
    errors = exc.errors(include_input=False, include_url=False)
    unknown = [
        ".".join(str(part) for part in error["loc"]) or label
        for error in errors
        if error["type"] == "extra_forbidden"
    ]
    details = "; ".join(
        f"{'.'.join(str(part) for part in error['loc']) or label}: {error['msg']}"
        for error in errors[:8]
    )
    if len(errors) > 8:
        details += f"; and {len(errors) - 8} more"
    if unknown:
        return f"Unknown {label} key(s): {', '.join(unknown)}. Invalid {label}: {details}."
    return f"Invalid {label}: {details}."


def parse_inputs[T: BaseModel](model: type[T], raw: Any, *, label: str = "inputs") -> T:
    """Validate *raw* against *model*, raising ``INVALID_ARGUMENT`` on failure.

    Unknown keys (``extra="forbid"``) are named in the message, so a typo
    fails loudly instead of degrading to a default.
    """
    try:
        return model.model_validate(raw)
    except ValidationError as exc:
        raise InvalidArgumentError(format_validation_error(exc, label)) from exc
