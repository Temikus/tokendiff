# Pinned harnesses for `container:` experiments (README, "Containers"). Build with `just image`.
# Changing a version here needs a new tag in the justfile: runs record the image they used.
ARG UV_VERSION=0.13.13
FROM ghcr.io/astral-sh/uv:${UV_VERSION} AS uv

FROM node:26.14.0-bookworm-slim@sha256:c54438ba7af5c051f986abcbd084d07111a0c442343f3c27941806a4dddcb57c
ARG CLAUDE_CODE_VERSION=2.1.312
ARG OPENCODE_VERSION=1.18.32
ARG PI_VERSION=0.66.1

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates git ripgrep python3 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=uv /uv /uvx /usr/local/bin/
RUN npm install -g --no-fund --no-audit \
        @anthropic-ai/claude-code@${CLAUDE_CODE_VERSION} \
        opencode-ai@${OPENCODE_VERSION} \
        @mariozechner/pi-coding-agent@${PI_VERSION} \
    && npm cache clean --force

# Runs use the host's uid, which has no passwd entry here, and mount worktrees it owns.
# git refuses repos owned by someone else, so trust them all.
RUN git config --system safe.directory '*'
