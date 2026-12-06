import dataclasses
import json
import os
import signal
import sys
import threading
import time
from pathlib import Path

import pytest

from tokendiff import procs
from tokendiff.adapters.base import Adapter
from tokendiff.config import Preflight, Profile, ProfileSpec, RetryPolicy, Task
from tokendiff.matrix import RunSpec
from tokendiff.refs import mirror, resolve
from tokendiff.runner import (
    Reporter,
    backoff_delay,
    classify,
    execute,
    parse_run,
    run_all,
    verify_score,
)
from tokendiff.store import Store
from tokendiff.usage import ParsedRun, Usage
from tokendiff.workspace import SCRATCH_ROOT, numstat_from_patch, paths_from_patch

# Stands in for a harness binary: edits the repo, reports its env, emits JSONL usage.
AGENT = r"""
import json, os, subprocess, sys, time
mode = sys.argv[1]
if mode == "crash":
    sys.exit(1)
if mode.startswith("api_fail"):
    # Like pi giving up on an overloaded provider: some usage, then an API error, exit 0.
    path = os.environ["COUNT_FILE"]
    n = int(open(path).read()) if os.path.exists(path) else 0
    open(path, "w").write(str(n + 1))
    print(json.dumps({"type": "usage", "in": 10, "out": 5}))
    if mode == "api_fail" or n == 0:
        print(json.dumps({"type": "api_error", "msg": "overloaded"}))
        sys.exit(0)
if mode in ("daily_cap", "session_limit", "five_hour_limit", "memory_guard"):
    print(json.dumps({"type": "usage", "in": 10, "out": 5}))
    msg = {
        "daily_cap": "Rate limit exceeded: free-models-per-day-high-balance.",
        # claude-code 2.1.302 on a subscription.
        "session_limit": "You've hit your session limit \u00b7 resets 1:40am (Australia/Sydney)",
        # 2.1.312.
        "five_hour_limit": "You've hit your 5-hour limit \u00b7 resets 10:50pm (Australia/Sydney)",
        # oMLX 2026-11 via opencode, shortened.
        "memory_guard": '{"code": "prefill_memory_exceeded", "type": "invalid_request_error"}',
    }[mode]
    print(json.dumps({"type": "api_error", "msg": msg}))
    sys.exit(0)
if mode in ("orphan", "spawn_sleep"):
    child = subprocess.Popen(["sleep", "60"])
    open(os.environ["PID_FILE"], "w").write(str(child.pid))
json.dump(
    {"status": subprocess.check_output(["git", "status", "--porcelain"], text=True),
     "log": subprocess.check_output(["git", "log", "-2", "--format=%s"], text=True).split(),
     "files": sorted(os.listdir("."))},
    open(os.path.join(os.environ["HOME"], "seen.json"), "w"),
)
open("n.txt", "w").write("agent was here")
print("not json")
print(json.dumps({"type": "tool", "name": "bash", "bytes": 12}))
print(json.dumps({"type": "usage", "in": 10, "out": 5, "id": "gen-test"}), flush=True)
open(os.path.join(os.environ["TMPDIR"], "scratch.txt"), "w").write("tmp")
json.dump({k: os.environ.get(k) for k in ("HOME", "SECRET", "ANTHROPIC_API_KEY", "PROFILE_VAR",
                                          "CACHE_MODE", "TMPDIR")},
          open(os.path.join(os.environ["HOME"], "env.json"), "w"))
if mode in ("sleep", "spawn_sleep"):
    time.sleep(30)
if mode == "rm_git":
    os.remove(".git")  # a worktree's .git is a file
print(json.dumps({"type": "usage", "in": 1, "out": 1}))
sys.exit(3 if mode == "fail" else 0)
"""


class ScriptAdapter(Adapter):
    name = "script"
    binary = "script"
    providers = frozenset({"fake"})

    def __init__(self, mode: str = "ok"):
        self.mode = mode

    def version(self) -> str:
        return "0"

    def config_dir(self, home):
        return home / ".script"

    def cache_env(self, mode):
        return {} if mode == "default" else {"CACHE_MODE": mode}

    def install_profile(self, inv):
        d = self.config_dir(inv.home)
        d.mkdir(parents=True, exist_ok=True)
        (d / "installed").write_text(inv.profile.name)

    def command(self, inv):
        return [sys.executable, "-c", AGENT, self.mode]

    def parse(self, events, model):
        p = ParsedRun(turns=0)
        for e in events:
            if e["type"] == "api_error":
                p.api_errors, p.error = p.api_errors + 1, e["msg"]
                continue
            if e["type"] == "tool":
                p.call(e["name"])
                p.tool_bytes += e["bytes"]
                continue
            p.error = None
            if "id" in e:
                p.request_ids.append(e["id"])
            p.add(model, Usage(input_uncached=e["in"], output=e["out"]))
            p.turns += 1
        return p


def spec(
    toy_repo: Path,
    tmp_path: Path,
    profile: Profile | None = None,
    harness_config=None,
    task: Task | None = None,
) -> RunSpec:
    m = mirror(str(toy_repo), cache=tmp_path / "cache")
    return RunSpec(
        experiment="e",
        repo=str(toy_repo),
        mirror=m,
        ref="main",
        sha=resolve(m, ["main"])[0].sha,
        harness="script",
        harness_version="0",
        model="fake/m",
        profile=profile or Profile(name="baseline", path=None, hash="baseline"),
        repeat=0,
        task=task or Task(prompt="go"),
        harness_config=harness_config,
    )


HOST = {"PATH": "/usr/bin:/bin", "HOME": "/nonexistent", "SECRET": "s", "ANTHROPIC_API_KEY": "k"}


def run(toy_repo, tmp_path, mode="ok", task=None, **kw):
    return execute(
        spec(toy_repo, tmp_path, kw.pop("profile", None), task=task),
        ScriptAdapter(mode),
        tmp_path / "runs",
        host_env=kw.pop("host_env", HOST),
        **kw,
    )


def assert_dead(pid: int) -> None:
    # The killed process may take a moment to be reaped by init.
    for _ in range(250):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.02)
    os.kill(pid, 9)
    pytest.fail(f"pid {pid} survived the run")


def test_ok_run_isolated_and_verified(toy_repo, tmp_path):
    prof = Profile(name="p", path=None, hash="h", spec=ProfileSpec(env={"PROFILE_VAR": "v"}))
    task = Task(prompt="go", setup="echo setup > setup.txt", verify="grep -q agent n.txt")
    rec, parsed = run(toy_repo, tmp_path, task=task, profile=prof, keep=True)

    run_dir = Path(rec.run_dir)
    assert (rec.status, rec.exit_code, rec.verify_passed, rec.turns) == ("ok", 0, True, 2)
    assert parsed.usage == {"fake/m": Usage(input_uncached=11, output=6)}
    assert (rec.tool_calls, rec.tool_bytes, rec.peak_input) == (1, 12, 10)
    env = json.loads((run_dir / "home/env.json").read_text())
    # The agent works outside the user's home dir, so their own CLAUDE.md etc. can't leak in.
    assert env == {
        "HOME": str(SCRATCH_ROOT / rec.run_id / "home"),
        "SECRET": None,
        "ANTHROPIC_API_KEY": "k",
        "PROFILE_VAR": "v",
        "CACHE_MODE": None,
        # Its own, not the user's: opencode keeps scratch files in $TMPDIR/opencode.
        "TMPDIR": str(SCRATCH_ROOT / rec.run_id / "tmp"),
    }
    assert (run_dir / "home/.script/installed").read_text() == "p"
    diff = (run_dir / "diff.patch").read_text()
    assert "+agent was here" in diff and "setup.txt" in diff
    # n.txt: one line replaced; setup.txt: one line added.
    assert (rec.files_changed, rec.insertions, rec.deletions) == (2, 2, 1)
    assert numstat_from_patch(run_dir / "diff.patch") == (2, 2, 1)
    assert numstat_from_patch(run_dir / "nope.patch") is None
    # Patches saved by earlier versions have no final newline; an unchanged repo has none at all.
    (run_dir / "old.patch").write_text(diff.rstrip("\n"))
    assert numstat_from_patch(run_dir / "old.patch") == (2, 2, 1)
    (run_dir / "empty.patch").write_text("")
    assert numstat_from_patch(run_dir / "empty.patch") == (0, 0, 0)
    assert paths_from_patch(run_dir / "diff.patch") == ["n.txt", "setup.txt"]
    assert paths_from_patch(run_dir / "nope.patch") == []
    assert Path.home() not in SCRATCH_ROOT.parents
    assert not (SCRATCH_ROOT / rec.run_id).exists()


def test_verify_leaves_no_files_behind(toy_repo, tmp_path):
    # Both the precheck (fails) and the real check (passes) write a cache, like a test run.
    verify = "mkdir -p junk && echo x > junk/cache.pyc && grep -q agent n.txt"
    task = Task(prompt="go", setup="echo setup > setup.txt", verify=verify)
    rec, _ = run(toy_repo, tmp_path, task=task)
    assert (rec.status, rec.verify_passed) == ("ok", True)
    # setup's output is kept, as before; the checks' caches are not the agent's work.
    assert paths_from_patch(Path(rec.run_dir) / "diff.patch") == ["n.txt", "setup.txt"]


def test_verify_edits_to_tracked_files_are_not_the_agents(toy_repo, tmp_path):
    # Like a snapshot test that rewrites its snapshot: n.txt is tracked, so no_new_files keeps it.
    task = Task(prompt="go", verify="grep -q agent n.txt && echo verifier >> n.txt")
    rec, _ = run(toy_repo, tmp_path, task=task)
    assert (rec.status, rec.verify_passed) == ("ok", True)
    patch = (Path(rec.run_dir) / "diff.patch").read_text()
    assert "+agent was here" in patch and "verifier" not in patch
    assert (rec.files_changed, rec.insertions, rec.deletions) == (1, 1, 1)


def test_timeout_still_records_partial_usage(toy_repo, tmp_path):
    rec, parsed = run(toy_repo, tmp_path, "sleep", Task(prompt="go", timeout=1))
    assert (rec.status, rec.exit_code) == ("timeout", None)
    assert parsed.total == Usage(input_uncached=10, output=5)
    assert not Path(rec.run_dir, "home").exists()


@pytest.mark.parametrize(
    "compression, kept", [("zstd", "events.jsonl.zst"), ("none", "events.jsonl")]
)
def test_events_are_compressed_unless_turned_off(toy_repo, tmp_path, compression, kept):
    rec, parsed = run(toy_repo, tmp_path, compression=compression)
    run_dir = Path(rec.run_dir)
    assert sorted(p.name for p in run_dir.glob("events.jsonl*")) == [kept]
    assert parse_run(ScriptAdapter(), run_dir, "fake/m").total == parsed.total


def test_verify_score(toy_repo, tmp_path):
    # A failed check that says how much was right keeps that as partial credit.
    rec, _ = run(toy_repo, tmp_path, task=Task(prompt="go", verify="echo '3/4 right'; false"))
    assert (rec.verify_passed, rec.verify_score) == (False, 0.75)
    rec, _ = run(toy_repo, tmp_path, task=Task(prompt="go", verify="grep -q agent n.txt"))
    assert (rec.verify_passed, rec.verify_score) == (True, None)

    log = tmp_path / "verify.log"
    log.write_text("Ran 27 tests in 0.000s\n\nOK\n5/6 right\nTraceback ...\nAssertionError\n")
    assert verify_score(log) == 5 / 6
    log.write_text("1/2 right\n68/75 prices right\n")
    assert verify_score(log) == 68 / 75  # the last one
    log.write_text("Ran 27 tests in 0.000s\nsee docs/2024/03 \n0/0 right\n")
    assert verify_score(log) is None
    assert verify_score(tmp_path / "missing.log") is None


def test_outcomes(toy_repo, tmp_path):
    rec, _ = run(toy_repo, tmp_path, "fail", Task(prompt="go", verify="false"))
    assert (rec.status, rec.exit_code, rec.verify_passed) == ("error", 3, False)

    # No tokens spent: the harness never got going, so the run is retryable.
    rec, _ = run(toy_repo, tmp_path, "crash")
    assert (rec.status, rec.exit_code) == ("infra_error", 1)

    rec, parsed = run(toy_repo, tmp_path, task=Task(prompt="go", setup="exit 1"))
    assert (rec.status, rec.error, parsed) == ("infra_error", "setup failed", None)


def test_agent_that_removes_its_checkout_is_recorded(toy_repo, tmp_path):
    # Seen in #35's replication: `git worktree remove` on the agent's own checkout.
    rec, parsed = run(toy_repo, tmp_path, "rm_git", Task(prompt="go", verify="grep -q agent n.txt"))
    assert (rec.status, rec.verify_passed) == ("error", None)
    assert "checkout" in rec.error
    assert parsed.total == Usage(input_uncached=11, output=6)  # the tokens still count


def test_verify_must_fail_before_the_agent_runs(toy_repo, tmp_path):
    # n.txt exists already, so this task is done before the agent starts: a task bug.
    rec, parsed = run(toy_repo, tmp_path, task=Task(prompt="go", verify="test -f n.txt"))
    assert (rec.status, rec.error) == ("infra_error", "verify passed before the agent ran")
    assert parsed is None
    run_dir = Path(rec.run_dir)
    assert (run_dir / "precheck.log").exists() and not (run_dir / "events.jsonl").exists()
    assert rec.files_changed is None

    task = Task(prompt="go", verify="test -f n.txt", verify_before="ignore")
    rec, _ = run(toy_repo, tmp_path / "b", task=task)
    assert (rec.status, rec.verify_passed) == ("ok", True)


def test_run_all_caches_precheck_across_repeats(toy_repo, tmp_path, monkeypatch):
    count = tmp_path / "prechecks"
    monkeypatch.setenv("COUNT_FILE", str(count))
    # Counts how many times verify ran while n.txt still lacked "agent" (i.e. precheck only).
    verify = 'grep -q agent n.txt || { echo p >> "$COUNT_FILE"; exit 1; }'
    task = Task(prompt="go", verify=verify)
    s = spec(toy_repo, tmp_path, task=task)
    specs = [s, dataclasses.replace(s, repeat=1), dataclasses.replace(s, repeat=2)]
    recs = run_all(
        specs,
        {"script": ScriptAdapter()},
        Store(tmp_path / "r.db"),
        tmp_path / "runs",
        passthrough=["COUNT_FILE"],
    )
    assert all(r.status == "ok" and r.verify_passed for r in recs)
    assert count.read_text().splitlines() == ["p"]  # precheck ran once for all 3 repeats
    assert all((Path(r.run_dir) / "precheck.log").is_file() for r in recs)


def test_classify():
    spent = ParsedRun(usage={"m": Usage(output=1)})
    nothing = ParsedRun()
    assert classify(0, spent) == "ok"
    assert classify(0, nothing) == "infra_error"  # a silent failure, not a zero-work success
    assert classify(2, spent) == "error"
    assert classify(2, nothing) == "infra_error"
    assert classify(None, spent) == "timeout"
    assert classify(None, nothing) == "infra_error"
    assert classify(0, None) == "parse_error"
    # pi exits 0 even after giving up on a failing API.
    gave_up = ParsedRun(usage={"m": Usage(output=1)}, error="overloaded")
    assert classify(0, gave_up) == "error"
    # ...or when every request failed, so nothing was spent.
    assert classify(0, ParsedRun(error="overloaded", api_errors=3)) == "infra_error"


@pytest.mark.parametrize(("mode", "timeout"), [("spawn_sleep", 1), ("orphan", 30)])
def test_agent_children_are_killed(toy_repo, tmp_path, mode, timeout):
    pid_file = tmp_path / "child.pid"
    host = HOST | {"PID_FILE": str(pid_file)}
    run(
        toy_repo,
        tmp_path,
        mode,
        Task(prompt="go", timeout=timeout),
        host_env=host,
        passthrough=["PID_FILE"],
    )
    assert_dead(int(pid_file.read_text()))


def test_setup_timeout_kills_background_jobs(toy_repo, tmp_path):
    pid_file = tmp_path / "bg.pid"
    task = Task(prompt="go", setup=f"sleep 60 & echo $! > {pid_file}; sleep 60", timeout=1)
    rec, _ = run(toy_repo, tmp_path, task=task)
    assert rec.status == "infra_error"
    assert_dead(int(pid_file.read_text()))


@pytest.fixture
def not_stopping():
    yield
    procs.stopping.clear()


def test_run_group_refuses_to_start_while_stopping(not_stopping):
    procs.stopping.set()
    with pytest.raises(procs.Interrupted):
        procs.run_group(["true"], 5)


def test_ctrl_c_stops_the_run_and_saves_nothing(toy_repo, tmp_path, not_stopping):
    # Agents run in their own session, so Ctrl-C reaches only us; we must stop them.
    pid_file = tmp_path / "child.pid"
    store = Store(tmp_path / "r.db")
    task = Task(prompt="go", timeout=30)
    first, second = spec(toy_repo, tmp_path, task=task), spec(toy_repo, tmp_path, task=task)
    second = dataclasses.replace(second, repeat=1)
    started = []

    class CtrlC(Reporter):
        def start(self, spec, run_dir):
            started.append(spec.run_id)

        def phase(self, spec, phase):
            if phase == "agent":
                threading.Timer(1, os.kill, (os.getpid(), signal.SIGINT)).start()

    os.environ["PID_FILE"] = str(pid_file)
    t0 = time.monotonic()
    try:
        with pytest.raises(KeyboardInterrupt):
            run_all(
                [first, second],
                {"script": ScriptAdapter("spawn_sleep")},
                store,
                tmp_path / "runs",
                passthrough=["PID_FILE"],
                reporter=CtrlC(),
            )
    finally:
        del os.environ["PID_FILE"]
    assert time.monotonic() - t0 < 10
    assert started == [first.run_id]
    assert store.completed() == set()  # so it runs again next time
    assert_dead(int(pid_file.read_text()))
    assert not (SCRATCH_ROOT / first.run_id).exists()


def test_run_all_retries_only_infra_errors(toy_repo, tmp_path):
    store = Store(tmp_path / "r.db")
    s = spec(toy_repo, tmp_path)

    def go(mode):
        return run_all([s], {"script": ScriptAdapter(mode)}, store, tmp_path / "runs")

    assert [r.status for r in go("crash")] == ["infra_error"]
    assert [r.status for r in go("fail")] == ["error"]  # retried
    assert go("ok") == []  # a failed run that spent tokens is a final result
    assert store.usage(s.run_id)["fake/m"].output == 6


def test_harness_config_installed_before_profile(toy_repo, tmp_path):
    hc = tmp_path / "hc"
    (hc / "sub").mkdir(parents=True)
    (hc / "sub/models.json").write_text("{}")
    (hc / "installed").write_text("from harness config")
    rec, _ = execute(
        spec(toy_repo, tmp_path, harness_config=hc),
        ScriptAdapter(),
        tmp_path / "runs",
        host_env=HOST,
        keep=True,
    )
    home = Path(rec.run_dir) / "home"
    assert (home / ".script/sub/models.json").read_text() == "{}"
    # The profile is installed afterwards, so its file of the same name wins.
    assert (home / ".script/installed").read_text() == "baseline"


class Routed(ScriptAdapter):
    def route(self, model, env, target=""):
        env.pop("ANTHROPIC_API_KEY")
        env["CACHE_MODE"] = model


def test_route_edits_the_agent_env(toy_repo, tmp_path):
    rec, _ = execute(
        spec(toy_repo, tmp_path), Routed(), tmp_path / "runs", host_env=HOST, keep=True
    )
    env = json.loads(Path(rec.run_dir, "home/env.json").read_text())
    assert (env["ANTHROPIC_API_KEY"], env["CACHE_MODE"]) == (None, "fake/m")


def test_cache_mode_env_reaches_agent_and_profile_can_override(toy_repo, tmp_path):
    off = dataclasses.replace(spec(toy_repo, tmp_path), cache="off")
    rec, _ = execute(off, ScriptAdapter(), tmp_path / "runs", host_env=HOST, keep=True)
    assert json.loads(Path(rec.run_dir, "home/env.json").read_text())["CACHE_MODE"] == "off"
    assert rec.cache == "off"

    prof = Profile(name="p", path=None, hash="h", spec=ProfileSpec(env={"CACHE_MODE": "mine"}))
    s = dataclasses.replace(spec(toy_repo, tmp_path, prof), cache="off")
    rec, _ = execute(s, ScriptAdapter(), tmp_path / "runs2", host_env=HOST, keep=True)
    assert json.loads(Path(rec.run_dir, "home/env.json").read_text())["CACHE_MODE"] == "mine"


def test_backoff_doubles_and_is_capped():
    policy = RetryPolicy(retries=5, backoff=30, max_backoff=100)
    assert [backoff_delay(n, policy) for n in range(1, 5)] == [30, 60, 100, 100]


class Recorder(Reporter):
    def __init__(self):
        self.retries = []

    def retry(self, spec, attempt, retries, delay, error):
        self.retries.append((attempt, retries, delay, error))


def retry_run(toy_repo, tmp_path, mode, retries):
    store, rep = Store(tmp_path / "r.db"), Recorder()
    s = spec(toy_repo, tmp_path)
    [rec] = run_all(
        [s],
        {"script": ScriptAdapter(mode)},
        store,
        tmp_path / "runs",
        passthrough=["COUNT_FILE"],
        reporter=rep,
        retry=RetryPolicy(retries=retries, backoff=0),
    )
    return rec, store.usage(s.run_id)["fake/m"], rep.retries


@pytest.fixture
def count_file(tmp_path, monkeypatch):
    monkeypatch.setenv("COUNT_FILE", str(tmp_path / "count"))
    return tmp_path / "count"


def test_api_failure_is_retried_and_all_attempts_count(toy_repo, tmp_path, count_file):
    rec, usage, retries = retry_run(toy_repo, tmp_path, "api_fail_then_ok", retries=2)
    assert (rec.status, rec.attempts, rec.api_errors, rec.error) == ("ok", 2, 1, None)
    assert retries == [(1, 2, 0, "overloaded")]
    # First attempt: 10/5. Second: 10/5, then 10/5 and 1/1.
    assert usage == Usage(input_uncached=31, output=16)
    run_dir = Path(rec.run_dir)
    assert (run_dir / "attempts/1/events.jsonl.zst").exists()
    (run_dir / "attempts/.DS_Store").touch()  # Finder leaves these; parse_run must skip them
    assert not run_dir.with_name(f".{run_dir.name}.attempts").exists()
    # A reparse reads the earlier attempt too.
    assert parse_run(ScriptAdapter(), run_dir, "fake/m").total == usage


def test_api_failure_gives_up_after_retries(toy_repo, tmp_path, count_file):
    rec, usage, retries = retry_run(toy_repo, tmp_path, "api_fail", retries=2)
    assert (rec.status, rec.attempts, rec.api_errors) == ("error", 3, 3)
    assert [r[0] for r in retries] == [1, 2]
    assert usage == Usage(input_uncached=30, output=15)
    assert count_file.read_text() == "3"


def test_retry_off_by_default_and_only_for_api_errors(toy_repo, tmp_path, count_file):
    rec, _, retries = retry_run(toy_repo, tmp_path, "api_fail", retries=0)
    assert (rec.status, rec.attempts, retries) == ("error", 1, [])

    # A non-zero exit without an API error is a normal failure, not retried.
    (tmp_path / "b").mkdir()
    rec, _, retries = retry_run(toy_repo, tmp_path / "b", "fail", retries=2)
    assert (rec.status, rec.attempts, retries) == ("error", 1, [])


@pytest.mark.parametrize(
    "mode, reason",
    [
        ("daily_cap", "OpenRouter's daily free-model limit"),
        ("session_limit", "the Claude subscription's usage limit"),
        ("five_hour_limit", "the Claude subscription's usage limit"),
        ("memory_guard", "oMLX's memory guard"),
    ],
)
def test_quota_stops_the_whole_run(toy_repo, tmp_path, mode, reason):
    class Stops(Recorder):
        stopped = None

        def stop(self, reason, left):
            self.stopped = (reason, left)

    store, rep = Store(tmp_path / "r.db"), Stops()
    first = spec(toy_repo, tmp_path)
    specs = [first] + [dataclasses.replace(first, repeat=n) for n in (1, 2)]
    results = run_all(
        specs,
        {"script": ScriptAdapter(mode)},
        store,
        tmp_path / "runs",
        reporter=rep,
        retry=RetryPolicy(retries=2, backoff=0),
    )
    # No retry, and cut short by our quota rather than the task, so it re-runs next time.
    assert [(r.status, r.attempts) for r in results] == [("infra_error", 1)]
    assert rep.retries == [] and store.completed() == set()
    assert rep.stopped == (reason, 2)


def test_preflight_is_committed_before_the_agent(toy_repo, tmp_path):
    pf = Preflight(
        remove=["**/n.txt"],
        run='mkdir docs && echo hi > docs/new.md && echo "$TH_ROOT" > "$HOME/th_root"',
    )
    s = dataclasses.replace(spec(toy_repo, tmp_path), preflight="strip", preflight_spec=pf)
    rec, _ = execute(s, ScriptAdapter(), tmp_path / "runs", host_env=HOST, keep=True)
    run_dir = Path(rec.run_dir)
    assert (rec.status, rec.preflight) == ("ok", "strip")
    # The agent sees a clean repo without the file, so it has no reason to restore it.
    seen = json.loads((run_dir / "home/seen.json").read_text())
    # `run`'s own changes are committed too, folded into the checked-out commit so the
    # history looks the same as in an unchanged run.
    assert seen == {"status": "", "log": ["c10", "c9"], "files": [".git", "docs"]}
    assert (run_dir / "home/th_root").read_text().strip() == os.getcwd()
    assert "removed n.txt" in (run_dir / "preflight.log").read_text()
    # The diff shows only the agent's work, not the preflight's deletion.
    patch = (run_dir / "diff.patch").read_text()
    assert "+agent was here" in patch and "-10" not in patch


def test_failed_preflight_stops_the_run(toy_repo, tmp_path):
    pf = Preflight(run="exit 3")
    s = dataclasses.replace(spec(toy_repo, tmp_path), preflight="bad", preflight_spec=pf)
    rec, parsed = execute(s, ScriptAdapter(), tmp_path / "runs", host_env=HOST)
    assert (rec.status, rec.error, parsed) == ("infra_error", "preflight failed", None)
    assert not Path(rec.run_dir, "events.jsonl").exists()


def test_preflight_preview(toy_repo, tmp_path):
    from tokendiff.preflight import preview

    m = mirror(str(toy_repo), cache=tmp_path / "cache")
    sha = resolve(m, ["main"])[0].sha
    assert "1 file changed" in preview(Preflight(remove=["n.txt"]), m, sha, 60)
    assert preview(Preflight(remove=["**/CLAUDE.md"]), m, sha, 60) == ""
    assert preview(Preflight(run="false"), m, sha, 60) is None


@pytest.fixture
def fake_openrouter(monkeypatch):
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from tokendiff import openrouter

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            ok = self.path == "/generation?id=gen-test"
            self.send_response(200 if ok else 404)
            self.end_headers()
            self.wfile.write(json.dumps({"data": {"provider_name": "Nvidia"}}).encode())

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(openrouter, "API", f"http://127.0.0.1:{server.server_port}")
    yield
    server.shutdown()


def test_openrouter_runs_record_their_upstream(toy_repo, tmp_path, monkeypatch, fake_openrouter):
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    store = Store(tmp_path / "r.db")
    s = dataclasses.replace(spec(toy_repo, tmp_path), model="openrouter/fake/m")
    [rec] = run_all([s], {"script": ScriptAdapter()}, store, tmp_path / "runs")
    assert rec.upstream == "Nvidia"
    assert store.runs()[0]["upstream"] == "Nvidia"
    gens = json.loads(Path(rec.run_dir, "openrouter.json").read_text())
    assert gens == [{"id": "gen-test", "provider_name": "Nvidia"}]

    # Other providers are never looked up.
    s = dataclasses.replace(spec(toy_repo, tmp_path), repeat=1)
    [rec] = run_all([s], {"script": ScriptAdapter()}, store, tmp_path / "runs")
    assert rec.upstream is None and not Path(rec.run_dir, "openrouter.json").exists()


class BedrockAgent(ScriptAdapter):
    """Reports the AWS env and model ID it was given."""

    def route(self, model, env, target=""):
        env["ROUTED_TARGET"] = target

    def command(self, inv):
        code = (
            "import json, os; "
            "json.dump({k: v for k, v in os.environ.items() if k.startswith(('AWS_', 'ROUTED'))}"
            f" | {{'target': {inv.target!r}}}, open(os.environ['HOME'] + '/aws.json', 'w')); "
            "print(json.dumps({'type': 'usage', 'in': 1, 'out': 1}))"
        )
        return [sys.executable, "-c", code]


def test_bedrock_run_gets_the_profiles_credentials_but_not_the_profile(toy_repo, tmp_path, aws):
    arn = "arn:aws:bedrock:us-west-2:1:application-inference-profile/abc"
    s = dataclasses.replace(
        spec(toy_repo, tmp_path), model="bedrock/us.anthropic.x", inference_profile=arn
    )
    host = HOST | {"AWS_PROFILE": "sandbox/Dev", "AWS_REGION": "ap-southeast-2"}
    rec, _ = execute(s, BedrockAgent(), tmp_path / "runs", host_env=host, keep=True)
    assert rec.status == "ok", rec.error
    seen = json.loads(Path(rec.run_dir, "home/aws.json").read_text())
    assert seen == {
        "AWS_ACCESS_KEY_ID": "AKIA1",
        "AWS_SECRET_ACCESS_KEY": "secret",
        "AWS_SESSION_TOKEN": "token",
        "AWS_REGION": "ap-southeast-2",
        # No AWS_PROFILE: the run's HOME has no ~/.aws to look it up in.
        "ROUTED_TARGET": arn,
        "target": arn,
    }
    assert "secret" not in Path(rec.run_dir, "meta.json").read_text()


def test_bedrock_run_without_a_login_is_an_infra_error_to_run_again(toy_repo, tmp_path, aws):
    aws.set(logged_out=True)
    s = dataclasses.replace(spec(toy_repo, tmp_path), model="bedrock/us.anthropic.x")
    host = HOST | {"AWS_PROFILE": "sandbox/Dev"}
    rec, parsed = execute(s, BedrockAgent(), tmp_path / "runs", host_env=host)
    assert (rec.status, parsed) == ("infra_error", None)
    assert "aws sso login --profile sandbox/Dev" in rec.error


def test_other_models_get_no_aws_credentials(toy_repo, tmp_path, aws):
    host = HOST | {"AWS_PROFILE": "sandbox/Dev", "AWS_ACCESS_KEY_ID": "mine"}
    rec, _ = execute(spec(toy_repo, tmp_path), BedrockAgent(), tmp_path / "runs", host_env=host,
                     keep=True)  # fmt: skip
    seen = json.loads(Path(rec.run_dir, "home/aws.json").read_text())
    assert seen == {"ROUTED_TARGET": "", "target": ""}
    assert aws.calls() == []
