"""Claims, release, resolution and the wait queue."""
# pylint: disable=protected-access
import json
import os
import socket
import time

import pytest

import conftest
from serverclaim import claims
from serverclaim import cli
from serverclaim import config
from serverclaim import monitor
from serverclaim import notify
from serverclaim import output
from serverclaim import store


@pytest.fixture(name="mon")
def fixture_mon(env):
    m = monitor.Monitor(env.load())
    for n in m.names:
        m.results[n] = conftest.result()
    return m


def as_session(monkeypatch, sid):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", sid)


def test_resolve_names_numbers_hosts_and_lists(env):
    cfg = env.load()
    assert claims.resolve(cfg, ["50"]) == ["gpu 50"]  # not "box (5090)"
    assert claims.resolve(cfg, ["5090"]) == ["box (5090)"]
    assert claims.resolve(cfg, ["me@10.0.0.50"]) == ["gpu 50"]
    assert claims.resolve(cfg, ["10.0.0.50"]) == ["gpu 50"]
    assert claims.resolve(cfg, ["a,b"]) == ["alpha", "beta"]
    with pytest.raises(SystemExit) as e:
        claims.resolve_each(cfg, "nosuch")
    assert e.value.code == config.EXIT_NAME


def test_own_claim_renews_other_session_is_refused(mon, monkeypatch):
    code, msgs = claims.do_claim(mon, "alpha", "first", "me", 12, True, False)
    assert code == 0 and msgs[0].startswith("claimed")
    code, msgs = claims.do_claim(mon, "alpha", "second", "me", 12, True, False)
    assert code == 0 and msgs[0].startswith("renewed")
    as_session(monkeypatch, "session-bbbb")
    code, msgs = claims.do_claim(mon, "alpha", "intruder", "other", 12, True,
                                 False)
    assert code == config.EXIT_CLAIMED and "another session" in msgs[0]
    # note no longer gets around it
    code, _ = claims.do_claim(mon,
                              "alpha",
                              "note",
                              "other",
                              12,
                              True,
                              False,
                              grace=0,
                              allow_busy=True)
    assert code == config.EXIT_CLAIMED
    assert json.loads(
        config.CLAIMS.read_text(encoding="utf-8"))["alpha"]["note"] == "second"


def test_busy_host_refused_unless_note(mon):
    mon.results["beta"] = conftest.result(
        "TRAIN", [dict(kind="TRAIN", what="x", pid=1, since=10)])
    code, _ = claims.do_claim(mon, "beta", "try", "me", 12, True, False)
    assert code == config.EXIT_BUSY
    code, _ = claims.do_claim(mon,
                              "beta",
                              "summary",
                              "me",
                              12,
                              True,
                              False,
                              grace=0,
                              allow_busy=True)
    assert code == 0
    assert json.loads(
        config.CLAIMS.read_text(encoding="utf-8"))["beta"]["seen_busy"] is True


def test_multi_claim_is_all_or_nothing(mon, monkeypatch):
    as_session(monkeypatch, "session-bbbb")
    claims.do_claim(mon, "beta", "held", "other", 12, True, False)
    as_session(monkeypatch, "session-aaaa")
    code, msgs = claims.do_claim(mon, ["alpha", "beta"], "both", "me", 12, True,
                                 False)
    assert code == config.EXIT_CLAIMED and "nothing claimed" in msgs[-1]
    assert "alpha" not in json.loads(config.CLAIMS.read_text(encoding="utf-8"))
    code, _ = claims.do_claim(mon, ["alpha", "gpu 50"], "both", "me", 12, True,
                              False)
    assert code == 0 and {"alpha", "gpu 50"} <= set(
        json.loads(config.CLAIMS.read_text(encoding="utf-8")))


def test_release_only_own_and_explains_auto_release(mon, monkeypatch):
    claims.do_claim(mon, "alpha", "mine", "me", 12, True, False)
    as_session(monkeypatch, "session-bbbb")
    code, _, msg = claims.do_release("alpha", force=False)
    assert code == config.EXIT_CLAIMED
    as_session(monkeypatch, "session-aaaa")
    code, c, msg = claims.do_release("alpha", force=False)
    assert code == 0 and c["note"] == "mine"
    code, c, msg = claims.do_release("alpha", force=False)
    assert c is None and "already released" in msg


def test_team_owner_includes_user(env, monkeypatch, tmp_path):
    env.load(mode="team", team={"cache_dir": str(tmp_path / "shared")})
    monkeypatch.setenv("USER", "alice")
    assert claims.session_owner().startswith(
        "alice@") and claims.session_owner().endswith(":session-aaaa")
    assert claims.default_by() == "alice/claude-session-"


def test_unused_claim_released_after_grace(mon, monkeypatch):
    claims.do_claim(mon,
                    "alpha",
                    "never launched",
                    "me",
                    12,
                    True,
                    False,
                    grace=1)
    stored = json.loads(config.CLAIMS.read_text(encoding="utf-8"))
    stored["alpha"]["start_by"] = time.time() - 1
    store.write_json(config.CLAIMS, stored)
    events = mon._update_claims({})
    assert [e["new"] for e in events] == ["unused"]
    assert "alpha" not in json.loads(config.CLAIMS.read_text(encoding="utf-8"))
    sent = []
    monkeypatch.setattr(notify,
                        "run_hook",
                        lambda rules, text, e=None: sent.append(text) or "ok")
    mon._notify(events)
    assert sent and "no job was ever seen" in sent[0]


def test_old_claim_with_notify_key_still_works(mon):
    claims.do_claim(mon, "alpha", "mine", "me", 12, True, False)
    stored = json.loads(config.CLAIMS.read_text(encoding="utf-8"))
    stored["alpha"]["notify"] = "some-peer"  # written by older versions
    store.write_json(config.CLAIMS, stored)
    mon.reload()
    code, msgs = claims.do_claim(mon, "alpha", "again", "me", 12, True, False)
    assert code == 0 and msgs[0].startswith("renewed")
    assert "notify" not in json.loads(
        config.CLAIMS.read_text(encoding="utf-8"))["alpha"]
    assert claims.do_release("alpha", force=False)[0] == 0


def test_waiters_go_before_pick(mon):
    store.write_json(
        config.WAITERS, {
            "w":
                dict(kind="sim",
                     t=time.time(),
                     by="x",
                     note="n",
                     host=socket.gethostname(),
                     pid=os.getpid())
        })
    order, _ = claims.rank_servers(mon, "sim")
    assert order == ["alpha", "beta"]
    with store.file_lock(config.CLAIMS_LOCK):
        assert len(claims.live_waiters()) == 1
    store.write_json(
        config.WAITERS, {
            "w":
                dict(kind="sim",
                     t=time.time(),
                     by="x",
                     note="n",
                     host=socket.gethostname(),
                     pid=999999999)
        })
    with store.file_lock(config.CLAIMS_LOCK):
        assert claims.live_waiters() == {}  # dead process dropped


def test_dashboard_claim_is_held_by_hand(mon, monkeypatch, capsys):
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    code, _ = claims.do_claim(mon,
                              "beta",
                              "manual (dashboard)",
                              "me",
                              12,
                              False,
                              False,
                              grace=0,
                              human=True)
    assert code == 0 and output.is_human(
        json.loads(config.CLAIMS.read_text(encoding="utf-8"))["beta"])
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "session-cccc")
    code, msgs = claims.do_claim(mon, "beta", "try", "x", 12, True, False)
    assert code == config.EXIT_CLAIMED and "held by hand" in msgs[0]
    assert "ask the user" in msgs[0]
    mon.claims = json.loads(config.CLAIMS.read_text(encoding="utf-8"))
    mon.last_check = time.time()
    store.write_json(config.LATEST, dict(t=mon.last_check, results=mon.results))

    class A:
        server = "beta"

    assert cli.cmd_status(mon, mon.cfg, A) == config.EXIT_CLAIMED
    word, reason, text = capsys.readouterr().out.strip().split("\t")
    assert (word, reason) == ("RESERVED", "CLAIMED") and "ask the user" in text
    assert output.claim_text(
        mon.claims["beta"]).startswith("CLAIMED by me by hand")


def test_legacy_dashboard_claim_counts_as_human():
    assert output.is_human({"note": "manual (dashboard)", "by": "me"})
    assert not output.is_human({"note": "ranker", "by": "claude-1"})
