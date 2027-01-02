"""Unit tests for scripts/changelog.py grouping/rendering."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType


def _load() -> ModuleType:
    path = Path(__file__).resolve().parents[2] / "scripts" / "changelog.py"
    spec = importlib.util.spec_from_file_location("changelog_script", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_group_subjects_by_prefix_and_skip_merges() -> None:
    module = _load()
    grouped = module.group_subjects(
        [
            "feat: add funding history (R100)",
            "fix(cache): scope negative cache",
            "perf: builtin holiday rules",
            "Merge branch 'x' into main",
            "random subject",
        ]
    )
    assert grouped["feat"] == ["add funding history (R100)"]
    assert grouped["fix"] == ["scope negative cache"]
    assert grouped["perf"] == ["builtin holiday rules"]
    assert grouped["other"] == ["random subject"]


def test_render_unreleased_is_draft_and_counted() -> None:
    module = _load()
    text = module.render_unreleased(["feat: a (R001)", "fix: b"], "v0.6.0")
    assert "Unreleased (DRAFT" in text
    assert "2 commits since v0.6.0" in text
    assert "### Features" in text and "- a (R001)" in text
    assert "### Fixes" in text and "- b" in text
