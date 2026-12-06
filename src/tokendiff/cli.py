from __future__ import annotations

import contextlib
import dataclasses
import os
import signal
import subprocess
import tarfile
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any

import typer

from tokendiff import bedrock, envvars, eventlog, plot, preflight, server
from tokendiff import compare as cmp
from tokendiff import metrics as mtr
from tokendiff import report as rpt
from tokendiff.adapters import ADAPTERS
from tokendiff.adapters.base import bare_model
from tokendiff.config import Experiment, load_experiment
from tokendiff.matrix import Plan, expand, load_tasks
from tokendiff.openrouter import is_openrouter
from tokendiff.pricing import PriceTable, update_snapshot
from tokendiff.progress import LiveProgress
from tokendiff.refs import git, mirror
from tokendiff.runner import (
    classify,
    parse_run,
    quota_cap,
    record_upstream,
    run_all,
    verify_score,
)
from tokendiff.store import RunRecord, Store
from tokendiff.workspace import SCRATCH_ROOT, leaky_parents, numstat_from_patch

app = typer.Typer(no_args_is_help=True, add_completion=False)
prices_app = typer.Typer(no_args_is_help=True)
app.add_typer(prices_app, name="prices", help="Manage the price table.")
remote_app = typer.Typer(no_args_is_help=True)
app.add_typer(
    remote_app, name="remote", help="Queue jobs on a `th serve` machine and pull their results."
)

DB = Annotated[Path, typer.Option(help="Results database.")]
HARNESS_CONFIG = Annotated[
    Path, typer.Option(help="Per-harness setup files, copied into each harness's config dir.")
]
DEFAULT_HARNESS_CONFIG = Path("harness-config/default")
PRICES = Annotated[Path, typer.Option(help="Directory with litellm.json and overrides.yaml.")]


REPIN = Annotated[
    bool, typer.Option(help="Choose OpenRouter upstreams afresh instead of reusing earlier pins.")
]


@app.callback()
def main(
    events_compression: Annotated[
        eventlog.Compression,
        typer.Option(
            envvar=envvars.names("EVENTS_COMPRESSION"),
            help="How runs store events.jsonl once parsed.",
        ),
    ] = "zstd",
) -> None:
    """Measure token usage and cost of coding agents."""
    # Exported so `th serve` passes it on to the `th run` jobs it starts.
    os.environ.update(envvars.export("EVENTS_COMPRESSION", events_compression))


def _compression(ctx: typer.Context) -> eventlog.Compression:
    return ctx.find_root().params["events_compression"]


def _plan(
    exp_path: Path, profiles: Path, harness_config: Path, store: Store | None, repin: bool
) -> tuple[Plan, Experiment]:
    exp = load_experiment(exp_path)
    earlier = store.pins(exp.name) if store and exp.pin_upstream and not repin else {}
    try:
        plan = expand(
            exp, ADAPTERS, profiles, harness_config_dir=harness_config, earlier_pins=earlier
        )
    except RuntimeError as e:  # e.g. pin_upstream couldn't pick an upstream
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(1) from e
    # The digest isn't in run IDs, so a rebuilt image would otherwise mix into a finished half.
    if plan.image and store and (old := store.container_digests(exp.name) - {plan.image.digest}):
        typer.echo(
            f"error: {exp.name}'s earlier runs used image {', '.join(sorted(old))}, but "
            f"{plan.image.ref} is now {plan.image.digest}. Load the saved image "
            "(`docker load -i ...`, see `just image-save`) or use a new experiment name.",
            err=True,
        )
        raise typer.Exit(1)
    return plan, exp


def _bedrock(p: Plan, create: bool) -> None:
    """Check AWS access for the plan's Bedrock models and point their runs at tagged profiles.

    With TD_BEDROCK_TAGS set, each model is called through an application inference profile
    carrying those tags (bedrock.ensure_profile). `create` is False for `th plan`, which only
    looks.
    """
    models = sorted({s.model for s in p.specs if bedrock.is_bedrock(s.model)})
    if not models:
        return
    arns: dict[str, str] = {}
    try:
        cfg = bedrock.Settings.from_env(os.environ)
        bedrock.credentials(cfg)
        typer.echo(f"bedrock: AWS profile {cfg.profile}, region {cfg.region}")
        if not cfg.tags:
            typer.echo("bedrock: TD_BEDROCK_TAGS is not set, so this spend is untagged")
        needed = [m for m in models if not bedrock.is_arn(bare_model(m))] if cfg.tags else []
        existing = bedrock.list_profiles(cfg) if needed else {}
        tags = ", ".join(f"{k}={v}" for k, v in cfg.tags.items())
        for model in needed:
            ident = bare_model(model)
            find = bedrock.ensure_profile if create else bedrock.find_profile
            arns[model] = find(ident, cfg, existing) or ""
            name = bedrock.profile_name(ident, cfg.tags)
            if arns[model]:
                existing[name] = arns[model]
            where = arns[model] or f"a new inference profile, {name}"
            typer.echo(f"bedrock: {ident} tagged {tags} through {where}")
    except RuntimeError as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(1) from e
    p.specs = [dataclasses.replace(s, inference_profile=arns.get(s.model, "")) for s in p.specs]


@app.command()
def plan(
    experiment: Path,
    profiles: Path = Path("profiles"),
    harness_config: HARNESS_CONFIG = DEFAULT_HARNESS_CONFIG,
    only: Annotated[list[str], typer.Option(help="Filter, e.g. harness=pi")] = [],  # noqa: B006
    preview: Annotated[
        bool, typer.Option(help="Apply each preflight's `remove` to each ref; show what changes.")
    ] = True,
    preview_run: Annotated[
        bool, typer.Option(help="Also run each preflight's `run` command when previewing.")
    ] = False,
    db: DB = Path("results.db"),
    repin: REPIN = False,
) -> None:
    """Show the expanded run matrix without running anything."""
    with contextlib.ExitStack() as stack:
        store = stack.enter_context(Store(db)) if db.exists() else None
        p, exp = _plan(experiment, profiles, harness_config, store, repin)
        p.filter(only)
        for repo, refs in p.refs.items():
            typer.echo(f"{repo}")
            for r in refs:
                typer.echo(f"  {r.label:<40} {r.sha[:12]}")
            tasks = sorted({s.task.name for s in p.specs if s.repo == repo})
            typer.echo(f"  tasks: {', '.join(tasks) or '-'}")
        for d in p.dropped:
            typer.echo(f"dropped: {d.reason}")
        if exp.metrics:
            shown = ", ".join(f"{n} ({m.scope})" for n, m in exp.metrics.items())
            typer.echo(f"metrics: {shown}")
        if p.image:
            typer.echo(f"container {p.image.ref} ({p.image.digest})")
        for model, slug in p.pins.items():
            how = (
                "kept from earlier runs; --repin to choose again" if model in p.pins_kept else "new"
            )
            typer.echo(f"pinned {model} to upstream {slug} ({how})")
        _bedrock(p, create=False)
        if preview:
            _preview_preflight(exp, p, preview_run)
        for leak in leaky_parents(SCRATCH_ROOT):
            typer.echo(f"warning: agents would also read {leak}; `th run` refuses until it's gone")
        multi = len({s.task.name for s in p.specs}) > 1
        cells = Counter(
            (s.harness, s.model, s.profile.name, s.task.name if multi else "", s.cache, s.preflight)
            for s in p.specs
        )
        for (h, m, pr, t, c, pf), n in sorted(cells.items()):
            cache = f"cache={c}" if c != "default" else ""
            pf = "" if pf == "none" else pf
            task = f"{t:<16} " if multi else ""
            typer.echo(f"  {h:<12} {m:<36} {pr:<16} {task}{cache:<12} {pf:<16} {n} runs")
        done = len({s.run_id for s in p.specs} & store.completed()) if store else 0
        typer.echo(f"{len(p.specs)} runs ({done} already done), {exp.jobs} parallel")
        if r := exp.retry.retries:
            typer.echo(
                f"retry on API failure: up to {r}x, back-off from {exp.retry.backoff:g}s "
                f"(max {exp.retry.max_backoff:g}s)"
            )


def _timeout(p: Plan) -> int:
    """Longest task timeout in the plan; bounds preflight previews and the live display."""
    return max((s.task.timeout for s in p.specs), default=1800)


def _preview_preflight(exp: Experiment, p: Plan, run_scripts: bool) -> None:
    timeout = _timeout(p)
    planned = {(s.repo, s.sha, s.preflight) for s in p.specs}
    for name, pf in exp.preflight.items():
        if pf.empty:
            continue
        # `run` may be slow or touch things outside the worktree, so it's opt-in here.
        skip_run = pf.run and not run_scripts
        shown = pf.model_copy(update={"run": None}) if skip_run else pf
        note = " (`run` not previewed; pass --preview-run)" if skip_run else ""
        for repo, refs in p.refs.items():
            for r in refs:
                if (repo, r.sha, name) not in planned:
                    continue  # filtered out with --only
                if shown.empty:
                    typer.echo(f"preflight {name} @ {r.label}:{note}")
                    continue
                stat = preflight.preview(shown, p.mirrors[repo], r.sha, timeout)
                if stat is None:
                    msg = "FAILED; its runs will be infra_error (see preflight.log after a run)"
                elif not stat and not skip_run:
                    msg = "changes nothing; its runs would repeat the unchanged repo"
                else:
                    msg = stat or "`remove` matches nothing"
                typer.echo(f"preflight {name} @ {r.label}: {msg}{note}")


@app.command()
def run(
    ctx: typer.Context,
    experiment: Path,
    profiles: Path = Path("profiles"),
    harness_config: HARNESS_CONFIG = DEFAULT_HARNESS_CONFIG,
    db: DB = Path("results.db"),
    runs_dir: Path = Path("runs"),
    jobs: int | None = None,
    keep: Annotated[bool, typer.Option(help="Keep each run's isolated HOME.")] = False,
    only: Annotated[list[str], typer.Option(help="Filter, e.g. harness=pi")] = [],  # noqa: B006
    repin: REPIN = False,
) -> None:
    """Run every pending combination in an experiment."""
    with contextlib.ExitStack() as stack:
        store = stack.enter_context(Store(db)) if db.exists() else None
        p, exp = _plan(experiment, profiles, harness_config, store, repin)
        p.filter(only)
        if leaks := leaky_parents(SCRATCH_ROOT):
            # Anyone who can write there could steer every agent; don't run.
            for leak in leaks:
                typer.echo(f"error: agents would also read {leak}", err=True)
            typer.echo("Set TMPDIR to a dir without these files above it.", err=True)
            raise typer.Exit(1)
        _bedrock(p, create=True)
        if store is None:
            store = stack.enter_context(Store(db))
        multi = len({s.task.name for s in p.specs}) > 1
        try:
            run_all(
                p.specs,
                ADAPTERS,
                store,
                runs_dir.resolve(),
                jobs=jobs or exp.jobs,
                passthrough=exp.passthrough_env,
                keep=keep,
                reporter=LiveProgress(
                    ADAPTERS, timeout=_timeout(p), jobs=jobs or exp.jobs, show_task=multi
                ),
                retry=exp.retry,
                compression=_compression(ctx),
            )
        except KeyboardInterrupt:
            raise typer.Exit(130) from None  # 128 + SIGINT, as a shell reports Ctrl-C


@app.command()
def report(
    experiment: Annotated[str | None, typer.Option(help="Limit to one experiment name.")] = None,
    by: Annotated[str, typer.Option(help="Comma-separated grouping keys.")] = ",".join(
        rpt.DEFAULT_BY
    ),
    csv: Annotated[Path | None, typer.Option(help="Also write CSV here.")] = None,
    svg: Annotated[
        Path | None, typer.Option(help="Also write a strip plot of per-run tokens here.")
    ] = None,
    show: Annotated[
        str | None, typer.Option(help="Comma-separated `metrics:` names to add, e.g. ccn.avg,loc")
    ] = None,
    cold_start: Annotated[
        bool,
        typer.Option(
            "--cold-start",
            help="Price request 0 cache reads as cold cache writes (equalises cross-harness cost).",
        ),
    ] = False,
    db: DB = Path("results.db"),
    prices: PRICES = Path("prices"),
) -> None:
    """Aggregate results per cell: tokens, cost, pass rate, cost per success."""
    keys = [k.strip() for k in by.split(",") if k.strip()]
    shown = [k.strip() for k in show.split(",") if k.strip()] if show else []
    with Store(db) as store:
        runs = rpt.price_runs(
            store,
            PriceTable.load(prices),
            experiment,
            include_metrics=bool(shown),
            cold_start=cold_start,
        )
    cells = rpt.aggregate(runs, keys, shown)
    typer.echo(rpt.markdown(cells, keys, shown))
    missing = sorted({m for r in runs for m in r.missing_prices})
    if missing:
        typer.echo(f"\nno price for: {', '.join(missing)} (add to prices/overrides.yaml)")
    for msg in rpt.mixed_versions(runs, keys):
        typer.echo(f"note: {msg}")
    if not cold_start:
        for r in rpt.discrepancies(runs):
            typer.echo(
                f"cost mismatch {r.run_id}: computed ${r.cost:.4f} vs reported "
                f"${r.row['reported_cost_usd']:.4f} ({r.row['harness']})"
            )
    if csv:
        csv.write_text(rpt.to_csv(cells, keys, shown))
    if svg:
        svg.parent.mkdir(parents=True, exist_ok=True)
        svg.write_text(plot.strip_svg(runs, keys, experiment or "all experiments"))
        typer.echo(f"wrote {svg}")


@app.command()
def compare(
    key: Annotated[str, typer.Argument(help="Grouping key whose values are compared, e.g. ref.")],
    a: Annotated[str, typer.Argument(help="Baseline value of KEY.")],
    b: Annotated[str, typer.Argument(help="Value of KEY to compare against the baseline.")],
    experiment: Annotated[str | None, typer.Option(help="Limit to one experiment name.")] = None,
    within: Annotated[
        str | None,
        typer.Option(help="Comma-separated keys that define a cell. Default: --by minus KEY."),
    ] = None,
    metric: Annotated[str, typer.Option(help=f"One of pass, {', '.join(cmp.METRICS)}.")] = "tokens",
    ok_only: Annotated[
        bool,
        typer.Option(
            "--ok-only/--all-statuses",
            help="Compare only `ok` runs (default), or include timeouts and errors too.",
        ),
    ] = True,
    blocked: Annotated[
        bool,
        typer.Option(
            "--blocked",
            help="Pair observations by `repeat` block (for `order: blocked` experiments).",
        ),
    ] = False,
    cold_start: Annotated[
        bool,
        typer.Option(
            "--cold-start",
            help="Price request 0 cache reads as cold cache writes (equalises cross-harness cost).",
        ),
    ] = False,
    db: DB = Path("results.db"),
    prices: PRICES = Path("prices"),
) -> None:
    """Compare two values of a key per cell: medians with a bootstrap CI, geometric means with
    a permutation p-value, and Cliff's delta. `--metric pass` compares pass rates instead, of
    ok runs only: `report`'s pass column counts every verified run."""
    keys = cmp.within_default(key)
    if within:
        keys = [k.strip() for k in within.split(",") if k.strip()]
    need_metrics = metric not in cmp.METRICS and metric != "pass"
    with Store(db) as store:
        runs = rpt.price_runs(
            store,
            PriceTable.load(prices),
            experiment,
            include_metrics=need_metrics,
            cold_start=cold_start,
        )
    if metric == "pass":
        typer.echo(f"pass: {key}={b} relative to {key}={a}")
        typer.echo(cmp.pass_markdown(cmp.compare_pass(runs, key, a, b, keys), keys, a, b))
        return
    try:
        comps = cmp.compare(runs, key, a, b, keys, metric, ok_only=ok_only, blocked=blocked)
    except ValueError as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(1) from e
    typer.echo(f"{metric}: {key}={b} relative to {key}={a}")
    typer.echo(cmp.markdown(comps, keys, a, b))
    if any(len(c.a) < 5 or len(c.b) < 5 for c in comps):
        typer.echo("\nnote: cells with fewer than 5 runs a side give wide, unreliable intervals")
    matching = [r for r in runs if str(r.row.get(key)) in (a, b)]
    dropped = sum(r.row.get("status", "ok") != "ok" for r in matching)
    if ok_only and dropped:
        typer.echo(f"note: excluded {dropped} non-ok run(s) (pass --all-statuses to include them)")
    retried = sum(
        (r.row.get("attempts") or 1) > 1
        for r in matching
        if not ok_only or r.row.get("status", "ok") == "ok"
    )
    if retried:
        typer.echo(
            f"note: {retried} included run(s) had attempts > 1 (their tokens/wall sum all attempts)"
        )


@app.command()
def metrics(
    experiment: Path,
    db: DB = Path("results.db"),
    missing: Annotated[
        bool, typer.Option(help="Only runs that lack a value for some configured metric.")
    ] = False,
) -> None:
    """Measure stored runs again with the experiment's current `metrics:`."""
    exp = load_experiment(experiment)
    if not exp.metrics:
        typer.echo("error: the experiment has no `metrics:`", err=True)
        raise typer.Exit(1)
    with Store(db) as store:
        timeout = max(t.timeout for ts in load_tasks(exp) for t in ts)
        cache, mirrors = mtr.Cache(), {}
        done = skipped = 0
        for row in store.runs(exp.name):
            stored = store.metrics(row["run_id"])
            if missing and all(mtr.has_metric(stored, name) for name in exp.metrics):
                continue
            if row["repo"] not in mirrors:
                mirrors[row["repo"]] = mirror(row["repo"])
            got = mtr.remeasure(exp, row, mirrors[row["repo"]], timeout, cache)
            if got is None:
                skipped += 1  # run dir gone, or its preflight no longer in the experiment
                continue
            store.set_metrics(row["run_id"], got)
            done += 1
    typer.echo(f"measured {done} runs; skipped {skipped}")


@app.command()
def reparse(
    experiment: Annotated[str | None, typer.Option(help="Limit to one experiment name.")] = None,
    requests_only: Annotated[
        bool, typer.Option(help="Only refill per-request rows; keep every other stored value.")
    ] = False,
    db: DB = Path("results.db"),
) -> None:
    """Re-parse saved events.jsonl (all attempts) for every run, e.g. after a parser fix."""
    with Store(db) as store:
        n = 0
        for row in store.runs(experiment):
            run_dir = Path(row["run_dir"])
            if not eventlog.find(run_dir):
                continue
            rec = RunRecord(**{k: row[k] for k in row.keys()})  # noqa: SIM118 - sqlite3.Row
            parsed = parse_run(ADAPTERS[rec.harness], run_dir, rec.model, cache=rec.cache)
            if requests_only:
                store.set_requests(rec.run_id, parsed.per_request)
                n += 1
                continue
            rec.take(parsed)
            rec.status = "infra_error" if quota_cap(rec.error) else classify(rec.exit_code, parsed)
            if stat := numstat_from_patch(run_dir / "diff.patch"):
                rec.files_changed, rec.insertions, rec.deletions = stat
            rec.verify_score = verify_score(run_dir / "verify.log")
            store.save(rec, parsed)
            n += 1
    typer.echo(f"re-parsed {n} runs")


@app.command()
def upstream(
    experiment: Annotated[str | None, typer.Option(help="Limit to one experiment name.")] = None,
    db: DB = Path("results.db"),
) -> None:
    """Look up the OpenRouter upstream of past runs that don't have it yet."""
    key = os.environ.get("OPENROUTER_API_KEY")
    if not key:
        typer.echo("error: OPENROUTER_API_KEY is not set", err=True)
        raise typer.Exit(1)
    with Store(db) as store:
        found = missing = 0
        for row in store.runs(experiment):
            run_dir = Path(row["run_dir"])
            if row["upstream"] or not is_openrouter(row["model"]):
                continue
            if not eventlog.find(run_dir):
                continue
            ids = parse_run(ADAPTERS[row["harness"]], run_dir, row["model"]).request_ids
            if not ids:
                continue  # this harness doesn't record request IDs (opencode)
            # Old runs: OpenRouter either has the stats by now or never will, so don't wait.
            up = record_upstream(ids, key, run_dir, lag_retries=())
            store.set_upstream(row["run_id"], up)
            found, missing = found + bool(up), missing + (not up)
    typer.echo(f"found the upstream of {found} runs; {missing} unknown to OpenRouter")


@app.command()
def compress(
    runs_dir: Path = Path("runs"),
    min_age: Annotated[
        int, typer.Option(help="Skip files changed in the last this many seconds (live runs).")
    ] = 3600,
) -> None:
    """Compress every events.jsonl under RUNS_DIR with zstd, e.g. those saved before it was
    the default. Reports, reparse and the server read either form."""
    cutoff = time.time() - min_age
    done = skipped = 0
    before = after = 0
    for path in sorted(runs_dir.rglob(eventlog.NAME)):
        size, mtime = path.stat().st_size, path.stat().st_mtime
        if mtime > cutoff:
            skipped += 1
            continue
        before, after = before + size, after + eventlog.compress(path).stat().st_size
        done += 1
    note = f"; skipped {skipped} changed in the last {min_age} s" if skipped else ""
    typer.echo(f"compressed {done} files, {before / 1e9:.2f} GB -> {after / 1e9:.2f} GB{note}")


TOKEN = Annotated[
    str,
    typer.Option(
        envvar=envvars.names("SERVER_TOKEN"), help="Shared API token.", show_default=False
    ),
]


@app.command()
def serve(
    host: Annotated[str, typer.Option(help="0.0.0.0 to accept jobs from the LAN.")] = "127.0.0.1",
    port: int = 8765,
    data: Annotated[
        Path, typer.Option(help="Holds results.db, runs/, server.db and .th-server/.")
    ] = Path("."),
    tls: Annotated[
        bool, typer.Option(help="HTTPS with a self-signed cert; --no-tls only on loopback.")
    ] = True,
    token: TOKEN = "",
) -> None:
    """Queue `th run` jobs over HTTPS, one at a time, with a status page at /."""
    if not token:
        typer.echo("error: set TD_SERVER_TOKEN (or --token); the API runs commands", err=True)
        raise typer.Exit(1)
    if not tls and not server.is_loopback(host):
        typer.echo("error: --no-tls would send the token in clear; keep TLS off loopback", err=True)
        raise typer.Exit(1)
    js = server.JobServer(data, token)
    certs = server.ensure_cert(js.home / "tls") if tls else None
    httpd = server.make_http(js, host, port, tls=certs)
    js.start()
    scheme = "https" if tls else "http"
    for sig in (signal.SIGTERM, signal.SIGHUP):  # `kill` and a closed terminal stop like Ctrl-C
        signal.signal(sig, _interrupt)
    try:
        typer.echo(f"serving on {scheme}://{host}:{httpd.server_address[1]} (data in {js.data})")
        if certs:
            typer.echo(f"fingerprint {server.cert_fingerprint(certs[0])}")
            typer.echo("clients: export TD_SERVER_FINGERPRINT=<that>; browsers: check it once")
        httpd.serve_forever()
    except KeyboardInterrupt:
        typer.echo("stopping; a running job is cancelled and can be resubmitted")
    finally:
        js.stop()
        httpd.server_close()


def _interrupt(*_: object) -> None:
    raise KeyboardInterrupt


@dataclass
class _Conn:
    server: str
    token: str
    fingerprint: str

    def need(self) -> None:
        if not (self.server and self.token):
            typer.echo("error: set TD_SERVER and TD_SERVER_TOKEN (or --server, --token)", err=True)
            raise typer.Exit(1)

    def __call__(self, path: str, body: object = None) -> Any:
        self.need()
        try:
            return server.request(self.server, self.token, path, body, self.fingerprint or None)
        except server.ApiError as e:
            typer.echo(f"error: {e}", err=True)
            raise typer.Exit(1) from e
        except server.Untrusted as e:
            typer.echo(f"error: {e}", err=True)
            raise typer.Exit(1) from e
        except OSError as e:
            typer.echo(f"error: can't reach {self.server}: {e}", err=True)
            raise typer.Exit(1) from e


@remote_app.callback()
def remote(
    ctx: typer.Context,
    server_url: Annotated[
        str,
        typer.Option(
            "--server",
            envvar=envvars.names("SERVER"),
            help="e.g. https://runner.local:8765",
            show_default=False,
        ),
    ] = "",
    token: TOKEN = "",
    fingerprint: Annotated[
        str,
        typer.Option(
            envvar=envvars.names("SERVER_FINGERPRINT"),
            help="The SHA256: fingerprint `th serve` printed; pins its certificate.",
            show_default=False,
        ),
    ] = "",
) -> None:
    """Options shared by every remote command; the env vars are the usual way to set them."""
    ctx.obj = _Conn(server_url, token, fingerprint)


def _origin() -> str:
    try:
        return git("remote", "get-url", "origin")
    except (OSError, subprocess.CalledProcessError):
        return ""


def _job_line(j: dict) -> str:
    done = sum(j["progress"].values())
    runs = f"{done}/{j['total']}" if j["total"] is not None else str(done or "-")
    tail = f"  {j['error']}" if j["error"] else ""
    name = j["experiment_name"] or j["experiment"]
    return f"{j['id']}  {j['status']:<11} {name:<44} {j['ref']:<10} {runs:>9}{tail}"


@remote_app.command("fingerprint")
def remote_fingerprint(ctx: typer.Context) -> None:
    """Print the server's certificate fingerprint, to compare with what `th serve` printed."""
    if not ctx.obj.server:
        typer.echo("error: set TD_SERVER (or --server)", err=True)
        raise typer.Exit(1)
    try:
        typer.echo(server.server_fingerprint(ctx.obj.server))
    except OSError as e:
        typer.echo(f"error: can't reach {ctx.obj.server}: {e}", err=True)
        raise typer.Exit(1) from e


@remote_app.command("version")
def remote_version(ctx: typer.Context) -> None:
    """Show the server's version, the commit its code runs from, and when it started."""
    v = ctx.obj("/api/version")
    commit = (v["commit"] or "unknown")[:12] + (" (uncommitted changes)" if v.get("dirty") else "")
    typer.echo(f"th {v['version']} at {commit}, started {v['started_at']}")


@remote_app.command("submit")
def remote_submit(
    ctx: typer.Context,
    experiment: Annotated[str, typer.Argument(help="Path of the experiment in the checkout.")],
    repo: Annotated[
        str, typer.Option(help="Git URL, or a path on the server. Default: this repo's origin.")
    ] = "",
    ref: str = "main",
    only: Annotated[list[str], typer.Option(help="Filter, e.g. repeat=0")] = [],  # noqa: B006
    harness_config: Annotated[str | None, typer.Option(help="Path in the checkout.")] = None,
    setup: Annotated[
        list[str], typer.Option(help="Command run once per new checkout, e.g. 'just fixtures'.")
    ] = [],  # noqa: B006
    resume: Annotated[int, typer.Option(help="Attempts after a `Stopped:` line.")] = 0,
    wait: Annotated[float, typer.Option(help="Seconds between those attempts.")] = 300,
) -> None:
    """Queue an experiment on the server. Push the commit first: the server fetches it."""
    body = {
        "repo": repo or _origin(),
        "ref": ref,
        "experiment": experiment,
        "only": only,
        "setup": setup,
        "resume": {"attempts": resume, "wait_s": wait},
    }
    if harness_config:
        body["harness_config"] = harness_config
    job = ctx.obj("/api/jobs", body)
    typer.echo(f"queued {job['id']}: {experiment} at {ref} from {body['repo']}")


@remote_app.command("jobs")
def remote_jobs(ctx: typer.Context) -> None:
    """List jobs, newest first: status, experiment, ref, and runs done of the total."""
    for j in ctx.obj("/api/jobs"):
        typer.echo(_job_line(j))


@remote_app.command("log")
def remote_log(
    ctx: typer.Context,
    job: str,
    follow: Annotated[
        bool, typer.Option("--follow", "-f", help="Keep printing new lines.")
    ] = False,
    tail: int = 100,
) -> None:
    """Print a job's log."""
    got = ctx.obj(f"/api/jobs/{job}/log?tail={tail}")
    typer.echo(got["log"])
    offset = got["offset"]
    while follow:
        finished = ctx.obj(f"/api/jobs/{job}")["status"] in server.FINISHED
        got = ctx.obj(f"/api/jobs/{job}/log?offset={offset}")
        typer.echo(got["log"], nl=False)
        offset = got["offset"]
        if finished:
            break
        time.sleep(5)


@remote_app.command("cancel")
def remote_cancel(ctx: typer.Context, job: str) -> None:
    """Cancel a queued or running job. A running `th run` stops without saving unfinished runs."""
    typer.echo(_job_line(ctx.obj(f"/api/jobs/{job}/cancel", {})))


@remote_app.command("pull")
def remote_pull(
    ctx: typer.Context,
    experiment: str,
    db: DB = Path("results.db"),
    runs_dir: Path = Path("runs"),
) -> None:
    """Merge an experiment's runs from the server into the local results.db and runs/."""
    c = ctx.obj
    c.need()
    try:
        got = server.pull(c.server, c.token, experiment, db, runs_dir, c.fingerprint or None)
    except (server.ApiError, server.Untrusted, OSError, ValueError, tarfile.TarError) as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(1) from e
    typer.echo(f"{experiment}: {got['new']} new, {got['updated']} updated, "
               f"{got['unchanged']} unchanged")  # fmt: skip


@prices_app.command("update")
def prices_update(prices: PRICES = Path("prices")) -> None:
    """Refresh the LiteLLM price snapshot."""
    typer.echo(f"wrote {update_snapshot(prices)} models to {prices / 'litellm.json'}")
