import dataclasses
import io
import json
import time
from pathlib import Path

from rich.console import Console
from test_runner import ScriptAdapter, spec

from tokendiff.adapters import ADAPTERS
from tokendiff.config import Profile, RetryPolicy, Task
from tokendiff.matrix import RunSpec
from tokendiff.progress import QUIET_ALERT, QUIET_WARN, ActiveRun, LiveProgress
from tokendiff.runner import Reporter, run_all
from tokendiff.store import Store


class Recorder(Reporter):
    def __init__(self):
        self.calls = []

    def begin(self, total, skipped):
        self.calls.append(("begin", total, skipped))

    def phase(self, spec, phase):
        self.calls.append(phase)

    def done(self, spec, rec, parsed):
        self.calls.append(("done", rec.status))

    def end(self):
        self.calls.append("end")


def test_reporter_sees_every_phase(toy_repo, tmp_path):
    rec = Recorder()
    task = Task(prompt="go", setup="true", verify="grep -q agent n.txt")
    s = spec(toy_repo, tmp_path, task=task)
    args = ([s], {"script": ScriptAdapter()}, Store(tmp_path / "db"))
    run_all(*args, tmp_path / "runs", reporter=rec)
    assert rec.calls == [
        ("begin", 1, 0),
        "prepare",
        "setup",
        "precheck",
        "agent",
        "verify",
        "record",
        ("done", "ok"),
        "end",
    ]
    rec.calls.clear()
    run_all(*args, tmp_path / "runs", reporter=rec)
    assert rec.calls == [("begin", 0, 1), "end"]


def test_plain_output_when_not_a_terminal(toy_repo, tmp_path):
    out = io.StringIO()
    # Narrower than any line below: each event must still be one line.
    console = Console(file=out, force_terminal=False, width=30)
    progress = LiveProgress({"script": ScriptAdapter()}, timeout=60, console=console)
    run_all(
        [spec(toy_repo, tmp_path, task=Task(prompt="go", verify="grep -q agent n.txt"))],
        {"script": ScriptAdapter()},
        Store(tmp_path / "db"),
        tmp_path / "runs",
        reporter=progress,
    )
    lines = out.getvalue().splitlines()
    assert lines[0] == "1 runs to go"
    assert lines[1] == "start  script · m · baseline · main #0"
    assert lines[2].startswith("✓ ok          script · m · baseline · main #0  17 tok")
    assert lines[2].endswith("verify pass")
    assert lines[3].startswith("Done in") and "1 ok" in lines[3]


def step(tokens_in: int, tokens_out: int) -> str:
    return json.dumps(
        {"type": "step_finish", "part": {"tokens": {"input": tokens_in, "output": tokens_out}}}
    )


def _dummy_spec() -> RunSpec:
    return RunSpec(
        experiment="e",
        repo="r",
        mirror=Path("m"),
        ref="main",
        sha="abc",
        harness="script",
        harness_version="0",
        model="fake/m",
        profile=Profile(name="baseline", path=None, hash="baseline"),
        repeat=0,
        task=Task(prompt="go"),
    )


def test_active_run_counts_events_and_tokens(tmp_path):
    events = tmp_path / "events.jsonl"
    run = ActiveRun(_dummy_spec(), events, phase="agent")
    adapter = ADAPTERS["opencode"]

    run.poll(adapter, time.monotonic())  # no file yet
    assert (run.events, run.last_event) == (0, None)

    events.write_text(step(100, 10) + "\n" + '{"type": "text"}\n')
    run.poll(adapter, now := time.monotonic())
    assert (run.events, run.tokens, run.last_event) == (2, 110, now)

    with events.open("a") as f:
        f.write(step(50, 5) + "\n")
    run.poll(adapter, time.monotonic() + 5)  # past the re-parse throttle
    assert (run.events, run.tokens) == (3, 165)


def test_active_run_skips_mid_run_parsing_for_claude_code(tmp_path, monkeypatch):
    events = tmp_path / "events.jsonl"
    events.write_text('{"type": "assistant"}\n')
    run = ActiveRun(_dummy_spec(), events, phase="agent")
    cc = ADAPTERS["claude-code"]
    monkeypatch.setattr(
        cc, "parse", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("parsed"))
    )
    run.poll(cc, time.monotonic() + 5)
    assert (run.events, run.tokens) == (1, 0)


def test_quiet_run_changes_colour():
    progress = LiveProgress(ADAPTERS, timeout=600, console=Console(file=io.StringIO()))
    run = ActiveRun(_dummy_spec(), Path("/nonexistent"), phase="agent")
    now = time.monotonic()

    def quiet_cell(seconds):
        run.last_event = now - seconds
        return progress.run_cells(run, now)[2]

    assert quiet_cell(1).style == "dim"
    assert quiet_cell(QUIET_WARN).style == "yellow"
    assert quiet_cell(QUIET_ALERT).style == "red"
    assert quiet_cell(QUIET_ALERT).plain == "last event 2:00 ago"
    run.last_event = None
    assert progress.run_cells(run, run.phase_started + 3)[2].plain == "no output for 0:03"


def test_live_display_survives_parallel_runs(toy_repo, tmp_path):
    out = io.StringIO()
    console = Console(file=out, force_terminal=True, color_system=None, width=200)
    progress = LiveProgress({"script": ScriptAdapter("sleep")}, timeout=1, jobs=2, console=console)
    s = spec(toy_repo, tmp_path, task=Task(prompt="go", timeout=1))
    specs = [s, dataclasses.replace(s, repeat=1)]
    run_all(
        specs,
        {"script": ScriptAdapter("sleep")},
        Store(tmp_path / "db"),
        tmp_path / "runs",
        jobs=2,
        reporter=progress,
    )
    text = out.getvalue()
    assert text.count("timeout") >= 2
    assert "2 timeout" in text
    assert "events" in text  # at least one live frame showed event counts


def test_error_note_explains_api_errors():
    note = LiveProgress.error_note
    assert note(0, None).plain == ""
    assert note(1, None).plain == "  1 API error, retried OK"
    assert note(9, "overloaded").plain == "  9 API errors, gave up: overloaded"
    assert note(0, "boom").plain == "  error: boom"


def test_retry_is_shown(toy_repo, tmp_path, monkeypatch):
    monkeypatch.setenv("COUNT_FILE", str(tmp_path / "count"))
    out = io.StringIO()
    console = Console(file=out, force_terminal=False, width=200)
    adapters = {"script": ScriptAdapter("api_fail_then_ok")}
    run_all(
        [spec(toy_repo, tmp_path)],
        adapters,
        Store(tmp_path / "db"),
        tmp_path / "runs",
        passthrough=["COUNT_FILE"],
        reporter=LiveProgress(adapters, timeout=60, console=console),
        retry=RetryPolicy(retries=2, backoff=0),
    )
    lines = out.getvalue().splitlines()
    assert lines[2] == "↻ retry 1/2 in 0:00  script · m · baseline · main #0  gave up: overloaded"
    assert lines[3].startswith("✓ ok          script · m · baseline · main #0  47 tok")
    assert "· 2 attempts" in lines[3] and "1 API error, retried OK" in lines[3]


def test_interrupt_is_not_reported_as_done():
    out = io.StringIO()
    progress = LiveProgress({}, timeout=60, console=Console(file=out, force_terminal=False))
    progress.begin(total=3, skipped=0)
    progress.interrupt(running=1)
    progress.end()
    lines = out.getvalue().splitlines()
    assert (
        lines[1] == "Stopping 1 run in progress. It won't be saved, and will run again next time."
    )
    assert lines[2].startswith("Interrupted after") and lines[2].endswith("nothing finished")
