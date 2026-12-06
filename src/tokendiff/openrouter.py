"""OpenRouter lookups: which upstream provider served a request, and which to pin a model to."""

from __future__ import annotations

import itertools
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

API = "https://openrouter.ai/api/v1"
TIMEOUT_S = 15
# Generation stats can lag the response by several seconds (seen: over 7 s).
LAG_RETRIES_S = (2, 4, 8, 16)
# Rate limits and server errors: retried even when lag retries are off (backfill).
BUSY_CODES = frozenset({408, 429, 500, 502, 503, 504})
BUSY_RETRIES_S = (2, 4, 8)
MAX_RETRY_AFTER_S = 60
WORKERS = 8  # lookups at once; a long run can have 100+ requests


def is_openrouter(model: str) -> bool:
    return model.startswith("openrouter/")


def _get(url: str, api_key: str | None = None) -> dict:
    req = urllib.request.Request(url)
    if api_key:
        req.add_header("Authorization", f"Bearer {api_key}")
    with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
        return json.load(resp)


def choose_upstream(model: str, api: str | None = None) -> str:
    """Routing slug of the first healthy upstream OpenRouter lists for `model`.

    Raises RuntimeError if the lookup fails or no upstream is healthy, so a pinned
    experiment never runs unpinned.
    """
    bare = model.removeprefix("openrouter/")
    try:
        data = _get(f"{api or API}/models/{urllib.parse.quote(bare)}/endpoints")
    except (OSError, ValueError) as e:
        raise RuntimeError(f"can't list OpenRouter upstreams for {model}: {e}") from e
    for ep in (data.get("data") or {}).get("endpoints") or []:
        if ep.get("status") == 0 and ep.get("tag"):
            return ep["tag"]
    raise RuntimeError(f"OpenRouter lists no healthy upstream for {model}")


def _fetch(gen_id: str, api_key: str, api: str | None) -> tuple[dict | None, str, str, float]:
    """One generation: (record or None, error, retry kind 'lag'/'busy'/'', Retry-After secs)."""
    url = f"{api or API}/generation?id={urllib.parse.quote(gen_id)}"
    try:
        return {"id": gen_id, **_get(url, api_key)["data"]}, "", "", 0.0
    except urllib.error.HTTPError as e:
        kind = "lag" if e.code == 404 else "busy" if e.code in BUSY_CODES else ""
        after = e.headers.get("Retry-After", "") if e.headers else ""
        return None, f"HTTP {e.code}", kind, float(after) if after.isdigit() else 0.0
    except (OSError, ValueError, KeyError) as e:
        return None, str(e), "", 0.0


def lookup(
    ids: list[str],
    api_key: str,
    api: str | None = None,
    lag_retries: tuple[float, ...] = LAG_RETRIES_S,
    busy_retries: tuple[float, ...] = BUSY_RETRIES_S,
) -> list[dict]:
    """OpenRouter's record of each generation, e.g. `provider_name`, native tokens, latency.

    Looks up several IDs at once. IDs OpenRouter doesn't know yet (404) are asked again
    after each wait in `lag_retries`; rate limits and server errors after each wait in
    `busy_retries`. Any still missing get `provider_name: None` and the last error.
    """
    found: dict[str, dict] = {}
    errors: dict[str, str] = {}
    pending = list(dict.fromkeys(ids))
    with ThreadPoolExecutor(WORKERS) as pool:
        for attempt in itertools.count():
            results = pool.map(lambda i: _fetch(i, api_key, api), pending)
            again, waits = [], []
            for gen_id, (record, error, kind, after) in zip(pending, results, strict=True):
                if record:
                    found[gen_id] = record
                    continue
                errors[gen_id] = error
                schedule = {"lag": lag_retries, "busy": busy_retries}.get(kind, ())
                if attempt < len(schedule):
                    again.append(gen_id)
                    waits.append(max(schedule[attempt], min(after, MAX_RETRY_AFTER_S)))
            if not again:
                break
            time.sleep(max(waits))
            pending = again
    return [found.get(i) or {"id": i, "provider_name": None, "error": errors[i]} for i in ids]


def summarise(gens: list[dict]) -> str | None:
    """'Nvidia', or 'Nvidia 3, Chutes 1' when requests went to several upstreams."""
    counts = Counter(g["provider_name"] for g in gens if g.get("provider_name"))
    if not counts:
        return None
    if len(counts) == 1:
        return next(iter(counts))
    return ", ".join(f"{name} {n}" for name, n in counts.most_common())
