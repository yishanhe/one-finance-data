#!/usr/bin/env bash
# Every check a change must pass before it is committed or merged.
# Used by CI (.github/workflows/python-package.yml), the Claude Code Stop hook
# and developers. Runs every check, lists the failures at the end, and exits 1
# if any failed. Keep it under about two minutes; slower checks belong in CI only.
set -uo pipefail
cd "$(dirname "$0")/.."

failed=()
run() {
  local name=$1
  shift
  echo "==> $name"
  if ! "$@"; then
    failed+=("$name")
  fi
}

run "lockfile" uv lock --check
run "ruff" uv run ruff check onefinance tests
run "ruff format" uv run ruff format --check onefinance tests
run "mypy" uv run mypy onefinance tests
run "pytest" uv run pytest tests -m "not integration" -q

if ((${#failed[@]})); then
  echo "FAILED: ${failed[*]}" >&2
  exit 1
fi
echo "All checks passed."
