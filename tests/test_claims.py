"""Claims, release, resolution and the wait queue."""
# pylint: disable=protected-access
import json
import os
import socket
import time

import pytest

import conftest
from serverclaim import cli


@pytest.fixture(name="mon")
def fixture_mon(env):
    m = cli.Monitor(env.load())
    for n in m.names:
        m.results[n] = conftest.result()
    return m


def as_session(monkeypatch, sid):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", sid)


def test_resolve_names_numbers_hosts_and_lists(env):
    cfg = env.load()
    assert cli.resolve(cfg, ["50"]) == ["gpu 50"]  # not "box (5090)"
    assert cli.resolve(cfg, ["5090"]) == ["box (5090)"]
    assert cli.resolve(cfg, ["me@10.0.0.50"]) == ["gpu 50"]
    assert cli.resolve(cfg, ["10.0.0.50"]) == ["gpu 50"]
    assert cli.resolve(cfg, ["a,b"]) == ["alpha", "beta"]
    with pytest.raises(SystemExit) as e:
        cli.resolve_each(cfg, "nosuch")
    assert e.value.code == cli.EXIT_NAME


def test_own_claim_renews_other_session_is_refused(mon, monkeypatch):
    code, msgs = cli.do_claim(mon, "alpha", "first", "me", 12, True, False)
    assert code == 0 and msgs[0].startswith("claimed")
    code, msgs = cli.do_claim(mon, "alpha", "second", "me", 12, True, False)
    assert code == 0 and msgs[0].startswith("renewed")
    as_session(monkeypatch, "session-bbbb")
    code, msgs = cli.do_claim(mon, "alpha", "intruder", "other", 12, True,
                              False)
    assert code == cli.EXIT_CLAIMED and "another session" in msgs[0]
    # note no longer gets around it
    code, _ = cli.do_claim(mon,
                           "alpha",
                           "note",
                           "other",
                           12,
                           True,
                           False,
                           grace=0,
                           allow_busy=True)
    assert code == cli.EXIT_CLAIMED
    assert json.loads(
        cli.CLAIMS.read_text(encoding="utf-8"))["alpha"]["note"] == "second"


def test_busy_host_refused_unless_note(mon):
    mon.results["beta"] = conftest.result(
        "TRAIN", [dict(kind="TRAIN", what="x", pid=1, since=10)])
    code, _ = cli.do_claim(mon, "beta", "try", "me", 12, True, False)
    assert code == cli.EXIT_BUSY
    code, _ = cli.do_claim(mon,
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
        cli.CLAIMS.read_text(encoding="utf-8"))["beta"]["seen_busy"] is True


def test_multi_claim_is_all_or_nothing(mon, monkeypatch):
    as_session(monkeypatch, "session-bbbb")
    cli.do_claim(mon, "beta", "held", "other", 12, True, False)
    as_session(monkeypatch, "session-aaaa")
    code, msgs = cli.do_claim(mon, ["alpha", "beta"], "both", "me", 12, True,
                              False)
    assert code == cli.EXIT_CLAIMED and "nothing claimed" in msgs[-1]
    assert "alpha" not in json.loads(cli.CLAIMS.read_text(encoding="utf-8"))
    code, _ = cli.do_claim(mon, ["alpha", "gpu 50"], "both", "me", 12, True,
                           False)
    assert code == 0 and {"alpha", "gpu 50"} <= set(
        json.loads(cli.CLAIMS.read_text(encoding="utf-8")))


def test_release_only_own_and_explains_auto_release(mon, monkeypatch):
    cli.do_claim(mon, "alpha", "mine", "me", 12, True, False)
    as_session(monkeypatch, "session-bbbb")
    code, _, msg = cli.do_release("alpha", force=False)
    assert code == cli.EXIT_CLAIMED
    as_session(monkeypatch, "session-aaaa")
    code, c, msg = cli.do_release("alpha", force=False)
    assert code == 0 and c["note"] == "mine"
    code, c, msg = cli.do_release("alpha", force=False)
    assert c is None and "already released" in msg


def test_team_owner_includes_user(env, monkeypatch, tmp_path):
    env.load(mode="team", team={"cache_dir": str(tmp_path / "shared")})
    monkeypatch.setenv("USER", "alice")
    assert cli.session_owner().startswith(
        "alice@") and cli.session_owner().endswith(":session-aaaa")
    assert cli.default_by() == "alice/claude-session-"


def test_unused_claim_released_after_grace(mon, monkeypatch):
    cli.do_claim(mon, "alpha", "never launched", "me", 12, True, False, grace=1)
    claims = json.loads(cli.CLAIMS.read_text(encoding="utf-8"))
    claims["alpha"]["start_by"] = time.time() - 1
    cli.write_json(cli.CLAIMS, claims)
    events = mon._update_claims({})
    assert [e["new"] for e in events] == ["unused"]
    assert "alpha" not in json.loads(cli.CLAIMS.read_text(encoding="utf-8"))
    sent = []
    monkeypatch.setattr(cli,
                        "run_hook",
                        lambda rules, text, e=None: sent.append(text) or "ok")
    mon._notify(events)
    assert sent and "no job was ever seen" in sent[0]


def test_old_claim_with_notify_key_still_works(mon):
    cli.do_claim(mon, "alpha", "mine", "me", 12, True, False)
    claims = json.loads(cli.CLAIMS.read_text(encoding="utf-8"))
    claims["alpha"]["notify"] = "some-peer"  # written by older versions
    cli.write_json(cli.CLAIMS, claims)
    mon.reload()
    code, msgs = cli.do_claim(mon, "alpha", "again", "me", 12, True, False)
    assert code == 0 and msgs[0].startswith("renewed")
    assert "notify" not in json.loads(
        cli.CLAIMS.read_text(encoding="utf-8"))["alpha"]
    assert cli.do_release("alpha", force=False)[0] == 0


def test_waiters_go_before_pick(mon):
    cli.write_json(
        cli.WAITERS, {
            "w":
                dict(kind="sim",
                     t=time.time(),
                     by="x",
                     note="n",
                     host=socket.gethostname(),
                     pid=os.getpid())
        })
    order, _ = cli.rank_servers(mon, "sim")
    assert order == ["alpha", "beta"]
    with cli.file_lock(cli.CLAIMS_LOCK):
        assert len(cli.live_waiters()) == 1
    cli.write_json(
        cli.WAITERS, {
            "w":
                dict(kind="sim",
                     t=time.time(),
                     by="x",
                     note="n",
                     host=socket.gethostname(),
                     pid=999999999)
        })
    with cli.file_lock(cli.CLAIMS_LOCK):
        assert cli.live_waiters() == {}  # dead process dropped


def test_dashboard_claim_is_held_by_hand(mon, monkeypatch, capsys):
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    code, _ = cli.do_claim(mon,
                           "beta",
                           "manual (dashboard)",
                           "me",
                           12,
                           False,
                           False,
                           grace=0,
                           human=True)
    assert code == 0 and cli.is_human(
        json.loads(cli.CLAIMS.read_text(encoding="utf-8"))["beta"])
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "session-cccc")
    code, msgs = cli.do_claim(mon, "beta", "try", "x", 12, True, False)
    assert code == cli.EXIT_CLAIMED and "held by hand" in msgs[0]
    assert "ask the user" in msgs[0]
    mon.claims = json.loads(cli.CLAIMS.read_text(encoding="utf-8"))
    mon.last_check = time.time()
    cli.write_json(cli.LATEST, dict(t=mon.last_check, results=mon.results))

    class A:
        server = "beta"

    assert cli.cmd_status(mon, mon.cfg, A) == cli.EXIT_CLAIMED
    word, reason, text = capsys.readouterr().out.strip().split("\t")
    assert (word, reason) == ("RESERVED", "CLAIMED") and "ask the user" in text
    assert cli.claim_text(
        mon.claims["beta"]).startswith("CLAIMED by me by hand")


def test_legacy_dashboard_claim_counts_as_human():
    assert cli.is_human({"note": "manual (dashboard)", "by": "me"})
    assert not cli.is_human({"note": "ranker", "by": "claude-1"})
