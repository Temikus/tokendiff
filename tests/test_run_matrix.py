"""scripts/run-matrix.py must put each model's runs under the harness that ran them."""

import sqlite3
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).parents[1] / "scripts" / "run-matrix.py"


def test_matrix_places_runs_by_harness(tmp_path):
    db = tmp_path / "r.db"
    con = sqlite3.connect(db)
    con.execute("create table runs (experiment, harness, model, status, started_at)")
    con.executemany(
        "insert into runs values (?, ?, ?, ?, ?)",
        [
            ("late", "pi", "bedrock/us.anthropic.claude-sonnet-5-5", "ok", "2026-11-02"),
            ("late", "pi", "bedrock/us.anthropic.claude-sonnet-5-5", "timeout", "2026-11-02"),
            ("early", "claude-code", "anthropic/claude-sonnet-5-5", "ok", "2026-11-01"),
            ("skip", "pi", "omlx/qwen", "ok", "2026-11-03"),
        ],
    )
    con.commit()
    out = tmp_path / "m.html"
    subprocess.run([sys.executable, SCRIPT, "--db", db, "--out", out, "--like", "%a%"], check=True)
    page = out.read_text()
    assert "skip" not in page
    assert page.index('data-name="early"') < page.index('data-name="late"')
    late = page.split('data-name="late"')[1].split("</tr>")[0]
    cells = late.split("<td")
    # experiment, first run, runs, then claude-code, opencode, pi, codex
    assert 'class="empty"' in cells[4] and 'class="empty"' in cells[5]
    assert "claude-sonnet-5-5 <b>2</b>" in cells[6] and "1 failed" in cells[6]
