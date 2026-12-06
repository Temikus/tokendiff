"""Amazon Bedrock: credentials from an AWS profile, and tagged inference profiles for cost.

Everything goes through the `aws` CLI, which SSO profiles need anyway.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from tokendiff import envvars

DEFAULT_REGION = "us-west-2"
# Credentials with less than this left are fetched again, so a run doesn't start on a key
# that expires under it. The aws CLI renews an SSO role's key itself once it is this close.
EXPIRY_MARGIN = timedelta(minutes=10)
AWS_TIMEOUT_S = 60

_lock = threading.Lock()
_cached: dict[str, tuple[dict[str, str], datetime | None]] = {}


def is_bedrock(model: str) -> bool:
    return model.startswith("bedrock/")


def is_arn(name: str) -> bool:
    return name.startswith("arn:aws")


def usage_key(name: str, requested: str) -> str:
    """Key for usage a harness reports under `name`, its own name for a Bedrock model.

    An application inference profile's ARN doesn't name its model, so it maps back to the
    model the run asked for; prices are looked up by that.
    """
    return requested if is_arn(name) else f"bedrock/{name}"


def parse_tags(text: str) -> dict[str, str]:
    """`team=sre,bedrock-user=me@example.com` as a dict."""
    tags = {}
    for pair in filter(None, (p.strip() for p in text.split(","))):
        key, eq, value = pair.partition("=")
        if not eq or not key.strip():
            raise RuntimeError(f"TD_BEDROCK_TAGS: expected key=value, got {pair!r}")
        tags[key.strip()] = value.strip()
    return tags


@dataclass(frozen=True)
class Settings:
    profile: str
    region: str
    tags: Mapping[str, str]

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Settings:
        if not env.get("AWS_PROFILE"):
            raise RuntimeError("bedrock/ models need AWS_PROFILE set, e.g. in .env")
        return cls(
            env["AWS_PROFILE"],
            env.get("AWS_REGION") or DEFAULT_REGION,
            parse_tags(envvars.get("BEDROCK_TAGS", "", env)),
        )


def _aws(cfg: Settings, *args: str) -> dict:
    argv = ["aws", *args, "--profile", cfg.profile, "--region", cfg.region, "--output", "json"]
    try:
        out = subprocess.run(
            argv, capture_output=True, text=True, timeout=AWS_TIMEOUT_S, env=os.environ
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise RuntimeError(f"`aws {args[0]} {args[1]}` failed: {e}") from e
    if out.returncode:
        reason = (out.stderr.strip().splitlines() or ["no output"])[-1]
        raise RuntimeError(f"`aws {args[0]} {args[1]}` failed: {reason}")
    return json.loads(out.stdout or "{}")


def _expiry(creds: dict) -> datetime | None:
    try:
        return datetime.fromisoformat(creds["Expiration"])
    except (KeyError, ValueError):
        return None  # an IAM user's key doesn't expire


def credentials(cfg: Settings) -> dict[str, str]:
    """The profile's credentials as env vars, which also work inside a run's empty HOME.

    Shared between parallel runs, and fetched again when close to expiry.
    """
    with _lock:
        env, expires = _cached.get(cfg.profile, ({}, None))
        if env and (expires is None or expires - datetime.now(UTC) > EXPIRY_MARGIN):
            return dict(env)
        try:
            creds = _aws(cfg, "configure", "export-credentials", "--format", "process")
        except RuntimeError as e:
            raise RuntimeError(f"{e}. Try `aws sso login --profile {cfg.profile}`.") from e
        env = {
            "AWS_ACCESS_KEY_ID": creds["AccessKeyId"],
            "AWS_SECRET_ACCESS_KEY": creds["SecretAccessKey"],
            **({"AWS_SESSION_TOKEN": creds["SessionToken"]} if creds.get("SessionToken") else {}),
        }
        _cached[cfg.profile] = (env, _expiry(creds))
        return dict(env)


def run_env(host: Mapping[str, str]) -> dict[str, str]:
    """What a Bedrock run's environment needs: credentials and the region."""
    cfg = Settings.from_env(host)
    return credentials(cfg) | {"AWS_REGION": cfg.region}


def profile_name(model_id: str, tags: Mapping[str, str]) -> str:
    """The inference profile for `model_id` with exactly `tags`: other tags, other profile."""
    digest = hashlib.sha256(json.dumps([model_id, sorted(tags.items())]).encode()).hexdigest()[:8]
    # AWS allows 64 characters, and no two separators in a row.
    slug = re.sub(r"[^0-9a-zA-Z]+", "-", model_id).strip("-")[:52].rstrip("-")
    return f"th-{slug}-{digest}"


def list_profiles(cfg: Settings) -> dict[str, str]:
    """Existing application inference profiles in `cfg.region`, as `{name: arn}`."""
    found = _aws(cfg, "bedrock", "list-inference-profiles", "--type-equals", "APPLICATION")
    return {
        p["inferenceProfileName"]: p["inferenceProfileArn"]
        for p in found.get("inferenceProfileSummaries") or []
        if "inferenceProfileName" in p and "inferenceProfileArn" in p
    }


def find_profile(
    model_id: str, cfg: Settings, profiles: Mapping[str, str] | None = None
) -> str | None:
    """ARN of the application inference profile `ensure_profile` would use, if it exists."""
    found = list_profiles(cfg) if profiles is None else profiles
    return found.get(profile_name(model_id, cfg.tags))


def _source_arn(model_id: str, cfg: Settings) -> str:
    try:
        ident = ["--inference-profile-identifier", model_id]
        return _aws(cfg, "bedrock", "get-inference-profile", *ident)["inferenceProfileArn"]
    except RuntimeError:
        # Not a cross-region profile such as `us.anthropic...`: a plain foundation model.
        return f"arn:aws:bedrock:{cfg.region}::foundation-model/{model_id}"


def ensure_profile(model_id: str, cfg: Settings, profiles: Mapping[str, str] | None = None) -> str:
    """ARN of an application inference profile for `model_id` carrying `cfg.tags`.

    Calls made through it are billed with those tags, which is the only way tags reach
    Cost Explorer for on-demand models. Created on first use, then reused.
    """
    if arn := find_profile(model_id, cfg, profiles):
        return arn
    tags = [{"key": k, "value": v} for k, v in cfg.tags.items()]
    created = _aws(
        cfg, "bedrock", "create-inference-profile",
        "--inference-profile-name", profile_name(model_id, cfg.tags),
        "--description", f"tokendiff runs of {model_id}",
        "--model-source", json.dumps({"copyFrom": _source_arn(model_id, cfg)}),
        "--tags", json.dumps(tags),
    )  # fmt: skip
    return created["inferenceProfileArn"]
