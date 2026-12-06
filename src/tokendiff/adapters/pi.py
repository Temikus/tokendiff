from __future__ import annotations

import json
import shutil
from collections.abc import Iterable
from pathlib import Path

from tokendiff import bedrock
from tokendiff.adapters.base import Adapter, Invocation, bare_model
from tokendiff.usage import ParsedRun, Usage


class Pi(Adapter):
    name = "pi"
    binary = "pi"

    def config_dir(self, home: Path) -> Path:
        return home / ".pi" / "agent"

    def cache_env(self, mode: str) -> dict[str, str] | None:
        # pi can't turn caching off: its CLI never passes cacheRetention "none" to the API layer.
        return {"default": {}, "long": {"PI_CACHE_RETENTION": "long"}}.get(mode)

    def env(self, home: Path) -> dict[str, str]:
        return {"PI_CODING_AGENT_DIR": str(self.config_dir(home))}

    def route(self, model: str, env: dict[str, str], target: str = "") -> None:
        if bedrock.is_arn(target):
            # pi only sends cache points for model IDs it recognises; an ARN names no model.
            env["AWS_BEDROCK_FORCE_CACHE"] = "1"

    can_pin_upstream = True

    def pin_upstream(self, home: Path, model: str, slug: str) -> None:
        path = self.config_dir(home) / "models.json"
        conf = json.loads(path.read_text()) if path.is_file() else {}
        provider, bare = model.split("/", 1)
        prov = conf.setdefault("providers", {}).setdefault(provider, {})
        routing = {"only": [slug]}  # pi sends this as OpenRouter's `provider` field
        custom = [m for m in prov.get("models", []) if m.get("id") == bare]
        # modelOverrides only apply to pi's built-in models, so set custom ones directly.
        target = custom[0] if custom else prov.setdefault("modelOverrides", {}).setdefault(bare, {})
        target.setdefault("compat", {})["openRouterRouting"] = routing
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(conf, indent=2))

    def install_profile(self, inv: Invocation) -> None:
        d = self.config_dir(inv.home)
        d.mkdir(parents=True, exist_ok=True)
        if inv.profile.instructions:
            (d / "AGENTS.md").write_text(inv.profile.instructions)
        for fname in ("settings.json", "models.json"):
            if s := inv.profile.override("pi", fname):
                shutil.copy(s, d / fname)

    def model_args(self, inv: Invocation) -> list[str]:
        if not bedrock.is_bedrock(inv.model):
            return ["--model", inv.model]
        # An ARN has slashes of its own, so the provider goes separately.
        return ["--provider", "amazon-bedrock", "--model", inv.target or bare_model(inv.model)]

    def command(self, inv: Invocation) -> list[str]:
        skills = [a for s in inv.profile.skills for a in ("--skill", str(s))]
        return [
            self.binary,
            "-p",
            "--mode",
            "json",
            *self.model_args(inv),
            *self.system_args(inv, "--append-system-prompt", "--system-prompt"),
            *skills,
            *self.extra_args(inv),
            inv.prompt,
        ]

    @staticmethod
    def usage_key(msg: dict, model: str) -> str:
        if not msg.get("model"):
            return model
        if msg["provider"] == "amazon-bedrock":
            return bedrock.usage_key(msg["model"], model)
        return f"{msg['provider']}/{msg['model']}"

    def parse_events(self, events: Iterable[dict], model: str, cache: str = "default") -> ParsedRun:
        return self.parse(events, model, cache=cache)

    def parse(self, events: Iterable[dict], model: str, cache: str = "default") -> ParsedRun:
        run = ParsedRun(turns=0, reported_cost_usd=0.0)
        req = None  # the request whose tool calls the next tool results answer
        for e in events:
            msg = e.get("message") or {}
            if e.get("type") != "message_end":
                continue
            if msg.get("role") == "toolResult":
                if msg.get("isError"):
                    run.fail(msg.get("toolName", "?"))
                n = sum(
                    len(b.get("text", "")) for b in msg.get("content") or [] if isinstance(b, dict)
                )
                run.tool_bytes += n
                if req is not None:
                    req.tool_bytes += n
                continue
            if msg.get("role") != "assistant":
                continue
            if rid := msg.get("responseId"):
                run.request_ids.append(rid)
            if msg.get("stopReason") == "error":
                # pi retries these itself; a later successful message clears the error.
                run.api_errors += 1
                run.error = msg.get("errorMessage")
                continue
            run.error = None
            u = msg.get("usage") or {}
            key = self.usage_key(msg, model)
            writes = u.get("cacheWrite", 0)
            # PI_CACHE_RETENTION=long requests 1h Anthropic cache writes (2x input); pi's JSONL
            # reports a single cacheWrite count without TTL, so classify by run cache mode.
            long_1h = cache == "long" and key.startswith(("anthropic/", "bedrock/"))
            req = run.add(
                key,
                Usage(
                    input_uncached=u.get("input", 0),
                    cache_read=u.get("cacheRead", 0),
                    cache_write_5m=0 if long_1h else writes,
                    cache_write_1h=writes if long_1h else 0,
                    output=u.get("output", 0),
                ),
            )
            run.turns += 1
            run.reported_cost_usd += (u.get("cost") or {}).get("total", 0.0)
            for block in msg.get("content") or []:
                if block.get("type") == "text":
                    run.final_message = block.get("text")
                elif block.get("type") == "toolCall":
                    run.call(block.get("name", "?"))
                    req.tools.append(block.get("name", "?"))
        return run
