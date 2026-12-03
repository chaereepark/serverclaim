"""Config loading, rule merging, modes and the probe script."""
import json
import pathlib

import pytest

from serverclaim import cli
from serverclaim import config
from serverclaim import probe


def test_rx_scopes_inline_flags_when_joining():
    r = probe.rx(["EVENT FAIL", "(?i)\\btraining complete\\b"])
    assert r.search("Training Complete!")
    assert r.search("EVENT FAIL x")
    assert not r.search(
        "event fail")  # the flag applies only to its own alternative


def test_rx_empty_list_matches_nothing():
    assert not probe.rx([]).search("anything")


def test_merge_rules_merges_dicts_and_replaces_lists():
    base = {
        "detect": {
            "sim": ["a"],
            "runner": "r"
        },
        "stall_minutes": {
            "SIM": 10,
            "TRAIN": 30
        }
    }
    out = config.merge_rules(base, {
        "detect": {
            "sim": ["b"]
        },
        "stall_minutes": {
            "SIM": 5
        }
    })
    assert out["detect"] == {"sim": ["b"], "runner": "r"}
    assert out["stall_minutes"] == {"SIM": 5, "TRAIN": 30}


def test_defaults_are_generic(env):
    cfg = env.load()
    d = cfg["rules"]["detect"]
    assert cfg["mode"] == "personal" and config.TEAM is None
    assert d["sim_count_root"] is False
    assert d["sim_heartbeat"] == ""
    assert not any("frontier_driver" in p for p in d["train"])


def test_user_rules_override_defaults(env):
    cfg = env.load(rules={
        "detect": {
            "sim_count_root": True
        },
        "stall_minutes": {
            "SIM": 3
        }
    })
    assert cfg["rules"]["detect"]["sim_count_root"] is True
    assert cfg["rules"]["stall_minutes"]["SIM"] == 3
    assert cfg["rules"]["stall_minutes"]["TRAIN"] == 30


def test_legacy_keys_extend_instead_of_wiping(env):
    cfg = env.load(rules={"stale_ignore": ["recorder"]},
                   stale_ignore=[],
                   extra_train_patterns=["my_job\\.py"])
    assert cfg["rules"]["stale_ignore"] == ["recorder"]
    assert "my_job\\.py" in cfg["rules"]["detect"]["train"]


def test_team_mode_uses_shared_cache(env, tmp_path):
    shared = tmp_path / "shared"
    cfg = env.load(mode="team",
                   team={
                       "cache_dir": str(shared),
                       "users": ["alice", "bob"]
                   })
    assert cfg["mode"] == "team"
    assert config.TEAM["users"] == ["alice", "bob"]
    assert config.CLAIMS == shared / "claims.json"


def test_team_mode_requires_cache_dir(env):
    with pytest.raises(SystemExit):
        env.load(mode="team", team={})


def test_unknown_mode_rejected(env):
    with pytest.raises(SystemExit):
        env.load(mode="cluster")


def test_probe_script_personal_vs_team(env, tmp_path):
    cfg = env.load(
        rules={
            "disk_paths": ["$HOME", "/data", "bad;rm -rf /"],
            "detect": {
                "sim_heartbeat": "/tmp/x_*.log"
            }
        })
    s = probe.probe_script(cfg["rules"])
    assert 'pgrep -u "$(id -u)" -f' in s
    assert 'df -P -BG "$HOME" "/data" 2>' in s and "rm -rf" not in s
    assert "/proc/$p/root/tmp/x_*.log" in s
    env.load(mode="team", team={"cache_dir": str(tmp_path / "s")})
    assert "pgrep  -f" in probe.probe_script(cfg["rules"])


def test_heartbeat_with_shell_chars_is_dropped(env):
    cfg = env.load(rules={"detect": {"sim_heartbeat": "/tmp/$(reboot).log"}})
    assert "reboot" not in probe.probe_script(cfg["rules"])


@pytest.mark.usefixtures("env")
def test_init_and_mode_commands(tmp_path, capsys):
    dst = tmp_path / "conf" / "servers.json"
    assert cli.cmd_init([]) == 0
    cfg = json.loads(dst.read_text(encoding="utf-8"))
    assert cfg["mode"] == "personal" and "team" not in cfg
    with pytest.raises(SystemExit):
        cli.cmd_init([])  # refuses to overwrite
    with pytest.raises(SystemExit):
        cli.cmd_mode(["team"])  # team needs a shared dir
    assert cli.cmd_mode([
        "team", "--cache-dir",
        str(tmp_path / "shared"), "--users", "alice,bob"
    ]) == 0
    cfg = json.loads(dst.read_text(encoding="utf-8"))
    assert cfg["mode"] == "team" and cfg["team"]["users"] == ["alice", "bob"]
    assert cli.cmd_mode(["personal"]) == 0
    assert json.loads(dst.read_text(encoding="utf-8"))["mode"] == "personal"
    capsys.readouterr()
    cli.cmd_mode([])
    assert capsys.readouterr().out.startswith("personal")


def test_first_run_points_to_init(env, tmp_path, monkeypatch):
    del env  # isolates config and cache
    monkeypatch.setenv("SERVERCLAIM_CONFIG", str(tmp_path / "missing.json"))
    monkeypatch.setattr(pathlib.Path, "home", lambda: tmp_path)
    (tmp_path / ".ssh").mkdir()
    (tmp_path / ".ssh" / "config").write_text("Host box\n")
    with pytest.raises(SystemExit) as e:
        config.load_cfg()
    assert "init --from-ssh-config" in str(e.value)
    assert "doctor" in str(e.value)
