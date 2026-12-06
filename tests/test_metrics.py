"""User-defined measurements of the code (`metrics:`), run in a checkout of the base commit."""

import dataclasses
from pathlib import Path

import pytest
from test_runner import HOST, ScriptAdapter, spec

from tokendiff.config import Metric, Preflight
from tokendiff.metrics import Cache, parse_output
from tokendiff.runner import execute, run_all
from tokendiff.store import Store


def test_parse_output():
    assert parse_output("3", "loc") == {"loc": 3.0}
    assert parse_output("noise\n\n  4.5 \n", "loc") == {"loc": 4.5}
    assert parse_output('{"avg": 2, "max": 9.5}', "ccn") == {"ccn.avg": 2.0, "ccn.max": 9.5}
    for bad in ("", "hello", "[1]", "{}", '{"a": "1"}', '{"a": true}'):
        with pytest.raises(ValueError):
            parse_output(bad, "x")


METRICS = {
    "files": "git ls-files | wc -l",
    "n": {"run": "cat n.txt", "scope": "touched"},  # the base, not the agent's edit
    "touched": {"run": 'wc -l < "$TD_FILES"', "scope": "touched"},
    "after": {"run": "grep -c agent n.txt", "scope": "after"},  # the agent's edit applied
    "json": 'echo \'{"a": 1, "b": 2.5}\'',
    "root": 'test -d "$TH_ROOT" && echo 1',
    "fails": "echo 7; exit 3",
    "junk": "echo hello",
}


def with_metrics(s, metrics=METRICS, **kw):
    parsed = {k: Metric(run=v) if isinstance(v, str) else Metric(**v) for k, v in metrics.items()}
    return dataclasses.replace(s, metrics=parsed, **kw)


def test_measure_runs_in_the_base_checkout(toy_repo, tmp_path):
    s = with_metrics(spec(toy_repo, tmp_path))
    rec, _ = execute(s, ScriptAdapter(), tmp_path / "runs", host_env=HOST)
    assert rec.status == "ok"
    assert rec.metrics == {
        "files": 1.0,
        "n": 10.0,
        "touched": 1.0,
        "after": 1.0,
        "json.a": 1.0,
        "json.b": 2.5,
        "root": 1.0,
    }
    run_dir = Path(rec.run_dir)
    assert (run_dir / "touched.txt").read_text() == "n.txt\n"
    log = (run_dir / "metrics.log").read_text()
    assert "$ echo 7; exit 3\n[tokendiff] exit 3" in log
    assert "junk: last line is neither a number nor a JSON object: 'hello'" in log
    assert not list(run_dir.glob("*.out"))


def test_measure_sees_the_preflighted_commit(toy_repo, tmp_path):
    pf = Preflight(run="echo extra > extra.txt")
    s = with_metrics(spec(toy_repo, tmp_path), {"files": METRICS["files"]})
    s = dataclasses.replace(s, preflight="pf", preflight_spec=pf)
    rec, _ = execute(s, ScriptAdapter(), tmp_path / "runs", host_env=HOST)
    assert rec.metrics == {"files": 2.0}


def test_repo_metrics_are_measured_once_per_commit(toy_repo, tmp_path, monkeypatch):
    count = tmp_path / "count"
    monkeypatch.setenv("COUNT_FILE", str(count))
    metrics = {
        "repo": 'echo r >> "$COUNT_FILE"; echo 1',
        "touched": {"run": 'echo t >> "$COUNT_FILE"; echo 2', "scope": "touched"},
    }
    s = with_metrics(spec(toy_repo, tmp_path), metrics)
    specs = [s, dataclasses.replace(s, repeat=1)]
    store = Store(tmp_path / "r.db")
    adapters = {"script": ScriptAdapter()}
    recs = run_all(specs, adapters, store, tmp_path / "runs", passthrough=["COUNT_FILE"])
    assert [r.metrics for r in recs] == [{"repo": 1.0, "touched": 2.0}] * 2
    assert sorted(count.read_text().split()) == ["r", "t", "t"]
    assert store.metrics(specs[1].run_id) == {"repo": 1.0, "touched": 2.0}

    # Editing a metric's command recomputes it.
    cache = Cache()
    cache.values[(s.sha, "repo", "old command")] = {"repo": 99.0}
    rec, _ = execute(s, ScriptAdapter(), tmp_path / "runs2", host_env=HOST, metric_cache=cache)
    assert rec.metrics["repo"] == 1.0


def test_after_metrics_alone_skip_the_base_checkout(toy_repo, tmp_path, monkeypatch):
    from tokendiff.workspace import Workspace

    def no_base(self):
        raise AssertionError("checked out base for `after` metrics only")

    monkeypatch.setattr(Workspace, "checkout_base", no_base)
    metrics = {"after": {"run": "grep -c agent n.txt", "scope": "after"}}
    s = with_metrics(spec(toy_repo, tmp_path), metrics)
    rec, _ = execute(s, ScriptAdapter(), tmp_path / "runs", host_env=HOST)
    assert (rec.status, rec.metrics) == ("ok", {"after": 1.0})


def test_no_metrics_means_no_checkout(toy_repo, tmp_path):
    rec, _ = execute(spec(toy_repo, tmp_path), ScriptAdapter(), tmp_path / "runs", host_env=HOST)
    assert rec.metrics is None
    assert not (Path(rec.run_dir) / "touched.txt").exists()


def test_cached_repo_metrics_skip_base_checkout(toy_repo, tmp_path, monkeypatch):
    from tokendiff.workspace import Workspace

    calls = 0
    real_base = Workspace.checkout_base

    def tracked(self):
        nonlocal calls
        calls += 1
        return real_base(self)

    monkeypatch.setattr(Workspace, "checkout_base", tracked)
    s = with_metrics(spec(toy_repo, tmp_path), {"files": METRICS["files"]})
    specs = [s, dataclasses.replace(s, repeat=1), dataclasses.replace(s, repeat=2)]
    recs = run_all(specs, {"script": ScriptAdapter()}, Store(tmp_path / "r.db"), tmp_path / "runs")
    assert [r.metrics for r in recs] == [{"files": 1.0}] * 3
    assert calls == 1  # base worktree created only on the cache miss
