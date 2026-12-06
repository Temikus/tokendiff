"""Per-run isolation: a detached git worktree plus a fresh HOME and a filtered environment."""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import stat
import subprocess
import tempfile
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from tokendiff import envvars
from tokendiff.refs import git

BASE_ENV = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "SHELL", "USER", "LOGNAME")
# Forward API keys only; host config vars like ANTHROPIC_BASE_URL or OPENAI_MODEL must not
# silently leak into runs (use `passthrough_env` in the experiment when intentional).
SECRET_RE = re.compile(r".*_API_KEY$")

# Tool-version managers resolve shims via HOME. Point them at the real dirs so
# `uv`, `just` etc. still work. These hold tool installs, not agent config.
HOST_TOOL_DIRS = {
    "MISE_DATA_DIR": ".local/share/mise",
    "MISE_CONFIG_DIR": ".config/mise",
    "MISE_CACHE_DIR": ".cache/mise",
}

# claude-code and pi read CLAUDE.md/AGENTS.md from every parent of their working dir, up
# to `/` (skills stop at the git root). Worktrees live in the system temp dir, outside
# $HOME, so files above the user's projects can't leak in. Per user and private, because
# /tmp is shared on Linux; see ensure_private. Keeps the old name: agents see this path, and
# changing it would change what they read against earlier runs.
SCRATCH_ROOT = Path(tempfile.gettempdir()).resolve() / f"token-harness-{os.getuid()}"
LEAKY_FILES = ("CLAUDE.md", "CLAUDE.local.md", "AGENTS.md", ".claude/CLAUDE.md")


def ensure_private(root: Path) -> None:
    """Create `root` as a 0700 dir we own, or refuse to use it.

    Another local user could otherwise pre-create it, or a run dir inside it, and feed the
    agent their own instructions while it holds our API keys.
    """
    root.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(FileExistsError):
        root.mkdir(mode=0o700)
    st = os.lstat(root)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise RuntimeError(f"unsafe scratch dir {root}: must be a dir you own with mode 0700")


def leaky_parents(path: Path) -> list[Path]:
    """Instruction files in `path` or its parents that an agent would pick up."""
    return [d / f for d in (path, *path.parents) for f in LEAKY_FILES if (d / f).exists()]


def tool_env(
    env: Mapping[str, str], root: Path | None = None, host: Mapping[str, str] | None = None
) -> dict[str, str]:
    """Env for preflight and metric commands: TD_ROOT (and the old TH_ROOT), `root/scripts`
    first on PATH, and the user's uv cache, so `uvx` tools install once, not once per run's HOME.

    The PATH entry means a script kept in this project is called by name, with no path to
    quote. (`$TD_ROOT` works too, but YAML drops double quotes, so a root with spaces breaks.)
    """
    root = (root or Path.cwd()).resolve()
    host = os.environ if host is None else host
    cache = Path(host.get("XDG_CACHE_HOME") or Path(host.get("HOME") or Path.home()) / ".cache")
    out = (
        dict(env)
        | envvars.export("ROOT", str(root))
        | {
            "UV_CACHE_DIR": host.get("UV_CACHE_DIR", str(cache / "uv")),
        }
    )
    if (root / "scripts").is_dir():
        out["PATH"] = f"{root / 'scripts'}{os.pathsep}{env.get('PATH', '')}"
    return out


def parse_numstat_with_paths(text: str) -> tuple[int, int, int, list[str]]:
    """Sum `git diff --numstat` output and return its paths. Binary files show `-` (0 lines)."""
    files = ins = dels = 0
    paths: list[str] = []
    for line in text.splitlines():
        a, d, path = line.split("\t", 2)
        files += 1
        ins += 0 if a == "-" else int(a)
        dels += 0 if d == "-" else int(d)
        paths.append(path)
    return files, ins, dels, paths


def parse_numstat(text: str) -> tuple[int, int, int]:
    """Sum `git diff --numstat` output. A binary file shows `-` and counts as 0 lines."""
    files, ins, dels, _ = parse_numstat_with_paths(text)
    return files, ins, dels


def _apply_numstat(patch: Path) -> str | None:
    """`git apply --numstat` of a saved diff.patch; None if there is no patch."""
    if not patch.is_file():
        return None
    text = patch.read_text()
    if text and not text.endswith("\n"):
        text += "\n"  # patches saved by earlier versions lack it
    return subprocess.run(
        ["git", "apply", "--numstat", "--allow-empty", "-"],
        input=text,
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def numstat_from_patch(patch: Path) -> tuple[int, int, int] | None:
    """Change size of a saved diff.patch, for runs recorded before it was stored."""
    out = _apply_numstat(patch)
    return None if out is None else parse_numstat(out)


def paths_from_patch(patch: Path) -> list[str]:
    """Paths the patch touches, as git prints them (a rename shows as `old => new`)."""
    out = _apply_numstat(patch) or ""
    return [line.split("\t", 2)[2] for line in out.splitlines()]


# Overrides for git on the host once the agent has run. Hooks and fsmonitor are commands, and
# the run's repo config, which names them, is the agent's to write.
SAFE_GIT = ("-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null")
NO_DRIVERS = ("--no-ext-diff", "--no-textconv")  # for diff: external tools and textconv run too


GIT_IDENTITY = {
    # The old name, kept: agents read it in `git log`.
    "GIT_AUTHOR_NAME": "token-harness",
    "GIT_AUTHOR_EMAIL": "token-harness@localhost",
    "GIT_COMMITTER_NAME": "token-harness",
    "GIT_COMMITTER_EMAIL": "token-harness@localhost",
}


def build_env(
    home: Path,
    host: Mapping[str, str] | None = None,
    passthrough: Iterable[str] = (),
    extra: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build a run environment from an allowlist instead of inheriting the caller's.

    TMPDIR is `tmp` next to `home`, not the user's: opencode keeps its scratch files in
    $TMPDIR/opencode, shared with the user's own sessions and with other runs.
    """
    host = os.environ if host is None else host
    keep = set(BASE_ENV) | set(passthrough)
    env = {k: v for k, v in host.items() if k in keep or SECRET_RE.match(k)}
    real_home = Path(host.get("HOME", str(Path.home())))
    for var, rel in HOST_TOOL_DIRS.items():
        if var in host:
            env[var] = host[var]
        elif (real_home / rel).is_dir():
            env[var] = str(real_home / rel)
    env |= GIT_IDENTITY
    env |= {
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_DATA_HOME": str(home / ".local/share"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "XDG_STATE_HOME": str(home / ".local/state"),
        "TMPDIR": str(home.parent / "tmp"),
    }
    (home.parent / "tmp").mkdir(parents=True, exist_ok=True)
    env |= extra or {}
    return env


@dataclass
class Workspace:
    """Logs go in `run_dir`; the worktree and HOME go in a scratch dir under SCRATCH_ROOT."""

    run_dir: Path
    mirror: Path
    sha: str
    scratch_root: Path = SCRATCH_ROOT
    scratch: Path = field(init=False)
    base: str = field(init=False)  # what diff() compares against; moves when preflight commits
    # The files that tell git which repo and config to use, as create() left them (None: absent).
    _control: dict[Path, bytes | None] = field(init=False, default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        self.scratch = self.scratch_root / self.run_dir.name
        self.base = self.sha

    @property
    def repo(self) -> Path:
        """The run's own bare repo: its commit and history, and none of the mirror's refs."""
        return self.scratch / "repo.git"

    @property
    def workdir(self) -> Path:
        return self.scratch / "wt"

    @property
    def home(self) -> Path:
        return self.scratch / "home"

    @property
    def base_dir(self) -> Path:
        return self.scratch / "base"

    def checkout_base(self) -> Path:
        """A clean checkout of `base`, the commit the agent started from; for measuring it."""
        if not self.base_dir.exists():
            self._git("worktree", "add", "--detach", "--quiet", str(self.base_dir), self.base,
                      cwd=self.repo)  # fmt: skip
        return self.base_dir

    @property
    def after_dir(self) -> Path:
        return self.scratch / "after"

    def checkout_after(self, patch: Path) -> Path | None:
        """`base` with a saved diff.patch applied: the agent's result, without what git ignores.

        None if the patch is missing or doesn't apply.
        """
        if self.after_dir.exists():
            return self.after_dir
        if not patch.is_file():
            return None
        self._git("worktree", "add", "--detach", "--quiet", str(self.after_dir), self.base,
                  cwd=self.repo)  # fmt: skip
        if patch.stat().st_size:
            try:
                self._git("apply", "--binary", str(patch.resolve()), cwd=self.after_dir)
            except subprocess.CalledProcessError:
                self._git("worktree", "remove", "--force", str(self.after_dir), cwd=self.repo)
                return None
        return self.after_dir

    def create(self) -> None:
        ensure_private(self.scratch_root)
        if self.run_dir.exists() or self.scratch.exists():
            self.destroy(keep_home=False)
            shutil.rmtree(self.run_dir, ignore_errors=True)
        self.run_dir.mkdir(parents=True)
        for d in (".config", ".local/share", ".cache", ".local/state"):
            (self.home / d).mkdir(parents=True)
        # Not a worktree of the mirror: its other refs let agents read other arms' code with
        # `git branch -a` or `git show <ref>:<file>`. The run's repo gets only the commit
        # and its history, and no refs: the worktree's HEAD keeps the objects alive.
        git("init", "--bare", "--quiet", str(self.repo))
        git("push", "--quiet", "--no-verify", str(self.repo), f"{self.sha}:refs/th/run",
            cwd=self.mirror)  # fmt: skip
        git("worktree", "add", "--detach", "--quiet", str(self.workdir), self.sha, cwd=self.repo)
        git("update-ref", "-d", "refs/th/run", cwd=self.repo)
        self._control = {p: p.read_bytes() if p.is_file() else None for p in self._control_paths()}

    def _control_paths(self) -> list[Path]:
        admin = self.repo / "worktrees" / self.workdir.name
        return [
            self.workdir / ".git",
            self.repo / "config",
            self.repo / "commondir",
            self.repo / "info" / "attributes",
            admin / "gitdir",
            admin / "commondir",
            admin / "config.worktree",
        ]

    def _restore_control(self) -> None:
        """Put back the files create() saved, so host git reads our config, not the agent's.

        A container run mounts the whole scratch dir, so the agent can point git at commands
        (a filter, fsmonitor, a hook) that host git would then run. Raises if a dir on the way
        to those files is a symlink, as writing there could land outside the scratch dir.
        """
        for path, data in self._control.items():
            for d in (self.scratch / rel for rel in path.relative_to(self.scratch).parents):
                if d.is_symlink():
                    raise RuntimeError(f"the agent replaced {d} with a symlink")
            if path.is_symlink() or path.is_file():
                path.unlink()  # a symlink itself, never its target
            elif path.is_dir():
                shutil.rmtree(path)
            if data is not None:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)

    def _git(self, *args: str, cwd: Path, strip: bool = True) -> str:
        """git on the run's repo, after putting back its control files; see _restore_control."""
        self._restore_control()
        out = subprocess.run(
            ["git", *SAFE_GIT, *args], cwd=cwd, check=True, capture_output=True, text=True
        ).stdout
        return out.strip() if strip else out

    def intact(self) -> bool:
        """True if the workdir is still this run's checkout. An agent can delete it or its .git."""
        # Checked before restoring, which would put back a deleted workdir or .git and so
        # count a run whose agent broke its checkout as fine.
        if not self.workdir.is_dir() or not os.path.lexists(self.workdir / ".git"):
            return False
        try:
            top = self._git("rev-parse", "--show-toplevel", cwd=self.workdir)
        except (RuntimeError, OSError, subprocess.CalledProcessError):
            return False
        return Path(top).resolve() == self.workdir.resolve()

    def diff(self) -> str:
        self._git("add", "-A", cwd=self.workdir)
        # No strip: it would drop trailing blank context lines (" "), and `git apply` then
        # calls the patch corrupt.
        return self._git(
            "diff", "--cached", "--binary", *NO_DRIVERS, self.base, cwd=self.workdir, strip=False
        )

    def _untracked(self) -> set[str]:
        # No exclude rules, so ignored files (caches, build output) are listed too.
        out = self._git("ls-files", "--others", "-z", cwd=self.workdir)
        return {p for p in out.split("\0") if p}

    @contextlib.contextmanager
    def no_new_files(self) -> Iterator[None]:
        """Delete untracked files created inside the block, e.g. by `verify`'s test run."""
        before = self._untracked()
        try:
            yield
        finally:
            for rel in self._untracked() - before:
                path = self.workdir / rel
                path.unlink(missing_ok=True)
                for parent in path.parents:
                    if parent == self.workdir:
                        break
                    with contextlib.suppress(OSError):  # not empty: something else lives there
                        parent.rmdir()

    def numstat_with_paths(self) -> tuple[int, int, int, list[str]]:
        """(files, insertions, deletions, paths) of the agent's changes; call after diff()."""
        out = self._git("diff", "--cached", "--numstat", *NO_DRIVERS, self.base, cwd=self.workdir)
        return parse_numstat_with_paths(out)

    def numstat(self) -> tuple[int, int, int]:
        """(files, insertions, deletions) of the agent's changes; call after diff()."""
        files, ins, dels, _ = self.numstat_with_paths()
        return files, ins, dels

    def destroy(self, keep_home: bool) -> None:
        if keep_home and self.home.exists():
            shutil.rmtree(self.run_dir / "home", ignore_errors=True)
            self.run_dir.mkdir(parents=True, exist_ok=True)
            shutil.move(self.home, self.run_dir / "home")
        shutil.rmtree(self.scratch, ignore_errors=True)
