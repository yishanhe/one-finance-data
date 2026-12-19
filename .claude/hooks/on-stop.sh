#!/usr/bin/env bash
# Claude Code Stop hook: run scripts/check.sh before Claude may stop.
# Exit 0 = Claude may stop; exit 2 = Claude reads stderr and keeps working.
# Runs only when code, tests or dependency files have uncommitted changes, so
# a question-only turn does not wait for the checks. After three failed tries
# it lets Claude stop and asks for a human. The cap lets failing code through:
# CI runs the same script, so it still blocks a merge.
set -uo pipefail
cd "${CLAUDE_PROJECT_DIR:-$(git rev-parse --show-toplevel)}" || exit 0

if [ -z "$(git status --porcelain -- onefinance tests scripts pyproject.toml uv.lock)" ]; then
  echo "on-stop: no code changes, checks skipped"
  exit 0
fi

tries_file="${TMPDIR:-/tmp}/onefinance-check-$(pwd | shasum | cut -c1-12).tries"
log="$(mktemp)"
if scripts/check.sh >"$log" 2>&1; then
  rm -f "$tries_file" "$log"
  echo "on-stop: scripts/check.sh passed"
  exit 0
fi

tries=$(($(cat "$tries_file" 2>/dev/null || echo 0) + 1))
if [ "$tries" -ge 3 ]; then
  rm -f "$tries_file" "$log"
  printf '{"systemMessage": "scripts/check.sh failed 3 times in a row. Stopped for a human to look."}\n'
  exit 0
fi
echo "$tries" >"$tries_file"
{
  echo "scripts/check.sh failed (try $tries of 3). Last lines:"
  tail -n 80 "$log"
  echo
  echo "Fix the cause. Do not skip, xfail, mock away or noqa a failing check, and do not"
  echo "edit the check itself. If something outside your change blocks you, say what it is."
} >&2
rm -f "$log"
exit 2
