"""Shared fixtures: an isolated config/cache and fake probe output."""
import json
import time

import pytest

from serverclaim import config
from serverclaim import notify

real_desktop_notify = notify.desktop_notify


@pytest.fixture(autouse=True)
def no_desktop_notifications(monkeypatch):
    """Keeps tests from popping real notify-send notifications."""
    sent = []
    monkeypatch.setattr(notify,
                        "desktop_notify",
                        lambda rules, text, event=None: sent.append(text))
    return sent


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Isolated config and cache.

    Yields:
        An Env whose load() writes servers.json / rules.json and loads them.
    """
    conf = tmp_path / "conf"
    conf.mkdir()
    monkeypatch.setenv("SERVERCLAIM_CONFIG", str(conf / "servers.json"))
    monkeypatch.delenv("SERVERCLAIM_CACHE", raising=False)
    for k in ("SERVERMON_CONFIG", "SERVERMON_CACHE", "SERVERMON_OWNER",
              "SERVERMON_BY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(config, "CONF_DIR", conf)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "session-aaaa")
    for k in ("SERVERCLAIM_OWNER", "SERVERCLAIM_BY", "TMUX"):
        monkeypatch.delenv(k, raising=False)
    config.use_cache(tmp_path / "cache")
    config.TEAM = None

    class Env:
        """Writes test configs and loads them through config.load_cfg."""
        path = tmp_path

        def load(self, servers=None, rules=None, **top):
            servers = servers or [
                dict(name="alpha",
                     host=None,
                     aliases=["a"],
                     sim_rank=1,
                     train_rank=1),
                dict(name="beta",
                     host="me@beta.lab",
                     aliases=["b"],
                     sim_rank=2,
                     train_rank=2),
                dict(name="gpu 50",
                     host="me@10.0.0.50",
                     aliases=["s50"],
                     train_rank=3),
                dict(name="box (5090)", host="me@10.0.0.9", aliases=["local"])
            ]
            (conf / "servers.json").write_text(json.dumps(
                dict(servers=servers, **top)),
                                               encoding="utf-8")
            if rules is not None:
                (conf / "rules.json").write_text(json.dumps(rules),
                                                 encoding="utf-8")
            return config.load_cfg()

    yield Env()
    config.TEAM = None


def probe_raw(procs=(),
              envs=(),
              logs=(),
              noted=(),
              cput=(),
              uid=1000,
              user="me",
              gpus=(),
              gpuprocs=(),
              disks=(("/home", 900, 400),),
              load=1.0,
              ncpu=8):
    """Returns text in the shape the remote PROBE script prints.

    Args:
        procs: (pid, ppid, uid, user, etimes, pcpu, args) tuples.
        envs: (pid, note, world) tuples.
        noted: (pid, note) tuples: processes with SERVERCLAIM_NOTE set.
        cput: (pid, cpu seconds) tuples: cumulative CPU time.
        logs: (pid, age, cap, path, cid, hb, ev, last) tuples.
        uid: Probing user's uid.
        user: Probing user's name.
        gpus: (idx, uuid, util, used, total) tuples.
        gpuprocs: (pid, used, uuid) tuples.
        disks: (mount, size, avail) tuples.
        load: 1-minute load average.
        ncpu: CPU count.
    """
    out = [
        f"@@UID\n{uid}\n{user}", f"@@LOAD\n{load}\n{ncpu}", "@@MEM\n16000 8000",
        "@@DISK"
    ]
    out += [f"{m} {s}G {a}G" for m, s, a in disks]
    out += ["@@GPU"] + [", ".join(map(str, g)) for g in gpus]
    out += ["@@GPUPROC"] + [", ".join(map(str, g)) for g in gpuprocs]
    out += ["@@PS"] + [" ".join(map(str, p)) for p in procs]
    out += ["@@CPUT"] + [f"{a} {b}" for a, b in cput]
    out += ["@@NOTED"] + ["\t".join(map(str, n)) for n in noted]
    out += ["@@ENV"] + ["\t".join(map(str, e)) for e in envs]
    out += ["@@LOGS"] + [
        "\t".join("" if x is None else str(x) for x in l) for l in logs
    ]
    return "\n".join(out) + "\n"


def result(status="IDLE", acts=(), **kw):
    """Returns a probe result shaped like analyze() output."""
    r = dict(status=status,
             acts=list(acts),
             me="me",
             load=0.5,
             ncpu=8,
             mem_total=16000,
             mem_avail=8000,
             disks=[],
             gpus=[],
             busy_gpus=0,
             my_gpu_mem=0,
             other_gpu_mem=0,
             stale=[],
             zombies=0,
             gpu_procs=[],
             top=[],
             checked=time.time())
    r.update(kw)
    return r
