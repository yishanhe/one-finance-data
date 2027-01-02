"""SEC EDGAR provider adapter.

Uses the SEC's free XBRL data APIs (https://data.sec.gov) — no API key, but
the SEC requires a descriptive ``User-Agent`` identifying the caller (set via
the ``EDGAR_USER_AGENT`` env var, else a sensible default). Rate limit is
10 req/s per IP.

Supports: financials (income / balance / cashflow), sourced from the XBRL
``companyfacts`` endpoint — the authoritative primary filings, not a reseller.

Statements are reconstructed from raw XBRL facts:
  * Periods are keyed by each fact's own ``end`` date plus a duration filter,
    because a filing's ``fy``/``fp`` context is unreliable (a 10-Q's fact list
    includes prior-year comparatives tagged with the *filing's* fy/fp).
  * Annual = 10-K or 20-F facts spanning ~a year. Quarterly = 10-Q or 6-K facts spanning
    ~a quarter (the discrete ~90-day fact, not the year-to-date cumulative one
    that shares the same fp).
  * Quarterly mode only returns reported quarters. Discrete mode can derive
    missing flows including Q4 by differencing matching cumulative facts.
  * A period is emitted only if its anchor metric (revenue / total assets /
    operating cash flow) is present, so we never report a real company's
    revenue as 0.0.

Foreign filings require supported SEC companyfacts and an unambiguous monetary
unit. Ordinary share data retains the issuer basis without an ADS conversion.
The client uses these rows only for explicit EDGAR or historical requests.
"""

from __future__ import annotations

import logging
import os
import threading
import time as time_mod
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, date, datetime, time, timedelta
from itertools import pairwise
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from onefinance.core.errors import InvalidArgumentError, NotSupportedError, ProviderError
from onefinance.core.models import (
    BalanceSheet,
    CashFlow,
    IncomeStatement,
    SecFiling,
    SecFilingDocument,
    SecFullTextHit,
    SecFullTextResult,
    SecSubmissionsResult,
    StatementCitation,
)
from onefinance.core.units import Statement
from onefinance.providers._filing_text import filing_text
from onefinance.providers._fiscal import acceptance, optional_date, statement_period
from onefinance.providers._foreign_facts import IFRS_TAGS, statement_facts
from onefinance.providers._http import HttpProviderMixin
from onefinance.providers._ltm import latest_ltm
from onefinance.providers._quarters import discrete_quarters
from onefinance.providers._statements import EDGAR_SIGNED_OUTFLOWS, derive_cash_flows, sec_reference
from onefinance.providers._utils import _safe_float, normalize_symbol, parse_iso_date, utc_now
from onefinance.providers._xbrl import CAPITAL_TAGS
from onefinance.providers.base import BaseProvider
from onefinance.providers.edgar_submissions import (
    ARCHIVE_PREFIX,
    DEFAULT_MAX_ARCHIVE_REQUESTS,
    SUBMISSIONS_ROOT_URL,
    collect_submissions,
    parse_submission_table,
    validate_submissions_query,
    verify_payload_cik,
)

logger = logging.getLogger(__name__)

_SOURCE = "edgar"
_DOCUMENTS: ContextVar[dict[str, Any] | None] = ContextVar("edgar_documents", default=None)


@contextmanager
def reuse_statement_documents() -> Iterator[None]:
    """Reuse the raw filing feed only within one symbol's historical evaluation."""
    token = _DOCUMENTS.set({})
    try:
        yield
    finally:
        _DOCUMENTS.reset(token)


_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
_FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
_SUBMISSIONS_URL = SUBMISSIONS_ROOT_URL
_ARCHIVE_PREFIX = ARCHIVE_PREFIX
_DEFAULT_UA = "onefinance (https://pypi.org/project/onefinance; contact via project page)"
_MIN_REQUEST_INTERVAL_S = 0.11

# XBRL us-gaap tag fallbacks per normalised field. First tag with data for a
# period wins. Anchor field (first key) gates whether a period is emitted.
_SHARE_ACTIVITY = {
    "shares_repurchased": ["StockRepurchasedDuringPeriodShares"],
    "shares_repurchased_and_retired": ["StockRepurchasedAndRetiredDuringPeriodShares"],
    "shares_new_issues": ["StockIssuedDuringPeriodSharesNewIssues"],
    "shares_employee_purchase_plan": ["StockIssuedDuringPeriodSharesEmployeeStockPurchasePlans"],
    "shares_options_and_warrants_dilution": [
        "IncrementalCommonSharesAttributableToCallOptionsAndWarrants"
    ],
    "shares_nonoption_awards_vested": [
        "ShareBasedCompensationArrangementByShareBasedPaymentAward"
        "EquityInstrumentsOtherThanOptionsVestedInPeriod"
    ],
}

_INCOME_TAGS: dict[str, list[str]] = {
    "revenue": [
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "Revenues",
        "SalesRevenueNet",
        "RevenueFromContractWithCustomerIncludingAssessedTax",
    ],
    "cost_of_revenue": ["CostOfGoodsAndServicesSold", "CostOfRevenue", "CostOfGoodsSold"],
    "gross_profit": ["GrossProfit"],
    "operating_income": ["OperatingIncomeLoss"],
    "net_income": ["NetIncomeLoss", "ProfitLoss"],
    "eps_basic": ["EarningsPerShareBasic"],
    "eps_diluted": ["EarningsPerShareDiluted"],
    "pretax_income": [
        (
            "IncomeLossFromContinuingOperationsBeforeIncomeTaxes"
            "ExtraordinaryItemsNoncontrollingInterest"
        )
    ],
    "income_tax_expense": ["IncomeTaxExpenseBenefit"],
    "interest_income": ["InterestIncomeOperating"],
    # Many issuers tag only the nonoperating or combined debt-expense
    # concept (AAPL/MSFT/T/VZ live 2027-01-02); the citation records
    # which tag supplied the value, so scope stays visible.
    "interest_expense": [
        "InterestExpense",
        "InterestExpenseNonoperating",
        "InterestAndDebtExpense",
    ],
    "net_interest_income": ["InterestIncomeExpenseNet"],
    "operating_expenses": ["OperatingExpenses"],
    "research_and_development": ["ResearchAndDevelopmentExpense"],
    "sga_expenses": ["SellingGeneralAndAdministrativeExpense"],
    "selling_and_marketing": ["SellingAndMarketingExpense"],
    "general_and_administrative": ["GeneralAndAdministrativeExpense"],
    "net_nonoperating_interest": ["InterestIncomeExpenseNonoperatingNet"],
    "consolidated_net_income": ["ProfitLoss"],
    "nonoperating_income": ["NonoperatingIncomeExpense"],
    "preferred_dividends": ["DividendsPreferredStock"],
    "net_income_attributable": ["NetIncomeLoss"],
    "net_income_common": [
        "NetIncomeLossAvailableToCommonStockholdersBasic",
        "NetIncomeLossAvailableToCommonStockholdersDiluted",
        "NetIncomeLoss",
    ],
    **_SHARE_ACTIVITY,
    "weighted_avg_shares_basic": ["WeightedAverageNumberOfSharesOutstandingBasic"],
    "weighted_avg_shares_diluted": ["WeightedAverageNumberOfDilutedSharesOutstanding"],
}
_BALANCE_TAGS: dict[str, list[str]] = {
    "total_assets": ["Assets"],
    "total_current_assets": ["AssetsCurrent"],
    "total_current_liabilities": ["LiabilitiesCurrent"],
    "inventory": ["InventoryNet"],
    "total_liabilities": ["Liabilities"],
    "total_equity": [
        "StockholdersEquity",
        "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
    ],
    **CAPITAL_TAGS,
}
_CASHFLOW_TAGS: dict[str, list[str]] = {
    "operating_cash_flow": [
        "NetCashProvidedByUsedInOperatingActivities",
        "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
    ],
    "investing_cash_flow": ["NetCashProvidedByUsedInInvestingActivities"],
    "financing_cash_flow": ["NetCashProvidedByUsedInFinancingActivities"],
    "productive_asset_purchases": ["PaymentsToAcquireProductiveAssets"],
    "capital_expenditure": [
        "PaymentsToAcquirePropertyPlantAndEquipment",
        "PaymentsForCapitalImprovements",
    ],
    "cash_interest_paid_excluding_capitalized": ["InterestPaidNet"],
    "depreciation_and_amortization": [
        "DepreciationDepletionAndAmortization",
        "DepreciationAndAmortization",
    ],
    "depreciation": ["Depreciation"],
    "intangible_amortization": ["AmortizationOfIntangibleAssets"],
    "stock_based_compensation": ["ShareBasedCompensation"],
    "depreciation_amortization_accretion": ["DepreciationAmortizationAndAccretionNet"],
    "deferred_tax_adjustment": ["DeferredIncomeTaxesAndTaxCredits"],
    "investment_gain_loss": ["GainLossOnInvestments"],
    "increase_in_accounts_and_other_receivables": ["IncreaseDecreaseInAccountsAndOtherReceivables"],
    "increase_in_retail_inventory": ["IncreaseDecreaseInRetailRelatedInventories"],
    "increase_in_accrued_liabilities": ["IncreaseDecreaseInAccruedLiabilities"],
    "increase_in_accrued_taxes": ["IncreaseDecreaseInAccruedTaxesPayable"],
    "increase_in_accrued_income_taxes": ["IncreaseDecreaseInAccruedIncomeTaxesPayable"],
    "increase_in_contract_liability": ["IncreaseDecreaseInContractWithCustomerLiability"],
    "increase_in_other_current_assets": ["IncreaseDecreaseInOtherCurrentAssets"],
    "increase_in_other_noncurrent_assets": ["IncreaseDecreaseInOtherNoncurrentAssets"],
    "increase_in_other_current_liabilities": ["IncreaseDecreaseInOtherCurrentLiabilities"],
    "increase_in_other_noncurrent_liabilities": ["IncreaseDecreaseInOtherNoncurrentLiabilities"],
    "deferred_tax_expense": ["DeferredIncomeTaxExpenseBenefit"],
    "other_noncash_income": ["OtherNoncashIncomeExpense"],
    "increase_in_receivables": ["IncreaseDecreaseInAccountsReceivable"],
    "increase_in_other_receivables": ["IncreaseDecreaseInOtherReceivables"],
    "increase_in_inventory": ["IncreaseDecreaseInInventories"],
    "increase_in_other_operating_assets": ["IncreaseDecreaseInOtherOperatingAssets"],
    "increase_in_payables": ["IncreaseDecreaseInAccountsPayable"],
    "increase_in_other_operating_liabilities": ["IncreaseDecreaseInOtherOperatingLiabilities"],
    "dividends_paid": ["PaymentsOfDividendsCommonStock", "PaymentsOfDividends"],
    "common_stock_repurchased": ["PaymentsForRepurchaseOfCommonStock"],
    "common_stock_issued": ["ProceedsFromIssuanceOfCommonStock"],
    "business_purchases": ["PaymentsToAcquireBusinessesNetOfCashAcquired"],
    "debt_issued": [
        "ProceedsFromIssuanceOfDebt",
        "ProceedsFromIssuanceOfLongTermDebt",
        "ProceedsFromDebtMaturingInMoreThanThreeMonths",
    ],
    "debt_repaid": [
        "RepaymentsOfDebt",
        "RepaymentsOfLongTermDebt",
        "RepaymentsOfDebtMaturingInMoreThanThreeMonths",
    ],
    "net_short_term_debt_issuance": ["ProceedsFromRepaymentsOfShortTermDebt"],
    "net_commercial_paper_issuance": ["ProceedsFromRepaymentsOfCommercialPaper"],
    "net_debt_issuance_three_months_or_less": [
        "ProceedsFromRepaymentsOfShortTermDebtMaturingInThreeMonthsOrLess"
    ],
}


def _column(recent: dict[str, Any], name: str, index: int) -> str | None:
    values = recent.get(name)
    if isinstance(values, list) and index < len(values) and isinstance(values[index], str):
        return str(values[index]) or None
    return None


def _available_facts(
    gaap: dict[str, Any], session: date, accepted: dict[str, str], tags: set[str]
) -> dict[str, Any]:
    """Filter before fiscal inference, fallback selection and derived arithmetic."""
    cutoff = datetime.combine(session, time(16), ZoneInfo("America/New_York"))
    instants = {key: acceptance(value) for key, value in accepted.items()}

    def eligible(fact: dict[str, Any]) -> bool:
        end = optional_date(fact.get("end"))
        if end is None or end > session:
            return False
        instant = instants.get(fact.get("accn", ""))
        if instant is not None:
            return instant <= cutoff
        filed = optional_date(fact.get("filed"))
        return filed is not None and filed < session

    return {
        tag: {
            "units": {
                unit: [fact for fact in entries if eligible(fact)]
                for unit, entries in ((gaap.get(tag) or {}).get("units") or {}).items()
            }
        }
        for tag in tags
    }


def _filing_order(fact: dict[str, Any], accepted: dict[str, str]) -> tuple[date, datetime, str]:
    accession = str(fact.get("accn") or "")
    stamp = acceptance(accepted.get(accession))
    filed = optional_date(fact.get("filed")) or (stamp.date() if stamp else date.min)
    # A date-only filing becomes usable after that day's timed filings.
    # The sentinel is only for sorting. No timestamp is published for it.
    return filed, stamp or datetime.max.replace(tzinfo=UTC), accession


_CONTEXT_TAGS = {
    "Assets",
    "NetIncomeLoss",
    *_INCOME_TAGS["revenue"],
    *_CASHFLOW_TAGS["operating_cash_flow"],
    "ifrs-full:Assets",
    "ifrs-full:ProfitLoss",
    "ifrs-full:Revenue",
    "ifrs-full:RevenueFromContractsWithCustomers",
    "ifrs-full:CashFlowsFromUsedInOperatingActivities",
}


def _period_contexts(
    gaap: dict[str, Any], report_dates: dict[str, date]
) -> dict[date, dict[str, Any]]:
    """Recover the issuer FY/quarter from the filing covering each period.

    Later filings may supply better values but their comparative facts carry
    the later filing's FY. For accessions outside recent submissions, use
    the latest financial statement end in that accession as a fallback.
    """
    facts = []
    last: dict[str, date] = {}
    for tag in sorted(_CONTEXT_TAGS):
        for fact in gaap.get(tag, []):
            end = optional_date(fact.get("end"))
            form = str(fact.get("form", ""))
            if end is None:
                continue
            key = fact.get("accn") or f"{form}:{fact.get('filed', end)}"
            last[key] = max(end, last.get(key, end))
            facts.append((key, end, fact))
    contexts: dict[date, dict[str, Any]] = {}
    for key, end, fact in facts:
        if report_dates.get(key, last[key]) != end:
            continue
        # Without submissions, a lone prior-year comparative can be the
        # latest available end. Do not assign a much later filing's year.
        filed = optional_date(fact.get("filed"))
        if key not in report_dates and filed and (filed - end).days > 180:
            continue
        prev = contexts.get(end)
        if prev is None or (not prev.get("fy") and fact.get("fy")):
            contexts[end] = fact
    return contexts


def _citation(
    cik: int, fact: dict[str, Any], end: date, accepted: dict[str, str]
) -> StatementCitation:
    accession, url = sec_reference(cik, fact.get("accn"))
    try:
        filed = parse_iso_date(fact["filed"])
    except (KeyError, TypeError, ValueError):
        filed = None
    return StatementCitation(
        cik=f"{cik:010d}",
        source_field=fact["tag"],
        raw_value=_safe_float(fact["val"]),
        split_basis=accession if fact["unit"].endswith("shares") else None,
        tag=f"{fact['taxonomy']}:{fact['tag']}",
        unit=fact["unit"],
        form=fact["form"],
        accession=accession,
        url=url,
        filed=filed,
        accepted_at=acceptance(accepted.get(accession or "")),
        start=fact.get("start"),
        end=end,
    )


class SecEdgarProvider(HttpProviderMixin, BaseProvider):
    """Provider adapter for SEC EDGAR XBRL data (keyless)."""

    name = _SOURCE

    def __init__(
        self,
        timeout: int = 15,
        http_client: httpx.Client | None = None,
        user_agent: str | None = None,
        *,
        min_request_interval_s: float = _MIN_REQUEST_INTERVAL_S,
    ) -> None:
        if isinstance(min_request_interval_s, bool) or min_request_interval_s < 0:
            raise InvalidArgumentError("min_request_interval_s must be non-negative.")
        self._user_agent = user_agent or os.environ.get("EDGAR_USER_AGENT") or _DEFAULT_UA
        self._cik_cache: dict[str, int] | None = None
        self._min_request_interval_s = float(min_request_interval_s)
        self._pace_lock = threading.Lock()
        self._next_request_at = 0.0
        super().__init__(timeout=float(timeout), http_client=http_client)

    def _pace_request(self) -> None:
        if self._min_request_interval_s <= 0:
            return
        with self._pace_lock:
            now = time_mod.monotonic()
            wait = self._next_request_at - now
            if wait > 0:
                self._next_request_at += self._min_request_interval_s
            else:
                self._next_request_at = now + self._min_request_interval_s
        if wait > 0:
            time_mod.sleep(wait)

    def _request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        self._pace_request()
        return super()._request(method, url, params=params, headers=headers)

    # -------------------------------------------------------------------
    # Rate-limit interface
    # -------------------------------------------------------------------

    def is_rate_limited(self, response: Any) -> bool:
        if isinstance(response, httpx.Response):
            return response.status_code == 429
        if isinstance(response, Exception):
            return "429" in str(response)
        return False

    def cooldown_for(self, response: Any) -> float:
        return self._default_rate_limit_cooldown_s

    # -------------------------------------------------------------------
    # HTTP helper + CIK resolution
    # -------------------------------------------------------------------

    def _get_json(self, url: str) -> Any:
        """GET a SEC JSON resource with the required User-Agent header."""
        resp = self._request("GET", url, headers={"User-Agent": self._user_agent})
        if resp.status_code == 404:
            raise ProviderError(
                code="SYMBOL_NOT_FOUND",
                message=f"SEC EDGAR: resource not found ({url})",
                provider=self.name,
                retry_safe=False,
                http_status=404,
            )
        self._raise_for_status(resp)
        return resp.json()

    def _cik_for(self, symbol: str, endpoint: str = "financials") -> int:
        """Resolve a ticker to its zero-paddable CIK integer."""
        if self._cik_cache is None:
            data = self._get_json(_TICKERS_URL)
            cache: dict[str, int] = {}
            # company_tickers.json is {"0": {"cik_str": int, "ticker": str, ...}, ...}
            for row in (data or {}).values():
                try:
                    cache[str(row["ticker"]).upper()] = int(row["cik_str"])
                except (KeyError, TypeError, ValueError):
                    continue
            self._cik_cache = cache

        cik = self._cik_cache.get(symbol.upper())
        if cik is None:
            # No CIK (ETF, non-filer, unknown ticker). EDGAR can't serve it —
            # NotSupportedError so the router falls through + negative-caches,
            # rather than ProviderError which would put EDGAR in cooldown and
            # bench it for *other* symbols it can serve.
            raise NotSupportedError(self.name, endpoint)
        return cik

    # -------------------------------------------------------------------
    # get_sec_filings
    # -------------------------------------------------------------------

    def _statement_document(self, url: str) -> Any:
        documents = _DOCUMENTS.get()
        if documents is None:
            return self._get_json(url)
        if url not in documents:
            documents[url] = self._get_json(url)
        return documents[url]

    def _resolve_cik(self, symbol: str, endpoint: str = "sec_filings") -> tuple[str, int]:
        sym = normalize_symbol(symbol)
        if (
            sym.startswith("CIK")
            and len(sym) == 13
            and sym[3:].isascii()
            and sym[3:].isdigit()
            and int(sym[3:])
        ):
            return sym, int(sym[3:])
        return sym, self._cik_for(sym, endpoint)

    def _recent_submissions(self, cik: int) -> dict[str, Any]:
        data = self._statement_document(_SUBMISSIONS_URL.format(cik=cik))
        if isinstance(data, dict):
            verify_payload_cik(data, cik, source=self.name)
        filings = data.get("filings") if isinstance(data, dict) else None
        recent = filings.get("recent") if isinstance(filings, dict) else None
        return recent if isinstance(recent, dict) else {}

    def get_sec_filings(self, symbol: str) -> list[SecFiling]:
        """Fetch recent filings (up to ~1,000) from the EDGAR submissions API."""
        now = utc_now()
        sym, cik = self._resolve_cik(symbol, "sec_filings")
        recent = self._recent_submissions(cik)
        return parse_submission_table(
            recent, symbol=sym, cik=cik, fetched_at=now, source=_SOURCE
        ).filings

    def get_sec_submissions(
        self,
        symbol: str,
        *,
        forms: Collection[str] | None = None,
        since: date | None = None,
        until: date | None = None,
        accession: str | None = None,
        min_matches: int | None = None,
        include_archives: bool | None = None,
        max_archive_requests: int = DEFAULT_MAX_ARCHIVE_REQUESTS,
    ) -> SecSubmissionsResult:
        """Fetch recent SEC submissions and, when required, bounded archived slices."""
        validate_submissions_query(
            forms=forms,
            since=since,
            until=until,
            accession=accession,
            min_matches=min_matches,
            include_archives=include_archives,
            max_archive_requests=max_archive_requests,
        )
        sym, cik = self._resolve_cik(symbol, "sec_filings")
        root_payload = self._statement_document(_SUBMISSIONS_URL.format(cik=cik))
        return collect_submissions(
            sym,
            cik,
            root_payload,
            self._statement_document,
            forms=forms,
            since=since,
            until=until,
            accession=accession,
            min_matches=min_matches,
            include_archives=include_archives,
            max_archive_requests=max_archive_requests,
            fetched_at=utc_now(),
            source=_SOURCE,
        )

    def get_sec_filing_text(self, filing: SecFiling) -> SecFilingDocument:
        """Download *filing*'s primary document from the SEC archive as plain text.

        Only SEC archive URLs are fetched (the SEC needs the compliant
        User-Agent that generic web fetchers lack). Other URLs, such as a
        filing listed by another provider, raise ``NotSupportedError``.
        """
        url = filing.url or ""
        if not url.startswith(_ARCHIVE_PREFIX):
            raise NotSupportedError(self.name, "sec_filing_text")
        resp = self._request("GET", url, headers={"User-Agent": self._user_agent})
        self._raise_for_status(resp)
        try:
            text = filing_text(resp.content)
        except Exception as exc:  # lxml raises several types for broken documents
            raise ProviderError(
                code="PROVIDER_ERROR",
                message=f"SEC EDGAR: could not parse filing document ({url}): {exc}",
                provider=self.name,
                retry_safe=False,
            ) from exc
        return SecFilingDocument(
            symbol=filing.symbol,
            form_type=filing.form_type,
            filing_date=filing.filing_date,
            url=url,
            text=text,
            html=resp.content.decode("utf-8", errors="replace"),
            source=_SOURCE,
            fetched_at=utc_now(),
        )

    def search_13f_information_tables(
        self, cusip: str, start: date, end: date
    ) -> SecFullTextResult:
        """One bounded EDGAR full-text search for 13F tables naming *cusip*.

        The search index returns relevance-ordered hits and a total that
        can run to thousands of managers for one quarter, so callers must
        treat any sample as partial coverage. Requests share the EDGAR
        pacing above (10 req/s ceiling).
        """
        resp = self._request(
            "GET",
            "https://efts.sec.gov/LATEST/search-index",
            params={
                "q": f'"{cusip}"',
                "forms": "13F-HR,13F-HR/A",
                "dateRange": "custom",
                "startdt": start.isoformat(),
                "enddt": end.isoformat(),
            },
            headers={"User-Agent": self._user_agent},
        )
        self._raise_for_status(resp)
        data = resp.json()
        hits = data.get("hits") if isinstance(data, dict) else None
        if not isinstance(hits, dict):
            raise ProviderError(
                code="PROVIDER_ERROR",
                message="SEC EDGAR full-text search returned an unexpected shape",
                provider=self.name,
                retry_safe=False,
            )
        total = hits.get("total") or {}
        rows = []
        for hit in hits.get("hits") or []:
            source = hit.get("_source") or {}
            rows.append(
                SecFullTextHit(
                    id=hit.get("_id"),
                    accession=source.get("adsh"),
                    ciks=source.get("ciks") or [],
                    display_names=source.get("display_names") or [],
                    form=source.get("form"),
                    file_date=source.get("file_date"),
                    period_ending=source.get("period_ending"),
                    file_type=source.get("file_type"),
                )
            )
        return SecFullTextResult(
            total=total.get("value"),
            total_relation=total.get("relation"),
            hits=rows,
        )

    # -------------------------------------------------------------------
    # get_financials
    # -------------------------------------------------------------------

    def get_financials(
        self,
        symbol: str,
        statement: str,
        period: str,
        *,
        as_of: date | None = None,
        vintages: bool = False,
        prospectus_rows: list[Statement] | None = None,
    ) -> list[IncomeStatement | BalanceSheet | CashFlow]:
        """Reconstruct income / balance / cashflow statements from XBRL companyfacts.

        ``statement``: ``"income"`` | ``"balance"`` | ``"cashflow"``.
        ``period``: annual, quarterly, ltm, ytd or discrete. The latter two are for flows.
        """
        if statement == "balance" and period in {"discrete", "ytd"}:
            raise ProviderError(
                "INVALID_ARGUMENT",
                "Balance sheets are point-in-time observations.",
                provider=self.name,
                retry_safe=False,
            )
        if statement not in ("income", "balance", "cashflow"):
            raise ProviderError(
                code="INVALID_ARGUMENT",
                message=f"Unknown statement '{statement}'. Use 'income', 'balance', or 'cashflow'.",
                provider=self.name,
                retry_safe=False,
            )

        # CIK form accepted so delisted filers (precedent-transaction
        # targets) resolve after their ticker leaves company_tickers.json.
        sym, cik = self._resolve_cik(symbol)
        try:
            facts = self._statement_document(_FACTS_URL.format(cik=cik))
        except ProviderError as exc:
            # No XBRL facts filed for this CIK (e.g. a registered entity that
            # never filed). Structurally unservable → fall through cleanly.
            if exc.http_status != 404:
                raise
            if not prospectus_rows:
                raise NotSupportedError(self.name, "financials", http_status=404) from exc
            facts = {}
        taxonomies = facts.get("facts") or {}
        gaap = dict(taxonomies.get("us-gaap") or {})
        ifrs = taxonomies.get("ifrs-full") or {}
        gaap.update({f"ifrs-full:{tag}": data for tag, data in ifrs.items()})

        tag_map = {
            "income": _INCOME_TAGS,
            "balance": _BALANCE_TAGS,
            "cashflow": _CASHFLOW_TAGS,
        }[statement]
        if ifrs:
            tag_map = {
                key: [*tags, *("ifrs-full:" + t for t in IFRS_TAGS.get(key, []))]
                for key, tags in tag_map.items()
            }
        anchor = next(iter(tag_map))

        report_dates: dict[str, date] = {}
        accepted: dict[str, str] = {}
        if any(tag in gaap for tag in tag_map[anchor]):
            # One supplemental call per statement request, never one per fact.
            try:
                recent = self._recent_submissions(cik)
                for i, accn in enumerate(recent.get("accessionNumber") or []):
                    if not isinstance(accn, str) or not accn:
                        continue
                    if report_end := optional_date(_column(recent, "reportDate", i)):
                        report_dates[accn] = report_end
                    if stamp := _column(recent, "acceptanceDateTime", i):
                        accepted[accn] = stamp
            except (ProviderError, ValueError):
                logger.debug("SEC submission times unavailable for %s", sym)
        if as_of is not None:
            tags = {tag for options in tag_map.values() for tag in options}
            gaap = _available_facts(gaap, as_of, accepted, tags | _CONTEXT_TAGS)
        selected = statement_facts(gaap, tag_map, _CONTEXT_TAGS)
        contexts = _period_contexts(selected, report_dates)

        def rows_for(mode: str) -> list[IncomeStatement | BalanceSheet | CashFlow]:
            periodic = self._statement_rows(
                sym,
                cik,
                statement,
                mode,
                selected,
                tag_map,
                contexts,
                report_dates,
                accepted,
                as_of,
                vintages or (period in {"discrete", "ltm"} and mode == "ytd"),
            )

            if not prospectus_rows:
                return periodic
            from onefinance.core.prospectus import merge_periods

            return merge_periods(periodic, prospectus_rows, mode, cik, vintages)

        if period in {"ltm", "discrete"}:
            quarters, annual = rows_for("quarterly"), rows_for("annual")
            cumulative = []
            if statement != "balance":
                cumulative = rows_for("ytd")
                quarters = discrete_quarters(quarters, cumulative, annual, vintages=vintages)
            results = (
                latest_ltm(quarters, cumulative, annual, list(tag_map), vintages=vintages)
                if period == "ltm"
                else quarters
            )
        else:
            results = rows_for(period)
        if not results and (
            contexts or prospectus_rows or as_of is not None or period in {"discrete", "ytd", "ltm"}
        ):
            # A missing period or statement for a known filer must not
            # negative-cache other statements under the same financials endpoint.
            raise ProviderError(
                "DATA_NOT_FOUND",
                f"No eligible {period} {statement} facts for {sym}"
                + (f" through {as_of}" if as_of else ""),
                provider=self.name,
                retry_safe=False,
            )
        if not results:
            # No eligible filing anchors in the supported taxonomies.
            raise NotSupportedError(self.name, "financials")

        results.sort(key=lambda s: s.fiscal_date, reverse=True)
        return results

    # -------------------------------------------------------------------
    # Internal: XBRL fact selection
    # -------------------------------------------------------------------

    def _statement_rows(
        self,
        sym: str,
        cik: int,
        statement: str,
        mode: str,
        gaap: dict[str, Any],
        tag_map: dict[str, list[str]],
        contexts: dict[date, dict[str, Any]],
        report_dates: dict[str, date],
        accepted: dict[str, str],
        as_of: date | None,
        vintages: bool,
    ) -> list[IncomeStatement | BalanceSheet | CashFlow]:
        annual = mode == "annual"
        is_duration = statement != "balance"
        anchor = next(iter(tag_map))
        prior_ends = sorted(
            end
            for end, ctx in contexts.items()
            if not annual or ctx["form"].startswith(("10-K", "20-F"))
        )
        starts = {end: prev + timedelta(days=1) for prev, end in pairwise(prior_ends)}

        # Select the anchor first. A transition filing can contain several
        # durations ending on the same day. Match both boundaries for every flow.
        field_facts: dict[str, dict[date, dict[str, Any]]] = {}
        history: dict[str, dict[date, list[dict[str, Any]]]] = {}
        for field, candidates in tag_map.items():
            field_facts[field] = self._field_by_end(
                gaap,
                candidates,
                accepted=accepted,
                history=history.setdefault(field, {}) if vintages else None,
                annual=annual,
                ytd_contexts=contexts if mode == "ytd" else None,
                is_duration=is_duration,
                starts=starts,
                anchors=field_facts.get(anchor),
            )

        now = utc_now()
        results: list[IncomeStatement | BalanceSheet | CashFlow] = []
        for end, anchor_fact in sorted(field_facts[anchor].items()):
            if _safe_float(anchor_fact.get("val")) is None:
                continue
            scope = contexts.get(end, {})
            if not annual and not is_duration:
                # Interim 6-Ks may repeat a prior year end or omit the fiscal quarter.
                if anchor_fact["form"].startswith("6-K") and scope.get("fp") not in {
                    "Q1",
                    "Q2",
                    "Q3",
                    "Q4",
                }:
                    continue
                # A comparative year-end balance in a later 10-Q is not a new quarter.
                report_end = report_dates.get(anchor_fact.get("accn", ""))
                if scope.get("form", "").startswith(("10-K", "20-F")) or (
                    not scope and report_end is not None and report_end != end
                ):
                    continue
            calendar = statement_period(
                year=scope.get("fy"),
                part="FY" if annual else scope.get("fp"),
                end=end,
                start=optional_date(anchor_fact.get("start")),
                instant=not is_duration,
                filed=optional_date(anchor_fact.get("filed")),
                accepted=accepted.get(anchor_fact.get("accn", "")),
                transition=scope.get("form", "").startswith(("10-KT", "10-QT")),
            )

            currency = anchor_fact["currency"]
            calendar["as_of"] = as_of
            if vintages:
                calendar["vintages"] = {
                    name: [
                        _citation(cik, fact, end, accepted)
                        for fact in sorted(by_end[end], key=lambda f: _filing_order(f, accepted))
                        if not is_duration or fact.get("start") == anchor_fact.get("start")
                    ]
                    for name, by_end in history.items()
                    if end in by_end
                }
            # Comparative values can come from different filings, even in one row.
            citations = {
                name: _citation(cik, facts[end], end, accepted)
                for name, facts in field_facts.items()
                if end in facts and _safe_float(facts[end].get("val")) is not None
            }

            def val(field: str) -> float | None:
                f = field_facts.get(field, {}).get(end)
                return _safe_float(f.get("val")) if f else None

            if statement == "income":
                results.append(
                    IncomeStatement(
                        symbol=sym,
                        **calendar,
                        citations=citations,
                        revenue=val("revenue"),
                        cost_of_revenue=val("cost_of_revenue"),
                        gross_profit=val("gross_profit"),
                        operating_income=val("operating_income"),
                        net_income=val("net_income"),
                        eps_basic=val("eps_basic"),
                        eps_diluted=val("eps_diluted"),
                        currency=currency,
                        currency_confirmed=True,
                        source=_SOURCE,
                        fetched_at=now,
                        pretax_income=val("pretax_income"),
                        income_tax_expense=val("income_tax_expense"),
                        interest_income=val("interest_income"),
                        interest_expense=val("interest_expense"),
                        net_interest_income=val("net_interest_income"),
                        operating_expenses=val("operating_expenses"),
                        research_and_development=val("research_and_development"),
                        sga_expenses=val("sga_expenses"),
                        selling_and_marketing=val("selling_and_marketing"),
                        general_and_administrative=val("general_and_administrative"),
                        net_nonoperating_interest=val("net_nonoperating_interest"),
                        consolidated_net_income=val("consolidated_net_income"),
                        nonoperating_income=val("nonoperating_income"),
                        preferred_dividends=val("preferred_dividends"),
                        net_income_attributable=val("net_income_attributable"),
                        net_income_common=val("net_income_common"),
                        **{field: val(field) for field in _SHARE_ACTIVITY},
                        weighted_avg_shares_basic=val("weighted_avg_shares_basic"),
                        weighted_avg_shares_diluted=val("weighted_avg_shares_diluted"),
                    )
                )
            elif statement == "balance":
                results.append(
                    BalanceSheet(
                        symbol=sym,
                        **calendar,
                        citations=citations,
                        total_assets=val("total_assets"),
                        total_current_assets=val("total_current_assets"),
                        total_current_liabilities=val("total_current_liabilities"),
                        inventory=val("inventory"),
                        total_liabilities=val("total_liabilities"),
                        total_equity=val("total_equity"),
                        **{field: val(field) for field in CAPITAL_TAGS},
                        currency=currency,
                        currency_confirmed=True,
                        source=_SOURCE,
                        fetched_at=now,
                    )
                )
            else:
                amounts: dict[str, Any] = {name: val(name) for name in _CASHFLOW_TAGS}
                for field in EDGAR_SIGNED_OUTFLOWS:
                    if amounts[field] is not None:
                        amounts[field] = -amounts[field]
                        citations[field] = citations[field].model_copy(
                            update={"formula": "-raw_value"}
                        )
                derive_cash_flows(amounts, citations, currency, calendar.get("fiscal_start"), end)
                results.append(
                    CashFlow(
                        symbol=sym,
                        **calendar,
                        citations=citations,
                        **amounts,
                        currency=currency,
                        currency_confirmed=True,
                        source=_SOURCE,
                        fetched_at=now,
                    )
                )

        return results

    def _field_by_end(
        self,
        gaap: dict[str, Any],
        tags: list[str],
        *,
        annual: bool,
        is_duration: bool,
        starts: dict[date, date],
        anchors: dict[date, dict[str, Any]] | None,
        ytd_contexts: dict[date, dict[str, Any]] | None,
        accepted: dict[str, str],
        history: dict[date, list[dict[str, Any]]] | None,
    ) -> dict[date, dict[str, Any]]:
        """Map period-end date → the chosen XBRL fact for *field*, across fallback tags.

        Keep the latest eligible filing. Ordered tags break ties within a filing.
        Retain the alternative observations on request, including amendments.
        """
        out: dict[date, dict[str, Any]] = {}
        for tag in tags:
            for fact in gaap.get(tag, []):
                end = optional_date(fact.get("end"))
                if end is None:
                    continue
                if ytd_contexts is not None:
                    scope = ytd_contexts.get(end, {})
                    fp = scope.get("fp")
                    start = optional_date(fact.get("start"))
                    if (
                        not start
                        or fp not in ("Q1", "Q2", "Q3")
                        or not str(fact.get("form")).startswith(("10-Q", "6-K"))
                    ):
                        continue
                    q = int(fp[1])
                    if not 80 * q <= (end - start).days + 1 <= 100 * q:
                        continue
                elif not self._period_match(
                    fact, annual=annual, is_duration=is_duration, previous_start=starts.get(end)
                ):
                    continue
                if anchors is not None:
                    anchor = anchors.get(end)
                    if (
                        not anchor
                        or anchor["currency"] != fact["currency"]
                        or anchor["taxonomy"] != fact["taxonomy"]
                        or (is_duration and anchor.get("start") != fact.get("start"))
                    ):
                        continue
                if _safe_float(fact.get("val")) is None:
                    continue
                if history is not None:
                    history.setdefault(end, []).append(fact)
                prev = out.get(end)
                if prev is None or _filing_order(fact, accepted) > _filing_order(prev, accepted):
                    out[end] = fact
        return out

    @staticmethod
    def _period_match(
        fact: dict[str, Any], *, annual: bool, is_duration: bool, previous_start: date | None
    ) -> bool:
        """True if *fact* belongs to the requested annual/quarterly period.

        Filters by annual or interim filing form and, for duration facts, by the
        start→end span so a year-to-date cumulative fact never masquerades as a
        single quarter.
        """
        form = str(fact.get("form") or "")
        if annual:
            if not form.startswith(("10-K", "20-F")):
                return False
        elif not form.startswith(("10-Q", "6-K")):
            return False

        if is_duration:
            start = fact.get("start")
            end = fact.get("end")
            if not start or not end:
                return False
            try:
                span = (date.fromisoformat(end) - date.fromisoformat(start)).days
            except (TypeError, ValueError):
                return False
            days = span + 1
            lo, hi = (350, 380) if annual else (80, 100)
            if not lo <= days <= hi:
                # Admit a short transition only with affirmative evidence.
                # A missing Q1 must never turn six or nine months into Q2/Q3.
                return (
                    0 < days < lo
                    and form.startswith("10-")
                    and (
                        form.startswith(("10-KT", "10-QT"))
                        or previous_start == date.fromisoformat(start)
                    )
                )
        return True
