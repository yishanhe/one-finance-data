"""Bind caller-authorized extracts to one observed version of a news story."""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any

from pydantic import Field, ValidationError, field_validator, model_validator

from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import FinanceModel, NewsArticle, Symbol

_Text = Annotated[str, Field(min_length=1)]


class ArticleFigure(FinanceModel):
    label: _Text
    value: float = Field(strict=True, allow_inf_nan=False)
    unit: _Text
    as_of: date

    @field_validator("as_of", mode="before")
    @classmethod
    def _dated(cls, value: object) -> date:
        if not isinstance(value, str) or len(value) != 10:
            raise ValueError("Supply YYYY-MM-DD")
        return date.fromisoformat(value)


class ArticleQuote(FinanceModel):
    speaker: _Text
    text: _Text


class ArticleExtract(FinanceModel):
    link: str = Field(pattern=r"^https?://\S+$")
    revision: str = Field(pattern=r"^[0-9a-f]{32}$")
    related_symbols: list[Symbol] = Field(default_factory=list)
    figures: list[ArticleFigure] = Field(default_factory=list)
    quotes: list[ArticleQuote] = Field(default_factory=list)

    @model_validator(mode="after")
    def _require_detail(self) -> ArticleExtract:
        if not (self.related_symbols or self.figures or self.quotes):
            raise ValueError("Empty extract")
        return self


def parse_extract(payload: dict[str, Any]) -> ArticleExtract:
    try:
        return ArticleExtract.model_validate(payload)
    except ValidationError as exc:
        raise InvalidArgumentError(
            "Supply link, revision and at least one related symbol, dated figure "
            "(label, value, unit, as_of) or attributed quote (speaker, text)."
        ) from exc


def article_evidence(
    article_id: str, article: NewsArticle | None, extract: ArticleExtract | None
) -> dict[str, Any]:
    if article is None:
        if extract:
            raise InvalidArgumentError("Cannot bind evidence to an article missing from this feed.")
        return dict(article_id=article_id, status="not_found_in_feed")
    if extract and (extract.link != article.link or extract.revision != article.revision):
        raise InvalidArgumentError("Evidence link or revision does not match the observed article.")
    available = {
        "link": article.link,
        "published_at": article.published_at,
        "summary": article.summary,
        "related_symbols": article.related_symbols or (extract and extract.related_symbols),
        "figures": extract and extract.figures,
        "quotes": extract and extract.quotes,
    }
    return dict(
        article_id=article_id,
        status="caller_extract" if extract else "metadata_only",
        missing_fields=[name for name, value in available.items() if not value],
        supplied=extract.model_dump(mode="json") if extract else None,
    )
