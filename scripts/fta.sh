#!/bin/sh
# FTA (Fast TypeScript Analyzer) metrics for one directory of the checkout (default: .).
# Usage: fta.sh [dir]. Prints one JSON line: "files", then "<field>_max" and "<field>_sum" over
# files for each of FTA's numbers. FTA scores whole files, so cyclo is a file's total.
# With TD_FILES (or TH_FILES) set (a `touched` metric), measures only the listed files under dir.
# The full per-file report goes to stderr, which the harness keeps in metrics.log.
set -eu
files="${TD_FILES:-${TH_FILES:-}}"
spec=fta-cli@3.1.0
dir="${1:-.}"

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

# npx checks the registry on every call, so run from the cache, and go online only when npx
# has no cached copy (ENOTCACHED). Any other failure is FTA's own and fails the metric.
fta() {
  if npm_config_offline=true npx --yes "$spec" "$@" >"$tmp/out" 2>"$tmp/err"; then
    cat "$tmp/out"
  elif grep -q ENOTCACHED "$tmp/err"; then
    npx --yes "$spec" "$@"
  else
    cat "$tmp/err" >&2
    return 1
  fi
}

target="$dir"
if [ -n "$files" ]; then
  # FTA takes a directory, not a file list, so copy the touched files into one.
  target="$tmp/files"
  mkdir "$target"
  while IFS= read -r f; do
    case "$f" in
      "$dir"/*) ;;
      *) [ "$dir" = . ] || continue ;;
    esac
    [ -f "$f" ] || continue
    mkdir -p "$target/$(dirname "$f")"
    cp "$f" "$target/$f"
  done < "$files"
fi

# -e 0: keep files under 6 lines. -s: FTA exits non-zero over this score; we only measure.
out=$(fta "$target" --json -e 0 -s 1000000)
printf '%s\n' "$out" >&2
printf '%s\n' "$out" | node -e '
const fields = ["cyclo", "line_count", "fta_score"].concat(
  ["uniq_operators", "uniq_operands", "total_operators", "total_operands", "program_length",
   "vocabulary_size", "volume", "difficulty", "effort", "time", "bugs"].map((f) => "halstead." + f));
let text = "";
process.stdin.on("data", (d) => (text += d)).on("end", () => {
  const files = JSON.parse(text);
  // No TS or JS files: fail, so the metric is skipped rather than stored as zeros.
  if (!files.length) throw new Error("FTA found no files to measure");
  const out = { files: files.length };
  for (const field of fields) {
    const values = files.map((file) => {
      const v = field.split(".").reduce((o, k) => o?.[k], file);
      if (typeof v !== "number") throw new Error(`FTA output has no ${field}`);
      return v;
    });
    const key = field.replace(".", "_");
    out[key + "_max"] = Math.max(...values);
    out[key + "_sum"] = values.reduce((a, b) => a + b, 0);
  }
  console.log(JSON.stringify(out));
});'
