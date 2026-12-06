from __future__ import annotations

import json
import shutil
from collections.abc import Iterable
from pathlib import Path

from tokendiff.adapters.base import Adapter, Invocation, bare_model, copy_skills
from tokendiff.usage import ParsedRun, Usage


class Codex(Adapter):
    name = "codex"
    binary = "codex"
    providers = frozenset({"openai"})

    def config_dir(self, home: Path) -> Path:
        return home / ".codex"

    def env(self, home: Path) -> dict[str, str]:
        return {"CODEX_HOME": str(self.config_dir(home))}

    def install_profile(self, inv: Invocation) -> None:
        d = self.config_dir(inv.home)
        d.mkdir(parents=True, exist_ok=True)
        copy_skills(inv.profile, d / "skills")
        if inv.profile.instructions:
            (d / "AGENTS.md").write_text(inv.profile.instructions)
        if inv.profile.system:
            (d / "system.md").write_text(inv.profile.system)
        if o := inv.profile.override("codex", "config.toml"):
            shutil.copy(o, d / "config.toml")

    def command(self, inv: Invocation) -> list[str]:
        p = inv.profile
        system: list[str] = []
        if p.system and p.spec.system_prompt == "append":
            system = ["-c", f"developer_instructions={json.dumps(p.system)}"]
        elif p.system:
            path = self.config_dir(inv.home) / "system.md"
            system = ["-c", f"model_instructions_file={json.dumps(str(path))}"]
        return [
            self.binary,
            "exec",
            "--json",
            "--model",
            bare_model(inv.model),
            "--dangerously-bypass-approvals-and-sandbox",
            "--skip-git-repo-check",
            *system,
            *self.extra_args(inv),
            inv.prompt,
        ]

    def parse(self, events: Iterable[dict], model: str) -> ParsedRun:
        run = ParsedRun(turns=0)
        for e in events:
            t = e.get("type")
            if t == "turn.completed":
                u = e.get("usage") or {}
                cached = u.get("cached_input_tokens", 0)
                run.add(
                    model,
                    Usage(
                        # input_tokens includes the cached tokens.
                        input_uncached=u.get("input_tokens", 0) - cached,
                        cache_read=cached,
                        output=u.get("output_tokens", 0),
                        reasoning=u.get("reasoning_output_tokens", 0),
                    ),
                )
                run.turns += 1
                run.error = None  # a completed turn means any earlier error was got past
            elif t == "item.completed":
                item = e.get("item") or {}
                kind = item.get("type")
                if kind == "agent_message":
                    run.final_message = item.get("text")
                elif kind == "command_execution":
                    # codex has no read tool; it reads files through the shell.
                    run.call("shell")
                    run.tool_bytes += len(item.get("aggregated_output") or "")
                    if item.get("exit_code") not in (None, 0) or item.get("status") == "failed":
                        run.fail("shell")
                elif kind in ("file_change", "mcp_tool_call", "web_search"):
                    run.call(kind)
                    if item.get("status") == "failed":
                        run.fail(kind)
            elif t in ("turn.failed", "error"):
                run.api_errors += t == "error"
                run.error = json.dumps(e.get("error") or e.get("message"))
            if m := e.get("model"):
                model = f"openai/{m}"
        run.requests = None  # add() counted turns, and a turn can span several requests
        run.per_request = []
        return run
