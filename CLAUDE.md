# Notes for agents

## Runs depend on data fetched at run time

Each opencode run fetches unpinned data at start-up: npm package metadata, npm advisories, and models.dev. A pinned image can change behaviour with nothing changed on our side.

- opencode 1.x runs `npm install @opencode-ai/plugin` in-process at start-up, and that install runs `npm audit`. From 2026-12-01 (cross-spawn advisory GHSA-ghv9-86vm-4v8m) the audit took ~50 s of CPU and 1.5 GB, and sometimes grew to the container's 4 GB cap and hung. `OpenCode.env()` sets `npm_config_audit=false` to stop it. Keep it.
- If opencode runs slow down or hang with nothing changed locally, check a kept run's `home/.npm/_cacache/index-v5` for `security-advisory:` entries and gaps in their times before blaming Bedrock or the container runtime.
- Adapter `env()` is not part of the run ID, so env changes like this keep stored results comparable.
