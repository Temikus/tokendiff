"""Token prices from a LiteLLM snapshot plus local overrides, all in USD per token.

Limitation: tiered prices (e.g. above 200k context) are per request, and costs here are
priced from per-run totals, so the base tier is always used. Per-request usage is in
`run_requests` (see store.py) for pricing that needs it.
"""

from __future__ import annotations

import json
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import yaml

from tokendiff.usage import Usage

LITELLM_URL = (
    "https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json"
)
FIELDS = (
    "input_cost_per_token",
    "output_cost_per_token",
    "cache_read_input_token_cost",
    "cache_creation_input_token_cost",
    "cache_creation_input_token_cost_above_1hr",
)


@dataclass(frozen=True)
class Price:
    input: float
    output: float
    cache_read: float | None = None
    cache_write_5m: float | None = None
    cache_write_1h: float | None = None

    @classmethod
    def from_litellm(cls, d: dict) -> Price:
        return cls(
            input=d["input_cost_per_token"],
            output=d["output_cost_per_token"],
            cache_read=d.get("cache_read_input_token_cost"),
            cache_write_5m=d.get("cache_creation_input_token_cost"),
            cache_write_1h=d.get("cache_creation_input_token_cost_above_1hr"),
        )

    def cost(self, u: Usage) -> float:
        # Missing cache prices fall back to the plain input price.
        return (
            u.input_uncached * self.input
            + u.cache_read * (self.cache_read if self.cache_read is not None else self.input)
            + u.cache_write_5m
            * (self.cache_write_5m if self.cache_write_5m is not None else self.input)
            + u.cache_write_1h
            * (
                self.cache_write_1h
                if self.cache_write_1h is not None
                else self.cache_write_5m
                if self.cache_write_5m is not None
                else self.input
            )
            + u.output * self.output
        )

    def cold_start_surcharge(self, cache_read: int, cache_mode: str = "default") -> float:
        """Extra USD if `cache_read` tokens on request 0 had been written cold instead of read."""
        if cache_read <= 0:
            return 0.0
        read_rate = self.cache_read if self.cache_read is not None else self.input
        if cache_mode == "long" and self.cache_write_1h is not None:
            write_rate = self.cache_write_1h
        elif self.cache_write_5m is not None:
            write_rate = self.cache_write_5m
        else:
            write_rate = self.input
        return max(0.0, cache_read * (write_rate - read_rate))


class PriceTable:
    def __init__(self, prices: dict[str, Price], aliases: dict[str, str] | None = None):
        self.prices = prices
        self.aliases = aliases or {}

    @classmethod
    def load(cls, prices_dir: Path) -> PriceTable:
        snap = prices_dir / "litellm.json"
        raw = json.loads(snap.read_text()) if snap.exists() else {}
        prices = {k: Price.from_litellm(v) for k, v in raw.items()}
        ov = prices_dir / "overrides.yaml"
        data = (yaml.safe_load(ov.read_text()) or {}) if ov.exists() else {}
        for k, v in (data.get("prices") or {}).items():
            prices[k] = Price(**v)
        return cls(prices, data.get("aliases") or {})

    def lookup(self, model: str) -> Price | None:
        model = self.aliases.get(model, model)
        bare = model.split("/", 1)[-1]
        for key in (model, bare):
            if key in self.prices:
                return self.prices[key]
        return None

    def cost(self, usage: dict[str, Usage]) -> tuple[float | None, list[str]]:
        """Total cost and the models that had no price (cost is None if any are missing)."""
        total, missing = 0.0, []
        for model, u in usage.items():
            p = self.lookup(model)
            if p is None:
                missing.append(model)
            else:
                total += p.cost(u)
        return (None if missing else total), missing


def update_snapshot(prices_dir: Path, url: str = LITELLM_URL) -> int:
    """Fetch LiteLLM prices, keep only token-priced models and cost fields, write the snapshot."""
    with urllib.request.urlopen(url, timeout=60) as r:
        raw = json.load(r)
    slim = {
        k: {f: v[f] for f in FIELDS if f in v}
        for k, v in sorted(raw.items())
        if isinstance(v, dict) and "input_cost_per_token" in v and "output_cost_per_token" in v
    }
    prices_dir.mkdir(parents=True, exist_ok=True)
    (prices_dir / "litellm.json").write_text(json.dumps(slim, indent=0, sort_keys=True) + "\n")
    return len(slim)
