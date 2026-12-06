"""bedrock.py against a stand-in `aws` executable, so the real subprocess and parsing run."""

import json
from datetime import UTC, datetime, timedelta

import pytest

from tokendiff import bedrock

MODEL = "us.anthropic.claude-haiku-4-5-20251001-v1:0"

CFG = bedrock.Settings("sandbox/Dev", "us-west-2", {"team": "sre", "bedrock-user": "me@x.com"})


def test_settings_come_from_the_host_env():
    cfg = bedrock.Settings.from_env({"AWS_PROFILE": "p", "TH_BEDROCK_TAGS": "team=sre, a=b=c"})
    assert (cfg.profile, cfg.region) == ("p", "us-west-2")
    assert cfg.tags == {"team": "sre", "a": "b=c"}
    assert bedrock.Settings.from_env({"AWS_PROFILE": "p", "AWS_REGION": "eu-west-1"}).tags == {}
    with pytest.raises(RuntimeError, match="AWS_PROFILE"):
        bedrock.Settings.from_env({})
    with pytest.raises(RuntimeError, match="key=value, got 'team'"):
        bedrock.parse_tags("team")


def test_credentials_are_the_profiles_and_shared_until_near_expiry(aws):
    env = bedrock.credentials(CFG)
    assert env == {
        "AWS_ACCESS_KEY_ID": "AKIA1",
        "AWS_SECRET_ACCESS_KEY": "secret",
        "AWS_SESSION_TOKEN": "token",
    }
    assert bedrock.credentials(CFG) == env
    assert len(aws.calls("export-credentials")) == 1
    assert aws.calls()[0][-6:] == ["--profile", "sandbox/Dev", "--region", "us-west-2",
                                   "--output", "json"]  # fmt: skip


def test_credentials_about_to_expire_are_fetched_again(aws):
    aws.set(expiration=(datetime.now(UTC) + timedelta(minutes=5)).isoformat())
    assert bedrock.credentials(CFG)["AWS_ACCESS_KEY_ID"] == "AKIA1"
    assert bedrock.credentials(CFG)["AWS_ACCESS_KEY_ID"] == "AKIA2"


def test_an_iam_users_key_has_no_token_and_is_kept(aws):
    aws.set(iam_user=True)
    assert "AWS_SESSION_TOKEN" not in bedrock.credentials(CFG)
    bedrock.credentials(CFG)
    assert len(aws.calls("export-credentials")) == 1


def test_a_lapsed_login_says_how_to_sign_in(aws):
    aws.set(logged_out=True)
    with pytest.raises(RuntimeError) as e:
        bedrock.credentials(CFG)
    assert "Token for sandbox does not exist" in str(e.value)
    assert "aws sso login --profile sandbox/Dev" in str(e.value)


def test_run_env_adds_the_region(aws):
    env = bedrock.run_env({"AWS_PROFILE": "p", "AWS_REGION": "ap-southeast-2"})
    assert env["AWS_REGION"] == "ap-southeast-2" and env["AWS_ACCESS_KEY_ID"] == "AKIA1"


def test_profile_is_created_once_with_the_tags_then_reused(aws):
    assert bedrock.find_profile(MODEL, CFG) is None
    assert aws.calls("create-inference-profile") == []

    arn = bedrock.ensure_profile(MODEL, CFG)
    assert arn.startswith("arn:aws:bedrock:us-west-2:1:application-inference-profile/")
    (create,) = aws.calls("create-inference-profile")
    opts = dict(zip(create[2::2], create[3::2], strict=True))
    assert json.loads(opts["--tags"]) == [
        {"key": "team", "value": "sre"},
        {"key": "bedrock-user", "value": "me@x.com"},
    ]
    source = f"arn:aws:bedrock:us-west-2:1:inference-profile/{MODEL}"
    assert json.loads(opts["--model-source"]) == {"copyFrom": source}

    assert bedrock.ensure_profile(MODEL, CFG) == bedrock.find_profile(MODEL, CFG) == arn
    assert len(aws.calls("create-inference-profile")) == 1


def test_other_tags_or_another_model_get_their_own_profile(aws):
    arn = bedrock.ensure_profile(MODEL, CFG)
    other_tags = bedrock.Settings(CFG.profile, CFG.region, {"team": "data"})
    assert bedrock.ensure_profile(MODEL, other_tags) != arn
    assert bedrock.ensure_profile("us.anthropic.claude-sonnet-5-5", CFG) != arn
    assert len(aws.calls("create-inference-profile")) == 3


def test_a_foundation_model_is_copied_by_its_own_arn(aws):
    bedrock.ensure_profile("anthropic.claude-3-haiku-20240307-v1:0", CFG)
    create = aws.calls("create-inference-profile")[0]
    source = json.loads(create[create.index("--model-source") + 1])["copyFrom"]
    assert (
        source
        == "arn:aws:bedrock:us-west-2::foundation-model/anthropic.claude-3-haiku-20240307-v1:0"
    )  # noqa: E501


def test_profile_names_fit_aws_rules():
    long = "global.anthropic.claude-some-very-long-model-name-that-goes-on-20251001-v1:0"
    for model in (MODEL, long):
        name = bedrock.profile_name(model, CFG.tags)
        assert len(name) <= 64 and "--" not in name
        assert name.replace("-", "").isalnum()


def test_usage_reported_under_an_arn_goes_to_the_requested_model():
    requested = f"bedrock/{MODEL}"
    arn = "arn:aws:bedrock:us-west-2:1:application-inference-profile/abc"
    assert bedrock.usage_key(arn, requested) == requested
    assert bedrock.usage_key("us.anthropic.claude-haiku-5-5", requested) == (
        "bedrock/us.anthropic.claude-haiku-5-5"
    )
