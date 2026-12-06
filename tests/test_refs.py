from pathlib import Path

from conftest import sh

from tokendiff.config import GlobRef, RangeRef
from tokendiff.refs import _sample, mirror, resolve


def test_names_shas_and_dedup(toy_repo: Path, tmp_path: Path):
    m = mirror(str(toy_repo), cache=tmp_path / "cache")
    head = sh(toy_repo, "git", "rev-parse", "HEAD")
    v1 = sh(toy_repo, "git", "rev-parse", "v1")
    got = resolve(m, ["main", "v1", head[:7], "release/a"])
    # head[:7] and release/a resolve to SHAs already seen, so they are dropped.
    assert [(r.label, r.sha) for r in got] == [("main", head), ("v1", v1)]


def test_glob(toy_repo: Path, tmp_path: Path, monkeypatch):
    from tokendiff import refs as refs_mod

    sh(
        toy_repo,
        "git",
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@t",
        "-c",
        "tag.gpgsign=false",
        "tag",
        "-a",
        "-m",
        "annotated",
        "release/ann",
        "v0",
    )
    m = mirror(str(toy_repo), cache=tmp_path / "cache")
    calls = []
    real_git = refs_mod.git

    def tracked(*args, **kw):
        calls.append(args[0])
        return real_git(*args, **kw)

    monkeypatch.setattr(refs_mod, "git", tracked)
    got = resolve(m, [GlobRef(glob="release/*")])
    assert [r.label for r in got] == ["release/a", "release/ann", "release/b"]
    v0 = sh(toy_repo, "git", "rev-parse", "v0")
    assert dict((r.label, r.sha) for r in got)["release/ann"] == v0
    assert calls == ["for-each-ref"]  # peeled commit SHAs came from one call, no rev-parse loop


def test_range_sampled(toy_repo: Path, tmp_path: Path):
    m = mirror(str(toy_repo), cache=tmp_path / "cache")
    all_in_range = resolve(m, [RangeRef(range="v0..main")])
    assert len(all_in_range) == 9  # c2..c10
    sampled = resolve(m, [RangeRef(range="v0..main", sample=3)])
    assert [r.sha for r in sampled] == [all_in_range[i].sha for i in (0, 4, 8)]


def test_mirror_picks_up_new_commits(toy_repo: Path, tmp_path: Path):
    cache = tmp_path / "cache"
    m = mirror(str(toy_repo), cache=cache)
    before = resolve(m, ["main"])[0].sha
    (toy_repo / "n.txt").write_text("new")
    sh(toy_repo, "git", "commit", "-qam", "c11")
    after = resolve(mirror(str(toy_repo), cache=cache), ["main"])[0].sha
    assert before != after == sh(toy_repo, "git", "rev-parse", "HEAD")


def test_sample_edges():
    assert _sample(list("abc"), 5) == list("abc")
    assert _sample(list("abcde"), 1) == ["e"]
    assert _sample(list("abcde"), 2) == ["a", "e"]
