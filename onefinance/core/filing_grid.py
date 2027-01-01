"""Stable zero-based coordinates for visible SEC HTML and inline XBRL cells."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from lxml import html  # type: ignore[import-untyped]

from onefinance.core.models import FinanceModel


class Cell(FinanceModel):
    row: int
    column: int
    rowspan: int
    colspan: int
    text: str
    facts: list[dict[str, str]]


@dataclass
class Grid:
    number: int
    rows: list[list[Cell]]
    title: str
    notes: list[str]

    def headings(self, row: int, column: int) -> list[str]:
        return [
            c.text
            for cells in self.rows[:row]
            for c in cells
            if c.column <= column < c.column + c.colspan
            and re.search(r"[a-zA-Z]|^(?:19|20)\d\d$", c.text)
        ]


def cell_amount(cells: list[Cell], column: int) -> float | None:
    cell = next((c for c in cells if c.column <= column < c.column + c.colspan), None)
    if not cell:
        return None
    value = cell.text.replace(",", "").replace("$", "").replace(" ", "").replace("−", "-")
    if value in {"—", "–", "-"}:
        return 0.0
    if not re.fullmatch(r"(?:[+-]?\d+(?:\.\d+)?|\(\d+(?:\.\d+)?\))", value):
        return None
    return -float(value[1:-1]) if value.startswith("(") else float(value)


def column_period(header: str) -> tuple[str | None, date | None]:
    kind = None
    if re.search(r"(three months|quarter|13 weeks) ended", header, re.I):
        kind = "quarterly"
    elif re.search(r"(year|twelve months|5[23] weeks) ended", header, re.I):
        kind = "annual"
    dates = re.findall(r"\b([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s*(20\d\d)\b", header)
    if dates:
        month, day, year = dates[-1]
        try:
            return kind, datetime.strptime(f"{month[:3]} {day} {year}", "%b %d %Y").date()
        except ValueError:
            pass
    return kind, None


def _text(node: Any) -> str:
    return " ".join(node.text_content().replace("\u200b", "").split())


def _span(value: str | None) -> int:
    return (
        int(value)
        if value and value.isdigit() and value.isascii() and len(value) <= 3 and int(value) > 0
        else 1
    )


def _references(root: Any) -> dict[str, dict[str, str]]:
    """Resolve iXBRL references before removing the hidden header."""
    refs: dict[str, dict[str, str]] = {}
    for node in root.xpath("//*[@id]"):
        key = node.get("id")
        if node.tag == "xbrli:context":
            details = {}
            for child in node.iterdescendants():
                if child.tag in ("xbrli:startdate", "xbrli:enddate", "xbrli:instant"):
                    details[child.tag.split(":")[1]] = _text(child)
                elif child.tag == "xbrli:identifier":
                    details["identifier"] = _text(child)
                elif child.get("dimension"):
                    details["dimension:" + child.get("dimension")] = _text(child)
            refs[key] = details
        elif node.tag == "xbrli:unit":
            numerator: list[str] = []
            denominator: list[str] = []
            for measure in node.iter("xbrli:measure"):
                units = (
                    denominator if measure.getparent().tag == "xbrli:unitdenominator" else numerator
                )
                units.append(_text(measure))
            if numerator:
                divisor = "/" + "*".join(denominator) if denominator else ""
                refs[key] = {"unit": "*".join(numerator) + divisor}
        elif node.tag == "ix:footnote":
            refs[key] = {"footnote": _text(node)}
    for link in root.iter("ix:relationship"):
        for src in link.get("fromrefs", "").split():
            for dest in link.get("torefs", "").split():
                note = refs.get(dest, {}).get("footnote")
                if note:
                    refs.setdefault(src, {})["footnote:" + dest] = note
    return refs


def _context(table: Any) -> tuple[str, list[str]]:
    captions = table.xpath("./caption")
    anchor = table
    # SEC prospectuses can nest a single table in several layout divs.
    while (
        anchor.getparent() is not None
        and anchor.getparent().tag in ("div", "ix:nonnumeric")
        and not any(_text(s) or s.tag == "table" for s in anchor.itersiblings(preceding=True))
        and not (anchor.getparent().text or "").strip()
    ):
        anchor = anchor.getparent()
    title = _text(captions[0]) if captions else ""
    if not title:
        for prev in anchor.itersiblings(preceding=True):
            if prev.tag == "table" or prev.xpath(".//table"):
                break
            label = " ".join(" ".join(prev.itertext()).split())
            if label:
                title = (label + " " + title).strip()
                if not label.startswith("(") or len(title) > 200:
                    break
    notes = [_text(n) for n in table.xpath("./tfoot")]
    for n in anchor.itersiblings():
        if n.tag == "table" or n.xpath(".//table") or len(notes) >= 10:
            break
        text = _text(n)
        if text and not re.match(r"^(?:\(\w+\)|\*|\d+[.)]|Notes?\b)", text, re.I):
            break
        if text:
            notes.append(text[:1000])
    return title[:500], notes


def inline_amount(fact: dict[str, str]) -> float | None:
    if fact.get("xsi:nil") in ("true", "1") or "numeric_text" not in fact:
        return None
    fmt = fact.get("format", "").split(":")[-1]
    if fmt in ("fixed-zero", "zerodash"):
        return 0.0
    if fmt not in ("", "num-dot-decimal", "numdotdecimal"):
        return None
    value = fact["numeric_text"].replace(" ", "")
    scale = fact.get("scale", "0")
    if not re.fullmatch(r"(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?", value):
        return None
    if (
        not re.fullmatch(r"-?\d{1,2}", scale)
        or len(value) > 40
        or fact.get("sign", "") not in ("", "-")
    ):
        return None
    amount = Decimal(value.replace(",", "")).scaleb(int(scale))
    return float(-amount if fact.get("sign") else amount)


def _inline_fact(node: Any, refs: dict[str, dict[str, str]]) -> dict[str, str]:
    fact = {
        k: node.get(k)
        for k in (
            "format",
            "xsi:nil",
            "name",
            "contextref",
            "unitref",
            "scale",
            "decimals",
            "sign",
            "id",
        )
        if node.get(k)
    }
    if node.tag == "ix:nonfraction":
        fact["numeric_text"] = _text(node)
    for attr in ("contextref", "unitref", "id"):
        fact.update(refs.get(fact.get(attr, ""), {}))
    return fact


def grids(
    markup: str, *, resolve_facts: bool = False, outside: list[dict[str, str]] | None = None
) -> Iterator[Grid]:
    # EDGAR sometimes includes an XML encoding declaration on decoded HTML.
    root = html.fromstring(
        re.sub(r"^\s*<\?xml[^>]*\?>", "", markup), parser=html.HTMLParser(remove_comments=True)
    )
    refs = _references(root) if resolve_facts else {}
    for node in root.xpath(
        "//script|//style|//*[local-name()='ix:header' or local-name()='ix:hidden']"
        "|//*[@style]|//*[@hidden]"
    ):
        if (
            node.get("hidden") is not None
            or node.tag in ("script", "style", "ix:header", "ix:hidden")
            or re.search(r"display\s*:\s*none", node.get("style", ""), re.I)
        ):
            node.drop_tree()
    if outside is not None:
        outside.extend(
            _inline_fact(node, refs)
            for node in root.iter("ix:nonfraction")
            if next(node.iterancestors("table"), None) is None
        )
    for i, table in enumerate(root.xpath("//table")):
        rows = []
        occupied: dict[int, int] = {}
        for r, tr in enumerate(table.xpath("./tr|./thead/tr|./tbody/tr|./tfoot/tr")):
            col = 0
            cells = []
            for td in tr.xpath("./td|./th"):
                while occupied.get(col, 0) > r:
                    col += 1
                rs, cs = _span(td.get("rowspan")), _span(td.get("colspan"))
                if rs > 1:
                    for j in range(col, col + cs):
                        occupied[j] = r + rs
                value = _text(td) if not td.xpath(".//table") else ""
                if value:
                    facts = []
                    for node in td.xpath(".//*[@contextref]"):
                        facts.append(_inline_fact(node, refs))
                    cells.append(
                        Cell(row=r, column=col, rowspan=rs, colspan=cs, text=value, facts=facts)
                    )
                col += cs
            rows.append(cells)
        title, notes = _context(table)
        if any(rows):
            yield Grid(i, rows, title, notes)
