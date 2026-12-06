from pathlib import Path

import pytest

from tokendiff.adapters.base import Adapter
from tokendiff.config import Experiment, Preflight, Target
from tokendiff.matrix import expand
from tokendiff.refs import mirror
from tokendiff.store import RunRecord, Store
from tokendiff.usage import ParsedRun, Usage


class FakeAdapter(Adapter):
    """Stands in for an external harness binary; only `supports` and `version` matter here."""

    def __init__(
        self, name: str, providers: set[str], cache_modes: frozenset = frozenset(), pin=False
    ):
        self.name, self.providers, self.cache_modes = name, frozenset(providers), cache_modes
        self.binary = name
        self.can_pin_upstream = pin

    def cache_env(self, mode):
        if mode == "default":
            return {}
        return {"CACHE": mode} if mode in self.cache_modes else None

    def version(self) -> str:
        return "1.0"

    def config_dir(self, home):  # pragma: no cover
        return home

    def install_profile(self, inv):  # pragma: no cover
        pass

    def command(self, inv):  # pragma: no cover
        return []

    def parse(self, events, model):  # pragma: no cover
        return ParsedRun()


ADAPTERS = {
    "claude-code": FakeAdapter("claude-code", {"anthropic"}, frozenset({"off", "long"})),
    "codex": FakeAdapter("codex", {"openai"}),
}


def make_exp(repo: Path, task: Path = Path("t.md"), **kw) -> Experiment:
    defaults = {
        "harnesses": ["claude-code", "codex"],
        "models": ["anthropic/claude-sonnet-5-5", "openai/gpt-5"],
        "profiles": ["baseline", "skills"],
        "repeats": 2,
    }
    defaults["targets"] = [Target(repo=str(repo), refs=["main", "v1"])]
    defaults["local"] = "container" not in kw
    return Experiment(name="e", task=task, **defaults | kw)


@pytest.fixture
def profiles_dir(tmp_path: Path, monkeypatch) -> Path:
    """Also puts the cwd in tmp_path with a `t.md` task, since task paths are cwd-relative."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "t.md").write_text("go")
    d = tmp_path / "profiles"
    (d / "skills/skills/foo").mkdir(parents=True)
    (d / "skills/skills/foo/SKILL.md").write_text("---\nname: foo\n---\nhi")
    return d


def test_expand_counts_drops_and_ids(toy_repo: Path, tmp_path: Path, profiles_dir: Path):
    m = lambda r: mirror(r, cache=tmp_path / "cache")  # noqa: E731
    plan = expand(make_exp(toy_repo), ADAPTERS, profiles_dir, mirror_fn=m)

    # 2 supported (harness, model) pairs x 2 refs x 2 profiles x 2 repeats
    assert len(plan.specs) == 16
    assert {(d.harness, d.model) for d in plan.dropped} == {
        ("claude-code", "openai/gpt-5"),
        ("codex", "anthropic/claude-sonnet-5-5"),
    }
    assert len({s.run_id for s in plan.specs}) == 16
    assert {s.profile.name: s.profile.hash for s in plan.specs}["baseline"] == "baseline"

    again = expand(make_exp(toy_repo), ADAPTERS, profiles_dir, mirror_fn=m)
    assert [s.run_id for s in again.specs] == [s.run_id for s in plan.specs]
    reseeded = expand(make_exp(toy_repo, seed=1), ADAPTERS, profiles_dir, mirror_fn=m)
    assert [s.run_id for s in reseeded.specs] != [s.run_id for s in plan.specs]


def test_blocked_order_runs_every_cell_once_per_block(
    toy_repo: Path, tmp_path: Path, profiles_dir: Path
):
    m = lambda r: mirror(r, cache=tmp_path / "cache")  # noqa: E731
    shuffled = expand(make_exp(toy_repo, repeats=3), ADAPTERS, profiles_dir, mirror_fn=m)
    plan = expand(make_exp(toy_repo, repeats=3, order="blocked"), ADAPTERS, profiles_dir, m)
    assert {s.run_id for s in plan.specs} == {s.run_id for s in shuffled.specs}

    def cell(s):
        return (s.harness, s.model, s.ref, s.profile.name)

    blocks = [plan.specs[i : i + 8] for i in range(0, 24, 8)]
    assert [{s.repeat for s in b} for b in blocks] == [{0}, {1}, {2}]
    assert all(len({cell(s) for s in b}) == 8 for b in blocks)
    assert len({tuple(cell(s) for s in b) for b in blocks}) > 1  # each block is shuffled


def test_profile_change_changes_run_id(toy_repo: Path, tmp_path: Path, profiles_dir: Path):
    m = lambda r: mirror(r, cache=tmp_path / "cache")  # noqa: E731
    before = {s.run_id for s in expand(make_exp(toy_repo), ADAPTERS, profiles_dir, m).specs}
    (profiles_dir / "skills/system.md").write_text("be terse")
    after = {s.run_id for s in expand(make_exp(toy_repo), ADAPTERS, profiles_dir, m).specs}
    # Only the 8 `skills` runs change.
    assert len(before & after) == 8


def test_specs_that_differ_only_in_name_are_refused(
    toy_repo: Path, tmp_path: Path, profiles_dir: Path
):
    m = lambda r: mirror(r, cache=tmp_path / "cache")  # noqa: E731
    (tmp_path / "copy.md").write_text("go")  # t.md's content under another name
    same_task = make_exp(toy_repo, task=None, tasks=["t.md", "copy.md"])
    with pytest.raises(ValueError, match="planned twice: task t at main.*task copy at main"):
        expand(same_task, ADAPTERS, profiles_dir, m)
    two_noops = make_exp(toy_repo, preflight={"none": Preflight(), "noop": Preflight()})
    with pytest.raises(ValueError, match="preflight none.*preflight noop"):
        expand(two_noops, ADAPTERS, profiles_dir, m)


def test_task_dimension(toy_repo: Path, tmp_path: Path, profiles_dir: Path):
    m = lambda r: mirror(r, cache=tmp_path / "cache")  # noqa: E731
    ids = lambda plan: {s.run_id for s in plan.specs}  # noqa: E731
    one = expand(make_exp(toy_repo), ADAPTERS, profiles_dir, m)
    assert {s.task.name for s in one.specs} == {"t"}

    (tmp_path / "u.md").write_text('---\nverify: "true"\n---\ndo u')
    two = expand(make_exp(toy_repo, task=None, tasks=["t.md", "u.md"]), ADAPTERS, profiles_dir, m)
    assert len(two.specs) == 2 * len(one.specs)
    # The single-task form is the same as a one-item list.
    assert {s.run_id for s in two.specs if s.task.name == "t"} == ids(one)
    assert {s.task.verify for s in two.specs} == {None, "true"}

    # Editing a task's file re-runs it, like editing a profile does.
    (tmp_path / "t.md").write_text("go, but differently")
    assert ids(expand(make_exp(toy_repo), ADAPTERS, profiles_dir, m)).isdisjoint(ids(one))

    # A target's own tasks replace the experiment's for that repo.
    exp = make_exp(toy_repo, task=None, tasks=["t.md"])
    exp.targets[0].tasks = [Path("u.md")]
    assert {s.task.name for s in expand(exp, ADAPTERS, profiles_dir, m).specs} == {"u"}

    two.filter(["task=u"])
    assert {s.task.name for s in two.specs} == {"u"}

    # Two task files with the same stem would be indistinguishable in reports.
    (tmp_path / "other").mkdir()
    (tmp_path / "other/t.md").write_text("another t")
    clash = make_exp(toy_repo, task=None, tasks=["t.md", "other/t.md"])
    with pytest.raises(ValueError, match="share a name"):
        expand(clash, ADAPTERS, profiles_dir, m)


def test_metrics_config(toy_repo: Path, tmp_path: Path, profiles_dir: Path):
    from tokendiff.config import Metric

    m = lambda r: mirror(r, cache=tmp_path / "cache")  # noqa: E731
    metrics = {"loc": "git ls-files | wc -l", "ccn": {"run": "lizard", "scope": "touched"}}
    exp = make_exp(toy_repo, metrics=metrics)
    assert exp.metrics == {
        "loc": Metric(run="git ls-files | wc -l"),
        "ccn": Metric(run="lizard", scope="touched"),
    }
    # A measurement of the code, not an input to the agent: run IDs don't change.
    plain = {s.run_id for s in expand(make_exp(toy_repo), ADAPTERS, profiles_dir, m).specs}
    plan = expand(exp, ADAPTERS, profiles_dir, m)
    assert {s.run_id for s in plan.specs} == plain
    assert all(s.metrics == exp.metrics for s in plan.specs)
    with pytest.raises(ValueError, match="letters, digits"):
        make_exp(toy_repo, metrics={"ccn.avg": "lizard"})
    with pytest.raises(ValueError):
        make_exp(toy_repo, metrics={"x": {"run": "lizard", "scope": "everything"}})


def test_experiment_needs_a_task(toy_repo: Path):
    with pytest.raises(ValueError, match="no task"):
        make_exp(toy_repo, task=None)
    with pytest.raises(ValueError, match="not both"):
        make_exp(toy_repo, tasks=["t.md"])
    # ...unless every target brings its own.
    exp = make_exp(toy_repo, task=None, targets=[Target(repo=str(toy_repo), tasks=[Path("x.md")])])
    assert exp.tasks == []


def test_targets_on_one_repo_keep_their_own_refs_and_tasks(
    toy_repo: Path, tmp_path: Path, profiles_dir: Path
):
    (tmp_path / "u.md").write_text("go too")
    targets = [
        Target(repo=str(toy_repo), refs=["main"], tasks=[Path("t.md")]),
        Target(repo=str(toy_repo), refs=["v1"], tasks=[Path("u.md")]),
    ]
    exp = make_exp(
        toy_repo,
        task=None,
        targets=targets,
        harnesses=["claude-code"],
        models=["anthropic/claude-sonnet-5-5"],
        profiles=["baseline"],
        repeats=1,
    )
    plan = expand(exp, ADAPTERS, profiles_dir, lambda r: mirror(r, tmp_path / "c"))
    assert sorted((s.ref, s.task.name) for s in plan.specs) == [("main", "t"), ("v1", "u")]
    assert [r.label for r in plan.refs[str(toy_repo)]] == ["main", "v1"]


def test_filter(toy_repo: Path, tmp_path: Path, profiles_dir: Path):
    plan = expand(make_exp(toy_repo), ADAPTERS, profiles_dir, lambda r: mirror(r, tmp_path / "c"))
    plan.filter(["profile=skills", "harness=codex", "repeat=1"])
    assert len(plan.specs) == 2  # one per ref
    assert {(s.profile.name, s.harness, s.repeat) for s in plan.specs} == {("skills", "codex", 1)}
    with pytest.raises(ValueError, match="cannot filter on 'nope'"):
        plan.filter(["nope=1"])


def test_unknown_harness(toy_repo: Path, profiles_dir: Path):
    exp = make_exp(toy_repo)
    exp.harnesses.append("nope")
    with pytest.raises(ValueError, match="nope"):
        expand(exp, ADAPTERS, profiles_dir, mirror_fn=lambda r: Path())


def test_store_roundtrip(tmp_path: Path):
    s = Store(tmp_path / "r.db")
    rec = RunRecord(
        run_id="a",
        experiment="e",
        repo="r",
        ref="main",
        sha="x",
        harness="h",
        harness_version="1",
        model="m",
        profile="p",
        profile_hash="ph",
        repeat=0,
        started_at="t",
        run_dir="d",
        status="ok",
        verify_passed=True,
        verify_score=0.75,
    )
    parsed = ParsedRun()
    parsed.add("m", Usage(input_uncached=1, output=2))
    parsed.add("m", Usage(cache_read=3))
    parsed.add("haiku", Usage(output=5))
    parsed.call("read")
    parsed.call("read")
    parsed.call("bash")
    parsed.fail("bash")
    parsed.fail("write")  # a tool can fail without a counted call
    rec.take(parsed)
    s.save(rec, parsed)
    s.save(rec, parsed)  # re-saving replaces, no duplicate rows

    assert s.completed() == {"a"}
    assert s.usage("a") == {"m": Usage(1, 3, 0, 0, 2, 0), "haiku": Usage(output=5)}
    assert s.tools("a") == {"read": 2, "bash": 1, "write": 0}
    assert s.tool_errors("a") == {"bash": 1, "write": 1}
    assert s.metrics("a") == {}
    s.set_metrics("a", {"ccn.avg": 3.5, "loc": 120})
    assert s.metrics("a") == {"ccn.avg": 3.5, "loc": 120.0}
    rec.metrics = {"loc": 7}
    s.save(rec, parsed)  # saving with metrics replaces them
    assert s.metrics("a") == {"loc": 7.0}
    rec.metrics = None
    s.save(rec, parsed)  # saving without (e.g. reparse) leaves them alone
    assert s.metrics("a") == {"loc": 7.0}
    assert "metrics" not in s.runs("e")[0].keys()  # noqa: SIM118 - sqlite3.Row
    assert s.runs("e")[0]["tool_calls"] == 3
    assert s.runs("e")[0]["peak_input"] == 3  # the largest single add(), not the sum
    assert s.runs("e")[0]["requests"] == 3
    assert s.runs("e")[0]["verify_passed"] == 1
    assert s.runs("e")[0]["verify_score"] == 0.75
    assert s.runs("e")[0]["tool_errors"] == 2


def test_harness_config_scopes_run_ids(toy_repo: Path, tmp_path: Path, profiles_dir: Path):
    m = lambda r: mirror(r, cache=tmp_path / "cache")  # noqa: E731
    hc = tmp_path / "harness-config"

    def ids():
        plan = expand(make_exp(toy_repo), ADAPTERS, profiles_dir, m, harness_config_dir=hc)
        return {s.run_id: s for s in plan.specs}

    before = ids()
    assert all(s.harness_config is None for s in before.values())
    (hc / "codex").mkdir(parents=True)
    (hc / "codex/config.toml").write_text("x = 1")
    after = ids()

    # Only codex runs change ID; claude-code runs and the baseline profile hash are untouched.
    changed = {s.harness for i, s in after.items() if i not in before}
    assert changed == {"codex"}
    assert {s.harness_config for s in after.values() if s.harness == "codex"} == {hc / "codex"}
    assert {s.profile.hash for s in after.values() if s.profile.name == "baseline"} == {"baseline"}


def test_expand_hashes_harness_config_once_per_harness(
    toy_repo: Path, tmp_path: Path, profiles_dir: Path, monkeypatch
):
    from tokendiff import matrix

    m = lambda r: mirror(r, cache=tmp_path / "cache")  # noqa: E731
    hc = tmp_path / "harness-config"
    (hc / "codex").mkdir(parents=True)
    (hc / "codex/config.toml").write_text("x = 1")
    calls = []
    real_hash = matrix.dir_hash

    def tracked(root):
        calls.append(root)
        return real_hash(root)

    monkeypatch.setattr(matrix, "dir_hash", tracked)
    plan = expand(make_exp(toy_repo, repeats=4), ADAPTERS, profiles_dir, m, harness_config_dir=hc)
    assert len(plan.specs) == 32
    assert calls == [hc / "codex"]


def test_empty_baseline_dir_hashes_like_missing(tmp_path: Path):
    from tokendiff.config import load_profile

    assert load_profile(tmp_path, "baseline").hash == "baseline"
    (tmp_path / "baseline").mkdir()
    assert load_profile(tmp_path, "baseline").hash == "baseline"
    (tmp_path / "baseline/system.md").write_text("x")
    assert load_profile(tmp_path, "baseline").hash != "baseline"


def test_store_adds_missing_columns_to_old_db(tmp_path: Path):
    import sqlite3

    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE runs (run_id TEXT PRIMARY KEY, status TEXT)")
    old.execute("INSERT INTO runs VALUES ('a', 'ok')")
    old.execute("CREATE TABLE run_tools (run_id TEXT, tool TEXT, calls INTEGER)")
    old.execute("INSERT INTO run_tools VALUES ('a', 'read', 2)")
    old.commit()
    old.close()

    s = Store(path)
    cols = "api_errors, cache, attempts, preflight, preflight_hash, upstream_pin, upstream, task"
    cols += ", insertions, peak_input, requests, verify_score, tool_errors"
    row = s.db.execute(f"SELECT {cols} FROM runs")
    want = (0, "default", 1, "none", "", "", None, "", None, None, None, None, None)
    assert tuple(row.fetchone()) == want
    assert (s.tools("a"), s.tool_errors("a")) == ({"read": 2}, {})
    Store(path)  # migrating twice is a no-op


def test_cache_dimension(toy_repo: Path, tmp_path: Path, profiles_dir: Path):
    m = lambda r: mirror(r, cache=tmp_path / "cache")  # noqa: E731
    plain = expand(make_exp(toy_repo), ADAPTERS, profiles_dir, m)
    plan = expand(make_exp(toy_repo, cache=["default", "off", "long"]), ADAPTERS, profiles_dir, m)

    # claude-code supports all 3 modes; codex only `default`.
    modes = {(s.harness, s.cache) for s in plan.specs}
    assert modes == {("claude-code", c) for c in ("default", "off", "long")} | {
        ("codex", "default")
    }
    assert len(plan.specs) == 8 * 3 + 8
    assert {(d.harness, d.reason) for d in plan.dropped if "cach" in d.reason} == {
        ("codex", "codex can't set prompt caching to off"),
        ("codex", "codex can't set prompt caching to long"),
    }
    # `default` runs keep the IDs they had before the cache dimension existed.
    default_ids = {s.run_id for s in plan.specs if s.cache == "default"}
    assert default_ids == {s.run_id for s in plain.specs}
    assert len({s.run_id for s in plan.specs}) == len(plan.specs)

    # Retry policy is not something being measured, so it leaves run IDs alone.
    retried = expand(make_exp(toy_repo, retry={"retries": 2}), ADAPTERS, profiles_dir, m)
    assert {s.run_id for s in retried.specs} == {s.run_id for s in plain.specs}

    plan.filter(["cache=off"])
    assert {(s.harness, s.cache) for s in plan.specs} == {("claude-code", "off")}


def test_real_adapter_cache_env():
    from tokendiff.adapters import ADAPTERS as REAL

    assert REAL["claude-code"].cache_env("off") == {"DISABLE_PROMPT_CACHING": "1"}
    assert REAL["claude-code"].cache_env("long") == {"ENABLE_PROMPT_CACHING_1H": "1"}
    assert REAL["pi"].cache_env("long") == {"PI_CACHE_RETENTION": "long"}
    assert REAL["pi"].cache_env("off") is None
    for h in REAL:
        assert REAL[h].cache_env("default") == {}
    assert REAL["opencode"].cache_env("off") is None
    assert REAL["codex"].cache_env("long") is None


def test_cache_values_survive_yaml_booleans(tmp_path: Path):
    from tokendiff.config import load_experiment

    f = tmp_path / "e.yaml"
    f.write_text(
        "name: e\ntask: t.md\ntargets: [{repo: .}]\nharnesses: [pi]\nmodels: [a/b]\n"
        "cache: [default, off, on, long]\nlocal: true\n"
    )
    assert load_experiment(f).cache == ["default", "off", "default", "long"]


@pytest.mark.parametrize(
    ("where", "error"),
    [
        ({}, "set `container:` to an image"),
        ({"container": "agents:1", "local": True}, "not both"),
    ],
)
def test_experiment_must_say_where_it_runs(where, error):
    base = dict(name="e", task="t.md", targets=[{"repo": "."}], harnesses=["pi"], models=["a/b"])
    with pytest.raises(ValueError, match=error):
        Experiment.model_validate(base | where)
    assert Experiment.model_validate(base | {"local": True}).container is None


def test_preflight_dimension(toy_repo: Path, tmp_path: Path, profiles_dir: Path):
    m = lambda r: mirror(r, cache=tmp_path / "cache")  # noqa: E731
    ids = lambda plan: {s.run_id for s in plan.specs}  # noqa: E731
    plain = expand(make_exp(toy_repo), ADAPTERS, profiles_dir, m)
    strip = {"remove": ["**/CLAUDE.md"]}
    plan = expand(
        make_exp(toy_repo, preflight={"original": None, "strip": strip}), ADAPTERS, profiles_dir, m
    )

    assert len(plan.specs) == 2 * len(plain.specs)
    # An empty preflight leaves the repo alone, so those runs keep their old IDs.
    assert {s.run_id for s in plan.specs if s.preflight == "original"} == ids(plain)
    assert ids(expand(make_exp(toy_repo, preflight={"x": {}}), ADAPTERS, profiles_dir, m)) == ids(
        plain
    )
    # Editing a preflight re-runs only its runs.
    edited = {"original": None, "strip": {"remove": ["**/AGENTS.md"]}}
    plan2 = expand(make_exp(toy_repo, preflight=edited), ADAPTERS, profiles_dir, m)
    assert ids(plan) & ids(plan2) == ids(plain)

    plan.filter(["preflight=strip"])
    assert {s.preflight for s in plan.specs} == {"strip"}


@pytest.mark.parametrize(
    "preflight",
    [{}, {"x": {"remove": ["../outside"]}}, {"x": {"remove": ["/etc"]}}, {"x": {"rm": []}}],
)
def test_bad_preflight_rejected(toy_repo: Path, preflight):
    with pytest.raises(ValueError):
        make_exp(toy_repo, preflight=preflight)


def test_preflight_script_contents_change_run_ids(
    toy_repo: Path, tmp_path: Path, profiles_dir: Path, monkeypatch
):
    m = lambda r: mirror(r, cache=tmp_path / "cache")  # noqa: E731
    monkeypatch.chdir(tmp_path)  # TH_ROOT
    script = tmp_path / "slim.sh"
    script.write_text("rm -f CLAUDE.md")
    exp = make_exp(toy_repo, preflight={"slim": {"run": "sh $TH_ROOT/slim.sh"}})

    before = {s.run_id for s in expand(exp, ADAPTERS, profiles_dir, m).specs}
    script.write_text("rm -f CLAUDE.md AGENTS.md")
    after = expand(exp, ADAPTERS, profiles_dir, m)
    assert before.isdisjoint(s.run_id for s in after.specs)
    assert {s.preflight_hash for s in after.specs} == {exp.preflight["slim"].digest(tmp_path)}

    # A bare name resolves to scripts/, which is on PATH when the command runs.
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/trim.sh").write_text("rm -f CLAUDE.md")
    bare = make_exp(toy_repo, preflight={"trim": {"run": "trim.sh --fast"}})
    assert bare.preflight["trim"].scripts(tmp_path) == [tmp_path / "scripts/trim.sh"]
    h1 = bare.preflight["trim"].digest(tmp_path)
    (tmp_path / "scripts/trim.sh").write_text("rm -f CLAUDE.md AGENTS.md")
    assert bare.preflight["trim"].digest(tmp_path) != h1


def test_pin_upstream(toy_repo: Path, tmp_path: Path, profiles_dir: Path):
    m = lambda r: mirror(r, cache=tmp_path / "cache")  # noqa: E731
    adapters = ADAPTERS | {
        "pi": FakeAdapter("pi", {"openrouter", "anthropic"}, pin=True),
        "nopin": FakeAdapter("nopin", {"openrouter"}),
    }
    kw = {
        "harnesses": ["pi", "nopin"],
        "models": ["openrouter/acme/m", "anthropic/claude-sonnet-5-5"],
    }
    asked = []

    def choose(model):
        asked.append(model)
        return "acme/fp8"

    def plan(**more):
        return expand(make_exp(toy_repo, **kw, **more), adapters, profiles_dir, m, None, choose)

    plain, pinned = plan(), plan(pin_upstream=True)
    assert asked == ["openrouter/acme/m"]  # once per OpenRouter model
    assert pinned.pins == {"openrouter/acme/m": "acme/fp8"}
    assert {(s.harness, s.model, s.upstream_pin) for s in pinned.specs} == {
        ("pi", "openrouter/acme/m", "acme/fp8"),
        ("pi", "anthropic/claude-sonnet-5-5", ""),
    }
    assert ("nopin", "openrouter/acme/m", "nopin can't pin an OpenRouter upstream") in {
        (d.harness, d.model, d.reason) for d in pinned.dropped
    }

    # A resumed experiment keeps its earlier pin instead of asking OpenRouter again.
    kept = expand(
        make_exp(toy_repo, **kw, pin_upstream=True),
        adapters,
        profiles_dir,
        m,
        None,
        choose,
        earlier_pins={"openrouter/acme/m": "acme/old"},
    )
    assert asked == ["openrouter/acme/m"]
    assert (kept.pins, kept.pins_kept) == ({"openrouter/acme/m": "acme/old"}, {"openrouter/acme/m"})

    # Only the pinned runs get new IDs.
    def ids(p, model):
        return {s.run_id for s in p.specs if s.harness == "pi" and s.model == model}

    assert ids(plain, "anthropic/claude-sonnet-5-5") == ids(pinned, "anthropic/claude-sonnet-5-5")
    assert ids(plain, "openrouter/acme/m").isdisjoint(ids(pinned, "openrouter/acme/m"))


def test_store_remembers_the_latest_pin_per_model(tmp_path: Path):
    store = Store(tmp_path / "r.db")
    for run_id, model, pin, started in [
        ("a", "openrouter/x", "old", "1"),
        ("b", "openrouter/x", "new", "2"),
        ("c", "openrouter/y", "", "3"),
        ("d", "openrouter/z", "zz", "4"),
    ]:
        rec = RunRecord(
            run_id=run_id,
            experiment="e" if run_id != "d" else "other",
            repo="r",
            ref="main",
            sha="s",
            harness="pi",
            harness_version="1",
            model=model,
            profile="p",
            profile_hash="h",
            repeat=0,
            started_at=started,
            run_dir="d",
            status="ok",
            upstream_pin=pin,
        )
        store.save(rec, None)
    assert store.pins("e") == {"openrouter/x": "new"}


def test_container_versions_come_from_the_image(toy_repo: Path, tmp_path: Path, profiles_dir: Path):
    from tokendiff import sandbox

    class Image(sandbox.Image):
        def version(self, binary: str) -> str:
            return f"{binary} in image"

    m = lambda r: mirror(r, cache=tmp_path / "cache")  # noqa: E731
    exp = make_exp(toy_repo, container="agents:1")
    plan = expand(exp, ADAPTERS, profiles_dir, m, inspect_fn=lambda ref: Image(ref, "sha256:a"))
    assert plan.image == Image("agents:1", "sha256:a")
    assert {(s.harness_version, s.container, s.container_digest) for s in plan.specs} == {
        (f"{h} in image", "agents:1", "sha256:a") for h in ("claude-code", "codex")
    }
    plain = expand(make_exp(toy_repo), ADAPTERS, profiles_dir, m)
    assert (plain.image, {s.container for s in plain.specs}) == (None, {""})


def test_store_keeps_each_request(tmp_path: Path):
    s = Store(tmp_path / "r.db")
    rec = RunRecord(
        run_id="a",
        experiment="e",
        repo="r",
        ref="main",
        sha="x",
        harness="h",
        harness_version="1",
        model="m",
        profile="p",
        profile_hash="ph",
        repeat=0,
        started_at="t",
        run_dir="d",
        status="ok",
    )
    parsed = ParsedRun()
    first = parsed.add("m", Usage(input_uncached=1, cache_write_1h=4, output=2))
    first.tools += ["read", "bash"]
    first.tool_bytes = 9
    parsed.add("m", Usage(cache_read=3))
    rec.take(parsed)
    s.save(rec, parsed)
    s.save(rec, parsed)  # re-saving replaces, no duplicate rows

    got = s.requests("a")
    assert [(q.attempt, q.model, q.usage, q.tools, q.tool_bytes) for q in got] == [
        (0, "m", Usage(input_uncached=1, cache_write_1h=4, output=2), ["read", "bash"], 9),
        (0, "m", Usage(cache_read=3), [], 0),
    ]
    with s.db:
        s.db.execute("UPDATE runs SET turns = 99")
    s.set_requests("a", got[:1])  # replaces only the requests
    assert len(s.requests("a")) == 1
    assert s.runs("e")[0]["turns"] == 99
