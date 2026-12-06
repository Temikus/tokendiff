import fcntl
import json
import os
import shutil
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tokendiff import bedrock

ROOT = Path(__file__).parents[1]


def sh(cwd: Path, *args: str) -> str:
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def _shared_dir(tmp_path_factory) -> Path:
    """A directory shared by all xdist workers of this pytest run."""
    base = tmp_path_factory.getbasetemp()
    root = base.parent if os.environ.get("PYTEST_XDIST_WORKER") else base
    d = root / "_shared"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _build_once(shared: Path, key: str, build) -> Path:
    dest = shared / key
    done = shared / f".{key}.done"
    with (shared / f".{key}.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not done.exists():
            build(dest)
            done.write_text("ok")
    return dest


@pytest.fixture(scope="session")
def _toy_template(tmp_path_factory) -> Path:
    shared = _shared_dir(tmp_path_factory)

    def build(repo: Path) -> None:
        repo.mkdir()
        sh(repo, "git", "init", "-q", "-b", "main")
        sh(repo, "git", "config", "user.email", "t@example.com")
        sh(repo, "git", "config", "user.name", "t")
        for i in range(1, 11):
            (repo / "n.txt").write_text(str(i))
            sh(repo, "git", "add", ".")
            sh(repo, "git", "commit", "-q", "-m", f"c{i}")
            if i == 1:
                sh(repo, "git", "tag", "v0")
            if i == 6:
                sh(repo, "git", "tag", "v1")
                sh(repo, "git", "branch", "release/a")
        sh(repo, "git", "branch", "release/b")

    return _build_once(shared, "toy-template", build)


@pytest.fixture
def toy_repo(tmp_path: Path, _toy_template: Path) -> Path:
    """10 commits on main; tags v0 (c1), v1 (c6); branches release/a (c6), release/b (c10)."""
    return Path(shutil.copytree(_toy_template, tmp_path / "toy", symlinks=True))


# Answers from $AWS_STATE/state.json and appends each call's argv to $AWS_STATE/calls.jsonl.
FAKE_AWS = r"""
import json, os, sys
state_dir = os.environ["AWS_STATE"]
path = os.path.join(state_dir, "state.json")
state = json.load(open(path))
args = sys.argv[1:]
with open(os.path.join(state_dir, "calls.jsonl"), "a") as f:
    f.write(json.dumps(args) + "\n")
cmd = " ".join(args[:2])
def opt(name):
    return args[args.index(name) + 1]
if cmd == "configure export-credentials":
    if state.get("logged_out"):
        sys.exit("\nError loading SSO Token: Token for sandbox does not exist")
    state["serial"] = state.get("serial", 0) + 1
    out = {"AccessKeyId": f"AKIA{state['serial']}", "SecretAccessKey": "secret",
           "SessionToken": "token", "Expiration": state["expiration"]}
    if state.get("iam_user"):
        del out["SessionToken"], out["Expiration"]
elif cmd == "bedrock list-inference-profiles":
    out = {"inferenceProfileSummaries": state["profiles"]}
elif cmd == "bedrock get-inference-profile":
    ident = opt("--inference-profile-identifier")
    if not ident.startswith(("us.", "global.")):
        sys.exit("An error occurred (ResourceNotFoundException)")
    out = {"inferenceProfileArn": f"arn:aws:bedrock:us-west-2:1:inference-profile/{ident}"}
elif cmd == "bedrock create-inference-profile":
    arn = f"arn:aws:bedrock:us-west-2:1:application-inference-profile/p{len(state['profiles'])}"
    state["profiles"].append({"inferenceProfileName": opt("--inference-profile-name"),
                              "inferenceProfileArn": arn})
    out = {"inferenceProfileArn": arn}
else:
    sys.exit(f"unexpected: {args}")
json.dump(state, open(path, "w"))
print(json.dumps(out))
"""


class FakeAws:
    def __init__(self, root: Path):
        self.root = root

    def set(self, **changes) -> None:
        path = self.root / "state.json"
        path.write_text(json.dumps(json.loads(path.read_text()) | changes))

    def calls(self, command: str = "") -> list[list[str]]:
        path = self.root / "calls.jsonl"
        lines = path.read_text().splitlines() if path.exists() else []
        return [c for c in map(json.loads, lines) if " ".join(c[:2]).endswith(command)]


@pytest.fixture
def aws(tmp_path, monkeypatch) -> FakeAws:
    """A stand-in `aws` first on PATH, logged in, with no inference profiles yet.

    Real subprocesses and parsing run against it; only AWS itself is missing.
    """
    root = tmp_path / "aws"
    (root / "bin").mkdir(parents=True)
    exe = root / "bin" / "aws"
    exe.write_text(f"#!{sys.executable}\n{FAKE_AWS}")
    exe.chmod(0o755)
    later = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    (root / "state.json").write_text(json.dumps({"expiration": later, "profiles": []}))
    monkeypatch.setenv("PATH", f"{root / 'bin'}:{os.environ['PATH']}")
    monkeypatch.setenv("AWS_STATE", str(root))
    monkeypatch.setattr(bedrock, "_cached", {})
    return FakeAws(root)
