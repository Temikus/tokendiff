"""Paired comparison of two values of one key, e.g. tokens on ref A vs ref B, per cell."""

from __future__ import annotations

import itertools
import math
import random
import statistics
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from tokendiff.report import DEFAULT_BY, GROUP_KEYS, RunCost

METRICS: dict[str, Callable[[RunCost], float | None]] = {
    "tokens": lambda r: r.tokens,
    "cost": lambda r: r.cost,
    "wall": lambda r: r.row["wall_s"],
    "lines": lambda r: r.lines,
    "files": lambda r: r.files,
    "tool_calls": lambda r: r.tool_calls,
    "peak_input": lambda r: r.peak_input,
    "output": lambda r: r.output,
    "requests": lambda r: r.requests,
    "thinking": lambda r: r.reasoning,
    "tool_bytes": lambda r: r.tool_bytes,
    "tool_errors": lambda r: r.tool_errors,
    "score": lambda r: r.row.get("verify_score"),
}
RESAMPLES = 2000
MAX_EXACT_SPLITS = 20_000  # permutation test: list every split up to this many, else sample


@dataclass
class Comparison:
    key: tuple[str, ...]  # values of the `within` keys
    a: list[float]
    b: list[float]
    ratio: float | None  # median(b) / median(a)
    ci: tuple[float, float] | None  # bootstrap 95% interval of the ratio
    delta: float | None  # Cliff's delta: P(b > a) - P(b < a), so +1 means every b beats every a
    geo: float | None = None  # geometric mean(b) / geometric mean(a)
    p: float | None = None  # two-sided permutation test on log values

    @property
    def median_a(self) -> float | None:
        return statistics.median(self.a) if self.a else None

    @property
    def median_b(self) -> float | None:
        return statistics.median(self.b) if self.b else None


def cliffs_delta(a: Sequence[float], b: Sequence[float]) -> float | None:
    if not a or not b:
        return None
    more = sum((y > x) - (y < x) for x in a for y in b)
    return more / (len(a) * len(b))


def bootstrap_ratio(
    a: Sequence[float], b: Sequence[float], n: int = RESAMPLES, seed: int = 0
) -> tuple[float, float] | None:
    """95% percentile interval of median(b)/median(a) under resampling with replacement."""
    if len(a) < 2 or len(b) < 2:
        return None
    rng = random.Random(seed)
    ratios = []
    for _ in range(n):
        ma = statistics.median(rng.choices(a, k=len(a)))
        mb = statistics.median(rng.choices(b, k=len(b)))
        if ma:
            ratios.append(mb / ma)
    if len(ratios) < n // 2:
        return None  # a is mostly zeros; the ratio means nothing
    ratios.sort()
    return ratios[int(0.025 * len(ratios))], ratios[min(int(0.975 * len(ratios)), len(ratios) - 1)]


def paired_bootstrap_ratio(
    pairs: Sequence[tuple[float, float]], n: int = RESAMPLES, seed: int = 0
) -> tuple[float, float] | None:
    """95% percentile interval of median(b)/median(a) resampling matched `(a, b)` blocks."""
    if len(pairs) < 2:
        return None
    rng = random.Random(seed)
    ratios = []
    k = len(pairs)
    for _ in range(n):
        sample = rng.choices(pairs, k=k)
        ma = statistics.median(x for x, _ in sample)
        mb = statistics.median(y for _, y in sample)
        if ma:
            ratios.append(mb / ma)
    if len(ratios) < n // 2:
        return None
    ratios.sort()
    return ratios[int(0.025 * len(ratios))], ratios[min(int(0.975 * len(ratios)), len(ratios) - 1)]


def paired_permutation_p(
    pairs: Sequence[tuple[float, float]], n: int = MAX_EXACT_SPLITS, seed: int = 0
) -> float | None:
    """Two-sided sign-flip permutation test on paired log differences `log(b) - log(a)`."""
    if not pairs or any(x <= 0 or y <= 0 for x, y in pairs):
        return None
    diffs = [math.log(y) - math.log(x) for x, y in pairs]
    k = len(diffs)
    observed = abs(sum(diffs)) - 1e-12
    if (1 << k) <= n:
        hits = sum(
            abs(sum(d if s else -d for d, s in zip(diffs, signs, strict=True))) >= observed
            for signs in itertools.product((False, True), repeat=k)
        )
        return hits / (1 << k)
    rng = random.Random(seed)
    hits = sum(
        abs(sum(d if rng.getrandbits(1) else -d for d in diffs)) >= observed for _ in range(n)
    )
    return (hits + 1) / (n + 1)


def geo_ratio(a: Sequence[float], b: Sequence[float]) -> float | None:
    if not a or not b or min(*a, *b) <= 0:
        return None
    return math.exp(statistics.fmean(map(math.log, b)) - statistics.fmean(map(math.log, a)))


def permutation_p(
    a: Sequence[float], b: Sequence[float], n: int = MAX_EXACT_SPLITS, seed: int = 0
) -> float | None:
    """Share of the ways to split a+b into two groups whose mean logs differ at least as much.

    Every split is tried when there are at most `n`; otherwise `n` random ones.
    """
    if not a or not b or min(*a, *b) <= 0:
        return None
    logs = [math.log(x) for x in (*a, *b)]
    total, k = sum(logs), len(a)
    m = len(logs) - k

    def gap(sa: float) -> float:
        return abs((total - sa) / m - sa / k)

    observed = gap(sum(logs[:k])) - 1e-12  # float noise must not drop the observed split itself
    total_splits = math.comb(len(logs), k)
    if total_splits <= n:
        hits = sum(gap(sum(s)) >= observed for s in itertools.combinations(logs, k))
        return hits / total_splits
    rng = random.Random(seed)
    hits = sum(gap(sum(rng.sample(logs, k))) >= observed for _ in range(n))
    return (hits + 1) / (n + 1)  # counts the observed split, so p is never 0


@dataclass
class PassComparison:
    key: tuple[str, ...]  # values of the `within` keys
    a: tuple[int, int]  # (passed, verified)
    b: tuple[int, int]
    p: float | None  # two-sided Fisher exact test


def fisher_p(pass_a: int, n_a: int, pass_b: int, n_b: int) -> float | None:
    """Two-sided Fisher exact p for pass_a/n_a vs pass_b/n_b: the chance, given the total
    passes, of a split no likelier than the one observed."""
    if not n_a or not n_b:
        return None
    passes, n = pass_a + pass_b, n_a + n_b

    def prob(x: int) -> float:
        return math.comb(n_a, x) * math.comb(n_b, passes - x) / math.comb(n, passes)

    seen = prob(pass_a)
    xs = range(max(0, passes - n_b), min(n_a, passes) + 1)
    return min(1.0, sum(q for x in xs if (q := prob(x)) <= seen * (1 + 1e-9)))


def compare_pass(
    runs: Sequence[RunCost], key: str, a: str, b: str, within: Sequence[str]
) -> list[PassComparison]:
    """Pass rates per `within` cell. Only `ok` runs where verify ran: a run the API cut off
    didn't get the task wrong."""
    counts: dict[tuple, list[int]] = defaultdict(lambda: [0, 0, 0, 0])
    for r in runs:
        side = {a: 0, b: 2}.get(str(r.row[key]))
        if side is None or r.row["status"] != "ok" or r.row["verify_passed"] is None:
            continue
        c = counts[tuple("-" if r.row[k] is None else str(r.row[k]) for k in within)]
        c[side] += bool(r.row["verify_passed"])
        c[side + 1] += 1
    return [
        PassComparison(cell, (pa, na), (pb, nb), fisher_p(pa, na, pb, nb))
        for cell, (pa, na, pb, nb) in sorted(counts.items())
    ]


def within_default(key: str) -> list[str]:
    return [k for k in DEFAULT_BY if k != key]


def _block_value(xs: Sequence[float]) -> float:
    """Collapse multiple runs in one `(cell, repeat)` block (e.g. coarse `--within`)."""
    if len(xs) == 1:
        return xs[0]
    if min(xs) > 0:
        return math.exp(statistics.fmean(map(math.log, xs)))
    return statistics.fmean(xs)


def compare(
    runs: Sequence[RunCost],
    key: str,
    a: str,
    b: str,
    within: Sequence[str],
    metric: str = "tokens",
    *,
    ok_only: bool = True,
    blocked: bool = False,
) -> list[Comparison]:
    """For each `within` cell, compare runs where row[key] == a against those where it's b.

    When `ok_only` is True (default), runs whose status is not `ok` (timeouts, API errors) are
    excluded, matching `compare_pass`. When `blocked` is True, observations are paired by
    `repeat` (for `order: blocked` experiments) using paired bootstrap CIs and sign-flip tests.
    """
    bad = {key, *within} - set(GROUP_KEYS)
    if bad:
        raise ValueError(f"cannot compare by {sorted(bad)}; choose from {GROUP_KEYS}")
    if metric in METRICS:
        value = METRICS[metric]
    elif any(metric in r.metrics for r in runs):
        value = lambda r: r.metrics.get(metric)  # noqa: E731
    else:
        raise ValueError(
            f"unknown metric {metric!r}; choose from {sorted(METRICS)} or a name from the "
            "experiment's `metrics:` (as stored: `name` or `name.key`)"
        )
    sides: dict[tuple, tuple[list[float], list[float]]] = defaultdict(lambda: ([], []))
    blocks: dict[tuple, dict[object, tuple[list[float], list[float]]]] = defaultdict(
        lambda: defaultdict(lambda: ([], []))
    )
    for r in runs:
        if ok_only and r.row.get("status", "ok") != "ok":
            continue
        side = {a: 0, b: 1}.get(str(r.row[key]))
        if side is None or (v := value(r)) is None:
            continue
        cell = tuple("-" if r.row[k] is None else str(r.row[k]) for k in within)
        if blocked:
            blocks[cell][r.row.get("repeat")][side].append(v)
        else:
            sides[cell][side].append(v)

    out = []
    if blocked:
        for cell, by_rep in sorted(blocks.items()):
            pairs = [
                (_block_value(xs), _block_value(ys))
                for _, (xs, ys) in sorted(by_rep.items(), key=lambda kv: str(kv[0]))
                if xs and ys
            ]
            xs, ys = [x for x, _ in pairs], [y for _, y in pairs]
            ma = statistics.median(xs) if xs else None
            mb = statistics.median(ys) if ys else None
            ratio = mb / ma if ma and mb is not None else None
            out.append(
                Comparison(
                    cell,
                    xs,
                    ys,
                    ratio,
                    paired_bootstrap_ratio(pairs),
                    cliffs_delta(xs, ys),
                    geo_ratio(xs, ys),
                    paired_permutation_p(pairs),
                )
            )
        return out

    for cell, (xs, ys) in sorted(sides.items()):
        ma = statistics.median(xs) if xs else None
        mb = statistics.median(ys) if ys else None
        ratio = mb / ma if ma and mb is not None else None
        out.append(
            Comparison(
                cell,
                xs,
                ys,
                ratio,
                bootstrap_ratio(xs, ys),
                cliffs_delta(xs, ys),
                geo_ratio(xs, ys),
                permutation_p(xs, ys),
            )
        )
    return out


def markdown(comps: Sequence[Comparison], within: Sequence[str], a: str, b: str) -> str:
    head = [*within, "n", f"median {a}", f"median {b}", "ratio", "95% CI", "geo ratio", "p"]
    head.append("Cliff's δ")
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for c in comps:
        row = [
            *c.key,
            f"{len(c.a)}/{len(c.b)}",
            _num(c.median_a),
            _num(c.median_b),
            "-" if c.ratio is None else f"{c.ratio:.2f}×",
            "-" if c.ci is None else f"{c.ci[0]:.2f}–{c.ci[1]:.2f}",
            "-" if c.geo is None else f"{c.geo:.2f}×",
            "-" if c.p is None else f"{c.p:.3f}",
            "-" if c.delta is None else f"{c.delta:+.2f}",
        ]
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def pass_markdown(comps: Sequence[PassComparison], within: Sequence[str], a: str, b: str) -> str:
    head = [*within, f"pass {a} (ok runs)", f"pass {b} (ok runs)", "difference", "Fisher p"]
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for c in comps:
        (pa, na), (pb, nb) = c.a, c.b
        diff = "-" if not na or not nb else f"{pb / nb - pa / na:+.0%}"
        row = [*c.key, f"{pa}/{na}", f"{pb}/{nb}", diff, "-" if c.p is None else f"{c.p:.3f}"]
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def _num(x: float | None) -> str:
    if x is None:
        return "-"
    return f"{x:,.0f}" if x == int(x) or x >= 100 else f"{x:.4g}"
