"""Apply an experiment's preflight (repo changes) to a fresh worktree."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path, PurePosixPath

from tokendiff.config import Preflight
from tokendiff.procs import shell
from tokendiff.refs import git
from tokendiff.workspace import GIT_IDENTITY, Workspace, build_env, tool_env


def _remove(pf: Preflight, workdir: Path, log: Path) -> None:
    with log.open("a") as f:
        for pattern in pf.remove:
            for p in sorted(workdir.glob(pattern)):
                rel = p.relative_to(workdir)
                if ".git" in rel.parts or not p.exists():
                    continue  # skip git internals, and paths already removed with a parent dir
                if any((workdir / d).is_symlink() for d in rel.parents):
                    continue  # reached through a linked dir, so it may lie outside the repo
                if p.is_dir() and not p.is_symlink():
                    shutil.rmtree(p)
                else:
                    p.unlink()
                f.write(f"removed {p.relative_to(workdir)}\n")


def _commit(ws: Workspace) -> None:
    """Fold the changes into the checked-out commit, keeping its message and author.

    The agent then sees a clean `git status`, and the same recent commits as an unchanged
    run (claude-code puts them in its system prompt).
    """
    git("add", "-A", cwd=ws.workdir)
    staged = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=ws.workdir)
    if staged.returncode == 0:
        return
    # The user's global git config still applies; switch off anything that could block or
    # alter the commit (signing, hooks).
    git(
        "-c", f"user.name={GIT_IDENTITY['GIT_AUTHOR_NAME']}",
        "-c", f"user.email={GIT_IDENTITY['GIT_AUTHOR_EMAIL']}",
        "-c", "commit.gpgsign=false",
        "-c", "core.hooksPath=/dev/null",
        "commit", "--amend", "--no-verify", "--quiet", "--reuse-message=HEAD",
        cwd=ws.workdir,
    )  # fmt: skip
    ws.base = git("rev-parse", "HEAD", cwd=ws.workdir)


def apply(pf: Preflight, ws: Workspace, env: dict[str, str], log: Path, timeout: int) -> bool:
    """Make the preflight's changes in `ws` and commit them. False on any failure."""
    try:
        _remove(pf, ws.workdir, log)
        if pf.run and not shell(pf.run, ws.workdir, tool_env(env), log, timeout):
            return False
        _commit(ws)
    except (OSError, subprocess.CalledProcessError) as e:
        with log.open("a") as f:
            f.write(f"[tokendiff] preflight failed: {e}\n")
        return False
    return True


def _matches_any(paths: list[str], patterns: list[str]) -> bool:
    """True if any tracked file or one of its parent directories matches a `remove` glob."""
    for rel in paths:
        p = PurePosixPath(rel)
        candidates = (p, *(d for d in p.parents if d != PurePosixPath(".")))
        if any(c.full_match(pat) for pat in patterns for c in candidates):
            return True
    return False


def preview(pf: Preflight, mirror: Path, sha: str, timeout: int) -> str | None:
    """What `pf` changes at `sha`, as `git diff --shortstat`. "" if nothing, None if it fails."""
    if not pf.run:
        # Fast path for remove-only preflights that match nothing: skip creating a bare repo + wt.
        tracked = git("ls-tree", "-r", "--name-only", sha, cwd=mirror).splitlines()
        if not _matches_any(tracked, pf.remove):
            return ""
    with tempfile.TemporaryDirectory(prefix="th-preview-") as tmp:
        ws = Workspace(Path(tmp) / "run", mirror, sha, scratch_root=Path(tmp) / "scratch")
        ws.create()
        try:
            if not apply(pf, ws, build_env(ws.home), ws.run_dir / "preflight.log", timeout):
                return None
            return git("diff", "--shortstat", sha, ws.base, cwd=ws.workdir)
        finally:
            ws.destroy(keep_home=False)
