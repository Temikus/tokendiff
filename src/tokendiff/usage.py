"""Canonical token usage shared by all adapters.

Buckets never overlap, so total input = input_uncached + cache_read + cache_write_*.
`reasoning` is a subset of `output`, kept for information only.
"""

from __future__ import annotations

from dataclasses import dataclass, field, fields, replace


@dataclass
class Usage:
    input_uncached: int = 0
    cache_read: int = 0
    cache_write_5m: int = 0
    cache_write_1h: int = 0
    output: int = 0
    reasoning: int = 0

    def __add__(self, other: Usage) -> Usage:
        return Usage(*(getattr(self, f.name) + getattr(other, f.name) for f in fields(self)))

    @property
    def input_total(self) -> int:
        return self.input_uncached + self.cache_read + self.cache_write_5m + self.cache_write_1h

    @property
    def total(self) -> int:
        return self.input_total + self.output


@dataclass
class Request:
    """One model request: its usage, the tools it called, and the bytes they returned."""

    model: str
    usage: Usage
    tools: list[str] = field(default_factory=list)
    tool_bytes: int = 0
    attempt: int = 0  # set by ParsedRun.merge


def _max(a: int | None, b: int | None) -> int | None:
    """The larger of two peaks, where None means unknown."""
    return b if a is None else a if b is None else max(a, b)


@dataclass
class ParsedRun:
    usage: dict[str, Usage] = field(default_factory=dict)  # keyed by model id
    turns: int | None = None
    reported_cost_usd: float | None = None
    final_message: str | None = None
    # Only set when the run ended on an error; errors that a retry got past don't count.
    error: str | None = None
    api_errors: int = 0  # failed model requests, including ones a retry recovered from
    request_ids: list[str] = field(default_factory=list)  # e.g. OpenRouter generation IDs
    # How the agent worked, to explain where the tokens went.
    tool_calls: dict[str, int] = field(default_factory=dict)  # tool name -> calls
    # Calls the harness marked as failed: a bad edit, a missing file, a non-zero exit.
    tool_errors: dict[str, int] = field(default_factory=dict)
    tool_bytes: int = 0  # size of all tool results fed back to the model
    # Largest single request, uncached + cache read + cache write. None when no request
    # reported usage, e.g. claude-code on OpenRouter, which reports only session totals.
    peak_input: int | None = None
    # Model requests that returned usage; failed ones are in api_errors. None when the harness
    # only reports usage per turn, and a turn can span several requests.
    requests: int | None = None
    per_request: list[Request] = field(default_factory=list)  # in order; see Request

    @classmethod
    def merge(cls, runs: list[ParsedRun]) -> ParsedRun:
        """Combine attempts of one run: spend is summed, the outcome is the last attempt's."""
        out = cls(final_message=runs[-1].final_message, error=runs[-1].error)
        for r in runs:
            for model, u in r.usage.items():
                # Not add(): a run's summed usage is not a single request.
                out.usage[model] = out.usage.get(model, Usage()) + u
            out.api_errors += r.api_errors
            out.request_ids += r.request_ids
            for tool, n in r.tool_calls.items():
                out.call(tool, n)
            for tool, n in r.tool_errors.items():
                out.fail(tool, n)
            out.tool_bytes += r.tool_bytes
            out.peak_input = _max(out.peak_input, r.peak_input)
        out.per_request = [replace(q, attempt=i) for i, r in enumerate(runs) for q in r.per_request]
        turns = [r.turns for r in runs if r.turns is not None]
        costs = [r.reported_cost_usd for r in runs if r.reported_cost_usd is not None]
        requests = [r.requests for r in runs if r.requests is not None]
        out.turns = sum(turns) if turns else None
        out.requests = sum(requests) if requests else None
        out.reported_cost_usd = sum(costs) if costs else None
        return out

    def add(self, model: str, u: Usage) -> Request:
        """Record one request's usage. Returns it, so the parser can attach its tool calls."""
        self.usage[model] = self.usage.get(model, Usage()) + u
        self.peak_input = _max(self.peak_input, u.input_total)
        self.requests = (self.requests or 0) + 1
        self.per_request.append(Request(model, u))
        return self.per_request[-1]

    def call(self, tool: str, n: int = 1) -> None:
        self.tool_calls[tool] = self.tool_calls.get(tool, 0) + n

    def fail(self, tool: str, n: int = 1) -> None:
        self.tool_errors[tool] = self.tool_errors.get(tool, 0) + n

    @property
    def calls(self) -> int:
        return sum(self.tool_calls.values())

    @property
    def failed(self) -> int:
        return sum(self.tool_errors.values())

    @property
    def total(self) -> Usage:
        return sum(self.usage.values(), Usage())
