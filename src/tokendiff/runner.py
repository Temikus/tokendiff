"""Execute run specs: setup -> agent -> verify -> diff -> record."""

from __future__ import annotations

import contextlib
import itertools
import json
import os
import re
import shutil
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

from tokendiff import bedrock, eventlog, metrics, openrouter, preflight, procs, sandbox
from tokendiff.adapters.base import Adapter, Invocation
from tokendiff.config import RetryPolicy
from tokendiff.matrix import RunSpec
from tokendiff.procs import run_group, shell
from tokendiff.store import RunRecord, Store
from tokendiff.usage import ParsedRun
from tokendiff.workspace import Workspace, build_env


def read_events(path: Path) -> Iterator[dict]:
    """Yield JSON objects from a JSONL file, skipping lines that are not JSON objects."""
    with eventlog.open_text(path) as f:
        for line in f:
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                yield obj


_SCORE = re.compile(r"^\s*(\d+)/(\d+)(?:\s|$)", re.MULTILINE)


def verify_score(log: Path) -> float | None:
    """Partial credit: the last `N/M ...` line verify printed, e.g. `68/75 prices right`."""
    if not log.is_file():
        return None
    found = [(int(n), int(m)) for n, m in _SCORE.findall(log.read_text(errors="replace"))]
    found = [(n, m) for n, m in found if m]
    return found[-1][0] / found[-1][1] if found else None


def classify(exit_code: int | None, parsed: ParsedRun | None) -> str:
    """Status of a finished agent run. `exit_code` is None on timeout.

    A run that spent tokens is a measurement even if it failed or timed out.
    Retrying it would bias results toward successful attempts, so only
    `infra_error` (no tokens spent) is retried.
    """
    if parsed is None:
        return "parse_error"
    # Whatever the exit code: pi exits 0 after giving up on a failing API, and a harness
    # that fails silently would otherwise count as a successful run that did no work.
    if parsed.total.total == 0:
        return "infra_error"
    if exit_code == 0 and not parsed.error:
        return "ok"
    return "timeout" if exit_code is None else "error"


def should_retry(rec: RunRecord, parsed: ParsedRun | None) -> bool:
    """True if the attempt ended on a failed API request (not a timeout or crash)."""
    return (
        parsed is not None
        and rec.exit_code is not None
        and bool(parsed.error)
        and parsed.api_errors > 0
    )


def quota_cap(error: str | None) -> str | None:
    """The account quota that refused the run, if any: OpenRouter's daily free-model limit,
    a Claude subscription's session or weekly limit, or oMLX refusing a prompt for lack of RAM.

    Retries and later runs fail the same way until it resets.
    """
    if error is None:
        return None
    if "free-models-per-day" in error:
        return "OpenRouter's daily free-model limit"
    if re.search(r"hit your [\w-]+ limit", error):
        return "the Claude subscription's usage limit"
    if "prefill_memory_exceeded" in error:
        return "oMLX's memory guard"
    return None


def backoff_delay(retry_n: int, policy: RetryPolicy) -> float:
    """Seconds to wait before retry number `retry_n` (1-based)."""
    return min(policy.backoff * 2 ** (retry_n - 1), policy.max_backoff)


def parse_run(adapter: Adapter, run_dir: Path, model: str, cache: str = "default") -> ParsedRun:
    """Parse a run's events, including earlier attempts kept under `attempts/`."""
    attempts = run_dir / "attempts"
    found = attempts.iterdir() if attempts.is_dir() else []
    earlier = sorted((p for p in found if p.name.isdigit()), key=lambda p: int(p.name))
    paths = [p for d in [*earlier, run_dir] if (p := eventlog.find(d))]
    return ParsedRun.merge(
        [adapter.parse_events(read_events(p), model, cache=cache) for p in paths]
    )


class PrecheckCache:
    """Cache `verify_before: must_fail` across repeats/harnesses on identical starting code."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._locks: dict[tuple, threading.Lock] = {}
        self._results: dict[tuple, tuple[bool, bytes]] = {}

    def lock_for(self, key: tuple) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(key, threading.Lock())

    def get(self, key: tuple) -> tuple[bool, bytes] | None:
        with self._guard:
            return self._results.get(key)

    def set(self, key: tuple, done: bool, log_bytes: bytes) -> None:
        with self._guard:
            self._results[key] = (done, log_bytes)


class Reporter:
    """Progress callbacks from `run_all`. Called from worker threads; the base does nothing."""

    def begin(self, total: int, skipped: int) -> None: ...

    def start(self, spec: RunSpec, run_dir: Path) -> None: ...

    # prepare | preflight | setup | precheck | agent | verify | record | metrics | backoff |
    # upstream
    def phase(self, spec: RunSpec, phase: str) -> None: ...

    def retry(
        self, spec: RunSpec, attempt: int, retries: int, delay: float, error: str | None
    ) -> None: ...

    def done(self, spec: RunSpec, rec: RunRecord, parsed: ParsedRun | None) -> None: ...

    def stop(self, reason: str, left: int) -> None: ...

    def interrupt(self, running: int) -> None: ...

    def end(self) -> None: ...


def run_dir_for(spec: RunSpec, runs_root: Path) -> Path:
    return runs_root / spec.experiment / spec.run_id


def execute(
    spec: RunSpec,
    adapter: Adapter,
    runs_root: Path,
    passthrough: Sequence[str] = (),
    keep: bool = False,
    host_env: Mapping[str, str] | None = None,
    on_phase: Callable[[str], None] = lambda phase: None,
    metric_cache: metrics.Cache | None = None,
    compression: eventlog.Compression = "zstd",
    precheck_cache: PrecheckCache | None = None,
) -> tuple[RunRecord, ParsedRun | None]:
    run_dir = run_dir_for(spec, runs_root)
    task = spec.task
    ws = Workspace(run_dir, spec.mirror, spec.sha)
    rec = RunRecord(
        run_id=spec.run_id,
        experiment=spec.experiment,
        repo=spec.repo,
        ref=spec.ref,
        sha=spec.sha,
        harness=spec.harness,
        harness_version=spec.harness_version,
        cache=spec.cache,
        preflight=spec.preflight,
        preflight_hash=spec.preflight_hash,
        upstream_pin=spec.upstream_pin,
        container=spec.container,
        container_digest=spec.container_digest,
        model=spec.model,
        profile=spec.profile.name,
        profile_hash=spec.profile.hash,
        task=task.name,
        task_hash=task.hash,
        repeat=spec.repeat,
        started_at=datetime.now(UTC).isoformat(timespec="seconds"),
        run_dir=str(run_dir),
        status="infra_error",
    )
    parsed: ParsedRun | None = None
    box = None
    on_phase("prepare")
    ws.create()
    try:
        env = build_env(
            ws.home,
            host=host_env,
            passthrough=passthrough,
            # A profile's own env wins over the cache setting.
            extra=adapter.env(ws.home) | adapter.cache_env(spec.cache) | spec.profile.spec.env,
        )
        if bedrock.is_bedrock(spec.model):
            try:
                env |= bedrock.run_env(os.environ if host_env is None else host_env)
            except RuntimeError as e:  # e.g. the SSO login lapsed part-way through
                rec.error = str(e)
                return rec, None
        adapter.route(spec.model, env, spec.inference_profile)
        inv = Invocation(
            spec.model,
            task.prompt,
            spec.profile,
            ws.home,
            ws.workdir,
            spec.harness_version,
            spec.inference_profile,
        )
        if spec.harness_config:
            # Before the profile, so a profile's override of the same file wins.
            shutil.copytree(spec.harness_config, adapter.config_dir(ws.home), dirs_exist_ok=True)
        adapter.install_profile(inv)
        if spec.upstream_pin:
            adapter.pin_upstream(ws.home, spec.model, spec.upstream_pin)
        argv, agent_env = adapter.command(inv), env
        if spec.container:
            # The scratch dir holds the run's repo too, so the mirror stays out of reach. Run by
            # digest, not tag, so a rebuild under the same tag can't slip in mid-run.
            mounts = [ws.scratch]
            host = os.environ if host_env is None else host_env
            box = sandbox.Sandbox(spec.container_digest, mounts, f"th-{spec.run_id}", host)
            argv, agent_env = box.wrap(argv, ws.workdir, env)
        (run_dir / "meta.json").write_text(
            json.dumps(
                {"argv": argv, "workdir": ws.workdir, "home": ws.home, "spec": rec.__dict__},
                indent=2,
                default=str,
            )
        )

        if not spec.preflight_spec.empty:
            on_phase("preflight")
            log = run_dir / "preflight.log"
            if not preflight.apply(spec.preflight_spec, ws, env, log, task.timeout):
                rec.error = "preflight failed"
                return rec, None

        if task.setup:
            on_phase("setup")
        if task.setup and not shell(
            task.setup, ws.workdir, env, run_dir / "setup.log", task.timeout, box
        ):
            rec.error = "setup failed"
            return rec, None

        if task.verify and task.verify_before == "must_fail":
            # A task that is already done would measure nothing; treat it as a task bug.
            # Outcome depends only on starting code + task + container + profile env, so reuse
            # across repeats and harnesses when run_all provides a precheck_cache.
            log = run_dir / "precheck.log"
            pc_key = (
                spec.sha,
                spec.preflight_hash,
                task.hash,
                spec.container_digest,
                tuple(sorted(spec.profile.spec.env.items())),
            )
            cached = precheck_cache.get(pc_key) if precheck_cache else None
            if cached is not None:
                done, log_bytes = cached
                log.write_bytes(log_bytes)
            else:
                lock = (
                    precheck_cache.lock_for(pc_key) if precheck_cache else contextlib.nullcontext()
                )
                with lock:
                    cached = precheck_cache.get(pc_key) if precheck_cache else None
                    if cached is not None:
                        done, log_bytes = cached
                        log.write_bytes(log_bytes)
                    else:
                        on_phase("precheck")
                        with ws.no_new_files():
                            done = shell(task.verify, ws.workdir, env, log, task.timeout, box)
                        if precheck_cache is not None:
                            precheck_cache.set(
                                pc_key, done, log.read_bytes() if log.is_file() else b""
                            )
            if done:
                rec.error = "verify passed before the agent ran"
                return rec, None

        events_path = run_dir / eventlog.NAME
        on_phase("agent")
        start = time.monotonic()
        code: int | None = None
        with events_path.open("w") as out, (run_dir / "stderr.log").open("w") as err:
            try:
                code = run_group(
                    argv, task.timeout, cwd=ws.workdir, env=agent_env, stdout=out, stderr=err
                )
                rec.exit_code = code
            finally:
                if box and (code is None or code < 0 or code >= 128):
                    box.cleanup()
        rec.wall_s = round(time.monotonic() - start, 2)

        # Parse even after a timeout or error: the tokens were still spent.
        try:
            parsed = adapter.parse_events(read_events(events_path), spec.model, cache=spec.cache)
            rec.take(parsed)
        except Exception as e:  # noqa: BLE001 - any parser failure is recorded, not fatal
            rec.error = f"{type(e).__name__}: {e}"
        if compression == "zstd":
            eventlog.compress(events_path)
        rec.status = classify(rec.exit_code, parsed)
        if not ws.intact():
            # Nothing to check or diff. The tokens were spent, so the run is kept, not retried.
            rec.status, rec.error = "error", "the agent removed or broke its git checkout"
            return rec, parsed

        # Before verify, so files a verifier writes or rewrites aren't taken as the agent's.
        patch = run_dir / "diff.patch"
        patch.write_text(ws.diff())
        rec.files_changed, rec.insertions, rec.deletions, touched = ws.numstat_with_paths()
        if task.verify:
            on_phase("verify")
            # ws.diff() already captured the agent's changes, and ws.destroy() deletes ws.workdir
            # right after, so no_new_files() is unnecessary here.
            rec.verify_passed = shell(
                task.verify, ws.workdir, env, run_dir / "verify.log", task.timeout, box
            )
            rec.verify_score = verify_score(run_dir / "verify.log")
        on_phase("record")
        if spec.metrics:
            on_phase("metrics")
            rec.metrics = metrics.measure(
                spec.metrics,
                ws,
                env,
                touched,
                run_dir / "metrics.log",
                task.timeout,
                metric_cache,
                patch,
            )
        return rec, parsed
    finally:
        ws.destroy(keep_home=keep)


def _combine(
    rec: RunRecord, parses: list[ParsedRun | None], wall: float
) -> tuple[RunRecord, ParsedRun | None]:
    """Fold earlier attempts into the last attempt's record. Spend is summed."""
    spent = [p for p in parses if p is not None]
    merged = ParsedRun.merge(spent) if spent else None
    rec.attempts, rec.wall_s = len(parses), round(wall, 2)
    if merged is None:
        return rec, None
    if parses[-1] is None:
        # The last attempt never got to the agent (setup failed), so keep its error.
        merged.error = rec.error
        if rec.status == "infra_error" and merged.total.total:
            rec.status = "error"  # earlier attempts spent tokens, so this is a result
    else:
        rec.status = classify(rec.exit_code, merged)
    rec.take(merged)
    return rec, merged


def record_upstream(ids: list[str], api_key: str, run_dir: Path, **lookup_kw) -> str | None:
    """Look up which OpenRouter upstream served each request; save the details to the run dir."""
    gens = openrouter.lookup(ids, api_key, **lookup_kw)
    (run_dir / "openrouter.json").write_text(json.dumps(gens, indent=2))
    return openrouter.summarise(gens)


def run_all(
    specs: Sequence[RunSpec],
    adapters: Mapping[str, Adapter],
    store: Store,
    runs_root: Path,
    jobs: int = 1,
    passthrough: Sequence[str] = (),
    keep: bool = False,
    reporter: Reporter | None = None,
    retry: RetryPolicy | None = None,
    compression: eventlog.Compression = "zstd",
) -> list[RunRecord]:
    reporter = reporter or Reporter()
    retry = retry or RetryPolicy()
    metric_cache = metrics.Cache()
    precheck_cache = PrecheckCache()
    done = store.completed()
    todo = [s for s in specs if s.run_id not in done]
    lock = threading.Lock()
    results: list[RunRecord] = []
    capped: list[str] = []  # the quota that stopped the run
    skipped = 0

    def one(spec: RunSpec) -> None:
        # Not saved, so the next `th run` starts it again.
        with contextlib.suppress(procs.Interrupted):
            attempt(spec)

    def attempt(spec: RunSpec) -> None:
        nonlocal skipped
        if procs.stopping.is_set():
            return
        if capped:
            with lock:
                skipped += 1
            return
        run_dir = run_dir_for(spec, runs_root)
        # Earlier attempts wait here, because each attempt starts from a wiped run_dir.
        stash = run_dir.with_name(f".{run_dir.name}.attempts")
        shutil.rmtree(stash, ignore_errors=True)
        reporter.start(spec, run_dir)
        parses: list[ParsedRun | None] = []
        wall = 0.0
        for n in itertools.count(1):
            rec, parsed = execute(
                spec,
                adapters[spec.harness],
                runs_root,
                passthrough,
                keep,
                on_phase=lambda phase: reporter.phase(spec, phase),
                metric_cache=metric_cache,
                compression=compression,
                precheck_cache=precheck_cache,
            )
            parses.append(parsed)
            wall += rec.wall_s or 0
            if cap := quota_cap(rec.error):
                capped.append(cap)
                break
            if n > retry.retries or not should_retry(rec, parsed):
                break
            delay = backoff_delay(n, retry)
            reporter.retry(spec, n, retry.retries, delay, rec.error)
            stash.mkdir(parents=True, exist_ok=True)
            shutil.move(run_dir, stash / str(n))
            reporter.phase(spec, "backoff")
            if procs.stopping.wait(delay):
                raise procs.Interrupted
        if n > 1:
            shutil.move(stash, run_dir / "attempts")
            rec, parsed = _combine(rec, parses, wall)
        if quota_cap(rec.error):
            rec.status = "infra_error"  # our quota cut it short, not the task: re-run it
        key = os.environ.get("OPENROUTER_API_KEY")
        if openrouter.is_openrouter(spec.model) and parsed and parsed.request_ids and key:
            reporter.phase(spec, "upstream")
            rec.upstream = record_upstream(parsed.request_ids, key, run_dir)
        if procs.stopping.is_set():
            raise procs.Interrupted
        with lock:
            store.save(rec, parsed)
            results.append(rec)
        reporter.done(spec, rec, parsed)

    procs.stopping.clear()
    reporter.begin(total=len(todo), skipped=len(specs) - len(todo))
    try:
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            futures = [pool.submit(one, s) for s in todo]
            try:
                for f in futures:
                    f.result()
            except KeyboardInterrupt:
                reporter.interrupt(sum(f.running() for f in futures))
                procs.stop_all()
                pool.shutdown(wait=True, cancel_futures=True)
                raise
        if capped:
            reporter.stop(capped[0], skipped)
    finally:
        reporter.end()
    return results
