"""Reported monetary units and standard IFRS concepts in SEC company facts."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from onefinance.core.units import FOREIGN_FORMS, statement_unit
from onefinance.providers._utils import _safe_float

# Only map concepts with the same scope as the normalized field. In particular,
# finance costs can include more than interest, and equity includes minorities.
IFRS_TAGS = {
    "revenue": ["Revenue", "RevenueFromContractsWithCustomers"],
    "cost_of_revenue": ["CostOfSales"],
    "gross_profit": ["GrossProfit"],
    "operating_income": ["ProfitLossFromOperatingActivities"],
    "net_income": ["ProfitLossAttributableToOwnersOfParent", "ProfitLoss"],
    "net_income_attributable": ["ProfitLossAttributableToOwnersOfParent"],
    "net_income_common": ["ProfitLossAttributableToOrdinaryEquityHoldersOfParentEntity"],
    "consolidated_net_income": ["ProfitLoss"],
    "pretax_income": ["ProfitLossBeforeTax"],
    "income_tax_expense": ["IncomeTaxExpenseContinuingOperations"],
    "research_and_development": ["ResearchAndDevelopmentExpense"],
    "general_and_administrative": ["AdministrativeExpense"],
    "selling_and_marketing": ["SalesAndMarketingExpense"],
    "eps_basic": ["BasicEarningsLossPerShare"],
    "eps_diluted": ["DilutedEarningsLossPerShare"],
    "weighted_avg_shares_basic": ["WeightedAverageShares"],
    "weighted_avg_shares_diluted": ["AdjustedWeightedAverageShares"],
    "total_assets": ["Assets"],
    "inventory": ["Inventories"],
    "total_liabilities": ["Liabilities"],
    "total_equity": ["EquityAttributableToOwnersOfParent"],
    "consolidated_equity": ["Equity"],
    "minority_interest": ["NoncontrollingInterests"],
    "retained_earnings": ["RetainedEarnings"],
    "total_current_assets": ["CurrentAssets"],
    "total_current_liabilities": ["CurrentLiabilities"],
    "accounts_receivable": ["CurrentTradeReceivables"],
    "cash_and_equivalents": ["CashAndCashEquivalents"],
    "net_ppe": ["PropertyPlantAndEquipment"],
    "current_debt": ["CurrentBorrowingsAndCurrentPortionOfNoncurrentBorrowings"],
    "noncurrent_debt": ["NoncurrentBorrowings"],
    "operating_cash_flow": ["CashFlowsFromUsedInOperatingActivities"],
    "investing_cash_flow": ["CashFlowsFromUsedInInvestingActivities"],
    "financing_cash_flow": ["CashFlowsFromUsedInFinancingActivities"],
    "capital_expenditure": ["PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities"],
    "depreciation_and_amortization": ["DepreciationAndAmortisationExpense"],
    "dividends_paid": ["DividendsPaid", "DividendsPaidClassifiedAsFinancingActivities"],
    "debt_issued": ["ProceedsFromBorrowingsClassifiedAsFinancingActivities"],
    "debt_repaid": ["RepaymentsOfBorrowingsClassifiedAsFinancingActivities"],
}


def foreign_currencies(facts: dict[str, Any], anchors: set[str]) -> dict[str, str]:
    """Require one currency covering every anchor period in the same accession.

    Convenience translations can duplicate the current year in USD but omit
    comparatives. Neither unit order nor a listing's country resolves a tie.
    """
    coverage: dict[str, dict[tuple[str, str], set[str]]] = defaultdict(lambda: defaultdict(set))
    for tag in anchors:
        for unit, entries in (facts.get(tag, {}).get("units") or {}).items():
            if len(unit) != 3 or not unit.isascii() or not unit.isalpha() or not unit.isupper():
                continue
            for fact in entries:
                accn = fact.get("accn")
                if not accn or fact.get("form") not in FOREIGN_FORMS:
                    continue
                if fact.get("end") and _safe_float(fact.get("val")) is not None:
                    coverage[accn][tag, fact["end"]].add(unit)
    currencies = {}
    for accn, periods in coverage.items():
        common = set.intersection(*periods.values())
        if len(common) == 1:
            currencies[accn] = common.pop()
    return currencies


def statement_facts(
    facts: dict[str, Any], tag_map: dict[str, list[str]], anchors: set[str]
) -> dict[str, list[dict[str, Any]]]:
    """Bind each concept to its own filing's currency, taxonomy and field unit."""
    currencies = foreign_currencies(facts, anchors)
    fields = {tag: field for field, tags in tag_map.items() for tag in tags}
    result: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for name in fields.keys() | anchors:
        prefix, _, tag = name.rpartition(":")
        for unit, entries in (facts.get(name, {}).get("units") or {}).items():
            for fact in entries:
                if fact.get("form") in FOREIGN_FORMS:
                    currency = currencies.get(fact.get("accn", ""))
                elif not prefix and str(fact.get("form", "")).startswith(("10-K", "10-Q")):
                    currency = "USD"
                else:
                    continue
                if not currency or unit != statement_unit(fields.get(name, ""), currency):
                    continue
                result[name].append(
                    {
                        **fact,
                        "currency": currency,
                        "unit": unit,
                        "taxonomy": prefix or "us-gaap",
                        "tag": tag,
                    }
                )
    return result
