"""Where a run's event stream lives on disk, and in which format.

The agent writes plain `events.jsonl`. After parsing, the runner may compress it to
`events.jsonl.zst`. Streaming harnesses repeat the whole partial message in every event,
so zstd shrinks these files by two orders of magnitude.
"""

from __future__ import annotations

import os
import shutil
from compression import zstd
from pathlib import Path
from typing import IO, Literal

NAME = "events.jsonl"
ZST = NAME + ".zst"
Compression = Literal["zstd", "none"]


def find(run_dir: Path) -> Path | None:
    """The run's event file. A raw file wins: it is live, or its compression was cut short."""
    for name in (NAME, ZST):
        if (p := run_dir / name).is_file():
            return p
    return None


def open_text(path: Path) -> IO[str]:
    if path.suffix == ".zst":
        return zstd.open(path, "rt")
    return path.open()


def read_bytes(path: Path) -> bytes:
    """The uncompressed contents."""
    return zstd.decompress(path.read_bytes()) if path.suffix == ".zst" else path.read_bytes()


def compress(path: Path) -> Path:
    """Replace `path` with `path.zst`. The raw file is removed only once the copy is whole."""
    out = path.with_name(path.name + ".zst")
    tmp = out.with_name(out.name + ".tmp")
    with path.open("rb") as src, zstd.open(tmp, "wb") as dst:
        shutil.copyfileobj(src, dst, 1 << 20)
    os.replace(tmp, out)
    path.unlink()
    return out
