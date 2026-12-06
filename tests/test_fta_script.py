"""scripts/fta.sh against a stand-in `npx`, and once against the real FTA."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / "scripts" / "fta.sh"
HALSTEAD = [
    "uniq_operators",
    "uniq_operands",
    "total_operators",
    "total_operands",
    "program_length",
    "vocabulary_size",
    "volume",
    "difficulty",
    "effort",
    "time",
    "bugs",
]
FIELDS = ["cyclo", "line_count", "fta_score", *(f"halstead_{h}" for h in HALSTEAD)]


def report(file_name: str, n: int) -> dict:
    return {
        "file_name": file_name,
        "cyclo": n,
        "halstead": {h: n for h in HALSTEAD},
        "line_count": n,
        "fta_score": n,
        "assessment": "OK",
    }


FAKE_NPX = """#!/bin/sh
echo "${npm_config_offline:-} $*" >> "$NPX_LOG"
case "$MODE:${npm_config_offline:-}" in
  cached:true|online:|crash:)
    [ -d "$3" ] && (cd "$3" && find . -type f | sort | sed 's/^/measured /') >> "$NPX_LOG"
    [ "$3" = --version ] && echo 3.1.0 || echo "$OUTPUT" ;;
  crash:true) echo "$OUTPUT"; echo "FTA panicked" >&2; exit 101 ;;
  *) echo "npm error code ENOTCACHED" >&2; exit 1 ;;
esac
"""

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="fta.sh aggregates with node")


def run(tmp_path: Path, mode: str, output: str, *args: str, touched: str | None = None):
    bin_dir, repo = tmp_path / "bin", tmp_path / "repo"
    bin_dir.mkdir()
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "a.ts").write_text("export const a = 1;\n")
    (bin_dir / "npx").write_text(FAKE_NPX)
    (bin_dir / "npx").chmod(0o755)
    env = {k: v for k, v in os.environ.items() if k != "npm_config_offline"}
    env |= {"PATH": f"{bin_dir}:{env['PATH']}", "MODE": mode, "OUTPUT": output}
    env["NPX_LOG"] = str(tmp_path / "npx.log")
    if touched is not None:
        (tmp_path / "touched.txt").write_text(touched)
        env["TD_FILES"] = str(tmp_path / "touched.txt")
    return subprocess.run(
        [SCRIPT, *args], cwd=repo, env=env, capture_output=True, text=True, check=False
    )


@pytest.mark.parametrize("mode", ["cached", "online"])
def test_max_and_sum_over_files(tmp_path, mode):
    out = run(tmp_path, mode, json.dumps([report("a.ts", 2), report("b.ts", 5)]))
    assert out.returncode == 0, out.stderr
    got = json.loads(out.stdout)
    assert got["files"] == 2
    assert {k: got[f"{k}_max"] for k in FIELDS} == dict.fromkeys(FIELDS, 5)
    assert {k: got[f"{k}_sum"] for k in FIELDS} == dict.fromkeys(FIELDS, 7)
    assert "a.ts" in out.stderr  # the per-file report, for metrics.log
    calls = [ln for ln in (tmp_path / "npx.log").read_text().splitlines() if "--yes" in ln]
    assert all("fta-cli@3.1.0" in line for line in calls)
    # One npx start from the cache, and a second only when the cache lacks FTA.
    assert [ln.split(" ")[0] for ln in calls] == {"cached": ["true"], "online": ["true", ""]}[mode]


def test_a_failed_fta_fails_the_metric(tmp_path):
    out = run(tmp_path, "down", "[]")
    assert out.returncode != 0 and out.stdout == "", out


def test_a_crash_from_the_cache_fails_the_metric_without_going_online(tmp_path):
    # Only a missing cache entry is worth a registry call; a retry would also add its output
    # to the crashed run's.
    out = run(tmp_path, "crash", json.dumps([report("a.ts", 1)]))
    assert out.returncode != 0 and out.stdout == "", out
    assert "FTA panicked" in out.stderr
    calls = [ln for ln in (tmp_path / "npx.log").read_text().splitlines() if "--yes" in ln]
    assert [ln.split(" ")[0] for ln in calls] == ["true"]


def test_a_changed_report_format_is_an_error(tmp_path):
    broken = report("a.ts", 1)
    del broken["halstead"]["volume"]
    out = run(tmp_path, "online", json.dumps([broken]))
    assert out.returncode != 0 and out.stdout == "", out


def test_no_files_fails_the_metric(tmp_path):
    # e.g. a touched scope where the agent changed only tests
    out = run(tmp_path, "online", "[]")
    assert out.returncode != 0 and out.stdout == "", out


def test_touched_measures_only_listed_files_under_dir(tmp_path):
    touched = "src/a.ts\nsrc/gone.ts\ntests/a.test.ts\n"
    out = run(tmp_path, "online", json.dumps([report("a.ts", 1)]), "src", touched=touched)
    assert out.returncode == 0, out.stderr
    log = (tmp_path / "npx.log").read_text().splitlines()
    assert [ln for ln in log if ln.startswith("measured ")] == ["measured ./src/a.ts"]


@pytest.mark.skipif(not shutil.which("npx"), reason="needs npx and the registry or its cache")
def test_real_fta_report_has_every_field(tmp_path):
    # FTA's JSON isn't documented; this pins the fields fta.sh reads at its pinned version.
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.ts").write_text(
        "export function f(x: number): number {\n  if (x > 1) return x * 2;\n  return x;\n}\n"
    )
    out = subprocess.run([SCRIPT, "src"], cwd=tmp_path, capture_output=True, text=True, check=False)
    assert out.returncode == 0, out.stderr
    got = json.loads(out.stdout)
    assert got["files"] == 1 and got["cyclo_max"] == 2, got
    assert all(got[f"{k}_max"] > 0 for k in FIELDS), got
