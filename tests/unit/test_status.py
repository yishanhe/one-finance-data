"""Central status vocabulary (audit #7)."""

from __future__ import annotations

from onefinance.cli._capabilities import build_capabilities
from onefinance.cli.app import app
from onefinance.cli.format import make_envelope, make_error_envelope
from onefinance.core.errors import InvalidArgumentError
from onefinance.core.status import (
    DATA_STATUS_VALUES,
    ENVELOPE_STATUS_VALUES,
    DataStatus,
    EnvelopeStatus,
)


def test_enum_members() -> None:
    assert [s.value for s in DataStatus] == ["ok", "partial", "unavailable"]
    assert [s.value for s in EnvelopeStatus] == ["success", "error", "dry_run"]
    assert DATA_STATUS_VALUES == ("ok", "partial", "unavailable")
    assert ENVELOPE_STATUS_VALUES == ("success", "error", "dry_run")
    # StrEnum members compare equal to their wire values.
    assert str(DataStatus.OK) == "ok"


def test_envelope_status_unchanged() -> None:
    assert make_envelope("quote", {}, {})["status"] == "success"
    assert make_error_envelope("quote", InvalidArgumentError("x"))["status"] == "error"


def test_capabilities_status_values_everywhere() -> None:
    manifest = build_capabilities(app)
    assert manifest["data_status_values"] == ["ok", "partial", "unavailable"]
    assert manifest["envelope_status_values"] == ["success", "error", "dry_run"]
    commands = manifest["commands"]
    assert len(commands) == 139
    for command in commands:
        assert "status_values" in command, command["name"]
        assert set(command["status_values"]) <= set(DATA_STATUS_VALUES), command["name"]
        if command["status_values"]:
            assert command["statuses"] == command["status_values"]
    by_name = {c["name"]: c for c in commands}
    # Previously unannotated top-level statuses.
    for name in ("sotp", "macro-series", "vol-surface", "options-walls", "article-detail"):
        assert by_name[name]["status_values"] == ["ok", "partial", "unavailable"], name
    assert by_name["market-top"]["status_values"] == ["ok", "partial"]
    assert by_name["bond-relative-value"]["status_values"] == ["ok", "partial"]
    assert by_name["quote"]["status_values"] == []
    # Domain values survive in named sibling fields, not in status.
    assert "resolved_versioned" in by_name["article-detail"]["detail_status_values"]
    assert "detail_status" in by_name["article-detail"]["fields"]
    assert "catalog_status" in by_name["macro-series"]["fields"]
    assert "wall_status" in by_name["options-walls"]["fields"]
    # List-item field statuses are not top-level data status.
    for name in ("audit recent", "audit follow", "ipos"):
        assert by_name[name]["status_values"] == [], name
