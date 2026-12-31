"""Persistent named ticker groups, separate from disposable price caches."""

import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from onefinance.core._symbols import normalize_symbol
from onefinance.core.errors import InvalidArgumentError


def manage(action: str, name: str | None, tickers: list[str]) -> dict[str, Any]:
    if action not in ("list", "show", "add", "remove", "create", "import"):
        raise InvalidArgumentError("Choose list, show, create, add, remove or import.")
    if action == "list":
        if name or tickers:
            raise InvalidArgumentError("list takes no name or tickers.")
    elif not name or not name.strip():
        raise InvalidArgumentError("Supply a watchlist name.")
    if (action in ("add", "remove", "import") and not tickers) or (action == "show" and tickers):
        raise InvalidArgumentError("Check the tickers for this watchlist action.")
    items = [normalize_symbol(t) for t in tickers]
    root = Path(
        os.environ.get("OFCLIENT_WATCHLIST_DIR", str(Path.home() / ".onefinance"))
    ).expanduser()
    root.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(root / "watchlists.sqlite3")) as db, db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS lists (name TEXT PRIMARY KEY, symbols TEXT NOT NULL)"
        )
        if action == "list":
            return dict(names=[r[0] for r in db.execute("SELECT name FROM lists ORDER BY name")])
        db.execute("BEGIN IMMEDIATE" if action != "show" else "BEGIN")
        row = db.execute("SELECT symbols FROM lists WHERE name=?", (name,)).fetchone()
        if action == "create" and row:
            raise InvalidArgumentError("Watchlist already exists.")
        if not row and action not in ("create", "import"):
            raise InvalidArgumentError("Unknown watchlist.")
        current: list[str] = json.loads(row[0]) if row else []
        if action == "remove":
            updated = [s for s in current if s not in items]
        else:
            updated = list(dict.fromkeys(current + items))
        if action != "show":
            db.execute("INSERT OR REPLACE INTO lists VALUES (?,?)", (name, json.dumps(updated)))
        return dict(name=name, symbols=updated, count=len(updated))


def members(symbols: list[str] | None, name: str | None, *, optional: bool = False) -> list[str]:
    result = symbols or []
    if name is not None:
        result = list(dict.fromkeys([*result, *manage("show", name, [])["symbols"]]))
        if not result:
            raise InvalidArgumentError("Empty watchlist.")
    if not optional and not result:
        raise InvalidArgumentError("Supply tickers or --watchlist.")
    return result
