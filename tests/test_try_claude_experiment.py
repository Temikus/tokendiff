"""The Claude-only starter experiment: it plans 10 runs in the image, offline."""

import subprocess
from collections import Counter
from pathlib import Path

from tokendiff import sandbox
from tokendiff.adapters import ADAPTERS
from tokendiff.config import load_experiment
from tokendiff.matrix import expand
from tokendiff.refs import mirror

ROOT = Path(__file__).parents[1]


class Image(sandbox.Image):
    """The image as `expand` sees it, without docker: only its harness version is read."""

    def version(self, binary):
        return "test"


def test_it_plans_5_runs_a_ref_in_claude_code_in_the_image(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    # Each ref needs its own commit: refs on one commit plan as one.
    for argv in (["init", "-q", "-b", "flat"], ["commit", "-q", "--allow-empty", "-m", "c"],
                 ["checkout", "-q", "-b", "flat-padded"],
                 ["commit", "-q", "--allow-empty", "-m", "d"]):  # fmt: skip
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *argv], cwd=repo,
                       check=True)  # fmt: skip
    monkeypatch.chdir(ROOT)  # task paths are relative to the checkout
    exp = load_experiment(ROOT / "experiments/try-claude.yaml")
    plan = expand(exp, ADAPTERS, ROOT / "profiles",
                  mirror_fn=lambda _: mirror(str(repo), cache=tmp_path / "cache"),
                  inspect_fn=lambda ref: Image(ref, "sha256:test"))  # fmt: skip

    assert len(plan.specs) == 10 and not plan.dropped
    assert Counter(s.ref for s in plan.specs) == {"flat": 5, "flat-padded": 5}
    assert {(s.harness, s.model) for s in plan.specs} == {
        ("claude-code", "anthropic/claude-sonnet-5-5"),
    }
    assert exp.container and not exp.local
