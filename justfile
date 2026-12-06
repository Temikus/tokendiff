set dotenv-load := true

# See the pythonpath note in pyproject.toml.
export PYTHONPATH := justfile_directory() / "src"

default:
    @just --list

# Run unit tests; no API calls
test *args:
    uv run pytest -n auto --dist worksteal {{args}}

# Run live tests against real harnesses and APIs (costs a few cents); in the image unless TD_LIVE_LOCAL=1
test-live *args:
    TD_LIVE=1 uv run pytest -m live {{args}}

# Run unit tests with coverage
cov:
    uv run pytest -n auto --dist worksteal --cov=tokendiff --cov-report=term-missing

lint:
    uv run ruff check .
    uv run ruff format --check .

fmt:
    uv run ruff check --fix .
    uv run ruff format .

# Show the expanded run matrix for an experiment
plan exp:
    uv run th plan {{exp}}

# Run an experiment
run exp *args:
    uv run th run {{exp}} {{args}}

# Run blocks FROM..TO (numbered from 0) of an `order: blocked` experiment; exit 3 at a quota
tranche exp from to:
    #!/usr/bin/env bash
    set -uo pipefail
    out=$(mktemp)
    trap 'rm -f "$out"' EXIT
    for r in $(seq {{from}} {{to}}); do
      echo "=== block $r $(date -u +%FT%TZ)"
      uv run th run {{exp}} --only repeat=$r 2>&1 | tee "$out"
      if grep -q "Stopped:" "$out"; then echo "=== capped at block $r"; exit 3; fi
    done
    echo "=== blocks {{from}}-{{to}} done $(date -u +%FT%TZ)"

report *args:
    uv run th report {{args}}

# Runs per experiment, model and harness, oldest experiment first, e.g. `just matrix '%-bedrock'`
matrix pattern="%":
    #!/usr/bin/env bash
    sqlite3 -box results.db <<'SQL'
    with c as (
      select experiment, harness, min(started_at) as t,
        replace(replace(model, 'us.anthropic.', ''), '-20251001-v1:0', '') || ' ' || count(*) as cell
      from runs where experiment like '{{pattern}}' group by experiment, harness, model
    )
    select experiment,
      coalesce(group_concat(case when harness = 'claude-code' then cell end, ', '), '') as "claude-code",
      coalesce(group_concat(case when harness = 'opencode' then cell end, ', '), '') as opencode,
      coalesce(group_concat(case when harness = 'pi' then cell end, ', '), '') as pi,
      coalesce(group_concat(case when harness = 'codex' then cell end, ', '), '') as codex
    from c group by experiment order by min(t);
    SQL

# The same matrix as a filterable page in reports/, opened in the browser
matrix-html pattern="%":
    open "$(uv run python scripts/run-matrix.py --like '{{pattern}}')"

# Compress saved events.jsonl files under runs/ that are older than an hour
compress *args:
    uv run th compress {{args}}

# Queue jobs from other machines; needs TD_SERVER_TOKEN, e.g. `just serve --host 0.0.0.0`
serve *args:
    uv run th serve {{args}}

# Strip plot of per-run tokens, e.g. `just plot my-exp harness,ref`; writes reports/
plot exp by="harness,ref":
    uv run th report --experiment {{exp}} --by {{by}} --svg reports/{{exp}}--{{replace(by, ",", "+")}}.svg

# Compare two values of a key, e.g. `just compare ref main complex --experiment x`
compare *args:
    uv run th compare {{args}}

# Measure stored runs with an experiment's current `metrics:`
metrics exp *args:
    uv run th metrics {{exp}} {{args}}

# The old name, kept: experiments name this tag, and it is part of each run ID.
image := "token-harness-agents:1"
engine := "${TD_CONTAINER_ENGINE:-${TH_CONTAINER_ENGINE:-$(command -v docker >/dev/null && echo docker || echo container)}}"

# Build the pinned harness image that `container:` experiments run in (Docker, else Apple's `container`)
image:
    {{engine}} build -t {{image}} container

# Save the image, so a run can resume on it after a rebuild changed the tag
image-save:
    mkdir -p ~/.cache/tokendiff/images
    docker save {{image}} | gzip > ~/.cache/tokendiff/images/$(docker image inspect --format '{{"{{"}}.Id{{"}}"}}' {{image}} | cut -d: -f2 | cut -c1-12).tar.gz

# Build the fixture repos experiments point at (fixtures/*-repo)
fixtures:
    #!/usr/bin/env bash
    set -euo pipefail
    jobs=$(sysctl -n hw.ncpu 2>/dev/null || nproc 2>/dev/null || echo 4)
    for d in fixtures/*/common; do dirname "$d"; done | xargs -P "$jobs" -I{} scripts/ccn-fixture.sh "{}"

prices-update:
    uv run th prices update
