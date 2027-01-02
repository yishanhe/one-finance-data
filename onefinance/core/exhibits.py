"""Select EDGAR documents by accession and links from that accession's SEC index."""

from __future__ import annotations

import re
from datetime import datetime
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urljoin, urlsplit

from lxml import html  # type: ignore[import-untyped]

from onefinance.cache.keys import make_key
from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import InsufficientDataError, InvalidArgumentError
from onefinance.core.models import FinanceModel, SecFiling, SecFilingDocument

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient


class Attachment(FinanceModel):
    sequence: str
    exhibit: str
    description: str
    url: str
    readable: bool


class ExhibitPage(FinanceModel):
    filing: SecFiling
    index_url: str
    attachments: list[Attachment]
    item: str | None
    exhibit: str | None
    url: str
    text: str
    offset: int
    next_offset: int | None
    total_chars: int
    fetched_at: datetime

    def metadata(self) -> dict[str, Any]:
        return dict(
            sources=["edgar"],
            data_quality="complete" if self.filing.accepted_at and self.filing.items else "partial",
        )


def document(
    client: OneFinanceClient,
    filing: SecFiling,
    url: str,
    no_cache: bool,
    *,
    provider: str | None = "edgar",
    ttl: int | None = None,
) -> SecFilingDocument:
    home = (filing.url or "").rsplit("/", 1)[0] + "/"
    if (
        not re.fullmatch(r"https://www\.sec\.gov/Archives/edgar/data/\d+/\d{18}/", home)
        or not url.startswith(home)
        or not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*\.(?:html?|txt)", url[len(home) :], re.I)
    ):
        raise InvalidArgumentError("Expected an HTML or text file within this SEC accession.")
    return client._cached_fetch(
        cache_key=make_key("sec_filing_html", url=url, symbol=filing.symbol),
        endpoint="sec_filing_text",
        provider_name=provider,
        ttl=ttl,
        no_cache=no_cache,
        symbol=filing.symbol,
        fetch_fn=lambda p: p.get_sec_filing_text(filing.model_copy(update={"url": url})),
    )


def attachments(index: SecFilingDocument) -> list[Attachment]:
    if not index.html:
        raise InsufficientDataError("Missing SEC filing index.")
    home = index.url.rsplit("/", 1)[0] + "/"
    result = []
    for tr in html.fromstring(index.html).xpath("//tr[td]"):
        cells = tr.xpath("./td")
        if len(cells) < 4:
            continue
        kind = cells[3].text_content().strip().upper()
        links = cells[2].xpath(".//a/@href")
        if not kind.startswith("EX-") or not links:
            continue
        href = links[0]
        if href.startswith("/ix?"):
            href = parse_qs(urlsplit(href).query).get("doc", [""])[0]
        url = urljoin(index.url, href)
        if not url.startswith(home) or not re.fullmatch(
            r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", url[len(home) :]
        ):
            continue
        result.append(
            Attachment(
                sequence=cells[0].text_content().strip(),
                exhibit=kind,
                description=" ".join(cells[1].text_content().split()),
                url=url,
                readable=url.lower().endswith((".htm", ".html", ".txt")),
            )
        )
    return result


def select_filing(
    client: OneFinanceClient,
    symbol: str,
    form: str,
    accession: str | None,
    item: str | None,
    no_cache: bool,
) -> SecFiling:
    from onefinance.core.client import _pick_filing

    rows = client.get_sec_filings(
        normalize_symbol(symbol), form=form, provider="edgar", no_cache=no_cache
    )
    rows = client._with_archived(rows, symbol, form, accession, no_cache)
    if item:
        rows = [r for r in rows if item in r.items]
    filing, _ = _pick_filing(rows, accession)
    if not filing or not filing.url or not filing.accession:
        raise InsufficientDataError(
            "No matching EDGAR filing. Pass accession to search older SEC archives."
        )
    return filing


def load_exhibit(
    client: OneFinanceClient,
    symbol: str,
    accession: str | None,
    item: str | None,
    exhibit: str | None,
    no_cache: bool,
) -> tuple[SecFiling, SecFilingDocument, list[Attachment], SecFilingDocument]:
    filing = select_filing(client, symbol, "8-K", accession, item, no_cache)
    assert filing.url
    index_url = filing.url.rsplit("/", 1)[0] + f"/{filing.accession}-index.html"
    index = document(client, filing, index_url, no_cache)
    links = attachments(index)
    url = filing.url
    if exhibit:
        matches = [a for a in links if a.exhibit == exhibit.upper() and a.readable]
        if len(matches) != 1:
            raise InsufficientDataError("Expected one readable exhibit of that type.")
        url = matches[0].url
    return filing, index, links, document(client, filing, url, no_cache)


def earnings_release(
    client: OneFinanceClient,
    symbol: str,
    release: str,
    exhibit: str | None,
    no_cache: bool,
) -> tuple[SecFiling, SecFilingDocument]:
    """Pin one Item 2.02 document before interpreting tables or guidance."""
    accession = None if release.strip().lower() == "latest" else release.strip()
    if accession is not None and not re.fullmatch(r"(?:\d{10}-\d{2}-\d{6}|\d{18})", accession):
        raise InvalidArgumentError("Use latest or an SEC accession for release.")
    name = "EX-99.1" if exhibit is None else exhibit.strip().upper()
    if not name:
        raise InvalidArgumentError("Select a named release exhibit.")
    filing, _, _, doc = load_exhibit(client, symbol, accession, "2.02", name, no_cache)
    return filing, doc


def build_exhibits(
    client: OneFinanceClient,
    symbol: str,
    *,
    accession: str | None,
    item: str | None,
    exhibit: str | None,
    offset: int,
    max_chars: int,
    no_cache: bool,
) -> ExhibitPage:
    from onefinance.core.client import _text_page

    if (
        offset < 0
        or not 1 <= max_chars <= 50000
        or (item is not None and not re.fullmatch(r"\d{1,2}\.\d{2}", item))
    ):
        raise InvalidArgumentError(
            "Choose an 8-K item such as 2.02, offset >= 0 and 1–50000 characters."
        )
    f, index, links, doc = load_exhibit(client, symbol, accession, item, exhibit, no_cache)
    body = doc.text
    if item and not exhibit:
        headings = list(re.finditer(r"(?im)^\s*item\s+(\d{1,2}\.\d{2})\b", body))
        spans = [
            body[m.start() : headings[i + 1].start() if i + 1 < len(headings) else None].strip()
            for i, m in enumerate(headings)
            if m[1] == item
        ]
        if not spans:
            raise InsufficientDataError(
                "No matching item heading. Request the accession without an item filter."
            )
        body = max(spans, key=len)
    if offset > len(body):
        raise InvalidArgumentError("Offset exceeds the document length.")
    text, next_offset = _text_page(body, offset, max_chars)
    return ExhibitPage(
        filing=f,
        index_url=index.url,
        attachments=links,
        item=item,
        exhibit=exhibit,
        url=doc.url,
        text=text,
        offset=offset,
        next_offset=next_offset,
        total_chars=len(body),
        fetched_at=min(f.fetched_at, index.fetched_at, doc.fetched_at),
    )
