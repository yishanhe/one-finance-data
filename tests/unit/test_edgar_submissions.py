"""Unit tests for SEC EDGAR archived submissions manifest and traversal."""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest

from onefinance.core.errors import InvalidArgumentError, ProviderError
from onefinance.core.models import UnsearchedRange
from onefinance.providers.edgar_submissions import (
    SUBMISSIONS_BASE_URL,
    accession_year_window,
    build_filing_url,
    collect_submissions,
    parse_manifest,
    trusted_archive_url,
)

_JPM_CIK = 19617
_JPM_CIK_STR = "0000019617"


def _table(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Build a columnar SEC submissions table from row dicts."""
    columns = (
        "accessionNumber",
        "filingDate",
        "reportDate",
        "acceptanceDateTime",
        "form",
        "primaryDocument",
        "primaryDocDescription",
        "items",
    )
    return {col: [row.get(col, "") for row in rows] for col in columns}


def _row(
    accn: str,
    filed: str,
    form: str,
    *,
    doc: str = "doc.htm",
    report: str = "",
    accepted: str = "",
    desc: str = "",
    items: Any = "",
) -> dict[str, Any]:
    return {
        "accessionNumber": accn,
        "filingDate": filed,
        "reportDate": report,
        "acceptanceDateTime": accepted,
        "form": form,
        "primaryDocument": doc,
        "primaryDocDescription": desc,
        "items": items,
    }


def _high_volume_fixture() -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Synthetic high-volume issuer modeled on JPM: 1 recent 10-K + 6 yearly archives."""
    recent = _table(
        [
            _row(
                "0001628280-26-008131",
                "2026-02-13",
                "10-K",
                doc="jpm-20251231.htm",
                report="2025-12-31",
                accepted="2026-02-13T21:10:00.000Z",
                desc="10-K",
            ),
            _row(
                "0000019617-26-000100",
                "2026-06-01",
                "424B2",
                doc="note.htm",
            ),
        ]
    )
    manifest: list[dict[str, Any]] = []
    archives: dict[str, dict[str, Any]] = {}
    years = [2025, 2024, 2023, 2022, 2021, 2020]
    for seq, year in enumerate(years, start=1):
        name = f"CIK{_JPM_CIK_STR}-submissions-{seq:03d}.json"
        yy = f"{year % 100:02d}"
        rows = [
            _row(
                f"0000019617-{yy}-000270",
                f"{year}-02-14",
                "10-K",
                doc=f"jpm-{year - 1}1231.htm",
                report=f"{year - 1}-12-31",
                accepted=f"{year}-02-14T21:17:07.000Z",
                desc="10-K",
            ),
            _row(
                f"0000019617-{yy}-000500",
                f"{year}-07-15",
                "8-K",
                doc=f"k-{year}.htm",
                items="2.02,9.01",
            ),
        ]
        manifest.append(
            {
                "name": name,
                "filingCount": len(rows),
                "filingFrom": f"{year}-01-01",
                "filingTo": f"{year}-12-31",
            }
        )
        archives[f"{SUBMISSIONS_BASE_URL}{name}"] = _table(rows)
    root = {
        "cik": _JPM_CIK_STR,
        "name": "JPMORGAN CHASE & CO",
        "filings": {"recent": recent, "files": manifest},
    }
    return root, archives


def test_high_volume_issuer_finds_five_ten_ks_and_discloses_remaining() -> None:
    root, archives = _high_volume_fixture()
    fetched: list[str] = []

    def fetch(url: str) -> Any:
        fetched.append(url)
        return archives[url]

    result = collect_submissions(
        "JPM", _JPM_CIK, root, fetch, forms=("10-K",), min_matches=5, max_archive_requests=8
    )
    assert [f.filing_date.year for f in result.filings] == [2026, 2025, 2024, 2023, 2022]
    assert [f.accession for f in result.filings] == [
        "0001628280-26-008131",
        "0000019617-25-000270",
        "0000019617-24-000270",
        "0000019617-23-000270",
        "0000019617-22-000270",
    ]
    assert len(fetched) == 4
    cov = result.coverage
    assert cov.cik == _JPM_CIK_STR and cov.cik_verified
    assert cov.scope == "recent_and_archives"
    assert cov.archives_total == 6 and cov.archives_fetched == 4
    assert cov.request_satisfied and not cov.history_complete and not cov.request_capped
    assert cov.unsearched_ranges == [
        UnsearchedRange(
            start=date(2020, 1, 1),
            end=date(2021, 12, 31),
            reason="target_satisfied",
            archive_count=2,
            archives=[
                f"CIK{_JPM_CIK_STR}-submissions-005.json",
                f"CIK{_JPM_CIK_STR}-submissions-006.json",
            ],
        )
    ]


def test_high_volume_issuer_request_cap_coalesces_unsearched() -> None:
    root, archives = _high_volume_fixture()
    fetched: list[str] = []

    def fetch(url: str) -> Any:
        fetched.append(url)
        return archives[url]

    result = collect_submissions(
        "JPM", _JPM_CIK, root, fetch, forms=("10-K",), min_matches=5, max_archive_requests=2
    )
    assert len(fetched) == 2
    assert [f.filing_date.year for f in result.filings] == [2026, 2025, 2024]
    cov = result.coverage
    assert cov.request_capped and not cov.request_satisfied and not cov.history_complete
    assert "archive_request_cap" in cov.gaps
    assert cov.unsearched_ranges == [
        UnsearchedRange(
            start=date(2020, 1, 1),
            end=date(2023, 12, 31),
            reason="request_cap",
            archive_count=4,
            archives=[f"CIK{_JPM_CIK_STR}-submissions-{i:03d}.json" for i in (3, 4, 5, 6)],
        )
    ]


@pytest.mark.parametrize(
    ("kwargs", "expected_seqs", "expected_years"),
    [
        # Window inside recent -> zero archive calls.
        ({"since": date(2026, 1, 1), "until": date(2026, 12, 31)}, [], [2026]),
        # Historical slice skips newer and older archives.
        ({"since": date(2023, 1, 1), "until": date(2023, 12, 31)}, [3], [2023]),
        # Same-day boundary overlap filing_to == since includes boundary archive.
        ({"since": date(2022, 12, 31), "until": date(2023, 3, 1)}, [3, 4], [2023]),
        # Open-ended until cutoff (R139 style) skips newer archives.
        ({"until": date(2021, 12, 31)}, [5, 6], [2021, 2020]),
    ],
)
def test_date_aware_archive_selection(
    kwargs: dict[str, Any], expected_seqs: list[int], expected_years: list[int]
) -> None:
    root, archives = _high_volume_fixture()
    fetched: list[str] = []

    def fetch(url: str) -> Any:
        fetched.append(url)
        return archives[url]

    result = collect_submissions("JPM", _JPM_CIK, root, fetch, forms=("10-K",), **kwargs)
    assert fetched == [
        f"{SUBMISSIONS_BASE_URL}CIK{_JPM_CIK_STR}-submissions-{i:03d}.json" for i in expected_seqs
    ]
    assert [f.filing_date.year for f in result.filings] == expected_years
    assert result.coverage.unsearched_ranges == []
    assert result.coverage.history_complete


def test_min_matches_same_day_tie_fetches_overlapping_archive() -> None:
    recent = _table(
        [_row("0000019617-25-000001", "2025-06-01", "4", accepted="2025-06-01T20:00:00Z")]
    )
    a1_name = f"CIK{_JPM_CIK_STR}-submissions-001.json"
    a1 = _table([_row("0000019617-25-000002", "2025-06-01", "4", accepted="2025-06-01T21:00:00Z")])
    root = {
        "cik": _JPM_CIK_STR,
        "filings": {
            "recent": recent,
            "files": [
                {
                    "name": a1_name,
                    "filingCount": 1,
                    "filingFrom": "2025-05-01",
                    "filingTo": "2025-06-01",
                }
            ],
        },
    }
    fetched: list[str] = []

    def fetch(url: str) -> Any:
        fetched.append(url)
        return a1

    result = collect_submissions(
        "JPM",
        _JPM_CIK,
        root,
        fetch,
        forms=("4",),
        min_matches=1,
    )
    assert len(fetched) == 1
    assert [f.accession for f in result.filings] == [
        "0000019617-25-000002",
        "0000019617-25-000001",
    ]


@pytest.mark.parametrize(
    ("target", "expected_seqs", "found", "unsearched_reason"),
    [
        # Found in recent -> 0 archive fetches.
        ("0001628280-26-008131", [], True, None),
        # Compact 18-digit form checks padded 2022 window (stops at 004, skips 001/002/005/006).
        ("000001961722000270", [3, 4], True, None),
        # Missing accession checks padded 2022 window (003/004/005) and discloses outside years.
        ("0000019617-22-999999", [3, 4, 5], False, "outside_accession_year"),
    ],
)
def test_accession_aware_selection(
    target: str, expected_seqs: list[int], found: bool, unsearched_reason: str | None
) -> None:
    root, archives = _high_volume_fixture()
    fetched: list[str] = []

    def fetch(url: str) -> Any:
        fetched.append(url)
        return archives[url]

    result = collect_submissions("JPM", _JPM_CIK, root, fetch, accession=target)
    assert fetched == [
        f"{SUBMISSIONS_BASE_URL}CIK{_JPM_CIK_STR}-submissions-{i:03d}.json" for i in expected_seqs
    ]
    assert bool(result.filings) is found
    if unsearched_reason is None:
        assert result.coverage.unsearched_ranges == []
    else:
        assert any(r.reason == unsearched_reason for r in result.coverage.unsearched_ranges)


def test_accession_year_window_handles_1990s_and_year_boundary() -> None:
    assert accession_year_window("0000950123-94-000607", reference_year=2027) == (
        date(1993, 12, 25),
        date(1995, 1, 15),
    )
    assert accession_year_window("0000019617-24-000270", reference_year=2027) == (
        date(2023, 12, 25),
        date(2025, 1, 15),
    )


def test_deduplication_backfill_and_deterministic_order() -> None:
    shared = "0000019617-25-000100"
    recent = _table(
        [
            _row(
                shared,
                "2025-05-10",
                "8-K",
                doc="recent.htm",
                accepted="",
                items=["2.02"],
            ),
            _row("0000019617-25-000102", "2025-05-10", "8-K", accepted="2025-05-10T18:00:00Z"),
        ]
    )
    arch1_rows = [
        _row(
            shared,
            "2025-05-10",
            "8-K",
            doc="arch1.htm",
            report="2025-03-31",
            accepted="2025-05-10T12:00:00Z",
            desc="8-K",
        ),
        _row("0000019617-25-000099", "2025-05-10", "8-K", accepted=""),
    ]
    arch2_rows = [
        _row("0000019617-25-000099", "2025-05-10", "8-K", desc="backfilled"),
        _row("0000019617-25-000101", "2025-05-10", "8-K", accepted="2025-05-10T18:00:00Z"),
    ]
    name1 = f"CIK{_JPM_CIK_STR}-submissions-001.json"
    name2 = f"CIK{_JPM_CIK_STR}-submissions-002.json"
    root = {
        "cik": _JPM_CIK_STR,
        "filings": {
            "recent": recent,
            "files": [
                {
                    "name": name1,
                    "filingCount": 2,
                    "filingFrom": "2025-05-01",
                    "filingTo": "2025-05-10",
                },
                {
                    "name": name2,
                    "filingCount": 2,
                    "filingFrom": "2025-04-01",
                    "filingTo": "2025-05-10",
                },
            ],
        },
    }
    from datetime import UTC, datetime

    stamp = datetime(2026, 6, 1, tzinfo=UTC)
    forward = collect_submissions(
        "JPM",
        _JPM_CIK,
        root,
        lambda u: _table(arch1_rows if name1 in u else arch2_rows),
        include_archives=True,
        fetched_at=stamp,
    )
    backward = collect_submissions(
        "JPM",
        _JPM_CIK,
        root,
        lambda u: _table(list(reversed(arch1_rows if name1 in u else arch2_rows))),
        include_archives=True,
        fetched_at=stamp,
    )
    assert forward.filings == backward.filings
    assert forward.coverage.duplicate_accessions == 2
    assert [f.accession for f in forward.filings] == [
        "0000019617-25-000102",
        "0000019617-25-000101",
        shared,
        "0000019617-25-000099",
    ]
    merged = next(f for f in forward.filings if f.accession == shared)
    assert merged.url and merged.url.endswith("/recent.htm")
    assert merged.period_end == date(2025, 3, 31)
    assert merged.description == "8-K" and merged.items == ["2.02"]
    assert merged.accepted_at is not None


@pytest.mark.parametrize(
    ("outcome", "expected_gap", "expected_reason"),
    [
        ("404", "archive_missing", "archive_missing"),
        ("503", "archive_fetch_failed", "archive_fetch_failed"),
        ("bad_json", "archive_malformed", "archive_malformed"),
        ("bad_cik", "archive_malformed", "archive_malformed"),
        ("bad_count", "archive_incomplete", "archive_incomplete"),
        ("bad_len", "archive_incomplete", "archive_incomplete"),
    ],
)
def test_archive_failure_and_incompleteness_gaps(
    outcome: str, expected_gap: str, expected_reason: str
) -> None:
    root, archives = _high_volume_fixture()
    target_url = f"{SUBMISSIONS_BASE_URL}CIK{_JPM_CIK_STR}-submissions-002.json"

    def fetch(url: str) -> Any:
        if url != target_url:
            return archives[url]
        if outcome == "404":
            raise ProviderError("SYMBOL_NOT_FOUND", "missing", provider="edgar", http_status=404)
        if outcome == "503":
            raise ProviderError("NETWORK_ERROR", "down", provider="edgar", http_status=503)
        if outcome == "bad_json":
            return ["not-a-mapping"]
        if outcome == "bad_cik":
            return {**archives[url], "cik": "0000320193"}
        if outcome == "bad_count":
            bad = {k: v[:1] for k, v in archives[url].items()}
            return bad
        bad = dict(archives[url])
        bad["form"] = bad["form"][:1]
        return bad

    result = collect_submissions(
        "JPM",
        _JPM_CIK,
        root,
        fetch,
        since=date(2023, 1, 1),
        until=date(2025, 12, 31),
        forms=("10-K",),
    )
    assert expected_gap in result.coverage.gaps
    assert not result.coverage.request_satisfied
    assert not result.coverage.history_complete
    assert [r.reason for r in result.coverage.unsearched_ranges] == [expected_reason]
    assert result.coverage.unsearched_ranges[0].start == date(2024, 1, 1)
    assert result.coverage.unsearched_ranges[0].end == date(2024, 12, 31)


def test_non_adjacent_failures_do_not_merge_across_searched_archive() -> None:
    root, archives = _high_volume_fixture()
    bad1 = f"{SUBMISSIONS_BASE_URL}CIK{_JPM_CIK_STR}-submissions-001.json"
    bad3 = f"{SUBMISSIONS_BASE_URL}CIK{_JPM_CIK_STR}-submissions-003.json"

    def fetch(url: str) -> Any:
        if url in (bad1, bad3):
            raise ProviderError("SYMBOL_NOT_FOUND", "missing", provider="edgar", http_status=404)
        return archives[url]

    result = collect_submissions(
        "JPM", _JPM_CIK, root, fetch, since=date(2023, 1, 1), until=date(2025, 12, 31)
    )
    assert [(r.start, r.end, r.reason) for r in result.coverage.unsearched_ranges] == [
        (date(2025, 1, 1), date(2025, 12, 31), "archive_missing"),
        (date(2023, 1, 1), date(2023, 12, 31), "archive_missing"),
    ]


def test_manifest_missing_archives_disabled_and_empty_manifest() -> None:
    no_manifest = {
        "cik": _JPM_CIK_STR,
        "filings": {"recent": _table([_row("0000019617-26-000001", "2026-02-13", "10-K")])},
    }
    missing = collect_submissions(
        "JPM",
        _JPM_CIK,
        no_manifest,
        lambda _: pytest.fail("must not fetch"),
        since=date(2024, 1, 1),
    )
    assert "manifest_missing" in missing.coverage.gaps
    assert missing.coverage.unsearched_ranges[0].reason == "manifest_missing"
    assert not missing.coverage.request_satisfied

    root, _ = _high_volume_fixture()
    disabled = collect_submissions(
        "JPM",
        _JPM_CIK,
        root,
        lambda _: pytest.fail("must not fetch"),
        since=date(2024, 1, 1),
        include_archives=False,
    )
    assert "archives_disabled" in disabled.coverage.gaps
    assert disabled.coverage.unsearched_ranges[0].reason == "archives_not_queried"
    assert not disabled.coverage.request_satisfied

    empty = {
        "cik": _JPM_CIK_STR,
        "filings": {
            "recent": _table([_row("0000019617-26-000001", "2026-02-13", "10-K")]),
            "files": [],
        },
    }
    complete = collect_submissions(
        "JPM", _JPM_CIK, empty, lambda _: pytest.fail("must not fetch"), since=date(2020, 1, 1)
    )
    assert complete.coverage.history_complete and not complete.coverage.gaps


@pytest.mark.parametrize("bad_cik", ["0000320193", 320193, True, "bad-cik", "0000000000"])
def test_root_cik_mismatch_raises(bad_cik: Any) -> None:
    root = {"cik": bad_cik, "filings": {"recent": _table([]), "files": []}}
    with pytest.raises(ProviderError, match="CIK mismatch"):
        collect_submissions("JPM", _JPM_CIK, root, lambda _: pytest.fail("must not fetch"))


def test_missing_root_cik_blocks_archive_fetches() -> None:
    root, _ = _high_volume_fixture()
    del root["cik"]
    result = collect_submissions(
        "JPM", _JPM_CIK, root, lambda _: pytest.fail("must not fetch"), since=date(2024, 1, 1)
    )
    assert not result.coverage.cik_verified
    assert result.coverage.archives_fetched == 0
    assert "unverified_cik" in result.coverage.gaps
    assert all(r.reason == "unverified_cik" for r in result.coverage.unsearched_ranges)


@pytest.mark.parametrize(
    "bad_name",
    [
        f"../CIK{_JPM_CIK_STR}-submissions-001.json",
        "https://evil.example/x.json",
        "CIK0000320193-submissions-001.json",
        f"CIK{_JPM_CIK_STR}-submissions-001.json?x=1",
        f"CIK{_JPM_CIK_STR}-submissions-000.json",
    ],
)
def test_untrusted_archive_paths_rejected_and_not_echoed(bad_name: str) -> None:
    assert trusted_archive_url(bad_name, _JPM_CIK) == (None, None)
    root = {
        "cik": _JPM_CIK_STR,
        "filings": {
            "recent": _table([]),
            "files": [
                {
                    "name": bad_name,
                    "filingCount": 1,
                    "filingFrom": "2024-01-01",
                    "filingTo": "2024-12-31",
                }
            ],
        },
    }
    result = collect_submissions(
        "JPM", _JPM_CIK, root, lambda _: pytest.fail("must not fetch"), include_archives=True
    )
    assert "untrusted_archive_path" in result.coverage.gaps
    assert result.coverage.archives_fetched == 0
    assert result.coverage.unsearched_ranges[0].archives == []
    assert bad_name not in result.model_dump_json()


def test_parse_manifest_dedupes_and_handles_inverted_dates() -> None:
    name = f"CIK{_JPM_CIK_STR}-submissions-001.json"
    present, entries = parse_manifest(
        {
            "files": [
                {"name": name, "filingFrom": "2025-12-31", "filingTo": "2025-01-01"},
                {"name": name, "filingFrom": "2025-01-01", "filingTo": "2025-12-31"},
            ]
        },
        _JPM_CIK,
    )
    assert present and len(entries) == 1
    assert entries[0].filing_from is None and entries[0].issue == "incomplete_manifest_entry"


@pytest.mark.parametrize(
    ("doc", "expected"),
    [
        (
            "xslF345X03/form4.xml",
            f"https://www.sec.gov/Archives/edgar/data/{_JPM_CIK}/000001961724000270/xslF345X03/form4.xml",
        ),
        (
            "jpm-20241231.htm",
            f"https://www.sec.gov/Archives/edgar/data/{_JPM_CIK}/000001961724000270/jpm-20241231.htm",
        ),
        ("../secret.htm", None),
        ("https://evil.example/a.htm", None),
        ("a/b/c.htm", None),
        ("a.htm?x=1", None),
    ],
)
def test_build_filing_url_validation(doc: str, expected: str | None) -> None:
    assert build_filing_url(_JPM_CIK, "0000019617-24-000270", doc) == expected


@pytest.mark.parametrize(
    "kwargs",
    [
        {"since": date(2025, 2, 1), "until": date(2025, 1, 1)},
        {"max_archive_requests": -1},
        {"max_archive_requests": 51},
        {"min_matches": 0},
        {"accession": "bad"},
        {"forms": []},
        {"forms": [""]},
    ],
)
def test_invalid_query_arguments_raise_before_fetch(kwargs: dict[str, Any]) -> None:
    root, _ = _high_volume_fixture()
    with pytest.raises(InvalidArgumentError):
        collect_submissions(
            "JPM", _JPM_CIK, root, lambda _: pytest.fail("must not fetch"), **kwargs
        )
