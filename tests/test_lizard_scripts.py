"""scripts/lizard-*.sh against a stand-in `uvx`, so PyPI being up or down is under test control."""

import json
import os
import subprocess
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).parents[1] / "scripts"
OUTPUT = {  # what each script reads from lizard, and what it should print
    "lizard-ccn.sh": ("2,3,10,0,2,f@1-2@a.py,a.py,f,f(),1,2", {"avg": 3, "max": 3}),
    "lizard-dup.sh": ("Total duplicate rate: 12.50%", {"pct": 12.5}),
}
FAKE_UVX = """#!/bin/sh
echo "$UV_OFFLINE $*" >> "$UVX_LOG"
case "$MODE:${UV_OFFLINE:-}" in
  cached:1|online:) [ "$2" = --version ] && echo 1.25.0 || echo "$OUTPUT" ;;
  *) echo "error: Failed to fetch: https://pypi.org/simple/lizard/" >&2; exit 2 ;;
esac
"""


def run(
    tmp_path: Path, script: str, mode: str, output: str | None = None
) -> subprocess.CompletedProcess[str]:
    """`script` in a one-file checkout. mode: `cached` works only offline, `online` only
    with the network, `down` never."""
    bin_dir, repo = tmp_path / "bin", tmp_path / "repo"
    bin_dir.mkdir()
    repo.mkdir()
    (repo / "a.py").write_text("def f():\n    return 1\n")
    (bin_dir / "uvx").write_text(FAKE_UVX)
    (bin_dir / "uvx").chmod(0o755)
    env = {k: v for k, v in os.environ.items() if k != "UV_OFFLINE"}
    env |= {"PATH": f"{bin_dir}:{env['PATH']}", "MODE": mode, "OUTPUT": output or OUTPUT[script][0]}
    env["UVX_LOG"] = str(tmp_path / "uvx.log")
    return subprocess.run(
        [SCRIPTS / script], cwd=repo, env=env, capture_output=True, text=True, check=False
    )


@pytest.mark.parametrize("script", sorted(OUTPUT))
def test_a_failed_lizard_fails_the_metric(tmp_path, script):
    # Piping straight into awk once turned a PyPI outage into stored zeros.
    out = run(tmp_path, script, "down")
    assert out.returncode != 0 and out.stdout == "", out


@pytest.mark.parametrize("script", sorted(OUTPUT))
@pytest.mark.parametrize("mode", ["cached", "online"])
def test_lizard_runs_from_the_cache_or_the_network(tmp_path, script, mode):
    out = run(tmp_path, script, mode)
    assert out.returncode == 0, out.stderr
    got = json.loads(out.stdout)
    assert {k: got[k] for k in OUTPUT[script][1]} == OUTPUT[script][1]
    lines = (tmp_path / "uvx.log").read_text().splitlines()
    assert all("lizard==1.25.0" in line for line in lines)
    # Cached mode runs uvx once directly (no --version probe); online retries once after cache miss.
    assert len(lines) == (1 if mode == "cached" else 2)


def test_a_duplicate_rate_missing_from_the_output_is_an_error(tmp_path):
    out = run(tmp_path, "lizard-dup.sh", "online", output="no total line")
    assert out.returncode != 0 and out.stdout == "", out
