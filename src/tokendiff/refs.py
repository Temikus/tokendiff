"""Repo mirror cache and ref selector resolution."""

from __future__ import annotations

import fnmatch
import hashlib
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

from tokendiff.config import GlobRef, RangeRef, RefSelector


@dataclass(frozen=True)
class ResolvedRef:
    label: str
    sha: str


def git(*args: str, cwd: Path | None = None) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def cache_dir() -> Path:
    base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    old = base / "token-harness" / "repos"  # the project's old name; reuse its mirrors
    return (
        old if old.is_dir() and not (base / "tokendiff").exists() else base / "tokendiff" / "repos"
    )


def mirror(repo: str, cache: Path | None = None) -> Path:
    """Return a bare mirror of `repo`, cloning or fetching as needed.

    Runs check out from the mirror, so the user's own checkout is never touched.
    """
    src = str(Path(repo).expanduser().resolve()) if Path(repo).expanduser().exists() else repo
    cache = cache or cache_dir()
    dest = cache / hashlib.sha256(src.encode()).hexdigest()[:16]
    if dest.exists():
        git("remote", "update", "--prune", cwd=dest)
    else:
        cache.mkdir(parents=True, exist_ok=True)
        git("clone", "--quiet", "--mirror", src, str(dest))
    return dest


def _sample(items: list[str], n: int) -> list[str]:
    """Pick `n` evenly spaced items, always keeping the first and last."""
    if n >= len(items):
        return items
    if n == 1:
        return [items[-1]]
    step = (len(items) - 1) / (n - 1)
    return [items[round(i * step)] for i in range(n)]


def resolve(mirror_dir: Path, selectors: list[RefSelector]) -> list[ResolvedRef]:
    out: list[ResolvedRef] = []
    seen: set[str] = set()

    def add(label: str, sha: str) -> None:
        if sha not in seen:
            seen.add(sha)
            out.append(ResolvedRef(label, sha))

    for sel in selectors:
        if isinstance(sel, str):
            add(sel, git("rev-parse", "--verify", f"{sel}^{{commit}}", cwd=mirror_dir))
        elif isinstance(sel, GlobRef):
            # Keep %(objectname) last so git()'s .strip() never drops trailing empty tab fields.
            refs = git(
                "for-each-ref",
                "--format=%(refname:short)\t%(objecttype)\t%(*objecttype)\t%(*objectname)\t%(objectname)",
                "refs/heads",
                "refs/tags",
                cwd=mirror_dir,
            ).splitlines()
            for line in sorted(refs):
                name, otype, ptype, poid, oid = line.split("\t")
                if not fnmatch.fnmatchcase(name, sel.glob):
                    continue
                if otype == "commit":
                    sha = oid
                elif ptype == "commit" and poid:
                    sha = poid
                else:
                    sha = git("rev-parse", f"{name}^{{commit}}", cwd=mirror_dir)
                add(name, sha)
        elif isinstance(sel, RangeRef):
            # Oldest first, so sampling keeps chronological order.
            shas = git("rev-list", "--reverse", "--first-parent", sel.range, cwd=mirror_dir).split()
            if sel.sample:
                shas = _sample(shas, sel.sample)
            for sha in shas:
                add(f"{sel.range}@{sha[:8]}", sha)
    return out
