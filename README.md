<img src="docs/assets/tokendiff.svg" width="64" height="64" alt="">

# tokendiff

_A benchmark without an interval is a guess._

[tokendiff.dev](https://tokendiff.dev)

[![CI](https://github.com/Temikus/tokendiff/actions/workflows/ci.yml/badge.svg)](https://github.com/Temikus/tokendiff/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](LICENSE)

Find out how many tokens a coding agent spends on a task, what that costs, and whether it got the
task right. Then change one thing (the harness, the model, the system prompt, the skills, the
branch) and measure again.

tokendiff runs every combination of

> **codebase @ ref × task × harness × model × profile × repeat**

with each run isolated from the others and from your own setup. It records tokens per model,
cost, wall time, the size of the change, how the agent worked (tool calls, largest request) and an
optional pass/fail check. It reports medians per combination, and compares two values of any
dimension with a confidence interval.

Supported harnesses: [Claude Code](https://claude.com/claude-code) (`claude-code`),
[pi](https://github.com/badlogic/pi-mono) (`pi`), [opencode](https://opencode.ai) (`opencode`) and
[Codex CLI](https://github.com/openai/codex) (`codex`).

The command is `tokendiff`. `th` is a short name for it, and `token-harness`, the project's old
name, still works too. Environment variables start with `TD_`; the old `TH_` names still work.

> [!WARNING]
> Agents run in full-auto mode, with no permission prompts. Each run gets its own git worktree
> and an empty `HOME`, but it is **not sandboxed**: an agent can still reach the rest of your
> filesystem and the network. Only run tasks and codebases you'd trust an unattended agent with.

> [!NOTE]
> The Claude Code, opencode and pi parsers have parsed thousands of real runs. The Codex CLI parser
> has not yet been checked against a real event stream. Whichever harness you use, run the live
> check in step 3 below before trusting any numbers. It takes a minute and costs a few cents.

## Quick start

**1. Install.** You need [uv](https://docs.astral.sh/uv/), [just](https://just.systems), git, and
Docker or Apple's [`container`](https://github.com/apple/container). Experiments run the harnesses
in a pinned image (see [Containers](docs/manual.md#containers)). For codex, or an experiment with
`local: true`, also install the harness CLIs (`claude`, `pi`, `opencode`, `codex`).

```sh
uv sync
just image
just test
```

**2. Add API keys.** Runs use API keys, not your subscription logins, because every run starts
from an empty config dir. `just` loads `.env`, and every `*_API_KEY` variable is passed to runs.

```sh
cp .env.example .env    # then fill it in
```

| Used by | Variable |
|---|---|
| Anthropic models (claude-code, pi, opencode) | `ANTHROPIC_API_KEY` |
| codex | `CODEX_API_KEY` |
| OpenAI models (pi, opencode) | `OPENAI_API_KEY` |
| OpenRouter models (claude-code, pi, opencode) | `OPENROUTER_API_KEY` |
| Bedrock models (claude-code, pi, opencode) | `AWS_PROFILE`; see [Bedrock](docs/manual.md#bedrock) |

**3. Check the harnesses work.** This runs each harness in the image once on a toy repo and checks
that tokens, cost and the pass/fail check all come through. `TD_LIVE_LOCAL=1` runs the harnesses
installed on your machine instead, including codex, which the image doesn't have.

```sh
just test-live
```

**4. Try it on Claude.** `experiments/try-claude.yaml` makes the same change to a clean package
and to the same code padded to 5.6x its size, 5 runs each in Claude Code on Sonnet, in the image.
It needs only `ANTHROPIC_API_KEY`, and 10 runs cost about 1 USD.

```sh
just fixtures                              # build the fixture repos once
just plan experiments/try-claude.yaml      # what would run; spends nothing
just run experiments/try-claude.yaml
uv run tokendiff compare ref flat flat-padded --experiment try-claude
```

`compare` prints the ratio of the two cells' median tokens, with a bootstrap confidence interval.
If the interval includes 1.00, the data doesn't show a difference yet. See
[Comparing two cells](docs/manual.md#comparing-two-cells) for every column.

`experiments/example.yaml` asks every harness, codex included, to add a `HELLO.md` to this repo.
It sets `local: true`, so it uses your installed harnesses.

## How it works

```
experiment.yaml ──th plan──▶ list of runs ──th run──▶ runs/<exp>/<run_id>/   (raw events, diff, logs)
                                                   └▶ results.db           (one row per run, usage per model)
                                                         │
                             prices/ ──────────────th report──▶ table per cell (tokens, cost, pass rate)
                                                   └th compare─▶ ratio between two cells, with a CI
```

An experiment is a YAML file that lists what to cross. A run is one combination, run once, and is
identified by a hash of everything that went into it, so `th run` is safe to stop and start again:
it skips runs already recorded, and re-runs only what an edit to a profile, task or harness
version affects. Cost is computed from the price table each time you report, never stored, so a
price fix needs no re-run.

## Documentation

The [manual](docs/manual.md) is the full reference:

- [Writing an experiment](docs/manual.md#writing-an-experiment): experiment and task files,
  profiles, refs, prompt caching, containers, repo variants (preflight) and code metrics.
- [Running](docs/manual.md#running): watching, resuming, retries, and running on another machine.
- [Reading results](docs/manual.md#reading-results): the report's columns, comparing two cells,
  prices, and querying `results.db`.
- [Getting fair comparisons](docs/manual.md#getting-fair-comparisons): how not to fool yourself.
- [Troubleshooting](docs/manual.md#troubleshooting).

## Research

This project started as a way to answer one question: does messy code cost a coding agent more
tokens? The pre-registered experiments and their results are published at
[tokentax.fyi](https://tokentax.fyi).

## Development

```sh
just test                       # unit tests; no API calls. Container tests need `just image`
just test-live                  # each harness in the image once for real; needs keys, costs cents
TD_CAPTURE=1 just test-live     # same, and save the event streams to tests/fixtures/
just lint
just fmt
```

The code is in `src/tokendiff/`. The manual's [Development](docs/manual.md#development)
section maps the modules and explains how to add a harness.

## License

[Apache 2.0](LICENSE). Third-party code and data are listed in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
