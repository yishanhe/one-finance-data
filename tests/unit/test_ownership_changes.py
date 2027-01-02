"""Ownership changes: 13F quarters and 13D/13G timelines (R056).

Fixtures are cropped from Berkshire Hathaway's 13F-HR for 2026-09-30
(accession 0001193125-26-463399) and Vanguard's SCHEDULE 13G/A on
Apple (0000102909-26-000630).
"""

from datetime import UTC, date, datetime
from typing import Any

import pytest

from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import (
    SecFiling,
    SecFilingDocument,
    SecSubmissionsCoverage,
    SecSubmissionsResult,
)
from onefinance.core.ownership_changes import (
    aggregate_positions,
    build_ownership_changes,
    compare_quarters,
    parse_13f_cover,
    parse_13f_information_table,
    parse_beneficial_xml,
)

NOW = datetime(2027, 1, 2, tzinfo=UTC)
ROOT = "https://www.sec.gov/Archives/edgar/data/1067983/000119312526463399/"


def filing(
    form: str = "13F-HR",
    accession: str = "0001193125-26-463399",
    filed: date = date(2026, 11, 16),
    period: date | None = date(2026, 9, 30),
    url: str = ROOT + "xslForm13F_X02/primary_doc.xml",
    symbol: str = "CIK0001067983",
    cik: str = "0001067983",
) -> SecFiling:
    return SecFiling(
        symbol=symbol,
        filing_date=filed,
        form_type=form,
        accession=accession,
        cik=cik,
        period_end=period,
        url=url,
        source="edgar",
        fetched_at=NOW,
    )


COVER = """<?xml version="1.0"?>
<edgarSubmission xmlns="http://www.sec.gov/edgar/thirteenffiler">
<headerData><submissionType>13F-HR</submissionType><filerInfo>
<periodOfReport>09-30-2026</periodOfReport></filerInfo></headerData>
<formData><coverPage><reportCalendarOrQuarter>09-30-2026</reportCalendarOrQuarter>
<isAmendment>false</isAmendment>
<filingManager><name>Berkshire Hathaway Inc</name></filingManager>
</coverPage><summaryPage><tableEntryTotal>89</tableEntryTotal>
<tableValueTotal>304196581325</tableValueTotal>
<isConfidentialOmitted>false</isConfidentialOmitted></summaryPage></formData>
</edgarSubmission>"""

INFO = """<informationTable xmlns="http://www.sec.gov/edgar/document/thirteenf/informationtable">
<infoTable><nameOfIssuer>ALLY FINL INC</nameOfIssuer><titleOfClass>COM</titleOfClass>
<cusip>02005N100</cusip><value>472572546</value>
<shrsOrPrnAmt><sshPrnamt>12561737</sshPrnamt><sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt>
<investmentDiscretion>DFND</investmentDiscretion><otherManager>4</otherManager>
<votingAuthority><Sole>12561737</Sole><Shared>0</Shared><None>0</None></votingAuthority>
</infoTable>
<infoTable><nameOfIssuer>ALLY FINL INC</nameOfIssuer><titleOfClass>COM</titleOfClass>
<cusip>02005N100</cusip><value>105481778</value>
<shrsOrPrnAmt><sshPrnamt>2803875</sshPrnamt><sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt>
<investmentDiscretion>DFND</investmentDiscretion><otherManager>2,4,11</otherManager>
<votingAuthority><Sole>2803875</Sole><Shared>0</Shared><None>0</None></votingAuthority>
</infoTable>
<infoTable><nameOfIssuer>APPLE INC</nameOfIssuer><titleOfClass>COM</titleOfClass>
<cusip>037833100</cusip><value>60000000000</value>
<shrsOrPrnAmt><sshPrnamt>200000000</sshPrnamt><sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt>
<putCall>Put</putCall><investmentDiscretion>SOLE</investmentDiscretion>
<votingAuthority><Sole>200000000</Sole><Shared>0</Shared><None>0</None></votingAuthority>
</infoTable></informationTable>"""


def test_cover_and_information_table() -> None:
    cover = parse_13f_cover(COVER)
    assert cover.manager_name == "Berkshire Hathaway Inc"
    assert cover.period_end == date(2026, 9, 30)
    assert cover.is_amendment is False
    assert cover.table_entry_total == 89
    assert cover.confidential_omitted is False
    rows = parse_13f_information_table(
        INFO,
        manager_cik="0001067983",
        manager_name=cover.manager_name,
        period_end=date(2026, 9, 30),
        filing=filing(),
        is_amendment=False,
        amendment_type=None,
    )
    assert len(rows) == 3
    aggregated = aggregate_positions(rows)
    ally = next(p for p in aggregated if p.cusip == "02005N100")
    assert ally.rows_aggregated == 2
    assert ally.shares == 12_561_737 + 2_803_875
    assert ally.value_unit == "USD"
    assert ally.value_usd == 472_572_546 + 105_481_778
    assert ally.other_managers == ["11", "2", "4"]
    assert ally.period_end == date(2026, 9, 30)
    assert ally.filing_date == date(2026, 11, 16)
    apple = next(p for p in aggregated if p.cusip == "037833100")
    assert apple.put_call == "Put"
    assert apple.weight_pct is not None and apple.weight_pct > 90


def test_value_unit_thousands_before_2023() -> None:
    rows = parse_13f_information_table(
        INFO,
        manager_cik="0001067983",
        manager_name=None,
        period_end=date(2022, 9, 30),
        filing=filing(filed=date(2022, 11, 14), period=date(2022, 9, 30)),
        is_amendment=False,
        amendment_type=None,
    )
    assert rows[0].value_unit == "USD thousands"
    assert rows[0].value_usd == 472_572_546_000


SCHEDULE_13G = """<?xml version="1.0"?>
<edgarSubmission xmlns="http://www.sec.gov/edgar/schedule13g">
<formData><coverPageHeader><amendmentNo>11</amendmentNo>
<eventDateRequiresFilingThisStatement>03/13/2026</eventDateRequiresFilingThisStatement>
<issuerInfo><issuerCik>0000320193</issuerCik><issuerName>Apple Inc</issuerName>
<issuerCusips><issuerCusipNumber>037833100</issuerCusipNumber></issuerCusips>
</issuerInfo></coverPageHeader>
<coverPageHeaderReportingPersonDetails>
<reportingPersonName>The Vanguard Group</reportingPersonName>
<reportingPersonBeneficiallyOwnedNumberOfShares>
<soleVotingPower>0</soleVotingPower><sharedVotingPower>0</sharedVotingPower>
<soleDispositivePower>0</soleDispositivePower>
<sharedDispositivePower>0</sharedDispositivePower>
</reportingPersonBeneficiallyOwnedNumberOfShares>
<reportingPersonBeneficiallyOwnedAggregateNumberOfShares>0</reportingPersonBeneficiallyOwnedAggregateNumberOfShares>
<classPercent>0</classPercent><typeOfReportingPerson>IA</typeOfReportingPerson>
</coverPageHeaderReportingPersonDetails>
<items><item4><amountBeneficiallyOwned>0</amountBeneficiallyOwned>
<classPercent>0</classPercent></item4></items></formData></edgarSubmission>"""


def test_schedule_13g_amendment() -> None:
    result = parse_beneficial_xml(
        SCHEDULE_13G,
        filing(
            form="SCHEDULE 13G/A",
            accession="0000102909-26-000630",
            filed=date(2026, 3, 26),
            period=None,
            url="https://www.sec.gov/Archives/edgar/data/320193/000010290926000630/xslSCHEDULE_13G_X02/primary_doc.xml",
            symbol="AAPL",
            cik="0000320193",
        ),
    )
    assert result.schedule == "13G"
    assert result.is_amendment is True
    assert result.amendment_no == "11"
    assert result.event_date == date(2026, 3, 13)
    assert result.filing_date == date(2026, 3, 26)
    assert result.issuer_cusip == "037833100"
    assert result.reporting_persons[0].name == "The Vanguard Group"
    assert result.reporting_persons[0].class_percent == 0


class FakeProvider:
    def __init__(self, docs: dict[str, str]) -> None:
        self.docs = docs

    def get_sec_filing_text(self, filing: SecFiling) -> SecFilingDocument:
        url = filing.url or ""
        return SecFilingDocument(
            symbol=filing.symbol,
            form_type=filing.form_type,
            filing_date=filing.filing_date,
            url=url,
            text=self.docs.get(url, ""),
            html=self.docs.get(url, ""),
            source="edgar",
            fetched_at=NOW,
        )


def coverage(cik: str) -> SecSubmissionsCoverage:
    return SecSubmissionsCoverage(
        cik=cik, cik_verified=True, scope="recent_only", max_archive_requests=8
    )


class FakeClient:
    """Two Berkshire quarters: Ally trimmed, Apple entered, Chevron exited."""

    def __init__(self) -> None:
        prior_root = "https://www.sec.gov/Archives/edgar/data/1067983/000119312526352200/"
        self.filings = [
            filing(
                accession="0001193125-26-352200",
                filed=date(2026, 8, 14),
                period=date(2026, 6, 30),
                url=prior_root + "xslForm13F_X02/primary_doc.xml",
            ),
            filing(),
        ]
        prior_info = (
            INFO.replace("12561737", "20000000")
            .replace("APPLE INC", "CHEVRON CORP")
            .replace("037833100", "166764100")
        )
        prior_cover = COVER.replace("09-30-2026", "06-30-2026")
        self.docs = {
            ROOT + "primary_doc.xml": COVER,
            ROOT + "0001193125-26-463399-index.html": (
                '<a href="/Archives/edgar/data/1067983/000119312526463399/60471.xml">x</a>'
            ),
            ROOT + "60471.xml": INFO,
            prior_root + "primary_doc.xml": prior_cover,
            prior_root + "0001193125-26-352200-index.html": (
                '<a href="/Archives/edgar/data/1067983/000119312526352200/60471.xml">x</a>'
            ),
            prior_root + "60471.xml": prior_info,
        }

    def get_sec_filing_history(self, symbol: str, **kwargs: Any) -> SecSubmissionsResult:
        return SecSubmissionsResult(
            symbol=symbol,
            cik="0001067983",
            filings=self.filings,
            coverage=coverage("0001067983"),
        )

    def _cached_fetch(self, *, fetch_fn: Any, **kwargs: Any) -> Any:
        return fetch_fn(FakeProvider(self.docs))


def test_manager_quarters_changes_and_concentration() -> None:
    result = build_ownership_changes(FakeClient(), manager_cik="1067983")  # type: ignore[arg-type]
    assert result.manager_cik == "0001067983"
    assert [q.period_end for q in result.quarters] == [date(2026, 9, 30), date(2026, 6, 30)]
    latest = result.quarters[0]
    assert latest.manager_name == "Berkshire Hathaway Inc"
    assert latest.filing_dates == [date(2026, 11, 16)]
    assert latest.top1_pct is not None and latest.top1_pct > 90
    assert latest.hhi is not None and 0 < latest.hhi <= 1
    kinds = {c.cusip: c.kind for c in result.changes}
    assert kinds["037833100"] == "entry"
    assert kinds["166764100"] == "exit"
    assert kinds["02005N100"] == "decrease"
    assert result.change_counts["entry"] == 1
    assert result.coverage.managers_searched == ["0001067983"]
    assert result.coverage.quarters_searched == ["2026-09-30", "2026-06-30"]
    assert result.total_positions == 2
    assert result.positions[0].cusip == "037833100"


def test_caller_positions_drive_comparison() -> None:
    result = build_ownership_changes(
        FakeClient(),  # type: ignore[arg-type]
        inputs={
            "include_provider": False,
            "positions": [
                {
                    "manager": "Caller Fund",
                    "issuer_name": "Apple Inc",
                    "cusip": "037833100",
                    "period_end": "2026-06-30",
                    "shares": 100,
                    "value": 20000,
                    "value_unit": "USD",
                    "source": "caller file",
                    "definition": "quarter-end long shares",
                },
                {
                    "manager": "Caller Fund",
                    "issuer_name": "Apple Inc",
                    "cusip": "037833100",
                    "period_end": "2026-09-30",
                    "shares": 150,
                    "value": 33000,
                    "value_unit": "USD",
                    "source": "caller file",
                    "definition": "quarter-end long shares",
                },
            ],
        },
    )
    assert result.changes[0].kind == "increase"
    assert result.changes[0].share_change == 50
    assert result.positions[0].origin == "caller"
    assert "provider fetching disabled by caller" in result.coverage.unsearched


def test_compare_quarters_unchanged() -> None:
    rows = parse_13f_information_table(
        INFO,
        manager_cik="0001067983",
        manager_name=None,
        period_end=date(2026, 9, 30),
        filing=filing(),
        is_amendment=False,
        amendment_type=None,
    )
    aggregated = aggregate_positions(rows)
    changes, counts = compare_quarters(aggregated, aggregated)
    assert counts == {"unchanged": 2}
    assert all(c.share_change == 0 for c in changes)


def test_validation() -> None:
    with pytest.raises(InvalidArgumentError):
        build_ownership_changes(FakeClient())  # type: ignore[arg-type]
    with pytest.raises(InvalidArgumentError):
        build_ownership_changes(FakeClient(), manager_cik="abc")  # type: ignore[arg-type]
    with pytest.raises(InvalidArgumentError):
        build_ownership_changes(FakeClient(), cusip="123")  # type: ignore[arg-type]
    with pytest.raises(InvalidArgumentError):
        build_ownership_changes(FakeClient(), manager_cik="1067983", quarters=99)  # type: ignore[arg-type]
