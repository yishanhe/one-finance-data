"""Plain-text conversion and section extraction for SEC filing documents.

Filings are HTML or inline XBRL (iXBRL). ``filing_text`` turns one into plain
text with one line per block element. ``extract_section`` finds a standard
"Item N" section (for example Item 1A, Risk Factors) in that text.

A filing names every item twice: once in the table of contents and once as
the real heading. Each heading candidate runs to the next "Item" heading, and
the longest span wins, so the short table-of-contents entry loses.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from lxml import html as lxml_html  # type: ignore[import-untyped]

# Each section: the item number and a phrase that must appear in its heading.
# 10-Q items restart in Part II (Part I Item 2 = MD&A, Part II Item 1A = risk
# factors), so the phrase also keeps Part I and Part II items apart.
SECTIONS: dict[str, dict[str, tuple[str, str]]] = {
    "10-K": {
        "financial_statements": ("8", "financial statements"),
        "business": ("1", "business"),
        "risk_factors": ("1a", "risk factors"),
        "legal_proceedings": ("3", "legal proceedings"),
        "mda": ("7", "management"),
        "market_risk": ("7a", "market risk"),
    },
    "10-Q": {
        "financial_statements": ("1", "financial statements"),
        "mda": ("2", "management"),
        "market_risk": ("3", "market risk"),
        "risk_factors": ("1a", "risk factors"),
        "legal_proceedings": ("1", "legal proceedings"),
    },
}

FULL = "full"

_BLOCK_TAGS = {
    "p", "div", "br", "tr", "li", "table", "section", "article",
    "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "dt", "dd",
}  # fmt: skip
_CELL_TAGS = {"td", "th"}
_HIDDEN = re.compile(r"display\s*:\s*none", re.IGNORECASE)
_ITEM_HEADING = re.compile(r"^[ \t]*item[ \t]*(\d{1,2}[a-c]?)\b", re.IGNORECASE | re.MULTILINE)
# A heading line is short; a sentence that starts with "Item 7 ..." is not a heading.
_MAX_HEADING_LINE = 160
# The heading title may sit on the line after "Item 1A." (separate block elements).
_TITLE_WINDOW = 200


@dataclass(frozen=True)
class Section:
    title: str
    text: str

    @property
    def incorporated(self) -> bool:
        # Limit to short, explicit pointers. Long disclosures often contain
        # incidental references to other documents.
        if len(self.text) >= 1500:
            return False
        body = " ".join(self.text.lower().split())
        return bool(
            re.search(
                r"\b(?:(?:is|are) (?:hereby |herein )?|we )"
                r"(?:incorporated|incorporate) (?:herein )?by reference\b",
                body,
            )
        )


def filing_text(document: bytes | str) -> str:
    """Convert a filing's HTML/iXBRL to plain text, one line per block element."""
    root = lxml_html.fromstring(document)
    for element in root.xpath("//script | //style | //*[local-name()='header']"):
        element.drop_tree()
    for element in root.xpath("//*[@style]"):
        if _HIDDEN.search(element.get("style", "")):
            element.drop_tree()
    for element in root.iter():
        tag = element.tag if isinstance(element.tag, str) else ""
        tag = tag.rsplit("}", 1)[-1].lower()
        if tag in _BLOCK_TAGS:
            element.tail = "\n" + (element.tail or "")
        elif tag in _CELL_TAGS:
            element.tail = " " + (element.tail or "")
    raw = root.text_content().replace("\xa0", " ").replace("​", "")
    lines = (" ".join(line.split()) for line in raw.splitlines())
    text = "\n".join(lines)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def extract_section(text: str, item: str, phrase: str) -> Section | None:
    """Return the longest span from an "Item <item>" heading to the next item heading.

    ``phrase`` must appear near the heading (case ignored). Returns ``None`` when
    no heading matches, for example in filings that do not use the standard
    item layout.
    """
    headings = [
        match
        for match in _ITEM_HEADING.finditer(text)
        if len(_line_at(text, match.start())) <= _MAX_HEADING_LINE
    ]
    best: Section | None = None
    for index, match in enumerate(headings):
        if match.group(1).lower() != item:
            continue
        end = next(
            (h.start() for h in headings[index + 1 :] if h.group(1).lower() != item),
            len(text),
        )
        body = text[match.start() : end].strip()
        window = " ".join(body[:_TITLE_WINDOW].lower().split())
        if phrase not in window:
            continue
        if phrase == "financial statements":
            # Avoid Part II litigation prose and standalone contents entries.
            if not re.match(
                r"item\s*\d+[. :–—-]*(?:condensed |consolidated |interim |unaudited )*"
                r"financial statements",
                window,
            ):
                continue
            if re.fullmatch(
                r"item\s*\d+[. :–—-]*financial statements(?: and supplementary data)?[. \d]*",
                " ".join(body.lower().split()),
            ):
                continue
        if best is None or len(body) > len(best.text):
            best = Section(title=_title(body), text=body)
    return best


def _line_at(text: str, position: int) -> str:
    end = text.find("\n", position)
    return text[position : end if end != -1 else len(text)]


def _title(body: str) -> str:
    lines = [line for line in body.splitlines() if line.strip()][:2]
    title = " ".join(lines) if lines and len(lines[0]) < 20 else (lines[0] if lines else "")
    return title[:_MAX_HEADING_LINE]
