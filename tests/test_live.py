"""Runs each harness for real against a toy repo, in the agents image (`just image`).

Harness event formats change often and are poorly documented, so this is the
check that our parsers still match. Costs a few cents. With TD_CAPTURE=1 it
also saves each event stream to tests/fixtures/<harness>/ for the parse tests.
TD_LIVE_LOCAL=1 runs this machine's harnesses instead, e.g. for codex, which the image lacks.
"""

import functools
import json
import os
import shutil
from pathlib import Path

import pytest

from tokendiff import envvars
from tokendiff.adapters import ADAPTERS
from tokendiff.config import Profile, ProfileSpec, Task
from tokendiff.matrix import RunSpec
from tokendiff.openrouter import choose_upstream
from tokendiff.refs import mirror, resolve
from tokendiff.runner import execute, run_all
from tokendiff.sandbox import inspect
from tokendiff.store import Store

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(not envvars.get("LIVE"), reason="set TD_LIVE=1"),
]

FIXTURES = Path(__file__).parent / "fixtures"
IMAGE = envvars.get("TEST_IMAGE", "token-harness-agents:1")


@functools.cache
def _in_image(binary: str) -> tuple[str, str, str] | None:
    try:
        image = inspect(IMAGE)
        return image.version(binary), image.ref, image.digest
    except RuntimeError:  # no image, or no such binary in it
        return None


def harness_fields(adapter) -> dict:
    """RunSpec fields that run `adapter` where experiments do, or skip if it can't be found."""
    if envvars.get("LIVE_LOCAL"):
        if not shutil.which(adapter.binary):
            pytest.skip(f"{adapter.binary} not installed")
        return {"harness_version": adapter.version()}
    if (found := _in_image(adapter.binary)) is None:
        pytest.skip(f"no {adapter.binary} in image {IMAGE}; TD_LIVE_LOCAL=1 uses the host's")
    version, ref, digest = found
    return {"harness_version": version, "container": ref, "container_digest": digest}


MODELS = {
    "claude-code": ("ANTHROPIC_API_KEY", "anthropic/claude-haiku-4-5"),
    "pi": ("ANTHROPIC_API_KEY", "anthropic/claude-haiku-4-5"),
    "opencode": ("ANTHROPIC_API_KEY", "anthropic/claude-haiku-4-5"),
    "codex": ("CODEX_API_KEY", "openai/gpt-5-mini"),
}
TASK = Task(
    prompt="Create HELLO.md containing the word hello. Change nothing else.",
    verify="grep -qi hello HELLO.md",
    timeout=300,
)


@pytest.mark.parametrize("profile_kind", ["baseline", "system"])
@pytest.mark.parametrize("harness", sorted(MODELS))
def test_harness_end_to_end(harness, profile_kind, toy_repo, tmp_path):
    key, model = MODELS[harness]
    adapter = ADAPTERS[harness]
    if not os.environ.get(key):
        pytest.skip(f"{key} not set")

    profile = Profile(name="baseline", path=None, hash="baseline")
    if profile_kind == "system":
        profile = Profile(
            name="sys",
            path=None,
            hash="sys",
            system="Always be brief.",
            spec=ProfileSpec(system_prompt="append"),
        )
    fields = harness_fields(adapter)
    m = mirror(str(toy_repo), cache=tmp_path / "cache")
    spec = RunSpec(
        experiment="live",
        repo=str(toy_repo),
        mirror=m,
        ref="main",
        sha=resolve(m, ["main"])[0].sha,
        harness=harness,
        **fields,
        model=model,
        profile=profile,
        repeat=0,
        task=TASK,
    )
    rec, parsed = execute(spec, adapter, tmp_path / "runs", compression="none")  # captured raw
    run_dir = Path(rec.run_dir)

    if envvars.get("CAPTURE"):
        dest = FIXTURES / harness
        dest.mkdir(parents=True, exist_ok=True)
        shutil.copy(run_dir / "events.jsonl", dest / f"{profile_kind}.jsonl")

    assert rec.status == "ok", (run_dir / "stderr.log").read_text()[-2000:]
    assert parsed.total.output > 0 and parsed.total.input_total > 0
    assert rec.verify_passed
    if harness != "codex":
        assert parsed.reported_cost_usd and parsed.reported_cost_usd > 0


def test_claude_code_cache_off_really_disables_caching(toy_repo, tmp_path):
    """End-to-end check that DISABLE_PROMPT_CACHING still works in this Claude Code version."""
    adapter = ADAPTERS["claude-code"]
    if not os.environ.get("ANTHROPIC_API_KEY"):
        pytest.skip("ANTHROPIC_API_KEY not set")
    fields = harness_fields(adapter)
    m = mirror(str(toy_repo), cache=tmp_path / "cache")
    spec = RunSpec(
        experiment="live",
        repo=str(toy_repo),
        mirror=m,
        ref="main",
        sha=resolve(m, ["main"])[0].sha,
        harness="claude-code",
        **fields,
        model=MODELS["claude-code"][1],
        profile=Profile(name="baseline", path=None, hash="baseline"),
        repeat=0,
        task=TASK,
        cache="off",
    )
    rec, parsed = execute(spec, adapter, tmp_path / "runs")
    assert rec.status == "ok"
    total = parsed.total
    assert total.cache_read == total.cache_write_5m == total.cache_write_1h == 0
    assert total.input_uncached > 0


# OpenRouter: the free Nemotron model, which harness-config/default/pi/models.json registers for pi.
NEMOTRON = "openrouter/nvidia/nemotron-3-ultra-550b-a55b:free"
HARNESS_CONFIG = Path(__file__).parent.parent / "harness-config/default"


def openrouter_spec(harness, toy_repo, tmp_path, pin=""):
    adapter = ADAPTERS[harness]
    if not os.environ.get("OPENROUTER_API_KEY"):
        pytest.skip("OPENROUTER_API_KEY not set")
    fields = harness_fields(adapter)
    m = mirror(str(toy_repo), cache=tmp_path / "cache")
    hc = HARNESS_CONFIG / harness
    return RunSpec(
        experiment="live",
        repo=str(toy_repo),
        mirror=m,
        ref="main",
        sha=resolve(m, ["main"])[0].sha,
        harness=harness,
        **fields,
        model=NEMOTRON,
        profile=Profile(name="baseline", path=None, hash="baseline"),
        repeat=0,
        task=TASK,
        harness_config=hc if hc.is_dir() else None,
        upstream_pin=pin,
    )


def test_choose_upstream_from_the_real_listing():
    assert choose_upstream(NEMOTRON) == "nvidia"


def test_pi_records_its_pinned_upstream(toy_repo, tmp_path):
    spec = openrouter_spec("pi", toy_repo, tmp_path, pin="nvidia")
    [rec] = run_all([spec], ADAPTERS, Store(tmp_path / "r.db"), tmp_path / "runs")
    assert rec.status == "ok", Path(rec.run_dir, "stderr.log").read_text()[-2000:]
    assert rec.upstream == "Nvidia"
    gens = json.loads(Path(rec.run_dir, "openrouter.json").read_text())
    assert gens and all(g["provider_name"] == "Nvidia" for g in gens)


@pytest.mark.parametrize("harness", ["pi", "opencode"])
def test_pin_reaches_openrouter(harness, toy_repo, tmp_path):
    """Pinned to an upstream that doesn't exist, OpenRouter must refuse every request."""
    spec = openrouter_spec(harness, toy_repo, tmp_path, pin="no-such-upstream")
    rec, parsed = execute(spec, ADAPTERS[harness], tmp_path / "runs")
    # OpenRouter's refusal names the pin, so this can't pass on an unrelated failure.
    assert "provider.only preference permits only: no-such-upstream" in (rec.error or "")
    assert parsed.total.output == 0


def test_opencode_still_works_when_pinned(toy_repo, tmp_path):
    # Pinning adds a `models` entry to opencode.json; the model's usual settings must survive.
    spec = openrouter_spec("opencode", toy_repo, tmp_path, pin="nvidia")
    rec, parsed = execute(spec, ADAPTERS["opencode"], tmp_path / "runs")
    assert rec.status == "ok", (rec.error, Path(rec.run_dir, "stderr.log").read_text()[-2000:])
    assert rec.verify_passed and parsed.total.output > 0


BEDROCK_HAIKU = "bedrock/us.anthropic.claude-haiku-4-5-20251001-v1:0"


@pytest.mark.parametrize("tagged", [False, True])
@pytest.mark.parametrize("harness", ["claude-code", "opencode", "pi"])
def test_bedrock_end_to_end(harness, tagged, toy_repo, tmp_path):
    """Through an inference profile's ARN the harness can't see the model's name, which is what
    pi and opencode choose prompt caching by. Check tokens are still cached and priced."""
    from tokendiff import bedrock
    from tokendiff.pricing import PriceTable

    adapter = ADAPTERS[harness]
    if not os.environ.get("AWS_PROFILE"):
        pytest.skip("AWS_PROFILE not set")
    cfg = bedrock.Settings.from_env(os.environ)
    if tagged and not cfg.tags:
        pytest.skip("TD_BEDROCK_TAGS not set")
    arn = bedrock.ensure_profile(BEDROCK_HAIKU.split("/", 1)[1], cfg) if tagged else ""
    fields = harness_fields(adapter)
    m = mirror(str(toy_repo), cache=tmp_path / "cache")
    spec = RunSpec(
        experiment="live",
        repo=str(toy_repo),
        mirror=m,
        ref="main",
        sha=resolve(m, ["main"])[0].sha,
        harness=harness,
        **fields,
        model=BEDROCK_HAIKU,
        profile=Profile(name="baseline", path=None, hash="baseline"),
        repeat=0,
        task=TASK,
        inference_profile=arn,
    )
    rec, parsed = execute(spec, adapter, tmp_path / "runs", compression="none")  # captured raw
    run_dir = Path(rec.run_dir)
    if envvars.get("CAPTURE"):
        dest = FIXTURES / harness
        dest.mkdir(parents=True, exist_ok=True)
        name = "bedrock-profile" if tagged else "bedrock"
        shutil.copy(run_dir / "events.jsonl", dest / f"{name}.jsonl")

    assert rec.status == "ok", (run_dir / "stderr.log").read_text()[-2000:]
    assert rec.verify_passed
    assert list(parsed.usage) == [BEDROCK_HAIKU]
    total = parsed.total
    assert total.cache_read + total.cache_write_5m + total.cache_write_1h > 0
    cost, missing = PriceTable.load(Path("prices")).cost(parsed.usage)
    assert not missing and cost > 0
