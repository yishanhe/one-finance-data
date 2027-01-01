"""Security and issuer evidence stays separate."""

from pathlib import Path
from unittest.mock import Mock

from onefinance.core.client import OneFinanceClient
from onefinance.core.identity import _listing_details, _ratios
from onefinance.core.models import SecFiling, SecFilingSection
from tests.unit.test_research import research_client
from tests.unit.test_valuation import NOW, PROFILE


def identity_client(tmp_path: Path) -> OneFinanceClient:
    client = research_client(tmp_path)
    url = "https://www.sec.gov/Archives/edgar/data/123/123/annual.htm"
    filing = SecFiling(
        symbol="ABC",
        form_type="20-F",
        filing_date=NOW.date(),
        url=url,
        source="edgar",
        fetched_at=NOW,
    )
    doc = SecFilingSection(
        symbol="ABC",
        form_type="20-F",
        filing_date=NOW.date(),
        url=url,
        source="edgar",
        fetched_at=NOW,
        section="full",
        title="20-F",
        offset=0,
        total_chars=100,
        next_offset=None,
        text="Each ADS represents five (5) common shares.",
    )
    profile = PROFILE.model_copy(
        update={
            "exchange": "NYSE",
            "cik": "0000000123",
            "is_adr": True,
            "description": "ABC is a wholly owned subsidiary of XYZ.",
        }
    )
    client.get_info = Mock(return_value=profile)  # type: ignore[method-assign]
    client.get_sec_filings = Mock(return_value=[filing])  # type: ignore[method-assign]
    client.get_sec_filing_section = Mock(return_value=doc)  # type: ignore[method-assign]
    return client


def test_issuer_and_conflicts(tmp_path: Path) -> None:
    with identity_client(tmp_path) as c:
        result = c.get_identity(["abc", "ABC", "XYZ"])
        assert result.shared_issuers == {"0000000123": ["ABC", "XYZ"]}
        row = result.rows[0]
        assert row.ordinary_shares_per_ads == 5
        assert row.warnings == ["possible_subsidiary", "shared_issuer"]
        assert isinstance(c.get_info, Mock)
        c.get_info.return_value = PROFILE.model_copy(update={"cik": "0000000456"})
        mismatch = c.get_identity(["ABC"]).rows[0]
        assert "conflicting_cik" in mismatch.warnings
        assert mismatch.cik is None and mismatch.ordinary_shares_per_ads is None


def test_listing_alias_and_classes() -> None:
    cover = "Class A Common Stock GOOGL Nasdaq\nClass C Capital Stock GOOG Nasdaq"
    assert _listing_details("GOOG", cover)[0] == "C"
    assert _listing_details("GOOGL", cover)[0] == "A"
    classes = "Class A Common Stock\nClass B Common Stock\nBRK.A\nBRK.B"
    klass, proof, aliases = _listing_details("BRK-B", classes)
    assert klass == "B" and proof and aliases == ["BRK.B"]
    assert _listing_details("BRK-C", classes) == (None, None, [])


def test_ambiguous_ratios(tmp_path: Path) -> None:
    text = "Depositary Shares, each representing eight Shares. Each ADS represents 2 shares."
    assert _ratios(text)[0] == {8, 2}
    assert not _ratios("Each ADS represents five (6) shares.")[0]
    with identity_client(tmp_path) as c:
        assert isinstance(c.get_sec_filing_section, Mock)
        doc = c.get_sec_filing_section.return_value
        c.get_sec_filing_section.return_value = doc.model_copy(update={"text": text})
        row = c.get_identity(["ABC"]).rows[0]
        assert row.ordinary_shares_per_ads is None and "ambiguous_ads_ratio" in row.warnings
