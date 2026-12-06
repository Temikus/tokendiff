"""Settings taken from the environment.

Each one is `TD_<NAME>`. The old `TH_<NAME>` still works; `TD_` wins when both are set.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

PREFIXES = ("TD_", "TH_")


def names(name: str) -> list[str]:
    """Every variable that sets `name`, in the order they are read: `["TD_X", "TH_X"]`."""
    return [p + name for p in PREFIXES]


def get(name: str, default: str = "", env: Mapping[str, str] | None = None) -> str:
    """The first non-empty `TD_<name>` or `TH_<name>` in `env` (default: os.environ)."""
    env = os.environ if env is None else env
    return next((env[k] for k in names(name) if env.get(k)), default)


def export(name: str, value: str) -> dict[str, str]:
    """`TD_<name>` and `TH_<name>` both set to `value`, for env we hand to scripts."""
    return dict.fromkeys(names(name), value)
