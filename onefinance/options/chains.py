"""Bounded concurrent option-chain fetch for multi-expiration analytics."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from contextvars import copy_context
from datetime import date
from typing import TYPE_CHECKING

from onefinance.core.errors import AllProvidersFailedError, FinanceError, InsufficientDataError
from onefinance.core.models import OptionChain

if TYPE_CHECKING:
    from onefinance.core.client import OneFinanceClient


def fetch_chains(
    client: OneFinanceClient, sym: str, selected: list[date], no_cache: bool, provider: str | None
) -> tuple[list[OptionChain], list[date]]:
    if not selected:
        raise InsufficientDataError("No option expirations available.")
    chains: list[OptionChain] = []
    failed_expirations: list[date] = []
    failures: list[tuple[str, FinanceError]] = []
    with ThreadPoolExecutor(max_workers=min(len(selected), 6)) as executor:
        futures = {
            executor.submit(
                copy_context().run,
                client.get_option_chain,
                sym,
                exp,
                no_cache=no_cache,
                provider=provider,
            ): exp
            for exp in selected
        }
        for future in as_completed(futures):
            try:
                chains.append(future.result())
            except FinanceError as exc:
                failed_expirations.append(futures[future])
                failures.append(("option_chain", exc))
            except Exception as exc:  # noqa: BLE001 - preserve partial analytics context
                failed_expirations.append(futures[future])
                failures.append(
                    (
                        "option_chain",
                        FinanceError(
                            code="UNEXPECTED",
                            message=type(exc).__name__,
                        ),
                    )
                )

    if not chains:
        raise AllProvidersFailedError("option_chain", failures)

    return chains, sorted(failed_expirations)
