"""Live progress for `th run`: an overall bar plus one row per active run."""

from __future__ import annotations

import contextlib
import threading
import time
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from rich.console import Console, Group
from rich.live import Live
from rich.progress_bar import ProgressBar
from rich.spinner import Spinner
from rich.table import Table
from rich.text import Text

from tokendiff.adapters.base import Adapter
from tokendiff.matrix import RunSpec
from tokendiff.runner import Reporter, read_events
from tokendiff.store import RunRecord
from tokendiff.usage import ParsedRun

# Seconds without a new event before the row turns yellow, then red.
QUIET_WARN = 30
QUIET_ALERT = 120
# Re-parsing the whole event file is cheap but not free; limit how often it happens.
PARSE_EVERY = 2.0

STATUS_STYLE = {
    "ok": "green",
    "error": "red",
    "timeout": "yellow",
    "parse_error": "red",
    "infra_error": "magenta",
}


def fmt_duration(seconds: float) -> str:
    s = int(seconds)
    h, rem = divmod(s, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02}:{s:02}" if h else f"{m}:{s:02}"


def label(spec: RunSpec, task: bool = False) -> str:
    model = spec.model.split("/", 1)[-1]
    t = f" · {spec.task.name}" if task else ""
    cache = f" · cache={spec.cache}" if spec.cache != "default" else ""
    pf = f" · {spec.preflight}" if spec.preflight != "none" else ""
    tail = f"{cache}{pf} · {spec.ref} #{spec.repeat}"
    return f"{spec.harness} · {model} · {spec.profile.name}{t}{tail}"


@dataclass
class ActiveRun:
    spec: RunSpec
    events_path: Path
    started: float = field(default_factory=time.monotonic)
    phase: str = "prepare"
    phase_started: float = field(default_factory=time.monotonic)
    events: int = 0
    last_event: float | None = None
    tokens: int = 0
    api_errors: int = 0
    backoff: float = 0.0  # seconds of the current back-off wait
    _size: int = 0
    _parsed_size: int = 0
    _parsed_at: float = 0.0
    spinner: Spinner = field(default_factory=lambda: Spinner("dots", style="cyan"))

    def poll(self, adapter: Adapter, now: float) -> None:
        """Count new event lines and, now and then, re-parse for a live token total."""
        try:
            size = self.events_path.stat().st_size
        except FileNotFoundError:
            return
        if size > self._size:
            with self.events_path.open("rb") as f:
                f.seek(self._size)
                self.events += f.read(size - self._size).count(b"\n")
            self._size = size
            self.last_event = now
        if size != self._parsed_size and now - self._parsed_at >= PARSE_EVERY:
            self._parsed_at, self._parsed_size = now, size
            # claude-code only emits usage in its final `result` event, so mid-run full-file
            # re-parsing always returns 0 tokens and wastes CPU on large streams (e.g. oMLX).
            if adapter.name == "claude-code":
                return
            # A half-written stream may not parse yet.
            with contextlib.suppress(Exception):
                parsed = adapter.parse(read_events(self.events_path), self.spec.model)
                self.tokens, self.api_errors = parsed.total.total, parsed.api_errors


class LiveProgress(Reporter):
    def __init__(
        self,
        adapters: Mapping[str, Adapter],
        timeout: int,
        jobs: int = 1,
        console: Console | None = None,
        show_task: bool = False,  # name the task in each row; for multi-task experiments
    ):
        self.adapters = adapters
        self.timeout = timeout
        self.jobs = jobs
        self.show_task = show_task
        self.console = console or Console()
        self.interactive = self.console.is_terminal
        if not self.interactive:
            # Logs and CI get one line per event; Rich would otherwise wrap at 80 columns.
            self.console.soft_wrap = True
        self.active: dict[str, ActiveRun] = {}
        self.statuses: Counter[str] = Counter()
        self.durations: list[float] = []
        self.total = self.skipped = 0
        self.started = time.monotonic()
        self.lock = threading.Lock()
        self.live: Live | None = None
        self.interrupted = False

    # Reporter callbacks (worker threads)

    def begin(self, total: int, skipped: int) -> None:
        self.total, self.skipped = total, skipped
        self.started = time.monotonic()
        note = f", {skipped} already done" if skipped else ""
        self.console.print(f"[bold]{total} runs to go{note}[/]")
        if self.interactive and total:
            self.live = Live(
                get_renderable=self.render,
                console=self.console,
                refresh_per_second=4,
                transient=True,
            )
            self.live.start()

    def start(self, spec: RunSpec, run_dir: Path) -> None:
        with self.lock:
            self.active[spec.run_id] = ActiveRun(spec, run_dir / "events.jsonl")
        if not self.interactive:
            self.console.print(f"start  {label(spec, self.show_task)}", highlight=False)

    def phase(self, spec: RunSpec, phase: str) -> None:
        with self.lock:
            if run := self.active.get(spec.run_id):
                run.phase, run.phase_started = phase, time.monotonic()

    def retry(
        self, spec: RunSpec, attempt: int, retries: int, delay: float, error: str | None
    ) -> None:
        with self.lock:
            if run := self.active.get(spec.run_id):
                # The next attempt writes a fresh events.jsonl.
                run.events = run.tokens = run.api_errors = run._size = run._parsed_size = 0
                run.last_event, run.backoff = None, delay
        line = Text(f"↻ retry {attempt}/{retries} in {fmt_duration(delay)}  ", style="yellow")
        line.append(label(spec, self.show_task))
        line.append(f"  gave up: {error}", style="red")
        self.console.print(line, highlight=False)

    def done(self, spec: RunSpec, rec: RunRecord, parsed: ParsedRun | None) -> None:
        with self.lock:
            run = self.active.pop(spec.run_id, None)
            self.statuses[rec.status] += 1
            if run:
                self.durations.append(time.monotonic() - run.started)
        self.console.print(self.result_line(spec, rec, parsed), highlight=False)

    def stop(self, reason: str, left: int) -> None:
        self.console.print(
            f"[bold red]Stopped:[/] {reason}. {left} runs not started; run again once it resets.",
            highlight=False,
        )

    def interrupt(self, running: int) -> None:
        self.interrupted = True
        if self.live:
            self.live.stop()
            self.live = None
        runs, it = ("run", "It") if running == 1 else ("runs", "They")
        self.console.print(
            f"[bold red]Stopping {running} {runs} in progress.[/] {it} won't be saved, "
            "and will run again next time.",
            highlight=False,
        )

    def end(self) -> None:
        if self.live:
            self.live.stop()
            self.live = None
        counts = ", ".join(
            f"[{STATUS_STYLE.get(s, 'white')}]{n} {s}[/]" for s, n in sorted(self.statuses.items())
        )
        elapsed = fmt_duration(time.monotonic() - self.started)
        if self.interrupted:
            self.console.print(
                f"[bold red]Interrupted[/] after {elapsed}: {counts or 'nothing finished'}"
            )
        else:
            self.console.print(f"[bold]Done[/] in {elapsed}: {counts or 'nothing to run'}")

    # Rendering

    def result_line(self, spec: RunSpec, rec: RunRecord, parsed: ParsedRun | None) -> Text:
        style = STATUS_STYLE.get(rec.status, "white")
        mark = "✓" if rec.status == "ok" else "✗"
        tokens = parsed.total.total if parsed else 0
        line = Text()
        line.append(f"{mark} {rec.status:<11}", style=style)
        line.append(f" {label(spec, self.show_task)}  ")
        line.append(f"{tokens:,} tok  {fmt_duration(rec.wall_s or 0)}", style="bold")
        if rec.attempts > 1:
            line.append(f" · {rec.attempts} attempts", style="bold")
        if rec.verify_passed is not None:
            line.append("  verify ")
            line.append(*("pass", "green") if rec.verify_passed else ("FAIL", "red"))
        if rec.upstream:
            line.append(f"  via {rec.upstream}")
        line.append_text(self.error_note(rec.api_errors, rec.error))
        return line

    @staticmethod
    def error_note(api_errors: int, error: str | None) -> Text:
        """Say whether API errors were retried away or ended the run."""
        plural = "s" if api_errors != 1 else ""
        if error and api_errors:
            return Text(f"  {api_errors} API error{plural}, gave up: {error}", style="red")
        if error:
            return Text(f"  error: {error}", style="red")
        if api_errors:
            return Text(f"  {api_errors} API error{plural}, retried OK", style="yellow")
        return Text("")

    def eta(self, finished: int) -> str:
        if not self.durations:
            return "estimating…"
        avg = sum(self.durations) / len(self.durations)
        remaining = (self.total - finished) * avg / max(1, self.jobs)
        return f"~{fmt_duration(remaining)} left"

    def render(self) -> Group:
        now = time.monotonic()
        with self.lock:
            runs = list(self.active.values())
            finished = sum(self.statuses.values())
        # Poll files outside self.lock so disk I/O and JSON parsing don't block worker threads.
        for run in runs:
            run.poll(self.adapters[run.spec.harness], now)

        rows = Table.grid(padding=(0, 2))
        for run in runs:
            name = Text(label(run.spec, self.show_task))
            rows.add_row(run.spinner, name, *self.run_cells(run, now))

        bar = Table.grid(padding=(0, 2))
        bar.add_row(
            ProgressBar(total=max(self.total, 1), completed=finished, width=30),
            Text(f"{finished}/{self.total} runs", style="bold"),
            Text(f"{fmt_duration(now - self.started)} elapsed · {self.eta(finished)}", style="dim"),
        )
        return Group(rows, bar)

    def run_cells(self, run: ActiveRun, now: float) -> list[Text]:
        elapsed = Text(f"{run.phase:<7} {fmt_duration(now - run.phase_started)}")
        if run.phase == "agent":
            elapsed.append(f" / {fmt_duration(self.timeout)}", style="dim")
        elif run.phase == "backoff":
            elapsed.append(f" / {fmt_duration(run.backoff)}", style="dim")
        if run.phase != "agent":
            return [elapsed, Text(""), Text("")]

        activity = Text(f"{run.events:,} events")
        if run.tokens:
            activity.append(f" · {run.tokens:,} tok")
        if run.api_errors:
            # The harness is likely backing off and retrying, not stuck.
            plural = "s" if run.api_errors != 1 else ""
            activity.append(f" · {run.api_errors} API error{plural}", style="yellow")
        quiet = now - (run.last_event or run.phase_started)
        style = "red" if quiet >= QUIET_ALERT else "yellow" if quiet >= QUIET_WARN else "dim"
        quiet_text = (
            f"last event {fmt_duration(quiet)} ago"
            if run.last_event
            else f"no output for {fmt_duration(quiet)}"
        )
        return [elapsed, activity, Text(quiet_text, style=style)]
