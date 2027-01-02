"""CLI-only projections of technical results. Keep quality metadata and errors intact."""

from typing import Any

Row = dict[str, Any]


def _pick(row: Row, keys: str) -> Row:
    return {k: row[k] for k in keys.split() if k in row}


def _state(row: Row) -> Row:
    out = _pick(
        row, "state current_state matched_on pivot_price from_pivot_pct reason required_bars"
    )
    if "stats" in row:
        out["stats"] = _pick(
            row["stats"], "evaluated_bars matching_bars match_rate_pct runs event_count"
        )
    if "explanation" in row:
        out["explanation"] = row["explanation"]
    if "contractions" in row:
        out["contraction_count"] = len(row["contractions"])
    return out


def _ticker(command: str, row: Row) -> Row:
    out = _pick(row, "symbol as_of bars_used warnings")
    if "explanation" in row:
        out["explanation"] = row["explanation"]
    if command == "patterns":
        out["patterns"] = {name: _state(value) for name, value in row["patterns"].items()}
        if "combination" in row:
            out["combination"] = _pick(row["combination"], "required selected matched_on")
    elif command == "stage":
        out.update(
            _pick(
                row,
                "stage phase stage_since weeks_in_stage transition candidate_phase "
                "base_count stage_2_maturity",
            )
        )
        if row.get("vcp"):
            out["vcp"] = _state(row["vcp"])
        if "matched_transitions" in row:
            out["matched_transitions"] = row["matched_transitions"][-1:]
        if "transition_stats" in row:
            out["transition_stats"] = _pick(row["transition_stats"], "count benchmark")
    elif command == "scan":
        out.update(
            _pick(
                row,
                "matched checks stage base_count rs_percentile patterns pivot "
                "pivot_distance_pct rvol",
            )
        )
    elif command == "rank":
        out.update(_pick(row, "rank percentile score_pp rank_change_21 rs_high_252"))
    elif command == "rotation":
        out.update(_pick(row, "phase rank rank_change momentum_pp"))
    return out


def summarize(command: str, data: Row) -> Row:
    out = _pick(
        data,
        "symbol as_of bars_used warnings benchmark errors ranked ranked_21_ago counts universe",
    )
    if "explanation" in data:
        out["explanation"] = data["explanation"]
    if "results" in data:
        out["results"] = {key: _ticker(command, row) for key, row in data["results"].items()}
        if "replay" in data:
            out["replay"] = {k: v for k, v in data["replay"].items() if k != "cohorts"}
        if "diff" in data:
            out["diff"] = {k: v for k, v in data["diff"].items() if k != "changed"}
    elif command in ("patterns", "stage"):
        return _ticker(command, data)
    elif command == "vcp":
        out.update(_state(data))
        out.update(_pick(data, "declining_leg_volume volume_5_to_prior_50"))
    elif command == "ftd":
        out.update(_pick(data, "state rally_start rally_low rally_day"))
        out["events"] = data.get("events", [])[-1:]
        out["distribution_pressure"] = {
            k: v for k, v in data.get("distribution_pressure", {}).items() if k != "events"
        }
    elif command == "structure":
        out.update(_pick(data, "trend atr14_pct adr20_pct volume_5_to_prior_50"))
    elif command == "frames":
        out.update(_pick(data, "trend_alignment aligned_patterns"))
        out["frames"] = {
            key: dict(
                **_pick(frame, "as_of trend bars"),
                breakout=_state(frame["breakout"]),
                vcp=_state(frame["vcp"]),
            )
            for key, frame in data["frames"].items()
        }
    elif command == "profile":
        out.update(_pick(data, "method poc vah val total_volume value_area_pct covered_pct"))
    elif command == "breadth":
        out["current"] = data["current"]
    elif command == "market-top":
        out.update(_pick(data, "cohort thresholds composite history status"))
        out["components"] = {
            name: _pick(
                comp,
                "available evaluable flag_count evaluable_checks flag_rate "
                "distance_from_high_pct new_high_252 near_high_context advances "
                "declines advance_decline_ratio median_excess_63_pp "
                "positive_excess_63_share_pct phases failed_recent "
                "breakout_holding_recent failed_share_pct ftd_state",
            )
            for name, comp in data["components"].items()
        }
        if "distribution_pressure" in data["components"].get("distribution", {}):
            out["components"]["distribution"]["distribution_pressure"] = {
                k: v
                for k, v in data["components"]["distribution"]["distribution_pressure"].items()
                if k != "events"
            }
    elif command == "regime":
        for view in ("ftd", "breadth", "rotation"):
            out[view] = summarize(view, data[view])
    elif command == "matrix":
        out["symbols"] = data["symbols"]
        out["pairs"] = {
            x: {y: _pick(pair, "state ratio z20") for y, pair in pairs.items()}
            for x, pairs in data["pairs"].items()
        }
    else:
        raise ValueError(f"Unsupported summary: {command}")
    return out


def select_fields(data: Row, fields: str) -> Row:
    """Project paths relative to data, retaining nested keys and array order."""
    from onefinance.core.errors import InvalidArgumentError

    paths = list(dict.fromkeys(item.strip() for item in fields.split(",")))
    if any(not all(path.split(".")) for path in paths):
        raise InvalidArgumentError(
            "Use comma-separated data paths, e.g. symbol,patterns.vcp.state."
        )
    found: set[str] = set()

    def visit(value: Any, selectors: dict[str, list[str]]) -> Any:
        if isinstance(value, list):
            if not value:
                found.update(selectors)
                return []
            indexed = {
                path: parts for path, parts in selectors.items() if parts[0].lstrip("-").isdigit()
            }
            if indexed:
                mapped = {p: s for p, s in selectors.items() if p not in indexed}
                picked = []
                for path, parts in indexed.items():
                    index = int(parts[0])
                    if not -len(value) <= index < len(value):
                        continue
                    rest = parts[1:]
                    if not rest:
                        found.add(path)
                        picked.append(value[index] if not mapped else visit(value[index], mapped))
                    else:
                        picked.append(visit(value[index], {path: rest, **mapped}))
                return picked
            return [visit(item, selectors) for item in value]
        if not isinstance(value, dict):
            return None
        if not value:
            found.update(selectors)
        result = {}
        for key, child in value.items():
            matches = {
                path: parts[1:] for path, parts in selectors.items() if parts[0] in ("*", str(key))
            }
            if not matches:
                continue
            complete = [path for path, parts in matches.items() if not parts]
            found.update(complete)
            nested = {path: parts for path, parts in matches.items() if parts}
            if nested:
                result[key] = visit(child, nested)
            if complete:
                result[key] = child
        return result

    selected: Row = visit(data, {path: path.split(".") for path in paths})
    if missing := [path for path in paths if path not in found]:
        raise InvalidArgumentError(
            "Fields unavailable in this result: "
            + ", ".join(missing)
            + ". Use paths relative to data and check --summary."
        )
    if "errors" in data:
        selected["errors"] = data["errors"]
    return selected
