import dataclasses
import os
from pathlib import Path

import pytest

from tokendiff.config import Profile, Task
from tokendiff.matrix import RunSpec
from tokendiff.sandbox import Sandbox

ENV = {
    "PATH": "/opt/homebrew/bin:/usr/bin",
    "SHELL": "/bin/zsh",
    "TMPDIR": "/scratch/run/tmp",
    "MISE_DATA_DIR": "/Users/u/.local/share/mise",
    "HOME": "/scratch/run/home",
    "OPENROUTER_API_KEY": "sk-or-secret",
    "LANG": "en_AU.UTF-8",
}
HOST = {"HOME": "/Users/u", "DOCKER_HOST": "unix:///x.sock", "OPENAI_API_KEY": "not-for-runs"}


@pytest.fixture(autouse=True)
def docker(monkeypatch):
    monkeypatch.setenv("TD_CONTAINER_ENGINE", "docker")


def wrap(argv=("claude", "-p", "go")):
    box = Sandbox("sha256:abc", [Path("/scratch/run"), Path("/cache/mirror")], "th-r1", HOST)
    return box, *box.wrap(list(argv), Path("/scratch/run/wt"), ENV)


def test_wrap_mounts_same_paths_as_host_uid():
    _, argv, _ = wrap()
    assert (Path(argv[0]).name, argv[1]) == ("docker", "run")
    assert argv[argv.index("--user") + 1] == f"{os.getuid()}:{os.getgid()}"
    assert argv[argv.index("-w") + 1] == "/scratch/run/wt"
    mounts = [argv[i + 1] for i, a in enumerate(argv) if a == "-v"]
    assert mounts == ["/scratch/run:/scratch/run", "/cache/mirror:/cache/mirror"]
    assert argv[-4:] == ["sha256:abc", "claude", "-p", "go"]


def test_wrap_passes_env_by_name_only():
    _, argv, client = wrap()
    assert "sk-or-secret" not in " ".join(argv)
    passed = {argv[i + 1] for i, a in enumerate(argv) if a == "-e"}
    # Host paths and the host shell mean nothing inside the image.
    # TMPDIR is the run's own, under a mounted dir, so it means the same inside.
    assert passed == {"HOME", "TMPDIR", "OPENROUTER_API_KEY", "LANG", "SHELL=/bin/bash"}
    # Docker reads values from its own env; its config comes from the real HOME.
    assert client["OPENROUTER_API_KEY"] == "sk-or-secret"
    assert client["DOCKER_CONFIG"] == "/Users/u/.docker"
    assert client["DOCKER_HOST"] == "unix:///x.sock"
    assert "OPENAI_API_KEY" not in client


def test_each_wrap_gets_its_own_container_name():
    box, first, _ = wrap()
    second, _ = box.wrap(["true"], Path("/scratch/run/wt"), ENV)
    names = [a[a.index("--name") + 1] for a in (first, second)]
    assert names[0] != names[1] and all(n.startswith("th-r1-") for n in names)


def test_apple_container_runs_the_pinned_tag(monkeypatch):
    monkeypatch.setenv("TD_CONTAINER_ENGINE", "container")
    _, argv, _ = wrap()
    assert (Path(argv[0]).name, argv[1]) == ("container", "run")
    assert argv[argv.index("--progress") + 1] == "none"
    # It can't run by digest: inspect() tags the image it pinned.
    assert argv[-4:] == ["tokendiff-pinned:abc", "claude", "-p", "go"]


def test_unknown_engine_is_an_error(monkeypatch):
    monkeypatch.setenv("TD_CONTAINER_ENGINE", "podman")
    with pytest.raises(RuntimeError, match="podman"):
        wrap()


def test_shell_cleans_up_container_only_on_timeout_or_signal(tmp_path):
    from tokendiff import procs

    class CountingBox:
        def __init__(self):
            self.cleanups = 0

        def wrap(self, argv, cwd, env):
            return argv, dict(env)

        def cleanup(self):
            self.cleanups += 1

    box = CountingBox()
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
    assert procs.shell("true", tmp_path, env, tmp_path / "ok.log", 5, box) is True
    assert procs.shell("exit 1", tmp_path, env, tmp_path / "fail.log", 5, box) is False
    assert box.cleanups == 0  # `--rm` already removed containers that exited normally

    assert procs.shell("sleep 10", tmp_path, env, tmp_path / "to.log", 1, box) is False
    assert box.cleanups == 1

    assert procs.shell("exit 137", tmp_path, env, tmp_path / "sig.log", 5, box) is False
    assert box.cleanups == 2


def base_spec(**kw) -> RunSpec:
    return RunSpec(
        experiment="e",
        repo="r",
        mirror=Path("m"),
        ref="main",
        sha="abc",
        harness="h",
        harness_version="1",
        model="p/m",
        profile=Profile(name="baseline", path=None, hash="baseline"),
        repeat=0,
        task=Task(prompt="go"),
        **kw,
    )


def test_container_scopes_run_ids_but_its_digest_does_not():
    plain = base_spec()
    assert plain.run_id == "d79e301f1c63e42c"  # IDs from before containers existed
    boxed = base_spec(container="agents:1", container_digest="sha256:a")
    assert boxed.run_id != plain.run_id
    # A rebuilt image under the same tag keeps the IDs; `th run` checks the digest instead.
    assert dataclasses.replace(boxed, container_digest="sha256:b").run_id == boxed.run_id


@pytest.mark.parametrize("field", ["container", "container_digest"])
def test_store_keeps_container_fields(tmp_path, field):
    from tokendiff.store import RunRecord, Store

    store = Store(tmp_path / "r.db")
    rec = RunRecord(
        run_id="a",
        experiment="e",
        repo="r",
        ref="main",
        sha="s",
        harness="h",
        harness_version="1",
        model="p/m",
        profile="baseline",
        profile_hash="h",
        repeat=0,
        started_at="1",
        run_dir="d",
        status="ok",
        container="agents:1",
        container_digest="sha256:a",
    )
    store.save(rec, None)
    assert store.runs("e")[0][field] == getattr(rec, field)
    assert store.container_digests("e") == {"sha256:a"}
    assert store.container_digests("other") == set()
