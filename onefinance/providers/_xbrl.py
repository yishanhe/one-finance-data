"""Shared US GAAP balance concepts for EDGAR and Finnhub."""

# DebtCurrent includes current maturities. ShortTermBorrowings may include
# CommercialPaper. Neither breakdown is additive with its parent.
CAPITAL_TAGS = {
    "shares_outstanding_end": ["CommonStockSharesOutstanding"],
    "shares_issued_end": ["CommonStockSharesIssued"],
    "accounts_receivable": ["AccountsReceivableNetCurrent"],
    "accounts_payable": ["AccountsPayableCurrent"],
    "operating_lease_rou_asset": ["OperatingLeaseRightOfUseAsset"],
    "net_ppe": ["PropertyPlantAndEquipmentNet"],
    "gross_ppe": ["PropertyPlantAndEquipmentGross"],
    "goodwill": ["Goodwill"],
    "intangible_assets": ["IntangibleAssetsNetExcludingGoodwill"],
    "finite_lived_intangibles": ["FiniteLivedIntangibleAssetsNet"],
    "current_deferred_revenue": ["ContractWithCustomerLiabilityCurrent"],
    "noncurrent_deferred_revenue": ["ContractWithCustomerLiabilityNoncurrent"],
    "deferred_revenue": ["ContractWithCustomerLiability"],
    "retained_earnings": ["RetainedEarningsAccumulatedDeficit"],
    "income_tax_payable": ["IncomeTaxesPayableCurrent"],
    "net_deferred_tax_assets": ["DeferredTaxAssetsNet"],
    "net_deferred_tax_liabilities": ["DeferredIncomeTaxLiabilitiesNet"],
    "preferred_equity": ["PreferredStockValue"],
    "minority_interest": ["MinorityInterest"],
    "consolidated_equity": [
        "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"
    ],
    "cash_and_equivalents": ["CashAndCashEquivalentsAtCarryingValue"],
    "cash_including_restricted": ["CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"],
    "restricted_cash": ["RestrictedCashAndCashEquivalents"],
    "short_term_investments": ["ShortTermInvestments", "MarketableSecuritiesCurrent"],
    "total_debt": ["DebtLongtermAndShorttermCombinedAmount"],
    "current_debt": ["DebtCurrent"],
    "short_term_borrowings": ["ShortTermBorrowings"],
    "commercial_paper": ["CommercialPaper"],
    "long_term_debt": ["LongTermDebt"],
    "current_maturities": ["LongTermDebtCurrent"],
    "noncurrent_debt": ["LongTermDebtNoncurrent"],
    "finance_lease_liability": ["FinanceLeaseLiability"],
    "operating_lease_liability": ["OperatingLeaseLiability"],
    # Live 2027-01-02: KO tags only the lease-inclusive long-term total and
    # OtherShortTermBorrowings beside CommercialPaper; COST tags preferred
    # stock value/shares as an explicit zero. Untagged is unknown, not zero.
    "other_short_term_borrowings": ["OtherShortTermBorrowings"],
    "long_term_debt_and_leases_incl_current": [
        "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities"
    ],
    "shares_preferred_outstanding": ["PreferredStockSharesOutstanding"],
}
