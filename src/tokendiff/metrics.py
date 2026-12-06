"""Run an experiment's `metrics:` commands against the code the agent started from.

Each command runs in a clean checkout of the run's base commit, so neither the agent's edits
nor its setup are visible; `after` metrics run there with the run's diff.patch applied. Its
last non-empty line of stdout is a number, or a JSON object of numbers (`name.key`). Anything
else is logged and skipped; the run's status is unaffected.
"""

from __future__ import annotations

import json
import sqlite3
import tempfile
import threading
from collections.abc import Mapping
from pathlib import Path

from tokendiff import envvars, preflight
from tokendiff.config import Experiment, Metric
from tokendiff.procs import run_group
from tokendiff.workspace import Workspace, build_env, paths_from_patch, tool_env


class Cache:
    """`repo`-scope results, shared by every run at one commit. Keyed on the command too."""

    def __init__(self) -> None:
        self.values: dict[tuple[str, str, str], dict[str, float]] = {}
        self.lock = threading.Lock()


def parse_output(text: str, name: str) -> dict[str, float]:
    """Metrics in a command's stdout. ValueError when the last line isn't a number or JSON."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        raise ValueError("no output")
    last = lines[-1]
    try:
        return {name: float(last)}
    except ValueError:
        pass
    try:
        obj = json.loads(last)
    except json.JSONDecodeError:
        obj = None
    if not isinstance(obj, dict) or not obj:
        raise ValueError(f"last line is neither a number nor a JSON object: {last[:80]!r}")
    out = {}
    for k, v in obj.items():
        if isinstance(v, bool) or not isinstance(v, int | float):
            raise ValueError(f"{k!r} is not a number: {v!r}")
        out[f"{name}.{k}"] = float(v)
    return out


def _run(cmd: str, cwd: Path, env: Mapping[str, str], log: Path, timeout: int) -> str | None:
    """stdout of `cmd`, or None if it failed or timed out. stderr goes to the log."""
    out_path = log.with_suffix(".out")
    with out_path.open("w") as out, log.open("a") as err:
        err.write(f"$ {cmd}\n")
        err.flush()
        code = run_group(cmd, timeout, shell=True, cwd=cwd, env=env, stdout=out, stderr=err)
        if code is None:
            err.write("[tokendiff] timed out\n")
        elif code:
            err.write(f"[tokendiff] exit {code}\n")
    text = out_path.read_text()
    out_path.unlink()
    return text if code == 0 else None


def remeasure(
    exp: Experiment, row: sqlite3.Row, mirror: Path, timeout: int, cache: Cache
) -> dict[str, float] | None:
    """Measure a stored run again, from a fresh checkout. None if its preflight is unknown."""
    pf = exp.preflight.get(row["preflight"])
    run_dir = Path(row["run_dir"])
    if pf is None or not run_dir.is_dir():
        return None
    # Skip creating a bare repo + worktree when every metric is repo-scoped and already cached.
    if pf.empty and exp.metrics and all(m.scope == "repo" for m in exp.metrics.values()):
        with cache.lock:
            hits = [cache.values.get((row["sha"], n, m.run)) for n, m in exp.metrics.items()]
        if all(h is not None for h in hits):
            out: dict[str, float] = {}
            for h in hits:
                out |= h
            return out
    with tempfile.TemporaryDirectory(prefix="th-metrics-") as tmp:
        ws = Workspace(Path(tmp) / "run", mirror, row["sha"], scratch_root=Path(tmp) / "scratch")
        ws.create()
        try:
            env = build_env(ws.home)
            log = run_dir / "metrics.log"
            if not pf.empty and not preflight.apply(pf, ws, env, log, timeout):
                return None
            patch = run_dir / "diff.patch"
            return measure(
                exp.metrics, ws, env, paths_from_patch(patch), log, timeout, cache, patch
            )
        finally:
            ws.destroy(keep_home=False)


def has_metric(stored: Mapping[str, float], name: str) -> bool:
    """Whether a run has a value for the configured metric `name` (as `name` or `name.key`)."""
    return any(k == name or k.startswith(f"{name}.") for k in stored)


def measure(
    metrics: Mapping[str, Metric],
    ws: Workspace,
    env: Mapping[str, str],
    touched: list[str],
    log: Path,
    timeout: int,
    cache: Cache | None = None,
    patch: Path | None = None,
) -> dict[str, float]:
    """Run every metric for one run. `touched` is the paths the agent changed, from `patch`."""
    if not metrics:
        return {}
    base: Path | None = None
    files = log.parent / "touched.txt"
    if any(m.scope == "touched" for m in metrics.values()):
        files.write_text("".join(f"{p}\n" for p in touched))
    env = tool_env(env)
    results: dict[str, float] = {}
    for name, m in metrics.items():
        key = (ws.base, name, m.run)
        if m.scope == "repo" and cache is not None:
            with cache.lock:
                hit = cache.values.get(key)
            if hit is not None:
                results |= hit
                continue
        if m.scope == "after":
            cwd = ws.checkout_after(patch) if patch else None
            if cwd is None:
                with log.open("a") as f:
                    f.write(f"[tokendiff] {name}: no diff.patch to apply, or it doesn't apply\n")
                continue
        else:
            # Lazily check out base only when a repo/touched metric actually needs to run.
            if base is None:
                base = ws.checkout_base()
            cwd = base
        run_env = env | (envvars.export("FILES", str(files)) if m.scope == "touched" else {})
        text = _run(m.run, cwd, run_env, log, timeout)
        if text is None:
            continue
        try:
            got = parse_output(text, name)
        except ValueError as e:
            with log.open("a") as f:
                f.write(f"[tokendiff] {name}: {e}\n")
            continue
        results |= got
        if m.scope == "repo" and cache is not None:
            with cache.lock:
                cache.values[key] = got
    return results
