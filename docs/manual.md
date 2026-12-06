# tokendiff manual

The full reference. To install and make a first run, start with the [README](../README.md).
Examples use `th`, the short name for `tokendiff`. Both are the same program, and so is the
older `token-harness`. Environment variables start with `TD_`; the older `TH_` names still work,
and `TD_` wins when both are set.

- [Concepts](#concepts)
- [Writing an experiment](#writing-an-experiment)
- [Running](#running)
- [Reading results](#reading-results)
- [Getting fair comparisons](#getting-fair-comparisons)
- [Troubleshooting](#troubleshooting)
- [Development](#development)

## Concepts

| Term | Meaning |
|---|---|
| **Experiment** | A YAML file listing the targets, harnesses, models and profiles to cross, plus the task and repeat count. |
| **Target** | A git repo (local path or URL) and the refs to test it at. |
| **Task** | The prompt, plus optional `setup` and `verify` commands. An experiment can have several; a target can bring its own. |
| **Profile** | What the agent is configured with: system prompt, global instructions, skills, settings. `baseline` means the harness defaults. |
| **Preflight** | A named change made to the repo before the agent starts, such as deleting `CLAUDE.md`. Lets you compare the same code with and without it. |
| **Metric** | A command you supply that measures the code the agent started from, such as its cyclomatic complexity. Reported next to tokens, so you can see what the agent's cost tracks. |
| **Run** | One combination, executed once. It is identified by a hash of everything that went into it. |
| **Cell** | All runs that share the grouping keys of a report (by default: harness, model, profile, task, cache, preflight, ref). |

```
experiment.yaml ──th plan──▶ list of runs ──th run──▶ runs/<exp>/<run_id>/   (raw events, diff, logs)
                                                   └▶ results.db           (one row per run, usage per model)
                                                         │
                             prices/ ──────────────th report──▶ table per cell (tokens, cost, pass rate)
                                                   └th compare─▶ ratio between two cells, with a CI
```

### What happens in a run

1. **Check out.** The repo is cloned once into a bare mirror under
   `~/.cache/tokendiff/repos` and fetched on later runs. Each run gets a detached worktree at the
   exact commit, in a private temp dir (`$TMPDIR/token-harness-<uid>/<run_id>/`, mode 0700). The
   worktree belongs to a bare repo of the run's own, which holds only that commit and its history,
   with no branches or tags, so the agent can't read the code at other refs. Your own checkout is
   never touched. The worktree is kept outside your home dir because claude-code
   and pi also read `CLAUDE.md` and `AGENTS.md` from every parent of their working dir, all the
   way up to `/`. If a parent of the temp dir has one, `th plan` warns and `th run` refuses to
   start.
2. **Isolate.** The run gets a fresh `HOME`, fresh XDG dirs, its own `TMPDIR`, and each
   harness's config dir pointed inside it. The environment is built from an allowlist (`PATH`,
   locale, `*_API_KEY`, `passthrough_env`) instead of inherited from your shell. Your global
   `CLAUDE.md`, rules, skills, plugins and logins never reach the agent.
3. **Install config.** Copy [`harness-config/default/<harness>/`](#harness-config), if it exists, into
   that empty config dir, then install the profile on top.
4. **Preflight.** Make the run's [preflight](#changing-the-repo-preflight) changes, if any, and
   commit them.
5. **Setup.** Run the task's `setup` command. Its tokens aren't counted, since it isn't the agent.
6. **Precheck.** Run `verify` once. It must fail: a task that already passes on this ref would
   measure nothing, so the run stops as an `infra_error`. See [Task file](#task-file).
7. **Agent.** Run the harness headless with the prompt, saving its JSON event stream to
   `events.jsonl`. When it exits or hits the timeout, its whole process group is killed, so no
   tool process it started keeps spending.
8. **Verify.** Run the task's `verify` command. Exit 0 counts as a pass.
9. **Record.** Save the agent's changes as `diff.patch` and count its lines, parse token usage and
   tool calls from the events, and write a row to `results.db`.
10. **Measure.** Run the experiment's [metrics](#measuring-the-code-metrics) in a clean checkout
    of the commit the agent started from. Then delete the worktrees.

## Writing an experiment

Paths in experiment files (`task:`, `tasks:`) and the `profiles/` dir are relative to the directory
you run `th` from, normally the repo root.

### Experiment file

```yaml
# experiments/skills-vs-baseline.yaml
name: skills-vs-baseline          # results are grouped under this name
tasks: [tasks/fix-flaky-test.md, tasks/add-endpoint.md]   # or `task:` for just one
repeats: 5                        # runs per combination
jobs: 1                           # runs in parallel
seed: 0                           # run order is shuffled with this seed
order: shuffled                   # or blocked: every combination once per repeat, in turn
passthrough_env: [GOPATH]         # extra host env vars the task needs

targets:
  - repo: ~/Code/foo              # local path or git URL
    refs: [main, feature-x]       # default: [HEAD]
  - repo: ~/Code/bar
    tasks: [tasks/bar-feature.md] # this repo's own tasks, instead of the list above

harnesses: [claude-code, pi, opencode, codex]
models: [anthropic/claude-sonnet-5-5, openai/gpt-5]
profiles: [baseline, with-skills]
cache: [default, off]             # prompt caching; see below. Default: [default]
retry:                            # re-run sessions that end on an API failure; see below
  retries: 2                      # default 0: off
  backoff: 30                     # seconds before the first retry, doubled each time
  max_backoff: 600                # longest single wait
preflight:                        # repo variants; see below. Default: repo as checked out
  original:
  no-agent-docs:
    remove: ["**/CLAUDE.md", "**/AGENTS.md"]
pin_upstream: true                # OpenRouter models: stick to one upstream; see below
container: token-harness-agents:1 # run in a pinned image; see below. Or `local: true`
metrics:                          # measure the code; see below
  ccn: lizard-ccn.sh
```

Models are always written as `provider/model`. A combination a harness can't run, such as
`codex` with an Anthropic model, is dropped, and `th plan` lists each one dropped.

Tasks are named by their file stem (`tasks/fix-flaky-test.md` is `fix-flaky-test`), so two task
files can't share one. Editing a task file changes its hash, and so the ID of every run that used
it; the next `th run` runs those again. Give a changed task a new file name to keep the old runs
in a separate cell, as with [profiles](#profiles).

### Prompt caching

`cache` makes prompt caching a matrix dimension, so you can measure what it saves. Values:

| Value | Meaning |
|---|---|
| `default` | Whatever the harness normally does |
| `off` | Ask the harness not to use prompt caching |
| `long` | Ask for longer cache retention |

Support depends on the harness. Combinations it can't do are dropped, and `th plan` lists them:

| Harness | `off` | `long` |
|---|---|---|
| claude-code | yes (`DISABLE_PROMPT_CACHING=1`) | yes, 1h cache writes (`ENABLE_PROMPT_CACHING_1H=1`) |
| pi | no: its CLI has no way to turn caching off | yes (`PI_CACHE_RETENTION=long`: Anthropic 1h, OpenAI 24h) |
| opencode | no setting found | no setting found |
| codex | no: OpenAI caches automatically on the server | not confirmed |

Things to know:
- **`off` only stops the harness from asking for caching.** Providers that cache automatically,
  such as OpenAI and many OpenRouter backends, still cache. Check the report's `cache hit` column
  to see what actually happened.
- **Runs can warm the cache for each other.** A repeat that starts within the cache lifetime of
  an earlier run with the same prompt reads what that run wrote, so later repeats can look
  cheaper than the first. Run order is shuffled, which spreads this out but doesn't remove it.
- **A profile's `env` wins.** If a profile sets one of the variables above itself, its value
  is used.
- Run IDs only include `cache` when it isn't `default`, so adding the field to an experiment
  doesn't re-run results you already have.

`experiments/cache-claude.yaml` compares `default` and `off` in Claude Code.

### Choosing refs

Each target expands into one run per resolved commit. Refs are resolved against the latest fetch
of the repo, and two refs pointing at the same commit are only run once.

| Selector | Example | Expands to |
|---|---|---|
| Branch, tag or SHA | `main`, `v1.2.0`, `3f9c2ab` | that commit |
| Glob | `glob: "release/*"` | every matching branch and tag |
| Range | `range: v1.0.0..v2.0.0` | every commit in the range, oldest first |
| Sampled range | `range: v1.0.0..v2.0.0`<br>`sample: 5` | 5 evenly spaced commits, always including the first and last |

```yaml
targets:
  - repo: https://github.com/org/bar
    refs:
      - main
      - glob: "release/*"
      - range: v1.0.0..v2.0.0
        sample: 5
```

Run `th plan` to see exactly which commits a glob or range picked before you spend anything.

### Task file

A Markdown file. Optional YAML front matter, then the prompt.

```markdown
---
setup: uv sync          # runs before the agent; not counted
verify: just test       # exit 0 = pass; without it, pass/fail isn't recorded
verify_before: must_fail   # default; `ignore` skips the precheck
timeout: 1800           # seconds; applies to setup, precheck, agent and verify separately
---
Fix the flaky test in tests/test_sync.py. Don't change any other test.
```

Write `verify` so it checks the outcome, not the method. A check like "tests pass" works for every
harness. A check like "the agent ran pytest" doesn't.

To record partial credit, have `verify` print a line like `68/75 prices right`. The last such
`N/M` line in `verify.log` is stored as the run's `verify_score` (0.91 here), pass or fail.

Before the agent starts, `verify` is run once and must fail. If it passes, the ref already
satisfies the task (a bug in the task, or the wrong ref), and the run stops as an `infra_error`
without spending tokens. Its output is in `precheck.log`. Set `verify_before: ignore` for a task
whose `verify` can legitimately pass before the agent runs, such as "the test suite still passes".

### Profiles

A profile is a directory under `profiles/`. Every file in it is optional. `baseline` needs no
directory at all: it means "harness defaults".

```
profiles/with-skills/
  profile.yaml            # see below
  system.md               # system prompt text
  instructions.md         # global memory file, the equivalent of ~/.claude/CLAUDE.md
  skills/<name>/SKILL.md  # one directory per skill
  overrides/claude/settings.json
  overrides/opencode/opencode.json
  overrides/pi/settings.json
  overrides/codex/config.toml
```

```yaml
# profile.yaml
system_prompt: append     # append to the harness default (default), or replace it
extra_args:               # extra CLI flags, per harness
  pi: ["--thinking", "high"]
env:                      # extra env vars for every harness
  MAX_THINKING_TOKENS: "8000"
```

Editing any file in a profile changes its hash, and so the ID of every run that uses it. The next
`th run` runs those combinations again. The old results stay in the database, and `th report`
groups by profile **name**, so old and new runs end up in the same cell. To compare a changed
profile cleanly, give it a new name (copy the directory) or use a new experiment name.
Upgrading a harness behaves the same way.

Each harness gets the profile in its own native way:

| Profile part | claude-code | pi | opencode | codex |
|---|---|---|---|---|
| `system.md`, append | `--append-system-prompt` | `--append-system-prompt` | listed in `instructions` | `-c developer_instructions=…` |
| `system.md`, replace | `--system-prompt` | `--system-prompt` | custom primary agent via `--agent` | `-c model_instructions_file=…` |
| `instructions.md` | `CLAUDE.md` in config dir | `AGENTS.md` in agent dir | `AGENTS.md` in config dir | `AGENTS.md` in `CODEX_HOME` |
| `skills/` | `skills/` in config dir | `--skill <dir>` each | `skills/` in config dir | `skills/` in `CODEX_HOME` |
| `overrides/…` | `settings.json` | `settings.json` | merged into `opencode.json` | `config.toml` |
| Config dir | `CLAUDE_CONFIG_DIR` | `PI_CODING_AGENT_DIR` | `OPENCODE_CONFIG_DIR` | `CODEX_HOME` |
| Providers | anthropic | any | any | openai |

### Harness config

Some setup is needed for a harness to work at all, and isn't part of what you're comparing. An
example is registering a model the harness doesn't know yet. Put those files in
`harness-config/default/<harness>/`. Before each run of that harness, the whole directory is copied into
its config dir (the last row of the table above), and the profile is installed on top. So a
profile's own override of the same file wins, except for opencode's `opencode.json`, where the
two are merged.

```
harness-config/
  default/                  # used unless --harness-config says otherwise
    pi/models.json          # ends up in pi's PI_CODING_AGENT_DIR
    opencode/opencode.json  # see below
  omlx-container/           # local oMLX models from inside the container; see below
```

`opencode/opencode.json` changes two defaults that would otherwise skew runs:
- It denies paths outside the work dir, so a mistyped path comes back to the model as a tool
  error. By default `opencode run` auto-rejects the permission prompt, which ends the session.
- It turns off session titles, which opencode generates with a separate small model whose tokens
  never appear in the run's usage.

Editing a file in `harness-config/default/pi/` changes the run IDs of pi runs only, so the next `th run`
repeats just those. Other harnesses and the profile hashes are unaffected. Use
`--harness-config <dir>` on `plan` and `run` to use another set, e.g.
`--harness-config harness-config/omlx-container`. Only the files' paths inside each harness's dir
and their contents count toward the run ID, so moving a set doesn't change it.

### Containers

Harnesses installed on your machine update when they like, and the agent also uses your python,
git and rg. So every experiment must say where it runs: `container:` names an image, and
`local: true` uses your machine's harnesses. `th plan` refuses an experiment with neither, or
both.

`just image` builds
[`container/Dockerfile`](../container/Dockerfile) as `token-harness-agents:1`, with exact versions of
claude-code, opencode, pi, node, python, git, rg and uv.

Runs use Docker if it's installed, else Apple's [`container`](https://github.com/apple/container).
Set `TD_CONTAINER_ENGINE` to `docker` or `container` to choose. With `container`:
- Each container gets 4 GB of memory (the default is 1 GB).
- `container run` can't start an image by digest, so `th plan` tags the one it pinned as
  `tokendiff-pinned:<digest>`.
- To reach a server on the host's loopback (a local model), create a DNS name once, as admin:
  `sudo container system dns create host.container.internal --localhost 203.0.113.113`, then
  use `http://host.container.internal:<port>` from the image.
- `just image-save` is Docker only.

- `setup`, the precheck, the agent and `verify` run in the image. Preflight, the diff and metrics
  stay on the host.
- The run's temp dir is mounted at the same path, and the container runs
  as your uid, so paths in prompts and logs don't change.
- Env vars go to `<engine> run` by name only (`-e NAME`), so keys never appear in `meta.json`.
  `PATH`, `SHELL` and `MISE_*` stay behind.
- `harness_version` is read from the image. The image name is part of the run ID; its digest is
  recorded per run instead. If you rebuild the image, `th plan` and `th run` refuse to add runs to
  an experiment that started on the old digest. `just image-save` keeps a copy in
  `~/.cache/tokendiff/images/` to `docker load` again.

Changing a version in the Dockerfile? Also bump the tag in the `justfile`, so the new image gets
new run IDs.

### Changing the repo (preflight)

A preflight is a named change made to the repo before the agent starts. Each one is a dimension
of the matrix, like profiles, so you can measure what the change does to token use.

```yaml
preflight:
  original:                                    # empty: the repo as checked out
  no-agent-docs:
    remove: ["**/CLAUDE.md", "**/AGENTS.md"]   # globs from the repo root; files or dirs
  slim:
    run: slim.sh                                 # shell, run in the worktree after `remove`
```

- **Include an empty entry** if you want the unchanged repo as a baseline. Without `preflight`,
  every run uses the repo as checked out.
- **`run`** gets the run's environment, with this project's `scripts/` dir first on `PATH`, so
  a script kept there is called by name. `TD_ROOT` (the directory you ran `th` from) is set too,
  but needs quoting if the path has spaces, and YAML drops double quotes. If it exits non-zero, the run is an `infra_error`.
- **The change is folded into the checked-out commit** (an amend that keeps its message and
  author) before the agent starts. So the agent sees a clean `git status` and has no reason to
  put the files back. Its recent commits look the same as in an unchanged run, which matters
  because claude-code puts them in its system prompt. `diff.patch` shows only the agent's changes.
- **Run IDs** include what the preflight does, not its name: the `remove` list, the `run`
  command, and the contents of any script in `scripts/` (or under `TD_ROOT`) that the command
  names. So editing `scripts/slim.sh` re-runs its runs too. Scripts elsewhere aren't tracked. An empty entry keeps
  the IDs of runs made before preflight existed.
- **Renaming keeps versions apart.** The report groups by name. If you edit a preflight (or a
  profile) and keep its name, `th report` notes that old and new runs share a cell.

`th plan` applies each preflight's `remove` to each ref and shows what it changes:

```
preflight no-agent-docs @ v0: 2 files changed, 2 deletions(-)
preflight no-agent-docs @ main: changes nothing; its runs would repeat the unchanged repo
```

`run` commands aren't run in the preview, since they may be slow or touch things outside the
worktree. Pass `--preview-run` to include them, or `--no-preview` to skip the preview when an
experiment has many refs.

### Measuring the code (metrics)

A metric is a shell command that measures the code the agent started from. Which tool and which
number is up to you; the harness runs it, stores the result, and puts it next to the tokens.

```yaml
metrics:
  ccn: lizard-ccn.sh                        # the whole checkout, once per commit
  ccn-touched: {run: lizard-ccn.sh, scope: touched}   # only the files the agent changed
  loc: git ls-files '*.py' | xargs wc -l | tail -1 | awk '{print $1}'
```

**Contract.** The command runs in a clean checkout of the run's base commit (after preflight, so
it sees what the agent saw, and never the agent's edits or `setup`). The last non-empty line of
its stdout is either a number or a JSON object of numbers: `{"avg": 3.2, "max": 19}` becomes
`ccn.avg` and `ccn.max`. If it exits non-zero, times out (the task's `timeout`), or prints
something else, that metric is skipped for the run and the reason is in `metrics.log`; the run's
status is unaffected. This project's `scripts/` dir is first on `PATH`, so a script kept there is
called by name (`TD_ROOT` is set too; see [preflight](#changing-the-repo-preflight)). Other
tools must be on the host's `PATH` (`uvx lizard`, `radon`…), since `setup` hasn't run in that
checkout. They share your uv cache (`UV_CACHE_DIR`), so a `uvx` tool installs once, not once per
run.

**Scope.** `repo` (default) measures once per commit and reuses the result for every run there.
`touched` runs once per run with `TD_FILES` set to a file listing the paths from `diff.patch`,
so it can measure just the code the agent had to change, as it was before the change. Files the
agent created aren't in the checkout; scripts should skip paths that don't exist. `after` runs once
per run in the base checkout with the run's `diff.patch` applied, so it measures the agent's result
(and any setup output git doesn't ignore, which is in the patch too); compare it with a `repo`
metric of the same command to see what the change did. If the patch doesn't apply, the metric is
skipped.

**Run IDs don't change** when you add or edit a metric, because it measures the input rather
than changing it. `th metrics experiments/x.yaml` measures runs already in the database with the
experiment's current `metrics:`; `--missing` limits that to runs that lack one.

Ready-made metric scripts, in [`scripts/`](../scripts):

- [`lizard-ccn.sh`](../scripts/lizard-ccn.sh) wraps [lizard](https://github.com/terryyin/lizard),
  which reads most languages, and prints average and maximum cyclomatic complexity, function count
  and NLOC. [`lizard-dup.sh`](../scripts/lizard-dup.sh) prints its duplicate-code rate. Both run
  lizard 1.25.0, offline once it's cached, handle both scopes, and fail if lizard does.
- [`fta.sh`](../scripts/fta.sh) runs [FTA](https://ftaproject.dev) 3.1.0 on TypeScript: cyclomatic
  complexity, line count, FTA score and 11 Halstead measures, each as a max and a sum over files.
  FTA scores whole files, so splitting a function doesn't change its `cyclo`. Pass the directory
  to measure (`fta: fta.sh shipping`). It needs `node` and `npx`.

[`experiments/complexity.yaml`](../experiments/complexity.yaml) measures two refs of a repo you
supply. [`experiments/complexity-shipping.yaml`](../experiments/complexity-shipping.yaml) runs as
is, on fixture repos that `just fixtures` builds from [`fixtures/`](../fixtures): one package
written twice, flat and tangled, with the same tests and behaviour. `shipping-large` also has
`flat-padded`, the flat code padded to about tangled's size, which `experiments/try-claude.yaml`
uses.

To read the results: `th report --show ccn.avg,loc` adds a median column per metric, and
`th compare ref simple complex --metric ccn-touched.avg` works like any other metric.

### Example: a free model on OpenRouter

`experiments/openrouter-nemotron.yaml` runs NVIDIA's Nemotron 3 Ultra through
[OpenRouter](https://openrouter.ai)'s free tier, in pi and opencode, with and without the `terse`
profile. That makes 8 runs at no cost.

```yaml
name: openrouter-nemotron
task: tasks/example.md
repeats: 2
jobs: 1
targets:
  - repo: .
    refs: [HEAD]
harnesses: [pi, opencode]
models: [openrouter/nvidia/nemotron-3-ultra-550b-a55b:free]
profiles: [baseline, terse]
retry: {retries: 2, backoff: 60}
```

```sh
echo 'OPENROUTER_API_KEY=sk-or-...' >> .env
just plan experiments/openrouter-nemotron.yaml
just run experiments/openrouter-nemotron.yaml
just report --experiment openrouter-nemotron
```

Things to know:

- **Model IDs** are `openrouter/` followed by OpenRouter's own ID, as listed at
  [openrouter.ai/models](https://openrouter.ai/models). Pick a model that supports tool calling,
  since agents can't work without it.
- **pi needs the model registered.** pi ships with a fixed model list, and version 0.66.1 doesn't
  include Nemotron 3 Ultra. [`harness-config/default/pi/models.json`](#harness-config) adds it to pi's
  built-in `openrouter` provider for every pi run. To use another new model, add an entry there; check that
  pi accepts it with `pi --list-models <name>` (with `OPENROUTER_API_KEY` set). opencode fetches
  its model list from [models.dev](https://models.dev) and needs nothing extra.
- **claude-code reaches OpenRouter through its Anthropic-compatible API.** For an `openrouter/…`
  model it sets `ANTHROPIC_BASE_URL`, sends `OPENROUTER_API_KEY` as the token, and points every
  model slot (including background and subagent calls) at that model, never a paid default. It
  drops `CLAUDE_CODE_OAUTH_TOKEN` even if passed through. OpenRouter only guarantees this with
  Anthropic models, so check a new model with one run first. codex can't use OpenRouter yet.
  An `omlx/…` model goes the same way to oMLX's Anthropic API on `127.0.0.1:8000`, with
  `OMLX_API_KEY`. In the container, `harness-config/omlx-container/claude-code/settings.json`
  points it at the host instead; its `env` wins over the run's.
  [`smoke-omlx-container`](../experiments/smoke-omlx-container.yaml) checks all three harnesses.
- **Free models are rate limited.** OpenRouter caps free models at about 20 requests a minute, and
  a daily number that depends on whether your account has credits. One agent run makes many
  requests. If a limit hits before the agent spends any tokens, the run is an `infra_error` and is
  retried on the next `th run`. If it hits partway through, the session is
  [retried](#retrying-api-failures) up to twice, a minute apart, then two minutes. If it still
  fails, the run counts as an `error`, so compare `ok` counts across cells before trusting the
  token figures.
- **The daily free-model limit stops `th run`.** Retrying can't get past it, so the run that hit
  it becomes an `infra_error`, even if it spent tokens, and no further runs start. Run `th run`
  again after the limit resets (00:00 UTC) to pick up where it stopped. With `order: blocked`,
  `just tranche <experiment> 0 9` runs blocks 0 to 9 one at a time and exits 3 at the limit, so
  you choose how far a session goes.
- **Cost shows as $0**, because the price table lists the `:free` model at zero. Token counts are
  still real. To estimate what the paid model would cost, add an alias in
  `prices/overrides.yaml`:
  ```yaml
  aliases:
    openrouter/nvidia/nemotron-3-ultra-550b-a55b:free: openrouter/nvidia/nemotron-3-ultra-550b-a55b
  ```

#### Choosing and recording the upstream

OpenRouter sends each request to one of several upstream providers that serve the model (the
paid Nemotron has DeepInfra, BaseTen and Venice). Speed, errors and caching can differ between
them.

**Recording.** For pi, `th run` asks OpenRouter which upstream served each request and stores
it in the `upstream` column (e.g. `Nvidia`, or `Nvidia 3, Chutes 1` when they differ). Each
request's details (upstream, OpenRouter's own token counts, latency) go in `openrouter.json` in
the run dir. Use `just report --by harness,upstream` to compare. opencode doesn't keep the
request IDs this needs, so its runs show `-`. To fill in runs recorded before this existed:

```sh
th upstream --experiment openrouter-nemotron   # needs OPENROUTER_API_KEY
```

**Pinning.** With `pin_upstream: true` in the experiment, `th` picks one upstream per OpenRouter
model and sends every request only there. It takes the first healthy one OpenRouter lists, and
`th plan` shows the choice:

```
pinned openrouter/nvidia/nemotron-3-ultra-550b-a55b:free to upstream nvidia (new)
```

- pi and opencode can pin. Other harnesses are dropped from the plan for OpenRouter models.
- A pinned run doesn't fall back to another upstream. If that one is down, the run fails, and
  [`retry`](#retrying-api-failures) can try it again later.
- The choice sticks. Later `th plan`/`th run` calls reuse the upstream the experiment's
  earlier runs were pinned to, so resuming can't move to a different one. Pass `--repin` to
  choose again; the upstream is part of the run ID, so the new choice gets runs of its own.

### Bedrock

A `bedrock/…` model runs through Amazon Bedrock, paid for by an AWS account instead of an API
key. The part after `bedrock/` is Bedrock's own ID for the model, usually a cross-region
inference profile such as `us.anthropic.claude-haiku-4-5-20251001-v1:0`
(`aws bedrock list-inference-profiles` lists them).

```sh
# .env
AWS_PROFILE=my-sandbox/BedrockDevTools
AWS_REGION=us-west-2                              # the default
TD_BEDROCK_TAGS=team=my-team,bedrock-user=me@example.com
```

```sh
aws sso login --profile my-sandbox/BedrockDevTools
just plan experiments/smoke-bedrock.yaml          # checks the login; creates nothing
just run experiments/smoke-bedrock.yaml           # three harnesses at once
```

Things to know:

- **Credentials come from the profile, through the `aws` CLI.** A run's empty `HOME` has no
  `~/.aws`, so each run gets the profile's temporary key in its environment instead, fetched
  again when it is close to expiry. If the login lapses part-way, the remaining runs are
  `infra_error`; sign in and `th run` again.
- **`TD_BEDROCK_TAGS` tags the spend for Cost Explorer.** AWS can't tag a call to an on-demand
  model, only an *application inference profile* the call goes through. For each model,
  `th run` creates one named `th-<model>-<hash of the tags>` with your tags, and reuses it in
  every experiment. Different tags make a new profile; nothing is retagged or deleted. Without
  the variable, the model is called directly and the spend is untagged.
- **A tag key only shows in Cost Explorer once it is activated** as a cost allocation tag, in
  the Billing console of the organisation's management account. Activation takes up to a day
  and isn't retroactive, so use keys your organisation already has active where you can.
- **Cost per run still comes from `th report`**, priced from tokens like any other model. Cost
  Explorer shows a daily total per tag value, enough to tell this spend from the account's
  other use.
- **Through a tagged profile, pi and opencode can't tell which model they are calling**, since
  its ARN doesn't name one. The harness tells them enough to keep prompt caching on
  (`AWS_BEDROCK_FORCE_CACHE` for pi, the cache format for opencode 2), and prices the run as
  the model you named. Their own cost figure is wrong, so `th report` prints a
  `cost mismatch` line for those runs; go by the computed cost. Checked on claude-code
  2.1.312, pi 0.66.1 and opencode 1.18.32 and 2.2.5; after a harness upgrade, run
  `just test-live -k bedrock` (in the image), which fails if caching stops.
- **Parallel runs share the account's Bedrock quota.** With a high `jobs`, expect throttling:
  set [`retry`](#retrying-api-failures), and see the note on timing under
  [Getting fair comparisons](#getting-fair-comparisons).
- **Your role needs** `bedrock:InvokeModel*`, and for tags `bedrock:ListInferenceProfiles`,
  `GetInferenceProfile`, `CreateInferenceProfile` and `TagResource`.

## Running

```sh
just plan experiments/x.yaml                 # list resolved refs, dropped combos, run counts
just run experiments/x.yaml                  # run everything not yet recorded
just run experiments/x.yaml --jobs 4         # override the experiment's parallelism
just run experiments/x.yaml --only harness=pi --only profile=baseline
just run experiments/x.yaml --keep           # keep each run's HOME, to inspect what the agent saw
```

`--only key=value` works on `plan` and `run`, can be repeated, and accepts `repo`, `ref`, `sha`,
`harness`, `model`, `profile`, `task`, `cache`, `preflight` and `repeat`.

Without `just`, use `uv run th …` (on iCloud Drive, see [Troubleshooting](#troubleshooting)).

### Watching a run

In a terminal, `th run` shows a live display: one row per active run, and an overall bar with an
estimate of the time left. Each finished run is printed above it.

```
✓ ok          pi · nvidia/nemotron-3-ultra-550b-a55b:free · terse · HEAD #0  22,714 tok  0:20  verify pass  1 API error, retried OK
⠼  opencode · nvidia/nemotron-3-ultra-550b-a55b:free · baseline · HEAD #1  agent   1:35 / 30:00  12 events · 9,800 tok   last event 0:47 ago
⠼  pi · nvidia/nemotron-3-ultra-550b-a55b:free · baseline · HEAD #0        verify  0:03
━━━━━━━━━━━╺━━━━━━━━━━━━━━━━━━  3/8 runs  2:31 elapsed · ~1:26 left
```

To tell whether an agent is stuck, watch the last column. It counts the time since the harness
last printed an event. It turns yellow after 30 seconds and red after 2 minutes. A yellow
`API errors` count next to it means the harness is getting errors from the model API and is
probably backing off and retrying, not hung. The token count updates live for pi, opencode and
codex. claude-code only reports usage when it finishes.

When output isn't a terminal (CI, or piped to a file), `th run` prints a plain line as each run
starts and finishes instead.

### Resuming and retries

`th run` is safe to stop and start again. A run is skipped once its ID is in the database. The ID
is a hash of the experiment name, repo, commit SHA, harness and its version, model, profile
contents, task file contents and repeat number. So upgrading a harness or editing a profile or
task re-runs only what it affects.

Every run ends with one of these statuses:

| Status | Meaning | Re-run by `th run`? |
|---|---|---|
| `ok` | Harness exited 0 | no |
| `error` | Harness exited non-zero after spending tokens, or exited 0 but its last API request failed | no |
| `timeout` | Killed at the task timeout after spending tokens | no |
| `parse_error` | Our parser couldn't read the events | no; fix the parser, then `th reparse` |
| `infra_error` | Setup failed, `verify` passed before the agent ran, the harness spent no tokens (bad key, bad flag, crash on start), or an account quota cut it short (OpenRouter's daily free-model limit, a Claude subscription's usage limit, oMLX's memory guard refusing a prompt; `th run` stops there) | **yes**; `th report` and `th compare` leave it out |

Harnesses retry failed API requests themselves (pi waits 2, 4, then 8 seconds). A failed request
that a retry got past doesn't make the run an `error`. It is counted in `api_errors` and shown as
"retried OK". A run is an `error` only if it ends on a failed request. pi exits 0 even then, so
the status comes from the event stream, not just the exit code. `verify` can still pass in that
case if the agent finished the work before the API gave out.

A failed or timed-out run that spent tokens is a result, not noise. Re-running it until it passes
would make every harness look cheaper and more reliable than it is.

#### Retrying API failures

When a provider is overloaded, the harness can give up partway through a session. With `retry`
set in the experiment, `th run` waits and runs the whole session again, from a fresh worktree and
HOME, before it records a result. The waits double each time (`backoff`, then 2×, 4×…), up to
`max_backoff`. Only sessions that ended on a failed API request are retried. A timeout, a crash, or
a failed `verify` is not.

The run's tokens and cost include every attempt, because that is what the result really cost.
The status, `verify` result and diff come from the last attempt. The live display prints a
`↻ retry` line for each retry, and the finished line says `· 2 attempts`. Earlier attempts' files
are kept under `attempts/`. Changing `retry` doesn't change run IDs.

### Where things go

```
results.db                          # all runs and usage
runs/<experiment>/<run_id>/
  meta.json                         # the exact command line and run spec
  setup.log, precheck.log, verify.log   # output of setup, the pre-agent verify, and verify
  events.jsonl.zst                  # the harness's raw event stream, compressed (see below)
  stderr.log                        # the harness's stderr
  diff.patch                        # everything the agent changed
  preflight.log                     # what the preflight removed, and output of its `run`
  metrics.log, touched.txt          # metric commands' stderr and failures; paths given as TD_FILES
  openrouter.json                   # OpenRouter's record of each request: upstream, tokens, latency
  home/                             # only with --keep: the isolated HOME after the run
  attempts/<n>/                     # earlier attempts, when the run was retried
```

Once a run's events are parsed, `th run` compresses `events.jsonl` with zstd. Streaming
harnesses repeat the whole partial reply in every event, so a 35 MB file becomes about 100 KB.
To keep plain files, pass the global option `th --events-compression none run ...` or set
`TD_EVENTS_COMPRESSION=none` in `.env`. `th serve` passes the setting on to its jobs.
`th compress` (or `just compress`) compresses files saved before this was the default, and skips
any changed in the last hour so it doesn't touch a live run. `th reparse`, `th upstream` and the
server read either form. To read one yourself, use `zstdcat events.jsonl.zst | jq`.

### Running on another machine

`th serve` runs on the machine that does the runs, and queues `th run` jobs from the LAN, one at
a time. Results stay in its `results.db` and `runs/`, and `th remote pull` copies an
experiment's runs back.

```sh
# On the runner, from its checkout (just loads .env, so the agents' keys come from there).
# It prints the certificate's fingerprint.
TD_SERVER_TOKEN=... just serve --host 0.0.0.0
# Anywhere else:
export TD_SERVER=https://runner.local:8765 TD_SERVER_TOKEN=...
th remote fingerprint               # compare with what the server printed, then:
export TD_SERVER_FINGERPRINT=SHA256:...
th remote submit experiments/x.yaml --ref main --harness-config harness-config/omlx-container \
  --setup 'just fixtures' --resume 30
th remote jobs                      # status and runs done of the total
th remote log <job> --follow
th remote cancel <job>              # a queued job never starts; a running one stops
th remote version                   # the commit the server runs, and when it started
th remote pull x                    # merge x's runs into ./results.db and ./runs/
```

- **Where a job's code comes from:**
  - It names a repo (default: this checkout's `origin`), a ref, and an experiment path. So push
    first.
  - The server checks that commit out under `.th-server/checkouts/`.
  - It runs `--setup` once per new checkout.
  - It uses the checkout's own `th` when the checkout is this project, so a run uses its
    commit's harness code. Otherwise it uses the server's `th`.
- **`--resume N`:**
  - reruns after a `Stopped:` line (a quota or memory guard), up to N times, `--wait` seconds
    apart;
  - first, it renames cut runs' dirs to `<run>.cut-<time>`, so their logs survive the rerun.
- **Cancelling** (`th remote cancel`, the page's Cancel button, or `POST /api/jobs/<id>/cancel`):
  - a running job's process group gets SIGINT, and the job ends `cancelled` once `th run` exits;
  - finished runs stay, and unfinished ones are dropped, so submitting again runs only the rest.
- **macOS:** jobs run under `caffeinate -i`.
- **Job statuses**, once `th run` exits cleanly, come from its runs: `done` when every run is
  `ok`, `partial` when only some are, and `runs_failed` when none is; the last two name the
  counts. `failed` means the job itself failed (checkout, setup, `th`, or out of resumes).
- **Stopping the server**, by Ctrl-C, `kill`, a closed terminal, or even `kill -9`, stops the
  running job too. Nothing is left running unseen, so a resubmitted job runs alone.
- **The page at `/`:**
  - shows the current job's progress, the queue, logs, experiments, and runs;
  - can queue jobs;
  - asks for the token once.
- **Security:**
  - Every API call needs the token, because a job runs commands on the server.
  - The server listens on 127.0.0.1 unless given `--host`.
- **HTTPS:**
  - The server makes a self-signed certificate on first start, in `.th-server/tls/`, and keeps
    it, so its fingerprint stays the same. Delete that directory to make a new one.
  - `th remote` pins the fingerprint, as SSH pins host keys. It checks the certificate before
    sending the token, and refuses if the fingerprint is unset or doesn't match.
  - It also refuses plain `http://` to anything but loopback. `--no-tls` only works on
    loopback.
  - Browsers warn once about the self-signed certificate. Check its SHA-256 fingerprint in the
    browser's certificate viewer before going on.
- **`pull`:**
  - upserts by run ID, so pulling again only copies runs that changed;
  - rewrites `run_dir` to the local `runs/`.

## Reading results

```sh
just report                                    # all experiments, grouped by harness, model, profile, task, cache, preflight, ref
just report --experiment skills-vs-baseline
just report --by harness,profile               # any of: experiment, repo, ref, sha, harness, harness_version, model, model_served, profile, task, cache, preflight, upstream
just report --show ccn.avg,loc                 # add the experiment's own metrics
just report --csv results.csv
just report --svg plot.svg                     # also draw every run as a dot, one row per cell
just plot skills-vs-baseline harness,ref       # the same, into reports/<experiment>--harness+ref.svg
```

Example output (numbers are illustrative):

```
| harness | model | profile | cache | ref | n | ok | pass (any status) | tokens (median) | tokens IQR | cost (median) | cost/success | wall s (median) | cache hit | API errors |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| claude-code | anthropic/claude-sonnet-5-5 | baseline | default | main | 5 | 5 | 4/5 | 182,400 | 150,210–240,880 | $0.1830 | $0.2410 | 94 | 91% | 0 |
| pi          | anthropic/claude-sonnet-5-5 | baseline | default | main | 5 | 4 | 3/5 | 96,050  | 80,100–131,400  | $0.1120 | $0.1990 | 71 | 84% | 2 |
```

| Column | Meaning |
|---|---|
| `n` | Runs in the cell, of every status. |
| `ok` | Runs where the harness exited 0. |
| `pass` | Runs where `verify` passed, out of runs where it ran. |
| `tokens` | Input (uncached, cache reads, cache writes) plus output, summed over every model the run used, including background helper models. |
| `tokens IQR` | Middle 50% of runs. A wide range means the median alone doesn't tell you much. |
| `cost (median)` | Median cost of one run, from the price table. |
| `cost/success` | Total cost of all runs in the cell divided by the number that passed. Usually the most useful single number: it penalises both waste and failure. |
| `wall s` | Median wall time of the agent step. |
| `cache hit` | Share of the cell's input tokens that were read from the prompt cache. Use it to check that `cache: off` really took effect, and to see how well a harness reuses its prompt prefix. |
| `API errors` | Failed model API requests across the cell's runs, whether a retry got past them or not. A high count with good `ok` numbers means a flaky provider. It also inflates `wall s`, because of the back-off. |
| `lines` | Median lines changed by the agent (insertions plus deletions). Check it before comparing cells: a cell that costs more because the agent wrote more isn't measuring the same thing. The CSV also has `files_median`. |
| `tool calls` | Median number of tool calls (reads, searches, edits, shell commands). `run_tools` in the database has the count per tool name. |
| `peak input` | Median size of the largest single request, in tokens. A higher peak with the same tool calls means the agent carried more context per step. |

The database also has `requests` per run: model API requests that returned usage. With caching
off, tokens are roughly requests times the average context, so it is often the number that explains
a difference (`th compare --metric requests`). It differs from `turns`, which is what the harness
reports (claude-code counts parallel tool calls). codex reports usage per turn, not per request, so
its `requests` is empty. Thinking tokens are in `run_usage.reasoning`, as part of `output`.

Two grouping keys exist only to tell versions apart: `harness_version`, and `model_served`, the
model the API said it ran (a dated snapshot, or several models joined with `+` when a harness used
a helper model). Runs recorded before these columns existed show `-`; `th reparse` fills them in
from the saved events and `diff.patch`.

Under the table the report also lists:
- **Models with no price.** Their runs show `-` for cost. Add them to `prices/overrides.yaml`.
- **Cost mismatches.** Runs where our computed cost differs from the harness's own figure by more
  than 5%. Small gaps are expected (see below). Large ones point at a parser bug.
- **Mixed versions.** A cell that holds runs of different things under one name: a ref such as
  `HEAD` that pointed at different commits over time, a profile, task or preflight edited without
  renaming it, or a harness upgraded between runs. Add `sha` or `harness_version` to `--by` to
  see each version separately.

### Comparing two cells

`th report` shows each cell on its own. To put a number on the difference between two values of a
dimension, with an idea of how sure you can be:

```sh
just compare ref main complex --experiment complexity         # tokens, per harness × model × profile × task
just compare ref main complex --within harness,model          # coarser cells
just compare harness pi opencode --metric peak_input          # any grouping key; any metric
```

```
tokens: ref=complex relative to ref=main
| harness | model | n | median main | median complex | ratio | 95% CI | geo ratio | p | Cliff's δ |
|---|---|---|---|---|---|---|---|---|---|
| claude-code | anthropic/claude-sonnet-5-5 | 10/10 | 182,400 | 271,900 | 1.49× | 1.21–1.83 | 1.44× | 0.002 | +0.84 |
```

| Column | Meaning |
|---|---|
| `n` | Runs on each side. |
| `ratio` | Median of the second value divided by median of the first. `1.49×` means 49% more. |
| `95% CI` | Bootstrap interval of the ratio (2,000 resamples). If it includes 1.00, the data doesn't show a difference. Needs at least 2 runs a side; below 5 it is wide. |
| `geo ratio` | Geometric mean of the second value divided by that of the first. Less jumpy than the median ratio with few runs, and the estimate the `p` column tests. |
| `p` | Two-sided permutation test on log values: the share of ways to split the runs into two groups that differ at least as much as the real split. Exact up to 20,000 splits (8 runs a side), sampled above that. Small means the difference is unlikely to be chance; it says nothing about how big it is. |
| `Cliff's δ` | How consistently one side beats the other, from -1 to +1. `+1.00` means every run on the second side used more than every run on the first; `0` means no ordering. |

`--metric` is one of `tokens` (default), `cost`, `wall`, `lines`, `files`, `tool_calls`,
`peak_input`, `output`, `thinking`, `requests`, `tool_bytes`, `tool_errors`, `score` (the
[`verify_score`](#task-file)), or a name from the experiment's [`metrics:`](#measuring-the-code-metrics). Runs
without a value for the metric (an unpriced model for `cost`) are left out.

`--metric pass` compares how often `verify` passed instead, with a two-sided Fisher exact test.
It counts only `ok` runs where `verify` ran, since a run the API cut off didn't get the task wrong.
`--within` defaults to the report's default grouping minus the compared key.

### Prices

Cost is never stored. It is computed each time you run `th report`, from `prices/litellm.json` (a
snapshot of [LiteLLM's price list](https://github.com/BerriAI/litellm)) plus
`prices/overrides.yaml`. So fixing a price needs no re-run.

```sh
just prices-update        # refresh the snapshot; commit the result
```

```yaml
# prices/overrides.yaml (USD per token)
prices:
  my-provider/my-model: {input: 1.0e-06, output: 5.0e-06, cache_read: 1.0e-07}
aliases:
  claude-sonnet-5-5-20260901: claude-sonnet-5-5   # reported name -> priced name
```

Usage is stored as separate counts per model: uncached input, cache reads, 5-minute cache writes,
1-hour cache writes, and output. Each is priced at its own rate, because a cache read costs a
small fraction of normal input and a cache write costs more than normal input.

### Going deeper

`results.db` is plain SQLite with four tables: `runs`, `run_usage` (tokens per model),
`run_tools` (calls and errors per tool name) and `run_metrics` (the experiment's metrics).
`runs.tool_errors` counts tool calls the harness marked as failed: an edit that didn't match, a
missing file, a denied path, or a shell command that exited non-zero (a `grep` with no match
included). What counts differs by harness, so compare it within one harness.

```sh
sqlite3 results.db "SELECT harness, profile, status, verify_passed, wall_s FROM runs ORDER BY started_at DESC LIMIT 10"
sqlite3 results.db "SELECT model, SUM(output) FROM run_usage GROUP BY model"
sqlite3 results.db "SELECT harness, tool, SUM(calls) FROM run_tools JOIN runs USING (run_id) GROUP BY 1, 2"
```

To see what an agent actually did, look at `runs/<experiment>/<run_id>/diff.patch` and
`events.jsonl.zst` (see [Where things go](#where-things-go)).

If a parser was wrong, fix it and run `th reparse` (`--experiment <name>` for just one). That
rebuilds each run's usage, tool calls and change size from the saved `events.jsonl` and
`diff.patch` files, with no new API calls.

## Getting fair comparisons

- **Use enough repeats.** Agent runs vary a lot from one attempt to the next. With 2 or 3 repeats,
  a 20% difference in median tokens is often noise. Start at 5 and use `th compare`: if the
  interval includes 1.00, you can't call a winner yet.
- **Check the change size.** Compare `lines` across the cells first. If one ref made the agent
  write twice as much, the token difference is mostly that, not the code it had to read.
- **Measure what the agent touched, not just the repo.** A repo-wide complexity average moves
  little between two branches that differ in one module. A `touched`-scope metric tracks the
  code on the task's path, which is what the agent actually has to read.
- **Keep `jobs` low for timing.** Parallel runs share your API rate limits, which inflates wall
  time. Token counts aren't affected.
- **Run order is shuffled** with the experiment's `seed`, so changes in API speed over the course
  of a run don't all land on one harness. With `order: blocked`, each repeat runs every
  combination once before the next starts, so a run that stops part-way (a daily quota, say)
  still has about as many runs of each.
- **"Append" isn't identical across harnesses.** Each harness puts appended text in a slightly
  different place. Compare a profile against `baseline` within the same harness before comparing
  harnesses against each other.
- **Harness overhead counts.** Each harness has its own built-in system prompt and tool list, sent
  on every request. To separate that fixed cost from how hard the agent worked, run a trivial task
  (like the example) alongside your real one.
- **Tiered prices are approximated.** Some models charge more above a context size, such as
  200k tokens. Prices are applied to per-run totals, not per request, so the base rate is always
  used. This is one reason computed and reported costs can differ slightly.
- **Target repos may carry their own agent config.** A `CLAUDE.md`, `AGENTS.md` or `.claude/` dir
  in the target repo is part of the codebase and is used. That's usually what you want, but
  remember it when comparing branches.

## Troubleshooting

**A run shows `infra_error`.** Look at `runs/<experiment>/<run_id>/stderr.log`, and `setup.log` if
setup failed. The usual causes are a missing or wrong API key, a model name the harness doesn't
know, or a harness flag that changed in a new version. Fix it and run `th run` again: only the
`infra_error` runs re-run.

**`ModuleNotFoundError: No module named 'tokendiff'`.** On macOS, if the project lives in iCloud
Drive, iCloud marks files in `.venv` as hidden, and Python then skips the `.pth` file that makes the
package importable. `just` and `pytest` already work around this. When calling `th` directly, use
`PYTHONPATH=src uv run th …`, or move the project out of iCloud.

**A tool the task needs isn't found (`uv`, `node`, `go` …).** Runs get your `PATH` but a fresh
`HOME`. mise is handled automatically. For other version managers or caches, add their env vars to
`passthrough_env` in the experiment.

**The agent can't commit.** Runs have no `~/.gitconfig`, so tokendiff sets
`GIT_AUTHOR_NAME`/`GIT_COMMITTER_NAME` to `token-harness`. If your task needs more git config, set
it in `setup`.

**`th run` refuses to start: "agents would also read …".** A parent of the temp dir holds a
`CLAUDE.md` or `AGENTS.md`, and claude-code, pi or opencode would load it into every run. Point
`TMPDIR` at a dir with no such parents, e.g. `TMPDIR=/tmp th run …`.

**Harness output changed after an upgrade.** Run `just test-live`. If it fails, refresh the fixtures
with `TD_CAPTURE=1 just test-live`, fix the parser in `src/tokendiff/adapters/`, run `just test`,
then `th reparse` to fix stored results.

## Development

### Layout

```
src/tokendiff/
  cli.py          # th plan | run | report | reparse | compress | serve | remote | prices update
  config.py       # experiment, task and profile files
  refs.py         # repo mirror and ref selectors
  matrix.py       # expand an experiment into runs; --only filters
  workspace.py    # worktree, isolated HOME, env allowlist
  sandbox.py      # `container:` runs: docker/container run wrapping, image digest and versions
  bedrock.py      # `bedrock/` models: credentials from an AWS profile, tagged inference profiles
  runner.py       # setup -> agent -> verify -> record; statuses
  eventlog.py     # events.jsonl on disk: find it, read it, zstd-compress it
  usage.py        # token counts per model
  pricing.py      # price table
  store.py        # results.db
  server.py       # `th serve` job queue and API, `th remote pull`; server_ui.html is its page
  report.py       # per-cell statistics
  compare.py      # two cells side by side: ratio, bootstrap CI, Cliff's delta
  metrics.py      # run the experiment's `metrics:` commands on a clean checkout
  adapters/       # one module per harness
container/        # Dockerfile for `just image`
```

### Adding a harness

1. Subclass `Adapter` in `src/tokendiff/adapters/<name>.py`:
   - `config_dir(home)` names the harness's config dir inside `home`, and `env(home)` points the
     harness at it.
   - `install_profile(inv)` writes the profile's files there.
   - `command(inv)` returns the headless command line, in full-auto mode with JSON output.
   - `parse(events, model)` turns the event stream into usage per model. Use `model` when the
     events don't name one. Call `run.add()` once per request so `peak_input` is right, and
     `run.call(tool)` per tool call.
2. Register it in `src/tokendiff/adapters/__init__.py`.
3. Add it to `MODELS` in `tests/test_live.py`, run `TD_CAPTURE=1 just test-live`, and write parse
   tests against the captured fixtures.
