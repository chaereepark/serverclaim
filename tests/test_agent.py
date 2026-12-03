"""MCP server, Claude Code hook, ssh-config import, collector, desktop notify.

Nothing here touches the real crontab, systemd, desktop or servers.
"""
import io
import json
import shutil
import subprocess

import pytest

import conftest
from conftest import result
from serverclaim import claims
from serverclaim import cli
from serverclaim import config
from serverclaim import fmt
from serverclaim import hook
from serverclaim import install
from serverclaim import mcp
from serverclaim import monitor
from serverclaim import probe
from serverclaim import store


def rpc(msgs):
    out = io.StringIO()
    mcp.serve(io.StringIO("".join(json.dumps(m) + "\n" for m in msgs)), out)
    return [json.loads(l) for l in out.getvalue().splitlines()]


def test_mcp_handshake_and_tool_list():
    init, tools = rpc([
        dict(jsonrpc="2.0",
             id=1,
             method="initialize",
             params=dict(protocolVersion="2025-06-18")),
        dict(jsonrpc="2.0", method="notifications/initialized"),
        dict(jsonrpc="2.0", id=2, method="tools/list"),
    ])
    assert init["result"]["protocolVersion"] == "2025-06-18"
    assert init["result"]["capabilities"] == {"tools": {}}
    names = {t["name"] for t in tools["result"]["tools"]}
    assert {"server_status", "pick_server", "claim_server", "job_log"} <= names
    assert all("build" not in t for t in tools["result"]["tools"])


def test_mcp_call_runs_the_cli(monkeypatch):
    seen = []

    class P:
        stdout, stderr, returncode = "beta\tTRAIN\n", "", 1

    monkeypatch.setattr(mcp.subprocess, "run",
                        lambda argv, **kw: seen.append(argv) or P())
    [resp] = rpc([
        dict(jsonrpc="2.0",
             id=3,
             method="tools/call",
             params=dict(name="server_status", arguments=dict(hosts="beta")))
    ])
    assert seen[0][-2:] == ["status", "beta"]
    res = resp["result"]
    assert res["isError"] is False and "[exit 1]" in res["content"][0]["text"]
    [bad] = rpc([dict(jsonrpc="2.0", id=4, method="nope")])
    assert bad["error"]["code"] == -32601


def test_ssh_config_hosts(tmp_path):
    (tmp_path / "extra").write_text("Host sim-9\n  HostName 10.1.1.9\n")
    cfg = tmp_path / "config"
    cfg.write_text(f"""
Host *
  ServerAliveInterval 30
Host gpu-1 g1
  HostName gpu-1.lab
  User me
Host github.com
  User git
Host !bad *.lab
Include {tmp_path}/extra
""")
    assert install.ssh_hosts(cfg) == [("gpu-1", "gpu-1.lab"),
                                      ("g1", "gpu-1.lab"),
                                      ("sim-9", "10.1.1.9")]
    servers = install.servers_from_ssh({"gpu-1", "sim-9"}, cfg)
    assert [s["name"] for s in servers] == ["local", "gpu-1", "sim-9"]
    assert servers[1] == dict(name="gpu-1", host="gpu-1", aliases=["gpu-1.lab"])


def test_init_from_ssh_config(env, tmp_path, capsys):
    del env  # isolates config and cache
    cfg = tmp_path / "sshcfg"
    cfg.write_text("Host box\n  HostName box.lab\n")
    assert cli.cmd_init(["--from-ssh-config", str(cfg)]) == 0
    written = json.loads((tmp_path / "conf" / "servers.json").read_text())
    assert [s["name"] for s in written["servers"]] == ["local", "box"]
    assert "1 hosts" in capsys.readouterr().out


def test_collector_install_systemd_replaces_cron(tmp_path, monkeypatch):
    calls, cron = [], ["0 * * * * backup.sh\n* * * * * serverclaim --collect\n"]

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
    assert "OnCalendar=*-*-* *:*:00" in (
        tmp_path / "serverclaim-collect.timer").read_text()
    assert "ExecStart=/bin/serverclaim --collect" in (
        tmp_path / "serverclaim-collect.service").read_text()
    assert cron[0] == "0 * * * * backup.sh\n"
    assert any("removed 1" in m for m in msgs)
    install.uninstall()
    assert not (tmp_path / "serverclaim-collect.timer").exists()


def test_desktop_notify(monkeypatch):
    sent = []

    class P:
        returncode = 0

    monkeypatch.setattr(shutil, "which", lambda x: "/bin/notify-send")
    monkeypatch.setattr(
        subprocess, "run", lambda argv, **kw: sent.append(
            (argv, kw["env"])) or P())
    rules = {"notify": {"desktop": True}}
    text = "[serverclaim] gpu-1: TRAIN \"x\" ended after 1h -> FAIL (boom)"
    notify = conftest.real_desktop_notify
    assert notify(rules, text, {"outcome": "FAIL"}) == "desktop rc=0"
    argv, _ = sent[0]
    assert argv[3] == "-i" and argv[4].endswith("icons/fail.svg")
    assert argv[6:] == [
        "critical", "serverclaim: gpu-1",
        "TRAIN \"x\" ended after 1h -> FAIL (boom)"
    ]
    assert notify({"notify": {"desktop": False}}, text) is None


@pytest.fixture(name="hosts")
def fixture_hosts(env):
    cfg = env.load()
    mon = monitor.Monitor(cfg)
    for n in mon.names:
        mon.results[n] = result(state_since=0)
    store.write_json(config.LATEST, dict(t=0, results=mon.results))
    return cfg, mon


def run_hook(command, mode="deny"):
    out = io.StringIO()
    hook.main(
        io.StringIO(
            json.dumps(dict(tool_name="Bash",
                            tool_input=dict(command=command)))), out, mode)
    return json.loads(out.getvalue()) if out.getvalue() else None


def test_hook_finds_ssh_launches_only(hosts):
    cfg, _ = hosts
    assert not hook.targets(cfg,
                            "ssh -o ConnectTimeout=5 me@beta.lab nvidia-smi")
    t = hook.targets(cfg, "ssh -p 22 me@beta.lab 'nohup python train.py &'")
    assert list(t) == ["beta"]
    assert list(hook.targets(
        cfg, "nohup python train.py > x.log 2>&1 &")) == ["alpha"]
    assert not hook.targets(cfg, "python -m pytest -q")


def test_hook_denies_other_sessions_claim(hosts, monkeypatch):
    _, mon = hosts
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "session-bbbb")
    claims.do_claim(mon, "beta", "theirs", "other", 12, True, False)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "session-aaaa")
    out = run_hook("ssh me@beta.lab 'SERVERCLAIM_NOTE=x nohup python t.py &'")
    hs = out["hookSpecificOutput"]
    assert hs["permissionDecision"] == "deny" and "claimed by" in hs[
        "permissionDecisionReason"]
    warn = run_hook("ssh me@beta.lab 'SERVERCLAIM_NOTE=x nohup python t.py &'",
                    "warn")["hookSpecificOutput"]
    assert "permissionDecision" not in warn and "claimed by" in warn[
        "additionalContext"]


def test_hook_reminds_to_claim_and_note(hosts):
    del hosts  # writes the cache the hook reads
    hs = run_hook("ssh me@beta.lab 'nohup python t.py &'")["hookSpecificOutput"]
    assert "permissionDecision" not in hs
    assert "serverclaim claim beta" in hs["additionalContext"]
    assert "SERVERCLAIM_NOTE" in hs["additionalContext"]


def test_hook_silent_for_own_claim_with_note(hosts):
    _, mon = hosts
    claims.do_claim(mon, "beta", "mine", "me", 12, True, False)
    assert run_hook(
        "ssh me@beta.lab 'SERVERCLAIM_NOTE=x nohup python t.py &'") is None


def test_fit_width_counts_wide_characters():
    text = "short\n" + "a" * 30 + "\n" + "가" * 20
    out = fmt.fit_width(text, 21).splitlines()
    assert out[0] == "short"
    assert out[1] == "a" * 20 + "…"
    assert fmt.display_width(out[2]) <= 21 and out[2].endswith("…")


def test_doctor_rows(env, monkeypatch, capsys):
    from serverclaim import doctor  # pylint: disable=import-outside-toplevel
    env.load()

    class P:

        def __init__(self, out, err=""):
            self.stdout, self.stderr = out, err

    def fake(host, *_):
        if host and "beta" in host:
            return P("", "ssh: connect to host beta.lab port 22: timed out")
        return P("@@OK\ngpu=2\npgrep\n")

    monkeypatch.setattr(probe, "run_script", fake)
    monkeypatch.setattr(doctor.install, "status", lambda: ["crontab: x"])
    assert doctor.main([]) == 1
    out = capsys.readouterr().out
    assert "FAIL  beta" in out and "BatchMode" in out
    assert "ok    alpha" in out and "2 GPU(s)" in out
    assert "cache" in out and "empty" in out
