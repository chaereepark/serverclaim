"""Settings, paths, constants and loading servers.json / rules.json."""
import json
import os
import pathlib
import sys

# pylint: enable=line-too-long

HERE = pathlib.Path(__file__).resolve().parent


def setting(name, default=None):
    """SERVERCLAIM_<name>, else the pre-rename SERVERMON_<name>."""
    return (os.environ.get(f"SERVERCLAIM_{name}") or
            os.environ.get(f"SERVERMON_{name}") or default)


def _dir(base, name="serverclaim", old="servermon"):
    """base/serverclaim, or base/servermon if only that one exists."""
    new, legacy = pathlib.Path(base) / name, pathlib.Path(base) / old
    return legacy if legacy.exists() and not new.exists() else new


CONF_DIR = _dir(
    os.environ.get("XDG_CONFIG_HOME") or pathlib.Path.home() / ".config")
DEFAULT_RULES = HERE / "rules.default.json"
MODES = ("personal", "team")
# Cache files; use_cache() rebinds them (team mode: a shared directory).
CACHE = STATE = HISTORY = EVENTS = LATEST = CLAIMS = WAITERS = pathlib.Path()
COLLECT_LOCK = CLAIMS_LOCK = pathlib.Path()


def use_cache(path):
    """Points every cache file at `path`.

    Args:
        path: ~/.cache/serverclaim (personal) or the shared team directory.
    """
    global CACHE, STATE, HISTORY, EVENTS, LATEST, CLAIMS, WAITERS
    global COLLECT_LOCK, CLAIMS_LOCK
    CACHE = pathlib.Path(path).expanduser()
    STATE = CACHE / "state.json"
    HISTORY = CACHE / "history.jsonl"
    EVENTS = CACHE / "events.jsonl"
    LATEST = CACHE / "latest.json"
    CLAIMS = CACHE / "claims.json"
    WAITERS = CACHE / "waiters.json"
    COLLECT_LOCK = CACHE / "collect.lock"
    CLAIMS_LOCK = CACHE / "claims.lock"


use_cache(setting("CACHE") or _dir(pathlib.Path.home() / ".cache"))
HISTORY_KEEP_SEC = 12 * 3600
EVENTS_KEEP = 500
# job kinds, most important first; the first one present is the status
KINDS = ("TRAIN", "EVAL", "SIM", "DATA", "JOB", "BUILD")
# SIM+TRAIN: no longer produced, still in old caches and history
BUSY = KINDS + ("SIM+TRAIN",)
# kinds whose progress is "k/N" from stdout
STEP_KINDS = ("TRAIN", "EVAL", "DATA")
# watch exit codes
EXIT_OK, EXIT_TIMEOUT, EXIT_FAIL, EXIT_UNKNOWN, EXIT_STALL = 0, 1, 2, 3, 4
# claim / note / release / status exit codes
EXIT_BUSY, EXIT_CLAIMED, EXIT_NAME = 1, 2, 3


# ---------- config ----------
def find_config(explicit=None):
    for p in (explicit, setting("CONFIG"), CONF_DIR / "servers.json"):
        if p and pathlib.Path(p).expanduser().exists():
            return pathlib.Path(p).expanduser()
    return CONF_DIR / "servers.json"


def merge_rules(base, over):
    out = dict(base)
    for k, v in over.items():
        out[k] = merge_rules(out[k], v) if isinstance(v, dict) and isinstance(
            out.get(k), dict) else v
    return out


# Set by load_cfg in team mode: {"users": [...] or "*", "cache_dir": ...}.
TEAM = None


def first_run_text(p):
    """What to do when there is no servers.json yet."""
    ssh = pathlib.Path.home() / ".ssh" / "config"
    lines = [f"no servers configured yet ({p} not found). To start:"]
    if ssh.exists():
        lines.append("  serverclaim init --from-ssh-config   # hosts from"
                     f" {ssh}; --hosts a,b to pick some")
    lines += [
        "  serverclaim init                     # example file to edit by hand",
        "  serverclaim doctor                   # then check ssh and the"
        " collector", "  serverclaim collector install        # probe every"
        " minute"
    ]
    return "\n".join(lines)


def load_cfg(path=None):
    """Loads servers.json and the merged rules; applies the mode.

    Args:
        path: Explicit config path (--config), else the lookup order.

    Returns:
        The config dict with "mode", "rules" and "_path" filled in.

    Raises:
        SystemExit: Missing config, unknown mode, or team mode without
            team.cache_dir.
    """
    global TEAM
    p = find_config(path)
    if not p.exists():
        sys.exit(first_run_text(p))
    cfg = json.loads(p.read_text(encoding="utf-8"))
    rules = json.loads(DEFAULT_RULES.read_text(encoding="utf-8"))
    for rp in (p.parent / "rules.json", CONF_DIR / "rules.json"):
        if rp.exists():
            rules = merge_rules(rules,
                                json.loads(rp.read_text(encoding="utf-8")))
            break
    # legacy keys in servers.json
    d = rules["detect"]
    d["train"] = list(d["train"]) + cfg.get("extra_train_patterns", [])
    d["sim"] = list(d["sim"]) + cfg.get("extra_sim_patterns", [])
    if "stale_hours" in cfg:
        rules["stale_hours"] = cfg["stale_hours"]
    rules["stale_ignore"] = list(rules.get("stale_ignore", [])) + cfg.get(
        "stale_ignore", [])
    mode = cfg.get("mode", "personal")
    if mode not in MODES:
        sys.exit(f"{p}: mode must be one of {', '.join(MODES)}, not {mode!r}")
    TEAM = None
    if mode == "team":
        team = cfg.get("team") or {}
        if not team.get("cache_dir"):
            sys.exit(f"{p}: team mode needs team.cache_dir, a directory every"
                     " member can read and write")
        TEAM = dict(users=team.get("users", "*"), cache_dir=team["cache_dir"])
        if not setting("CACHE"):
            use_cache(team["cache_dir"])
    cfg["mode"] = mode
    cfg["rules"] = rules
    cfg["_path"] = str(p)
    return cfg
