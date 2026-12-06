from __future__ import annotations

import json
import re
from collections.abc import Iterable
from pathlib import Path

from tokendiff import bedrock
from tokendiff.adapters.base import Adapter, Invocation, bare_model, copy_skills
from tokendiff.usage import ParsedRun, Usage

AGENT = "token-harness"  # old name, kept: it is in the prompt opencode builds
BEDROCK = "amazon-bedrock"  # opencode's name for the provider


def major(version: str) -> int:
    m = re.search(r"(\d+)\.\d+", version)
    return int(m.group(1)) if m else 0


def standalone(version: str) -> list[str]:
    # opencode 2 attaches `run` to a shared background service on a fixed port: the user's own
    # if one is running (their config, not the run's), else it fails on the taken port.
    return ["--standalone"] if major(version) >= 2 else []


def debug_log(version: str) -> list[str]:
    # opencode's own log goes to the run's stderr.log; checked on 1.18.32 only. Not in the
    # run ID. Kept to diagnose stalls at startup; see CLAUDE.md.
    return ["--print-logs", "--log-level", "DEBUG"] if major(version) < 2 else []


def send_as(conf: dict, model_id: str, target: str, version: str) -> None:
    """Make opencode send `target` (an inference profile ARN) where it would send `model_id`.

    The run still names the model, so opencode keeps what it knows about it.
    """
    if major(version) >= 2:
        models = conf.setdefault("providers", {}).setdefault(BEDROCK, {}).setdefault("models", {})
        model = models.setdefault(model_id, {})
        model["modelID"] = target
        # opencode 2 picks the cache format from the ID it sends, and an ARN names no model.
        model.setdefault("compatibility", {})["cacheFormat"] = "anthropic"
    else:
        models = conf.setdefault("provider", {}).setdefault(BEDROCK, {}).setdefault("models", {})
        models.setdefault(model_id, {})["id"] = target


def _deep_merge(base: dict, override: dict) -> dict:
    """Recursively merge dicts so a profile override preserves sibling keys in harness-config."""
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


class OpenCode(Adapter):
    name = "opencode"
    binary = "opencode"

    def config_dir(self, home: Path) -> Path:
        return home / ".config" / "opencode"

    def env(self, home: Path) -> dict[str, str]:
        return {
            "OPENCODE_CONFIG_DIR": str(self.config_dir(home)),
            # Not OPENCODE_DISABLE_CLAUDE_CODE: it also stops opencode reading the repo's own
            # CLAUDE.md. The fresh HOME already keeps ~/.claude out.
            "OPENCODE_DISABLE_AUTOUPDATE": "1",
            # opencode 1 runs npm's installer in-process at startup. Its audit took ~50 s of
            # CPU and 1.5 GB, sometimes up to the memory cap, once a cross-spawn advisory
            # (GHSA-ghv9-86vm-4v8m, 2026-12-01) reached @opencode-ai/sdk. Not in the run ID.
            "npm_config_audit": "false",
        }

    can_pin_upstream = True

    def pin_upstream(self, home: Path, model: str, slug: str) -> None:
        path = self.config_dir(home) / "opencode.json"
        conf = json.loads(path.read_text()) if path.is_file() else {}
        provider, bare = model.split("/", 1)
        models = conf.setdefault("provider", {}).setdefault(provider, {}).setdefault("models", {})
        # Model options reach OpenRouter as request fields; `provider` is its routing setting.
        models.setdefault(bare, {}).setdefault("options", {})["provider"] = {"only": [slug]}
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(conf, indent=2))

    def install_profile(self, inv: Invocation) -> None:
        cfg = self.config_dir(inv.home)
        cfg.mkdir(parents=True, exist_ok=True)
        p = inv.profile
        copy_skills(p, cfg / "skills")
        if p.instructions:
            (cfg / "AGENTS.md").write_text(p.instructions)

        conf: dict = {"$schema": "https://opencode.ai/config.json", "autoupdate": False}
        if (existing := cfg / "opencode.json").is_file():  # from harness-config/<set>/opencode/
            conf = _deep_merge(conf, json.loads(existing.read_text()))
        if o := p.override("opencode", "opencode.json"):
            conf = _deep_merge(conf, json.loads(o.read_text()))
        if inv.target:
            send_as(conf, bare_model(inv.model), inv.target, inv.harness_version)
        if p.system and p.spec.system_prompt == "append":
            (cfg / "system.md").write_text(p.system)
            conf["instructions"] = [*conf.get("instructions", []), str(cfg / "system.md")]
        elif p.system:
            # An agent prompt replaces opencode's default system prompt.
            (cfg / "agents").mkdir(exist_ok=True)
            (cfg / "agents" / f"{AGENT}.md").write_text(
                f"---\ndescription: token-harness profile {p.name}\nmode: primary\n---\n{p.system}"
            )
        (cfg / "opencode.json").write_text(json.dumps(conf, indent=2))

    def command(self, inv: Invocation) -> list[str]:
        p = inv.profile
        agent = ["--agent", AGENT] if p.system and p.spec.system_prompt == "replace" else []
        return [
            self.binary,
            "run",
            *debug_log(inv.harness_version),
            *standalone(inv.harness_version),
            "--format",
            "json",
            "--model",
            f"{BEDROCK}/{bare_model(inv.model)}" if bedrock.is_bedrock(inv.model) else inv.model,
            *agent,
            *self.extra_args(inv),
            inv.prompt,
        ]

    def parse(self, events: Iterable[dict], model: str) -> ParsedRun:
        run = ParsedRun(turns=0, reported_cost_usd=0.0)
        requested = model
        tools: list[str] = []  # a step's tool calls come before its step_finish
        tool_bytes = 0
        for e in events:
            part = e.get("part") or {}
            if e.get("type") == "step_finish":
                t = part.get("tokens") or {}
                cache = t.get("cache") or {}
                req = run.add(
                    model,
                    Usage(
                        input_uncached=t.get("input", 0),
                        cache_read=cache.get("read", 0),
                        cache_write_5m=cache.get("write", 0),
                        output=t.get("output", 0) + t.get("reasoning", 0),
                        reasoning=t.get("reasoning", 0),
                    ),
                )
                req.tools, req.tool_bytes, tools, tool_bytes = tools, tool_bytes, [], 0
                run.turns += 1
                run.reported_cost_usd += part.get("cost", 0.0)
                run.error = None  # a completed step means any earlier error was got past
            elif e.get("type") == "text":
                run.final_message = part.get("text")
            elif e.get("type") == "tool_use":
                state = part.get("state") or {}
                if state.get("status") in ("completed", "error"):
                    name = part.get("tool", "?")
                    key = "output" if state["status"] == "completed" else "error"
                    n = len(state.get(key) or "")
                    run.call(name)
                    run.tool_bytes += n
                    tools.append(name)
                    tool_bytes += n
                    if state["status"] == "error":
                        run.fail(name)
            elif e.get("type") == "error":
                run.api_errors += 1
                run.error = json.dumps(e.get("error"))
            if "providerID" in part and "modelID" in part:
                model = f"{part['providerID']}/{part['modelID']}"
                if part["providerID"] == BEDROCK:
                    model = bedrock.usage_key(part["modelID"], requested)
        return run
