"""Monitor.collect end to end, with probes replaced by scripted results."""
# pylint: disable=protected-access
import json
import threading
import time

import pytest

import conftest
from serverclaim import claims
from serverclaim import cli
from serverclaim import config
from serverclaim import monitor
from serverclaim import notify
from serverclaim import output
from serverclaim import probe
from serverclaim import store


def train_act(pid=100, k=10, n=100, stall=None, since=600):
    a = dict(kind="TRAIN",
             what="fine-tune",
             note="fine-tune",
             cmd="train.py",
             pid=pid,
             since=since,
             user="me",
             log="/r.log",
             last=f"step {k}/{n}",
             progress=dict(k=k, n=n, frac=k / n, eta=None))
    if stall:
        a["stall"] = stall
    return a


@pytest.fixture(name="run")
def fixture_run(env, monkeypatch):
    """Returns run(seq): one scripted result per collect for host 'alpha'."""
    mon = monitor.Monitor(
        env.load(
            servers=[dict(name="alpha", host=None, sim_rank=1, train_rank=1)]))
    sent = []
    monkeypatch.setattr(notify,
                        "run_hook",
                        lambda rules, text, e=None: sent.append(text) or "ok")
    monkeypatch.setattr(
        monitor.Monitor, "_outcome",
        lambda self, s, acts: dict(result="FAIL", line="RuntimeError: boom"))
    monkeypatch.setattr(monitor.Monitor, "_code", lambda self, state: None)

    def go(seq):
        for r in seq:
            monkeypatch.setattr(
                monitor.Monitor,
                "_probe",
                lambda self, s, r=r: dict(r, checked=time.time()))
            mon.collect()
        return mon, sent

    return go


def events():
    if not config.EVENTS.exists():
        return []
    return [
        json.loads(l)
        for l in config.EVENTS.read_text(encoding="utf-8").splitlines()
    ]


def test_job_end_is_debounced_judged_released_and_notified(run):
    mon, sent = run([conftest.result()])
    claims.do_claim(mon, "alpha", "fine-tune run", "me", 12, True, False)
    run([conftest.result("TRAIN", [train_act()]), conftest.result("IDLE")])
    assert not [e for e in events() if e.get("new") == "IDLE"
               ]  # one idle check is not an end
    assert "alpha" in json.loads(config.CLAIMS.read_text(encoding="utf-8"))
    run([conftest.result("IDLE")])
    end = [e for e in events() if e.get("new") == "IDLE"][-1]
    assert end["old"] == "TRAIN" and end["outcome"] == "FAIL" and end[
        "why"] == "RuntimeError: boom"
    assert "alpha" not in json.loads(config.CLAIMS.read_text(encoding="utf-8"))
    assert any("-> FAIL" in t for t in sent)
    assert mon.results["alpha"]["last_end"]["outcome"] == "FAIL"


def test_gap_between_batch_runs_is_not_an_end(run):
    run([
        conftest.result("SIM", [dict(kind="SIM", what="s", pid=1, since=10)]),
        conftest.result("IDLE"),
        conftest.result("SIM", [dict(kind="SIM", what="s", pid=2, since=5)])
    ])
    assert not [e for e in events() if e.get("new") == "IDLE"]


def test_stall_event_once_per_job(run):
    mon, sent = run([conftest.result()])
    claims.do_claim(mon, "alpha", "x", "me", 12, True, False)
    run([
        conftest.result("TRAIN", [train_act(stall="no stdout output for 41m")])
    ] * 3)
    stalls = [e for e in events() if e.get("new") == "STALL"]
    assert len(stalls) == 1
    assert sum("stalled" in t for t in sent) == 1


def test_one_failed_probe_keeps_last_data(run):
    mon, _ = run([
        conftest.result("TRAIN", [train_act()]),
        dict(status="DOWN", acts=[], error="ssh: timeout")
    ])
    r = mon.results["alpha"]
    assert r["status"] == "TRAIN" and r["stale_data"] is True
    mon, _ = run([dict(status="DOWN", acts=[], error="ssh: timeout")])
    assert mon.results["alpha"]["status"] == "DOWN"


def test_rate_based_eta(run, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(time, "time", lambda: clock[0])
    for k in (10, 20, 30):
        run([conftest.result("TRAIN", [train_act(k=k)])])
        clock[0] += 120
    p = run([conftest.result("TRAIN", [train_act(k=40)])
            ])[0].results["alpha"]["acts"][0]["progress"]
    assert p["eta_src"] == "rate"
    assert p["eta"] == pytest.approx(60 * 12)  # 10 steps / 120 s, 60 steps left


def test_code_drift_majority(env, monkeypatch):
    servers = [dict(name=n, host=None) for n in ("h1", "h2", "h3", "h4")]
    mon = monitor.Monitor(
        env.load(servers=servers,
                 rules={
                     "code": {
                         "every_minutes": 0,
                         "items": [{
                             "label": "repo",
                             "path": "~/x"
                         }]
                     }
                 }))
    vals = {
        "h1": "main@aaa",
        "h2": "main@aaa",
        "h3": "main@aaa",
        "h4": "main@bbb"
    }
    order = iter(["h1", "h2", "h3", "h4"])

    class P:

        def __init__(self, v):
            self.stdout = f"repo\t~/x\t{v}\n"

    lock = threading.Lock()

    def fake(host, script, timeout=25):
        del host, script, timeout  # Same signature as probe.run_script.
        with lock:
            return P(vals[next(order)])

    monkeypatch.setattr(probe, "run_script", fake)
    for n in mon.names:
        mon.results[n] = conftest.result()
    mon._code({})
    diffs = {n: mon.results[n]["code"]["diff"] for n in mon.names}
    assert sum(1 for d in diffs.values() if d) == 1
    [odd] = [n for n, d in diffs.items() if d]
    assert diffs[odd][0]["key"] == "repo"


def test_status_and_tsv(env, capsys):
    mon = monitor.Monitor(env.load())
    for n in mon.names:
        mon.results[n] = conftest.result(state_since=0)
    mon.results["beta"] = conftest.result("TRAIN", [train_act()], state_since=0)
    mon.last_check = time.time()
    store.write_json(config.LATEST, dict(t=mon.last_check, results=mon.results))
    claims.do_claim(mon, "alpha", "mine", "me", 12, True, False)

    class A:
        server = "alpha,beta"

    assert cli.cmd_status(mon, mon.cfg, A) == config.EXIT_BUSY
    out = capsys.readouterr().out
    assert "alpha\tMINE\t" in out and "beta\tBUSY\tTRAIN\t" in out
    rows = output.tsv(mon, mon.names).splitlines()
    assert rows[0].split("\t") == output.TSV_COLS
    beta = dict(zip(output.TSV_COLS, rows[2].split("\t")))
    assert beta["status"] == "TRAIN" and beta["free"] == "0" and beta[
        "progress"].startswith("10/100")


def test_run_hook_gets_text_and_event(tmp_path):
    out = tmp_path / "hook.txt"
    rules = {"notify": {"cmd": f'printf "%s" "$SERVERCLAIM_TEXT" > {out}'}}
    assert notify.run_hook(rules, "alpha ended",
                           {"name": "alpha"}) == "cmd rc=0"
    assert out.read_text(encoding="utf-8") == "alpha ended"
    assert notify.run_hook({"notify": {"cmd": None}}, "x") is None


def _status(mon, name, capsys):

    class A:
        server = name

    code = cli.cmd_status(mon, mon.cfg, A)
    return capsys.readouterr().out.rstrip("\n").split("\t"), code


def test_status_gpu_full_and_queued(env, capsys):
    mon = monitor.Monitor(env.load())
    for n in mon.names:
        mon.results[n] = conftest.result(state_since=0)
    full = [
        dict(idx=i, util=90, used=20000, total=24000, users=["alice"])
        for i in range(2)
    ]
    mon.results["beta"] = conftest.result(gpus=full, state_since=0)
    mon.last_check = time.time()
    store.write_json(config.LATEST, dict(t=mon.last_check, results=mon.results))

    out, code = _status(mon, "beta", capsys)
    assert out == ["BUSY", "GPU-FULL", "2/2 GPUs used by alice"]
    assert code == config.EXIT_BUSY

    # another session waits for a train host: alpha (rank 1) is its next
    store.write_json(
        config.WAITERS, {
            "other:1":
                dict(kind="train",
                     t=1,
                     by="claude-bbbb",
                     owner="session-bbbb",
                     host="other",
                     pid=1)
        })
    out, code = _status(mon, "alpha", capsys)
    assert out[:2] == ["RESERVED", "QUEUED"] and "claude-bbbb" in out[2]
    assert code == config.EXIT_CLAIMED

    # our own waiter does not block us
    store.write_json(
        config.WAITERS, {
            "other:1":
                dict(kind="train",
                     t=1,
                     by="me",
                     owner="session-aaaa",
                     host="other",
                     pid=1)
        })
    out, code = _status(mon, "alpha", capsys)
    assert out == ["IDLE"] and code == 0
