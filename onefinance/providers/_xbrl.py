"""Shared US GAAP balance concepts for EDGAR and Finnhub."""

# DebtCurrent includes current maturities. ShortTermBorrowings may include
# CommercialPaper. Neither breakdown is additive with its parent.
CAPITAL_TAGS = {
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
}
