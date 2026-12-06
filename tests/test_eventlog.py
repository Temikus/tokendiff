import json

from tokendiff import eventlog
from tokendiff.runner import read_events

EVENTS = [{"type": "message_update", "n": i, "text": "x" * i} for i in range(200)]


def write(path, events=EVENTS):
    path.write_text("".join(json.dumps(e) + "\n" for e in events) + "not json\n")
    return path


def test_compressed_events_read_back_the_same(tmp_path):
    raw = write(tmp_path / eventlog.NAME)
    size = raw.stat().st_size
    out = eventlog.compress(raw)
    assert out.name == eventlog.ZST and not raw.exists()
    assert out.stat().st_size < size / 10
    assert list(read_events(out)) == EVENTS
    assert eventlog.read_bytes(out).startswith(b'{"type": "message_update", "n": 0')


def test_find_prefers_the_raw_file(tmp_path):
    assert eventlog.find(tmp_path) is None
    eventlog.compress(write(tmp_path / eventlog.NAME))
    assert eventlog.find(tmp_path) == tmp_path / eventlog.ZST
    # A newer raw file means a run in progress, or a compress that was cut short.
    write(tmp_path / eventlog.NAME, EVENTS[:1])
    assert eventlog.find(tmp_path) == tmp_path / eventlog.NAME


def test_compress_cut_short_keeps_the_raw_file(tmp_path):
    raw = write(tmp_path / eventlog.NAME)
    (tmp_path / (eventlog.ZST + ".tmp")).write_bytes(b"half")  # left by a crash
    assert eventlog.find(tmp_path) == raw
    eventlog.compress(raw)  # a second attempt overwrites the leftover
    assert list(read_events(tmp_path / eventlog.ZST)) == EVENTS
    assert not (tmp_path / (eventlog.ZST + ".tmp")).exists()
