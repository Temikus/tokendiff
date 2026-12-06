#!/bin/sh
# Cyclomatic complexity of the checkout via lizard (polyglot; see lizard.sh).
# Prints one JSON line: {"avg": mean CCN per function, "max", "functions", "nloc"}.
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
    echo '{"avg": 0, "max": 0, "functions": 0, "nloc": 0}'
    exit 0
  fi
  # shellcheck disable=SC2086
  set -- $targets
else
  set -- .
fi

# `-i -1`: see lizard-dup.sh.
# lizard CSV columns: NLOC,CCN,tokens,params,length,location,file,function,long_name,start,end
out=$("$(dirname "$0")/lizard.sh" --csv -i -1 -x '*/.venv/*' -x '*/node_modules/*' "$@")
printf '%s\n' "$out" \
  | awk -F, '
      NF { n++; ccn += $2; nloc += $1; if ($2 > max) max = $2 }
      END {
        printf "{\"avg\": %.3f, \"max\": %d, \"functions\": %d, \"nloc\": %d}\n",
          (n ? ccn / n : 0), max, n, nloc
      }'
