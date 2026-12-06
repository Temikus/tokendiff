"""The project's old name, token-harness, and its TH_ variables keep working."""

import subprocess
import sys
import tomllib
from pathlib import Path

from tokendiff import envvars, sandbox

ROOT = Path(__file__).parents[1]


def test_td_wins_over_th_and_th_still_works():
    assert envvars.get("X", env={"TH_X": "old"}) == "old"
    assert envvars.get("X", env={"TD_X": "new", "TH_X": "old"}) == "new"
    assert envvars.get("X", env={"TD_X": "", "TH_X": "old"}) == "old"  # empty counts as unset
    assert envvars.get("X", "d", env={}) == "d"


def test_scripts_get_both_names():
    assert envvars.export("ROOT", "/r") == {"TD_ROOT": "/r", "TH_ROOT": "/r"}


def test_th_container_engine_still_picks_the_engine(monkeypatch):
    monkeypatch.delenv("TD_CONTAINER_ENGINE", raising=False)
    monkeypatch.setenv("TH_CONTAINER_ENGINE", "container")
    assert sandbox.engine() == "container"


def test_old_import_name_gives_the_same_modules():
    # A fresh interpreter, so the alias has to work from a cold import.
    code = (
        "import token_harness.cli, token_harness.adapters.pi as pi, tokendiff.cli, tokendiff;"
        "import tokendiff.adapters.pi as new;"
        "assert token_harness.cli is tokendiff.cli and pi is new;"
        "assert token_harness is tokendiff"
    )
    env = {"PYTHONPATH": str(ROOT / "src"), "PATH": "/usr/bin:/bin"}
    subprocess.run([sys.executable, "-c", code], check=True, env=env)


def test_old_command_names_are_installed():
    scripts = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["scripts"]
    assert scripts["th"] == scripts["token-harness"] == scripts["tokendiff"] == "tokendiff.cli:app"
