"""Job server: queue `th run` jobs over HTTP on the runner machine, and pull results back."""

from __future__ import annotations

import contextlib
import functools
import hashlib
import hmac
import http.client
import ipaddress
import json
import os
import re
import shutil
import signal
import socket
import sqlite3
import ssl
import subprocess
import sys
import tarfile
import tempfile
import threading
import uuid
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import metadata, resources
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from tokendiff import eventlog
from tokendiff.config import load_experiment
from tokendiff.refs import git, mirror
from tokendiff.store import Store

# Runs a job's command and stops its process group once stdin, a pipe the server holds,
# closes: the server died, even by SIGKILL. SIGINT from a cancel is left to the command.
# Run it with -I: its cwd is the job's checkout, whose modules must not shadow the stdlib.
LIFELINE = r"""
import os, signal, subprocess, sys, threading
asked = threading.Event()
signal.signal(signal.SIGINT, lambda *_: asked.set())  # a no-op handler isn't inherited
child = subprocess.Popen(sys.argv[1:], stdin=subprocess.DEVNULL)
def watch():
    while os.read(0, 4096):
        pass
    for sig, wait in ((signal.SIGINT, 60), (signal.SIGTERM, 10), (signal.SIGKILL, None)):
        if not (sig == signal.SIGINT and asked.is_set()):
            os.killpg(0, sig)
        try:
            child.wait(wait)
            return
        except subprocess.TimeoutExpired:
            pass
threading.Thread(target=watch, daemon=True).start()
code = child.wait()
os._exit(128 - code if code < 0 else code)  # sys.exit could hang on the watcher's read
"""

FINISHED = frozenset({"done", "partial", "runs_failed", "failed", "cancelled", "interrupted"})
RUN_FILES = frozenset(
    {"events.jsonl", "diff.patch", "verify.log", "meta.json", "stderr.log", "setup.log"}
    | {"preflight.log", "precheck.log", "metrics.log"}
)
TABLES = ("runs", "run_usage", "run_tools", "run_metrics", "run_requests")
NAME = re.compile(r"^(?!\.{1,2}$)[\w.-]+$")  # one path segment, never `.` or `..`
TO_GO = re.compile(r"(\d+) runs to go")
SRC = Path(__file__).resolve().parents[1]

JOBS = """CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL,
    spec TEXT NOT NULL,
    sha TEXT,
    th TEXT,
    experiment_name TEXT,
    started_at TEXT,
    finished_at TEXT,
    exit_code INTEGER,
    attempts INTEGER NOT NULL DEFAULT 0,
    total INTEGER,
    error TEXT
)"""


def _outcome(progress: dict[str, int]) -> tuple[str, str | None]:
    """A finished job's status from its runs': `th run` exiting 0 says nothing about them."""
    bad = {k: v for k, v in sorted(progress.items()) if k != "ok"}
    if not bad:
        return "done", None
    total, n = sum(progress.values()), sum(bad.values())
    note = f"{n} of {total} runs not ok: " + ", ".join(f"{v} {k}" for k, v in bad.items())
    return ("runs_failed" if n == total else "partial"), note


def running_version() -> dict:
    """The package version, and the commit of the checkout this code runs from, if any."""
    here = Path(__file__).parent
    out: dict[str, Any] = {"version": metadata.version("tokendiff"), "commit": None}
    with contextlib.suppress(OSError, subprocess.CalledProcessError):
        out["commit"] = git("rev-parse", "HEAD", cwd=here)
        out["dirty"] = bool(git("status", "--porcelain", "--untracked-files=no", cwd=here))
    return out


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")  # the runner's format, so they compare


class BadRequest(ValueError):
    pass


class JobError(RuntimeError):
    pass


def _rel(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value:
        raise BadRequest(f"`{field}` must be a non-empty string")
    p = PurePosixPath(value)
    if p.is_absolute() or ".." in p.parts:
        raise BadRequest(f"`{field}` must be a path inside the checkout")
    return value


def _strings(value: Any, field: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise BadRequest(f"`{field}` must be a list of strings")
    return value


def parse_spec(body: Any) -> dict:
    if not isinstance(body, dict):
        raise BadRequest("expected a JSON object")
    repo = body.get("repo")
    if not isinstance(repo, str) or not repo:
        raise BadRequest("`repo` must be a non-empty string")
    resume = body.get("resume") or {}
    try:
        attempts, wait_s = int(resume.get("attempts", 0)), float(resume.get("wait_s", 300))
    except (TypeError, ValueError, AttributeError) as e:
        raise BadRequest("`resume` must be {attempts, wait_s}") from e
    if attempts < 0 or wait_s < 0:
        raise BadRequest("`resume` values must not be negative")
    hc = body.get("harness_config")
    return {
        "repo": repo,
        "ref": str(body.get("ref") or "HEAD"),
        "experiment": _rel(body.get("experiment"), "experiment"),
        "only": _strings(body.get("only", []), "only"),
        "harness_config": None if hc is None else _rel(hc, "harness_config"),
        "setup": _strings(body.get("setup", []), "setup"),
        "resume": {"attempts": attempts, "wait_s": wait_s},
    }


class JobServer:
    """A FIFO of `th run` jobs, one at a time, sharing one results.db and runs/ dir."""

    def __init__(self, data: Path, token: str, th_cmd: list[str] | None = None):
        if not token:
            raise ValueError("a token is required")
        data.mkdir(parents=True, exist_ok=True)
        self.data, self.token, self.th_cmd = data.resolve(), token, th_cmd
        self.results_db, self.runs_dir = self.data / "results.db", self.data / "runs"
        self.home = self.data / ".th-server"
        (self.home / "logs").mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(self.data / "server.db", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA busy_timeout = 30000")
        with contextlib.suppress(sqlite3.OperationalError):
            self.db.execute("PRAGMA journal_mode = WAL")
        self.db.execute(JOBS)
        q = "UPDATE jobs SET status = 'interrupted', finished_at = ? WHERE status = 'running'"
        self.db.execute(q, (now(),))
        self.db.commit()
        Store(self.results_db).close()  # create or migrate it, so reads work before any run
        self._progress_cache: dict[str, dict[str, int]] = {}
        self.wake, self.halt, self.cancel_now = (
            threading.Event(),
            threading.Event(),
            threading.Event(),
        )
        self.proc: subprocess.Popen | None = None
        self.current: str | None = None
        self.worker: threading.Thread | None = None
        self.requests_served = 0  # API and page hits, for tests
        self.version = {**running_version(), "started_at": now()}

    # Jobs

    def submit(self, body: Any) -> dict:
        spec = parse_spec(body)
        job_id = uuid.uuid4().hex[:12]
        with self.lock:
            self.db.execute(
                "INSERT INTO jobs (id, created_at, status, spec) VALUES (?, ?, 'queued', ?)",
                (job_id, now(), json.dumps(spec)),
            )
            self.db.commit()
        self.wake.set()
        return self.job(job_id)

    def _set(self, job_id: str, **cols: Any) -> None:
        with self.lock:
            sets = ", ".join(f"{k} = ?" for k in cols)
            self.db.execute(f"UPDATE jobs SET {sets} WHERE id = ?", (*cols.values(), job_id))
            self.db.commit()

    def _view(self, row: sqlite3.Row, results_db: sqlite3.Connection | None = None) -> dict:
        job = dict(row)
        job.update(json.loads(job.pop("spec")))
        job["progress"] = self._progress(job, results_db)
        return job

    def _progress(self, job: dict, results_db: sqlite3.Connection | None = None) -> dict[str, int]:
        if not (job["experiment_name"] and job["started_at"]):
            return {}
        final = job["status"] in FINISHED and bool(job["finished_at"])
        if final and (cached := self._progress_cache.get(job["id"])) is not None:
            return dict(cached)
        q = "SELECT status, count(*) FROM runs WHERE experiment = ? AND started_at >= ?"
        args = [job["experiment_name"], job["started_at"]]
        if job["finished_at"]:
            q, args = q + " AND started_at <= ?", [*args, job["finished_at"]]
        if results_db is not None:
            counts = dict(results_db.execute(q + " GROUP BY status", args).fetchall())
        else:
            with contextlib.closing(self._results()) as db:
                counts = dict(db.execute(q + " GROUP BY status", args).fetchall())
        if final:
            self._progress_cache[job["id"]] = dict(counts)
        return counts

    def job(self, job_id: str) -> dict | None:
        with self.lock:
            row = self.db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return self._view(row) if row else None

    def jobs(self, limit: int = 100) -> list[dict]:
        with self.lock:
            q = "SELECT * FROM jobs ORDER BY created_at DESC, rowid DESC LIMIT ?"
            rows = self.db.execute(q, (limit,)).fetchall()
        need_db = any(
            r["experiment_name"]
            and r["started_at"]
            and not (
                r["status"] in FINISHED and r["finished_at"] and r["id"] in self._progress_cache
            )
            for r in rows
        )
        if not need_db:
            return [self._view(r) for r in rows]
        with contextlib.closing(self._results()) as db:
            return [self._view(r, db) for r in rows]

    def log_path(self, job_id: str) -> Path:
        return self.home / "logs" / f"{job_id}.log"

    def log(self, job_id: str, tail: int | None = 200, offset: int | None = None) -> dict:
        path = self.log_path(job_id)
        if not path.exists():
            return {"log": "", "offset": 0}
        if offset is not None:
            with path.open("rb") as f:
                f.seek(max(0, offset))
                chunk = f.read()
                pos = f.tell()
            return {"log": chunk.decode(errors="replace"), "offset": pos}
        raw = path.read_bytes()
        lines = raw.decode(errors="replace").splitlines()
        return {"log": "\n".join(lines[-tail:] if tail else lines), "offset": len(raw)}

    def cancel(self, job_id: str) -> dict | None:
        with self.lock:
            job = self.job(job_id)
            if not job or job["status"] in FINISHED:
                return job
            if job["status"] == "queued":
                self._set(job_id, status="cancelled", finished_at=now())
            elif self.current == job_id:
                self.cancel_now.set()
                if self.proc and self.proc.poll() is None:
                    os.killpg(self.proc.pid, signal.SIGINT)  # `th run` saves nothing half-done
        return self.job(job_id)

    # Worker

    def start(self) -> None:
        self.worker = threading.Thread(target=self._loop, name="th-jobs", daemon=True)
        self.worker.start()

    def stop(self) -> None:
        self.halt.set()
        self.wake.set()
        if self.current:
            self.cancel(self.current)
        if self.worker:
            self.worker.join(timeout=30)

    def _next(self) -> str | None:
        with self.lock:
            q = "SELECT id FROM jobs WHERE status = 'queued' ORDER BY created_at, rowid LIMIT 1"
            row = self.db.execute(q).fetchone()
            if not row:
                return None
            self._set(row["id"], status="running", started_at=now())
            self.current = row["id"]
            self.cancel_now.clear()
            return row["id"]

    def _loop(self) -> None:
        while not self.halt.is_set():
            job_id = self._next()
            if not job_id:
                self.wake.wait(1)
                self.wake.clear()
                continue
            try:
                self._run(job_id)
            finally:
                with self.lock:
                    self.current = None

    def _run(self, job_id: str) -> None:
        job = self.job(job_id)
        log = self.log_path(job_id)
        status, error, code = "failed", None, None
        try:
            with log.open("a") as out:
                checkout, sha = self._checkout(job, out)
                th, env, which = self._th(checkout)
                self._set(job_id, sha=sha, th=which)
                exp = (checkout / job["experiment"]).resolve()
                if not exp.is_relative_to(checkout) or not exp.is_file():
                    raise JobError(f"no {job['experiment']} at {sha[:12]}")
                name = load_experiment(exp).name
                self._set(job_id, experiment_name=name)
            cmd = [*th, "run", str(exp), "--db", str(self.results_db)]
            cmd += ["--runs-dir", str(self.runs_dir)]
            if job["harness_config"]:
                cmd += ["--harness-config", job["harness_config"]]
            for o in job["only"]:
                cmd += ["--only", o]
            if sys.platform == "darwin" and shutil.which("caffeinate"):
                cmd = ["caffeinate", "-i", *cmd]  # a sleeping Mac stalls runs
            status, error, code = self._attempts(job, cmd, checkout, env, name)
            if status == "done":
                status, error = _outcome(self._progress(self.job(job_id)))
        except JobError as e:
            error = str(e)
        except Exception as e:  # anything else still ends the job, with its reason
            error = f"{type(e).__name__}: {e}"
        if error:
            with log.open("a") as out:
                out.write(f"=== {status}: {error}\n")
        self._set(job_id, status=status, error=error, exit_code=code, finished_at=now())

    def _attempts(
        self, job: dict, cmd: list[str], cwd: Path, env: dict, name: str
    ) -> tuple[str, str | None, int | None]:
        log, resume = self.log_path(job["id"]), job["resume"]
        code = None
        for attempt in range(1, resume["attempts"] + 2):
            self._set(job["id"], attempts=attempt)
            start = log.stat().st_size
            with log.open("a") as out:
                out.write(f"=== attempt {attempt} {now()}\n")
                out.flush()
                with self.lock:
                    if self.cancel_now.is_set():
                        return "cancelled", None, code
                    self.proc = subprocess.Popen(
                        [sys.executable, "-I", "-c", LIFELINE, *cmd], cwd=cwd, env=env,
                        stdin=subprocess.PIPE, stdout=out, stderr=subprocess.STDOUT,
                        start_new_session=True,
                    )  # fmt: skip
                code = self.proc.wait()
                with self.lock:
                    self.proc.stdin.close()
                    self.proc = None
            with log.open("rb") as f:
                f.seek(start)
                text = f.read().decode(errors="replace")
            if attempt == 1 and (m := TO_GO.search(text)):
                self._set(job["id"], total=int(m.group(1)))
            if self.cancel_now.is_set():
                return "cancelled", None, code
            stopped = next((ln for ln in text.splitlines() if "Stopped:" in ln), None)
            if not stopped:
                return ("done", None, code) if code == 0 else ("failed", f"th exited {code}", code)
            if attempt > resume["attempts"]:
                return "failed", stopped.strip(), code
            self._keep_cut_runs(name)
            with log.open("a") as out:
                out.write(f"=== stopped; waiting {resume['wait_s']:g} s\n")
            if self.cancel_now.wait(resume["wait_s"]):
                return "cancelled", None, code
        return "failed", "out of attempts", code

    def _keep_cut_runs(self, experiment: str) -> None:
        """Cut runs are infra_error and re-run from a wiped dir, so keep what they wrote."""
        q = "SELECT run_dir FROM runs WHERE experiment = ? AND status = 'infra_error'"
        with contextlib.closing(sqlite3.connect(self.results_db)) as db:
            dirs = [Path(d) for (d,) in db.execute(q, (experiment,))]
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
        for d in dirs:
            events = eventlog.find(d)
            if events and events.stat().st_size:
                d.rename(d.with_name(f"{d.name}.cut-{stamp}"))

    def _checkout(self, job: dict, out) -> tuple[Path, str]:
        try:
            repo = mirror(job["repo"], self.home / "repos")
        except subprocess.CalledProcessError as e:
            raise JobError(f"can't fetch {job['repo']}: {e.stderr.strip()}") from e
        try:
            sha = git("rev-parse", "--verify", f"{job['ref']}^{{commit}}", cwd=repo)
        except subprocess.CalledProcessError as e:
            raise JobError(f"no ref {job['ref']} in {job['repo']}") from e
        dest = self.home / "checkouts" / f"{repo.name}-{sha[:12]}"
        if not dest.exists():
            git("worktree", "prune", cwd=repo)
            git("worktree", "add", "--detach", str(dest), sha, cwd=repo)
        done = dest.with_name(dest.name + ".setup-done")
        if job["setup"] and not done.exists():
            for cmd in job["setup"]:
                out.write(f"=== setup: {cmd}\n")
                out.flush()
                r = subprocess.run(cmd, shell=True, cwd=dest, stdout=out, stderr=subprocess.STDOUT)
                if r.returncode:
                    raise JobError(f"setup `{cmd}` exited {r.returncode}")
            done.write_text(now())
        return dest.resolve(), sha

    def _th(self, checkout: Path) -> tuple[list[str], dict, str]:
        """The checkout's own `th` when it is this project, so runs use their commit's code."""
        env = dict(os.environ)
        if self.th_cmd:
            return self.th_cmd, env, "given"
        pyproject = checkout / "pyproject.toml"
        # Commits from before the rename use the old name.
        ours = r'(?m)^name = "(tokendiff|token-harness)"'
        if pyproject.exists() and re.search(ours, pyproject.read_text()):
            env["PYTHONPATH"] = str(checkout / "src")
            return ["uv", "run", "--frozen", "--project", str(checkout), "th"], env, "checkout"
        env["PYTHONPATH"] = str(SRC)
        return [sys.executable, "-c", "from tokendiff.cli import app; app()"], env, "server"

    # Results

    def _results(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.results_db)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout = 30000")
        return db

    def experiments(self) -> list[dict]:
        q = """SELECT experiment, status, count(*) n, max(started_at) last FROM runs
               GROUP BY experiment, status"""
        found: dict[str, dict] = {}
        with contextlib.closing(self._results()) as db:
            for r in db.execute(q):
                e = found.setdefault(r["experiment"], {"name": r["experiment"], "counts": {}})
                e["counts"][r["status"]] = r["n"]
                e["last"] = max(e.get("last") or "", r["last"] or "")
        return sorted(found.values(), key=lambda e: e["last"], reverse=True)

    def runs(self, experiment: str) -> list[dict]:
        q = """SELECT r.run_id, r.ref, r.repeat, r.harness, r.model, r.profile, r.status,
               r.verify_passed, r.requests, r.wall_s, r.started_at, u.tokens
               FROM runs r
               LEFT JOIN (
                   SELECT run_id,
                     sum(input_uncached + cache_read + cache_write_5m + cache_write_1h + output)
                     AS tokens
                   FROM run_usage
                   GROUP BY run_id
               ) u ON u.run_id = r.run_id
               WHERE r.experiment = ? ORDER BY r.started_at"""
        with contextlib.closing(self._results()) as db:
            return [dict(r) for r in db.execute(q, (experiment,))]

    def run_file(self, run_id: str, name: str) -> Path | None:
        if name not in RUN_FILES:
            return None
        with contextlib.closing(self._results()) as db:
            row = db.execute("SELECT run_dir FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        if not row:
            return None
        if name == eventlog.NAME:
            return eventlog.find(Path(row["run_dir"]))
        path = Path(row["run_dir"]) / name
        return path if path.is_file() and not path.is_symlink() else None

    def write_bundle(self, experiment: str, out: Path) -> None:
        """tar.gz of the experiment's rows (bundle.db, run_dir relative) and run dirs."""
        with tempfile.TemporaryDirectory() as tmp:
            bdb = Path(tmp) / "bundle.db"
            Store(bdb).close()
            with contextlib.closing(sqlite3.connect(bdb)) as db:
                db.execute("PRAGMA journal_mode = DELETE")
                db.execute("ATTACH ? AS src", (str(self.results_db),))
                for t in TABLES:
                    cols = _common(db, "main", "src", t)
                    sel = ", ".join(
                        "'runs/' || experiment || '/' || run_id" if c == "run_dir" else c
                        for c in cols
                    )
                    where = "experiment = ?" if t == "runs" else (
                        "run_id IN (SELECT run_id FROM src.runs WHERE experiment = ?)"
                    )  # fmt: skip
                    db.execute(
                        f"INSERT INTO main.{t} ({', '.join(cols)}) SELECT {sel} FROM src.{t} "
                        f"WHERE {where}",
                        (experiment,),
                    )
                db.commit()
                q = "SELECT run_id, run_dir FROM src.runs WHERE experiment = ?"
                dirs = db.execute(q, (experiment,)).fetchall()
            with tarfile.open(out, "w:gz", compresslevel=1) as tar:
                tar.add(bdb, "bundle.db")
                for run_id, run_dir in dirs:
                    if Path(run_dir).is_dir():
                        tar.add(run_dir, f"runs/{experiment}/{run_id}", filter=_plain)


def _plain(info: tarfile.TarInfo) -> tarfile.TarInfo | None:
    return info if info.isfile() or info.isdir() else None  # the pull drops links anyway


def _plain_data(info: tarfile.TarInfo, dest: str) -> tarfile.TarInfo | None:
    """tarfile's `data` filter (no absolute paths or `..`), and no links at all: a link that
    stays inside the temp dir can point anywhere once its run dir moves into runs/."""
    info = tarfile.data_filter(info, dest)
    return info if info.isfile() or info.isdir() else None


def _cols(db: sqlite3.Connection, schema: str, table: str) -> list[str]:
    return [r[1] for r in db.execute(f"PRAGMA {schema}.table_info({table})")]


def _common(db: sqlite3.Connection, a: str, b: str, table: str) -> list[str]:
    """Columns both have, by name: column order differs between older and newer databases."""
    theirs = set(_cols(db, b, table))
    return [c for c in _cols(db, a, table) if c in theirs]


def _snapshot(
    db: sqlite3.Connection, schema: str, run_id: str, cols: dict, skip: set[str]
) -> tuple:
    out = []
    for t in (t for t in TABLES if t not in skip):
        keep = [c for c in cols[t] if c != "run_dir"]
        rows = db.execute(f"SELECT {', '.join(keep)} FROM {schema}.{t} WHERE run_id = ?", (run_id,))
        out.append(sorted(map(tuple, rows), key=repr))
    return tuple(out)


def _local_only(db: sqlite3.Connection, run_id: str) -> set[str]:
    """Tables to keep as they are here: the same run (same start) has no rows for it there.

    Rows filled in later, such as run_requests parsed from old logs, may exist on one side only.
    """
    q = "SELECT started_at FROM {}.runs WHERE run_id = ?"
    here, there = (db.execute(q.format(s), (run_id,)).fetchone() for s in ("main", "b"))
    if not here or here != there:
        return set()
    has = "SELECT 1 FROM {}.{} WHERE run_id = ? LIMIT 1"
    return {
        t
        for t in TABLES[1:]
        if not db.execute(has.format("b", t), (run_id,)).fetchone()
        and db.execute(has.format("main", t), (run_id,)).fetchone()
    }


def merge_bundle(bundle: Path, db_path: Path, runs_dir: Path) -> dict[str, int]:
    """Upsert a bundle's runs into a local results DB and runs/ dir, by run_id."""
    counts = {"new": 0, "updated": 0, "unchanged": 0}
    with tempfile.TemporaryDirectory() as tmp:
        with tarfile.open(bundle) as tar:
            tar.extractall(tmp, filter=_plain_data)
        bdb = Path(tmp) / "bundle.db"
        if not bdb.is_file():
            raise ValueError("the bundle has no bundle.db")
        store = Store(db_path)
        db = store.db
        db.execute("ATTACH ? AS b", (str(bdb),))
        cols = {t: _common(db, "main", "b", t) for t in TABLES}
        for run_id, exp in db.execute("SELECT run_id, experiment FROM b.runs").fetchall():
            if not (NAME.match(run_id) and NAME.match(exp)):
                raise ValueError(f"bad run in bundle: {exp!r} {run_id!r}")
            root = runs_dir.resolve()
            dest = (root / exp / run_id).resolve()
            if dest.parent.parent != root:
                raise ValueError(f"bad run in bundle: {exp!r} {run_id!r}")
            keep = _local_only(db, run_id)
            same = _snapshot(db, "b", run_id, cols, keep) == _snapshot(
                db, "main", run_id, cols, keep
            )
            if same and dest.exists():
                counts["unchanged"] += 1
                continue
            q = "SELECT 1 FROM main.runs WHERE run_id = ?"
            existed = db.execute(q, (run_id,)).fetchone() is not None
            for t in reversed(TABLES):
                if t not in keep:
                    db.execute(f"DELETE FROM main.{t} WHERE run_id = ?", (run_id,))
            for t in (t for t in TABLES if t not in keep):
                sel = ", ".join("?" if c == "run_dir" else c for c in cols[t])
                args = (str(dest), run_id) if "run_dir" in cols[t] else (run_id,)
                db.execute(
                    f"INSERT INTO main.{t} ({', '.join(cols[t])}) SELECT {sel} FROM b.{t} "
                    "WHERE run_id = ?",
                    args,
                )
            src = Path(tmp) / "runs" / exp / run_id
            if src.is_dir():  # no logs on the server: keep the ones here
                if dest.exists():
                    shutil.rmtree(dest)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(src, dest)
            counts["updated" if existed else "new"] += 1
        db.commit()
        db.execute("DETACH b")
    return counts


# HTTP


@functools.cache
def ui_html() -> bytes:
    return (resources.files("tokendiff") / "server_ui.html").read_bytes()


LOOPBACK = frozenset({"localhost", "127.0.0.1", "::1"})


def is_loopback(host: str) -> bool:
    try:
        return host in LOOPBACK or ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def ensure_cert(tls_dir: Path) -> tuple[Path, Path]:
    """A self-signed cert and key, made once, so the fingerprint clients pin stays put."""
    cert, key = tls_dir / "cert.pem", tls_dir / "key.pem"
    if cert.exists() and key.exists():
        return cert, key
    tls_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:3072", "-nodes", "-days", "3650",
         "-subj", "/CN=th-serve", "-keyout", str(key), "-out", str(cert)],
        check=True, capture_output=True,
    )  # fmt: skip
    key.chmod(0o600)
    return cert, key


def fingerprint_of(der: bytes) -> str:
    return "SHA256:" + ":".join(f"{b:02X}" for b in hashlib.sha256(der).digest())


def cert_fingerprint(cert: Path) -> str:
    return fingerprint_of(ssl.PEM_cert_to_DER_cert(cert.read_text()))


def _same(a: str, b: str) -> bool:
    norm = lambda f: f.upper().removeprefix("SHA256:").replace(":", "").encode()  # noqa: E731
    return hmac.compare_digest(norm(a), norm(b))


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request: Any, client_address: Any) -> None:
        if isinstance(sys.exc_info()[1], (ssl.SSLError, ConnectionError, TimeoutError)):
            return  # e.g. a plain-http client or a browser rejecting the self-signed cert
        super().handle_error(request, client_address)


def make_http(
    js: JobServer, host: str, port: int, tls: tuple[Path, Path] | None = None
) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        server_version = "th-serve"
        timeout = 120  # a stalled client, or TLS handshake, frees its thread

        def log_message(self, fmt: str, *args: Any) -> None:
            pass  # polling would flood the terminal

        def _send(self, code: int, body: bytes, ctype: str = "application/json") -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj: Any, code: int = 200) -> None:
            self._send(code, json.dumps(obj).encode())

        def _body(self) -> Any:
            n = int(self.headers.get("Content-Length") or 0)
            try:
                return json.loads(self.rfile.read(n) or b"{}")
            except json.JSONDecodeError as e:
                raise BadRequest(f"bad JSON: {e}") from e

        def do_GET(self) -> None:
            self._route("GET")

        def do_POST(self) -> None:
            self._route("POST")

        def _route(self, method: str) -> None:
            js.requests_served += 1
            url = urlparse(self.path)
            parts = [unquote(p) for p in url.path.strip("/").split("/") if p]
            if method == "GET" and not parts:
                return self._send(200, ui_html(), "text/html; charset=utf-8")
            if parts[:1] != ["api"]:
                return self._json({"error": "not found"}, 404)
            sent = self.headers.get("Authorization", "").encode()
            if not hmac.compare_digest(sent, f"Bearer {js.token}".encode()):
                return self._json({"error": "unauthorised"}, 401)
            try:
                self._api(method, parts[1:], parse_qs(url.query))
            except BadRequest as e:
                self._json({"error": str(e)}, 400)

        def _found(self, obj: Any) -> None:
            self._json(obj) if obj is not None else self._json({"error": "not found"}, 404)

        def _api(self, method: str, parts: list[str], q: dict[str, list[str]]) -> None:
            match method, parts:
                case "GET", ["version"]:
                    self._json(js.version)
                case "GET", ["jobs"]:
                    self._json(js.jobs())
                case "POST", ["jobs"]:
                    self._json(js.submit(self._body()), 201)
                case "GET", ["jobs", job_id]:
                    self._found(js.job(job_id))
                case "GET", ["jobs", job_id, "log"]:
                    if not js.job(job_id):
                        return self._json({"error": "not found"}, 404)
                    offset = q.get("offset", [None])[0]
                    tail = int(q.get("tail", ["200"])[0])
                    self._json(js.log(job_id, tail, None if offset is None else int(offset)))
                case "POST", ["jobs", job_id, "cancel"]:
                    self._found(js.cancel(job_id))
                case "GET", ["experiments"]:
                    self._json(js.experiments())
                case "GET", ["experiments", name, "runs"]:
                    self._json(js.runs(name))
                case "GET", ["experiments", name, "bundle"] if NAME.match(name):
                    self._bundle(name)
                case "GET", ["runs", run_id, "files", name]:
                    path = js.run_file(run_id, name)
                    if not path:
                        return self._json({"error": "not found"}, 404)
                    body = eventlog.read_bytes(path)
                    self._send(200, body, "text/plain; charset=utf-8")
                case _:
                    self._json({"error": "not found"}, 404)

        def _bundle(self, name: str) -> None:
            with tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp) / "bundle.tar.gz"
                js.write_bundle(name, out)
                self.send_response(200)
                self.send_header("Content-Type", "application/gzip")
                self.send_header("Content-Length", str(out.stat().st_size))
                self.end_headers()
                with out.open("rb") as f:
                    shutil.copyfileobj(f, self.wfile)

    httpd = _Server((host, port), Handler)
    if tls:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(*tls)
        # The handshake then happens in the handler's thread, so one client can't stall accept().
        httpd.socket = ctx.wrap_socket(
            httpd.socket, server_side=True, do_handshake_on_connect=False
        )
    return httpd


# Client


class Untrusted(Exception):
    """The client won't send the token: plain http off loopback, or an unpinned certificate."""


class ApiError(Exception):
    def __init__(self, status: int, text: str):
        super().__init__(f"{status} {text}")
        self.status = status


def _connect(server: str, fingerprint: str | None, timeout: float) -> http.client.HTTPConnection:
    """Connect, and for https check the cert's fingerprint before anything is sent."""
    u = urlparse(server)
    host, port = u.hostname or "", u.port
    if u.scheme == "http":
        if not is_loopback(host):
            raise Untrusted(f"refusing to send the token to {host} over plain http; use https")
        return http.client.HTTPConnection(host, port, timeout=timeout)
    if u.scheme != "https":
        raise Untrusted(f"unsupported URL {server!r}")
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE  # self-signed: pinned below
    conn = http.client.HTTPSConnection(host, port, timeout=timeout, context=ctx)
    conn.connect()
    got = fingerprint_of(conn.sock.getpeercert(binary_form=True))
    if not fingerprint:
        conn.close()
        raise Untrusted(
            f"{server} presents {got}. Check it against the fingerprint `th serve` printed, "
            "then set TD_SERVER_FINGERPRINT (or --fingerprint)."
        )
    if not _same(got, fingerprint):
        conn.close()
        raise Untrusted(f"{server} presents {got}, not the pinned {fingerprint}; not sending")
    return conn


def server_fingerprint(server: str) -> str:
    u = urlparse(server)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    with (
        socket.create_connection((u.hostname, u.port or 443), timeout=30) as raw,
        ctx.wrap_socket(raw) as tls,
    ):
        return fingerprint_of(tls.getpeercert(binary_form=True))


def _send(
    server: str, token: str, path: str, body: Any, fingerprint: str | None, timeout: float
) -> tuple[http.client.HTTPConnection, http.client.HTTPResponse]:
    conn = _connect(server, fingerprint, timeout)
    headers = {"Authorization": f"Bearer {token}"}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    prefix = urlparse(server).path.rstrip("/")
    conn.request("GET" if body is None else "POST", prefix + path, data, headers)
    r = conn.getresponse()
    if r.status >= 400:
        text = r.read().decode(errors="replace")
        conn.close()
        raise ApiError(r.status, text)
    return conn, r


def request(
    server: str, token: str, path: str, body: Any = None, fingerprint: str | None = None
) -> Any:
    conn, r = _send(server, token, path, body, fingerprint, 60)
    try:
        return json.loads(r.read())
    finally:
        conn.close()


def pull(
    server: str,
    token: str,
    experiment: str,
    db: Path,
    runs_dir: Path,
    fingerprint: str | None = None,
) -> dict[str, int]:
    conn, r = _send(server, token, f"/api/experiments/{experiment}/bundle", None, fingerprint, 600)
    with tempfile.TemporaryDirectory() as tmp:
        bundle = Path(tmp) / "bundle.tar.gz"
        try:
            with bundle.open("wb") as f:
                shutil.copyfileobj(r, f)
        finally:
            conn.close()
        return merge_bundle(bundle, db, runs_dir)
