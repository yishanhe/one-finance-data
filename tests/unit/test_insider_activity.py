from collections.abc import Callable, Collection
from datetime import UTC, date, datetime
from pathlib import Path
from unittest.mock import patch

import pytest

from onefinance.core.client import OneFinanceClient
from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import (
    SecFiling,
    SecFilingDocument,
    SecSubmissionsCoverage,
    SecSubmissionsResult,
    UnsearchedRange,
)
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


def submissions(
    reports: list[SecFiling],
    *,
    unsearched: list[UnsearchedRange] | None = None,
    satisfied: bool = True,
) -> Callable[..., SecSubmissionsResult]:
    """Emulate the R132 archive search over a fixed filing list."""

    def fetch(
        symbol: str,
        *,
        forms: Collection[str] | None = None,
        since: date | None = None,
        until: date | None = None,
        accession: str | None = None,
        min_matches: int | None = None,
        include_archives: bool | None = None,
        max_archive_requests: int = 8,
    ) -> SecSubmissionsResult:
        rows, seen = [], set()
        for f in reports:
            if forms and f.form_type.upper() not in {x.upper() for x in forms}:
                continue
            if since and f.filing_date < since or until and f.filing_date > until:
                continue
            if f.accession in seen:
                continue
            seen.add(f.accession)
            rows.append(f)
        ranges = unsearched
        if ranges is None:
            ranges = (
                [UnsearchedRange(reason="target_satisfied", archive_count=1)]
                if min_matches and len(rows) > min_matches
                else []
            )
        coverage = SecSubmissionsCoverage(
            cik="0000000123",
            cik_verified=True,
            scope="recent_and_archives" if max_archive_requests else "recent_only",
            max_archive_requests=max_archive_requests,
            request_satisfied=satisfied,
            history_complete=satisfied and not ranges,
            gaps=[] if satisfied else ["archive_fetch_failed"],
            unsearched_ranges=ranges,
        )
        return SecSubmissionsResult(
            symbol=symbol, cik="0000000123", filings=rows, coverage=coverage
        )

    return fetch


def transaction(code: str, price: str = "2.15", note: bool = False, after: str = "92") -> str:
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
        <postTransactionAmounts><sharesOwnedFollowingTransaction><value>{after}</value>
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
        patch.object(
            p, "get_sec_submissions", side_effect=submissions([filing(i) for i in (3, 2, 2, 1)])
        ),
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
        assert cli["metadata"]["history_complete"] is True
        assert cli["metadata"]["submissions_coverage"]["scope"] == "recent_and_archives"
        assert cli["data"]["coverage"]["unsearched_ranges"] == []
        assert cli["data"]["ownership_snapshot"]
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
        patch.object(p, "get_sec_submissions", side_effect=submissions(reports)),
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
        with pytest.raises(InvalidArgumentError):
            c.get_insider_activity("ABC", max_archives=51)
        with pytest.raises(InvalidArgumentError):
            c.get_insider_activity("ABC", max_archives=-1)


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
        patch.object(p, "get_sec_submissions", side_effect=submissions([amended, original])),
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
            assert partial.paged_originals == [original.accession]
            assert partial.more_filings
            assert partial.coverage.unsearched_ranges[0].reason == "target_satisfied"
            if reason:
                assert partial.unresolved_amendments == {amended.accession: reason}
                assert partial.net_usd is None
            else:
                assert not partial.unresolved_amendments and partial.net_usd == 20
                snapshot = partial.ownership_snapshot[0]
                assert snapshot.revision_status == "revised"
                assert snapshot.accession == amended.accession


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
        patch.object(
            p, "get_sec_submissions", side_effect=submissions([filing(i) for i in (3, 2, 1)])
        ),
        patch.object(p, "get_sec_filing_text", side_effect=xml),
    ):
        result = c.get_insider_activity("ABC")
        assert result.buyers == 3 and not result.clusters
        assert result.duplicate_reports == 1 and result.priced_transactions == 2
        assert result.net_usd == 43 and result.plan_net_usd is None
        duplicate = result.transactions[-1]
        assert duplicate.duplicate_of and duplicate.duplicate_of.accession == filing(2).accession
        assert duplicate.signed_usd is None


def test_unsearched_archive_range_disclosed_and_suppresses_net(tmp_path: Path) -> None:
    gap = UnsearchedRange(
        start=date(2019, 1, 1),
        end=date(2020, 12, 31),
        reason="archive_fetch_failed",
        archive_count=2,
    )
    p = SecEdgarProvider()
    with (
        OneFinanceClient(p, cache_dir=tmp_path, audit=False) as c,
        patch.object(
            p,
            "get_sec_submissions",
            side_effect=submissions([filing(1)], unsearched=[gap], satisfied=False),
        ),
        patch.object(
            p, "get_sec_filing_text", side_effect=lambda f: form(f, [1], transaction("P"))
        ),
    ):
        page = c.get_insider_activity("ABC", since="2019-01-01", as_of="2026-01-02")
        assert page.coverage.unsearched_ranges == [gap]
        assert page.more_filings and page.net_usd is None
        assert page.metadata()["history_complete"] is False
        assert page.metadata()["submissions_coverage"]["gaps"] == ["archive_fetch_failed"]


def test_ownership_snapshot_chain_and_unresolved_revision(tmp_path: Path) -> None:
    amended = filing(3).model_copy(
        update={
            "form_type": "4/A",
            "filing_date": date(2026, 1, 3),
            "accepted_at": datetime(2026, 1, 3, 20, tzinfo=UTC),
        }
    )

    def xml(f: SecFiling) -> SecFilingDocument:
        if f.accession == filing(1).accession:
            return form(f, [1], transaction("P", after="100"))
        if f.accession == filing(2).accession:
            return form(f, [1], transaction("S", after="90"))
        return form(
            f,
            [1],
            transaction("S", "9", after="80") + transaction("A"),
            amendment="Corrects the sale price in the original report.",
        )

    p = SecEdgarProvider()
    with (
        OneFinanceClient(p, cache_dir=tmp_path, audit=False) as c,
        patch.object(p, "get_sec_submissions", side_effect=submissions([filing(2), filing(1)])),
        patch.object(p, "get_sec_filing_text", side_effect=xml),
    ):
        snapshot = c.get_insider_activity("ABC").ownership_snapshot[0]
        assert snapshot.shares_after == 90 and snapshot.chain_status == "consistent"
        assert snapshot.revision_status == "as_filed" and snapshot.cross_checked
    with (
        OneFinanceClient(p, cache_dir=tmp_path / "b", audit=False) as c,
        patch.object(
            p,
            "get_sec_submissions",
            side_effect=submissions([amended, filing(2)]),
        ),
        patch.object(p, "get_sec_filing_text", side_effect=xml),
    ):
        page = c.get_insider_activity("ABC")
        assert page.unresolved_amendments == {amended.accession: "unmatched_or_ambiguous_line"}
        snapshot = page.ownership_snapshot[0]
        assert snapshot.revision_status == "unresolved_amendment"
        assert not snapshot.cross_checked and snapshot.shares_after == 90
