import xml.etree.ElementTree as ET
from pathlib import Path

from typer.testing import CliRunner

from tokendiff.plot import strip_svg
from tokendiff.pricing import Price, PriceTable
from tokendiff.report import price_runs
from tokendiff.store import RunRecord, Store
from tokendiff.usage import ParsedRun, Usage

NS = {"s": "http://www.w3.org/2000/svg"}
PRICES = PriceTable({"acme/m1": Price(input=0, output=0.001)})


def _save(store: Store, run_id: str, harness: str, ref: str, out: int, passed=True, status="ok"):
    rec = RunRecord(
        run_id=run_id,
        experiment="e",
        repo="r",
        ref=ref,
        sha="s",
        harness=harness,
        harness_version="1",
        model="acme/m1",
        profile="p",
        profile_hash="h",
        repeat=0,
        started_at="t",
        run_dir="d",
        status=status,
        wall_s=10.0,
        verify_passed=passed,
    )
    parsed = ParsedRun()
    parsed.add("acme/m1", Usage(output=out))
    rec.take(parsed)
    store.save(rec, parsed)


def _runs(tmp_path: Path):
    store = Store(tmp_path / "r.db")
    for i in range(5):  # n=5: gets an IQR band
        _save(store, f"a{i}", "h1", "flat", 100_000 * (i + 1))
    _save(store, "b0", "h1", "tangled", 2_000_000, passed=False)
    _save(store, "b1", "h1", "tangled", 900_000, passed=None, status="timeout")
    _save(store, "c0", "h2", "flat", 300_000, passed=None)  # not verified
    _save(store, "c1", "h2", "flat", 0, passed=None, status="error")
    _save(store, "z", "h2", "flat", 0, status="infra_error")  # left out, as in the table
    return price_runs(store, PRICES)


def _marks(root, kind):
    return root.findall(f".//s:g[@data-mark='{kind}']", NS)


def test_one_marker_per_run_shaped_by_status(tmp_path: Path):
    root = ET.fromstring(strip_svg(_runs(tmp_path), ["harness", "ref"], "e"))
    runs = root.findall(".//s:g[@class='run']", NS)
    assert len(runs) == 9
    assert len(_marks(root, "filled")) == 6  # passed, or not verified
    assert [g.get("data-run") for g in _marks(root, "hollow")] == ["b0"]
    assert sorted(g.get("data-run") for g in _marks(root, "cross")) == ["b1", "c1"]
    tip = next(g for g in runs if g.get("data-run") == "b0").find("s:title", NS).text
    assert "2,000,000" in tip and "verify failed" in tip and "harness: h1" in tip


def test_iqr_band_only_when_n_is_at_least_five(tmp_path: Path):
    root = ET.fromstring(strip_svg(_runs(tmp_path), ["harness", "ref"], "e"))
    assert len(root.findall(".//s:rect[@class='iqr']", NS)) == 1
    assert len(root.findall(".//s:line[@class='median']", NS)) == 3


def test_constant_keys_go_in_the_subtitle_and_varying_keys_label_rows(tmp_path: Path):
    svg = strip_svg(_runs(tmp_path), ["harness", "model", "ref"], "e")
    root = ET.fromstring(svg)
    texts = [t.text or "" for t in root.iter(f"{{{NS['s']}}}text")]
    assert any("model=acme/m1" in t for t in texts)
    blocks = [t.text for t in root.findall(".//s:text[@class='block']", NS)]
    assert blocks == ["harness: h1", "harness: h2"]
    rows = [t.text for t in root.findall(".//s:text[@class='row']", NS)]
    assert rows == ["flat", "tangled", "flat"]
    assert "n=5 · 300k · 5/5 pass" in svg


def test_subtitle_names_unsplit_keys_that_vary(tmp_path: Path):
    svg = strip_svg(_runs(tmp_path), ["ref"], "e")
    assert "model=acme/m1" in svg  # constant, though not in `by`
    assert "rows mix 2 values of harness" in svg


def test_x_is_log_scaled_and_zero_tokens_sit_at_the_left_edge(tmp_path: Path):
    root = ET.fromstring(strip_svg(_runs(tmp_path), ["harness", "ref"], "e"))
    x = {
        g.get("data-run"): float(g.get("data-x"))
        for g in root.iter(f"{{{NS['s']}}}g")
        if g.get("data-run")
    }
    # 100k -> 200k spans the same distance as 200k -> 400k.
    assert abs((x["a1"] - x["a0"]) - (x["a3"] - x["a1"])) < 0.01
    assert x["c1"] == min(x.values())


def test_labels_are_escaped(tmp_path: Path):
    store = Store(tmp_path / "r.db")
    _save(store, "x", 'h<&"', "a", 10)
    _save(store, "y", "h2", "a", 20)
    ET.fromstring(strip_svg(price_runs(store, PRICES), ["harness"], 'e<&"'))


def test_no_runs_still_writes_a_valid_svg():
    ET.fromstring(strip_svg([], ["harness"], "e"))


def test_report_writes_svg(tmp_path: Path, monkeypatch):
    from tokendiff import cli

    monkeypatch.chdir(tmp_path)
    store = Store(tmp_path / "results.db")
    _save(store, "a", "h1", "main", 100)
    (tmp_path / "prices").mkdir()
    (tmp_path / "prices/litellm.json").write_text("{}")
    out = tmp_path / "out" / "plot.svg"
    result = CliRunner().invoke(cli.app, ["report", "--by", "harness", "--svg", str(out)])
    assert result.exit_code == 0, result.output
    assert ET.fromstring(out.read_text()).tag == f"{{{NS['s']}}}svg"
