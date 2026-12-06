from __future__ import annotations

import shutil
import subprocess
from abc import ABC, abstractmethod
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from tokendiff.config import Profile
from tokendiff.usage import ParsedRun


def copy_skills(profile: Profile, dest: Path) -> None:
    for skill in profile.skills:
        shutil.copytree(skill, dest / skill.name, dirs_exist_ok=True)


def bare_model(model: str) -> str:
    return model.split("/", 1)[-1]


def read_version(argv: list[str]) -> str:
    out = subprocess.run(argv, capture_output=True, text=True, check=True)
    # Some harnesses (pi) print their version to stderr.
    return (out.stdout.strip() or out.stderr.strip()).splitlines()[0]


@dataclass(frozen=True)
class Invocation:
    model: str  # provider/model
    prompt: str
    profile: Profile
    home: Path  # isolated HOME for this run
    workdir: Path
    harness_version: str = ""  # as `--version` printed it
    # What to send as the model ID when it isn't the bare model: a Bedrock inference
    # profile ARN. See bedrock.ensure_profile.
    target: str = ""


class Adapter(ABC):
    name: str
    binary: str
    providers: frozenset[str] | None = None  # None: any provider
    can_pin_upstream = False  # see pin_upstream

    @cache  # noqa: B019 - adapters are long-lived singletons
    def version(self) -> str:
        return read_version([self.binary, "--version"])

    def supports(self, model: str) -> bool:
        return self.providers is None or model.split("/", 1)[0] in self.providers

    @abstractmethod
    def config_dir(self, home: Path) -> Path:
        """The harness's config dir inside the isolated `home`."""

    def cache_env(self, mode: str) -> dict[str, str] | None:
        """Env vars that set prompt-cache `mode`, or None if this harness can't do it."""
        return {} if mode == "default" else None

    def env(self, home: Path) -> dict[str, str]:
        """Extra env vars that point the harness at its isolated config dir."""
        return {}

    def route(self, model: str, env: dict[str, str], target: str = "") -> None:  # noqa: B027
        """Point the harness at `model`'s provider by editing the run env in place.

        `target` is Invocation.target.
        """

    def pin_upstream(self, home: Path, model: str, slug: str) -> None:
        """Configure the harness so OpenRouter sends `model`'s requests only to `slug`."""
        raise NotImplementedError(f"{self.name} can't pin an OpenRouter upstream")

    @abstractmethod
    def install_profile(self, inv: Invocation) -> None:
        """Write the profile's skills, settings and instructions into the isolated config dir."""

    def system_args(self, inv: Invocation, append: str, replace: str) -> list[str]:
        """`[flag, text]` for the profile's system prompt, using the harness's own flag names."""
        p = inv.profile
        if not p.system:
            return []
        return [append if p.spec.system_prompt == "append" else replace, p.system]

    def extra_args(self, inv: Invocation) -> list[str]:
        return list(inv.profile.spec.extra_args.get(self.name, []))

    @abstractmethod
    def command(self, inv: Invocation) -> list[str]: ...

    @abstractmethod
    def parse(self, events: Iterable[dict], model: str) -> ParsedRun:
        """Usage per model. `model` is the requested one, used when events don't name a model."""

    def parse_events(self, events: Iterable[dict], model: str, cache: str = "default") -> ParsedRun:
        """Parse events with the run's cache mode; adapters that need `cache` override this."""
        return self.parse(events, model)
