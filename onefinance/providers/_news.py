"""Provider page evidence before issuer filtering or article deduplication."""

from typing import Any

from onefinance.core.models import NewsArticle
from onefinance.providers._utils import _safe_float


class NewsBatch(list[NewsArticle]):
    """Transport-only page. Never expose or persist a provider continuation."""

    def __init__(self, raw_count: int):
        super().__init__()
        self.raw_count = raw_count
        self.next_cursor: str | None = None
        self.invalid_cursor = False
        self.rejected_tags = 0


def event_fields(item: dict[str, Any]) -> dict[str, Any]:
    """Only accept explicit news event labels and unit-bearing measurements."""
    label, unit = item.get("event_type"), item.get("impact_unit")
    fields: dict[str, Any] = {}
    if isinstance(label, str) and label.strip():
        fields["event_type"] = label
    if isinstance(unit, str) and unit.strip() and not isinstance(item.get("impact"), bool):
        impact = _safe_float(item.get("impact"))
        if impact is not None:
            fields.update(impact=impact, impact_unit=unit)
    return fields
