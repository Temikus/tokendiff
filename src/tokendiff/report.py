"""Aggregate stored runs into per-cell statistics."""

from __future__ import annotations

import csv
import io
import re
import statistics
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field

from tokendiff.pricing import PriceTable
from tokendiff.store import Store

GROUP_KEYS = (
    "experiment",
    "repo",
    "ref",
    "sha",
    "harness",
    "harness_version",
    "model",
    "model_served",  # the model(s) the API reported serving the run, e.g. a dated snapshot
    "profile",
    "task",
    "cache",
    "preflight",
    "upstream",
    "container",
)
DEFAULT_BY = ("harness", "model", "profile", "task", "cache", "preflight", "ref")
DISCREPANCY = 0.05


@dataclass
class RunCost:
    run_id: str
    row: dict
    tokens: int
    cost: float | None
    missing_prices: list[str]
    input_total: int = 0
    cache_read: int = 0
    # None when the run never recorded them (older runs, or no diff).
    files: int | None = None
    lines: int | None = None  # insertions + deletions
    tool_calls: int | None = None
    peak_input: int | None = None
    output: int = 0
    reasoning: int = 0  # thinking tokens, part of output
    requests: int | None = None
    tool_bytes: int | None = None  # tool output fed back to the model
    tool_errors: int | None = None  # tool calls the harness marked as failed
    metrics: dict[str, float] = field(default_factory=dict)  # the experiment's `metrics:`


@dataclass
class Cell:
    key: tuple[str, ...]
    n: int
    ok: int
    verified: int
    passed: int
    tokens_median: float | None
    tokens_iqr: tuple[float, float] | None
    cost_median: float | None
    cost_total: float | None
    wall_median: float | None
    api_errors: int = 0  # failed model requests across all runs, retried or not
    # Share of all input tokens in the cell that were read from the prompt cache.
    cache_hit: float | None = None
    files_median: float | None = None
    lines_median: float | None = None
    tool_calls_median: float | None = None
    peak_input_median: float | None = None
    shown: dict[str, float | None] = field(default_factory=dict)  # --show metrics, medians

    @property
    def pass_rate(self) -> float | None:
        """Passes over verified runs of any status; see HEADERS."""
        return self.passed / self.verified if self.verified else None

    @property
    def cost_per_success(self) -> float | None:
        if self.cost_total is None or not self.passed:
            return None
        return self.cost_total / self.passed


def _iqr(xs: list[float]) -> tuple[float, float] | None:
    if len(xs) < 2:
        return None
    # "inclusive" stays within the observed range; the default extrapolates for small n.
    q = statistics.quantiles(xs, n=4, method="inclusive")
    return q[0], q[2]


_VERSION = re.compile(r"\d+(?:\.\d+)+(?:-[0-9A-Za-z.]+)?")


def normalise_version(printed: str) -> str:
    """The version number in `--version` output, e.g. "opencode v2.2.5" -> "2.2.5"."""
    m = _VERSION.search(printed)
    return m.group() if m else printed.strip()


def price_runs(
    store: Store,
    prices: PriceTable,
    experiment: str | None = None,
    *,
    include_metrics: bool = True,
    cold_start: bool = False,
) -> list[RunCost]:
    usage_by_run = store.all_usage(experiment)
    metrics_by_run = store.all_metrics(experiment) if include_metrics else {}
    req0_by_run = store.req0_cache_read(experiment) if cold_start else {}
    out = []
    for r in store.runs(experiment):
        if r["status"] == "infra_error":
            continue  # pending a re-run, and a 0-token row would skew the medians
        run_id = r["run_id"]
        usage = usage_by_run.get(run_id, {})
        cost, missing = prices.cost(usage)
        cache_read = sum(u.cache_read for u in usage.values())
        if cold_start and (req0 := req0_by_run.get(run_id)):
            req0_model, req0_cr = req0
            cache_read = max(0, cache_read - req0_cr)
            if cost is not None and (p := prices.lookup(req0_model)):
                cost += p.cold_start_surcharge(req0_cr, r["cache"])
        # Only here: the stored version is part of the run ID, so it stays as printed.
        row = dict(r) | {
            "model_served": "+".join(sorted(usage)) or None,
            "harness_version": normalise_version(r["harness_version"]),
        }
        ins, dels = row["insertions"], row["deletions"]
        out.append(
            RunCost(
                run_id,
                row,
                sum(u.total for u in usage.values()),
                cost,
                missing,
                input_total=sum(u.input_total for u in usage.values()),
                cache_read=cache_read,
                files=row["files_changed"],
                lines=None if ins is None or dels is None else ins + dels,
                tool_calls=row["tool_calls"],
                peak_input=row["peak_input"],
                output=sum(u.output for u in usage.values()),
                reasoning=sum(u.reasoning for u in usage.values()),
                requests=row["requests"],
                tool_bytes=row["tool_bytes"],
                tool_errors=row["tool_errors"],
                metrics=metrics_by_run.get(run_id, {}),
            )
        )
    return out


def discrepancies(runs: Sequence[RunCost]) -> list[RunCost]:
    """Runs whose computed cost differs from the harness-reported cost by more than 5%."""
    return [
        r
        for r in runs
        if r.cost is not None
        and r.row["reported_cost_usd"]
        and abs(r.cost - r.row["reported_cost_usd"]) / r.row["reported_cost_usd"] > DISCREPANCY
    ]


# Grouping key -> the column that tells its versions apart.
VERSIONED = {
    "ref": "sha",
    "harness": "harness_version",
    "profile": "profile_hash",
    "task": "task_hash",
    "preflight": "preflight_hash",
    "container": "container_digest",
}


def mixed_versions(runs: Sequence[RunCost], by: Sequence[str]) -> list[str]:
    """Names in `by` that meant different things across runs, so unlike runs share a cell.

    E.g. a ref like HEAD that moved between runs, or a profile edited under the same name.
    """
    seen: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    for r in runs:
        for key, version in VERSIONED.items():
            if key in by and version not in by:
                name = f"{r.row['repo']}@{r.row['ref']}" if key == "ref" else r.row[key]
                seen[(r.row["experiment"], key, name)].add(r.row[version])
    notes = []
    for (exp, key, name), versions in sorted(seen.items()):
        if len(versions) < 2:
            continue
        if key == "ref":
            notes.append(
                f"ref {name} in {exp} pointed at {len(versions)} commits; add `sha` to --by "
                "to split them"
            )
        elif key == "harness":
            notes.append(
                f"harness {name} in {exp} ran as {len(versions)} versions; add "
                "`harness_version` to --by to split them"
            )
        else:
            notes.append(
                f"{key} {name!r} in {exp} changed between runs; {len(versions)} versions share "
                "a cell"
            )
    return notes


def _median_of(rs: Sequence[RunCost], attr: str) -> float | None:
    """Median of a per-run value, skipping runs that never recorded it."""
    xs = [v for r in rs if (v := getattr(r, attr)) is not None]
    return statistics.median(xs) if xs else None


def cell_key(run: RunCost, by: Sequence[str]) -> tuple[str, ...]:
    # upstream is NULL when unknown; None can't be sorted with strings.
    return tuple("-" if run.row[k] is None else run.row[k] for k in by)


def group_runs(runs: Sequence[RunCost], by: Sequence[str]) -> list[tuple[tuple, list[RunCost]]]:
    """Runs per cell, in the table's order."""
    bad = set(by) - set(GROUP_KEYS)
    if bad:
        raise ValueError(f"cannot group by {sorted(bad)}; choose from {GROUP_KEYS}")
    groups: dict[tuple, list[RunCost]] = defaultdict(list)
    for r in runs:
        groups[cell_key(r, by)].append(r)
    return sorted(groups.items())


def aggregate(
    runs: Sequence[RunCost], by: Sequence[str] = DEFAULT_BY, show: Sequence[str] = ()
) -> list[Cell]:
    """Per-cell statistics. `show` names user metrics to add, as medians."""
    cells = []
    for key, rs in group_runs(runs, by):
        # Stats cover every run that spent tokens, including timeouts and errors.
        tokens = [r.tokens for r in rs]
        costs = [r.cost for r in rs]
        known = None if any(c is None for c in costs) else costs
        walls = [r.row["wall_s"] for r in rs if r.row["wall_s"] is not None]
        verified = [r for r in rs if r.row["verify_passed"] is not None]
        cells.append(
            Cell(
                key=key,
                n=len(rs),
                ok=sum(r.row["status"] == "ok" for r in rs),
                verified=len(verified),
                passed=sum(bool(r.row["verify_passed"]) for r in verified),
                tokens_median=statistics.median(tokens),
                tokens_iqr=_iqr(tokens),
                cost_median=statistics.median(known) if known else None,
                cost_total=sum(known) if known else None,
                wall_median=statistics.median(walls) if walls else None,
                api_errors=sum(r.row.get("api_errors") or 0 for r in rs),
                cache_hit=(sum(r.cache_read for r in rs) / inputs)
                if (inputs := sum(r.input_total for r in rs))
                else None,
                files_median=_median_of(rs, "files"),
                lines_median=_median_of(rs, "lines"),
                tool_calls_median=_median_of(rs, "tool_calls"),
                peak_input_median=_median_of(rs, "peak_input"),
                shown={name: _median_metric(rs, name) for name in show},
            )
        )
    return cells


def _median_metric(rs: Sequence[RunCost], name: str) -> float | None:
    xs = [v for r in rs if (v := r.metrics.get(name)) is not None]
    return statistics.median(xs) if xs else None


HEADERS = (
    "n",
    "ok",
    # Verified runs of any status, timeouts and errors included; `compare --metric pass`
    # counts only ok runs.
    "pass (any status)",
    "tokens (median)",
    "tokens IQR",
    "cost (median)",
    "cost/success",
    "wall s (median)",
    "cache hit",
    "API errors",
    "lines (median)",
    "tool calls (median)",
    "peak input (median)",
)


def _metric(x: float | None) -> str:
    if x is None:
        return "-"
    return f"{x:,.0f}" if x == int(x) else f"{x:,.2f}"


def _fmt(cell: Cell) -> list[str]:
    def money(x):
        return "-" if x is None else f"${x:.4f}"

    def count(x):
        return "-" if x is None else f"{x:,.0f}"

    return [
        str(cell.n),
        str(cell.ok),
        "-" if cell.pass_rate is None else f"{cell.passed}/{cell.verified}",
        "-" if cell.tokens_median is None else f"{cell.tokens_median:,.0f}",
        "-" if cell.tokens_iqr is None else f"{cell.tokens_iqr[0]:,.0f}–{cell.tokens_iqr[1]:,.0f}",
        money(cell.cost_median),
        money(cell.cost_per_success),
        "-" if cell.wall_median is None else f"{cell.wall_median:.0f}",
        "-" if cell.cache_hit is None else f"{cell.cache_hit:.0%}",
        str(cell.api_errors),
        count(cell.lines_median),
        count(cell.tool_calls_median),
        count(cell.peak_input_median),
        *(_metric(v) for v in cell.shown.values()),
    ]


def markdown(cells: Sequence[Cell], by: Sequence[str], show: Sequence[str] = ()) -> str:
    head = [*by, *HEADERS, *(f"{m} (median)" for m in show)]
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for c in cells:
        lines.append("| " + " | ".join([*map(str, c.key), *_fmt(c)]) + " |")
    return "\n".join(lines)


def to_csv(cells: Sequence[Cell], by: Sequence[str], show: Sequence[str] = ()) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(
        [
            *by,
            "n",
            "ok",
            "verified",
            "passed",
            "tokens_median",
            "tokens_q1",
            "tokens_q3",
            "cost_median",
            "cost_total",
            "cost_per_success",
            "wall_median",
            "cache_hit",
            "api_errors",
            "files_median",
            "lines_median",
            "tool_calls_median",
            "peak_input_median",
            *(f"{m}_median" for m in show),
        ]
    )
    for c in cells:
        q1, q3 = c.tokens_iqr or (None, None)
        w.writerow(
            [
                *c.key,
                c.n,
                c.ok,
                c.verified,
                c.passed,
                c.tokens_median,
                q1,
                q3,
                c.cost_median,
                c.cost_total,
                c.cost_per_success,
                c.wall_median,
                c.cache_hit,
                c.api_errors,
                c.files_median,
                c.lines_median,
                c.tool_calls_median,
                c.peak_input_median,
                *c.shown.values(),
            ]
        )
    return buf.getvalue()
