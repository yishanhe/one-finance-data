"""Call every supported endpoint of each named provider once, bypassing the cache.

Usage: uv run python scripts/provider_audit.py fmp finnhub twelve_data
"""

from __future__ import annotations

import inspect
import os
import sys
import time
from datetime import date, timedelta
from typing import Any

from onefinance.core.config import load_config
from onefinance.providers._factory import build
from onefinance.providers.base import _ENDPOINT_METHODS

TODAY = date.today()
ARGS: dict[str, Any] = {
    "symbol": os.environ.get("AUDIT_SYMBOL", "AAPL"),
    "symbols": ["AAPL", "MSFT"],
    "query": "sector=Technology&marketCapMoreThan=100000000000&limit=3",
    "sector": "technology",
    "industry": "consumer-electronics",
    "market": "US",
    "start": TODAY - timedelta(days=30),
    "end": TODAY,
    "statement": "income",
    "period": "annual",
    "limit": 3,
}
SKIP = {"option_chain", "sec_filing_text"}


def main() -> None:
    config = load_config()
    for name in sys.argv[1:]:
        provider = build(name, config.providers[name])
        if provider is None:
            print(f"{name}: not built (no key)")
            continue
        for endpoint in provider.supported_endpoints:
            if endpoint in SKIP:
                continue
            method = getattr(provider, _ENDPOINT_METHODS[endpoint])
            params = inspect.signature(method).parameters
            kwargs = {k: ARGS[k] for k in params if k in ARGS}
            if endpoint == "symbol_search":
                kwargs = {"query": "apple"}
            if endpoint == "quotes":
                kwargs = {"symbols": ARGS["symbols"]}
            if endpoint in ("earnings_calendar", "ipo_calendar", "splits_calendar"):
                kwargs = {"start": TODAY, "end": TODAY + timedelta(days=7)}
            began = time.monotonic()
            try:
                result = method(**kwargs)
                rows = len(result) if isinstance(result, list) else 1
                outcome = f"ok rows={rows}"
            except Exception as exc:  # noqa: BLE001 - audit output only
                outcome = f"{type(exc).__name__}: {str(exc)[:110]}"
            print(f"{name:12} {endpoint:24} {time.monotonic() - began:5.1f}s  {outcome}")


if __name__ == "__main__":
    main()
