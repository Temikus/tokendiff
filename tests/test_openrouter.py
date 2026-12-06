"""OpenRouter lookups against a local stand-in for its API."""

import json
import threading
import time
from collections import defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from tokendiff import openrouter
from tokendiff.adapters import ADAPTERS
from tokendiff.runner import record_upstream


@pytest.fixture
def api():
    """A fake OpenRouter: `routes[path]` is a list of (status, body[, headers]), served in turn.

    `routes["delay"]` makes every reply that many seconds slow.
    """
    routes: dict[str, list] = {}
    seen: dict[str, list] = defaultdict(list)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen[self.path].append(self.headers.get("Authorization"))
            time.sleep(routes.get("delay", 0))
            replies = routes.get(self.path, [(404, {})])
            status, body, *headers = replies.pop(0) if len(replies) > 1 else replies[0]
            self.send_response(status)
            for k, v in (headers[0] if headers else {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", routes, seen
    server.shutdown()


def test_lookup_waits_for_lagging_stats(api):
    url, routes, seen = api
    routes["/generation?id=gen-1"] = [(404, {}), (200, {"data": {"provider_name": "Nvidia"}})]
    gens = openrouter.lookup(["gen-1", "gen-2"], "k", api=url, lag_retries=(0, 0))
    assert gens == [
        {"id": "gen-1", "provider_name": "Nvidia"},
        {"id": "gen-2", "provider_name": None, "error": "HTTP 404"},
    ]
    assert seen["/generation?id=gen-1"] == ["Bearer k", "Bearer k"]
    assert len(seen["/generation?id=gen-2"]) == 3  # first try plus 2 lag retries


def test_lookup_survives_a_dead_api():
    gens = openrouter.lookup(["gen-1"], "k", api="http://127.0.0.1:9", lag_retries=())
    assert gens[0]["provider_name"] is None and gens[0]["error"]


def test_summarise():
    def gens(*names):
        return [{"provider_name": n} for n in names]

    assert openrouter.summarise(gens("Nvidia", "Nvidia")) == "Nvidia"
    assert openrouter.summarise(gens("Chutes", "Nvidia", "Nvidia", None)) == "Nvidia 2, Chutes 1"
    assert openrouter.summarise(gens(None)) is None


def test_record_upstream_saves_each_request(api, tmp_path):
    url, routes, _ = api
    routes["/generation?id=gen-1"] = [(200, {"data": {"provider_name": "Nvidia", "latency": 5}})]
    assert record_upstream(["gen-1"], "k", tmp_path, api=url) == "Nvidia"
    saved = json.loads((tmp_path / "openrouter.json").read_text())
    assert saved == [{"id": "gen-1", "provider_name": "Nvidia", "latency": 5}]


def test_choose_upstream_takes_first_healthy_endpoint(api):
    url, routes, _ = api
    path = "/models/acme/m%3Afree/endpoints"
    endpoints = [{"tag": "down", "status": -1}, {"tag": "acme/fp8", "status": 0}]
    routes[path] = [(200, {"data": {"endpoints": endpoints}})]
    assert openrouter.choose_upstream("openrouter/acme/m:free", api=url) == "acme/fp8"

    routes[path] = [(200, {"data": {"endpoints": [{"tag": "down", "status": -1}]}})]
    with pytest.raises(RuntimeError, match="no healthy upstream"):
        openrouter.choose_upstream("openrouter/acme/m:free", api=url)
    routes[path] = [(500, {})]
    with pytest.raises(RuntimeError, match="can't list"):
        openrouter.choose_upstream("openrouter/acme/m:free", api=url)


MODEL = "openrouter/nvidia/nemotron-3-ultra-550b-a55b:free"


def test_pi_pin_goes_on_the_custom_model_or_an_override(tmp_path):
    pi = ADAPTERS["pi"]
    cfg = pi.config_dir(tmp_path)
    cfg.mkdir(parents=True)
    # Like harness-config/default/pi/models.json: the model is a custom entry.
    custom = {"id": "nvidia/nemotron-3-ultra-550b-a55b:free", "contextWindow": 1000000}
    models = {"providers": {"openrouter": {"baseUrl": "u", "models": [custom]}}}
    (cfg / "models.json").write_text(json.dumps(models))

    pi.pin_upstream(tmp_path, MODEL, "nvidia")
    pi.pin_upstream(tmp_path, "openrouter/acme/builtin", "acme")
    conf = json.loads((cfg / "models.json").read_text())["providers"]["openrouter"]
    assert conf["baseUrl"] == "u"
    assert conf["models"][0] == custom | {"compat": {"openRouterRouting": {"only": ["nvidia"]}}}
    assert conf["modelOverrides"] == {
        "acme/builtin": {"compat": {"openRouterRouting": {"only": ["acme"]}}}
    }


def test_opencode_pin_is_merged_into_its_config(tmp_path):
    oc = ADAPTERS["opencode"]
    cfg = oc.config_dir(tmp_path)
    cfg.mkdir(parents=True)
    (cfg / "opencode.json").write_text(json.dumps({"autoupdate": False}))
    oc.pin_upstream(tmp_path, MODEL, "nvidia")
    conf = json.loads((cfg / "opencode.json").read_text())
    assert conf["autoupdate"] is False
    model = conf["provider"]["openrouter"]["models"]["nvidia/nemotron-3-ultra-550b-a55b:free"]
    assert model == {"options": {"provider": {"only": ["nvidia"]}}}


def test_harnesses_that_cannot_pin_say_so(tmp_path):
    assert not ADAPTERS["claude-code"].can_pin_upstream
    with pytest.raises(NotImplementedError):
        ADAPTERS["codex"].pin_upstream(Path(tmp_path), MODEL, "nvidia")


def test_lookup_retries_rate_limits_even_without_lag_retries(api):
    url, routes, seen = api
    routes["/generation?id=gen-1"] = [(429, {}), (200, {"data": {"provider_name": "Nvidia"}})]
    routes["/generation?id=gen-2"] = [(503, {})]
    gens = openrouter.lookup(["gen-1", "gen-2"], "k", api=url, lag_retries=(), busy_retries=(0,))
    assert gens == [
        {"id": "gen-1", "provider_name": "Nvidia"},
        {"id": "gen-2", "provider_name": None, "error": "HTTP 503"},
    ]
    assert len(seen["/generation?id=gen-2"]) == 2  # first try plus one retry


def test_lookup_honours_retry_after(api):
    url, routes, _ = api
    ok = (200, {"data": {"provider_name": "Nvidia"}})
    routes["/generation?id=gen-1"] = [(429, {}, {"Retry-After": "1"}), ok]
    start = time.monotonic()
    openrouter.lookup(["gen-1"], "k", api=url, lag_retries=(), busy_retries=(0,))
    assert time.monotonic() - start >= 1


def test_lookups_run_at_the_same_time(api):
    url, routes, _ = api
    routes["delay"] = 0.4
    ids = [f"gen-{i}" for i in range(8)]
    for i in ids:
        routes[f"/generation?id={i}"] = [(200, {"data": {"provider_name": "Nvidia"}})]
    start = time.monotonic()
    gens = openrouter.lookup(ids, "k", api=url)
    # One after another this would take 8 x 0.4 s.
    assert time.monotonic() - start < 1.6
    assert [g["id"] for g in gens] == ids
