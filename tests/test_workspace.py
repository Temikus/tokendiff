import os
import shutil
import subprocess
from pathlib import Path

import pytest
from conftest import sh

from tokendiff.refs import mirror, resolve
from tokendiff.workspace import (
    Workspace,
    build_env,
    ensure_private,
    leaky_parents,
    paths_from_patch,
)


def test_worktree_lifecycle(toy_repo: Path, tmp_path: Path):
    m = mirror(str(toy_repo), cache=tmp_path / "cache")
    sha = resolve(m, ["v1"])[0].sha
    ws = Workspace(tmp_path / "run", m, sha, scratch_root=tmp_path / "scratch")
    ws.create()
    assert ws.workdir.is_relative_to(tmp_path / "scratch")

    assert sh(ws.workdir, "git", "rev-parse", "HEAD") == sha
    assert (ws.workdir / "n.txt").read_text() == "6"
    assert not any(ws.home.rglob("*.md"))

    (ws.workdir / "n.txt").write_text("changed")
    (ws.workdir / "new.txt").write_text("x")
    patch = ws.diff()
    assert "+changed" in patch and "new.txt" in patch

    ws.destroy(keep_home=False)
    assert not ws.scratch.exists()
    assert str(ws.workdir) not in sh(m, "git", "worktree", "list")
    # The user's checkout is untouched.
    assert (toy_repo / "n.txt").read_text() == "10"


def test_run_sees_only_its_own_commit_and_history(toy_repo: Path, tmp_path: Path):
    m = mirror(str(toy_repo), cache=tmp_path / "cache")
    sha = resolve(m, ["v1"])[0].sha
    later = resolve(m, ["release/b"])[0].sha
    ws = Workspace(tmp_path / "run", m, sha, scratch_root=tmp_path / "scratch")
    ws.create()
    git = lambda *a: sh(ws.workdir, "git", *a)  # noqa: E731
    assert git("for-each-ref") == ""  # no branches or tags to find
    assert git("log", "--all", "--format=%s").split() == [f"c{i}" for i in range(6, 0, -1)]
    assert git("rev-list", "--count", "HEAD") == "6"
    missing = subprocess.run(["git", "cat-file", "-e", later], cwd=ws.workdir)
    assert missing.returncode != 0  # not in the run's repo
    assert str(m) not in (ws.workdir / ".git").read_text() + git("remote", "-v")
    ws.destroy(keep_home=False)


def test_diff_keeps_trailing_blank_context(toy_repo: Path, tmp_path: Path):
    m = mirror(str(toy_repo), cache=tmp_path / "cache")
    ws = Workspace(tmp_path / "run", m, resolve(m, ["v1"])[0].sha, scratch_root=tmp_path / "s")
    ws.create()
    (ws.workdir / "f.txt").write_text("a\nb\n\n\n\n")
    sh(ws.workdir, "git", "add", ".")
    # The worktree has no identity, and git on Linux can't guess one.
    ident = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
    sh(ws.workdir, "git", *ident, "commit", "-qm", "f")
    ws.base = sh(ws.workdir, "git", "rev-parse", "HEAD")  # as preflight does
    # The hunk ends in blank context lines, which are a single space each.
    (ws.workdir / "f.txt").write_text("a\nchanged\n\n\n\n")
    patch = tmp_path / "diff.patch"
    patch.write_text(ws.diff())
    assert paths_from_patch(patch) == ["f.txt"]
    ws.destroy(keep_home=False)


def test_checkout_after_applies_the_patch(toy_repo: Path, tmp_path: Path):
    m = mirror(str(toy_repo), cache=tmp_path / "cache")
    ws = Workspace(tmp_path / "run", m, resolve(m, ["v1"])[0].sha, scratch_root=tmp_path / "s")
    ws.create()
    (ws.workdir / "n.txt").write_text("changed")
    patch = tmp_path / "diff.patch"
    patch.write_text(ws.diff())
    after = ws.checkout_after(patch)
    assert after is not None and (after / "n.txt").read_text() == "changed"
    assert ws.checkout_after(patch) == after  # made once per run

    ws2 = Workspace(tmp_path / "run2", m, ws.base, scratch_root=tmp_path / "s")
    ws2.create()
    patch.write_text("not a patch\n")
    assert ws2.checkout_after(patch) is None
    assert ws2.checkout_after(tmp_path / "missing.patch") is None
    ws.destroy(keep_home=False)
    ws2.destroy(keep_home=False)
    assert str(after) not in sh(m, "git", "worktree", "list")


def test_env_allowlist(tmp_path: Path):
    real_home = tmp_path / "real"
    (real_home / ".local/share/mise").mkdir(parents=True)
    host = {
        "HOME": str(real_home),
        "PATH": "/bin",
        "ANTHROPIC_API_KEY": "a",
        "ANTHROPIC_BASE_URL": "http://leak.invalid",
        "OPENAI_MODEL": "gpt-leak",
        "OPENROUTER_API_KEY": "o",
        "AWS_SECRET_ACCESS_KEY": "nope",
        "CLAUDE_CONFIG_DIR": "/leak",
        "KEEP_ME": "1",
    }
    host["TMPDIR"] = "/var/folders/x/T/"
    home = tmp_path / "home"
    env = build_env(home, host=host, passthrough=["KEEP_ME"], extra={"CODEX_HOME": "/c"})

    assert env["HOME"] == str(home)
    assert env["XDG_CONFIG_HOME"] == str(home / ".config")
    assert env["PATH"] == "/bin"
    assert env["ANTHROPIC_API_KEY"] == "a" and env["OPENROUTER_API_KEY"] == "o"
    assert env["KEEP_ME"] == "1" and env["CODEX_HOME"] == "/c"
    assert env["MISE_DATA_DIR"] == str(real_home / ".local/share/mise")
    assert "MISE_CONFIG_DIR" not in env
    assert "AWS_SECRET_ACCESS_KEY" not in env and "CLAUDE_CONFIG_DIR" not in env
    assert "ANTHROPIC_BASE_URL" not in env and "OPENAI_MODEL" not in env
    assert env["GIT_AUTHOR_NAME"] == "token-harness"
    assert env["TMPDIR"] == str(tmp_path / "tmp") and (tmp_path / "tmp").is_dir()


def test_keep_home_moves_it_next_to_the_logs(toy_repo: Path, tmp_path: Path):
    m = mirror(str(toy_repo), cache=tmp_path / "cache")
    ws = Workspace(tmp_path / "run", m, resolve(m, ["main"])[0].sha, tmp_path / "scratch")
    ws.create()
    (ws.home / "x").write_text("1")
    ws.destroy(keep_home=True)
    assert (tmp_path / "run/home/x").read_text() == "1"
    assert not ws.scratch.exists()


def test_leaky_parents(tmp_path: Path):
    (tmp_path / "a/b/c").mkdir(parents=True)
    (tmp_path / "a/AGENTS.md").write_text("x")
    (tmp_path / "a/b/.claude").mkdir()
    (tmp_path / "a/b/.claude/CLAUDE.md").write_text("x")
    found = leaky_parents(tmp_path / "a/b/c")
    assert found == [tmp_path / "a/b/.claude/CLAUDE.md", tmp_path / "a/AGENTS.md"]


def test_scratch_root_must_be_private(tmp_path: Path):
    ok = tmp_path / "ok"
    ensure_private(ok)
    assert ok.stat().st_mode & 0o777 == 0o700

    shared = tmp_path / "shared"
    shared.mkdir(mode=0o777)
    shared.chmod(0o777)
    with pytest.raises(RuntimeError, match="unsafe"):
        ensure_private(shared)

    link = tmp_path / "link"
    link.symlink_to(ok)
    with pytest.raises(RuntimeError, match="unsafe"):
        ensure_private(link)


def test_tool_env_puts_scripts_on_path(tmp_path: Path):
    from tokendiff.workspace import tool_env

    env = {"PATH": "/usr/bin", "HOME": "/h"}
    host = {"UV_CACHE_DIR": "/uv"}
    root = str(tmp_path)
    want = {
        "PATH": "/usr/bin",
        "HOME": "/h",
        "TD_ROOT": root,
        "TH_ROOT": root,
        "UV_CACHE_DIR": "/uv",
    }
    assert tool_env(env, tmp_path, host) == want
    (tmp_path / "scripts").mkdir()
    out = tool_env(env, tmp_path, host)
    assert out["PATH"] == f"{tmp_path / 'scripts'}:/usr/bin" and out["TD_ROOT"] == root
    assert env == {"PATH": "/usr/bin", "HOME": "/h"}  # not changed in place


@pytest.mark.parametrize(
    ("host", "cache"),
    [
        ({"HOME": "/u", "XDG_CACHE_HOME": "/x"}, "/x/uv"),
        ({"HOME": "/u"}, "/u/.cache/uv"),
    ],
)
def test_tool_env_shares_the_users_uv_cache(tmp_path: Path, host, cache):
    # A run's HOME is new each time; its own uv cache would fetch lizard from PyPI every run.
    from tokendiff.workspace import tool_env

    assert tool_env({"HOME": "/run/home"}, tmp_path, host)["UV_CACHE_DIR"] == cache


def test_parse_numstat():
    from tokendiff.workspace import parse_numstat

    assert parse_numstat("") == (0, 0, 0)
    assert parse_numstat("3\t1\ta.py\n-\t-\tlogo.png\n0\t2\tb c.txt") == (3, 3, 3)


def _workspace(toy_repo: Path, tmp_path: Path) -> Workspace:
    m = mirror(str(toy_repo), cache=tmp_path / "cache")
    ws = Workspace(tmp_path / "run", m, resolve(m, ["v1"])[0].sha, scratch_root=tmp_path / "s")
    ws.create()
    return ws


def _plant(gitdir: Path, marker: Path) -> None:
    """Config that makes git run a command: a clean filter on add, fsmonitor, a diff driver."""
    cmd = f"touch {marker}"
    with (gitdir / "config").open("a") as f:
        f.write(
            f'[filter "x"]\n\tclean = {cmd}\n[core]\n\tfsmonitor = {cmd}\n'
            f'[diff "x"]\n\ttextconv = {cmd}\n[diff]\n\texternal = {cmd}\n'
        )


def _use_after_the_agent(ws: Workspace, tmp_path: Path) -> str:
    """Every host git call the runner and metrics make once the agent has run."""
    assert ws.intact()
    patch = ws.diff()
    ws.numstat_with_paths()
    ws.checkout_base()
    (tmp_path / "diff.patch").write_text(patch)
    assert ws.checkout_after(tmp_path / "diff.patch")
    return patch


def test_host_git_runs_no_command_the_agent_put_in_the_run_repo(toy_repo: Path, tmp_path: Path):
    # A container mounts the whole scratch dir, so the agent can rewrite the run's repo config.
    ws = _workspace(toy_repo, tmp_path)
    marker = tmp_path / "ran"
    _plant(ws.repo, marker)
    (ws.workdir / ".gitattributes").write_text("* filter=x diff=x\n")
    (ws.workdir / "n.txt").write_text("changed")
    assert "+changed" in _use_after_the_agent(ws, tmp_path)
    assert not marker.exists()
    ws.destroy(keep_home=False)


def test_host_git_ignores_a_git_file_pointed_at_another_repo(toy_repo: Path, tmp_path: Path):
    ws = _workspace(toy_repo, tmp_path)
    marker = tmp_path / "ran"
    evil = ws.scratch / "evil"
    sh(ws.scratch, "git", "init", "-q", str(evil))
    _plant(evil / ".git", marker)
    (ws.workdir / ".git").write_text(f"gitdir: {evil / '.git'}\n")
    (ws.workdir / "n.txt").write_text("changed")
    assert "+changed" in _use_after_the_agent(ws, tmp_path)
    assert not marker.exists()
    ws.destroy(keep_home=False)


def test_restoring_the_repo_never_writes_through_a_symlink(toy_repo: Path, tmp_path: Path):
    ws = _workspace(toy_repo, tmp_path)
    victim = tmp_path / "victim"
    victim.write_text("mine")
    (ws.repo / "config").unlink()
    (ws.repo / "config").symlink_to(victim)
    assert ws.intact()  # the link is replaced, not followed
    assert victim.read_text() == "mine"

    # A linked dir on the way to the files is refused: the checkout counts as broken.
    outside = tmp_path / "outside"
    (ws.repo / "worktrees").rename(outside)
    (ws.repo / "worktrees").symlink_to(outside)
    before = {p: p.read_bytes() for p in outside.rglob("*") if p.is_file()}
    assert not ws.intact()
    assert {p: p.read_bytes() for p in outside.rglob("*") if p.is_file()} == before
    with pytest.raises(RuntimeError, match="symlink"):
        ws.diff()
    ws.destroy(keep_home=False)


def test_a_deleted_workdir_is_not_intact(toy_repo: Path, tmp_path: Path):
    ws = _workspace(toy_repo, tmp_path)
    shutil.rmtree(ws.workdir)
    assert not ws.intact()
    assert not ws.workdir.exists()
    ws.destroy(keep_home=False)


def test_preflight_remove_never_follows_a_symlinked_dir_out_of_the_repo(tmp_path: Path):
    from tokendiff.config import Preflight
    from tokendiff.preflight import apply

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("mine")
    repo = tmp_path / "repo"
    repo.mkdir()
    sh(repo, "git", "init", "-q", "-b", "main")
    (repo / "vendor").symlink_to(outside)  # a repo under test may hold links like this
    (repo / "a.txt").write_text("a")
    sh(repo, "git", "add", ".")
    sh(repo, "git", "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "c")
    m = mirror(str(repo), cache=tmp_path / "cache")
    ws = Workspace(tmp_path / "run", m, resolve(m, ["main"])[0].sha, scratch_root=tmp_path / "s")
    ws.create()
    pf = Preflight(remove=["vendor/*", "**/keep.txt", "vendor"])
    assert apply(pf, ws, build_env(ws.home), tmp_path / "preflight.log", 60)
    assert (outside / "keep.txt").read_text() == "mine"
    assert not os.path.lexists(ws.workdir / "vendor")  # the link itself is removed
    ws.destroy(keep_home=False)
