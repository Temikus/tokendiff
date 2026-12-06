"""Run commands in their own process group, so nothing they start outlives them."""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from tokendiff.sandbox import Sandbox

KILL_GRACE_S = 5

# Set by stop_all() on Ctrl-C. Our children run in their own session, so the terminal's
# SIGINT never reaches them.
stopping = threading.Event()
_live: set[subprocess.Popen] = set()
_live_lock = threading.Lock()


class Interrupted(Exception):
    """A command was stopped, or refused to start, because `th` is shutting down."""


def stop_all() -> None:
    """Stop starting commands, and SIGTERM the groups of those running."""
    stopping.set()
    with _live_lock:
        for proc in _live:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(proc.pid, signal.SIGTERM)


def _group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        # macOS returns EPERM when only zombies are left in the group.
        return False
    return True


def _kill_group(proc: subprocess.Popen) -> None:
    """SIGTERM the process group, then SIGKILL whatever is still alive after a grace period."""
    pgid = proc.pid
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pgid, signal.SIGTERM)
    deadline = time.monotonic() + KILL_GRACE_S
    while time.monotonic() < deadline:
        proc.poll()  # reap the leader so it doesn't linger as a zombie
        if not _group_alive(pgid):
            break
        time.sleep(0.1)
    else:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(pgid, signal.SIGKILL)
    proc.wait()


def run_group(args: list[str] | str, timeout: int, **popen) -> int | None:
    """Run in a new process group and return the exit code, or None on timeout.

    The whole group is killed afterwards, so tool processes the agent started
    can't keep running (and spending tokens) after the run ends. Processes that
    start their own session escape this. Raises Interrupted once stop_all() has run.
    """
    with _live_lock:
        if stopping.is_set():
            raise Interrupted
        proc = subprocess.Popen(args, start_new_session=True, stdin=subprocess.DEVNULL, **popen)
        _live.add(proc)
    try:
        code = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        code = None
    finally:
        _kill_group(proc)
        with _live_lock:
            _live.discard(proc)
    if stopping.is_set():
        raise Interrupted
    return code


def shell(
    cmd: str, cwd: Path, env: dict[str, str], log: Path, timeout: int, box: Sandbox | None = None
) -> bool:
    """Run `cmd` with sh, inside `box` if given."""
    args: str | list[str] = cmd
    if box:
        args, env = box.wrap(["sh", "-c", cmd], cwd, env)
    with log.open("a") as f:
        f.write(f"$ {cmd}\n")
        f.flush()
        code: int | None = None
        try:
            code = run_group(
                args, timeout, shell=not box, cwd=cwd, env=env, stdout=f, stderr=subprocess.STDOUT
            )
        finally:
            # A normal exit (0..127) already triggered `--rm`; only a timeout, signal or
            # interrupt can leave a container running behind the killed client process.
            if box and (code is None or code < 0 or code >= 128):
                box.cleanup()
        if code is None:
            f.write("\n[tokendiff] timed out\n")
    return code == 0
