"""Compare cited share counts across filings, split events and restatements."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from math import isclose, isfinite, prod
from typing import TYPE_CHECKING, Any, Literal, NamedTuple
from zoneinfo import ZoneInfo

from pydantic import Field

from onefinance._clock import get_clock
from onefinance.cache.manager import expected_sessions, last_expected_session
from onefinance.core.action_history import ActionHistory, ActionPoint
from onefinance.core.earnings_quality import Observation
from onefinance.core.models import (
    BalanceSheet,
    FinanceModel,
)

if TYPE_CHECKING:
    from onefinance.core.trends import TrendPeriod

_ET = ZoneInfo("America/New_York")
_CLASS_RE = re.compile(r"^[A-Z]+[.-][A-Z]$")
_ARCHIVE_RE = re.compile(r"^https://www\.sec\.gov/Archives/edgar/data/(\d{1,10})/([0-9]+)/")
_NUM_RE = re.compile(r"\d+(?:\.(\d+))?")
_FORMS = frozenset({"10-K", "10-K/A", "10-KT", "10-KT/A", "10-Q", "10-Q/A", "10-QT", "10-QT/A"})
_FLOAT_REL_TOL = 1e-14
_ISSUE_RANK = {
    name: rank
    for rank, name in enumerate(
        (
            "ambiguous_share_class",
            "inconsistent_treasury_shares",
            "issued_only_no_outstanding_shares",
            "incompatible_share_unit",
            "noncomparable_share_concept",
            "unverified_share_split_basis",
            "invalid_share_count",
            "invalid_share_date",
        )
    )
}
_SHARE_SPECS = (
    ("shares_outstanding_end", "CommonStockSharesOutstanding"),
    ("shares_issued_end", "CommonStockSharesIssued"),
)


class ShareReconciliation(FinanceModel):
    opening_date: date
    closing_date: date
    same_filing_accession: str
    separate_accession: str
    compared_date: date
    split_factor: float
    splits: list[ActionPoint] = Field(default_factory=list)
    same_filing_shares: float
    converted_shares: float
    same_filing_delta: float
    converted_delta: float
    matched: bool
    issue: str | None = None


class ShareBasis(FinanceModel):
    method: Literal["same_filing", "cross_filing_reconciled", "excluded"]
    reason: str | None = None
    target_split_basis: str | None = None
    split_factor: float | None = None
    splits_applied: list[ActionPoint] = Field(default_factory=list)
    opening_converted: float | None = None
    closing_converted: float | None = None
    opening_treasury_shares: float | None = None
    closing_treasury_shares: float | None = None
    split_coverage: Literal["events", "none_reported", "unknown", "not_required"] = "not_required"
    action_window: tuple[date, date] | None = None
    reconciliation: ShareReconciliation | None = None


@dataclass
class _SheetShares:
    observations: dict[str, Observation] = field(default_factory=dict)
    issued: dict[str, Observation] = field(default_factory=dict)
    has_vintages: bool = False
    issue: str | None = None


class _Control(NamedTuple):
    opening_date: date
    closing_date: date
    same_acc: str
    sep_acc: str
    compared: Literal["opening", "closing"]
    same_filed: date
    same_end: date
    sep_filed: date
    sep_end: date


def _cik(value: str | None) -> str | None:
    return value.zfill(10) if value and value.isdigit() else value


def _vintage_key(obs: Observation) -> tuple[date, datetime, str]:
    acc = obs.citation.accepted_at
    ts = acc.astimezone(UTC) if acc and acc.tzinfo else datetime.max.replace(tzinfo=UTC)
    return (obs.citation.filed or date.min, ts, obs.citation.accession or "")


def _counts_match(src: Observation, dst: Observation, factor: float, *, has_split: bool) -> bool:
    steps: list[float | None] = []
    for ref in (src.citation, dst.citation):
        m = _NUM_RE.search(ref.cell.displayed.replace(",", "")) if ref.cell else None
        ok = ref.cell is not None and ref.cell.multiplier > 0 and m is not None
        steps.append(
            float(ref.cell.multiplier) * (10.0 ** -len(m.group(1) or ""))
            if ok and ref.cell and m
            else None
        )
    s0, s1 = steps
    tol = (
        0.5 * s0 * factor + 0.5 * s1
        if s0 is not None and s1 is not None and (has_split or s0 != s1)
        else 0.0
    )
    return isclose(src.value * factor, dst.value, rel_tol=_FLOAT_REL_TOL, abs_tol=tol)


def _splits_between(a: date, b: date, splits: list[ActionPoint]) -> tuple[list[ActionPoint], float]:
    lo, hi = (a, b) if a <= b else (b, a)
    hit = [s for s in splits if lo < s.ex_session <= hi]
    return hit, prod(s.value for s in hit) if hit else 1.0


def _span(ends: list[date], filed: list[date]) -> tuple[date, date]:
    last = max(filed)
    return min(min(ends) + timedelta(days=1), last), last


def _pick_issue(*issues: str | None) -> str | None:
    found = [i for i in issues if i is not None]
    return min(found, key=_ISSUE_RANK.__getitem__) if found else None


def _asym_treasury(open_acc: str, close_acc: str, a: _SheetShares, b: _SheetShares) -> bool:
    in_a, in_b = open_acc in a.issued, close_acc in b.issued
    if in_a == in_b:
        return False
    iss, out = (
        (a.issued[open_acc], a.observations[open_acc])
        if in_a
        else (
            b.issued[close_acc],
            b.observations[close_acc],
        )
    )
    return iss.value > out.value


def _inspect_sheet(sheet: BalanceSheet | None, symbol: str) -> _SheetShares:
    info = _SheetShares()
    if (
        not sheet
        or sheet.symbol != symbol
        or sheet.source != "edgar"
        or sheet.period_kind != "instant"
    ):
        return info
    issues: set[str] = set()
    blocked: set[str] = set()
    counts: list[int] = []
    for key, concept in _SHARE_SPECS:
        vintages = sheet.vintages.get(key, [])
        if key == "shares_outstanding_end":
            info.has_vintages = bool(vintages)
        refs = vintages or ([sheet.citations[key]] if key in sheet.citations else [])
        counts.append(len(refs))
        target = info.observations if key == "shares_outstanding_end" else info.issued
        selected, val = sheet.citations.get(key), getattr(sheet, key)
        seen: dict[str, tuple[object, ...]] = {}
        for ref in refs:
            if ref.end != sheet.fiscal_date:
                issues.add("invalid_share_date")
            elif ref.unit != "shares":
                issues.add("incompatible_share_unit")
            elif ref.source_field != concept or ref.tag not in (None, f"us-gaap:{concept}"):
                issues.add("noncomparable_share_concept")
            elif not ref.accession or ref.split_basis != ref.accession:
                issues.add("unverified_share_split_basis")
            elif (
                ref.raw_value is None
                or not isfinite(ref.raw_value)
                or ref.raw_value <= 0
                or (
                    val is not None
                    and ref == selected
                    and not isclose(val, ref.raw_value, rel_tol=_FLOAT_REL_TOL, abs_tol=0.0)
                )
            ):
                issues.add("invalid_share_count")
            elif ref.accession not in blocked:
                sig = (
                    ref.raw_value,
                    ref.unit,
                    _cik(ref.cik),
                    ref.filed,
                    ref.form,
                    ref.source_field,
                    ref.tag,
                    ref.split_basis,
                )
                if ref.accession in seen and seen[ref.accession] != sig:
                    blocked.add(ref.accession)
                    issues.add("ambiguous_share_class")
                elif ref.accession not in seen:
                    seen[ref.accession] = sig
                    target[ref.accession] = Observation(value=ref.raw_value, citation=ref)
    if not counts[0] and counts[1]:
        issues.add("issued_only_no_outstanding_shares")
    for acc in blocked:
        info.observations.pop(acc, None)
        info.issued.pop(acc, None)
    for acc in list(info.observations.keys() & info.issued.keys()):
        o, i = info.observations[acc], info.issued[acc]
        oc, ic = o.citation, i.citation
        if (
            i.value < o.value
            or ((oc.cik or ic.cik) and _cik(oc.cik) != _cik(ic.cik))
            or (oc.filed and ic.filed and oc.filed != ic.filed)
            or (oc.form and ic.form and oc.form != ic.form)
        ):
            issues.add("inconsistent_treasury_shares")
            info.observations.pop(acc, None)
            info.issued.pop(acc, None)
    info.issue = _pick_issue(*issues)
    return info


def _inspect_all(
    sheets: dict[date, BalanceSheet], symbol: str
) -> tuple[dict[date, _SheetShares], dict[str, date]]:
    inspected = {d: _inspect_sheet(s, symbol) for d, s in sorted(sheets.items())}
    ends: dict[str, date] = {}
    for info in inspected.values():
        for acc, obs in info.observations.items():
            ends[acc] = max(ends[acc], obs.citation.end) if acc in ends else obs.citation.end
    return inspected, ends


def _common_accession(sym: str, a: _SheetShares, b: _SheetShares) -> tuple[str | None, str | None]:
    if err := _pick_issue(a.issue, b.issue):
        return None, err
    for acc in reversed(b.observations):
        if acc not in a.observations:
            continue
        if _CLASS_RE.fullmatch(sym):
            return None, "unverified_share_class_equivalence"
        ra, rb = a.observations[acc].citation, b.observations[acc].citation
        cik_bad = bool(ra.cik or rb.cik) and (
            not ra.cik
            or not rb.cik
            or not ra.cik.isdigit()
            or not rb.cik.isdigit()
            or ra.cik.zfill(10) != rb.cik.zfill(10)
        )
        if cik_bad or ra.filed != rb.filed or ra.form != rb.form:
            return None, "inconsistent_same_filing_shares"
        if _asym_treasury(acc, acc, a, b):
            return None, "inconsistent_treasury_shares"
        return acc, None
    return None, None


def _validate_meta(
    observations: list[Observation], today_et: date, cik: str | None = None
) -> tuple[str | None, str | None]:
    for obs in observations:
        ref = obs.citation
        if not ref.cik or not ref.cik.isdigit():
            return None, "unverified_issuer_identity"
        norm = ref.cik.zfill(10)
        cik = norm if cik is None else cik
        if norm != cik:
            return None, "unverified_issuer_identity"
        if ref.url and (m := _ARCHIVE_RE.match(ref.url)):
            if (
                m.group(1).zfill(10) != cik
                or not ref.accession
                or m.group(2) != ref.accession.replace("-", "")
            ):
                return None, "unverified_issuer_identity"
        if ref.filed is None:
            return None, "missing_filing_date"
        if not ref.end <= ref.filed <= today_et:
            return None, "invalid_filing_date"
        if ref.form not in _FORMS:
            return None, "unsupported_filing_form"
    return cik, None


def _has_original(obs_map: dict[str, Observation]) -> bool:
    return any(
        o.citation.form is not None and not o.citation.form.endswith("/A") for o in obs_map.values()
    )


def _prepare(
    symbol: str,
    currency: str,
    a: _SheetShares,
    b: _SheetShares,
    inspected: dict[date, _SheetShares],
    sheets: dict[date, BalanceSheet],
    ends: dict[str, date],
    today_et: date,
) -> tuple[list[_Control], str | None]:
    if err := _pick_issue(a.issue, b.issue):
        return [], err
    if not a.observations or not b.observations:
        return [], "missing_share_count"
    if not a.has_vintages or not b.has_vintages:
        return [], "missing_vintage_evidence"
    if _CLASS_RE.fullmatch(symbol):
        return [], "unverified_share_class_equivalence"
    cik, err = _validate_meta([*a.observations.values(), *b.observations.values()], today_et)
    if err or not cik:
        return [], err or "unverified_issuer_identity"
    if not _has_original(a.observations) or not _has_original(b.observations):
        return [], "unverified_amended_filing"
    clean = [
        (d, info)
        for d, info in inspected.items()
        if sheets[d].currency == currency
        and not info.issue
        and info.observations
        and info.has_vintages
        and _validate_meta(list(info.observations.values()), today_et, cik)[1] is None
        and _has_original(info.observations)
    ]
    controls: list[_Control] = []
    for i, (d1, s1) in enumerate(clean):
        for d2, s2 in clean[i + 1 :]:
            for same_acc in s1.observations.keys() & s2.observations.keys():
                ro, rc = s1.observations[same_acc].citation, s2.observations[same_acc].citation
                if (
                    not ro.form
                    or ro.form.endswith("/A")
                    or ro.form != rc.form
                    or ro.filed is None
                    or ro.filed != rc.filed
                    or _asym_treasury(same_acc, same_acc, s1, s2)
                ):
                    continue
                same_end = ends.get(same_acc, rc.end)
                for side, obs_map in (("opening", s1.observations), ("closing", s2.observations)):
                    for sep_acc, sep_obs in obs_map.items():
                        rs = sep_obs.citation
                        sep_end = ends.get(sep_acc, rs.end)
                        if (
                            sep_acc == same_acc
                            or not rs.form
                            or rs.form.endswith("/A")
                            or rs.filed is None
                            or rs.filed == ro.filed
                            or sep_end == same_end
                        ):
                            continue
                        controls.append(
                            _Control(
                                d1,
                                d2,
                                same_acc,
                                sep_acc,
                                "opening" if side == "opening" else "closing",
                                ro.filed,
                                same_end,
                                rs.filed,
                                sep_end,
                            )
                        )
    return (controls, None) if controls else ([], "missing_same_filing_control")


def action_history_window(
    symbol: str, periods: list[TrendPeriod], sheets: dict[date, BalanceSheet]
) -> tuple[date, date] | None:
    """Return one shared action-history range covering eligible cross-filing quarters."""
    today_et = get_clock().now().astimezone(_ET).date()
    inspected, ends = _inspect_all(sheets, symbol)
    rep_dates: list[date] = []
    filed_dates: list[date] = []
    q_opens: list[date] = []
    q_closes: list[date] = []
    pool: dict[_Control, None] = {}
    for p in periods:
        if p.period_kind != "quarterly":
            continue
        open_d, close_d = p.fiscal_start - timedelta(days=1), p.fiscal_date
        a, b = inspected.get(open_d, _SheetShares()), inspected.get(close_d, _SheetShares())
        if any(_common_accession(symbol, a, b)):
            continue
        controls, err = _prepare(symbol, p.currency, a, b, inspected, sheets, ends, today_et)
        if err:
            continue
        q_opens.append(open_d)
        q_closes.append(close_d)
        for obs in (*a.observations.values(), *b.observations.values()):
            assert obs.citation.accession and obs.citation.filed
            rep_dates.append(ends.get(obs.citation.accession, obs.citation.end))
            filed_dates.append(obs.citation.filed)
        for c in controls:
            pool[c] = None
    if not pool:
        return None
    overlap = [
        c
        for c in pool
        if c.opening_date <= max(q_closes) and max(c.same_filed, c.sep_filed) >= min(q_opens)
    ]
    chosen = overlap or [max(pool, key=lambda c: (c.closing_date, max(c.same_filed, c.sep_filed)))]
    for c in chosen:
        rep_dates.extend((c.same_end, c.sep_end))
        filed_dates.extend((c.same_filed, c.sep_filed))
    start_d, end_d = _span(rep_dates, filed_dates)
    sessions = expected_sessions(symbol, start_d, end_d)
    if sessions is None:
        return None
    if not sessions:
        start_d = min(rep_dates)
        if not expected_sessions(symbol, start_d, end_d):
            return None
    return start_d, end_d


def _validate_history(
    symbol: str, history: ActionHistory | None, action_error: str | None
) -> tuple[list[ActionPoint], str | None]:
    if action_error:
        return [], "action_history_unavailable"
    if history is None:
        return [], "missing_action_history"
    if history.symbol != symbol or history.source != "yfinance":
        return [], "action_history_mismatch"
    if history.stale:
        return [], "stale_action_history"
    if history.split_coverage not in {"events", "none_reported"}:
        return [], "unknown_split_coverage"
    if (
        [i for i in history.issues if i != "unknown_dividend_coverage"]
        or history.missing_sessions
        or history.observed_sessions != history.sessions
        or history.through is None
    ):
        return [], "incomplete_action_history"
    splits: list[ActionPoint] = []
    seen: set[date] = set()
    for e in history.events:
        if e.kind != "split":
            continue
        if (
            e.unit != "new_shares_per_old_share"
            or not isfinite(e.value)
            or e.value <= 0
            or e.value == 1
            or not history.start <= e.ex_session <= history.through
            or e.ex_session in seen
        ):
            return [], "invalid_split_event"
        seen.add(e.ex_session)
        splits.append(e)
    return sorted(splits, key=lambda e: e.ex_session), None


def _window_covered(
    symbol: str, history: ActionHistory, start_d: date, end_d: date, now_et: datetime
) -> str | None:
    if end_d > now_et.date() or (
        end_d == now_et.date()
        and last_expected_session(now_et.date()) < now_et.date()
        and end_d.weekday() < 5
        and now_et.time() < time(16, 0)
    ):
        return "unsettled_action_window"
    sessions = expected_sessions(symbol, start_d, end_d)
    if sessions is None or history.through is None:
        return "incomplete_split_coverage"
    first = sessions[0] if sessions else last_expected_session(end_d)
    last = sessions[-1] if sessions else last_expected_session(end_d)
    return "incomplete_split_coverage" if history.start > first or history.through < last else None


def _timing_ambiguous(report_end: date, filed: date, splits: list[ActionPoint]) -> bool:
    return any(report_end < s.ex_session <= filed or s.ex_session == filed for s in splits)


def _check_vintages(
    vintages: dict[str, Observation],
    issued: dict[str, Observation],
    ends: dict[str, date],
    splits: list[ActionPoint],
    label: str,
) -> str | None:
    ordered = sorted(vintages.values(), key=_vintage_key)
    for obs in ordered:
        assert obs.citation.accession and obs.citation.filed
        if _timing_ambiguous(
            ends.get(obs.citation.accession, obs.citation.end), obs.citation.filed, splits
        ):
            return (
                "ambiguous_control_split_timing" if label == "control" else "ambiguous_split_timing"
            )
    for prev, curr in zip(ordered, ordered[1:], strict=False):
        assert prev.citation.filed and curr.citation.filed
        assert prev.citation.accession and curr.citation.accession
        between, factor = _splits_between(prev.citation.filed, curr.citation.filed, splits)
        if not _counts_match(prev, curr, factor, has_split=bool(between)):
            return f"{label}_share_count_restated"
        ip, ic = issued.get(prev.citation.accession), issued.get(curr.citation.accession)
        if ip and ic and not _counts_match(ip, ic, factor, has_split=bool(between)):
            return "restated_treasury_or_issued_shares"
    return None


def _evaluate_control(
    c: _Control,
    symbol: str,
    inspected: dict[date, _SheetShares],
    ends: dict[str, date],
    history: ActionHistory,
    splits: list[ActionPoint],
    now_et: datetime,
) -> tuple[ShareReconciliation | None, str | None]:
    c_start, c_end = _span([c.same_end, c.sep_end], [c.same_filed, c.sep_filed])
    if cov_err := _window_covered(symbol, history, c_start, c_end, now_et):
        return None, cov_err
    if _timing_ambiguous(c.same_end, c.same_filed, splits) or _timing_ambiguous(
        c.sep_end, c.sep_filed, splits
    ):
        return None, "ambiguous_control_split_timing"
    s1, s2 = inspected[c.opening_date], inspected[c.closing_date]
    same_open, same_close = s1.observations[c.same_acc], s2.observations[c.same_acc]
    side = s1 if c.compared == "opening" else s2
    same_obs, same_iss = side.observations[c.same_acc], side.issued.get(c.same_acc)
    sep_obs, sep_iss = side.observations[c.sep_acc], side.issued.get(c.sep_acc)
    ctrl_splits, raw = _splits_between(c.sep_filed, c.same_filed, splits)
    factor = raw if c.sep_filed <= c.same_filed else 1.0 / raw
    converted = sep_obs.value * factor
    matched = _counts_match(sep_obs, same_obs, factor, has_split=bool(ctrl_splits))
    issue: str | None = None if matched else "same_filing_reconciliation_mismatch"
    if matched and same_iss and sep_iss:
        if not _counts_match(sep_iss, same_iss, factor, has_split=bool(ctrl_splits)):
            matched, issue = False, "restated_treasury_or_issued_shares"
    elif matched and _asym_treasury(c.same_acc, c.sep_acc, side, side):
        matched, issue = False, "inconsistent_treasury_shares"
    compared_date = c.opening_date if c.compared == "opening" else c.closing_date
    if matched:
        covered = {
            acc: obs
            for acc, obs in side.observations.items()
            if acc in (c.same_acc, c.sep_acc)
            or (
                obs.citation.filed is not None
                and _window_covered(
                    symbol,
                    history,
                    *_span([ends.get(acc, obs.citation.end)], [obs.citation.filed]),
                    now_et,
                )
                is None
            )
        }
        if v_err := _check_vintages(covered, side.issued, ends, splits, "control"):
            matched, issue = False, v_err
    return (
        ShareReconciliation(
            opening_date=c.opening_date,
            closing_date=c.closing_date,
            same_filing_accession=c.same_acc,
            separate_accession=c.sep_acc,
            compared_date=compared_date,
            split_factor=factor,
            splits=ctrl_splits,
            same_filing_shares=same_obs.value,
            converted_shares=converted,
            same_filing_delta=same_close.value - same_open.value,
            converted_delta=(
                same_close.value - converted
                if c.compared == "opening"
                else converted - same_open.value
            ),
            matched=matched,
            issue=issue,
        ),
        None,
    )


def _record_inputs(
    inputs: dict[str, Observation],
    a: _SheetShares,
    b: _SheetShares,
    open_obs: Observation | None,
    close_obs: Observation | None,
) -> tuple[float | None, float | None]:
    treasury: list[float | None] = [None, None]
    for idx, (label, obs, info) in enumerate((("opening", open_obs, a), ("closing", close_obs, b))):
        if obs is None:
            continue
        inputs[f"{label}_shares_outstanding"] = obs
        acc = obs.citation.accession
        if acc and acc in info.issued:
            inputs[f"{label}_shares_issued"] = info.issued[acc]
            treasury[idx] = info.issued[acc].value - obs.value
    return treasury[0], treasury[1]


def _resolve_cross_filing(
    symbol: str,
    currency: str,
    open_d: date,
    close_d: date,
    a: _SheetShares,
    b: _SheetShares,
    sheets: dict[date, BalanceSheet],
    inputs: dict[str, Observation],
    history: ActionHistory | None,
    action_error: str | None,
) -> tuple[float | None, float | None, ShareBasis]:
    now_et = get_clock().now().astimezone(_ET)
    inspected, ends = _inspect_all(sheets, symbol)
    open_obs = max(a.observations.values(), key=_vintage_key) if a.observations else None
    close_obs = max(b.observations.values(), key=_vintage_key) if b.observations else None

    def finish(
        method: Literal["cross_filing_reconciled", "excluded"],
        reason: str | None = None,
        **kw: Any,
    ) -> tuple[float | None, float | None, ShareBasis]:
        open_t, close_t = _record_inputs(inputs, a, b, open_obs, close_obs)
        basis = ShareBasis(
            method=method,
            reason=reason,
            opening_treasury_shares=open_t,
            closing_treasury_shares=close_t,
            **kw,
        )
        if method == "excluded":
            return None, None, basis
        assert basis.opening_converted is not None and basis.closing_converted is not None
        delta = basis.closing_converted - basis.opening_converted
        return delta, 100.0 * delta / basis.opening_converted, basis

    controls, prep_err = _prepare(symbol, currency, a, b, inspected, sheets, ends, now_et.date())
    if prep_err:
        return finish("excluded", prep_err)
    assert open_obs and close_obs
    all_v = [*a.observations.values(), *b.observations.values()]
    window = _span(
        [ends.get(o.citation.accession, o.citation.end) for o in all_v if o.citation.accession],
        [o.citation.filed for o in all_v if o.citation.filed],
    )
    splits, act_err = _validate_history(symbol, history, action_error)
    if act_err or history is None:
        return finish(
            "excluded",
            act_err or "missing_action_history",
            split_coverage="unknown",
            action_window=window,
        )
    cov: Literal["events", "none_reported"] = (
        "events" if history.split_coverage == "events" else "none_reported"
    )
    if cov_err := _window_covered(symbol, history, window[0], window[1], now_et):
        return finish("excluded", cov_err, split_coverage=cov, action_window=window)
    for label, info in (("opening", a), ("closing", b)):
        if err := _check_vintages(info.observations, info.issued, ends, splits, label):
            return finish("excluded", err, split_coverage=cov, action_window=window)

    assert open_obs.citation.filed and close_obs.citation.filed
    assert open_obs.citation.accession and close_obs.citation.accession
    applied, factor = _splits_between(open_obs.citation.filed, close_obs.citation.filed, splits)
    if open_obs.citation.filed <= close_obs.citation.filed:
        open_conv, close_conv, target = (
            open_obs.value * factor,
            close_obs.value,
            close_obs.citation.accession,
        )
    else:
        open_conv, close_conv, target = (
            open_obs.value,
            close_obs.value * factor,
            open_obs.citation.accession,
        )
    meta: dict[str, Any] = dict(
        target_split_basis=target,
        split_factor=factor,
        splits_applied=applied,
        opening_converted=open_conv,
        closing_converted=close_conv,
        split_coverage=cov,
        action_window=window,
    )

    evaluated: list[tuple[_Control, ShareReconciliation]] = []
    skipped: list[tuple[_Control, str]] = []
    for c in controls:
        rec, skip_err = _evaluate_control(c, symbol, inspected, ends, history, splits, now_et)
        if rec is not None:
            evaluated.append((c, rec))
        elif skip_err:
            skipped.append((c, skip_err))

    def spans(c: _Control, s: ActionPoint) -> bool:
        lo, hi = sorted((c.sep_filed, c.same_filed))
        return lo < s.ex_session <= hi

    def rank(item: tuple[_Control, ShareReconciliation]) -> tuple[int, int, date, date]:
        c = item[0]
        dist = abs((c.opening_date - open_d).days) + abs((c.closing_date - close_d).days)
        return (
            sum(1 for s in applied if spans(c, s)),
            -dist,
            c.closing_date,
            max(c.same_filed, c.sep_filed),
        )

    if applied:
        cohort = [it for it in evaluated if any(spans(it[0], s) for s in applied)]
    else:
        overlap = [
            it
            for it in evaluated
            if it[0].opening_date <= close_d and max(it[0].same_filed, it[0].sep_filed) >= open_d
        ]
        if overlap:
            cohort = overlap
        elif evaluated:
            anchor = max(evaluated, key=rank)[0]
            cohort = [
                it
                for it in evaluated
                if (it[0].opening_date, it[0].closing_date)
                == (anchor.opening_date, anchor.closing_date)
            ]
        else:
            reason = (
                "ambiguous_control_split_timing"
                if any(err == "ambiguous_control_split_timing" for _, err in skipped)
                else "incomplete_control_split_coverage"
            )
            return finish("excluded", reason, **meta)
    failed = [it for it in cohort if not it[1].matched]
    if failed:
        chosen = max(failed, key=rank)[1]
        return finish(
            "excluded",
            chosen.issue or "same_filing_reconciliation_mismatch",
            reconciliation=chosen,
            **meta,
        )
    for s in applied:
        if not any(spans(c, s) for c, _ in cohort):
            errs = [err for c, err in skipped if spans(c, s)]
            reason = (
                "ambiguous_control_split_timing"
                if "ambiguous_control_split_timing" in errs
                else "incomplete_control_split_coverage"
                if errs
                else "unreconciled_split_event"
            )
            return finish("excluded", reason, **meta)
    return finish("cross_filing_reconciled", reconciliation=max(cohort, key=rank)[1], **meta)


def share_change(
    symbol: str,
    period: TrendPeriod,
    sheets: dict[date, BalanceSheet],
    inputs: dict[str, Observation],
    action_history: ActionHistory | None,
    action_error: str | None,
) -> tuple[float | None, float | None, ShareBasis]:
    """Use a common filing first, otherwise require independent quarterly evidence."""
    open_d, end = period.fiscal_start - timedelta(days=1), period.fiscal_date
    opening, closing = sheets.get(open_d), sheets.get(end)
    a, b = _inspect_sheet(opening, symbol), _inspect_sheet(closing, symbol)
    common, common_err = _common_accession(symbol, a, b)
    delta: float | None = None
    pct: float | None = None
    if common is not None:
        open_obs, close_obs = a.observations[common], b.observations[common]
        open_t, close_t = _record_inputs(inputs, a, b, open_obs, close_obs)
        delta, pct = (
            close_obs.value - open_obs.value,
            100.0 * (close_obs.value - open_obs.value) / open_obs.value,
        )
        share_basis = ShareBasis(
            method="same_filing",
            target_split_basis=common,
            split_factor=1.0,
            opening_converted=open_obs.value,
            closing_converted=close_obs.value,
            opening_treasury_shares=open_t,
            closing_treasury_shares=close_t,
        )
    elif common_err is None and period.period_kind == "quarterly":
        delta, pct, share_basis = _resolve_cross_filing(
            symbol,
            period.currency,
            open_d,
            end,
            a,
            b,
            sheets,
            inputs,
            action_history,
            action_error,
        )
    else:
        open_t, close_t = _record_inputs(
            inputs,
            a,
            b,
            next(reversed(a.observations.values()), None),
            next(reversed(b.observations.values()), None),
        )
        reason = common_err or (
            "no_common_split_basis" if a.observations and b.observations else "missing_share_count"
        )
        share_basis = ShareBasis(
            method="excluded",
            reason=reason,
            opening_treasury_shares=open_t,
            closing_treasury_shares=close_t,
        )
    return delta, pct, share_basis
