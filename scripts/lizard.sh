#!/bin/sh
# lizard at a fixed version, so metric values don't move with lizard releases (needs `uvx`).
# Runs offline once that version is in uv's cache, and goes online only on a cache miss,
# avoiding a second uvx startup (`--version` probe) on every metric call.
set -eu
spec=lizard==1.25.0
err=$(mktemp)
trap 'rm -f "$err"' EXIT
if UV_OFFLINE=1 uvx "$spec" "$@" 2>"$err"; then
  exit 0
fi
if grep -qiE 'Failed to fetch|No solution found|offline|not found in cache' "$err"; then
  exec uvx "$spec" "$@"
fi
cat "$err" >&2
exit 1
