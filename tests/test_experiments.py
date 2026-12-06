"""Every experiment file must load, with its task and profiles, so a typo shows up before a run."""

import json
from pathlib import Path

import pytest

from tokendiff.adapters.base import Invocation
from tokendiff.adapters.claude_code import ClaudeCode
from tokendiff.config import load_experiment, load_profile, load_task

ROOT = Path(__file__).parents[1]


@pytest.mark.parametrize(
    "path", sorted((ROOT / "experiments").glob("*.yaml")), ids=lambda p: p.stem
)
def test_experiment_loads(path):
    exp = load_experiment(path)
    for task in [exp.task] if exp.task else exp.tasks:
        load_task(ROOT / task)
    for name in exp.profiles:
        load_profile(ROOT / "profiles", name)


def test_bash_cap_profile_reaches_claude_codes_settings(tmp_path):
    profile = load_profile(ROOT / "profiles", "bash-cap-128k")
    inv = Invocation(
        model="anthropic/claude-sonnet-5-5",
        prompt="",
        profile=profile,
        home=tmp_path,
        workdir=tmp_path,
    )
    ClaudeCode().install_profile(inv)
    settings = json.loads((ClaudeCode().config_dir(tmp_path) / "settings.json").read_text())
    assert settings == {"bashOutputMaxChars": 128000}  # Claude Code clamps it to 4,000-128,000
