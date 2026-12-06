from __future__ import annotations

import contextlib
import sqlite3
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import asdict, dataclass, fields
from pathlib import Path

from tokendiff.usage import ParsedRun, Request, Usage

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    experiment TEXT NOT NULL,
    repo TEXT NOT NULL,
    ref TEXT NOT NULL,
    sha TEXT NOT NULL,
    harness TEXT NOT NULL,
    harness_version TEXT NOT NULL,
    model TEXT NOT NULL,
    profile TEXT NOT NULL,
    profile_hash TEXT NOT NULL,
    repeat INTEGER NOT NULL,
    started_at TEXT NOT NULL,
    wall_s REAL,
    exit_code INTEGER,
    status TEXT NOT NULL,
    verify_passed INTEGER,
    verify_score REAL,
    turns INTEGER,
    reported_cost_usd REAL,
    error TEXT,
    api_errors INTEGER NOT NULL DEFAULT 0,
    cache TEXT NOT NULL DEFAULT 'default',
    attempts INTEGER NOT NULL DEFAULT 1,
    preflight TEXT NOT NULL DEFAULT 'none',
    preflight_hash TEXT NOT NULL DEFAULT '',
    upstream_pin TEXT NOT NULL DEFAULT '',
    upstream TEXT,
    container TEXT NOT NULL DEFAULT '',
    container_digest TEXT NOT NULL DEFAULT '',
    task TEXT NOT NULL DEFAULT '',
    task_hash TEXT NOT NULL DEFAULT '',
    files_changed INTEGER,
    insertions INTEGER,
    deletions INTEGER,
    tool_calls INTEGER,
    tool_bytes INTEGER,
    peak_input INTEGER,
    requests INTEGER,
    tool_errors INTEGER,
    run_dir TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS run_tools (
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    tool TEXT NOT NULL,
    calls INTEGER NOT NULL,
    errors INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (run_id, tool)
);
CREATE TABLE IF NOT EXISTS run_metrics (
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    value REAL NOT NULL,
    PRIMARY KEY (run_id, name)
);
CREATE TABLE IF NOT EXISTS run_usage (
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    model TEXT NOT NULL,
    input_uncached INTEGER NOT NULL,
    cache_read INTEGER NOT NULL,
    cache_write_5m INTEGER NOT NULL,
    cache_write_1h INTEGER NOT NULL,
    output INTEGER NOT NULL,
    reasoning INTEGER NOT NULL,
    PRIMARY KEY (run_id, model)
);
CREATE TABLE IF NOT EXISTS run_requests (
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    attempt INTEGER NOT NULL,
    seq INTEGER NOT NULL,
    model TEXT NOT NULL,
    input_uncached INTEGER NOT NULL,
    cache_read INTEGER NOT NULL,
    cache_write_5m INTEGER NOT NULL,
    cache_write_1h INTEGER NOT NULL,
    output INTEGER NOT NULL,
    tools TEXT NOT NULL,
    tool_bytes INTEGER NOT NULL,
    PRIMARY KEY (run_id, attempt, seq)
);
"""

USAGE_COLS = [f.name for f in fields(Usage)]
REQUEST_COLS = [c for c in USAGE_COLS if c != "reasoning"]  # no harness reports it per request


@dataclass
class RunRecord:
    run_id: str
    experiment: str
    repo: str
    ref: str
    sha: str
    harness: str
    harness_version: str
    model: str
    profile: str
    profile_hash: str
    repeat: int
    started_at: str
    run_dir: str
    status: str  # ok | timeout | error | parse_error | infra_error; see runner.classify
    wall_s: float | None = None
    exit_code: int | None = None
    verify_passed: bool | None = None
    verify_score: float | None = None  # right/total, if verify printed `N/M ...`
    turns: int | None = None
    reported_cost_usd: float | None = None
    error: str | None = None
    api_errors: int = 0
    cache: str = "default"
    attempts: int = 1  # more than 1 when retried after API errors; see RetryPolicy
    preflight: str = "none"
    preflight_hash: str = ""
    upstream_pin: str = ""
    upstream: str | None = None  # OpenRouter provider(s) that served it; None if unknown
    container: str = ""  # image reference, if the run was in a container
    container_digest: str = ""
    task: str = ""  # task file stem; "" for runs recorded before tasks were a dimension
    task_hash: str = ""
    # Size of the agent's diff. None when the run never got as far as recording one.
    files_changed: int | None = None
    insertions: int | None = None
    deletions: int | None = None
    # From ParsedRun; None for runs recorded before these were parsed (see `th reparse`).
    tool_calls: int | None = None
    tool_bytes: int | None = None
    peak_input: int | None = None
    requests: int | None = None
    tool_errors: int | None = None
    # Results of the experiment's `metrics:`; kept in run_metrics, not on the runs row.
    # None: not measured this time, so a re-save keeps what's stored.
    metrics: dict[str, float] | None = None

    def take(self, parsed: ParsedRun) -> None:
        """Copy what the event stream says about the run."""
        self.turns, self.reported_cost_usd = parsed.turns, parsed.reported_cost_usd
        self.error, self.api_errors = parsed.error, parsed.api_errors
        self.tool_calls, self.tool_bytes = parsed.calls, parsed.tool_bytes
        self.peak_input, self.requests = parsed.peak_input, parsed.requests
        self.tool_errors = parsed.failed


class Store:
    def __init__(self, path: Path):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA busy_timeout = 30000")
        with contextlib.suppress(sqlite3.OperationalError):
            self.db.execute("PRAGMA journal_mode = WAL")
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.executescript(SCHEMA)
        self._migrate()

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _migrate(self) -> None:
        """Add columns introduced after a database was created."""
        cols = {r["name"] for r in self.db.execute("PRAGMA table_info(runs)")}
        if "api_errors" not in cols:
            self.db.execute("ALTER TABLE runs ADD COLUMN api_errors INTEGER NOT NULL DEFAULT 0")
        if "cache" not in cols:
            self.db.execute("ALTER TABLE runs ADD COLUMN cache TEXT NOT NULL DEFAULT 'default'")
        if "attempts" not in cols:
            self.db.execute("ALTER TABLE runs ADD COLUMN attempts INTEGER NOT NULL DEFAULT 1")
        if "preflight" not in cols:
            self.db.execute("ALTER TABLE runs ADD COLUMN preflight TEXT NOT NULL DEFAULT 'none'")
        if "preflight_hash" not in cols:
            self.db.execute("ALTER TABLE runs ADD COLUMN preflight_hash TEXT NOT NULL DEFAULT ''")
        if "upstream_pin" not in cols:
            self.db.execute("ALTER TABLE runs ADD COLUMN upstream_pin TEXT NOT NULL DEFAULT ''")
        if "upstream" not in cols:
            self.db.execute("ALTER TABLE runs ADD COLUMN upstream TEXT")
        if "container" not in cols:
            self.db.execute("ALTER TABLE runs ADD COLUMN container TEXT NOT NULL DEFAULT ''")
            q = "ALTER TABLE runs ADD COLUMN container_digest TEXT NOT NULL DEFAULT ''"
            self.db.execute(q)
        if "task" not in cols:
            self.db.execute("ALTER TABLE runs ADD COLUMN task TEXT NOT NULL DEFAULT ''")
            self.db.execute("ALTER TABLE runs ADD COLUMN task_hash TEXT NOT NULL DEFAULT ''")
        if "files_changed" not in cols:
            for c in ("files_changed", "insertions", "deletions"):
                self.db.execute(f"ALTER TABLE runs ADD COLUMN {c} INTEGER")
        if "tool_calls" not in cols:
            for c in ("tool_calls", "tool_bytes", "peak_input"):
                self.db.execute(f"ALTER TABLE runs ADD COLUMN {c} INTEGER")
        if "requests" not in cols:
            self.db.execute("ALTER TABLE runs ADD COLUMN requests INTEGER")
        if "verify_score" not in cols:
            self.db.execute("ALTER TABLE runs ADD COLUMN verify_score REAL")
        if "tool_errors" not in cols:
            self.db.execute("ALTER TABLE runs ADD COLUMN tool_errors INTEGER")
        tool_cols = {r["name"] for r in self.db.execute("PRAGMA table_info(run_tools)")}
        if "errors" not in tool_cols:
            self.db.execute("ALTER TABLE run_tools ADD COLUMN errors INTEGER NOT NULL DEFAULT 0")
        cols = {r["name"] for r in self.db.execute("PRAGMA table_info(runs)")}
        if {"experiment", "started_at"} <= cols:
            self.db.execute(
                "CREATE INDEX IF NOT EXISTS idx_runs_experiment ON runs(experiment, started_at)"
            )
        if {"status", "run_id"} <= cols:
            self.db.execute("CREATE INDEX IF NOT EXISTS idx_runs_status ON runs(status, run_id)")

    def completed(self) -> set[str]:
        """Runs that `th run` skips: everything except infra errors, which spent no tokens."""
        q = "SELECT run_id FROM runs WHERE status != 'infra_error'"
        return {r[0] for r in self.db.execute(q)}

    def save(self, rec: RunRecord, parsed: ParsedRun | None) -> None:
        row = asdict(rec)
        metrics = row.pop("metrics")
        if metrics is None:
            metrics = self.metrics(rec.run_id)  # the delete below cascades; keep them
        with self.db:
            self.db.execute("DELETE FROM runs WHERE run_id = ?", (rec.run_id,))
            self.db.execute(
                f"INSERT INTO runs ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                list(row.values()),
            )
            for model, u in (parsed.usage if parsed else {}).items():
                self.db.execute(
                    f"INSERT INTO run_usage (run_id, model, {', '.join(USAGE_COLS)}) "
                    f"VALUES (?, ?, {', '.join('?' * len(USAGE_COLS))})",
                    [rec.run_id, model, *(getattr(u, c) for c in USAGE_COLS)],
                )
            self._insert_requests(rec.run_id, parsed.per_request if parsed else [])
            calls, errors = (parsed.tool_calls, parsed.tool_errors) if parsed else ({}, {})
            for tool in calls | errors:
                self.db.execute(
                    "INSERT INTO run_tools (run_id, tool, calls, errors) VALUES (?, ?, ?, ?)",
                    (rec.run_id, tool, calls.get(tool, 0), errors.get(tool, 0)),
                )
            if metrics:
                self.db.executemany(
                    "INSERT INTO run_metrics (run_id, name, value) VALUES (?, ?, ?)",
                    [(rec.run_id, k, float(v)) for k, v in metrics.items()],
                )

    def _insert_requests(self, run_id: str, requests: list[Request]) -> None:
        cols = ["run_id", "attempt", "seq", "model", *REQUEST_COLS, "tools", "tool_bytes"]
        self.db.executemany(
            f"INSERT INTO run_requests ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
            [
                (run_id, q.attempt, i, q.model, *(getattr(q.usage, c) for c in REQUEST_COLS))
                + (",".join(q.tools), q.tool_bytes)
                for i, q in enumerate(requests)
            ],
        )

    def set_requests(self, run_id: str, requests: list[Request]) -> None:
        """Replace a run's per-request rows, leaving everything else as stored."""
        with self.db:
            self.db.execute("DELETE FROM run_requests WHERE run_id = ?", (run_id,))
            self._insert_requests(run_id, requests)

    def requests(self, run_id: str) -> list[Request]:
        q = "SELECT * FROM run_requests WHERE run_id = ? ORDER BY seq"
        return [
            Request(
                r["model"],
                Usage(**{c: r[c] for c in REQUEST_COLS}),
                tools=r["tools"].split(",") if r["tools"] else [],
                tool_bytes=r["tool_bytes"],
                attempt=r["attempt"],
            )
            for r in self.db.execute(q, (run_id,))
        ]

    def set_metrics(self, run_id: str, values: Mapping[str, float]) -> None:
        """Replace a run's measurements (see metrics.py)."""
        with self.db:
            self.db.execute("DELETE FROM run_metrics WHERE run_id = ?", (run_id,))
            self.db.executemany(
                "INSERT INTO run_metrics (run_id, name, value) VALUES (?, ?, ?)",
                [(run_id, k, float(v)) for k, v in values.items()],
            )

    def metrics(self, run_id: str) -> dict[str, float]:
        rows = self.db.execute("SELECT name, value FROM run_metrics WHERE run_id = ?", (run_id,))
        return {r["name"]: r["value"] for r in rows}

    def pins(self, experiment: str) -> dict[str, str]:
        """The upstream each model was last pinned to in this experiment."""
        q = (
            "SELECT model, upstream_pin FROM runs WHERE experiment = ? AND upstream_pin != '' "
            "ORDER BY started_at"
        )
        return {r["model"]: r["upstream_pin"] for r in self.db.execute(q, (experiment,))}

    def container_digests(self, experiment: str) -> set[str]:
        """Image IDs this experiment's runs used."""
        q = "SELECT DISTINCT container_digest FROM runs WHERE experiment = ? AND container != ''"
        return {r[0] for r in self.db.execute(q, (experiment,))}

    def set_upstream(self, run_id: str, upstream: str | None) -> None:
        with self.db:
            self.db.execute("UPDATE runs SET upstream = ? WHERE run_id = ?", (upstream, run_id))

    def runs(self, experiment: str | None = None) -> list[sqlite3.Row]:
        q, args = "SELECT * FROM runs", ()
        if experiment:
            q, args = q + " WHERE experiment = ?", (experiment,)
        return self.db.execute(q, args).fetchall()

    def tools(self, run_id: str) -> dict[str, int]:
        rows = self.db.execute("SELECT tool, calls FROM run_tools WHERE run_id = ?", (run_id,))
        return {r["tool"]: r["calls"] for r in rows}

    def tool_errors(self, run_id: str) -> dict[str, int]:
        q = "SELECT tool, errors FROM run_tools WHERE run_id = ? AND errors > 0"
        return {r["tool"]: r["errors"] for r in self.db.execute(q, (run_id,))}

    def usage(self, run_id: str) -> dict[str, Usage]:
        rows = self.db.execute("SELECT * FROM run_usage WHERE run_id = ?", (run_id,))
        return {r["model"]: Usage(*(r[c] for c in USAGE_COLS)) for r in rows}

    def all_usage(self, experiment: str | None = None) -> dict[str, dict[str, Usage]]:
        """Per-run usage in one query instead of N queries."""
        cols = ", ".join(f"u.{c}" for c in USAGE_COLS)
        if experiment:
            q = (
                f"SELECT u.run_id, u.model, {cols} FROM run_usage u "
                "JOIN runs r ON r.run_id = u.run_id "
                "WHERE r.experiment = ? AND r.status != 'infra_error'"
            )
            rows = self.db.execute(q, (experiment,))
        else:
            q = (
                f"SELECT u.run_id, u.model, {cols} FROM run_usage u "
                "JOIN runs r ON r.run_id = u.run_id WHERE r.status != 'infra_error'"
            )
            rows = self.db.execute(q)
        out: dict[str, dict[str, Usage]] = defaultdict(dict)
        for r in rows:
            out[r[0]][r[1]] = Usage(*r[2:])
        return out

    def all_metrics(self, experiment: str | None = None) -> dict[str, dict[str, float]]:
        """Per-run user metrics in one query instead of N queries."""
        if experiment:
            q = (
                "SELECT m.run_id, m.name, m.value FROM run_metrics m "
                "JOIN runs r ON r.run_id = m.run_id "
                "WHERE r.experiment = ? AND r.status != 'infra_error'"
            )
            rows = self.db.execute(q, (experiment,))
        else:
            q = (
                "SELECT m.run_id, m.name, m.value FROM run_metrics m "
                "JOIN runs r ON r.run_id = m.run_id WHERE r.status != 'infra_error'"
            )
            rows = self.db.execute(q)
        out: dict[str, dict[str, float]] = defaultdict(dict)
        for run_id, name, value in rows:
            out[run_id][name] = value
        return out

    def req0_cache_read(self, experiment: str | None = None) -> dict[str, tuple[str, int]]:
        """First request's `(model, cache_read)` for runs that got a warm cache hit on req 0."""
        if experiment:
            q = (
                "SELECT q.run_id, q.model, q.cache_read FROM run_requests q "
                "JOIN runs r ON r.run_id = q.run_id "
                "WHERE r.experiment = ? AND r.status != 'infra_error' "
                "AND q.attempt = 0 AND q.seq = 0 AND q.cache_read > 0"
            )
            rows = self.db.execute(q, (experiment,))
        else:
            q = (
                "SELECT q.run_id, q.model, q.cache_read FROM run_requests q "
                "JOIN runs r ON r.run_id = q.run_id "
                "WHERE r.status != 'infra_error' "
                "AND q.attempt = 0 AND q.seq = 0 AND q.cache_read > 0"
            )
            rows = self.db.execute(q)
        return {run_id: (model, cr) for run_id, model, cr in rows}
