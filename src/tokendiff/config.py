"""Experiment, task and profile definitions loaded from disk."""

from __future__ import annotations

import hashlib
import json
import re
import shlex
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from tokendiff import envvars


class GlobRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    glob: str


class RangeRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    range: str
    sample: int | None = Field(default=None, ge=1)


RefSelector = str | GlobRef | RangeRef

# Prompt caching: the harness default, off, or longer retention. See Adapter.cache_env.
CacheMode = Literal["default", "off", "long"]


class Target(BaseModel):
    model_config = ConfigDict(extra="forbid")
    repo: str
    refs: list[RefSelector] = Field(default_factory=lambda: ["HEAD"])
    tasks: list[Path] | None = None  # this repo's tasks; default: the experiment's


class RetryPolicy(BaseModel):
    """Re-run a session that ended on a failed API request, waiting longer each time."""

    model_config = ConfigDict(extra="forbid")
    retries: int = Field(default=0, ge=0)  # 0 turns retrying off
    backoff: float = Field(default=30, ge=0)  # seconds before the first retry; doubles after
    max_backoff: float = Field(default=600, ge=0)


class Preflight(BaseModel):
    """A change made to the repo before a run, e.g. deleting CLAUDE.md. See preflight.py."""

    model_config = ConfigDict(extra="forbid")
    remove: list[str] = Field(default_factory=list)  # globs from the repo root
    run: str | None = None  # shell command in the worktree, after `remove`

    @field_validator("remove")
    @classmethod
    def _inside_repo(cls, v: list[str]) -> list[str]:
        for pattern in v:
            if pattern.startswith("/") or ".." in Path(pattern).parts:
                raise ValueError(f"remove pattern must stay inside the repo: {pattern!r}")
        return v

    @property
    def empty(self) -> bool:
        return not self.remove and not self.run

    def scripts(self, root: Path) -> list[Path]:
        """Files under `root` (TD_ROOT; TH_ROOT too) that `run` names: `$TD_ROOT/scripts/x.sh`,
        or a bare `x.sh` found in `root/scripts`, on PATH for the command (workspace.tool_env)."""
        if not self.run:
            return []
        cmd = self.run
        for var in envvars.names("ROOT"):
            cmd = cmd.replace("${" + var + "}", str(root)).replace("$" + var, str(root))
        try:
            words = shlex.split(cmd)
        except ValueError:
            words = cmd.split()
        found = []
        for w in words:
            for p in (Path(w), root / "scripts" / w):
                if p.is_file() and p.is_relative_to(root) and p not in found:
                    found.append(p)
                    break
        return found

    def digest(self, root: Path) -> str:
        """Hash of what this preflight does, including the contents of its scripts."""
        h = hashlib.sha256(json.dumps(self.model_dump(), sort_keys=True).encode())
        for f in self.scripts(root):
            h.update(b"\0" + f.read_bytes())
        return h.hexdigest()[:12]


class Metric(BaseModel):
    """A command that measures the code, e.g. its complexity. See metrics.py for the contract."""

    model_config = ConfigDict(extra="forbid")
    run: str
    # repo: the whole checkout, once per commit. touched: only the files the agent changed.
    # after: the whole checkout with the agent's diff.patch applied.
    scope: Literal["repo", "touched", "after"] = "repo"


METRIC_NAME = re.compile(r"^[A-Za-z0-9_-]+$")  # so `name.key` can't be misread


class Experiment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    task: Path | None = None  # shorthand for a one-item `tasks`
    tasks: list[Path] = Field(default_factory=list)
    targets: list[Target]
    harnesses: list[str]
    models: list[str]
    profiles: list[str] = Field(default_factory=lambda: ["baseline"])
    repeats: int = Field(default=1, ge=1)
    jobs: int = Field(default=1, ge=1)
    seed: int = 0
    # blocked: one run of every cell per repeat, so a stop part-way leaves the cells balanced.
    order: Literal["shuffled", "blocked"] = "shuffled"
    passthrough_env: list[str] = Field(default_factory=list)
    cache: list[CacheMode] = Field(default_factory=lambda: ["default"])
    retry: RetryPolicy = Field(default_factory=RetryPolicy)
    preflight: dict[str, Preflight] = Field(default_factory=lambda: {"none": Preflight()})
    # Send each OpenRouter model's requests to one upstream only; see openrouter.choose_upstream.
    pin_upstream: bool = False
    # Docker image to run the agent and the task's commands in, e.g. token-harness-agents:1.
    container: str | None = None
    # Run on this machine's harnesses instead. Not in the run ID: no `container` already says so.
    local: bool = False
    metrics: dict[str, Metric] = Field(default_factory=dict)  # not part of run IDs

    @field_validator("metrics", mode="before")
    @classmethod
    def _metric_shorthand(cls, v):
        # `ccn: some command` means `ccn: {run: some command}`.
        if isinstance(v, dict):
            return {k: {"run": x} if isinstance(x, str) else x for k, x in v.items()}
        return v

    @field_validator("metrics")
    @classmethod
    def _metric_names(cls, v: dict[str, Metric]) -> dict[str, Metric]:
        for name in v:
            if not METRIC_NAME.match(name):
                raise ValueError(f"metric name {name!r} may only use letters, digits, _ and -")
        return v

    @model_validator(mode="after")
    def _task_list(self):
        if self.task is not None:
            if self.tasks:
                raise ValueError("give either `task` or `tasks`, not both")
            self.tasks = [self.task]
        if not self.tasks and not all(t.tasks for t in self.targets):
            raise ValueError("no task: set `task`, `tasks`, or `tasks` on every target")
        return self

    @model_validator(mode="after")
    def _where_it_runs(self):
        # Host harnesses update on their own, so running on them must be a choice.
        if self.container and self.local:
            raise ValueError("give either `container` or `local: true`, not both")
        if not self.container and not self.local:
            raise ValueError(
                "set `container:` to an image (see `just image`), "
                "or `local: true` to run this machine's harnesses"
            )
        return self

    @field_validator("cache", mode="before")
    @classmethod
    def _yaml_booleans(cls, v):
        # YAML reads a bare `off` as false and `on` as true.
        if isinstance(v, list):
            return [
                {False: "off", True: "default"}.get(x, x) if isinstance(x, bool) else x for x in v
            ]
        return v

    @field_validator("preflight", mode="before")
    @classmethod
    def _null_preflight(cls, v):
        # `original:` with no value means "leave the repo as it is".
        if isinstance(v, dict):
            return {k: {} if x is None else x for k, x in v.items()}
        return v

    @field_validator("preflight")
    @classmethod
    def _some_preflight(cls, v: dict[str, Preflight]) -> dict[str, Preflight]:
        if not v:
            raise ValueError("preflight needs at least one entry; omit it to leave repos as-is")
        return v


class Task(BaseModel):
    prompt: str
    setup: str | None = None
    verify: str | None = None
    # must_fail: refuse to run the agent if `verify` already passes (the task is already done).
    verify_before: Literal["must_fail", "ignore"] = "must_fail"
    timeout: int = 1800
    name: str = ""  # task file stem; "" for tasks built in code
    hash: str = ""  # of the file; part of the run ID, so editing a task re-runs it


class ProfileSpec(BaseModel):
    """Contents of `profile.yaml`."""

    model_config = ConfigDict(extra="forbid")
    system_prompt: Literal["append", "replace"] = "append"
    extra_args: dict[str, list[str]] = Field(default_factory=dict)
    env: dict[str, str] = Field(default_factory=dict)


class Profile(BaseModel):
    name: str
    path: Path | None
    spec: ProfileSpec = Field(default_factory=ProfileSpec)
    system: str | None = None
    instructions: str | None = None
    skills: list[Path] = Field(default_factory=list)
    hash: str

    def override(self, harness: str, filename: str) -> Path | None:
        if self.path is None:
            return None
        p = self.path / "overrides" / harness / filename
        return p if p.is_file() else None


def load_experiment(path: Path) -> Experiment:
    return Experiment.model_validate(yaml.safe_load(path.read_text()))


def load_task(path: Path) -> Task:
    text = path.read_text()
    meta: dict = {}
    if text.startswith("---\n"):
        _, front, text = text.split("---\n", 2)
        meta = yaml.safe_load(front) or {}
    digest = hashlib.sha256(path.read_bytes()).hexdigest()[:12]
    return Task(prompt=text.strip(), name=path.stem, hash=digest, **meta)


def dir_hash(root: Path) -> str:
    h = hashlib.sha256()
    for f in sorted(p for p in root.rglob("*") if p.is_file()):
        h.update(str(f.relative_to(root)).encode())
        h.update(b"\0")
        h.update(f.read_bytes())
    return h.hexdigest()[:12]


def load_profile(profiles_dir: Path, name: str) -> Profile:
    path = profiles_dir / name
    # git doesn't track empty dirs, so an empty baseline must hash like a missing one,
    # or run IDs would differ between checkouts.
    empty = path.is_dir() and not any(f.is_file() for f in path.rglob("*"))
    if name == "baseline" and (empty or not path.is_dir()):
        return Profile(name=name, path=None, hash="baseline")
    if not path.is_dir():
        raise FileNotFoundError(f"profile not found: {path}")

    def read(fname: str) -> str | None:
        f = path / fname
        return f.read_text() if f.is_file() else None

    spec_text = read("profile.yaml")
    skills_dir = path / "skills"
    return Profile(
        name=name,
        path=path,
        spec=ProfileSpec.model_validate(yaml.safe_load(spec_text) or {})
        if spec_text
        else ProfileSpec(),
        system=read("system.md"),
        instructions=read("instructions.md"),
        skills=sorted(d for d in skills_dir.iterdir() if (d / "SKILL.md").is_file())
        if skills_dir.is_dir()
        else [],
        hash=dir_hash(path),
    )
