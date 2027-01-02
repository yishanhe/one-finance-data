from datetime import UTC, date, datetime
from pathlib import Path
from unittest.mock import patch

import pytest

from onefinance.core.client import OneFinanceClient
from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import SecFiling, SecFilingDocument
from onefinance.providers.edgar import SecEdgarProvider
from tests.unit.test_cli_cache_metadata import invoke
from tests.unit.test_exhibits import FILING, doc


def filing(number: int) -> SecFiling:
    accession = f"0000000123-26-{number:06}"
    folder = accession.replace("-", "")
    return FILING.model_copy(
        update={
            "form_type": "4",
            "accession": accession,
            "cik": "0000000123",
            "accepted_at": datetime(2026, 1, 3, 2, tzinfo=UTC),
            "url": f"https://www.sec.gov/Archives/edgar/data/123/{folder}/xslF345X06/form4.xml",
        }
    )


def transaction(code: str, price: str = "2.15", note: bool = False) -> str:
    base = "derivative" if code == "M" else "nonDerivative"
    direction = "D" if code in ("S", "F") else "A"
    ref = '<footnoteId id="t"/>' if note else ""
    terms = (
        "<conversionOrExercisePrice><value>12</value></conversionOrExercisePrice>"
        if code == "M"
        else ""
    )
    return f"""<{base}Transaction>
        <securityTitle><value>Class A Common Stock</value></securityTitle>{terms}
        <transactionDate><value>2026-01-01</value></transactionDate>
        <transactionCoding><transactionCode>{code}</transactionCode>{ref}</transactionCoding>
        <transactionAmounts>
        <transactionShares><value>10</value></transactionShares>
        <transactionPricePerShare><value>{price}</value></transactionPricePerShare>
        <transactionAcquiredDisposedCode><value>{direction}</value></transactionAcquiredDisposedCode>
        </transactionAmounts>
        <postTransactionAmounts><sharesOwnedFollowingTransaction><value>92</value>
        </sharesOwnedFollowingTransaction></postTransactionAmounts>
        <ownershipNature><directOrIndirectOwnership><value>D</value>
        </directOrIndirectOwnership></ownershipNature></{base}Transaction>"""


def form(
    f: SecFiling,
    owners: list[int],
    rows: str,
    options: str = "",
    issuer: int = 123,
    *,
    amendment: str = "",
    note: str = "Open market shares sold to satisfy tax withholding.",
) -> SecFilingDocument:
    assert f.url
    people = "".join(
        f"""<reportingOwner><reportingOwnerId><rptOwnerCik>{cik}</rptOwnerCik>
      <rptOwnerName>Officer {cik}</rptOwnerName></reportingOwnerId></reportingOwner>"""
        for cik in owners
    )
    revision = (
        (
            f"<dateOfOriginalSubmission>2026-01-02</dateOfOriginalSubmission>"
            f"<remarks>{amendment}</remarks>"
        )
        if amendment
        else ""
    )
    return doc(
        f.url,
        f"""<ownershipDocument><documentType>{"4/A" if amendment else "4"}</documentType>{revision}
      <issuer><issuerCik>{issuer}</issuerCik><issuerTradingSymbol>ABC</issuerTradingSymbol></issuer>
      {people}<aff10b5One>true</aff10b5One><nonDerivativeTable>{rows}</nonDerivativeTable>
      <derivativeTable>{options}</derivativeTable>
      <footnotes>
      <footnote id="t">{note}</footnote>
      </footnotes>
      </ownershipDocument>""",
    )


@pytest.mark.asyncio
async def test_activity_aggregates_before_paging_and_separates_tax_sales(tmp_path: Path) -> None:
    from onefinance.mcp_server import build_server

    def xml(f: SecFiling) -> SecFilingDocument:
        if f.accession == filing(1).accession:
            return form(
                f,
                [1],
                transaction("P")
                + transaction("S", note=True)
                + transaction("F")
                + transaction("A"),
                transaction("M"),
            )
        if f.accession == filing(2).accession:
            return form(f, [2], transaction("P") + transaction("S", "1.05"))
        return form(f, [3, 4], transaction("P"))

    p = SecEdgarProvider()
    with (
        OneFinanceClient(p, cache_dir=tmp_path, audit=False) as c,
        patch.object(p, "get_sec_filings", return_value=[filing(i) for i in (3, 2, 2, 1)]),
        patch.object(p, "get_sec_filing_text", side_effect=xml),
    ):
        page = c.get_insider_activity(
            "ABC", since="2026-01-01", until="2026-01-01", as_of="2026-01-02"
        )
        assert page.net_usd == 54 and page.distinct_owners == 4
        assert page.buyers == 4 and page.sellers == 1 and page.priced_transactions == 4
        assert len(page.clusters) == 1 and page.clusters[0].owner_ciks == [
            "0000000001",
            "0000000002",
        ]
        assert page.code_counts == {"P": 3, "S": 2, "A": 1, "F": 1, "M": 1}
        by_category = {r.category: r for r in page.transactions}
        assert by_category["tax_sale"].footnotes["t"].endswith("tax withholding.")
        assert by_category["tax_sale"].signed_usd is None
        assert by_category["tax_sale"].venue_mentions == ["open_market"]
        assert by_category["sale"].filing_10b5_1 and not by_category["sale"].venue_mentions
        assert page.plan_transactions == 0 and page.plan_net_usd is None
        assert by_category["exercise_or_conversion"].strike == 12
        assert by_category["tax_or_exercise_payment"].shares_after == 92
        assert by_category["grant_or_award"].url.endswith("/000000012326000001/form4.xml")
        assert not c.get_insider_activity("ABC", since="2026-01-02").transactions
        cli = invoke(c, ["insiders", "ABC", "--activity", "--codes", "p", "--limit", "1"])
        assert cli["metadata"]["history_complete"] is False
        assert cli["data"]["next_offset"] == 1 and cli["data"]["net_usd"] == 64.5
        result = await build_server(c).call_tool(
            "get_insider_activity", {"symbol": "ABC", "codes": "P", "offset": 1}
        )
        assert hasattr(result, "structured_content") and result.structured_content
        second = result.structured_content["data"]
        assert second["net_usd"] == 64.5 and second["next_offset"] is None
        assert [r["accession"] for r in second["transactions"]] == [
            filing(i).accession for i in (2, 1)
        ]


def test_missing_prices_amendments_and_unverified_forms_suppress_net(tmp_path: Path) -> None:
    def xml(f: SecFiling) -> SecFilingDocument:
        if f.accession == filing(2).accession:
            return form(f, [1], transaction("S", ""))
        return form(
            f, [1], transaction("P"), issuer=900 if f.accession == filing(4).accession else 123
        )

    reports = [
        filing(1),
        filing(2),
        filing(3).model_copy(update={"form_type": "4/A"}),
        filing(4),
        filing(5).model_copy(update={"accepted_at": None}),
        filing(6).model_copy(update={"accepted_at": datetime(2026, 1, 3, 6, tzinfo=UTC)}),
    ]
    p = SecEdgarProvider()
    with (
        OneFinanceClient(p, cache_dir=tmp_path, audit=False) as c,
        patch.object(p, "get_sec_filings", return_value=reports),
        patch.object(p, "get_sec_filing_text", side_effect=xml),
    ):
        assert c.get_insider_activity("ABC", filings=1).more_filings
        missing = c.get_insider_activity("ABC", filings=2)
        assert missing.unpriced_transactions == 1 and missing.net_usd is None
        amended = c.get_insider_activity("ABC", filings=3, codes="P")
        assert amended.amendments == [filing(3).accession] and amended.net_usd is None
        page = c.get_insider_activity("ABC", as_of="2026-01-02", codes="P")
        assert page.failures == {
            filing(4).accession: "unverified_form",
            filing(5).accession: "missing_acceptance",
        }
        assert (
            page.scanned == [filing(1).accession, filing(2).accession] and page.total_matches == 1
        )
        with pytest.raises(InvalidArgumentError):
            c.get_insider_activity("ABC", codes="P,buy")
        with pytest.raises(InvalidArgumentError):
            c.get_insider_activity("ABC", since="2026-01-03", until="2026-01-01")


@pytest.mark.parametrize(
    ("extra", "reason"),
    [
        ("", None),
        (transaction("S", "9"), "unmatched_or_ambiguous_line"),
        (transaction("A"), "unmatched_or_ambiguous_line"),
    ],
)
def test_amendment_corrects_only_linked_rows_as_of_acceptance(
    tmp_path: Path, extra: str, reason: str | None
) -> None:
    original = filing(1)
    amended = filing(2).model_copy(
        update={
            "form_type": "4/A",
            "filing_date": date(2026, 1, 3),
            "accepted_at": datetime(2026, 1, 3, 20, tzinfo=UTC),
        }
    )

    def xml(f: SecFiling) -> SecFilingDocument:
        if f.form_type == "4/A":
            return form(
                f,
                [1],
                transaction("S", "1", note=True) + extra,
                amendment="Corrects the sale price in the original report.",
                note="This sale was made pursuant to a Rule 10b5-1 trading plan.",
            )
        return form(f, [1], transaction("P", "3") + transaction("S", "2"))

    p = SecEdgarProvider()
    with (
        OneFinanceClient(p, cache_dir=tmp_path, audit=False) as c,
        patch.object(p, "get_sec_filings", return_value=[amended, original]),
        patch.object(p, "get_sec_filing_text", side_effect=xml),
    ):
        assert c.get_insider_activity("ABC", as_of="2026-01-02").net_usd == 10
        result = c.get_insider_activity("ABC", as_of="2026-01-03", limit=1)
        assert result.total_matches == 2
        if reason:
            assert result.unresolved_amendments == {amended.accession: reason}
            assert result.net_usd is None and not result.transactions[0].replaces
        else:
            assert not result.unresolved_amendments
            assert result.net_usd == 20 and result.plan_net_usd == -10
            sale = result.transactions[0]
            assert sale.replaces and sale.replaces.row == 1
            assert sale.replaces.accession == original.accession
            assert sale.plan_footnotes == ["t"] and sale.accession == amended.accession
            partial = c.get_insider_activity("ABC", filings=1)
            assert partial.unresolved_amendments == {amended.accession: "original_not_found"}
            assert partial.more_filings and partial.net_usd is None


@pytest.mark.parametrize("indirect", [False, True])
def test_shared_position_counts_once_without_collapsing_independent_fills(
    tmp_path: Path, indirect: bool
) -> None:
    def xml(f: SecFiling) -> SecFilingDocument:
        row = transaction("P", note=True)
        owners = {filing(1).accession: [1], filing(2).accession: [1, 2], filing(3).accession: [3]}
        if indirect:
            owners[filing(2).accession] = [2]
            if f.accession == filing(1).accession:
                row = row.replace("<value>D</value>", "<value>I</value>").replace(
                    "</ownershipNature>",
                    "<natureOfOwnership><value>By Officer 2</value></natureOfOwnership>"
                    "</ownershipNature>",
                )
        return form(
            f,
            owners[f.accession],
            row,
            note="The purchase was not made under a Rule 10b5-1 trading plan.",
        )

    p = SecEdgarProvider()
    with (
        OneFinanceClient(p, cache_dir=tmp_path, audit=False) as c,
        patch.object(p, "get_sec_filings", return_value=[filing(i) for i in (3, 2, 1)]),
        patch.object(p, "get_sec_filing_text", side_effect=xml),
    ):
        result = c.get_insider_activity("ABC")
        assert result.buyers == 3 and not result.clusters
        assert result.duplicate_reports == 1 and result.priced_transactions == 2
        assert result.net_usd == 43 and result.plan_net_usd is None
        duplicate = result.transactions[-1]
        assert duplicate.duplicate_of and duplicate.duplicate_of.accession == filing(2).accession
        assert duplicate.signed_usd is None
