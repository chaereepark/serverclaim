"""`serverclaim status` words, EVAL/DATA kinds, and pre-rename compatibility."""
import json
import os
import subprocess
import sys
import time

import pytest

import conftest
from conftest import probe_raw
from conftest import result
from serverclaim import analyze
from serverclaim import claims
from serverclaim import cli
from serverclaim import config
from serverclaim import fmt
from serverclaim import hook
from serverclaim import install
from serverclaim import monitor
from serverclaim import notify
from serverclaim import output
from serverclaim import probe
from serverclaim import store

ME = 1000


@pytest.fixture(name="mon")
def fixture_mon(env):
    """All four test hosts idle, cache written."""
    m = monitor.Monitor(env.load())
    for n in m.names:
        m.results[n] = result(state_since=0)
    save(m)
    return m


def save(m):
    m.last_check = time.time()
    store.write_json(config.LATEST, dict(t=m.last_check, results=m.results))


def status(m, names, capsys):

    class A:
        server = names

    code = cli.cmd_status(m, m.cfg, A)
    lines = capsys.readouterr().out.rstrip("\n").splitlines()
    return [l.split("\t") for l in lines], code


def act(kind="TRAIN", what="fine-tune", **kw):
    return dict(kind=kind, what=what, cmd="x.py", pid=5, since=60, **kw)


def gpus(n, free=0, users=("alice",)):
    return [
        dict(idx=i,
             util=0 if i < free else 90,
             used=0 if i < free else 20000,
             total=24000,
             users=[] if i < free else list(users)) for i in range(n)
    ]


# ---------- status words ----------
def test_idle_and_busy(mon, capsys):
    mon.results["beta"] = result("EVAL", [act("EVAL", "policy eval")])
    save(mon)
    out, code = status(mon, "alpha", capsys)
    assert out == [["IDLE"]] and code == 0
    out, code = status(mon, "beta", capsys)
    assert out[0][:2] == ["BUSY", "EVAL"] and '"policy eval"' in out[0][2]
    assert code == config.EXIT_BUSY


def test_mine_with_and_without_a_job(mon, capsys):
    claims.do_claim(mon, "alpha", "mine", "me", 12, True, False)
    out, code = status(mon, "alpha", capsys)
    assert out[0][0] == "MINE" and out[0][1] == "" and code == 0
    mon.results["alpha"] = result("TRAIN", [act()])
    save(mon)
    out, code = status(mon, "alpha", capsys)
    assert out[0][:2] == ["MINE", "TRAIN"] and code == 0


def test_down_and_failed_probe(mon, capsys):
    mon.results["alpha"] = result("DOWN", probe_error="ssh: timeout")
    mon.results["beta"] = result("TRAIN", [act()], stale_data=True)
    save(mon)
    out, code = status(mon, "alpha,beta", capsys)
    assert [o[:2] for o in out] == [["alpha", "DOWN"], ["beta", "DOWN"]]
    assert code == config.EXIT_BUSY


def test_legacy_sim_train_in_old_cache(mon, capsys):
    mon.results["alpha"] = result("SIM+TRAIN", [act()])
    save(mon)
    out, code = status(mon, "alpha", capsys)
    assert out[0][:2] == ["BUSY", "TRAIN"] and code == config.EXIT_BUSY


def test_gpu_full_only_when_every_gpu_is_used(mon, capsys):
    mon.results["alpha"] = result(gpus=gpus(4, free=1))
    mon.results["beta"] = result(gpus=gpus(2, users=("alice", "bob")))
    save(mon)
    out, code = status(mon, "alpha,beta", capsys)
    assert out[0][1] == "IDLE"
    assert out[1][1:] == ["BUSY", "GPU-FULL", "2/2 GPUs used by alice, bob"]
    assert code == config.EXIT_BUSY


def test_own_claim_beats_gpu_full(mon, capsys):
    mon.results["alpha"] = result(gpus=gpus(2))
    save(mon)
    claims.do_claim(mon, "alpha", "mine", "me", 12, True, False)
    out, code = status(mon, "alpha", capsys)
    assert out[0][0] == "MINE" and code == 0


def test_worst_exit_code_wins(mon, capsys, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "session-bbbb")
    claims.do_claim(mon, "beta", "theirs", "other", 12, True, False)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "session-aaaa")
    mon.results["alpha"] = result("TRAIN", [act()])
    save(mon)
    out, code = status(mon, "alpha,beta", capsys)
    assert [o[1] for o in out] == ["BUSY", "RESERVED"]
    assert out[1][2] == "CLAIMED" and code == config.EXIT_CLAIMED


# ---------- QUEUED ----------
def waiter(kind, t, by, owner, host="other"):
    return dict(kind=kind, t=t, by=by, owner=owner, host=host, pid=1)


def test_queue_maps_waiters_to_hosts_in_rank_order(mon, capsys):
    store.write_json(
        config.WAITERS, {
            "a": waiter("train", 1, "first", "s1"),
            "b": waiter("train", 2, "second", "s2"),
        })
    out, _ = status(mon, "alpha,beta,gpu 50", capsys)
    assert out[0][1:3] == ["RESERVED", "QUEUED"] and "first" in out[0][3]
    assert out[1][1:3] == ["RESERVED", "QUEUED"] and "second" in out[1][3]
    assert out[2][1] == "IDLE"  # third train host: nobody left in the queue


def test_sim_queue_ignores_train_only_hosts(mon, capsys):
    store.write_json(config.WAITERS, {"a": waiter("sim", 1, "simmer", "s1")})
    out, _ = status(mon, "gpu 50,alpha", capsys)
    assert out[0][1] == "IDLE"  # gpu 50 has no sim_rank
    assert out[1][1:3] == ["RESERVED", "QUEUED"]


def test_dead_local_waiter_is_ignored(mon, capsys):
    import socket  # pylint: disable=import-outside-toplevel
    store.write_json(
        config.WAITERS, {
            "a":
                dict(kind="train",
                     t=1,
                     by="gone",
                     owner="s1",
                     host=socket.gethostname(),
                     pid=2**22 + 12345)
        })
    out, _ = status(mon, "alpha", capsys)
    assert out == [["IDLE"]]


def test_waiter_without_owner_from_before_the_change(mon, capsys):
    store.write_json(
        config.WAITERS,
        {"a": dict(kind="train", t=1, by="old-waiter", host="other", pid=1)})
    out, _ = status(mon, "alpha", capsys)
    assert out[0][:2] == ["RESERVED", "QUEUED"]


def test_wait_records_its_owner(mon, monkeypatch):
    seen = {}

    def fake_rank(*_):
        seen.update(store.read_json(config.WAITERS, {}))
        return ["alpha"], []

    monkeypatch.setattr(claims, "rank_servers", fake_rank)

    class A:
        kind, by, claim, hours, timeout, interval = "train", None, "x", 1, 1, 1

    assert cli.cmd_wait(mon, mon.cfg, A) == 0
    assert [w["owner"] for w in seen.values()] == [claims.session_owner()]


# ---------- EVAL / DATA ----------
def kind_of(env, cmd, noted=None, rules=None, gpu=False):
    raw = probe_raw(procs=[(70, 1, ME, "me", 900, 95.0, cmd)],
                    noted=[(70, noted)] if noted else (),
                    gpus=[(0, "GPU-a", 90, 20000, 24000)] if gpu else (),
                    gpuprocs=[(70, 9000, "GPU-a")] if gpu else ())
    return analyze.analyze(raw, env.load(rules=rules))["status"]


def test_noted_shell_scripts_are_classified(env):
    assert kind_of(env, "bash run_eval.sh", noted="policy eval") == "EVAL"
    assert kind_of(env, "bash convert_bags.sh", noted="bag export") == "DATA"
    assert kind_of(env, "bash solve.sh", noted="mesh") == "JOB"


def test_sim_runner_and_builds_keep_their_kind(env):
    lab = {"detect": {"runner": r"\b(run_(sim|eval)\S*\.sh)"}}
    assert kind_of(env, "bash run_eval_nav.sh", rules=lab) == "SIM"
    assert kind_of(env, "bazel test //nav:all") == "BUILD"


def test_eval_word_boundaries(env):
    assert kind_of(env, "python contest.py", gpu=True) == "TRAIN"
    assert kind_of(env, "python tests/test_x.py", gpu=True) == "EVAL"
    assert kind_of(env, "python bench-v2.py", gpu=True) == "EVAL"
    assert kind_of(env, "python evaluation.py", gpu=True) == "EVAL"
    assert kind_of(env, "python run_inference_v2.py", gpu=True) == "EVAL"
    assert kind_of(env, "python preprocessing.py", gpu=True) == "DATA"
    assert kind_of(env, "python make_datasets.py", gpu=True) == "DATA"
    # a train-pattern match wins
    assert kind_of(env, "python evaluate_and_train.py", gpu=True) == "TRAIN"


def test_eval_progress_and_stall(env):
    raw = probe_raw(procs=[(71, 1, ME, "me", 7200, 99.0, "python eval_x.py")],
                    gpus=[(0, "GPU-a", 90, 20000, 24000)],
                    gpuprocs=[(71, 9000, "GPU-a")],
                    logs=[(71, 2460, "", "/e.log", "", "", "", "step 3/50")])
    a = analyze.analyze(raw, env.load())["acts"][0]
    assert a["kind"] == "EVAL" and a["stall"] == "no stdout output for 41m"
    a["progress"] = dict(k=3, n=50, frac=0.06, eta=None)
    assert output.progress_text(a).startswith("3/50 (6%)")


def test_rules_without_eval_or_data_keys(env):
    cfg = env.load()
    del cfg["rules"]["detect"]["eval"], cfg["rules"]["detect"]["data"]
    raw = probe_raw(procs=[(72, 1, ME, "me", 900, 95.0, "python eval_x.py")],
                    gpus=[(0, "GPU-a", 90, 20000, 24000)],
                    gpuprocs=[(72, 9000, "GPU-a")])
    assert analyze.analyze(raw, cfg)["status"] == "TRAIN"


def test_dashboard_knows_every_kind():
    from serverclaim import dashboard  # pylint: disable=import-outside-toplevel
    for k in config.KINDS:
        assert k in dashboard.COLOR and k in dashboard.CSS_CLASS
        assert k in dashboard.PRIORITY and k in fmt.STYLE
        css = dashboard.ServerClaimApp.CSS
        assert f".card.{dashboard.CSS_CLASS[k]} " in css


def test_every_kind_has_a_stall_limit(env):
    limits = env.load()["rules"]["stall_minutes"]
    assert all(k in limits for k in config.KINDS)


# ---------- pre-rename compatibility ----------
def test_setting_prefers_new_name(monkeypatch):
    monkeypatch.setenv("SERVERMON_BY", "old")
    assert config.setting("BY") == "old"
    monkeypatch.setenv("SERVERCLAIM_BY", "new")
    assert config.setting("BY") == "new"
    assert config.setting("NOPE", "d") == "d"


def test_old_config_and_cache_dirs_are_used_until_new_ones_exist(tmp_path):
    assert config._dir(tmp_path).name == "serverclaim"  # pylint: disable=protected-access
    (tmp_path / "servermon").mkdir()
    assert config._dir(tmp_path).name == "servermon"  # pylint: disable=protected-access
    (tmp_path / "serverclaim").mkdir()
    assert config._dir(tmp_path).name == "serverclaim"  # pylint: disable=protected-access


def test_owner_from_old_variable(monkeypatch):
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    monkeypatch.setenv("SERVERMON_OWNER", "legacy-owner")
    assert claims.session_owner() == "legacy-owner"


def test_notify_hook_gets_both_variable_names(monkeypatch):
    seen = {}

    class P:
        returncode = 0

    monkeypatch.setattr(subprocess, "run",
                        lambda cmd, **kw: seen.update(kw["env"]) or P())
    notify.run_hook({"notify": {"cmd": "true"}}, "hello", {"a": 1})
    assert seen["SERVERCLAIM_TEXT"] == seen["SERVERMON_TEXT"] == "hello"
    assert json.loads(seen["SERVERMON_EVENT"]) == {"a": 1}


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="/proc")
def test_probe_reads_both_note_variables(env):
    """Runs the real probe locally against two sleeping processes."""
    procs = [
        subprocess.Popen(["sleep", "30"],
                         env=dict(os.environ, **{f"{name}_NOTE": note}))
        for name, note in (("SERVERCLAIM", "new note"), ("SERVERMON",
                                                         "old note"))
    ]
    try:
        script = probe.probe_script(env.load()["rules"])
        out = subprocess.run(["bash", "-c", script],
                             capture_output=True,
                             text=True,
                             timeout=60,
                             check=False).stdout
    finally:
        for p in procs:
            p.kill()
    noted = out.split("@@NOTED\n", 1)[1].split("\n@@", 1)[0].splitlines()
    got = dict(l.split("\t", 1) for l in noted)
    assert got[str(procs[0].pid)] == "new note"
    assert got[str(procs[1].pid)] == "old note"


def test_hook_accepts_the_old_note_variable(env):
    m = monitor.Monitor(env.load())
    for n in m.names:
        m.results[n] = result(state_since=0)
    store.write_json(config.LATEST, dict(t=0, results=m.results))
    claims.do_claim(m, "beta", "mine", "me", 12, True, False)
    out = conftest_run_hook(
        "ssh me@beta.lab 'SERVERMON_NOTE=x nohup python t.py &'")
    assert out is None


def conftest_run_hook(command):
    import io  # pylint: disable=import-outside-toplevel
    out = io.StringIO()
    hook.main(
        io.StringIO(
            json.dumps(dict(tool_name="Bash",
                            tool_input=dict(command=command)))), out, "deny")
    return json.loads(out.getvalue()) if out.getvalue() else None


def test_collector_install_replaces_the_old_timer_and_cron(
        tmp_path, monkeypatch):
    cron = ["* * * * * flock -n /tmp/x servermon --collect\n"]
    for ext in ("timer", "service"):
        (tmp_path / f"servermon-collect.{ext}").write_text("old")
    calls = []

    class P:

        def __init__(self, out="", rc=0):
            self.stdout, self.stderr, self.returncode = out, "", rc

    def fake(cmd, **kw):
        calls.append(cmd)
        if cmd == ["crontab", "-l"]:
            return P(cron[0])
        if cmd == ["crontab", "-"]:
            cron[0] = kw["input"]
        if cmd[:2] == ["loginctl", "show-user"]:
            return P("Linger=yes")
        return P()

    monkeypatch.setattr(install, "_run", fake)
    monkeypatch.setattr(install, "SYSTEMD_DIR", tmp_path)
    monkeypatch.setattr(install.shutil, "which", lambda x: f"/bin/{x}")
    msgs = install.install()
    assert not (tmp_path / "servermon-collect.timer").exists()
    assert (tmp_path / "serverclaim-collect.timer").exists()
    assert "servermon" not in cron[0]
    assert any("old servermon-collect" in m for m in msgs)
    assert [
        "systemctl", "--user", "disable", "--now", "servermon-collect.timer"
    ] in calls


def test_tests_never_send_desktop_notifications(no_desktop_notifications):
    assert notify.desktop_notify({}, "x") is None
    assert no_desktop_notifications == ["x"]
    assert conftest.real_desktop_notify is not notify.desktop_notify


def test_gpu_full_host_is_not_free_in_tsv(mon):
    mon.results["alpha"] = result(gpus=gpus(2))
    rows = output.tsv(mon, ["alpha"]).splitlines()
    assert dict(zip(output.TSV_COLS, rows[1].split("\t")))["free"] == "0"


def test_escape_sequences_in_notes_and_logs_are_dropped(env):
    raw = probe_raw(procs=[(73, 1, ME, "me", 900, 95.0, "python train_x.py")],
                    envs=[(73, "evil \x1b]0;pwned\x07note \x1b[31mred\x1b[0m",
                           "")],
                    logs=[(73, 5, "", "/t.log", "", "", "", "\x1b[2Kstep 3/50")
                         ])
    a = analyze.analyze(raw, env.load())["acts"][0]
    assert "\x1b" not in a["what"] and "\x07" not in a["what"]
    assert a["what"].endswith("note red")
    assert a["progress"]["k"] == 3
