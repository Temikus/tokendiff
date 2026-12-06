"""Run agent steps in a pinned image (Docker or Apple's `container`) instead of on the host."""

from __future__ import annotations

import contextlib
import itertools
import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from tokendiff import envvars
from tokendiff.adapters.base import read_version

# Host paths and the host shell mean nothing inside the image. TMPDIR is the run's own, in a
# mounted dir, so it passes.
HOST_ONLY = ("PATH", "SHELL")
HOST_ONLY_PREFIXES = ("MISE_",)
DOCKER_CLIENT_ENV = ("DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG")


ENGINES = ("docker", "container")
# Apple's `container` can't run an image by digest, so `inspect` tags each one it pins.
PINNED = "tokendiff-pinned"

CLEANUP_TRIES = 3
CLEANUP_WAIT_S = 2.0
CLEANUP_TIMEOUT_S = 60


def engine() -> str:
    """TD_CONTAINER_ENGINE (or TH_) if set, else docker if installed, else Apple's `container`."""
    if e := envvars.get("CONTAINER_ENGINE"):
        if e not in ENGINES:
            raise RuntimeError(f"TD_CONTAINER_ENGINE={e!r}: use one of {', '.join(ENGINES)}")
        return e
    return "container" if not shutil.which("docker") and shutil.which("container") else "docker"


def _bin() -> str:
    # Absolute, so it doesn't depend on the PATH of the run env.
    return shutil.which(engine()) or engine()


def run_ref(digest: str) -> str:
    """What `run` takes to start exactly the image with this digest."""
    return digest if engine() == "docker" else f"{PINNED}:{digest.removeprefix('sha256:')}"


def _run_flags() -> list[str]:
    # `container` VMs get 1 GB by default, too little for an agent plus the task's tests.
    return [] if engine() == "docker" else ["--progress", "none", "--memory", "4g"]


@dataclass(frozen=True)
class Image:
    ref: str  # as the experiment names it, e.g. token-harness-agents:1
    digest: str  # image ID; what runs actually use

    def version(self, binary: str) -> str:
        try:
            argv = [_bin(), "run", "--rm", *_run_flags(), run_ref(self.digest), binary, "--version"]
            return read_version(argv)
        except (OSError, subprocess.CalledProcessError) as e:
            raise RuntimeError(f"`{binary} --version` failed in image {self.ref}: {e}") from e


def inspect(ref: str) -> Image:
    docker = engine() == "docker"
    fmt = ["--format", "{{.Id}}"] if docker else []
    try:
        out = subprocess.run(
            [_bin(), "image", "inspect", *fmt, ref], capture_output=True, text=True, check=True
        ).stdout
        if docker:
            return Image(ref, out.strip())
        digest = json.loads(out)[0]["configuration"]["descriptor"]["digest"]
        subprocess.run(
            [_bin(), "image", "tag", ref, run_ref(digest)], capture_output=True, check=True
        )
    except (OSError, subprocess.CalledProcessError, ValueError, LookupError) as e:
        raise RuntimeError(f"no {engine()} image {ref}; build it with `just image`") from e
    return Image(ref, digest)


class Sandbox:
    """Wraps commands in `<engine> run`, with `mounts` at the same paths as on the host."""

    def __init__(self, image: str, mounts: Iterable[Path], name: str, host: Mapping[str, str]):
        self.image, self.mounts, self.name = image, list(mounts), name
        real_home = host.get("HOME", str(Path.home()))
        self.client_env = {k: host[k] for k in DOCKER_CLIENT_ENV if k in host}
        self.client_env.setdefault("DOCKER_CONFIG", f"{real_home}/.docker")
        self._n = itertools.count()
        self._names: list[str] = []

    def wrap(
        self, argv: list[str], cwd: Path, env: Mapping[str, str]
    ) -> tuple[list[str], dict[str, str]]:
        """`<engine> run` argv for `argv`, and the env to run it with.

        Env goes by name only (`-e NAME`): the engine reads the value from its own env, so keys
        never land in argv or meta.json.
        """
        name = f"{self.name}-{next(self._n)}"
        self._names.append(name)
        names = [k for k in env if k not in HOST_ONLY and not k.startswith(HOST_ONLY_PREFIXES)]
        out = [_bin(), "run", "--rm", "--init", *_run_flags(), "--name", name]
        out += ["--user", f"{os.getuid()}:{os.getgid()}", "-w", str(cwd)]
        for m in self.mounts:
            out += ["-v", f"{m}:{m}"]
        for k in names:
            out += ["-e", k]
        out += ["-e", "SHELL=/bin/bash", run_ref(self.image), *argv]
        return out, dict(env) | self.client_env

    def cleanup(self) -> None:
        """Remove this run's containers. Killing `<engine> run` doesn't stop its container.

        Names stay registered: the agent's is wrapped before setup runs, but starts after
        setup's cleanup, so clearing them would leak the agent's container on a timeout.
        """
        left: list[str] = []
        for attempt in range(CLEANUP_TRIES):
            left = self._existing()
            if not left:
                return
            if attempt:
                time.sleep(CLEANUP_WAIT_S)
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                subprocess.run(
                    [_bin(), "rm", "-f", *left],
                    capture_output=True,
                    env=os.environ | self.client_env,
                    check=False,
                    timeout=CLEANUP_TIMEOUT_S,
                )
        if left := self._existing():
            print(f"tokendiff: could not remove containers {' '.join(left)}", file=sys.stderr)

    def _existing(self) -> list[str]:
        """This run's containers the engine still has; all of them if it can't list."""
        if not self._names:
            return []
        if engine() == "docker":
            argv = [_bin(), "ps", "-a", "--format", "{{.Names}}", "--filter", f"name={self.name}-"]
        else:  # `container ls -q` lists IDs, and the ID is the name we gave it.
            argv = [_bin(), "ls", "-a", "-q"]
        try:
            out = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                env=os.environ | self.client_env,
                check=True,
                timeout=CLEANUP_TIMEOUT_S,
            ).stdout
        except (OSError, subprocess.SubprocessError):
            return list(self._names)
        found = set(out.split())
        return [n for n in self._names if n in found]
