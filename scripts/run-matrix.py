"""Write an HTML page of which experiments ran with which models and harnesses.

`uv run python scripts/run-matrix.py [--db results.db] [--out reports/run-matrix.html] [--like %]`
"""

import argparse
import sqlite3
from collections import defaultdict
from html import escape
from pathlib import Path

HARNESSES = ["claude-code", "opencode", "pi", "codex"]

CSS = """
:root { --bg:#fff; --fg:#1d1d1f; --mute:#6e6e73; --line:#e5e5ea; --head:#f5f5f7;
  --bedrock:#d97706; --anthropic:#7c3aed; --openrouter:#0891b2; --omlx:#16a34a; --other:#64748b; }
@media (prefers-color-scheme: dark) { :root { --bg:#1c1c1e; --fg:#f5f5f7; --mute:#a1a1a6;
  --line:#3a3a3c; --head:#2c2c2e; } }
body { background:var(--bg); color:var(--fg); font:14px/1.4 -apple-system, system-ui, sans-serif;
  margin:0; padding:24px; }
h1 { font-size:20px; margin:0 0 4px; } h2 { font-size:16px; margin:28px 0 8px; }
p { color:var(--mute); margin:0 0 16px; }
.wrap { overflow-x:auto; }
table { border-collapse:collapse; }
th, td { border-bottom:1px solid var(--line); padding:6px 10px; text-align:left;
  vertical-align:top; }
th { background:var(--head); position:sticky; top:0; font-weight:600; }
td.n { text-align:right; font-variant-numeric:tabular-nums; color:var(--mute); }
td.empty { color:var(--line); }
.chip { display:inline-block; margin:1px 4px 1px 0; padding:1px 7px; border-radius:10px;
  border:1px solid var(--c); color:var(--c); white-space:nowrap; font-size:12px; }
.chip b { font-weight:600; } .chip .bad { color:#dc2626; }
.legend .chip { margin-right:8px; }
.controls { display:flex; gap:16px; align-items:center; flex-wrap:wrap; margin:8px 0 12px; }
input[type=search] { padding:5px 8px; border:1px solid var(--line); border-radius:6px;
  background:var(--bg); color:var(--fg); min-width:240px; }
"""

JS = """
const q = document.getElementById('q'), smoke = document.getElementById('smoke');
function apply() {
  const s = q.value.toLowerCase();
  for (const tr of document.querySelectorAll('#runs tbody tr')) {
    const name = tr.dataset.name;
    tr.hidden = !name.includes(s) || (!smoke.checked && name.startsWith('smoke'));
  }
}
q.addEventListener('input', apply); smoke.addEventListener('change', apply); apply();
"""


def split_model(model):
    """`bedrock/us.anthropic.claude-sonnet-5-5` -> (`bedrock`, `claude-sonnet-5-5`)."""
    provider, _, name = model.partition("/")
    name = name.removeprefix("us.anthropic.").removesuffix("-20251001-v1:0")
    return provider, name.rsplit("/", 1)[-1]


def chip(model, runs, bad):
    provider, name = split_model(model)
    colour = provider if provider in {"bedrock", "anthropic", "openrouter", "omlx"} else "other"
    failed = f' <span class="bad">{bad} failed</span>' if bad else ""
    return (
        f'<span class="chip" style="--c:var(--{colour})" title="{escape(model)}">'
        f"{escape(name)} <b>{runs}</b>{failed}</span>"
    )


def build(db, like):
    rows = sqlite3.connect(db).execute(
        "select experiment, harness, model, count(*), sum(status != 'ok'), min(started_at)"
        " from runs where experiment like ? group by 1, 2, 3",
        (like,),
    )
    cells = defaultdict(list)  # (experiment, harness) -> chips
    first, total = {}, defaultdict(int)
    pivot = defaultdict(lambda: [set(), 0])  # (model, harness) -> [experiments, runs]
    for exp, harness, model, runs, bad, started in rows:
        cells[exp, harness].append(chip(model, runs, bad))
        first[exp] = min(first.get(exp, started), started)
        total[exp] += runs
        pivot[model, harness][0].add(exp)
        pivot[model, harness][1] += runs
    harnesses = HARNESSES + sorted({h for _, h in cells} - set(HARNESSES))

    head = "".join(f"<th>{h}</th>" for h in harnesses)
    summary = []
    for model in sorted({m for m, _ in pivot}):
        tds = []
        for h in harnesses:
            exps, runs = pivot.get((model, h), (set(), 0))
            tds.append(
                f"<td>{len(exps)} exp · {runs} runs</td>" if runs else '<td class="empty">-</td>'
            )
        summary.append(f"<tr><td>{chip(model, '', 0)}</td>{''.join(tds)}</tr>")

    body = []
    for exp in sorted(first, key=first.get):
        tds = "".join(
            f"<td>{''.join(cells[exp, h])}</td>" if cells[exp, h] else '<td class="empty">-</td>'
            for h in harnesses
        )
        body.append(
            f'<tr data-name="{escape(exp.lower())}"><td>{escape(exp)}</td>'
            f'<td class="n">{first[exp][:10]}</td><td class="n">{total[exp]}</td>{tds}</tr>'
        )

    legend = "".join(
        f'<span class="chip" style="--c:var(--{p})">{p}</span>'
        for p in ["bedrock", "anthropic", "openrouter", "omlx"]
    )
    return f"""<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Run matrix</title><style>{CSS}</style></head><body>
<h1>Run matrix</h1>
<p>{len(first)} experiments, {sum(total.values())} runs from {escape(str(db))}. A chip is a model
with its run count; "failed" counts runs whose status isn't ok. Hover for the full model id.</p>
<div class="legend">{legend}</div>
<h2>Models by harness</h2>
<div class="wrap"><table><thead><tr><th>model</th>{head}</tr></thead>
<tbody>{"".join(summary)}</tbody></table></div>
<h2>Experiments</h2>
<div class="controls"><input id="q" type="search" placeholder="Filter experiments">
<label><input id="smoke" type="checkbox"> show smoke runs</label></div>
<div class="wrap"><table id="runs"><thead><tr><th>experiment</th><th>first run</th><th>runs</th>
{head}</tr></thead><tbody>{"".join(body)}</tbody></table></div>
<script>{JS}</script></body></html>
"""


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", type=Path, default=Path("results.db"))
    ap.add_argument("--out", type=Path, default=Path("reports/run-matrix.html"))
    ap.add_argument("--like", default="%", help="SQL LIKE pattern on the experiment name")
    a = ap.parse_args()
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(build(a.db, a.like))
    print(a.out)


if __name__ == "__main__":
    main()
