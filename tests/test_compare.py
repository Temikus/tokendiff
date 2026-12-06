from pathlib import Path

import pytest
from typer.testing import CliRunner

from tokendiff import cli
from tokendiff.compare import (
    bootstrap_ratio,
    cliffs_delta,
    compare,
    compare_pass,
    fisher_p,
    geo_ratio,
    markdown,
    pass_markdown,
    permutation_p,
    within_default,
)
from tokendiff.report import RunCost


def run(ref, tokens, harness="pi", cost=None, lines=None, metrics=None):
    row = {"ref": ref, "harness": harness, "wall_s": tokens / 10}
    return RunCost("x", row, tokens, cost, [], lines=lines, metrics=metrics or {})


A = [100, 110, 120, 130, 140]
B = [150, 160, 170, 180, 190]


def test_compare_per_cell():
    runs = [run("simple", t) for t in A] + [run("complex", t) for t in B]
    runs += [run("simple", 50, "codex"), run("complex", 100, "codex")]
    runs += [run("other", 999)]  # neither side
    [codex, pi] = compare(runs, "ref", "simple", "complex", within=["harness"])

    assert (pi.key, pi.median_a, pi.median_b) == (("pi",), 120, 170)
    assert (pi.ratio, pi.delta) == (170 / 120, 1)
    lo, hi = pi.ci
    assert lo <= pi.ratio <= hi and lo > 1  # every complex run beats every simple one
    # One run a side: a ratio but no interval.
    assert (codex.key, codex.ratio, codex.ci, codex.delta) == (("codex",), 2, None, 1)

    md = markdown([codex, pi], ["harness"], "simple", "complex")
    assert "| pi | 5/5 | 120 | 170 | 1.42× |" in md and md.splitlines()[-1].endswith("| +1.00 |")
    assert "| codex | 1/1 | 50 | 100 | 2.00× | - | 2.00× | 1.000 | +1.00 |" in md
    # Every complex run beats every simple one: only 1 split in C(10, 5) is as extreme a side.
    assert (round(pi.geo, 3), pi.p) == (1.422, 2 / 252)


def test_identical_sides_and_missing_values():
    runs = [run("a", t, cost=None) for t in A] + [run("b", t, cost=None) for t in A]
    [c] = compare(runs, "ref", "a", "b", within=[])
    assert (c.ratio, c.delta) == (1, 0)
    lo, hi = c.ci
    assert lo <= 1 <= hi
    # Runs without the metric are left out, so an unpriced run can't poison a cost comparison.
    assert compare(runs, "ref", "a", "b", within=[], metric="cost") == []
    [c] = compare(runs, "ref", "a", "b", within=[], metric="wall")
    assert c.median_a == 12

    with pytest.raises(ValueError, match="unknown metric"):
        compare(runs, "ref", "a", "b", [], metric="vibes")

    # Thinking tokens and bytes of tool output read, from usage and the runs row.
    runs = [
        RunCost("x", {"ref": "a"}, 1, None, [], reasoning=100, tool_bytes=2000),
        RunCost("y", {"ref": "b"}, 1, None, [], reasoning=150, tool_bytes=5000),
    ]
    [c] = compare(runs, "ref", "a", "b", [], metric="thinking")
    assert (c.median_a, c.median_b) == (100, 150)
    [c] = compare(runs, "ref", "a", "b", [], metric="tool_bytes")
    assert c.ratio == 2.5

    # A name from the experiment's `metrics:` works too; runs without it are left out.
    runs = [run("a", 1, metrics={"ccn.avg": 2}), run("b", 1, metrics={"ccn.avg": 5}), run("b", 1)]
    [c] = compare(runs, "ref", "a", "b", [], metric="ccn.avg")
    assert (c.median_a, c.median_b, c.ratio) == (2, 5, 2.5)
    with pytest.raises(ValueError, match="cannot compare by"):
        compare(runs, "colour", "a", "b", [])


def test_statistics():
    assert cliffs_delta([1, 2, 3], [4, 5, 6]) == 1
    assert cliffs_delta([4, 5, 6], [1, 2, 3]) == -1
    assert cliffs_delta([1, 2, 3], [1, 2, 3]) == 0
    assert cliffs_delta([], [1]) is None
    assert bootstrap_ratio([1], [2]) is None
    assert bootstrap_ratio([0, 0, 0], [1, 2, 3]) is None  # dividing by a median of zero
    lo, hi = bootstrap_ratio([10, 10, 10], [20, 20, 20])
    assert (lo, hi) == (2, 2)
    assert bootstrap_ratio(A, B, seed=1) == bootstrap_ratio(A, B, seed=1)  # deterministic

    assert round(geo_ratio([1, 2, 3], [4, 5, 6]), 6) == round(20 ** (1 / 3), 6)  # (120/6)^(1/3)
    assert geo_ratio([0, 1], [1, 2]) is None  # log of zero
    # C(6, 3) = 20 splits; the observed one and its mirror are the only ones as extreme.
    assert permutation_p([1, 2, 3], [4, 5, 6]) == 2 / 20
    assert permutation_p([5, 5], [5, 5]) == 1
    assert permutation_p([0, 1], [1, 2]) is None
    assert permutation_p([1], []) is None
    # Too many splits to list: sampled, deterministic, and still tiny for separated sides.
    big_a, big_b = list(range(1, 21)), list(range(101, 121))
    p = permutation_p(big_a, big_b)
    assert p == permutation_p(big_a, big_b) and 0 < p < 0.001


def test_fisher_p():
    # Margins 3 and 3 of 6: P(3 passes on side a) = C(3,3)C(3,0)/C(6,3) = 1/20, and the mirror.
    assert fisher_p(3, 3, 0, 3) == pytest.approx(2 / 20)
    assert fisher_p(5, 5, 5, 5) == 1
    assert fisher_p(9, 10, 8, 10) == 1
    assert fisher_p(1, 1, 0, 0) is None


def test_compare_pass_counts_verified_ok_runs():
    def r(ref, passed, status="ok", harness="pi"):
        row = {"ref": ref, "harness": harness, "status": status, "verify_passed": passed}
        return RunCost("x", row, 1, None, [])

    runs = [r("a", True)] * 3 + [r("b", False)] * 3
    runs += [r("b", None), r("b", False, status="error"), r("other", False)]  # left out
    runs += [r("a", True, harness="codex")]
    [codex, pi] = compare_pass(runs, "ref", "a", "b", within=["harness"])
    assert (pi.key, pi.a, pi.b, pi.p) == (("pi",), (3, 3), (0, 3), pytest.approx(0.1))
    assert (codex.a, codex.b, codex.p) == ((1, 1), (0, 0), None)
    table = pass_markdown([pi], ["harness"], "a", "b")
    assert "| pi | 3/3 | 0/3 | -100% | 0.100 |" in table


def test_score_metric():
    runs = [
        RunCost("x", {"ref": "a", "verify_score": 1.0}, 1, None, []),
        RunCost("y", {"ref": "b", "verify_score": 68 / 75}, 1, None, []),
        RunCost("z", {"ref": "b", "verify_score": None}, 1, None, []),
    ]
    [c] = compare(runs, "ref", "a", "b", [], metric="score")
    assert (c.a, c.b) == ([1.0], [68 / 75])

    runs = [RunCost("x", {"ref": "a"}, 1, None, [], tool_errors=0)]
    runs += [RunCost("y", {"ref": "b"}, 1, None, [], tool_errors=13)]
    [c] = compare(runs, "ref", "a", "b", [], metric="tool_errors")
    assert (c.a, c.b) == ([0], [13])


def test_within_default_drops_the_compared_key():
    assert "ref" not in within_default("ref") and "harness" in within_default("ref")


def test_cli_compare(tmp_path: Path, monkeypatch):
    from tokendiff.store import RunRecord, Store
    from tokendiff.usage import ParsedRun, Usage

    store = Store(tmp_path / "r.db")
    for i, (ref, out) in enumerate([("s", 100), ("s", 120), ("c", 150), ("c", 180)]):
        rec = RunRecord(
            run_id=str(i),
            experiment="e",
            repo="r",
            ref=ref,
            sha=ref,
            harness="pi",
            harness_version="1",
            model="acme/m",
            profile="p",
            profile_hash="h",
            repeat=i,
            started_at="t",
            run_dir="d",
            status="ok",
        )
        parsed = ParsedRun()
        parsed.add("acme/m", Usage(output=out))
        store.save(rec, parsed)
    args = ["compare", "ref", "s", "c", "--db", str(tmp_path / "r.db"), "--within", "harness"]
    result = CliRunner().invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    assert result.output.startswith("tokens: ref=c relative to ref=s\n")
    assert "| pi | 2/2 | 110 | 165 | 1.50× |" in result.output
    assert "fewer than 5 runs" in result.output
    result = CliRunner().invoke(cli.app, [*args, "--metric", "pass"])
    assert result.exit_code == 0, result.output
    assert result.output.startswith("pass: ref=c relative to ref=s\n")
    result = CliRunner().invoke(cli.app, [*args, "--metric", "vibes"])
    assert result.exit_code == 1 and "unknown metric" in result.output


def test_compare_ok_only_and_blocked():
    def r(ref, tokens, repeat=0, status="ok"):
        return RunCost(
            "x", {"ref": ref, "harness": "pi", "repeat": repeat, "status": status}, tokens, None, []
        )

    # Error runs are excluded by default, included with ok_only=False.
    runs = [r("a", 100, 0), r("a", 100, 1), r("b", 200, 0), r("b", 10, 1, status="error")]
    [ok_c] = compare(runs, "ref", "a", "b", ["harness"])
    [all_c] = compare(runs, "ref", "a", "b", ["harness"], ok_only=False)
    assert ok_c.b == [200] and all_c.b == [200, 10]

    # Strong block drift where b is consistently 1.2x a within each repeat block.
    drifting = []
    for rep, base in enumerate([50, 100, 200, 400, 800, 1600]):
        drifting.append(r("a", base, repeat=rep))
        drifting.append(r("b", base * 1.2, repeat=rep))
    [unpaired] = compare(drifting, "ref", "a", "b", ["harness"], blocked=False)
    [paired] = compare(drifting, "ref", "a", "b", ["harness"], blocked=True)
    assert paired.geo == pytest.approx(1.2)
    assert paired.p < 0.05 < unpaired.p  # pairing recovers signal hidden by block drift
