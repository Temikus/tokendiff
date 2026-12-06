"""Strip plot of per-run tokens, one row per report cell, as a self-contained SVG."""

from __future__ import annotations

import math
from collections.abc import Sequence
from html import escape

from tokendiff.report import DEFAULT_BY, GROUP_KEYS, RunCost, aggregate, group_runs

# Categorical slots from the dataviz reference palette, validated in this order (adjacent pairs).
LIGHT = ("#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300", "#6250d6", "#e34948")
DARK = ("#3987e5", "#d95926", "#199e70", "#c98500", "#d55181", "#008300", "#9085e9", "#e66767")

WIDTH, ROW_H, BLOCK_H, GAP = 960, 26, 24, 10
CHAR_W = 7.0  # rough width of a 12px system-ui character; used to size label columns
STATS_W = 190
PAD = 16

STYLE = """
svg { --surface:#fcfcfb; --ink:#0b0b0b; --ink2:#52514e; --muted:#898781; --grid:#e1e0d9;
  --band:rgba(11,11,11,0.08); %s }
@media (prefers-color-scheme: dark) { svg { --surface:#1a1a19; --ink:#f0efec; --ink2:#c3c2b7;
  --grid:#2c2c2a; --band:rgba(255,255,255,0.10); %s } }
text { font: 12px system-ui, -apple-system, "Segoe UI", sans-serif; fill: var(--ink2); }
.title { font-size: 16px; font-weight: 600; fill: var(--ink); }
.block { font-weight: 600; fill: var(--ink); }
.stats, .tick { font-variant-numeric: tabular-nums; }
.tick, .head { fill: var(--muted); }
.grid { stroke: var(--grid); stroke-width: 1; }
.iqr { fill: var(--band); }
.median { stroke: var(--ink); stroke-width: 2; stroke-linecap: round; }
.sn { --c: var(--ink2); }
.filled { fill: var(--c); stroke: var(--surface); stroke-width: 2; }
.hollow { fill: var(--surface); stroke: var(--c); stroke-width: 2; }
.cross { stroke: var(--c); stroke-width: 2; stroke-linecap: round; }
.hit { fill: transparent; }
.bg { fill: var(--surface); }
.run:hover .mark, .run:focus .mark { stroke: var(--ink); }
"""


def _slots(colours: Sequence[str]) -> str:
    return " ".join(f"--s{i}:{c};" for i, c in enumerate(colours))


def compact(v: float) -> str:
    """384k, 1.45M, 900."""
    for unit, div in (("M", 1e6), ("k", 1e3)):
        if v >= div * 0.9995:
            return f"{v / div:.3g}{unit}"
    return f"{v:.0f}"


def _status(r: RunCost) -> str:
    if r.row["status"] != "ok":
        return "cross"
    return "hollow" if r.row["verify_passed"] == 0 else "filled"


def _ticks(lo: float, hi: float) -> list[float]:
    """1-3-10 ticks from the one at or below `lo` to the one at or above `hi`."""
    steps = [m * 10**e for e in range(0, 13) for m in (1, 3)]
    first = max((t for t in steps if t <= lo), default=1)
    last = min((t for t in steps if t >= hi), default=steps[-1])
    if first == last:
        last = steps[steps.index(first) + 1]
    return [t for t in steps if first <= t <= last]


def _marker(kind: str, x: float, y: float) -> str:
    if kind == "cross":
        d = 4
        return (
            f'<path class="mark cross" d="M{x - d:.1f},{y - d:.1f}L{x + d:.1f},{y + d:.1f}'
            f'M{x - d:.1f},{y + d:.1f}L{x + d:.1f},{y - d:.1f}"/>'
        )
    return f'<circle class="mark {kind}" cx="{x:.1f}" cy="{y:.1f}" r="4"/>'


def _tooltip(r: RunCost) -> str:
    verdict = {None: "not verified", 0: "verify failed"}.get(r.row["verify_passed"], "passed")
    cost = "unknown" if r.cost is None else f"${r.cost:.4f}"
    wall = "-" if r.row["wall_s"] is None else f"{r.row['wall_s']:.0f} s"
    lines = [
        r.run_id,
        f"{r.row['status']} · {verdict}",
        f"tokens: {r.tokens:,}",
        f"cost: {cost} · wall: {wall}",
        *(f"{k}: {r.row[k]}" for k in GROUP_KEYS if r.row.get(k) not in (None, "")),
    ]
    return escape("\n".join(lines))


def strip_svg(runs: Sequence[RunCost], by: Sequence[str], title: str) -> str:
    groups = group_runs(runs, by)
    cells = aggregate(runs, by)  # same order as groups
    levels = [sorted({key[i] for key, _ in groups}) for i in range(len(by))]
    varying = [i for i, vs in enumerate(levels) if len(vs) > 1]
    constant, mixed = _context(runs, by)
    block = varying[0] if len(varying) > 1 else None
    label_keys = [i for i in varying if i != block]
    colour = varying[1] if len(varying) > 1 else (varying[0] if varying else None)
    colour_of = {}
    if colour is not None and len(levels[colour]) <= len(LIGHT):
        colour_of = {v: f"s{i}" for i, v in enumerate(levels[colour])}

    def row_label(key: tuple) -> str:
        return " · ".join(str(key[i]) for i in label_keys) or "all runs"

    label_w = max([len(row_label(k)) for k, _ in groups] + [10]) * CHAR_W + PAD
    x0, x1 = PAD + label_w, WIDTH - PAD - STATS_W
    positive = [r.tokens for r in runs if r.tokens > 0] or [1_000, 10_000]
    ticks = _ticks(min(positive), max(positive))
    llo, lhi = math.log10(ticks[0]), math.log10(ticks[-1])

    def x(v: float) -> float:
        return x0 if v <= 0 else x0 + (math.log10(v) - llo) / (lhi - llo) * (x1 - x0)

    body: list[str] = []
    y = 0.0
    last_block = None
    for (key, rs), cell in zip(groups, cells, strict=True):
        if block is not None and key[block] != last_block:
            y += GAP if last_block is not None else 0
            y += BLOCK_H
            body.append(
                f'<text class="block" x="{PAD}" y="{y - 8:.0f}">'
                f"{escape(f'{by[block]}: {key[block]}')}</text>"
            )
            last_block = key[block]
        mid = y + ROW_H / 2
        cls = colour_of.get(key[colour], "sn") if colour is not None else "sn"
        body.append(
            f'<text class="row" x="{PAD + 8}" y="{mid + 4:.0f}">{escape(row_label(key))}</text>'
        )
        if cell.n >= 5 and cell.tokens_iqr:  # quartiles of fewer runs are noise
            q1, q3 = (x(q) for q in cell.tokens_iqr)
            body.append(
                f'<rect class="iqr" x="{q1:.1f}" y="{mid - 8:.1f}" '
                f'width="{max(q3 - q1, 2):.1f}" height="16" rx="4"/>'
            )
        if cell.tokens_median is not None:
            mx = x(cell.tokens_median)
            body.append(
                f'<line class="median" x1="{mx:.1f}" x2="{mx:.1f}" '
                f'y1="{mid - 10:.1f}" y2="{mid + 10:.1f}"/>'
            )
        for i, r in enumerate(rs):
            jy = mid + ((i * 0.618034) % 1 - 0.5) * 12  # spread without randomness
            rx, kind = x(r.tokens), _status(r)
            body.append(
                f'<g class="run" tabindex="0" data-run="{escape(r.run_id)}" data-mark="{kind}" '
                f'data-x="{rx:.3f}"><title>{_tooltip(r)}</title>'
                f'<circle class="hit" cx="{rx:.1f}" cy="{jy:.1f}" r="12"/>'
                f'<g class="{cls}">{_marker(kind, rx, jy)}</g></g>'
            )
        passed = f"{cell.passed}/{cell.verified} pass" if cell.verified else "not verified"
        med = "-" if cell.tokens_median is None else compact(cell.tokens_median)
        body.append(
            f'<text class="stats" x="{x1 + 16:.0f}" y="{mid + 4:.0f}">'
            f"n={cell.n} · {med} · {passed}</text>"
        )
        y += ROW_H

    # Header: title, subtitle lines, legend; sized before placing the plot under it.
    head: list[str] = [f'<text class="title" x="{PAD}" y="28">{escape(title)}</text>']
    subtitle = [
        f"Total tokens per run, log scale · {len(runs)} runs · tick = median · band = IQR (n ≥ 5)",
        *_wrap(constant + mixed, int((WIDTH - 2 * PAD) / CHAR_W)),
    ]
    hy = 28
    for line in subtitle:
        hy += 18
        head.append(f'<text x="{PAD}" y="{hy}">{escape(line)}</text>')
    hy += 26
    lx = PAD
    legend = [
        ("filled", "passed or not verified"),
        ("hollow", "verify failed"),
        ("cross", "timeout or error"),
    ]
    for kind, text in legend:
        head.append(
            f'<g class="sn">{_marker(kind, lx + 4, hy - 4)}</g>'
            f'<text x="{lx + 14}" y="{hy}">{text}</text>'
        )
        lx += 14 + len(text) * CHAR_W + 18
    if len(colour_of) > 1:
        hy += 22
        lx = PAD
        head.append(f'<text class="head" x="{lx}" y="{hy}">{escape(by[colour])}</text>')
        lx += len(by[colour]) * CHAR_W + 14
        for v, cls in colour_of.items():
            w = 14 + len(str(v)) * CHAR_W + 18
            if lx + w > WIDTH - PAD:
                hy, lx = hy + 20, PAD
            head.append(
                f'<g class="{cls}">{_marker("filled", lx + 4, hy - 4)}</g>'
                f'<text x="{lx + 14}" y="{hy}">{escape(str(v))}</text>'
            )
            lx += w
    top = hy + 30
    if label_keys != [colour] or len(colour_of) < 2:  # else the colour legend names it
        head.append(
            f'<text class="head" x="{PAD + 8}" y="{top - 8}">'
            f"{escape(' · '.join(by[i] for i in label_keys))}</text>"
        )

    plot_h = max(y, ROW_H)
    grid = []
    for t in ticks:
        tx = x(t)
        grid.append(
            f'<line class="grid" x1="{tx:.1f}" x2="{tx:.1f}" y1="0" y2="{plot_h:.0f}"/>'
            f'<text class="tick" x="{tx:.1f}" y="{plot_h + 16:.0f}" '
            f'text-anchor="middle">{compact(t)}</text>'
        )
    grid.append(
        f'<text class="tick" x="{(x0 + x1) / 2:.0f}" y="{plot_h + 34:.0f}" '
        'text-anchor="middle">total tokens (log scale)</text>'
    )
    if not runs:
        body.append(f'<text x="{x0}" y="{ROW_H / 2 + 4}">no runs</text>')

    height = top + plot_h + 48
    style = STYLE % (_slots(LIGHT), _slots(DARK))
    style += "".join(f".s{i} {{ --c: var(--s{i}); }}\n" for i in range(len(LIGHT)))
    return "\n".join(
        [
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{height:.0f}" '
            f'viewBox="0 0 {WIDTH} {height:.0f}" role="img">',
            f"<title>{escape(title)}</title><desc>{escape(' '.join(subtitle))}</desc>",
            f"<style>{style}</style>",
            f'<rect class="bg" width="{WIDTH}" height="{height:.0f}"/>',
            *head,
            f'<g transform="translate(0,{top})">',
            *grid,
            *body,
            "</g></svg>",
        ]
    )


def _context(runs: Sequence[RunCost], by: Sequence[str]) -> tuple[list[str], list[str]]:
    """`key=value` for keys every run shares; a note for default keys that vary but aren't split."""
    constant, mixed = [], []
    for k in [*by, *(k for k in DEFAULT_BY if k not in by)]:
        values = {r.row[k] for r in runs} - {None, ""}
        if len(values) == 1:
            constant.append(f"{k}={values.pop()}")
        elif len(values) > 1 and k not in by:
            mixed.append(f"rows mix {len(values)} values of {k}")
    return constant, mixed


def _wrap(parts: Sequence[str], width: int) -> list[str]:
    lines: list[str] = []
    for p in parts:
        if lines and len(lines[-1]) + 3 + len(p) <= width:
            lines[-1] += " · " + p
        else:
            lines.append(p)
    return lines
