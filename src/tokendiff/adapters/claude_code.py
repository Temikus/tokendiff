from __future__ import annotations

import json
import re
import shutil
from collections.abc import Iterable
from pathlib import Path

from tokendiff import bedrock
from tokendiff.adapters.base import Adapter, Invocation, bare_model, copy_skills
from tokendiff.usage import ParsedRun, Request, Usage


def _model_key(name: str, model: str) -> str:
    """Usage key for `name`, as claude-code reports a model; `model` is the requested one."""
    # modelUsage keys can carry a context suffix such as "[1m]".
    name = re.sub(r"\[.*\]$", "", name)
    if bedrock.is_bedrock(model):
        return bedrock.usage_key(name, model)
    return f"{model.split('/', 1)[0]}/{name}"


def _request_tokens(u: dict) -> int:
    # OpenRouter sends null for fields it has no figure for.
    return sum(
        u.get(k) or 0
        for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
    )


def _text_len(content) -> int:
    """Size of a tool_result's content: a string, or a list of text/image blocks."""
    if isinstance(content, str):
        return len(content)
    if isinstance(content, list):
        return sum(len(b.get("text", "")) for b in content if isinstance(b, dict))
    return 0


def _requests(
    msgs: dict[str, dict],
    tools: dict[str, dict[str, str]],
    result_bytes: dict[str, int],
    streamed: dict[str, dict],
    model: str,
) -> list[Request]:
    """One Request per real message with known usage, in order: streamed usage, else its own."""
    out = []
    for mid, msg in msgs.items():
        if msg.get("model") == "<synthetic>":
            continue
        # With --include-partial-messages (oMLX), assistant events carry zeros.
        u = streamed.get(mid) or msg.get("usage") or {}
        # Zero input means no figure, not a measured zero: OpenRouter reports none, and an
        # abandoned oMLX stream sends no message_delta. Run totals still come from modelUsage.
        if not _request_tokens(u):
            continue
        writes = u.get("cache_creation_input_tokens") or 0
        one_h = min((u.get("cache_creation") or {}).get("ephemeral_1h_input_tokens") or 0, writes)
        usage = Usage(
            input_uncached=u.get("input_tokens") or 0,
            cache_read=u.get("cache_read_input_tokens") or 0,
            cache_write_5m=writes - one_h,
            cache_write_1h=one_h,
            # Approximate: streamed messages undercount output. Run totals use modelUsage.
            output=u.get("output_tokens") or 0,
        )
        ids = tools.get(mid, {})
        out.append(
            Request(
                _model_key(msg.get("model", ""), model),
                usage,
                tools=list(ids.values()),
                tool_bytes=sum(result_bytes.get(k, 0) for k in ids),
            )
        )
    return out


class ClaudeCode(Adapter):
    name = "claude-code"
    binary = "claude"
    providers = frozenset({"anthropic", "openrouter", "omlx", "bedrock"})
    # Providers that speak the Anthropic API: base URL, and the env var holding the key.
    # oMLX's URL is the host's; a container run overrides it in harness-config's settings.json,
    # whose `env` wins over the process env.
    ROUTES = {
        "openrouter": ("https://openrouter.ai/api", "OPENROUTER_API_KEY"),
        "omlx": ("http://127.0.0.1:8000", "OMLX_API_KEY"),
    }

    def config_dir(self, home: Path) -> Path:
        return home / ".claude"

    def cache_env(self, mode: str) -> dict[str, str] | None:
        return {
            "default": {},
            "off": {"DISABLE_PROMPT_CACHING": "1"},
            "long": {"ENABLE_PROMPT_CACHING_1H": "1"},  # 1h cache writes instead of 5m
        }.get(mode)

    def env(self, home: Path) -> dict[str, str]:
        return {
            "CLAUDE_CONFIG_DIR": str(self.config_dir(home)),
            "DISABLE_AUTOUPDATER": "1",
            # Keep every provider consistent: no telemetry/background calls, and fail instead of
            # silently falling back to another model.
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "CLAUDE_CODE_DISABLE_MODEL_ACCESS_FALLBACK": "1",
        }

    # Every model slot points at the run's model, so background and subagent calls can't
    # reach a paid default.
    SLOTS = (
        "ANTHROPIC_MODEL",
        "ANTHROPIC_DEFAULT_HAIKU_MODEL",
        "ANTHROPIC_DEFAULT_SONNET_MODEL",
        "ANTHROPIC_DEFAULT_OPUS_MODEL",
        "ANTHROPIC_SMALL_FAST_MODEL",
        "CLAUDE_CODE_SUBAGENT_MODEL",
    )

    def route(self, model: str, env: dict[str, str], target: str = "") -> None:
        provider = model.split("/", 1)[0]
        if provider == "bedrock":
            env |= {
                "CLAUDE_CODE_USE_BEDROCK": "1",
                # A model the account can't call must fail the run, not switch to another.
                "CLAUDE_CODE_DISABLE_MODEL_ACCESS_FALLBACK": "1",
                "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            }
            env.pop("ANTHROPIC_API_KEY", None)
        elif provider in self.ROUTES:
            url, key = self.ROUTES[provider]
            env |= {
                "ANTHROPIC_BASE_URL": url,
                "ANTHROPIC_AUTH_TOKEN": env.get(key, ""),
                "ANTHROPIC_API_KEY": "",  # set but empty, as OpenRouter's guide says
                "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            }
        else:
            return
        env |= dict.fromkeys(self.SLOTS, target or bare_model(model))
        env.pop("CLAUDE_CODE_OAUTH_TOKEN", None)

    def install_profile(self, inv: Invocation) -> None:
        cfg = self.config_dir(inv.home)
        cfg.mkdir(parents=True, exist_ok=True)
        copy_skills(inv.profile, cfg / "skills")
        if inv.profile.instructions:
            (cfg / "CLAUDE.md").write_text(inv.profile.instructions)
        if s := inv.profile.override("claude", "settings.json"):
            shutil.copy(s, cfg / "settings.json")

    def command(self, inv: Invocation) -> list[str]:
        extra = self.extra_args(inv)
        # The bypass flag would override a profile's own mode, e.g. plan mode (round 47e).
        bypass = [] if "--permission-mode" in extra else ["--dangerously-skip-permissions"]
        return [
            self.binary,
            "-p",
            inv.prompt,
            "--output-format",
            "stream-json",
            "--verbose",
            "--model",
            inv.target or bare_model(inv.model),
            *bypass,
            # oMLX's per-request token counts only reach us in the raw message_delta events.
            *(["--include-partial-messages"] if inv.model.startswith("omlx/") else []),
            *self.system_args(inv, "--append-system-prompt", "--system-prompt"),
            *extra,
        ]

    def parse(self, events: Iterable[dict], model: str) -> ParsedRun:
        # `result.modelUsage` has authoritative per-model totals, including background
        # calls that never appear as assistant events, but it does not split cache
        # writes by TTL. Take the 1h share from the assistant events.
        # One message streams as several events with the same id: 2.1.302 sends one content
        # block per event, older versions the content so far. Usage comes from the last event;
        # tool calls from all of them, deduplicated by block id.
        msgs: dict[str, dict] = {}  # message id -> last event's message
        tools: dict[str, dict[str, str]] = {}  # message id -> tool_use key -> tool name
        failed: list[str] = []  # tool_use ids whose result was an error
        result: dict | None = None
        tool_bytes = 0
        result_bytes: dict[str, int] = {}  # tool_use id -> bytes its result fed back
        peak = 0  # largest single request, from a message_delta or a message
        streamed: dict[str, dict] = {}  # message id -> its message_delta usage
        streaming = ""
        request_ids: dict[str, None] = {}  # OpenRouter generation IDs, in order
        for e in events:
            if e.get("type") == "assistant":
                msg = e.get("message") or {}
                msgs[msg.get("id", "")] = msg
                if str(e.get("request_id", "")).startswith("gen-"):
                    request_ids[e["request_id"]] = None
                for block in msg.get("content") or []:
                    if isinstance(block, dict) and block.get("type") == "tool_use":
                        key = block.get("id") or json.dumps([block.get("name"), block.get("input")])
                        tools.setdefault(msg.get("id", ""), {})[key] = block.get("name", "?")
            elif e.get("type") == "user":
                for block in (e.get("message") or {}).get("content") or []:
                    if isinstance(block, dict) and block.get("type") == "tool_result":
                        n = _text_len(block.get("content"))
                        tool_bytes += n
                        tid = block.get("tool_use_id", "")
                        result_bytes[tid] = result_bytes.get(tid, 0) + n
                        if block.get("is_error"):
                            failed.append(block.get("tool_use_id", ""))
            elif e.get("type") == "stream_event":
                ev = e.get("event") or {}
                if ev.get("type") == "message_start":
                    streaming = (ev.get("message") or {}).get("id", "")
                elif ev.get("type") == "message_delta":
                    peak = max(peak, _request_tokens(ev.get("usage") or {}))
                    streamed[streaming] = ev.get("usage") or {}
            elif e.get("type") == "result":
                result = e
        if result is None:
            return ParsedRun(error="no result event")

        model_usage = result.get("modelUsage") or {}
        # For a model it has no price for, claude-code reports a guess with costBasis "unknown".
        guessed = bool(model_usage) and all(
            mu.get("costBasis") == "unknown" for mu in model_usage.values()
        )
        run = ParsedRun(
            turns=result.get("num_turns"),
            reported_cost_usd=None if guessed else result.get("total_cost_usd"),
            final_message=result.get("result"),
            error=None if not result.get("is_error") else str(result.get("subtype")),
            tool_bytes=tool_bytes,
            request_ids=list(request_ids),
        )
        if msgs:
            # "<synthetic>" messages are claude-code's stand-ins for requests that failed.
            run.requests = sum(m.get("model") != "<synthetic>" for m in msgs.values())
        run.per_request = _requests(msgs, tools, result_bytes, streamed, model)
        by_model_1h: dict[str, int] = {}
        for msg in msgs.values():
            u = msg.get("usage") or {}
            key = _model_key(msg.get("model", ""), model)
            cc = u.get("cache_creation") or {}
            by_model_1h[key] = by_model_1h.get(key, 0) + cc.get("ephemeral_1h_input_tokens", 0)
            peak = max(peak, _request_tokens(u))
        # On OpenRouter every request's usage is zero and only modelUsage is real: no peak.
        # `requests` still counts every request, including ones _requests left out.
        run.peak_input = peak or None
        for names in tools.values():
            for name in names.values():
                run.call(name)
        names = {k: n for by_key in tools.values() for k, n in by_key.items()}
        for tool_use_id in failed:
            run.fail(names.get(tool_use_id, "?"))
        text = result.get("result") or ""
        gave_up = text.startswith("API Error") or result.get("terminal_reason") == "api_error"
        if result.get("is_error") and gave_up:
            # claude-code retries requests itself; this is the one it gave up on. A usage
            # limit says so only in `terminal_reason`.
            run.api_errors, run.error = 1, text
        if not model_usage and (u := result.get("usage")):
            # No per-model breakdown: attribute the aggregate to the requested model.
            model_usage = {
                bare_model(model): {
                    "inputTokens": u.get("input_tokens", 0),
                    "outputTokens": u.get("output_tokens", 0),
                    "cacheReadInputTokens": u.get("cache_read_input_tokens", 0),
                    "cacheCreationInputTokens": u.get("cache_creation_input_tokens", 0),
                }
            }
        for name, mu in model_usage.items():
            key = _model_key(name, model)
            writes = mu.get("cacheCreationInputTokens", 0)
            one_h = min(by_model_1h.get(key, 0), writes)
            # Not add(): these are session totals, and add() would take them as the peak request.
            run.usage[key] = run.usage.get(key, Usage()) + Usage(
                input_uncached=mu.get("inputTokens", 0),
                cache_read=mu.get("cacheReadInputTokens", 0),
                cache_write_5m=writes - one_h,
                cache_write_1h=one_h,
                output=mu.get("outputTokens", 0),
                reasoning=mu.get("thinkingTokens", 0),
            )
        return run
