"""Daily discussion from caller-supplied, issuer-tagged observations."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import UTC, date, datetime
from itertools import pairwise
from typing import Annotated, Any, Literal, Self

from pydantic import (
    AnyHttpUrl,
    AwareDatetime,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import InvalidArgumentError
from onefinance.core.membership import Day
from onefinance.core.models import FinanceModel, Symbol

Label = Annotated[str, Field(min_length=1)]
type Group = Literal["retail", "institutional"]
type Tone = Literal["bullish", "neutral", "bearish"]


class Post(FinanceModel):
    source: Label
    post_id: Label
    symbol: Symbol
    published_at: AwareDatetime
    contributor_id: Label | None = None
    text: str | None = None
    tone: Tone | None = None
    method: Label | None = None
    group: Group | None = None
    group_url: AnyHttpUrl | None = None

    @field_validator("symbol", mode="before")
    @classmethod
    def uppercase(cls, value: Any) -> Any:
        return value.upper() if isinstance(value, str) else value

    @field_validator("published_at", mode="before")
    @classmethod
    def publication(cls, value: object) -> datetime:
        if isinstance(value, str):
            value = datetime.fromisoformat(value)
        if not isinstance(value, datetime) or value.tzinfo is None:
            raise ValueError("Supply an ISO timestamp with a UTC offset.")
        try:
            return value.astimezone(UTC)
        except OverflowError as exc:
            raise ValueError("Publication is outside the UTC date range.") from exc

    @model_validator(mode="after")
    def provenance(self) -> Self:
        if bool(self.tone) != bool(self.method):
            raise ValueError("Supply tone and method together.")
        if bool(self.group) != bool(self.group_url) or (self.group and not self.contributor_id):
            raise ValueError("A group requires a contributor_id and a supporting group_url.")
        return self


class SocialInput(FinanceModel):
    since: Day
    until: Day
    posts: list[Post]


class ToneScore(FinanceModel):
    source: str
    method: str
    sample_size: int
    bullish: int
    neutral: int
    bearish: int
    net_tone: float


class Discussion(FinanceModel):
    mentions: int
    unique_contributors: int
    anonymous_mentions: int
    unscored: int
    scores: list[ToneScore]
    cited_group_mentions: dict[Group, int] | None
    unclassified: int


class SocialDay(Discussion):
    day: date
    post_ids: dict[str, list[str]]


class SocialReport(FinanceModel):
    symbol: Symbol
    since: date
    until: date
    timezone: str = "UTC"
    input_rows: int
    other_symbols: int
    outside_window: int
    duplicates_removed: int
    summary: Discussion
    daily: list[SocialDay]
    missing_days: int
    unobserved_dates: list[dict[str, date]]
    group_citations: list[dict[str, str]]
    scoring: str = "(bullish - bearish) / sample_size per source and method, including neutral"
    deduplication: str = "source and post_id per symbol"

    def metadata(self) -> dict[str, Any]:
        return dict(
            sources=["caller"],
            cache_status="bypass",
            coverage="supplied_posts",
            data_quality="partial",
            group_verification="caller_citations_only" if self.group_citations else None,
        )


def _counts(rows: list[Post]) -> Discussion:
    scores: dict[tuple[str, str], Counter[Tone]] = defaultdict(Counter)
    contributors = set()
    groups: Counter[Group] = Counter()
    for row in rows:
        if row.contributor_id:
            contributors.add((row.source, row.contributor_id))
        if row.group:
            groups[row.group] += 1
        if row.tone and row.method:
            scores[row.source, row.method][row.tone] += 1
    return Discussion(
        mentions=len(rows),
        unique_contributors=len(contributors),
        anonymous_mentions=sum(row.contributor_id is None for row in rows),
        unscored=sum(row.tone is None for row in rows),
        scores=[
            ToneScore(
                source=source,
                method=method,
                sample_size=counts.total(),
                bullish=counts["bullish"],
                neutral=counts["neutral"],
                bearish=counts["bearish"],
                net_tone=(counts["bullish"] - counts["bearish"]) / counts.total(),
            )
            for (source, method), counts in sorted(scores.items())
        ],
        cited_group_mentions=dict(groups) or None,
        unclassified=len(rows) - groups.total(),
    )


def build_social(symbol: str, inputs: dict[str, Any]) -> SocialReport:
    sym = normalize_symbol(symbol)
    try:
        packet = SocialInput.model_validate(inputs)
    except ValidationError as exc:
        error = exc.errors(include_input=False, include_url=False)[0]
        path = ".".join(map(str, error["loc"])) or "inputs"
        raise InvalidArgumentError(f"Invalid {path}. {error['msg']}") from exc
    if packet.until < packet.since:
        raise InvalidArgumentError("since must not follow until.")
    seen: dict[tuple[str, str], Post] = {}
    authors: dict[tuple[str, str], Group] = {}
    by_day: dict[date, list[Post]] = defaultdict(list)
    citations = []
    duplicates = other = outside = 0
    for row in packet.posts:
        if row.symbol != sym:
            other += 1
            continue
        key = row.source, row.post_id
        if key in seen:
            if seen[key] != row:
                raise InvalidArgumentError("Conflicting observations for one source and post_id.")
            duplicates += 1
            continue
        seen[key] = row
        day = row.published_at.date()
        if not packet.since <= day <= packet.until:
            outside += 1
            continue
        by_day[day].append(row)
        if row.group and row.contributor_id and row.group_url:
            author = row.source, row.contributor_id
            if authors.setdefault(author, row.group) != row.group:
                raise InvalidArgumentError("Conflicting group citations for one contributor.")
            citations.append(
                dict(
                    source=row.source, post_id=row.post_id, group=row.group, url=str(row.group_url)
                )
            )
    daily = []
    for day, rows in sorted(by_day.items()):
        ids: dict[str, list[str]] = defaultdict(list)
        for item in rows:
            ids[item.source].append(item.post_id)
        daily.append(SocialDay(day=day, post_ids=ids, **_counts(rows).model_dump()))
    start = packet.since.toordinal()
    end = packet.until.toordinal()
    observed = [start - 1, *(item.day.toordinal() for item in daily), end + 1]
    gaps = [
        dict(since=date.fromordinal(left + 1), until=date.fromordinal(right - 1))
        for left, right in pairwise(observed)
        if right - left > 1
    ]
    return SocialReport(
        symbol=sym,
        since=packet.since,
        until=packet.until,
        input_rows=len(packet.posts),
        other_symbols=other,
        outside_window=outside,
        duplicates_removed=duplicates,
        summary=_counts([row for rows in by_day.values() for row in rows]),
        daily=daily,
        missing_days=end - start + 1 - len(daily),
        unobserved_dates=gaps,
        group_citations=citations,
    )
