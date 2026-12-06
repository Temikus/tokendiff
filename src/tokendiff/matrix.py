"""Expand an experiment into concrete, shuffled run specs."""

from __future__ import annotations

import hashlib
import itertools
import random
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path

from tokendiff import sandbox
from tokendiff.adapters.base import Adapter
from tokendiff.config import (
    Experiment,
    Metric,
    Preflight,
    Profile,
    Task,
    dir_hash,
    load_profile,
    load_task,
)
from tokendiff.openrouter import choose_upstream, is_openrouter
from tokendiff.refs import ResolvedRef, mirror, resolve


@dataclass(frozen=True)
class RunSpec:
    experiment: str
    repo: str
    mirror: Path
    ref: str
    sha: str
    harness: str
    harness_version: str
    model: str
    profile: Profile
    repeat: int
    task: Task
    harness_config: Path | None = None  # <--harness-config>/<harness>, if present
    harness_config_hash: str = ""
    cache: str = "default"
    preflight: str = "none"  # name from the experiment; only a label
    preflight_spec: Preflight = field(default_factory=Preflight)
    preflight_hash: str = ""  # Preflight.digest; "" when it changes nothing
    upstream_pin: str = ""  # OpenRouter upstream slug the run is pinned to, if any
    container: str = ""  # image reference the experiment names; see sandbox.py
    container_digest: str = ""  # the image ID behind it; not in the run ID, see cli._plan
    # ARN of the tagged Bedrock inference profile to call the model through. Not in the run
    # ID: it changes who is billed, not what the agent does. See cli._bedrock.
    inference_profile: str = ""
    # Measurements of the code, not inputs to the agent, so not part of the run ID.
    metrics: Mapping[str, Metric] = field(default_factory=dict)

    @cached_property
    def run_id(self) -> str:
        key = "\0".join(
            [
                self.experiment,
                self.repo,
                self.sha,
                self.harness,
                self.harness_version,
                self.model,
                self.profile.name,
                self.profile.hash,
                str(self.repeat),
                f"task={self.task.hash}",
                # Only appended when present, so IDs of runs without it stay the same.
                *([self.harness_config_hash] if self.harness_config_hash else []),
                *([f"cache={self.cache}"] if self.cache != "default" else []),
                *([f"preflight={self.preflight_hash}"] if self.preflight_hash else []),
                *([f"pin={self.upstream_pin}"] if self.upstream_pin else []),
                *([f"container={self.container}"] if self.container else []),
            ]
        )
        return hashlib.sha256(key.encode()).hexdigest()[:16]


@dataclass(frozen=True)
class Dropped:
    harness: str
    model: str
    reason: str


FILTER_KEYS = (
    "repo",
    "ref",
    "sha",
    "harness",
    "model",
    "profile",
    "task",
    "cache",
    "preflight",
    "repeat",
)


@dataclass
class Plan:
    specs: list[RunSpec]
    dropped: list[Dropped]
    refs: dict[str, list[ResolvedRef]]
    mirrors: dict[str, Path] = field(default_factory=dict)
    pins: dict[str, str] = field(default_factory=dict)  # model -> pinned upstream slug
    pins_kept: set[str] = field(default_factory=set)  # models whose pin came from earlier runs
    image: sandbox.Image | None = None

    def filter(self, only: list[str]) -> None:
        """Keep specs matching every `key=value` filter, e.g. `harness=pi`."""
        for f in only:
            key, _, val = f.partition("=")
            if key not in FILTER_KEYS:
                raise ValueError(f"cannot filter on {key!r}; choose from {FILTER_KEYS}")
            self.specs = [s for s in self.specs if _field(s, key) == val]


def _field(spec: RunSpec, key: str) -> str:
    if key in ("profile", "task"):
        return getattr(spec, key).name
    return str(getattr(spec, key))


def load_tasks(exp: Experiment) -> list[list[Task]]:
    """Each target's tasks, in target order. Two files with the same stem can't be told apart."""
    cache: dict[Path, Task] = {}
    by_name: dict[str, Path] = {}
    out: list[list[Task]] = []
    for t in exp.targets:
        out.append([])
        for path in t.tasks or exp.tasks:
            if path not in cache:
                cache[path] = load_task(path)
                if by_name.setdefault(cache[path].name, path) != path:
                    raise ValueError(f"tasks {by_name[cache[path].name]} and {path} share a name")
            out[-1].append(cache[path])
    return out


def _check_unique(specs: list[RunSpec]) -> None:
    """Refuse specs that share a run ID: they'd overwrite each other's results and run dir.

    The ID leaves out names (task, ref, preflight), so two of them that differ only in name
    collide: same-content tasks, one commit in two targets, or preflights that change nothing.
    """
    seen: dict[str, RunSpec] = {}
    for s in specs:
        if (o := seen.setdefault(s.run_id, s)) is not s:
            raise ValueError(
                f"run {s.run_id} is planned twice: task {o.task.name} at {o.ref} with preflight "
                f"{o.preflight}, and task {s.task.name} at {s.ref} with preflight {s.preflight}"
            )


def expand(
    exp: Experiment,
    adapters: Mapping[str, Adapter],
    profiles_dir: Path,
    mirror_fn: Callable[[str], Path] = mirror,
    harness_config_dir: Path | None = None,
    choose_upstream_fn: Callable[[str], str] = choose_upstream,
    earlier_pins: Mapping[str, str] | None = None,
    inspect_fn: Callable[[str], sandbox.Image] | None = None,
) -> Plan:
    unknown = set(exp.harnesses) - set(adapters)
    if unknown:
        raise ValueError(f"unknown harness(es): {sorted(unknown)}; known: {sorted(adapters)}")

    profiles = [load_profile(profiles_dir, p) for p in exp.profiles]
    # Reuse an experiment's earlier pin, so resuming it can't land on a different upstream
    # (and new run IDs) just because OpenRouter's listing changed in between.
    earlier = earlier_pins or {}
    pinned = [m for m in exp.models if is_openrouter(m)] if exp.pin_upstream else []
    pins = {m: earlier.get(m) or choose_upstream_fn(m) for m in pinned}
    pins_kept = {m for m in pinned if m in earlier}
    # `run` scripts are found relative to TD_ROOT, the dir `tokendiff` runs from.
    preflights = [
        (name, pf, "" if pf.empty else pf.digest(Path.cwd())) for name, pf in exp.preflight.items()
    ]
    harness_config = {
        h: (d, dir_hash(d))
        for h in exp.harnesses
        if harness_config_dir and (d := harness_config_dir / h).is_dir()
    }
    image = (inspect_fn or sandbox.inspect)(exp.container) if exp.container else None
    # Per target, not per repo: two targets on one repo can pair different refs with different
    # tasks. `refs` merges them per repo, for display.
    refs: dict[str, list[ResolvedRef]] = {}
    mirrors: dict[str, Path] = {}
    targets: list[tuple[str, list[ResolvedRef], list[Task]]] = []
    for t, ts in zip(exp.targets, load_tasks(exp), strict=True):
        if t.repo not in mirrors:
            mirrors[t.repo] = mirror_fn(t.repo)
        rs = resolve(mirrors[t.repo], t.refs)
        shown = refs.setdefault(t.repo, [])
        shown += [r for r in rs if r not in shown]
        targets.append((t.repo, rs, ts))

    specs: list[RunSpec] = []
    dropped: list[Dropped] = []
    for h in exp.harnesses:
        adapter = adapters[h]
        cache_modes = []
        version = None  # read once, and only for harnesses with runs left after drops
        for c in exp.cache:
            if adapter.cache_env(c) is None:
                dropped.append(Dropped(h, "-", f"{h} can't set prompt caching to {c}"))
            else:
                cache_modes.append(c)
        for model in exp.models:
            if not adapter.supports(model):
                dropped.append(Dropped(h, model, f"{h} does not support provider of {model}"))
                continue
            if model in pins and not adapter.can_pin_upstream:
                dropped.append(Dropped(h, model, f"{h} can't pin an OpenRouter upstream"))
                continue
            for repo, rs, ts in targets:
                for r in rs:
                    combos = itertools.product(
                        ts, profiles, cache_modes, preflights, range(exp.repeats)
                    )
                    for task, p, c, (pf_name, pf, pf_hash), i in combos:
                        if version is None:
                            version = image.version(adapter.binary) if image else adapter.version()
                        hc_dir, hc_hash = harness_config.get(h, (None, ""))
                        specs.append(
                            RunSpec(
                                experiment=exp.name,
                                repo=repo,
                                mirror=mirrors[repo],
                                ref=r.label,
                                sha=r.sha,
                                harness=h,
                                harness_version=version,
                                model=model,
                                profile=p,
                                repeat=i,
                                task=task,
                                harness_config=hc_dir,
                                harness_config_hash=hc_hash,
                                cache=c,
                                preflight=pf_name,
                                preflight_spec=pf,
                                preflight_hash=pf_hash,
                                upstream_pin=pins.get(model, ""),
                                metrics=exp.metrics,
                                container=image.ref if image else "",
                                container_digest=image.digest if image else "",
                            )
                        )
    _check_unique(specs)
    # Shuffle so slow drift (API load, time of day) does not land on a single cell.
    random.Random(exp.seed).shuffle(specs)
    if exp.order == "blocked":
        specs.sort(key=lambda s: s.repeat)  # stable, so each block keeps its shuffled order
    return Plan(specs, dropped, refs, mirrors, pins, pins_kept, image)
