"""Config self-check for ``ofclient doctor``."""

from __future__ import annotations

import shlex
import shutil
import sys
from pathlib import Path
from typing import Any

from onefinance.core._doctor_checks import DoctorCheckSuite
from onefinance.core._provider_inventory import ProviderInventory
from onefinance.core.config import OneFinanceConfig

# Provider → (env var, signup URL)
_PROVIDER_META: dict[str, tuple[str, str]] = {
    "fmp": ("FMP_API_KEY", "https://financialmodelingprep.com/developer/docs"),
    "finnhub": ("FINNHUB_API_KEY", "https://finnhub.io"),
    "twelve_data": ("TWELVE_DATA_API_KEY", "https://twelvedata.com"),
    "alpha_vantage": ("ALPHAVANTAGE_API_KEY", "https://www.alphavantage.co"),
    "massive": ("MASSIVE_API_KEY", "https://massive.com"),
}

_LEVEL_ORDER = {"error": 0, "warning": 1, "info": 2}


def executable_check() -> dict[str, str | None]:
    """Compare the launcher on PATH with the running Python environment."""
    resolved = shutil.which("ofclient")
    python = Path(sys.executable).absolute()
    launcher = python.with_name("ofclient.exe" if sys.platform == "win32" else "ofclient")
    invocation = shlex.join([str(python), "-m", "onefinance.cli"])
    status = "missing" if not resolved else "shadowed"
    if resolved and Path(resolved).resolve() == launcher.resolve():
        status = "ok"
    return {"status": status, "resolved": resolved, "invocation": invocation}


def run_doctor(
    config: OneFinanceConfig,
    provider_map: dict[str, Any],
    *,
    config_path: str | None = None,
) -> dict[str, Any]:
    """Run offline configuration checks and return a structured report."""
    inventory = ProviderInventory(config, provider_map)
    findings = DoctorCheckSuite(
        config,
        inventory,
        _PROVIDER_META,
        config_path=config_path,
    ).run()

    executable = executable_check()
    if executable["status"] == "shadowed":
        # Error, not warning: a shadowed launcher silently runs a different
        # (often stale) install — agents on PATH then miss new commands
        # while every check here looks healthy.
        findings.append(
            {
                "check": "executable_path",
                "level": "error",
                "message": (
                    f"PATH ofclient ({executable['resolved']}) is a different "
                    "install than the running environment; it may be stale "
                    "and missing commands this version has."
                ),
                "suggestion": (
                    "Reinstall so PATH matches this environment "
                    "(e.g. `uv tool install --force <path-to-repo>`), or call "
                    f"{executable['invocation']} explicitly."
                ),
            }
        )
    elif executable["status"] != "ok":
        findings.append(
            {
                "check": "executable_path",
                "level": "warning",
                "message": f"ofclient is {executable['status']} on PATH.",
                "suggestion": f"Use {executable['invocation']} in cron.",
            }
        )

    counts = {
        level: sum(finding["level"] == level for finding in findings) for level in _LEVEL_ORDER
    }
    return {
        "executable": executable,
        "healthy": counts["error"] == 0,
        "summary": {
            "errors": counts["error"],
            "warnings": counts["warning"],
            "info": counts["info"],
        },
        "active_providers": sorted(inventory.instantiated_names),
        "fallback_order": config.fallback_order,
        "findings": sorted(
            findings,
            key=lambda finding: _LEVEL_ORDER.get(finding["level"], 99),
        ),
    }
