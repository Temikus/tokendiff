"""`th plan` and `th run` end to end, with a stand-in harness."""

from pathlib import Path

import pytest
from test_runner import ScriptAdapter
from typer.testing import CliRunner

from tokendiff import cli, envvars


@pytest.fixture
def project(toy_repo: Path, tmp_path: Path, monkeypatch) -> Path:
    """An experiment over the toy repo, run from its own project dir."""
    root = tmp_path / "project"
    root.mkdir()
    monkeypatch.chdir(root)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))  # repo mirrors
    monkeypatch.setattr(cli, "ADAPTERS", {"script": ScriptAdapter()})
    (root / "task.md").write_text("go")
    (root / "e.yaml").write_text(
        f"""name: e
task: task.md
targets: [{{repo: {toy_repo}, refs: [main]}}]
harnesses: [script]
models: [fake/m]
local: true
preflight:
  original:
  strip: {{remove: [n.txt]}}
  nothing: {{remove: [CLAUDE.md]}}
  script: {{run: "rm n.txt"}}
"""
    )
    return root


def test_plan_previews_what_each_preflight_changes(project):
    result = CliRunner().invoke(cli.app, ["plan", "e.yaml"])
    assert result.exit_code == 0, result.output
    assert "preflight strip @ main: 1 file changed, 1 deletion(-)" in result.output
    assert "preflight nothing @ main: changes nothing" in result.output
    # `run` only runs in a preview when asked.
    assert "preflight script @ main: (`run` not previewed" in result.output
    result = CliRunner().invoke(cli.app, ["plan", "e.yaml", "--preview-run"])
    assert "preflight script @ main: 1 file changed, 1 deletion(-)" in result.output
    assert "4 runs" in result.output
    assert "  tasks: task" in result.output


def test_metrics_command_measures_stored_runs(project):
    result = CliRunner().invoke(cli.app, ["run", "e.yaml", "--only", "preflight=original"])
    assert result.exit_code == 0, result.output
    # Scripts in the project's scripts/ dir are on PATH, so no path (with spaces) to quote.
    (project / "scripts").mkdir()
    (project / "scripts/count.sh").write_text("#!/bin/sh\ngit ls-files | wc -l\n")
    (project / "scripts/count.sh").chmod(0o755)
    text = (project / "e.yaml").read_text()
    text += "metrics:\n  files: count.sh\n  n: {run: cat n.txt, scope: touched}\n"
    (project / "e.yaml").write_text(text)

    result = CliRunner().invoke(cli.app, ["plan", "e.yaml", "--no-preview"])
    assert "metrics: files (repo), n (touched)" in result.output
    result = CliRunner().invoke(cli.app, ["metrics", "e.yaml"])
    assert result.exit_code == 0, result.output
    assert result.output.strip() == "measured 1 runs; skipped 0"
    from tokendiff.store import Store

    [row] = Store(project / "results.db").runs("e")
    assert Store(project / "results.db").metrics(row["run_id"]) == {"files": 1.0, "n": 10.0}
    result = CliRunner().invoke(cli.app, ["metrics", "e.yaml", "--missing"])
    assert result.output.strip() == "measured 0 runs; skipped 0"
    result = CliRunner().invoke(cli.app, ["report", "--show", "n,files", "--by", "preflight"])
    assert "| original |" in result.output and result.output.splitlines()[2].endswith("| 10 | 1 |")


def test_plan_lists_tasks_per_cell_when_there_are_several(project):
    (project / "task2.md").write_text("---\ntimeout: 7\n---\ngo again")
    text = (project / "e.yaml").read_text().replace("task: task.md", "tasks: [task.md, task2.md]")
    (project / "e.yaml").write_text(text)
    result = CliRunner().invoke(cli.app, ["plan", "e.yaml", "--no-preview"])
    assert result.exit_code == 0, result.output
    assert "  tasks: task, task2" in result.output
    assert "task2" in [line.split()[3] for line in result.output.splitlines() if "runs" in line]
    assert "8 runs" in result.output


def test_run_refuses_when_agents_would_read_files_above_the_worktree(
    project, tmp_path, monkeypatch
):
    (tmp_path / "shared").mkdir()
    (tmp_path / "shared/AGENTS.md").write_text("do something else")
    monkeypatch.setattr(cli, "SCRATCH_ROOT", tmp_path / "shared/scratch")
    result = CliRunner().invoke(cli.app, ["run", "e.yaml"])
    assert result.exit_code == 1
    assert f"agents would also read {tmp_path / 'shared/AGENTS.md'}" in result.output
    assert not (project / "results.db").exists()


def test_plan_refuses_an_image_rebuilt_since_earlier_runs(project, monkeypatch):
    from tokendiff import sandbox
    from tokendiff.store import RunRecord, Store

    class Image(sandbox.Image):
        def version(self, binary: str) -> str:
            return f"{binary} 9"

    digest = {"now": "sha256:new"}
    monkeypatch.setattr(sandbox, "inspect", lambda ref: Image(ref, digest["now"]))
    text = (project / "e.yaml").read_text().replace("local: true", "container: agents:1")
    (project / "e.yaml").write_text(text)
    result = CliRunner().invoke(cli.app, ["plan", "e.yaml", "--no-preview"])
    assert result.exit_code == 0, result.output
    assert "container agents:1 (sha256:new)" in result.output

    old = dict(experiment="e", repo="r", ref="main", sha="s", harness="script")
    old |= dict(harness_version="9", model="fake/m", profile="baseline", profile_hash="h")
    old |= dict(repeat=0, started_at="1", run_dir="d", status="ok", container="agents:1")
    Store(project / "results.db").save(
        RunRecord(run_id="x", container_digest="sha256:old", **old), None
    )
    result = CliRunner().invoke(cli.app, ["plan", "e.yaml", "--no-preview"])
    assert result.exit_code == 1
    assert "sha256:old" in result.output and "sha256:new" in result.output
    digest["now"] = "sha256:old"  # the saved image, loaded again
    result = CliRunner().invoke(cli.app, ["plan", "e.yaml", "--no-preview"])
    assert result.exit_code == 0, result.output


def test_reparse_keeps_a_quota_cut_as_infra_error(project, monkeypatch):
    import sqlite3

    monkeypatch.setattr(cli, "ADAPTERS", {"script": ScriptAdapter("memory_guard")})
    result = CliRunner().invoke(cli.app, ["run", "e.yaml", "--only", "preflight=original"])
    assert "Stopped:" in result.output, result.output
    db = sqlite3.connect(project / "results.db")
    with db:
        db.execute("UPDATE runs SET status = 'error'")  # as stored before the cap was known

    CliRunner().invoke(cli.app, ["reparse"])
    assert [s for (s,) in db.execute("SELECT status FROM runs")] == ["infra_error"]


def test_reparse_can_be_limited_to_one_experiment(project):
    import sqlite3

    (project / "f.yaml").write_text((project / "e.yaml").read_text().replace("name: e", "name: f"))
    for exp in ("e.yaml", "f.yaml"):
        result = CliRunner().invoke(cli.app, ["run", exp, "--only", "preflight=original"])
        assert result.exit_code == 0, result.output
    db = sqlite3.connect(project / "results.db")
    with db:
        db.execute("UPDATE runs SET status = 'parse_error'")

    result = CliRunner().invoke(cli.app, ["reparse", "--experiment", "e"])
    assert result.output.strip() == "re-parsed 1 runs"
    status = dict(db.execute("SELECT experiment, status FROM runs"))
    assert status == {"e": "ok", "f": "parse_error"}


def test_global_option_turns_compression_off_and_compress_backfills(project, monkeypatch):
    import os
    import sqlite3

    for var in envvars.names("EVENTS_COMPRESSION"):
        monkeypatch.setenv(var, "zstd")  # restored after; the callback exports it
    args = ["--events-compression", "none", "run", "e.yaml", "--only", "preflight=original"]
    result = CliRunner().invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    # What `th serve` hands its jobs, under both names.
    assert envvars.get("EVENTS_COMPRESSION") == os.environ["TH_EVENTS_COMPRESSION"] == "none"
    [old] = (project / "runs").rglob("events.jsonl")
    live = old.with_name("x") / "events.jsonl"
    live.parent.mkdir()
    live.write_text("{}\n")
    os.utime(old, (0, 0))

    result = CliRunner().invoke(cli.app, ["compress"])
    assert result.exit_code == 0, result.output
    assert "compressed 1 files" in result.output and "skipped 1" in result.output
    assert not old.exists() and old.with_name("events.jsonl.zst").exists() and live.exists()

    db = sqlite3.connect(project / "results.db")
    before = db.execute("SELECT * FROM run_usage").fetchall()
    with db:
        db.execute("DELETE FROM run_usage")
    assert CliRunner().invoke(cli.app, ["reparse"]).output.strip() == "re-parsed 1 runs"
    assert db.execute("SELECT * FROM run_usage").fetchall() == before


def test_reparse_can_backfill_requests_alone(project):
    import sqlite3

    result = CliRunner().invoke(cli.app, ["run", "e.yaml", "--only", "preflight=original"])
    assert result.exit_code == 0, result.output
    db = sqlite3.connect(project / "results.db")
    with db:
        db.execute("DELETE FROM run_requests")  # as for runs recorded before the table
        db.execute("UPDATE runs SET turns = 99")  # stands in for any stored value

    result = CliRunner().invoke(cli.app, ["reparse", "--requests-only"])
    assert result.exit_code == 0, result.output
    (n,) = db.execute("SELECT count(*) FROM run_requests").fetchone()
    assert n > 0 and (n,) == db.execute("SELECT requests FROM runs").fetchone()
    assert db.execute("SELECT turns FROM runs").fetchone() == (99,)  # nothing else re-parsed


class AnyProvider(ScriptAdapter):
    providers = None


@pytest.fixture
def bedrock_project(project, monkeypatch, aws):
    monkeypatch.setattr(cli, "ADAPTERS", {"script": AnyProvider()})
    text = (project / "e.yaml").read_text().split("preflight:")[0]
    (project / "e.yaml").write_text(text.replace("fake/m", "bedrock/us.anthropic.x"))
    monkeypatch.setenv("AWS_PROFILE", "sandbox/Dev")
    monkeypatch.delenv("AWS_REGION", raising=False)
    monkeypatch.setenv("TD_BEDROCK_TAGS", "team=sre")
    return aws


def test_plan_shows_the_inference_profile_and_creates_nothing(bedrock_project):
    result = CliRunner().invoke(cli.app, ["plan", "e.yaml"])
    assert result.exit_code == 0, result.output
    assert "bedrock: AWS profile sandbox/Dev, region us-west-2" in result.output
    assert "us.anthropic.x tagged team=sre through a new inference profile, th-us-anthropic-x-" in (
        result.output
    )
    assert bedrock_project.calls("create-inference-profile") == []


def test_plan_lists_bedrock_inference_profiles_once_for_multiple_models(bedrock_project):
    path = Path("e.yaml")
    path.write_text(
        path.read_text().replace(
            "models: [bedrock/us.anthropic.x]",
            "models: [bedrock/us.anthropic.x, bedrock/us.anthropic.y]",
        )
    )
    result = CliRunner().invoke(cli.app, ["plan", "e.yaml", "--no-preview"])
    assert result.exit_code == 0, result.output
    assert len(bedrock_project.calls("list-inference-profiles")) == 1
    assert not Path("results.db").exists()


def test_run_creates_the_inference_profile_once_and_calls_the_model_through_it(bedrock_project):
    import json

    for _ in range(2):
        result = CliRunner().invoke(cli.app, ["run", "e.yaml", "--keep"])
        assert result.exit_code == 0, result.output
    assert len(bedrock_project.calls("create-inference-profile")) == 1
    arn = "arn:aws:bedrock:us-west-2:1:application-inference-profile/p0"
    assert f"through {arn}" in result.output
    (meta,) = Path("runs/e").glob("*/meta.json")
    assert json.loads(meta.read_text())["spec"]["model"] == "bedrock/us.anthropic.x"
    assert len(cli.Store(Path("results.db")).completed()) == 1
    assert CliRunner().invoke(cli.app, ["plan", "e.yaml"]).output.count(arn) == 1


def test_untagged_bedrock_runs_use_the_model_directly(bedrock_project, monkeypatch):
    for var in envvars.names("BEDROCK_TAGS"):
        monkeypatch.delenv(var, raising=False)
    result = CliRunner().invoke(cli.app, ["run", "e.yaml"])
    assert result.exit_code == 0, result.output
    assert "TD_BEDROCK_TAGS is not set, so this spend is untagged" in result.output
    assert bedrock_project.calls("bedrock") == []


def test_run_stops_before_any_run_when_the_login_has_lapsed(bedrock_project):
    bedrock_project.set(logged_out=True)
    result = CliRunner().invoke(cli.app, ["run", "e.yaml"])
    assert result.exit_code == 1
    assert "aws sso login --profile sandbox/Dev" in result.output
    assert not Path("runs").exists()
