"""Cache files survive a corrupt line (crash mid-append) and stay trimmed."""
import json
import time

from serverclaim import config
from serverclaim import monitor
from serverclaim import store

NUL_LINE = "\x00" * 120


def _write(path, lines):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(l + "\n" for l in lines), encoding="utf-8")


def _hist(t, name="alpha"):
    return json.dumps(dict(t=t, name=name, st="IDLE", cpu=0, mem=0, gpu=0))


def test_read_jsonl_skips_bad_lines(env):
    env.load()
    _write(config.HISTORY, [_hist(1), NUL_LINE, "[1, 2]", "{bad", _hist(2)])
    assert [h["t"] for h in store.read_jsonl(config.HISTORY)] == [1, 2]


def test_history_after_a_nul_line_is_still_loaded(env):
    now = time.time()
    _write(config.HISTORY, [_hist(now - 60), NUL_LINE, _hist(now - 30)])
    m = monitor.Monitor(env.load())
    m._load_history()  # pylint: disable=protected-access
    assert len(m.history["alpha"]) == 2


def test_trim_repairs_and_drops_old_history(env):
    now = time.time()
    _write(config.HISTORY, [
        _hist(now - 30 * 3600), NUL_LINE,
        _hist(now - 20 * 3600),
        _hist(now - 60)
    ])
    m = monitor.Monitor(env.load())
    m._trim()  # pylint: disable=protected-access
    lines = config.HISTORY.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1 and json.loads(lines[0])["t"] == now - 60


def test_trim_repairs_a_corrupt_first_line(env):
    now = time.time()
    _write(config.HISTORY, [NUL_LINE, _hist(now - 60)])
    m = monitor.Monitor(env.load())
    m._trim()  # pylint: disable=protected-access
    assert len(store.read_jsonl(config.HISTORY)) == 1
    assert "\x00" not in config.HISTORY.read_text(encoding="utf-8")


def test_trim_leaves_fresh_history_alone(env):
    now = time.time()
    _write(config.HISTORY, [_hist(now - 60), _hist(now - 30)])
    before = config.HISTORY.stat().st_mtime_ns
    m = monitor.Monitor(env.load())
    m._trim()  # pylint: disable=protected-access
    assert config.HISTORY.stat().st_mtime_ns == before


def test_events_trim_keeps_the_newest(env):
    n = config.EVENTS_KEEP + 100
    _write(config.EVENTS,
           [json.dumps(dict(t=i, name="alpha")) for i in range(n)] + [NUL_LINE])
    m = monitor.Monitor(env.load())
    m._trim()  # pylint: disable=protected-access
    recs = store.read_jsonl(config.EVENTS)
    assert len(recs) == config.EVENTS_KEEP and recs[-1]["t"] == n - 1
