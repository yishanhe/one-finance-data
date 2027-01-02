"""FRED/ALFRED keyless CSV provider."""

from __future__ import annotations

from datetime import date
from unittest.mock import MagicMock, patch

import httpx
import pytest

from onefinance.core.errors import NotSupportedError
from onefinance.providers.fred import FredProvider


def provider_with(text: str, status: int = 200) -> FredProvider:
    client = httpx.Client(
        transport=httpx.MockTransport(lambda request: httpx.Response(status, text=text))
    )
    return FredProvider(http_client=client)


def test_parses_observations_and_missing_dot() -> None:
    provider = provider_with(
        "observation_date,CPIAUCSL\n2026-10-01,337.476\n2026-11-01,.\n2026-12-01,338.0\n"
    )
    rows = provider.get_macro_observations("CPIAUCSL", date(2026, 10, 1), date(2026, 12, 31))
    assert [r.value for r in rows] == [337.476, None, 338.0]
    assert rows[1].state == "missing_reported"
    assert rows[0].source == "fred"
    assert "macro_series" in provider.supported_endpoints


def test_unknown_code_404_is_not_supported() -> None:
    provider = provider_with("<html>not found</html>", status=404)
    with pytest.raises(NotSupportedError):
        provider.get_macro_observations("NAPM", date(2026, 1, 1), date(2026, 12, 31))


def test_vintage_uses_alfred_with_vintage_date() -> None:
    provider = FredProvider()
    response = MagicMock()
    response.status_code = 200
    response.text = "observation_date,GDPC1_20250201\n2024-10-01,23530.909\n"
    with patch.object(provider, "_request", return_value=response) as request:
        rows = provider.get_macro_observations(
            "GDPC1", date(2024, 1, 1), date(2025, 6, 1), vintage_date=date(2025, 2, 1)
        )
    url = request.call_args.args[1]
    assert "alfred" in url
    assert request.call_args.kwargs["params"]["vintage_date"] == "2025-02-01"
    assert rows[0].value == 23530.909
