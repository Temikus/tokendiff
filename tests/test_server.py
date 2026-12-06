"""`th serve` and `th remote`: queue jobs over HTTP, read them back, and pull results."""

import importlib.metadata
import io
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.request
from compression import zstd
from pathlib import Path

import pytest
from conftest import sh
from typer.testing import CliRunner

from tokendiff import cli, server
from tokendiff.store import RunRecord, Store
from tokendiff.usage import ParsedRun, Request, Usage

TOKEN = "s3cret"
TESTS, SRC = Path(__file__).parent, Path(__file__).parent.parent / "src"
DONE = {"done", "partial", "runs_failed", "failed", "cancelled", "interrupted"}

# The real `th`, with the tests' stand-in harness instead of real agents.
REAL_TH = f"""
import sys
sys.path[:0] = [{str(TESTS)!r}, {str(SRC)!r}]
import os
from test_runner import AGENT, ScriptAdapter
from tokendiff import cli

class Flaky(ScriptAdapter):  # the first FAIL_RUNS runs always crash, so they're infra_error
    def command(self, inv):
        path, home = os.environ.get("FAIL_FILE", ""), str(inv.home)
        failing = open(path).read().split() if path and os.path.exists(path) else []
        if path and home not in failing and len(failing) < int(os.environ["FAIL_RUNS"]):
            failing.append(home)
            open(path, "w").write(" ".join(failing))
        return [sys.executable, "-c", AGENT, "crash" if home in failing else "ok"]

cli.ADAPTERS = {{"script": Flaky()}}
cli.app()
"""

# A stand-in `th`: prints `Stopped:` on the first FAIL_TIMES calls, or hangs until SIGINT.
FAKE_TH = r"""
import os, sys, time
count = os.environ["FAKE_COUNT"]
n = int(open(count).read()) if os.path.exists(count) else 0
open(count, "w").write(str(n + 1))
if os.environ.get("FAKE_PID"):
    open(os.environ["FAKE_PID"], "w").write(str(os.getpid()))
print("1 runs to go", flush=True)
if os.environ.get("FAKE_HANG"):
    try:
        time.sleep(60)
    except KeyboardInterrupt:
        sys.exit(130)
if n < int(os.environ.get("FAIL_TIMES", "0")):
    print("Stopped: memory guard. 1 runs not started; run again once it resets.")
"""


@pytest.fixture
def project(toy_repo: Path, tmp_path: Path, monkeypatch) -> Path:
    """A git repo holding an experiment over the toy repo, as a job's `repo`."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    root = tmp_path / "project"
    root.mkdir()
    (root / "task.md").write_text("go")
    (root / "e.yaml").write_text(
        f"name: e\ntask: task.md\nrepeats: 2\ntargets: [{{repo: {toy_repo}, refs: [main]}}]\n"
        "harnesses: [script]\nmodels: [fake/m]\nlocal: true\n"
    )
    sh(root, "git", "init", "-q", "-b", "main")
    sh(root, "git", "-c", "user.email=t@e", "-c", "user.name=t", "add", ".")
    sh(root, "git", "-c", "user.email=t@e", "-c", "user.name=t", "commit", "-qm", "e")
    return root


@pytest.fixture(scope="module")
def tls_certs(tmp_path_factory) -> tuple[Path, Path]:
    """One self-signed cert per module, so TLS tests don't spawn openssl each time."""
    return server.ensure_cert(tmp_path_factory.mktemp("tls"))


@pytest.fixture
def start(tmp_path: Path, tls_certs: tuple[Path, Path]):
    """Start a server on a free port; returns (base URL, JobServer)."""
    started = []

    def go(th_cmd: list[str], data: Path | None = None, tls: bool = False):
        js = server.JobServer(data or tmp_path / "data", TOKEN, th_cmd=th_cmd)
        certs = tls_certs if tls else None
        httpd = server.make_http(js, "127.0.0.1", 0, tls=certs)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        js.start()
        started.append((js, httpd))
        return f"{'https' if tls else 'http'}://127.0.0.1:{httpd.server_address[1]}", js

    yield go
    for js, httpd in started:
        js.stop()
        httpd.shutdown()


def seed_runs(data: Path, count: int = 2) -> list[str]:
    """Seed `count` finished runs of experiment `e` directly into `data`, without running `th`."""
    data.mkdir(parents=True, exist_ok=True)
    store = Store(data / "results.db")
    ids = []
    for i in range(count):
        run_id = f"run{i}"
        rd = data / "runs" / "e" / run_id
        rd.mkdir(parents=True, exist_ok=True)
        (rd / "events.jsonl.zst").write_bytes(zstd.compress(b'{"type":"usage","in":10,"out":5}\n'))
        u = Usage(input_uncached=10, output=5)
        parsed = ParsedRun(turns=1, per_request=[Request("fake/m", u)])
        parsed.add("fake/m", u)
        rec = RunRecord(
            run_id=run_id,
            experiment="e",
            repo="r",
            ref="main",
            sha="s",
            harness="script",
            harness_version="0",
            model="fake/m",
            profile="baseline",
            profile_hash="baseline",
            repeat=i,
            started_at="2026-01-01T00:00:00+00:00",
            run_dir=str(rd),
            status="ok",
        )
        rec.take(parsed)
        store.save(rec, parsed)
        ids.append(run_id)
    return ids


def call(url: str, path: str, body: dict | None = None, token: str | None = TOKEN):
    req = urllib.request.Request(url + path, method="POST" if body is not None else "GET")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    if body is not None:
        req.data = json.dumps(body).encode()
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=10) as r:
        raw = r.read()
        return json.loads(raw) if r.headers.get_content_type() == "application/json" else raw


def status(url: str, path: str, **kw) -> int:
    try:
        call(url, path, **kw)
    except urllib.error.HTTPError as e:
        return e.code
    return 200


def wait(url: str, job_id: str, until=DONE, timeout: float = 60) -> dict:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        job = call(url, f"/api/jobs/{job_id}")
        if job["status"] in until:
            return job
        time.sleep(0.02)
    raise AssertionError(f"job {job_id} still {job['status']}")


def real_th(tmp_path: Path) -> list[str]:
    script = tmp_path / "real_th.py"
    script.write_text(REAL_TH)
    return [sys.executable, str(script)]


def fake_th(tmp_path: Path, monkeypatch, **env: str) -> list[str]:
    script = tmp_path / "fake_th.py"
    script.write_text(FAKE_TH)
    monkeypatch.setenv("FAKE_COUNT", str(tmp_path / "count"))
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    return [sys.executable, str(script)]


def test_job_runs_an_experiment_end_to_end(project, tmp_path, start):
    url, _ = start(real_th(tmp_path))
    job = call(url, "/api/jobs", {"repo": str(project), "ref": "main", "experiment": "e.yaml"})
    assert job["status"] == "queued"
    job = wait(url, job["id"])
    assert job["status"] == "done", call(url, f"/api/jobs/{job['id']}/log")
    assert job["sha"] == sh(project, "git", "rev-parse", "HEAD")
    assert job["total"] == 2
    assert job["progress"] == {"ok": 2}

    runs = call(url, "/api/experiments/e/runs")
    assert len(runs) == 2 and {r["status"] for r in runs} == {"ok"}
    assert call(url, "/api/experiments")[0]["name"] == "e"
    assert b'"in"' in call(url, f"/api/runs/{runs[0]['run_id']}/files/events.jsonl")
    assert "2 runs to go" in call(url, f"/api/jobs/{job['id']}/log")["log"]

    again = wait(url, call(url, "/api/jobs", {"repo": str(project), "experiment": "e.yaml"})["id"])
    assert again["status"] == "done" and again["total"] == 0
    assert len(call(url, "/api/experiments/e/runs")) == 2


def test_api_needs_the_token_and_the_page_does_not(tmp_path, start, monkeypatch):
    url, _ = start(fake_th(tmp_path, monkeypatch))
    assert status(url, "/api/jobs", token=None) == 401
    assert status(url, "/api/jobs", token="wrong") == 401
    assert b"<html" in call(url, "/", token=None)


def test_rejects_experiments_outside_the_checkout(project, tmp_path, start, monkeypatch):
    url, _ = start(fake_th(tmp_path, monkeypatch))
    for exp in ("../e.yaml", "/etc/passwd", "a/../../e.yaml"):
        assert status(url, "/api/jobs", body={"repo": str(project), "experiment": exp}) == 400
    assert status(url, "/api/jobs", body={"repo": str(project)}) == 400
    job = call(url, "/api/jobs", {"repo": str(project), "experiment": "missing.yaml"})
    assert wait(url, job["id"])["status"] == "failed"


def test_serves_only_allowed_run_files(tmp_path, start, monkeypatch):
    data = tmp_path / "data"
    run_id = seed_runs(data, count=1)[0]
    url, _ = start(fake_th(tmp_path, monkeypatch), data)
    assert status(url, f"/api/runs/{run_id}/files/verify.log") in (200, 404)
    assert status(url, f"/api/runs/{run_id}/files/..%2F..%2Fresults.db") == 404
    assert status(url, f"/api/runs/{run_id}/files/home") == 404


@pytest.mark.parametrize(
    ("fail_runs", "want", "note"),
    [(1, "partial", "1 of 2 runs not ok: 1 infra_error"),
     (2, "runs_failed", "2 of 2 runs not ok: 2 infra_error")],
)  # fmt: skip
def test_a_job_is_judged_by_its_runs(project, tmp_path, start, monkeypatch, fail_runs, want, note):
    monkeypatch.setenv("FAIL_FILE", str(tmp_path / "fails"))
    monkeypatch.setenv("FAIL_RUNS", str(fail_runs))
    url, _ = start(real_th(tmp_path))
    job = wait(url, call(url, "/api/jobs", {"repo": str(project), "experiment": "e.yaml"})["id"])
    assert (job["status"], job["error"]) == (want, note), call(url, f"/api/jobs/{job['id']}/log")
    monkeypatch.setenv("TD_SERVER_TOKEN", TOKEN)
    out = CliRunner().invoke(cli.app, ["remote", "--server", url, "jobs"])
    assert want in out.output and note in out.output


def test_resumes_after_a_stop_and_keeps_the_cut_run(project, tmp_path, start, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    cut = data / "runs" / "e" / "abc"
    cut.mkdir(parents=True)
    (cut / "events.jsonl").write_text("{}\n")
    store = Store(data / "results.db")
    cols = "run_id, experiment, repo, ref, sha, harness, harness_version, model, profile, "
    cols += "profile_hash, repeat, started_at, status, run_dir"
    store.db.execute(
        f"INSERT INTO runs ({cols}) VALUES ('abc','e','r','main','s','h','0','m','p','x',0,"
        f"'2026-01-01T00:00:00+00:00','infra_error',?)",
        (str(cut),),
    )
    store.db.commit()
    url, _ = start(fake_th(tmp_path, monkeypatch, FAIL_TIMES="1"), data)
    body = {"repo": str(project), "experiment": "e.yaml", "resume": {"attempts": 2, "wait_s": 0}}
    job = wait(url, call(url, "/api/jobs", body)["id"])
    assert job["status"] == "done" and job["attempts"] == 2
    assert not cut.exists() and len(list(cut.parent.glob("abc.cut-*"))) == 1


def test_a_stop_without_resume_fails_the_job(project, tmp_path, start, monkeypatch):
    url, _ = start(fake_th(tmp_path, monkeypatch, FAIL_TIMES="5"))
    job = wait(url, call(url, "/api/jobs", {"repo": str(project), "experiment": "e.yaml"})["id"])
    assert job["status"] == "failed" and "Stopped" in job["error"]


def test_cancels_queued_and_running_jobs(project, tmp_path, start, monkeypatch):
    url, _ = start(fake_th(tmp_path, monkeypatch, FAKE_HANG="1"))
    body = {"repo": str(project), "experiment": "e.yaml"}
    a, b = call(url, "/api/jobs", body), call(url, "/api/jobs", body)
    end = time.monotonic() + 30
    while "runs to go" not in call(url, f"/api/jobs/{a['id']}/log")["log"]:
        assert time.monotonic() < end, "job a never started its process"
        time.sleep(0.02)
    call(url, f"/api/jobs/{b['id']}/cancel", {})
    assert call(url, f"/api/jobs/{b['id']}")["status"] == "cancelled"
    call(url, f"/api/jobs/{a['id']}/cancel", {})
    assert wait(url, a["id"], timeout=15)["status"] == "cancelled"
    assert (tmp_path / "count").read_text() == "1"  # b never started


# A server process that runs one job, for killing mid-run.
SERVER = """
import sys, time
sys.path[:0] = [{src!r}]
from pathlib import Path
from tokendiff import server
js = server.JobServer(Path({data!r}), "t", th_cmd={th!r})
js.submit({{"repo": {repo!r}, "experiment": "e.yaml"}})
js.start()
time.sleep(600)
"""


@pytest.mark.parametrize("sig", [signal.SIGKILL, signal.SIGTERM, signal.SIGHUP])
def test_a_dead_server_takes_its_run_with_it(project, tmp_path, monkeypatch, sig):
    pid_file = tmp_path / "pid"
    th = fake_th(tmp_path, monkeypatch, FAKE_HANG="1", FAKE_PID=str(pid_file))
    code = SERVER.format(src=str(SRC), data=str(tmp_path / "data"), th=th, repo=str(project))
    srv = subprocess.Popen([sys.executable, "-c", code])
    end = time.monotonic() + 30
    while not pid_file.exists() or not pid_file.read_text():
        assert time.monotonic() < end and srv.poll() is None, "the job never started"
        time.sleep(0.02)
    run = int(pid_file.read_text())
    srv.send_signal(sig)
    srv.wait(10)
    end = time.monotonic() + 15
    while _alive(run):
        assert time.monotonic() < end, "the run outlived its server"
        time.sleep(0.02)


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGHUP])
def test_serve_stops_cleanly_on_term_and_hup(tmp_path, sig):
    env = {**os.environ, "TH_SERVER_TOKEN": TOKEN}
    cmd = [sys.executable, "-c", "from tokendiff import cli; cli.app()", "serve"]
    cmd += ["--no-tls", "--port", "0", "--data", str(tmp_path)]
    srv = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, text=True)
    assert "serving on" in srv.stdout.readline()
    srv.send_signal(sig)
    out, _ = srv.communicate(timeout=60)
    assert srv.returncode == 0 and "stopping" in out


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_a_checkout_cannot_shadow_the_wrappers_modules(project, tmp_path, start, monkeypatch):
    (project / "signal.py").write_text("raise SystemExit('shadowed')\n")
    sh(project, "git", "-c", "user.email=t@e", "-c", "user.name=t", "add", ".")
    sh(project, "git", "-c", "user.email=t@e", "-c", "user.name=t", "commit", "-qm", "shadow")
    url, _ = start(fake_th(tmp_path, monkeypatch))
    job = wait(url, call(url, "/api/jobs", {"repo": str(project), "experiment": "e.yaml"})["id"])
    assert job["status"] == "done", call(url, f"/api/jobs/{job['id']}/log")["log"]


def test_version_names_the_running_code(tmp_path, start, monkeypatch):
    url, _ = start(fake_th(tmp_path, monkeypatch))
    v = call(url, "/api/version")
    assert v["version"] == importlib.metadata.version("tokendiff")
    assert v["commit"] == sh(SRC.parent, "git", "rev-parse", "HEAD").strip()
    assert isinstance(v["dirty"], bool) and v["started_at"]
    assert status(url, "/api/version", token=None) == 401
    monkeypatch.setenv("TD_SERVER_TOKEN", TOKEN)
    out = CliRunner().invoke(cli.app, ["remote", "--server", url, "version"])
    assert out.exit_code == 0 and v["commit"][:12] in out.output


def test_restart_marks_a_running_job_interrupted(tmp_path):
    js = server.JobServer(tmp_path / "data", TOKEN)
    job = js.submit({"repo": "r", "experiment": "e.yaml"})
    js.db.execute("UPDATE jobs SET status = 'running' WHERE id = ?", (job["id"],))
    js.db.commit()
    again = server.JobServer(tmp_path / "data", TOKEN)
    assert again.job(job["id"])["status"] == "interrupted"


def _reordered_db(path: Path, like: Path) -> None:
    """A results DB whose `runs` columns come in another order than `like`'s."""
    cols = [r[1:3] for r in sqlite3.connect(like).execute("PRAGMA table_info(runs)")]
    db = sqlite3.connect(path)
    defs = ", ".join(f"{n} {t}" + (" PRIMARY KEY" if n == "run_id" else "") for n, t in cols[::-1])
    db.execute(f"CREATE TABLE runs ({defs})")
    db.commit()


def test_pull_merges_runs_and_is_idempotent(tmp_path, start, monkeypatch):
    data = tmp_path / "data"
    seed_runs(data)
    url, js = start(fake_th(tmp_path, monkeypatch), data)
    local = tmp_path / "local"
    local.mkdir()
    _reordered_db(local / "results.db", js.results_db)

    got = server.pull(url, TOKEN, "e", local / "results.db", local / "runs")
    assert got == {"new": 2, "updated": 0, "unchanged": 0}
    rows = Store(local / "results.db").runs("e")
    assert len(rows) == 2
    for r in rows:
        assert Path(r["run_dir"]) == (local / "runs" / "e" / r["run_id"]).resolve()
        assert (Path(r["run_dir"]) / "events.jsonl.zst").exists()
    tokens = sqlite3.connect(local / "results.db").execute("SELECT count(*) FROM run_usage")
    assert tokens.fetchone()[0] == 2

    again = server.pull(url, TOKEN, "e", local / "results.db", local / "runs")
    assert again == {"new": 0, "updated": 0, "unchanged": 2}

    remote = sqlite3.connect(js.results_db)
    remote.execute("UPDATE runs SET verify_score = 0.5 WHERE rowid = 1")
    remote.commit()
    third = server.pull(url, TOKEN, "e", local / "results.db", local / "runs")
    assert third == {"new": 0, "updated": 1, "unchanged": 1}


def test_pull_keeps_local_rows_the_server_lacks_for_the_same_run(tmp_path, start, monkeypatch):
    data = tmp_path / "data"
    seed_runs(data)
    url, js = start(fake_th(tmp_path, monkeypatch), data)
    local = tmp_path / "local"
    local.mkdir()
    server.pull(url, TOKEN, "e", local / "results.db", local / "runs")
    remote = sqlite3.connect(js.results_db)
    remote.execute("DELETE FROM run_requests")  # rows filled in later, here only
    remote.commit()
    ldb = sqlite3.connect(local / "results.db")
    held = ldb.execute("SELECT count(*) FROM run_requests").fetchone()[0]
    assert held > 0

    again = server.pull(url, TOKEN, "e", local / "results.db", local / "runs")
    assert again == {"new": 0, "updated": 0, "unchanged": 2}
    assert ldb.execute("SELECT count(*) FROM run_requests").fetchone()[0] == held

    remote.execute("UPDATE runs SET started_at = '2027-01-01T00:00:00+00:00' WHERE rowid = 1")
    remote.commit()  # a rerun: the server's rows win, gaps and all
    third = server.pull(url, TOKEN, "e", local / "results.db", local / "runs")
    assert third == {"new": 0, "updated": 1, "unchanged": 1}
    assert 0 < ldb.execute("SELECT count(*) FROM run_requests").fetchone()[0] < held


def test_pull_keeps_a_local_run_dir_the_bundle_lacks(tmp_path, start, monkeypatch):
    data = tmp_path / "data"
    seed_runs(data)
    url, js = start(fake_th(tmp_path, monkeypatch), data)
    local = tmp_path / "local"
    local.mkdir()
    server.pull(url, TOKEN, "e", local / "results.db", local / "runs")
    remote = sqlite3.connect(js.results_db)
    remote.execute("UPDATE runs SET verify_score = 0.5")
    remote.commit()
    for d in (js.runs_dir / "e").iterdir():
        shutil.rmtree(d)
    server.pull(url, TOKEN, "e", local / "results.db", local / "runs")
    assert len(list((local / "runs" / "e").glob("*/events.jsonl.zst"))) == 2


def test_merge_rejects_a_bundle_that_escapes(tmp_path):
    bundle = tmp_path / "evil.tar.gz"
    with tarfile.open(bundle, "w:gz") as tar:
        data = b"x"
        info = tarfile.TarInfo("../evil")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    with pytest.raises((tarfile.TarError, ValueError)):
        server.merge_bundle(bundle, tmp_path / "results.db", tmp_path / "runs")
    assert not (tmp_path.parent / "evil").exists()


def test_remote_cli_submits_lists_and_pulls(project, tmp_path, start, monkeypatch):
    url, _ = start(real_th(tmp_path))
    monkeypatch.setenv("TD_SERVER", url)
    monkeypatch.setenv("TD_SERVER_TOKEN", TOKEN)
    run = CliRunner().invoke
    got = run(cli.app, ["remote", "submit", "e.yaml", "--repo", str(project), "--ref", "main"])
    assert got.exit_code == 0, got.output
    job_id = got.output.split()[1].rstrip(":")
    assert wait(url, job_id)["status"] == "done"
    assert job_id in run(cli.app, ["remote", "jobs"]).output
    assert "2 runs to go" in run(cli.app, ["remote", "log", job_id, "--follow"]).output
    db, runs = tmp_path / "pulled.db", tmp_path / "pulled-runs"
    got = run(cli.app, ["remote", "pull", "e", "--db", str(db), "--runs-dir", str(runs)])
    assert "e: 2 new, 0 updated, 0 unchanged" in got.output, got.output
    monkeypatch.setenv("TD_SERVER_TOKEN", "wrong")
    assert run(cli.app, ["remote", "jobs"]).exit_code == 1


def test_ensure_cert_is_made_once_and_kept_private(tmp_path):
    cert, key = server.ensure_cert(tmp_path / "tls")
    first = server.cert_fingerprint(cert)
    assert server.ensure_cert(tmp_path / "tls") == (cert, key)
    assert server.cert_fingerprint(cert) == first and first.startswith("SHA256:")
    assert key.stat().st_mode & 0o777 == 0o600


def test_tls_with_the_pinned_fingerprint_round_trips(
    project, tmp_path, start, tls_certs, monkeypatch
):
    data = tmp_path / "data"
    seed_runs(data)
    url, _ = start(fake_th(tmp_path, monkeypatch), data, tls=True)
    fp = server.cert_fingerprint(tls_certs[0])
    assert server.server_fingerprint(url) == fp
    body = {"repo": str(project), "experiment": "e.yaml"}
    job = server.request(url, TOKEN, "/api/jobs", body, fingerprint=fp)
    end = time.monotonic() + 60
    while server.request(url, TOKEN, f"/api/jobs/{job['id']}", fingerprint=fp)["status"] != "done":
        assert time.monotonic() < end
        time.sleep(0.02)
    got = server.pull(url, TOKEN, "e", tmp_path / "p.db", tmp_path / "p-runs", fingerprint=fp)
    assert got["new"] == 2


def test_a_wrong_or_missing_fingerprint_sends_nothing(tmp_path, start, monkeypatch):
    url, js = start(fake_th(tmp_path, monkeypatch), tls=True)
    with pytest.raises(server.Untrusted, match="SHA256:"):
        server.request(url, TOKEN, "/api/jobs", fingerprint="SHA256:" + "00:" * 31 + "00")
    with pytest.raises(server.Untrusted, match="SHA256:"):
        server.request(url, TOKEN, "/api/jobs")
    assert js.requests_served == 0


def test_refuses_plain_http_off_loopback():
    with pytest.raises(server.Untrusted, match="http"):
        server.request("http://192.0.2.1:8765", TOKEN, "/api/jobs")


def test_serve_refuses_plain_http_on_the_lan(monkeypatch, tmp_path):
    monkeypatch.setenv("TD_SERVER_TOKEN", TOKEN)
    got = CliRunner().invoke(
        cli.app, ["serve", "--no-tls", "--host", "0.0.0.0", "--data", str(tmp_path)]
    )
    assert got.exit_code == 1 and "TLS" in got.output


def test_remote_cli_over_tls(project, tmp_path, start, monkeypatch):
    url, _ = start(fake_th(tmp_path, monkeypatch), tls=True)
    monkeypatch.setenv("TD_SERVER", url)
    monkeypatch.setenv("TD_SERVER_TOKEN", TOKEN)
    run = CliRunner().invoke
    fp = run(cli.app, ["remote", "fingerprint"])
    assert fp.exit_code == 0 and fp.output.strip().startswith("SHA256:")
    assert run(cli.app, ["remote", "jobs"]).exit_code == 1  # no fingerprint yet
    monkeypatch.setenv("TD_SERVER_FINGERPRINT", fp.output.strip())
    got = run(cli.app, ["remote", "submit", "e.yaml", "--repo", str(project)])
    assert got.exit_code == 0, got.output
    job_id = got.output.split()[1].rstrip(":")
    end = time.monotonic() + 30
    while (
        server.request(url, TOKEN, f"/api/jobs/{job_id}", fingerprint=fp.output.strip())["status"]
        not in DONE
    ):
        assert time.monotonic() < end
        time.sleep(0.02)


@pytest.mark.parametrize("exp, run_id", [("e", ".."), ("..", "x"), (".", "x")])
def test_merge_rejects_runs_named_to_escape(tmp_path, exp, run_id):
    bdb = tmp_path / "bundle.db"
    store = Store(bdb)
    cols = "run_id, experiment, repo, ref, sha, harness, harness_version, model, profile, "
    cols += "profile_hash, repeat, started_at, status, run_dir"
    store.db.execute(
        f"INSERT INTO runs ({cols}) VALUES (?,?,'r','m','s','h','0','m','p','x',0,'t','ok','d')",
        (run_id, exp),
    )
    store.db.commit()
    store.close()
    bundle = tmp_path / "b.tar.gz"
    with tarfile.open(bundle, "w:gz") as tar:
        tar.add(bdb, "bundle.db")
    keep = tmp_path / "local" / "runs" / "e" / "keep.txt"
    keep.parent.mkdir(parents=True)
    keep.write_text("x")
    with pytest.raises(ValueError, match="bad run"):
        server.merge_bundle(bundle, tmp_path / "local" / "results.db", tmp_path / "local" / "runs")
    assert keep.exists()


@pytest.mark.parametrize(
    ("name", "source"),
    [("tokendiff", "checkout"), ("token-harness", "checkout"), ("other", "server")],
)
def test_job_uses_the_checkouts_own_th_under_either_project_name(tmp_path, name, source):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "pyproject.toml").write_text(f'[project]\nname = "{name}"\n')
    cmd, _, got = server.JobServer(tmp_path / "data", TOKEN)._th(checkout)
    assert got == source
    assert (str(checkout) in cmd) == (source == "checkout")


def test_merge_keeps_no_links_from_a_bundle(tmp_path):
    # The server sends plain files only (_plain); a pulled link could point anywhere once moved.
    run_id = "0123456789abcdef"
    bdb = tmp_path / "bundle.db"
    store = Store(bdb)
    cols = "run_id, experiment, repo, ref, sha, harness, harness_version, model, profile, "
    cols += "profile_hash, repeat, started_at, status, run_dir"
    store.db.execute(
        f"INSERT INTO runs ({cols}) VALUES (?,'e','r','m','s','h','0','m','p','x',0,'t','ok','d')",
        (run_id,),
    )
    store.db.commit()
    store.close()
    bundle = tmp_path / "b.tar.gz"
    with tarfile.open(bundle, "w:gz") as tar:
        tar.add(bdb, "bundle.db")
        data = b"log"
        info = tarfile.TarInfo(f"runs/e/{run_id}/stderr.log")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
        link = tarfile.TarInfo(f"runs/e/{run_id}/verify.log")
        link.type, link.linkname = tarfile.SYMTYPE, "stderr.log"  # inside, so `data` allows it
        tar.addfile(link)
    runs = tmp_path / "local" / "runs"
    runs.mkdir(parents=True)
    server.merge_bundle(bundle, tmp_path / "local" / "results.db", runs)
    got = runs / "e" / run_id
    assert (got / "stderr.log").read_text() == "log"
    assert not [p for p in got.rglob("*") if p.is_symlink()]
