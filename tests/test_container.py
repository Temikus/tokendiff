"""Runs in the real agents image (`just image`). Skipped without it, unless TD_REQUIRE_DOCKER=1.

Uses the same engine as `th run`: Docker, or Apple's `container` (see sandbox.engine).
"""

import dataclasses
import json
import os
import subprocess
from pathlib import Path

import pytest
from test_runner import AGENT, ScriptAdapter, spec

from tokendiff import envvars
from tokendiff.config import Task
from tokendiff.runner import execute
from tokendiff.sandbox import _bin, engine, inspect

IMAGE = envvars.get("TEST_IMAGE", "token-harness-agents:1")


def _image():
    try:
        return inspect(IMAGE)
    except RuntimeError:
        if envvars.get("REQUIRE_DOCKER"):
            raise
        return None


image = _image()
pytestmark = [
    pytest.mark.container,
    pytest.mark.skipif(image is None, reason=f"no docker image {IMAGE}"),
]

HOST = {
    "PATH": os.environ.get("PATH", ""),
    "HOME": os.environ.get("HOME", ""),
    "SECRET": "s",
    "ANTHROPIC_API_KEY": "sk-test-secret",
}


class InImage(ScriptAdapter):
    def command(self, inv):
        return ["python3", "-c", AGENT, self.mode]


class IgnoresTerm(InImage):
    """Like a livelocked agent: SIGTERM doesn't end it, so `--rm` never fires."""

    def command(self, inv):
        hang = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)"
        return ["python3", "-c", hang]


def run(toy_repo, tmp_path, mode="ok", task=None, adapter=None):
    s = spec(toy_repo, tmp_path, task=task)
    s = dataclasses.replace(s, container=image.ref, container_digest=image.digest)
    adapter = adapter or InImage(mode)
    return execute(s, adapter, tmp_path / "runs", host_env=HOST, keep=True)


def leftovers(run_id: str) -> str:
    if engine() == "docker":
        argv = [_bin(), "ps", "-aq", "--filter", f"name=th-{run_id}"]
    else:  # `container ls -q` lists IDs, and the ID is the name we gave it.
        argv = [_bin(), "ls", "-a", "-q"]
    out = subprocess.run(argv, capture_output=True, text=True, check=True).stdout
    return " ".join(n for n in out.split() if n.startswith(f"th-{run_id}"))


def test_agent_and_verify_run_in_the_image(toy_repo, tmp_path):
    verify = 'test "$(uname -s)" = Linux && grep -q agent n.txt'
    task = Task(prompt="go", setup="uname -s > os.txt", verify=verify)
    rec, parsed = run(toy_repo, tmp_path, task=task)

    run_dir = Path(rec.run_dir)
    assert (rec.status, rec.exit_code, rec.verify_passed) == ("ok", 0, True), rec.error
    assert "+Linux" in (run_dir / "diff.patch").read_text()  # setup ran in the image too
    assert "+agent was here" in (run_dir / "diff.patch").read_text()
    seen = json.loads((run_dir / "home/seen.json").read_text())
    assert seen["log"] == ["c10", "c9"]  # git works through the mounted mirror
    env = json.loads((run_dir / "home/env.json").read_text())
    assert env["HOME"].endswith(f"{rec.run_id}/home")
    assert env["TMPDIR"].endswith(f"{rec.run_id}/tmp")
    assert (env["ANTHROPIC_API_KEY"], env["SECRET"]) == ("sk-test-secret", None)
    assert (run_dir / "home/seen.json").stat().st_uid == os.getuid()
    assert "sk-test-secret" not in (run_dir / "meta.json").read_text()
    assert leftovers(rec.run_id) == ""


def test_timeout_leaves_no_container(toy_repo, tmp_path):
    rec, _ = run(toy_repo, tmp_path, mode="sleep", task=Task(prompt="go", timeout=3))
    assert rec.status == "timeout"
    assert leftovers(rec.run_id) == ""


def test_timeout_after_setup_leaves_no_container(toy_repo, tmp_path):
    # Setup's cleanup runs after the agent's container is named but before it starts.
    task = Task(prompt="go", setup="true", timeout=2)
    rec, _ = run(toy_repo, tmp_path, task=task, adapter=IgnoresTerm("sleep"))
    assert rec.exit_code is None  # timed out; no tokens spent, so classed infra_error
    assert leftovers(rec.run_id) == ""
