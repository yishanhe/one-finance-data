"""Corporate actions reported on daily US sessions, including negative evidence."""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING, Any, Literal

from pydantic import AwareDatetime, Field, ValidationError

from onefinance._clock import get_clock
from onefinance.audit._capture import capture_cache_activity, merge_activity
from onefinance.cache.manager import expected_sessions
from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import InvalidArgumentError
from onefinance.core.models import FinanceModel
from onefinance.core.series import daily_window

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient


class ActionPoint(FinanceModel):
    ex_session: date
    kind: Literal["dividend", "split"]
    value: float = Field(gt=0, allow_inf_nan=False)
    unit: Literal["USD_per_split_adjusted_share", "new_shares_per_old_share"]
    fetched_at: AwareDatetime


class ActionChange(FinanceModel):
    before: ActionPoint | None
    after: ActionPoint | None


class ActionHistory(FinanceModel):
    symbol: str
    start: date
    end: date
    source: Literal["yfinance"] = "yfinance"
    basis: str = "Reported USD per share already adjusted for later splits at observation time."
    sessions: int
    observed_sessions: int
    through: date | None
    stale: bool
    split_coverage: Literal["events", "none_reported", "unknown"]
    dividend_coverage: Literal["events", "none_reported", "unknown"]
    issues: list[str]
    missing_sessions: list[date]
    events: list[ActionPoint]
    compared_at: AwareDatetime | None = None
    revisions: list[ActionChange] | None = None
    fetched_at: AwareDatetime | None
    latest_fetch: AwareDatetime | None

    def metadata(self) -> dict[str, Any]:
        return dict(
            sources=[self.source],
            data_quality="partial" if self.issues else "complete",
            stale=self.stale,
            rows=len(self.events),
        )


def action_request(
    symbol: str, start: str, end: str | None, previous: dict[str, Any] | None
) -> tuple[str, date, date, ActionHistory | None]:
    sym = normalize_symbol(symbol)
    try:
        first = date.fromisoformat(start)
        _, last = daily_window(end, 0)
    except (TypeError, ValueError) as exc:
        raise InvalidArgumentError("Use YYYY-MM-DD action dates.") from exc
    if last < first or not expected_sessions(sym, first, last):
        raise InvalidArgumentError("Choose a range containing completed US trading sessions.")
    prior = None
    if previous is not None:
        try:
            prior = ActionHistory.model_validate(previous)
        except ValidationError as exc:
            raise InvalidArgumentError("Use a prior actions history data object.") from exc
        if (
            prior.symbol != sym
            or prior.start != first
            or prior.observed_sessions != prior.sessions
            or prior.missing_sessions
            or not prior.fetched_at
            or prior.end > last
            or prior.issues
            or not prior.latest_fetch
            or prior.fetched_at > prior.latest_fetch
            or prior.through != prior.end
            or prior.stale
            or "unknown" in (prior.split_coverage, prior.dividend_coverage)
        ):
            raise InvalidArgumentError(
                "Previous history must be complete with the same symbol and start and no later end."
            )
        keys = {(e.ex_session, e.kind) for e in prior.events}
        if len(keys) != len(prior.events) or any(
            not first <= e.ex_session <= prior.end
            or not prior.fetched_at <= e.fetched_at <= prior.latest_fetch
            or (e.kind == "split") != (e.unit == "new_shares_per_old_share")
            for e in prior.events
        ):
            raise InvalidArgumentError("Invalid or duplicate previous event.")
    return sym, first, last, prior


def build_action_history(
    client: OneFinanceClient,
    symbol: str,
    start: str,
    end: str | None,
    previous: dict[str, Any] | None,
    no_cache: bool,
) -> ActionHistory:
    sym, first, last, prior = action_request(symbol, start, end, previous)
    days = expected_sessions(sym, first, last)
    assert days
    try:
        with capture_cache_activity() as activity:
            series = client.get_price_series(
                sym, first, last, provider="yfinance", no_cache=no_cache
            )
    finally:
        merge_activity(sym, activity)
    meta = series.metadata
    issues = list(meta["comparison_issues"])
    if meta["source"] != "yfinance":
        issues.append("provider_mismatch")
    stamps = [b.fetched_at for b in series.bars]
    oldest = min(stamps, default=None)
    latest = max(stamps, default=None)
    stale = bool(meta["stale"] or "stale_age_s" in activity.metadata)
    if stale:
        issues.append("stale_history")
    if latest and latest > get_clock().now():
        issues.append("future_observation")
    observed = {b.date for b in series.bars}
    missing = [d for d in days if d not in observed]
    events = []
    usable = not issues
    if usable:
        for b in series.bars:
            if b.cash_dividend and b.cash_dividend > 0:
                events.append(
                    ActionPoint(
                        ex_session=b.date,
                        kind="dividend",
                        value=b.cash_dividend,
                        unit="USD_per_split_adjusted_share",
                        fetched_at=b.fetched_at,
                    )
                )
            if b.split_ratio and b.split_ratio > 0 and b.split_ratio != 1:
                events.append(
                    ActionPoint(
                        ex_session=b.date,
                        kind="split",
                        value=b.split_ratio,
                        unit="new_shares_per_old_share",
                        fetched_at=b.fetched_at,
                    )
                )

    def coverage(kind: str) -> Literal["events", "none_reported", "unknown"]:
        if not usable:
            return "unknown"
        for b in series.bars:
            value = b.split_ratio if kind == "split" else b.cash_dividend
            if value is None or value < 0:
                issues.append("unknown_" + kind + "_coverage")
                return "unknown"
        return "events" if any(e.kind == kind for e in events) else "none_reported"

    splits = coverage("split")
    dividends = coverage("dividend")
    revisions: list[ActionChange] | None = None
    compared = None
    if prior and not issues:
        assert prior.latest_fetch and oldest
        if oldest <= prior.latest_fetch:
            issues.append("overlapping_observation_times")
        else:
            before = {(e.ex_session, e.kind): e for e in prior.events}
            after = {(e.ex_session, e.kind): e for e in events if e.ex_session <= prior.end}
            revisions = []
            for key in sorted(before.keys() | after.keys()):
                a, b_now = before.get(key), after.get(key)
                if a and b_now and a.value == b_now.value:
                    continue
                revisions.append(ActionChange(before=a, after=b_now))
            compared = prior.latest_fetch
    return ActionHistory(
        symbol=sym,
        start=first,
        end=last,
        sessions=len(days),
        observed_sessions=len(observed),
        through=last if usable else None,
        stale=stale,
        split_coverage=splits,
        dividend_coverage=dividends,
        missing_sessions=missing,
        issues=issues,
        events=events,
        revisions=revisions,
        compared_at=compared,
        fetched_at=oldest,
        latest_fetch=latest,
    )
