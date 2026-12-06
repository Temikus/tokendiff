#!/bin/sh
# Duplicated code in the checkout via lizard's duplicate finder (polyglot; see lizard.sh).
# Prints one JSON line: {"pct": share of code in duplicated blocks, 0-100}.
# With TD_FILES (or TH_FILES) set (a `touched` metric), measures only the listed paths that exist here.
set -eu
files="${TD_FILES:-${TH_FILES:-}}"

if [ -n "$files" ]; then
  targets=""
  while IFS= read -r f; do
    [ -f "$f" ] && targets="$targets
$f"
  done < "$files"
  if [ -z "$targets" ]; then
    echo '{"pct": 0}'
    exit 0
  fi
  # shellcheck disable=SC2086
  set -- $targets
else
  set -- .
fi

# `-i -1`: exit 0 however many functions are over its CCN limit, so only a real failure fails.
# lizard ends its report with "Total duplicate rate: 78.81%". No such line is an error.
out=$("$(dirname "$0")/lizard.sh" -Eduplicate -i -1 -x '*/.venv/*' -x '*/node_modules/*' "$@")
printf '%s\n' "$out" \
  | awk '/^Total duplicate rate:/ { sub("%", "", $4); pct = $4 }
      END { if (pct == "") exit 1; printf "{\"pct\": %s}\n", pct }'
