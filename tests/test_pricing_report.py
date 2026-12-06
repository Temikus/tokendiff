from pathlib import Path

import pytest

from tokendiff.pricing import Price, PriceTable
from tokendiff.report import (
    RunCost,
    aggregate,
    discrepancies,
    markdown,
    mixed_versions,
    normalise_version,
    price_runs,
    to_csv,
)
from tokendiff.store import RunRecord, Store
from tokendiff.usage import ParsedRun, Usage

PRICES_DIR = Path(__file__).parents[1] / "prices"


def test_snapshot_has_tiered_cache_prices():
    t = PriceTable.load(PRICES_DIR)
    p = t.lookup("anthropic/claude-sonnet-5-5")
    assert p is not None and p.cache_write_1h > p.cache_write_5m > p.input > p.cache_read


def test_cost_buckets_and_fallbacks():
    p = Price(input=1, output=10, cache_read=0.1, cache_write_5m=1.25, cache_write_1h=2)
    u = Usage(
        input_uncached=1, cache_read=10, cache_write_5m=4, cache_write_1h=1, output=1, reasoning=1
    )
    assert p.cost(u) == pytest.approx(1 + 1 + 5 + 2 + 10)
    bare = Price(input=1, output=10)
    assert bare.cost(u) == pytest.approx(1 + 10 + 4 + 1 + 10)


def test_overrides_aliases_and_missing(tmp_path: Path):
    (tmp_path / "overrides.yaml").write_text(
        "prices:\n  acme/m1: {input: 1.0, output: 2.0}\naliases:\n  m1-2026: acme/m1\n"
    )
    t = PriceTable.load(tmp_path)
    assert t.lookup("m1-2026") == Price(1.0, 2.0)
    assert t.cost({"acme/m1": Usage(output=1)}) == (2.0, [])
    assert t.cost({"acme/m1": Usage(output=1), "nope": Usage(output=1)}) == (None, ["nope"])


def _save(
    store: Store,
    run_id: str,
    harness: str,
    out: int,
    passed,
    reported=None,
    status="ok",
    version="1",
    lines=None,
):
    rec = RunRecord(
        run_id=run_id,
        experiment="e",
        repo="r",
        ref="main",
        sha="s",
        harness=harness,
        harness_version=version,
        model="acme/m1",
        profile="p",
        profile_hash="h",
        repeat=0,
        started_at="t",
        run_dir="d",
        status=status,
        wall_s=10.0,
        verify_passed=passed,
        reported_cost_usd=reported,
        insertions=lines,
        deletions=0 if lines is not None else None,
    )
    parsed = ParsedRun(reported_cost_usd=reported)
    parsed.add("acme/m1-2026-01-01", Usage(output=out))
    parsed.call("read", out // 100)
    rec.take(parsed)
    rec.metrics = {"ccn.avg": out / 100, "loc": 1} if lines else {}
    store.save(rec, parsed)


def test_aggregate_and_render(tmp_path: Path):
    store = Store(tmp_path / "r.db")
    prices = PriceTable(
        {"acme/m1": Price(input=0, output=0.001)}, aliases={"acme/m1-2026-01-01": "acme/m1"}
    )
    _save(store, "a", "h1", 100, True, reported=0.1, lines=4)
    _save(store, "b", "h1", 300, False, reported=0.2, lines=10)  # computed 0.3: 50% off
    _save(store, "c", "h1", 200, None, status="timeout")  # no diff recorded
    _save(store, "d", "h2", 50, True, version="2")
    _save(store, "e", "h1", 0, None, status="infra_error")  # waiting to re-run

    runs = price_runs(store, prices)
    assert "e" not in {r.run_id for r in runs}
    assert [r.run_id for r in discrepancies(runs)] == ["b"]

    cells = {c.key: c for c in aggregate(runs, by=["harness"])}
    h1 = cells[("h1",)]
    assert (h1.n, h1.ok, h1.verified, h1.passed) == (3, 2, 2, 1)
    assert h1.tokens_median == 200
    assert h1.cost_total == pytest.approx(0.6)
    assert h1.cost_per_success == pytest.approx(0.6)
    assert cells[("h2",)].tokens_iqr is None
    # Medians skip runs that never recorded a value.
    assert (h1.lines_median, h1.files_median, h1.tool_calls_median) == (7, None, 2)
    assert (h1.peak_input_median, cells[("h2",)].lines_median) == (0, None)

    md = markdown(list(cells.values()), ["harness"])
    assert "| h1 | 3 | 2 | 1/2 | 200 |" in md
    assert md.splitlines()[2].endswith("| 7 | 2 | 0 |")
    assert "| h2 | 1 | 1 | 1/1 | 50 |" in md and md.splitlines()[3].endswith("| - | 0 | 0 |")
    csv = to_csv(list(cells.values()), ["harness"]).splitlines()
    assert csv[0].startswith("harness,n,ok") and csv[0].endswith(",peak_input_median")

    # --show adds the experiment's own metrics, as medians over the runs that have them.
    show = ["ccn.avg", "loc", "nope"]
    cells = {c.key: c for c in aggregate(runs, by=["harness"], show=show)}
    assert cells[("h1",)].shown == {"ccn.avg": 2, "loc": 1, "nope": None}
    assert cells[("h2",)].shown == {"ccn.avg": None, "loc": None, "nope": None}
    md = markdown(list(cells.values()), ["harness"], show)
    assert md.splitlines()[0].endswith("| ccn.avg (median) | loc (median) | nope (median) |")
    assert md.splitlines()[2].endswith("| 2 | 1 | - |")
    csv = to_csv(list(cells.values()), ["harness"], show).splitlines()
    assert csv[0].endswith(",ccn.avg_median,loc_median,nope_median")
    assert csv[1].endswith(",2.0,1.0,")

    # The served model and harness version are group keys too.
    by_version = {c.key for c in aggregate(runs, by=["harness", "harness_version"])}
    assert by_version == {("h1", "1"), ("h2", "2")}
    served = {c.key for c in aggregate(runs, by=["model", "model_served"])}
    assert served == {("acme/m1", "acme/m1-2026-01-01")}

    with pytest.raises(ValueError):
        aggregate(runs, by=["colour"])


def test_cache_hit_rate_and_cache_grouping(tmp_path: Path):
    store = Store(tmp_path / "r.db")
    for run_id, cache, usage in [
        ("a", "default", Usage(input_uncached=100, cache_read=300, output=1)),
        ("b", "default", Usage(input_uncached=100, cache_write_5m=100, output=1)),
        ("c", "off", Usage(input_uncached=400, output=1)),
    ]:
        rec = RunRecord(
            run_id=run_id,
            experiment="e",
            repo="r",
            ref="main",
            sha="s",
            harness="h",
            harness_version="1",
            model="acme/m1",
            profile="p",
            profile_hash="h",
            repeat=0,
            started_at="t",
            run_dir="d",
            status="ok",
            cache=cache,
            preflight="no-docs" if cache == "off" else "none",
        )
        parsed = ParsedRun()
        parsed.add("acme/m1", usage)
        store.save(rec, parsed)

    runs = price_runs(store, PriceTable({"acme/m1": Price(input=0, output=0)}))
    cells = {c.key: c for c in aggregate(runs, by=["cache"])}
    assert cells[("default",)].cache_hit == pytest.approx(300 / 600)
    assert cells[("off",)].cache_hit == 0
    assert "| default |" in markdown(list(cells.values()), ["cache"])
    assert "50%" in markdown(list(cells.values()), ["cache"])
    assert {c.key for c in aggregate(runs, by=["preflight"])} == {("none",), ("no-docs",)}


def test_mixed_versions_are_reported():
    def run(profile_hash="a", preflight_hash="p", sha="s1", version="1"):
        row = {"experiment": "e", "repo": "r", "ref": "HEAD", "sha": sha}
        row |= {"harness": "pi", "harness_version": version}
        row |= {"profile": "terse", "profile_hash": profile_hash}
        row |= {"preflight": "strip", "preflight_hash": preflight_hash}
        return RunCost("x", row, 0, 0.0, [])

    by = ["harness", "profile", "preflight", "ref"]
    assert mixed_versions([run(), run()], by) == []
    assert mixed_versions([run(), run(profile_hash="b")], by) == [
        "profile 'terse' in e changed between runs; 2 versions share a cell"
    ]
    moved = [run(), run(sha="s2"), run(sha="s3")]
    assert mixed_versions(moved, by) == [
        "ref r@HEAD in e pointed at 3 commits; add `sha` to --by to split them"
    ]
    assert mixed_versions([run(), run(version="2")], by) == [
        "harness pi in e ran as 2 versions; add `harness_version` to --by to split them"
    ]
    # Nothing to note when the report already splits them, or doesn't group by that key.
    assert mixed_versions(moved, [*by, "sha"]) == []
    assert mixed_versions([run(), run(version="2")], [*by, "harness_version"]) == []
    assert mixed_versions([run(), run(profile_hash="b")], ["harness"]) == []


@pytest.mark.parametrize(
    ("printed", "version"),
    [
        ("2.2.5", "2.2.5"),
        ("v2.2.5", "2.2.5"),
        ("opencode v2.2.5", "2.2.5"),
        ("2.1.312 (Claude Code)", "2.1.312"),
        ("V1.2.3.4", "1.2.3.4"),
        ("codex-cli 0.130.0", "0.130.0"),
        ("2.0.0-beta.1", "2.0.0-beta.1"),  # a pre-release is a different version
        ("  1.18.32\n", "1.18.32"),
        ("nightly", "nightly"),  # nothing that looks like a version: kept as printed
        ("", ""),
    ],
)
def test_normalise_version(printed, version):
    assert normalise_version(printed) == version


def test_spellings_of_one_version_share_a_cell(tmp_path: Path):
    store = Store(tmp_path / "r.db")
    _save(store, "a", "opencode", 100, True, version="opencode v2.2.5")
    _save(store, "b", "opencode", 100, True, version="2.2.5")
    runs = price_runs(store, PriceTable({}))
    assert {c.key for c in aggregate(runs, by=["harness", "harness_version"])} == {
        ("opencode", "2.2.5")
    }
    assert mixed_versions(runs, ["harness"]) == []


def test_iqr_stays_within_observed_values():
    from tokendiff.report import _iqr

    assert _iqr([1000, 24000]) == (6750, 18250)
    lo, hi = _iqr([10, 20, 30, 40, 1000])
    assert 10 <= lo <= hi <= 1000


def test_cold_start_pricing_rebills_req0_cache_read(tmp_path: Path):
    store = Store(tmp_path / "r.db")
    prices = PriceTable(
        {"acme/m1": Price(input=1.0, output=5.0, cache_read=0.1, cache_write_5m=1.25)}
    )
    rec = RunRecord(
        run_id="r1",
        experiment="e",
        repo="r",
        ref="main",
        sha="s",
        harness="claude-code",
        harness_version="1",
        model="acme/m1",
        profile="p",
        profile_hash="h",
        repeat=0,
        started_at="t",
        run_dir="d",
        status="ok",
    )
    parsed = ParsedRun()
    parsed.add("acme/m1", Usage(cache_read=100, cache_write_5m=20, output=1))
    parsed.add("acme/m1", Usage(cache_read=120, output=1))
    rec.take(parsed)
    store.save(rec, parsed)

    [warm] = price_runs(store, prices, "e", cold_start=False)
    [cold] = price_runs(store, prices, "e", cold_start=True)
    # Warm: 220*0.1 + 20*1.25 + 2*5 = 57.0. Cold adds 100*(1.25 - 0.1) = +115.0 -> 172.0.
    assert warm.cost == pytest.approx(57.0)
    assert cold.cost == pytest.approx(172.0)
    assert warm.cache_read == 220 and cold.cache_read == 120
