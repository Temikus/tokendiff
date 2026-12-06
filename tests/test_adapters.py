"""Adapter logic that doesn't depend on the exact harness event format.

Parsing of real event streams is covered by the captured fixtures (see test_live.py).
"""

from pathlib import Path

import pytest

from tokendiff.adapters import ADAPTERS
from tokendiff.runner import read_events
from tokendiff.usage import Usage

# Minimal usage events without any model name in them.
NO_MODEL = {
    "codex": [{"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 2}}],
    "opencode": [{"type": "step_finish", "part": {"tokens": {"input": 10, "output": 2}}}],
    "pi": [
        {
            "type": "message_end",
            "message": {"role": "assistant", "usage": {"input": 10, "output": 2}},
        }
    ],
    "claude-code": [
        {"type": "result", "usage": {"input_tokens": 10, "output_tokens": 2}, "num_turns": 1}
    ],
}
REQUESTED = {
    "codex": "openai/gpt-5-mini",
    "opencode": "openai/gpt-5-mini",
    "pi": "anthropic/claude-haiku-4-5",
    "claude-code": "anthropic/claude-haiku-4-5",
}


@pytest.mark.parametrize("harness", sorted(NO_MODEL))
def test_usage_falls_back_to_requested_model(harness):
    parsed = ADAPTERS[harness].parse(iter(NO_MODEL[harness]), REQUESTED[harness])
    assert parsed.usage == {REQUESTED[harness]: Usage(input_uncached=10, output=2)}


# Parsing real event streams captured from `th run experiments/openrouter-nemotron.yaml`.
# Expected totals were summed independently from the files with jq.

FIXTURES = Path(__file__).parent / "fixtures"
NEMOTRON = "openrouter/nvidia/nemotron-3-ultra-550b-a55b:free"


def parse_fixture(harness: str, name: str):
    return ADAPTERS[harness].parse(read_events(FIXTURES / harness / name), NEMOTRON)


def test_pi_recovered_from_retried_api_error():
    p = parse_fixture("pi", "openrouter-retry-recovered.jsonl")
    assert p.usage == {NEMOTRON: Usage(input_uncached=21511, output=453)}
    assert p.tool_calls == {"bash": 1, "read": 1, "write": 1}
    assert (p.tool_bytes, p.peak_input) == (1061 + 23045 + 40, 8816)
    assert p.api_errors == 1
    assert p.error is None  # the retry succeeded and the run carried on
    assert p.turns == 4  # failed requests aren't turns
    assert p.requests == 4  # nor requests: those are counted in api_errors
    assert p.reported_cost_usd == 0
    # OpenRouter generation IDs; the failed request has none.
    assert len(p.request_ids) == 4 and p.request_ids[0] == "gen-1791545510-RkuN4CS87fZqQDsRLyNx"


def test_claude_code_api_error_counts():
    # Shape assumed from claude-code's "API Error: ..." result text; no captured fixture yet.
    result = {
        "type": "result",
        "is_error": True,
        "subtype": "success",
        "result": "API Error: 529 Overloaded",
        "usage": {"input_tokens": 10, "output_tokens": 2},
    }
    p = ADAPTERS["claude-code"].parse(iter([result]), "anthropic/claude-haiku-4-5")
    assert (p.api_errors, p.error) == (1, "API Error: 529 Overloaded")


def test_claude_code_usage_limit_is_api_error():
    # Captured from 2.1.302 when a subscription's session limit ran out mid-run.
    text = "You've hit your session limit · resets 1:40am (Australia/Sydney)"
    result = {
        "type": "result",
        "is_error": True,
        "subtype": "success",
        "terminal_reason": "api_error",
        "api_error_status": 429,
        "api_error": "usage_limit_reached",
        "result": text,
        "usage": {"input_tokens": 36989, "output_tokens": 163},
    }
    p = ADAPTERS["claude-code"].parse(iter([result]), "anthropic/claude-sonnet-5-5")
    assert (p.api_errors, p.error) == (1, text)


def test_pi_gave_up_after_retries():
    p = parse_fixture("pi", "openrouter-retry-gave-up.jsonl")
    assert p.usage == {NEMOTRON: Usage(input_uncached=12691, output=395)}
    assert p.api_errors == 9
    assert len(p.request_ids) == 3
    assert p.error == "Upstream error from Nvidia: Service temporarily overloaded"
    assert p.turns == p.requests == 3


def test_opencode_openrouter():
    p = parse_fixture("opencode", "openrouter.jsonl")
    # opencode reports output (217) and reasoning (138) separately; we fold them together.
    assert p.usage == {NEMOTRON: Usage(input_uncached=55439, output=355, reasoning=138)}
    assert p.total.total == 55794
    assert (p.turns, p.api_errors, p.error, p.reported_cost_usd) == (4, 0, None, 0)
    assert p.requests == 4
    assert p.tool_calls == {"glob": 1, "read": 1, "write": 1}
    assert (p.tool_bytes, p.peak_input) == (6394 + 25700 + 24, 18873)


# claude-code and codex tool events: shapes from their docs, no captured fixture yet.


def test_claude_code_tool_calls_and_peak_input():
    def assistant(mid, content, inp, read=0, write=0):
        usage = {
            "input_tokens": inp,
            "cache_read_input_tokens": read,
            "cache_creation_input_tokens": write,
        }
        msg = {"id": mid, "model": "claude-haiku-4-5", "content": content, "usage": usage}
        return {"type": "assistant", "message": msg}

    tool = {"type": "tool_use", "name": "Read", "input": {"file_path": "x"}}
    # claude-code's own stand-in for a failed request; no model was called.
    synthetic = assistant("m3", [{"type": "text", "text": "Invalid API key"}], 0)
    synthetic["message"]["model"] = "<synthetic>"
    events = [
        # One message streams as several events; the second has the first's content plus more.
        assistant("m1", [{"type": "text", "text": "hi"}], 10),
        assistant("m1", [{"type": "text", "text": "hi"}, tool, tool | {"name": "Grep"}], 10),
        {
            "type": "user",
            "message": {
                "content": [
                    {"type": "tool_result", "content": "a" * 100},
                    {"type": "tool_result", "content": [{"type": "text", "text": "b" * 20}]},
                ]
            },
        },
        assistant("m2", [tool | {"name": "Edit"}], 5, read=200, write=50),
        synthetic,
        {
            "type": "result",
            "num_turns": 3,
            # Session totals, larger than any one request: they must not count as the peak.
            "modelUsage": {
                "claude-haiku-4-5": {"inputTokens": 1000, "outputTokens": 9, "thinkingTokens": 4}
            },
        },
    ]
    p = ADAPTERS["claude-code"].parse(iter(events), "anthropic/claude-haiku-4-5")
    assert p.tool_calls == {"Read": 1, "Grep": 1, "Edit": 1}
    assert (p.tool_bytes, p.peak_input, p.requests) == (120, 255, 2)
    assert p.usage == {
        "anthropic/claude-haiku-4-5": Usage(input_uncached=1000, output=9, reasoning=4)
    }


def test_claude_code_peak_is_unknown_when_requests_report_no_usage():
    # On OpenRouter (e.g. run 011e70accddd03f5) assistant usage is all zeros; modelUsage isn't.
    zeros = {"input_tokens": 0, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
    events = [
        {"type": "assistant", "message": {"id": f"m{i}", "model": "claude-sonnet-5-5",
                                          "content": [], "usage": zeros}}
        for i in range(3)
    ] + [
        {"type": "result", "num_turns": 3,
         "modelUsage": {"claude-sonnet-5-5": {"inputTokens": 900, "outputTokens": 30}}},
    ]  # fmt: skip
    p = ADAPTERS["claude-code"].parse(iter(events), "openrouter/anthropic/claude-sonnet-5-5")
    assert (p.requests, p.peak_input, p.per_request) == (3, None, [])
    assert p.total.input_uncached == 900


def test_claude_code_counts_blocks_from_every_event_of_a_message():
    # claude-code 2.1.302 streams one content block per event, all with the message's id.
    def event(block):
        usage = {"input_tokens": 10, "output_tokens": 1}
        msg = {"id": "m1", "model": "claude-haiku-4-5", "content": [block], "usage": usage}
        return {"type": "assistant", "message": msg}

    read = {"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "x"}}
    events = [
        event({"type": "thinking", "thinking": "hm"}),
        event({"type": "text", "text": "looking"}),
        event(read),
        event(read | {"id": "t2", "input": {"file_path": "y"}}),
        event({"type": "tool_use", "id": "t3", "name": "Bash", "input": {"command": "ls"}}),
        {"type": "result", "num_turns": 1, "modelUsage": {"claude-haiku-4-5": {"inputTokens": 10}}},
    ]
    p = ADAPTERS["claude-code"].parse(iter(events), "anthropic/claude-haiku-4-5")
    assert p.tool_calls == {"Read": 2, "Bash": 1}
    assert (p.requests, p.peak_input) == (1, 10)


def test_codex_tool_calls_and_peak_input():
    def item(kind, **fields):
        return {"type": "item.completed", "item": {"type": kind, **fields}}

    def turn(inp, cached):
        usage = {"input_tokens": inp, "cached_input_tokens": cached, "output_tokens": 3}
        return {"type": "turn.completed", "usage": usage}

    events = [
        item("command_execution", aggregated_output="x" * 30),
        item("file_change"),
        turn(100, 80),
        item("command_execution", aggregated_output="y"),
        turn(300, 0),
    ]
    p = ADAPTERS["codex"].parse(iter(events), "openai/gpt-5-mini")
    assert p.tool_calls == {"shell": 2, "file_change": 1}
    assert (p.tool_bytes, p.peak_input, p.turns) == (31, 300, 2)
    assert p.requests is None  # a turn can span several model requests


def test_merge_sums_tool_use_and_keeps_the_largest_request():
    from tokendiff.usage import ParsedRun

    a = ParsedRun(tool_calls={"read": 2}, tool_bytes=10, tool_errors={"read": 1})
    b = ParsedRun(tool_calls={"read": 1, "bash": 1}, tool_bytes=5, tool_errors={"bash": 1})
    for p, requests in ((a, [30, 50]), (b, [40, 10])):
        for n in requests:
            p.add("m", Usage(input_uncached=n))
    m = ParsedRun.merge([a, b])
    assert (m.tool_calls, m.tool_bytes, m.calls) == ({"read": 3, "bash": 1}, 15, 4)
    assert (m.tool_errors, m.failed) == ({"read": 1, "bash": 1}, 2)
    # The largest single request, not a run's total: merging a single run must not change it.
    assert m.peak_input == 50 and ParsedRun.merge([a]).peak_input == a.peak_input == 50
    assert m.usage == {"m": Usage(input_uncached=130)}
    assert m.requests == 4 and ParsedRun.merge([ParsedRun()]).requests is None
    # An attempt with no known peak doesn't hide another's.
    assert ParsedRun.merge([ParsedRun(), a]).peak_input == 50
    assert ParsedRun.merge([ParsedRun()]).peak_input is None


# Tool calls whose result was an error, in the shapes the pilot runs and a deny test produced.


def test_pi_tool_errors():
    def result(tool, error):
        text = [{"type": "text", "text": "Could not find edits[3]" if error else "ok"}]
        msg = {"role": "toolResult", "toolName": tool, "content": text, "isError": error}
        return {"type": "message_end", "message": msg}

    events = [result("edit", True), result("edit", False), result("bash", True)]
    p = ADAPTERS["pi"].parse(iter(events), NEMOTRON)
    assert (p.tool_errors, p.failed) == ({"edit": 1, "bash": 1}, 2)


def test_opencode_denied_call_is_a_failed_call():
    error = "The user has specified a rule which prevents you from using this specific tool call."
    denied = {"status": "error", "input": {"filePath": "/elsewhere/notes.txt"}, "error": error}
    events = [
        {"type": "tool_use", "part": {"type": "tool", "tool": "read", "state": denied}},
        {"type": "tool_use", "part": {"tool": "write", "state": {"status": "completed"}}},
    ]
    p = ADAPTERS["opencode"].parse(iter(events), NEMOTRON)
    assert (p.tool_calls, p.tool_errors) == ({"read": 1, "write": 1}, {"read": 1})
    assert p.tool_bytes == len(error)  # the error is fed back to the model


def test_claude_code_tool_errors_by_name():
    msg = {
        "id": "m1",
        "model": "claude-haiku-4-5",
        "content": [
            {"type": "tool_use", "id": "t1", "name": "bash", "input": {"command": "ls"}},
            {"type": "tool_use", "id": "t2", "name": "Read", "input": {"file_path": "x"}},
        ],
        "usage": {"input_tokens": 10},
    }
    no_tool = "<tool_use_error>Error: No such tool available: bash.</tool_use_error>"
    results = [
        {"type": "tool_result", "content": no_tool, "is_error": True, "tool_use_id": "t1"},
        {"type": "tool_result", "content": "x", "is_error": False, "tool_use_id": "t2"},
    ]
    events = [
        {"type": "assistant", "message": msg},
        {"type": "user", "message": {"role": "user", "content": results}},
        {"type": "result", "num_turns": 1},
    ]
    p = ADAPTERS["claude-code"].parse(iter(events), "anthropic/claude-haiku-4-5")
    assert (p.tool_calls, p.tool_errors) == ({"bash": 1, "Read": 1}, {"bash": 1})


def test_codex_tool_errors():
    def item(kind, **fields):
        return {"type": "item.completed", "item": {"type": kind, **fields}}

    events = [
        item("command_execution", exit_code=1, status="failed"),
        item("command_execution", exit_code=0, status="completed"),
        item("file_change", status="failed"),
    ]
    p = ADAPTERS["codex"].parse(iter(events), "openai/gpt-5-mini")
    assert p.tool_errors == {"shell": 1, "file_change": 1}


CC_NEMOTRON = "openrouter/nvidia/nemotron-3.5-super-vl:free"


def test_claude_code_routes_openrouter_models_through_openrouter():
    cc = ADAPTERS["claude-code"]
    assert cc.supports(CC_NEMOTRON) and cc.supports("anthropic/claude-sonnet-5-5")
    assert not cc.supports("openai/gpt-5-mini")

    host = {"OPENROUTER_API_KEY": "or", "CLAUDE_CODE_OAUTH_TOKEN": "sub", "ANTHROPIC_API_KEY": "k"}
    env = dict(host)
    cc.route(CC_NEMOTRON, env)
    bare = "nvidia/nemotron-3.5-super-vl:free"
    assert env["ANTHROPIC_BASE_URL"] == "https://openrouter.ai/api"
    assert (env["ANTHROPIC_AUTH_TOKEN"], env["ANTHROPIC_API_KEY"]) == ("or", "")
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in env  # never the subscription
    # Background and subagent calls go to the same model, not a paid default.
    for slot in ("MODEL", "DEFAULT_HAIKU_MODEL", "DEFAULT_SONNET_MODEL", "DEFAULT_OPUS_MODEL"):
        assert env[f"ANTHROPIC_{slot}"] == bare
    assert env["ANTHROPIC_SMALL_FAST_MODEL"] == env["CLAUDE_CODE_SUBAGENT_MODEL"] == bare
    assert env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] == "1"

    env = dict(host)
    cc.route("anthropic/claude-sonnet-5-5", env)
    assert env == host


def test_claude_code_routes_omlx_models_to_the_local_server():
    cc = ADAPTERS["claude-code"]
    model = "omlx/Qwen3.8-Flash-Next-oQ3.5e-mtp"
    assert cc.supports(model)
    env = {"OMLX_API_KEY": "local", "CLAUDE_CODE_OAUTH_TOKEN": "sub"}
    cc.route(model, env)
    # A container run overrides the URL from harness-config's settings.json, whose env wins.
    assert env["ANTHROPIC_BASE_URL"] == "http://127.0.0.1:8000"
    assert (env["ANTHROPIC_AUTH_TOKEN"], env["ANTHROPIC_API_KEY"]) == ("local", "")
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in env
    assert env["ANTHROPIC_MODEL"] == env["CLAUDE_CODE_SUBAGENT_MODEL"] == model.split("/", 1)[1]


def test_claude_code_parses_an_omlx_run():
    # oMLX's message_start says 0 tokens when the request uses cache_control; the real
    # counts arrive in message_delta, which claude-code passes on as a stream_event.
    def delta(write, read):
        usage = {
            "input_tokens": 0,
            "cache_creation_input_tokens": write,
            "cache_read_input_tokens": read,
            "output_tokens": 7,
        }
        return {"type": "stream_event", "event": {"type": "message_delta", "usage": usage}}

    m = "Qwen3.8-Flash-Next-oQ3.5e-mtp"
    zero = {"input_tokens": 0, "output_tokens": 0}
    events = [
        {"type": "assistant", "message": {"id": "a", "model": m, "content": [], "usage": zero}},
        delta(12_000, 0),
        {"type": "assistant", "message": {"id": "b", "model": m, "content": [], "usage": zero}},
        delta(700, 12_000),
        {
            "type": "result",
            "num_turns": 2,
            # claude-code's own guess at a price for a model it doesn't know.
            "total_cost_usd": 0.12,
            "modelUsage": {m: {"inputTokens": 0, "outputTokens": 14, "costBasis": "unknown"}},
        },
    ]
    p = ADAPTERS["claude-code"].parse(iter(events), f"omlx/{m}")
    assert (p.peak_input, p.requests) == (12_700, 2)
    assert p.reported_cost_usd is None


def test_claude_code_streams_partial_messages_only_from_omlx(tmp_path):
    from tokendiff.adapters.base import Invocation
    from tokendiff.config import Profile

    def command(model):
        profile = Profile(name="baseline", path=None, hash="baseline")
        return ADAPTERS["claude-code"].command(Invocation(model, "hi", profile, tmp_path, tmp_path))

    assert "--include-partial-messages" in command("omlx/m")
    assert "--include-partial-messages" not in command("anthropic/claude-sonnet-5-5")


def test_claude_code_parses_an_openrouter_run():
    def assistant(mid, rid):
        # OpenRouter sends null, not 0, for the cache fields of each message.
        usage = {
            "input_tokens": 50,
            "cache_read_input_tokens": None,
            "cache_creation_input_tokens": None,
        }
        msg = {
            "id": mid,
            "model": "nvidia/nemotron-3.5-super-vl:free",
            "content": [],
            "usage": usage,
        }
        return {"type": "assistant", "message": msg, "request_id": rid}

    events = [
        # Two events of one message share its request ID.
        assistant("m1", "gen-1-a"),
        assistant("m1", "gen-1-a"),
        assistant("m2", "gen-2-b"),
        {
            "type": "result",
            "num_turns": 2,
            "modelUsage": {
                "nvidia/nemotron-3.5-super-vl:free": {
                    "inputTokens": 100,
                    "outputTokens": 7,
                    "cacheReadInputTokens": 400,
                    "thinkingTokens": 3,
                }
            },
        },
    ]
    p = ADAPTERS["claude-code"].parse(iter(events), CC_NEMOTRON)
    assert p.usage == {
        CC_NEMOTRON: Usage(input_uncached=100, cache_read=400, output=7, reasoning=3)
    }
    # OpenRouter generation IDs, so the runner can look up which upstream served each request.
    assert p.request_ids == ["gen-1-a", "gen-2-b"]
    assert p.peak_input == 50


@pytest.mark.parametrize(
    ("version", "standalone"),
    [("1.18.32", False), ("opencode v2.2.5", True), ("", False)],
)
def test_opencode_2_runs_its_own_server(tmp_path, version, standalone):
    from tokendiff.adapters.base import Invocation
    from tokendiff.config import Profile

    inv = Invocation(
        "omlx/m",
        "hi",
        Profile(name="baseline", path=None, hash="baseline"),
        tmp_path,
        tmp_path,
        version,
    )
    assert ("--standalone" in ADAPTERS["opencode"].command(inv)) is standalone


@pytest.mark.parametrize(("version", "logs"), [("1.18.32", True), ("opencode v2.2.5", False)])
def test_opencode_1_writes_its_debug_log_to_stderr(tmp_path, version, logs):
    import dataclasses

    inv = dataclasses.replace(invocation(tmp_path), harness_version=version)
    argv = ADAPTERS["opencode"].command(inv)
    assert (argv[2:5] == ["--print-logs", "--log-level", "DEBUG"]) is logs
    assert argv[-1] == "go"  # the prompt stays last


def test_opencode_turns_off_the_npm_audit(tmp_path):
    assert ADAPTERS["opencode"].env(tmp_path)["npm_config_audit"] == "false"


def test_the_opencode_command_is_not_in_the_run_id():
    """A stored opencode run's ID, rebuilt from its fields and today's default opencode config.

    Its command had no log flags; any change to the ID or the config hash fails here.
    """
    from tokendiff.config import Profile, dir_hash, load_task
    from tokendiff.matrix import RunSpec

    root = Path(__file__).parents[1]
    spec = RunSpec(
        experiment="smoke-round41-bedrock",
        repo="fixtures/shipping-large-repo",
        mirror=Path("m"),
        ref="flat-padded-tests-rich",
        sha="9709ef16b19c893dfd9781106745c54dae0fe188",
        harness="opencode",
        harness_version="1.18.32",
        model="bedrock/us.anthropic.claude-sonnet-5-5",
        profile=Profile(name="baseline", path=None, hash="baseline"),
        repeat=0,
        task=load_task(root / "tasks/shipping-large-step.md"),
        harness_config_hash=dir_hash(root / "harness-config/default/opencode"),
        container="token-harness-agents:1-python",
    )
    assert spec.task.hash == "8bfba724140e"
    assert spec.run_id == "5a60e5fa63d5014d"


# Per-request usage (#32): each request's usage, the tools it called, and what they returned.


def test_opencode_keeps_each_request():
    p = parse_fixture("opencode", "openrouter.jsonl")
    assert [r.tools for r in p.per_request] == [["glob"], ["read"], ["write"], []]
    assert [r.tool_bytes for r in p.per_request] == [6394, 25700, 24, 0]
    assert sum((r.usage for r in p.per_request), Usage()) == p.total
    assert max(r.usage.input_total for r in p.per_request) == p.peak_input


def test_pi_keeps_each_request():
    p = parse_fixture("pi", "openrouter-retry-recovered.jsonl")
    assert len(p.per_request) == p.requests == 4  # the failed request isn't one
    assert [r.tools for r in p.per_request] == [["bash"], ["read"], ["write"], []]
    assert [r.tool_bytes for r in p.per_request] == [1061, 23045, 40, 0]
    assert sum((r.usage for r in p.per_request), Usage()) == p.total


def test_claude_code_keeps_each_request():
    def assistant(mid, block, usage):
        msg = {"id": mid, "model": "claude-haiku-4-5", "content": [block], "usage": usage}
        return {"type": "assistant", "message": msg}

    def tool(tid, name):
        return {"type": "tool_use", "id": tid, "name": name, "input": {}}

    first = {
        "input_tokens": 5,
        "cache_creation_input_tokens": 100,
        "cache_creation": {"ephemeral_1h_input_tokens": 100},
    }
    last = {"input_tokens": 2, "cache_read_input_tokens": 100, "output_tokens": 3}
    synthetic = assistant("m2", {"type": "text", "text": "Invalid API key"}, {})
    synthetic["message"]["model"] = "<synthetic>"
    results = [
        {"type": "tool_result", "tool_use_id": "t1", "content": "a" * 30},
        {"type": "tool_result", "tool_use_id": "t2", "content": [{"type": "text", "text": "bbbb"}]},
    ]
    events = [
        # One message streams one block per event; the last event's usage is the request's.
        assistant("m1", tool("t1", "Read"), first | {"output_tokens": 1}),
        assistant("m1", tool("t2", "Bash"), first | {"output_tokens": 7}),
        {"type": "user", "message": {"content": results}},
        synthetic,
        assistant("m3", {"type": "text", "text": "done"}, last),
        {"type": "result", "num_turns": 2, "modelUsage": {"claude-haiku-4-5": {"inputTokens": 7}}},
    ]
    p = ADAPTERS["claude-code"].parse(iter(events), "anthropic/claude-haiku-4-5")
    model = "anthropic/claude-haiku-4-5"
    assert [(r.model, r.tools, r.tool_bytes) for r in p.per_request] == [
        (model, ["Read", "Bash"], 34),
        (model, [], 0),
    ]
    assert [r.usage for r in p.per_request] == [
        Usage(input_uncached=5, cache_write_1h=100, output=7),
        Usage(input_uncached=2, cache_read=100, output=3),
    ]


def test_codex_keeps_no_requests():
    # A codex turn can span several requests, so its turns aren't requests.
    turn = {"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 2}}
    assert ADAPTERS["codex"].parse(iter([turn]), "openai/gpt-5-mini").per_request == []


def test_merge_tags_each_request_with_its_attempt():
    from tokendiff.usage import ParsedRun

    a, b = ParsedRun(), ParsedRun()
    for p, sizes in ((a, [1]), (b, [2, 3])):
        for n in sizes:
            p.add("m", Usage(input_uncached=n))
    m = ParsedRun.merge([a, b])
    assert [(r.attempt, r.usage.input_uncached) for r in m.per_request] == [(0, 1), (1, 2), (1, 3)]
    assert [r.attempt for r in b.per_request] == [0, 0]  # the attempts' own lists are unchanged


def test_claude_code_takes_each_omlx_request_from_its_stream():
    # Captured shape: with --include-partial-messages the assistant events carry zeros, and each
    # request's usage arrives in the message_delta after its message_start.
    def stream(ev):
        return {"type": "stream_event", "event": ev}

    def start(mid):
        msg = {"id": mid, "model": "Qwen3.8", "usage": {"input_tokens": 0, "output_tokens": 0}}
        return stream({"type": "message_start", "message": msg})

    def delta(out, write, read):
        usage = {"output_tokens": out, "input_tokens": 0}
        usage |= {"cache_creation_input_tokens": write, "cache_read_input_tokens": read}
        return stream({"type": "message_delta", "usage": usage})

    def assistant(mid):
        msg = {"id": mid, "model": "Qwen3.8", "content": [], "usage": {"input_tokens": 0}}
        return {"type": "assistant", "message": msg}

    events = [
        start("m1"),
        assistant("m1"),
        delta(202, 3504, 8192),
        start("m2"),
        assistant("m2"),
        delta(263, 536, 11691),
        {"type": "result", "num_turns": 2, "modelUsage": {"Qwen3.8": {"outputTokens": 465}}},
    ]
    p = ADAPTERS["claude-code"].parse(iter(events), "omlx/Qwen3.8")
    assert [r.usage for r in p.per_request] == [
        Usage(cache_read=8192, cache_write_5m=3504, output=202),
        Usage(cache_read=11691, cache_write_5m=536, output=263),
    ]


def test_claude_code_drops_an_omlx_request_whose_stream_was_abandoned():
    # Captured shape (run afa069ca6cd3d692, request 6): the stream sent content but no
    # message_delta, so its only usage is the assistant event's zeros. Unknown, not zero.
    def stream(ev):
        return {"type": "stream_event", "event": ev}

    def start(mid):
        msg = {"id": mid, "model": "Qwen3.8", "usage": {"input_tokens": 0, "output_tokens": 0}}
        return stream({"type": "message_start", "message": msg})

    def assistant(mid):
        content = [{"type": "text", "text": "Only `weight_charge()` touches the step tables"}]
        msg = {"id": mid, "model": "Qwen3.8", "content": content, "usage": {"input_tokens": 0}}
        return {"type": "assistant", "message": msg}

    def delta(read):
        usage = {"input_tokens": 0, "output_tokens": 9, "cache_read_input_tokens": read}
        return stream({"type": "message_delta", "usage": usage})

    usage = {"Qwen3.8": {"inputTokens": 0, "cacheReadInputTokens": 3000, "outputTokens": 27}}
    events = [
        *(start("m1"), assistant("m1"), delta(1000)),
        *(start("m2"), assistant("m2")),
        *(start("m3"), assistant("m3"), delta(2000)),
        {"type": "result", "num_turns": 3, "modelUsage": usage},
    ]
    p = ADAPTERS["claude-code"].parse(iter(events), "omlx/Qwen3.8")
    assert [r.usage.cache_read for r in p.per_request] == [1000, 2000]
    assert p.requests == 3
    assert p.peak_input == 2000
    assert p.usage["omlx/Qwen3.8"] == Usage(cache_read=3000, output=27)


HAIKU = "bedrock/us.anthropic.claude-haiku-4-5-20251001-v1:0"
ARN = "arn:aws:bedrock:us-west-2:1:application-inference-profile/abc"


def invocation(tmp_path, target=""):
    from tokendiff.adapters.base import Invocation
    from tokendiff.config import Profile

    profile = Profile(name="baseline", path=None, hash="baseline")
    return Invocation(HAIKU, "go", profile, tmp_path, tmp_path, "1.0", target)


@pytest.mark.parametrize("target", ["", ARN])
def test_claude_code_routes_bedrock_models_to_bedrock(target, tmp_path):
    cc = ADAPTERS["claude-code"]
    assert cc.supports(HAIKU)
    env = {"ANTHROPIC_API_KEY": "k", "CLAUDE_CODE_OAUTH_TOKEN": "sub", "AWS_ACCESS_KEY_ID": "a"}
    cc.route(HAIKU, env, target)
    sent = target or "us.anthropic.claude-haiku-4-5-20251001-v1:0"
    assert env["CLAUDE_CODE_USE_BEDROCK"] == "1"
    # Neither the API key nor the subscription can pay for a run meant for Bedrock.
    assert "ANTHROPIC_API_KEY" not in env and "CLAUDE_CODE_OAUTH_TOKEN" not in env
    assert env["AWS_ACCESS_KEY_ID"] == "a"
    for slot in cc.SLOTS:
        assert env[slot] == sent
    argv = cc.command(invocation(tmp_path, target))
    assert argv[argv.index("--model") + 1] == sent


def test_claude_code_prices_an_inference_profile_as_its_model():
    events = [
        {"type": "assistant", "message": {"id": "m1", "model": ARN, "usage": {"input_tokens": 7}}},
        {
            "type": "result",
            "num_turns": 1,
            "modelUsage": {ARN: {"inputTokens": 7, "outputTokens": 2}},
        },
    ]
    p = ADAPTERS["claude-code"].parse(iter(events), HAIKU)
    assert p.usage == {HAIKU: Usage(input_uncached=7, output=2)}
    assert [r.model for r in p.per_request] == [HAIKU]
    # Called without a profile, claude-code names the model it used.
    events[1]["modelUsage"] = {"us.anthropic.claude-haiku-5-5": {"inputTokens": 7}}
    p = ADAPTERS["claude-code"].parse(iter(events), HAIKU)
    assert list(p.usage) == ["bedrock/us.anthropic.claude-haiku-5-5"]


def test_pi_calls_bedrock_models_by_provider_and_forces_caching_for_a_profile(tmp_path):
    pi = ADAPTERS["pi"]
    argv = pi.command(invocation(tmp_path))
    at = argv.index("--provider")
    assert argv[at : at + 4] == [
        "--provider", "amazon-bedrock", "--model", "us.anthropic.claude-haiku-4-5-20251001-v1:0"
    ]  # fmt: skip
    env: dict[str, str] = {}
    pi.route(HAIKU, env)
    assert env == {}

    argv = pi.command(invocation(tmp_path, ARN))
    assert argv[argv.index("--model") + 1] == ARN
    pi.route(HAIKU, env, ARN)
    assert env == {"AWS_BEDROCK_FORCE_CACHE": "1"}


def test_pi_prices_an_inference_profile_as_its_model():
    def end(model):
        msg = {"role": "assistant", "provider": "amazon-bedrock", "model": model,
               "usage": {"input": 10, "output": 2}}  # fmt: skip
        return {"type": "message_end", "message": msg}

    p = ADAPTERS["pi"].parse(iter([end(ARN)]), HAIKU)
    assert p.usage == {HAIKU: Usage(input_uncached=10, output=2)}
    p = ADAPTERS["pi"].parse(iter([end("us.anthropic.claude-haiku-4-5-20251001-v1:0")]), HAIKU)
    assert list(p.usage) == [HAIKU]


def test_opencode_names_the_bedrock_model_and_maps_it_to_the_profile(tmp_path):
    import dataclasses
    import json

    oc = ADAPTERS["opencode"]
    bare = "us.anthropic.claude-haiku-4-5-20251001-v1:0"
    inv = invocation(tmp_path, ARN)
    argv = oc.command(inv)
    assert argv[argv.index("--model") + 1] == f"amazon-bedrock/{bare}"
    oc.install_profile(inv)
    conf = json.loads((oc.config_dir(tmp_path) / "opencode.json").read_text())
    assert conf["provider"]["amazon-bedrock"]["models"] == {bare: {"id": ARN}}

    # opencode 2 has its own config form, and must be told the ARN is an Anthropic model
    # or it sends no cache points (seen on 2.2.5).
    two = dataclasses.replace(inv, home=tmp_path / "two", harness_version="opencode v2.2.5")
    oc.install_profile(two)
    conf = json.loads((oc.config_dir(two.home) / "opencode.json").read_text())
    assert conf["providers"]["amazon-bedrock"]["models"] == {
        bare: {"modelID": ARN, "compatibility": {"cacheFormat": "anthropic"}}
    }

    plain = tmp_path / "plain"
    oc.install_profile(invocation(plain))
    assert "provider" not in json.loads((oc.config_dir(plain) / "opencode.json").read_text())


def test_opencode_reports_bedrock_usage_under_the_harness_name():
    part = {"tokens": {"input": 10, "output": 2}, "providerID": "amazon-bedrock",
            "modelID": "us.anthropic.claude-haiku-4-5-20251001-v1:0"}  # fmt: skip
    p = ADAPTERS["opencode"].parse(iter([{"type": "step_finish", "part": part}]), HAIKU)
    assert list(p.usage) == [HAIKU]


def test_claude_code_env_disables_nonessential_traffic_and_fallback(tmp_path):
    env = ADAPTERS["claude-code"].env(tmp_path)
    assert env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] == "1"
    assert env["CLAUDE_CODE_DISABLE_MODEL_ACCESS_FALLBACK"] == "1"


def test_opencode_deep_merges_harness_config_and_profile_override(tmp_path):
    import json

    from tokendiff.adapters.base import Invocation
    from tokendiff.config import Profile

    oc = ADAPTERS["opencode"]
    cfg = oc.config_dir(tmp_path / "home")
    cfg.mkdir(parents=True)
    (cfg / "opencode.json").write_text(
        json.dumps(
            {
                "permission": {"external_directory": "deny"},
                "agent": {"title": {"disable": True}},
            }
        )
    )
    prof_dir = tmp_path / "prof"
    (prof_dir / "overrides/opencode").mkdir(parents=True)
    (prof_dir / "overrides/opencode/opencode.json").write_text(
        json.dumps({"permission": {"bash": "allow"}, "agent": {"build": {"mode": "primary"}}})
    )
    prof = Profile(name="p", path=prof_dir, hash="h")
    oc.install_profile(
        Invocation("anthropic/claude-sonnet-5-5", "go", prof, tmp_path / "home", tmp_path)
    )
    merged = json.loads((cfg / "opencode.json").read_text())
    assert merged["permission"] == {"external_directory": "deny", "bash": "allow"}
    assert merged["agent"] == {"title": {"disable": True}, "build": {"mode": "primary"}}


def test_pi_long_cache_writes_go_to_1h_bucket():
    ev = {
        "type": "message_end",
        "message": {
            "role": "assistant",
            "provider": "anthropic",
            "model": "claude-sonnet-5-5",
            "usage": {"input": 10, "cacheWrite": 500, "output": 5},
        },
    }
    default = ADAPTERS["pi"].parse_events(
        iter([ev]), "anthropic/claude-sonnet-5-5", cache="default"
    )
    long = ADAPTERS["pi"].parse_events(iter([ev]), "anthropic/claude-sonnet-5-5", cache="long")
    assert default.total == Usage(input_uncached=10, cache_write_5m=500, output=5)
    assert long.total == Usage(input_uncached=10, cache_write_1h=500, output=5)
