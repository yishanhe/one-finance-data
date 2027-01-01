"""Stable zero-based coordinates for visible SEC HTML and inline XBRL cells."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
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


def _text(node: Any) -> str:
    return " ".join(node.text_content().replace("\u200b", "").split())


def _span(value: str | None) -> int:
    return (
        int(value)
        if value and value.isdigit() and value.isascii() and len(value) <= 3 and int(value) > 0
        else 1
    )


def grids(markup: str) -> Iterator[Grid]:
    root = html.fromstring(markup)
    for node in root.xpath(
        "//script|//style|//*[local-name()='ix:header' or local-name()='ix:hidden']|//*[@style]"
    ):
        if node.tag in ("script", "style", "ix:header", "ix:hidden") or re.search(
            r"display\s*:\s*none", node.get("style", ""), re.I
        ):
            node.drop_tree()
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
                    facts = [
                        {
                            k: n.get(k)
                            for k in (
                                "name",
                                "contextref",
                                "unitref",
                                "scale",
                                "decimals",
                                "sign",
                                "id",
                            )
                            if n.get(k)
                        }
                        for n in td.xpath(".//*[@contextref]")
                    ]
                    cells.append(
                        Cell(row=r, column=col, rowspan=rs, colspan=cs, text=value, facts=facts)
                    )
                col += cs
            rows.append(cells)
        captions = table.xpath("./caption")
        title = _text(captions[0]) if captions else ""
        prev = table.getprevious()
        if not title and prev is not None and prev.tag != "table":
            title = _text(prev)[:300]
        notes: list[str] = []
        for n in table.itersiblings():
            if n.tag == "table" or len(notes) >= 10:
                break
            text = _text(n)
            if text and not re.match(r"^(?:\(\w+\)|\*|\d+[.)]|Note\b)", text, re.I):
                break
            if text:
                notes.append(text[:1000])
        if any(rows):
            yield Grid(i, rows, title, notes)
