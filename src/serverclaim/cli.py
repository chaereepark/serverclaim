#!/usr/bin/env python3
"""serverclaim command line: collector, CLI commands and claims.

Every reader uses the cache written by `serverclaim --collect` (cron); USAGE
below is the --help text.
"""
import argparse
from concurrent import futures
import contextlib
import fcntl
import getpass
import json
import os
import pathlib
import re
import shlex
import shutil
import socket
import statistics
import subprocess
import sys
import time
import unicodedata

# pylint: disable=line-too-long
USAGE = """Server usage monitor: which server is running a sim / training / build, and which is idle.

  serverclaim                         dashboard (Textual)
  serverclaim --brief [gpu-1 sim-2 ...] one line per server (reuses a <90 s old snapshot)
  serverclaim --once                  same, always probing now
  serverclaim --json                  snapshot as JSON
  serverclaim --collect               record one check (cron; the only periodic prober)
  serverclaim pick sim|train [--claim NOTE]  best free server (optionally claim it)
  serverclaim wait sim|train --claim NOTE    block until a server frees up, then claim it
  serverclaim claim SERVER[,SERVER] NOTE [--hours H] [--grace MIN] [--keep] [--force]
  serverclaim note SERVER NOTE        memo for a job already running (shown as its "what")
  serverclaim watch SERVER            block until the job there ends (or stalls); exit code = outcome
  serverclaim status SERVER[,SERVER]  IDLE / MINE (0), BUSY <kind|GPU-FULL> / DOWN (1), RESERVED <CLAIMED|QUEUED> (2)
  serverclaim log SERVER [PID] [-n N] tail the running (or last finished) job's log
  serverclaim release SERVER[,SERVER] [--force]
  serverclaim claims                  claims and the wait queue
  serverclaim code                    code/file versions per server, drift marked
  serverclaim stats [--hours H]       busy share per server
  serverclaim init [--mode personal|team]    create ~/.config/serverclaim/servers.json
  serverclaim mode [personal|team]    show or switch the mode
  serverclaim init --from-ssh-config [PATH] [--hosts a,b]   hosts from ~/.ssh/config
  serverclaim collector install|uninstall|status  probe every minute (systemd user timer, else cron)
  serverclaim doctor [--json]         check config, collector, cache and every host
  serverclaim mcp                     MCP server on stdio (claude mcp add serverclaim -- serverclaim mcp)
  serverclaim hook [deny|ask|warn]    Claude Code PreToolUse hook for Bash (reads JSON on stdin)

Servers: name, alias, a bare number ("50"), or the ssh host. Comma lists are all-or-nothing.
Exit codes  claim/note/release/status: 0 ok, 1 busy/down, 2 claimed by another session, 3 bad server name
            watch: 0 OK, 1 timeout, 2 FAIL, 3 ended (unknown), 4 STALL
--brief [--short] [--no-header] [--wrap], --tsv (fixed columns, first row = header), --json:
  {checked, claims{name:{by,owner,note,t,expires,seen_busy}}, waiters,
   results{name:{status, state_since, host, acts[{kind,what,note,cmd,pid,since,log,cid,out_age,
   progress{phase|k,n,frac,eta}, run_eta, batch{k,n}, batch_eta, stall}], last_end{outcome,why,log},
   gpus[{idx,util,used,total,users}], disks[{mount,size,avail}], code{diff[]}, stale[], load, ncpu, mem_avail}}}

Config: servers (hosts) in ~/.config/serverclaim/servers.json, rules in rules.default.json
overridden by ~/.config/serverclaim/rules.json.
"""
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

# pylint: disable=line-too-long
PROBE = r"""
echo @@UID; id -u; id -un
echo @@LOAD; cut -d' ' -f1 /proc/loadavg; nproc
echo @@MEM; free -m | awk '/^Mem:/{print $2, $7}'
echo @@DISK; df -P -BG __DISKS__ 2>/dev/null | awk 'NR>1{print $6, $2, $4}' | sort -u
echo @@GPU; nvidia-smi --query-gpu=index,uuid,utilization.gpu,memory.used,memory.total --format=csv,noheader,nounits 2>/dev/null
echo @@GPUPROC; nvidia-smi --query-compute-apps=pid,used_memory,gpu_uuid --format=csv,noheader,nounits 2>/dev/null
echo @@PS; ps -eo pid=,ppid=,uid=,user:20=,etimes=,pcpu=,args= --cols 400 2>/dev/null
echo @@CPUT; ps __PSWHO__ -o pid=,times= 2>/dev/null
# bash builtins below: forks cost ~20 ms each on a busy host, per process
envget() {  # pid, NAME... -> first value of any NAME, tabs dropped, 120 chars
  local l v
  { while IFS= read -r -d '' l; do
      for v in "${@:2}"; do
        [[ $l == "$v="* ]] && { l=${l#*=}; l=${l//$'\t'/}; printf '%s' "${l:0:120}"; return 0; }
      done
    done < "/proc/$1/environ"; } 2>/dev/null
}
echo @@NOTED
noted=""
for f in $(grep -lsaE '(SERVERCLAIM|SERVERMON)_NOTE=' /proc/[0-9]*/environ 2>/dev/null); do
  p=${f#/proc/}; p=${p%/environ}
  n=$(envget "$p" SERVERCLAIM_NOTE SERVERMON_NOTE)
  [ -n "$n" ] && printf '%s\t%s\n' "$p" "$n" && noted="$noted $p"
done
echo @@ENV
for p in $(pgrep __WHO__ -f __JOBS__); do
  [ -r /proc/$p/environ ] || continue
  n=""; w=""
  { while IFS= read -r -d '' l; do
      case $l in
        SERVERCLAIM_NOTE=*|SERVERMON_NOTE=*) [ -z "$n" ] && { n=${l#*=}; n=${n//$'\t'/}; n=${n:0:120}; } ;;
        WORLD=*) [ -z "$w" ] && { w=${l#*=}; w=${w//$'\t'/}; } ;;
      esac
    done < /proc/$p/environ; } 2>/dev/null
  [ -n "$n$w" ] && printf '%s\t%s\t%s\n' "$p" "$n" "$w"
done
echo @@LOGS
now=$(date +%s)
declare -A hbc
for p in $( { pgrep __WHO__ -f __LOGJOBS__; printf '%s\n' $noted; } | sort -un); do
  f=$(readlink /proc/$p/fd/1 2>/dev/null) || continue
  case "$f" in /*) ;; *) continue ;; esac
  r=/proc/$p/root$f
  [ -f "$r" ] || continue
  m=$(stat -c %Y "$r" 2>/dev/null) || continue
  cap=$(envget "$p" HARD_CAP_S)
  cid=""
  { while IFS= read -r l; do
      [[ $l =~ ([0-9a-f]{64}) ]] && { cid=${BASH_REMATCH[1]:0:12}; break; }
    done < /proc/$p/cgroup; } 2>/dev/null
  hb=""
  if [ -n "__HB__" ]; then
    # one glob per container (cid, "" = host): it can hold many files
    if [ -n "${hbc[x$cid]+set}" ]; then hb=${hbc[x$cid]}; else
      hf=$(ls -t /proc/$p/root__HB__ 2>/dev/null); hf=${hf%%$'\n'*}
      [ -n "$hf" ] && hb=$((now-$(stat -c %Y "$hf" 2>/dev/null || echo $now)))
      hbc[x$cid]=$hb
    fi
  fi
  t=$(tail -c 4000 "$r" 2>/dev/null | awk '{gsub(/[\r\t]/, "")} /EVENT /{ev=$0} /[^[:space:]]/{last=$0} END{printf "%s\t%s", substr(ev, 1, 240), substr(last, 1, 240)}')
  printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$p" "$((now-m))" "$cap" "$f" "$cid" "$hb" "${t%%$'\t'*}" "${t#*$'\t'}"
done
"""

# a file's version: git dir -> branch@sha(+N dirty), file -> md5 prefix; one
# line per glob match
CODE_FN = r"""
cv() {
  for f in $2; do
    [ -e "$f" ] || continue
    if git -C "$f" rev-parse --show-toplevel >/dev/null 2>&1 && [ -d "$f" ]; then
      v="$(git -C "$f" rev-parse --abbrev-ref HEAD 2>/dev/null)@$(git -C "$f" rev-parse --short=10 HEAD 2>/dev/null)"
      d=$(timeout 10 git -C "$f" status --porcelain -uno 2>/dev/null | wc -l)
      [ "$d" -gt 0 ] && v="$v+${d}dirty"
    elif [ -f "$f" ]; then
      v=$(md5sum < "$f" | cut -c1-12)
    else
      continue
    fi
    case "$f" in "$HOME"/*) f="~/${f#"$HOME"/}" ;; esac
    printf '%s\t%s\t%s\n' "$1" "$f" "$v"
  done
}
"""
# pylint: enable=line-too-long

ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]|\[\d+(;\d+)*m")
STEP_RE = re.compile(
    r"(?i)\b(?:epoch|ep|episode|iter(?:ation)?|step|run|batch|spec|job|item)\b"
    r"\D{0,4}(\d+)\s*/\s*(\d+)")
PYSCRIPT_RE = re.compile(r"^\S*python[\d.]*\s+(-u\s+)?\S+\.py\b")
DEFAULT_STALE_IGNORE = [
    "mcp", "claude", "codex", "jupyter", "ipykernel", "tensorboard",
    "http\\.server", "gnome", "ibus", "dbus", "snap/"
]

STYLE = {
    "IDLE": "bold green",
    "SIM": "bold cyan",
    "TRAIN": "bold magenta",
    "EVAL": "bold bright_magenta",
    "DATA": "bold dark_orange",
    "JOB": "bold blue",
    "SIM+TRAIN": "bold red",
    "BUILD": "bold yellow",
    "DOWN": "bold red",
    "?": "dim"
}


def fmt_dur(sec):
    if sec is None:
        return "-"
    sec = int(sec)
    d, r = divmod(sec, 86400)
    h, r = divmod(r, 3600)
    m = r // 60
    if d:
        return f"{d}d{h:02d}h"
    if h:
        return f"{h}h{m:02d}m"
    return f"{m}m"


def clean(s):
    return ANSI_RE.sub("", s or "").strip()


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


_RX = {}


def _scoped(x):
    # a leading global flag like (?i) is only legal at the start, so scope it
    # before joining
    m = re.match(r"\(\?([aiLmsux]+)\)", x)
    return f"(?{m.group(1)}:{x[m.end():]})" if m else f"(?:{x})"


def rx(pattern):
    if isinstance(pattern, list):
        pattern = "|".join(
            _scoped(x) for x in pattern) if pattern else r"(?!x)x"
    if pattern not in _RX:
        _RX[pattern] = re.compile(pattern)
    return _RX[pattern]


def probe_script(rules):
    """Returns the bash probe with patterns and paths filled in.

    Values pasted unquoted (heartbeat glob, disk paths) are dropped unless
    they are plain path characters.
    """
    d = rules["detect"]
    hb = d.get("sim_heartbeat") or ""
    if not re.fullmatch(r"[\w./*?\[\]-]*", hb):
        hb = ""  # pasted into the script unquoted (for globbing)
    disks = " ".join(f'"{x}"' for x in rules.get("disk_paths", ["$HOME"])
                     if re.fullmatch(r"[\w./$-]+", x)) or '"$HOME"'
    # Team mode: everyone's jobs (environ/logs only where readable).
    who = "" if TEAM else '-u "$(id -u)"'
    return (PROBE.replace("__JOBS__", shlex.quote(d["job_pgrep"])).replace(
        "__WHO__", who).replace("__PSWHO__", "-e" if TEAM else who).replace(
            "__LOGJOBS__",
            shlex.quote(d["log_pgrep"])).replace("__HB__", hb).replace(
                "__DISKS__", disks))


def display_width(s):
    """Terminal columns of s (CJK wide characters count as two)."""
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in s)


def fit_width(text, width):
    """Cuts each line to `width` terminal columns, marking cuts with "…"."""
    out = []
    for line in text.splitlines():
        if display_width(line) <= width:
            out.append(line)
            continue
        cut, w = [], 0
        for c in line:
            cw = display_width(c)
            if w + cw > width - 1:
                break
            cut.append(c)
            w += cw
        out.append("".join(cut) + "…")
    return "\n".join(out)


def run_script(host, script, timeout=25):
    """Runs a bash script locally (host None) or over ssh; rc not checked."""
    if host is None:
        cmd = ["bash", "-s"]
    else:
        cmd = [
            "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "-o",
            "ServerAliveInterval=5", host, "bash -s"
        ]
    return subprocess.run(cmd,
                          input=script,
                          capture_output=True,
                          text=True,
                          timeout=timeout,
                          check=False)


def run_probe(host, rules, timeout=25):
    p = run_script(host, probe_script(rules), timeout)
    if "@@PS" not in p.stdout:
        raise RuntimeError((p.stderr.strip().splitlines() or ["no output"])[-1])
    return p.stdout


# terminal escapes and control characters (tabs separate fields)
CTRL_RE = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b[@-_]|[\x00-\x08\x0b-\x1f\x7f]")


def parse(raw):
    """Splits probe output into sections.

    Notes, commands and log lines come from other processes (other users'
    in team mode), so escape sequences are dropped before display.
    """
    sec, out = None, {}
    for line in raw.splitlines():
        line = CTRL_RE.sub("", line)
        if line.startswith("@@"):
            sec = line[2:].strip()
            out[sec] = []
        elif sec and line.strip():
            out[sec].append(line)
    return out


def short_args(args, n=70):
    toks = args.split()
    # drop interpreter, keep script basename + a few args
    if toks and re.search(r"python[\d.]*$", toks[0]):
        toks = toks[1:]
        if toks and toks[0] == "-u":
            toks = toks[1:]
    if toks:
        toks[0] = os.path.basename(toks[0])
    s = " ".join(toks)
    return s if len(s) <= n else s[:n - 1] + "…"


def step_of(line):
    m = None
    for m in STEP_RE.finditer(clean(line)):
        pass
    if not m:
        return None
    k, n = int(m.group(1)), int(m.group(2))
    return (k, n) if 0 < n and k <= n else None


def sim_progress(log):
    """Returns the sim phase and progress from the last EVENT line, or None."""
    ev = clean(log.get("ev"))
    if not ev:
        return None
    toks = ev.split()
    phase = toks[1] if len(toks) > 1 else "?"
    if phase in ("FAIL", "WARN") and len(toks) > 2:
        phase = f"{phase} {toks[2]}"
    m = re.search(r"\belapsed=(\d+)", ev)
    elapsed = int(m.group(1)) if m else None
    cap = int(log["cap"]) if log.get("cap", "").isdigit() else None
    frac = min(1.0, elapsed / cap) if elapsed is not None and cap else None
    return dict(phase=phase, elapsed=elapsed, cap=cap, frac=frac)


def train_progress(log, since):
    last = clean(log.get("last"))
    kn = step_of(last)
    if not kn:
        return dict(line=last) if last else None
    k, n = kn
    eta = since * (n - k) / k if k else None
    return dict(k=k, n=n, frac=k / n, eta=eta, line=last)


def recent_cpu(procs, prev):
    """Sets p["cpu_recent"]: CPU % since a sample taken minutes earlier.

    ps's %cpu is a lifetime average, so a job that worked hard and then
    stopped would keep counting for hours. `prev` maps pid -> [etimes, cpu
    seconds]; a pid whose etimes did not grow was reused and is skipped.
    """
    for pid, (et0, t0) in (prev or {}).items():
        p = procs.get(int(pid))
        if not p or "cput" not in p or p["etimes"] <= et0:
            continue
        p["cpu_recent"] = 100.0 * max(0, p["cput"] - t0) / (p["etimes"] - et0)


def busy_cpu(p):
    """Recent CPU % when known, else ps's lifetime average."""
    return p["cpu_recent"] if "cpu_recent" in p else p["cpu"]


SHELL_RE = re.compile(r"^-?(\S*/)?(ba|z|fi|da)?sh$")


def _ancestors(procs, pid, depth=30):
    """Yields pid's ancestors, nearest first."""
    for _ in range(depth):
        pid = procs.get(pid, {}).get("ppid")
        if not pid or pid not in procs:
            return
        yield pid


def generic_jobs(procs,
                 noted,
                 gpu_jobs,
                 acts,
                 sims,
                 counted,
                 ignore_re,
                 g,
                 gpu_heavy=()):
    """Jobs found without a detect pattern, as kind "JOB" acts.

    Three sources, in order: the topmost process of a tree started with
    SERVERCLAIM_NOTE, any other GPU compute process (above gpu_train_min_mb),
    and long-running CPU-heavy interpreter processes (detect.generic).
    Processes inside an already detected job (or under another generic one)
    are skipped, and so is a copy of a detected job (same note and command).
    A python process holding GPU memory is reported as TRAIN.

    Returns:
        List of act dicts (kind "JOB", or "TRAIN").
    """
    taken = {a["pid"] for a in acts} | {p["pid"] for p in sims}

    def inside(pid):
        return pid in taken or any(x in taken for x in _ancestors(procs, pid))

    kids = {}
    for p in procs.values():
        kids.setdefault(p["ppid"], []).append(p)

    def tree_cpu(pid, depth=6):
        return busy_cpu(procs[pid]) + (sum(
            tree_cpu(k["pid"], depth - 1)
            for k in kids.get(pid, [])) if depth else 0)

    # one job per (parent, note): a pipeline `job | grep | tail` shares both
    groups = {}
    for pid, note in noted.items():
        p = procs.get(pid)
        if (not p or not counted(p) or ignore_re.search(p["args"]) or
                SHELL_RE.match(p["args"]) or "serverclaim" in p["args"]):
            continue
        if noted.get(p["ppid"]) == note:
            continue  # inherited; the tree's top carries it
        groups.setdefault((p["ppid"], note), []).append(p)
    cands = []
    for members in groups.values():
        if any(inside(m["pid"]) for m in members):
            continue
        best = max(members, key=lambda m: tree_cpu(m["pid"]))
        # a left-over helper (Xvfb, sleep) keeps the note but does no work
        if tree_cpu(best["pid"]) >= g.get("note_cpu_min", 1.0):
            cands.append(best)
    cands += gpu_jobs
    if g.get("cpu_match"):
        cpu_re = rx(g["cpu_match"])
        cands += [
            p for p in procs.values()
            if counted(p) and p["etimes"] >= g.get("min_minutes", 10) *
            60 and busy_cpu(p) >= g.get("cpu_min", 80) and
            cpu_re.search(p["args"]) and not ignore_re.search(p["args"])
        ]
    out = []
    seen = {(a.get("note"), a["cmd"].split(" (+")[0]) for a in acts}
    for p in sorted(cands, key=lambda x: -x["etimes"]):
        if inside(p["pid"]):
            continue
        taken.add(p["pid"])
        note = next((noted[x]
                     for x in [p["pid"], *_ancestors(procs, p["pid"], 4)]
                     if x in noted), None)
        cmd = short_args(p["args"])
        if (note, cmd) in seen:
            continue
        seen.add((note, cmd))
        gpu_py = p["pid"] in gpu_heavy and "python" in p["args"]
        out.append(
            dict(kind="TRAIN" if gpu_py else "JOB",
                 what=note or cmd,
                 note=note,
                 cmd=cmd,
                 since=p["etimes"],
                 pid=p["pid"],
                 user=p["user"]))
    return out


def analyze(raw, cfg):
    """Turns raw probe output into a host result.

    Args:
        raw: Probe stdout, sections separated by "@@NAME" lines.
        cfg: Loaded config (rules, mode).

    Returns:
        Result dict: status, acts (jobs with summary and progress), gpus,
        disks, load, memory, stale processes. See USAGE for the keys.
    """
    rules = cfg["rules"]
    d = rules["detect"]
    stale_sec = rules.get("stale_hours", 6) * 3600
    stale_ignore = rx(DEFAULT_STALE_IGNORE + rules.get("stale_ignore", []))
    sim_re, train_re, build_re = rx(d["sim"]), rx(d["train"]), rx(d["build"])
    eval_re, data_re = rx(d.get("eval") or []), rx(d.get("data") or [])
    runner_re, launch_re, ignore_re, queue_re = rx(d["runner"]), rx(
        d["launch"]), rx(d["ignore"]), rx(d["queue"])
    stall_min = rules.get("stall_minutes", {})

    sec = parse(raw)
    my_uid = int(sec["UID"][0])
    me = sec["UID"][1] if len(sec["UID"]) > 1 else ""
    load, ncpu = float(sec["LOAD"][0]), int(sec["LOAD"][1])
    mem_total, mem_avail = (int(x) for x in sec.get("MEM", ["0 0"])[0].split())

    disks = []
    for line in sec.get("DISK", []):
        try:
            mount, size, avail = line.split()
            disks.append(
                dict(mount=mount,
                     size=int(size.rstrip("G")),
                     avail=int(avail.rstrip("G"))))
        except ValueError:
            pass

    procs = {}
    for line in sec.get("PS", []):
        parts = line.split(None, 6)
        if len(parts) < 7:
            continue
        pid, ppid, uid, user, et, cpu, args = parts
        procs[int(pid)] = dict(pid=int(pid),
                               ppid=int(ppid),
                               uid=int(uid),
                               user=user,
                               etimes=int(et),
                               cpu=float(cpu),
                               args=args)

    envs = {}
    for line in sec.get("ENV", []):
        parts = line.split("\t")
        if len(parts) == 3 and parts[0].isdigit():
            envs[int(parts[0])] = dict(note=parts[1].strip(),
                                       world=parts[2].strip())

    for line in sec.get("CPUT", []):
        parts = line.split()
        if (len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit() and
                int(parts[0]) in procs):
            procs[int(parts[0])]["cput"] = int(parts[1])
    recent_cpu(procs, cfg.get("_cpu_prev"))

    noted = {}
    for line in sec.get("NOTED", []):
        pid, _, note = line.partition("\t")
        if pid.isdigit() and note.strip():
            noted[int(pid)] = note.strip()
            envs.setdefault(int(pid), dict(note=note.strip(), world=""))

    def env_note(pid, depth=4):
        # SERVERCLAIM_NOTE set on the launcher is inherited, but check a few
        # ancestors too
        for _ in range(depth):
            if envs.get(pid, {}).get("note"):
                return envs[pid]["note"]
            pid = procs.get(pid, {}).get("ppid")
            if not pid:
                break
        return None

    def num(x):
        return int(x) if x.lstrip("-").isdigit() else None

    logs = {}
    for line in sec.get("LOGS", []):
        parts = line.split("\t", 7)
        if len(parts) == 8 and parts[0].isdigit():
            pid, age, cap, path, cid, hb, ev, last = parts
            logs[int(pid)] = dict(age=num(age),
                                  cap=cap,
                                  path=path,
                                  cid=cid or None,
                                  hb=num(hb),
                                  ev=ev,
                                  last=last)

    gpus, by_uuid = [], {}
    for line in sec.get("GPU", []):
        try:
            idx, uuid, util, used, total = (x.strip() for x in line.split(","))
            g = dict(idx=int(idx),
                     util=int(float(util)),
                     used=int(float(used)),
                     total=int(float(total)),
                     users=[])
        except ValueError:
            continue
        gpus.append(g)
        by_uuid[uuid] = g

    gpu_pids, gpu_procs = {}, []
    for line in sec.get("GPUPROC", []):
        try:
            pid, mem, uuid = (x.strip() for x in line.split(","))
            pid, mem = int(pid), int(mem)
        except ValueError:
            continue
        gpu_pids[pid] = gpu_pids.get(pid, 0) + mem
        p = procs.get(pid)
        user = p["user"] if p else "?"
        g = by_uuid.get(uuid)
        if g is not None and user not in g["users"]:
            g["users"].append(user)
        gpu_procs.append(
            dict(pid=pid,
                 mem=mem,
                 gpu=g["idx"] if g else None,
                 user=user,
                 args=short_args(p["args"], 90) if p else "?"))

    def counted(p):
        # personal: only my uid; team: the listed users (or every login uid for
        # "*")
        if p["uid"] == my_uid:
            return True
        if not TEAM:
            return False
        return p["uid"] >= 1000 if TEAM["users"] == "*" else p["user"] in TEAM[
            "users"]

    sims, runners, launches, trains, builds, queues = [], [], [], {}, [], []
    my_gpu_mem, other_gpu_mem = 0, 0
    for p in procs.values():
        a = p["args"]
        if ignore_re.search(a):
            continue
        mine = counted(p)
        # root gazebo is usually our own sim container
        root_sim = p["uid"] == 0 and d.get("sim_count_root", True)
        if (sim_re.search(a) and (mine or root_sim) and
                not a.startswith("/bin/sh")):
            sims.append(p)
        if not mine:
            continue
        m = runner_re.search(a)
        if m and not a.startswith(("grep", "tail", "less")):
            runners.append((m.group(1), p))
        elif queue_re.search(a) and p["pid"] in logs:
            queues.append(p)
        m = launch_re.search(a)
        if m:
            launches.append(m.group(1))
        if train_re.search(a) and "gzserver" not in a:
            key = short_args(a, 60)
            cur = trains.get(key)
            if cur is None or p["etimes"] > cur["etimes"]:
                trains[key] = dict(p, n=(cur["n"] + 1 if cur else 1))
            elif cur:
                cur["n"] += 1
        if build_re.search(a):
            builds.append(p)

    gpu_jobs = []
    for pid, mem in gpu_pids.items():
        p = procs.get(pid)
        if p and counted(p):
            my_gpu_mem += mem
            if (mem > d.get("gpu_train_min_mb", 1000) and
                    "python" not in p["args"] and not sim_re.search(p["args"])):
                gpu_jobs.append(p)
            # unmatched GPU python job of mine still counts as training
            if (not any(t["pid"] == pid for t in trains.values()) and
                    "python" in p["args"] and "gz" not in p["args"] and
                    mem > d.get("gpu_train_min_mb", 1000)):
                trains.setdefault(short_args(p["args"], 60), dict(p, n=1))
        else:
            other_gpu_mem += mem

    # dataloader workers / mp children collapse into their parent's entry
    train_pids = {t["pid"] for t in trains.values()}
    trains = {k: t for k, t in trains.items() if t["ppid"] not in train_pids}

    def attach_log(a, pid):
        lg = logs.get(pid)
        if lg:
            a.update(log=lg["path"],
                     out_age=lg["age"],
                     cid=lg["cid"],
                     last=clean(lg["last"])[:240],
                     ev=clean(lg["ev"])[:240])
        return lg

    acts = []
    if sims or runners:
        p = max(sims, key=lambda x: x["etimes"]) if sims else None
        world = None
        if p:
            m = re.search(r"(\S+)\.world\b", p["args"])
            world = os.path.basename(m.group(1)) if m else None
        parts = []
        if runners:
            parts.append(sorted({r for r, _ in runners})[0])
        if launches:
            parts.append(launches[0].replace(".launch", ""))
        if world:
            parts.append(f"world={world}")
        if not sims:
            parts.append("(gazebo not up: between runs?)")
        since = max([r["etimes"] for _, r in runners] +
                    ([p["etimes"]] if p else []))
        # the innermost runner (newest, with a log on stdout) carries this run's
        # EVENT lines
        logged = sorted(
            (r for _, r in runners if logs.get(r["pid"], {}).get("ev")),
            key=lambda x: x["etimes"])
        rp = logged[0] if logged else (min(
            (r for _, r in runners), key=lambda x: x["etimes"])
                                       if runners else p)
        note = next(
            filter(
                None,
                (env_note(x["pid"]) for x in [rp] + [r for _, r in runners])),
            None)
        # no note: summarize as run id · world · flow instead of the command
        # line
        auto = []
        if runners:
            m = re.search(r"\.sh\s+([^\s-]\S*)", rp["args"])
            lg = logs.get(rp["pid"], {}).get("path", "")
            if m:
                auto.append(m.group(1))
            elif lg and not lg.startswith("/tmp/"):
                auto.append(
                    re.sub(r"\.(log|txt|out)$", "", os.path.basename(lg)))
        # running gazebo's world is the truth; the runner's WORLD key only while
        # gazebo is down
        w = world or next((envs[r["pid"]]["world"]
                           for _, r in runners
                           if envs.get(r["pid"], {}).get("world")), None)
        if w:
            auto.append(w)
        if launches:
            auto.append(
                re.sub(r"^sim_|_world$", "", launches[0].replace(".launch",
                                                                 "")))
        if not sims:
            auto.append("between runs")
        a = dict(kind="SIM",
                 what=note or " · ".join(auto) or "gazebo",
                 note=note,
                 cmd=" · ".join(parts) or "gazebo",
                 since=since,
                 run_since=rp["etimes"],
                 pid=rp["pid"],
                 user=rp["user"])
        lg = attach_log(a, rp["pid"])
        if lg:
            a["progress"] = sim_progress(lg)
            if lg["hb"] is not None:
                a["hb_age"] = lg["hb"]
        # batch position from an outer queue script's stdout ("run 3/10")
        for q in sorted(queues, key=lambda x: -x["etimes"]):
            kn = step_of(logs[q["pid"]]["last"])
            if kn:
                a["batch"] = dict(k=kn[0],
                                  n=kn[1],
                                  src=short_args(q["args"], 40))
                break
        acts.append(a)
    for t in sorted(trains.values(), key=lambda x: -x["etimes"]):
        extra = f" (+{t['n'] - 1} procs)" if t["n"] > 1 else ""
        note = env_note(t["pid"])
        cmd = short_args(t["args"]) + extra
        a = dict(kind="TRAIN",
                 what=note or cmd,
                 note=note,
                 cmd=cmd,
                 since=t["etimes"],
                 pid=t["pid"],
                 user=t["user"])
        lg = attach_log(a, t["pid"])
        if lg:
            a["progress"] = train_progress(lg, t["etimes"])
        acts.append(a)
    acts += generic_jobs(
        procs, noted, gpu_jobs, acts, sims, counted, ignore_re,
        d.get("generic", {}),
        {p for p, m in gpu_pids.items() if m > d.get("gpu_train_min_mb", 1000)})
    for a in acts:
        if "log" not in a:
            attach_log(a, a["pid"])
        # a train-pattern match wins: train_eval.py stays TRAIN
        if a["kind"] in ("TRAIN", "JOB") and not train_re.search(a["cmd"]):
            if eval_re.search(a["cmd"]):
                a["kind"] = "EVAL"
            elif data_re.search(a["cmd"]):
                a["kind"] = "DATA"
    if not acts and builds:
        b = max(builds, key=lambda x: x["etimes"])
        note = env_note(b["pid"])
        a = dict(kind="BUILD",
                 what=note or short_args(b["args"]),
                 note=note,
                 cmd=short_args(b["args"]),
                 since=b["etimes"],
                 pid=b["pid"],
                 user=b["user"])
        attach_log(a, b["pid"])
        acts.append(a)

    # stall: no output (SIM: no write to any run log) for longer than the kind's
    # limit
    for a in acts:
        lim = stall_min.get(a["kind"])
        age = a.get("hb_age") if a.get("hb_age") is not None else a.get(
            "out_age")
        if lim and age is not None and age > lim * 60 and a.get("since",
                                                                0) > lim * 60:
            src = "run logs" if a.get("hb_age") is not None else "stdout"
            a["stall"] = f"no {src} output for {fmt_dur(age)}"

    # long-lived scripts of mine that stopped doing anything
    act_pids = {a["pid"] for a in acts}
    stale = []
    for p in procs.values():
        a = p["args"]
        if p["uid"] != my_uid or p["etimes"] < stale_sec or p[
                "pid"] in act_pids or ignore_re.search(a):
            continue
        if not (PYSCRIPT_RE.search(a) or train_re.search(a) or
                runner_re.search(a)) or stale_ignore.search(a):
            continue
        lg = logs.get(p["pid"])
        if lg and lg["age"] is not None:
            if lg["age"] < stale_sec / 2:
                continue
            why = f"no output for {fmt_dur(lg['age'])}"
        elif p["cpu"] < 0.5:
            why = f"~0% CPU for {fmt_dur(p['etimes'])}"
        else:
            continue
        stale.append(
            dict(pid=p["pid"],
                 ppid=p["ppid"],
                 etimes=p["etimes"],
                 args=short_args(a, 80),
                 why=why))
    spids = {s["pid"] for s in stale}
    stale = [s for s in stale if s["ppid"] not in spids]

    kinds = {a["kind"] for a in acts}
    status = next((k for k in KINDS if k in kinds), "IDLE")

    busy_gpus = sum(1 for g in gpus if g["util"] >= 10 or g["used"] >= 2000)
    top = sorted((p for p in procs.values() if p["uid"] == my_uid and
                  p["cpu"] >= 1.0 and not ignore_re.search(p["args"])),
                 key=lambda x: -x["cpu"])[:10]
    top = [
        dict(pid=p["pid"],
             cpu=p["cpu"],
             etimes=p["etimes"],
             args=short_args(p["args"], 100)) for p in top
    ]
    zombies = sum(1 for p in procs.values()
                  if p["uid"] == my_uid and "<defunct>" in p["args"])
    return dict(status=status,
                acts=acts,
                cpu_sample={
                    str(p["pid"]): [p["etimes"], p["cput"]]
                    for p in procs.values()
                    if "cput" in p and p["etimes"] >= 60
                },
                me=me,
                load=load,
                ncpu=ncpu,
                mem_total=mem_total,
                mem_avail=mem_avail,
                disks=disks,
                gpus=gpus,
                busy_gpus=busy_gpus,
                my_gpu_mem=my_gpu_mem,
                other_gpu_mem=other_gpu_mem,
                stale=stale,
                zombies=zombies,
                gpu_procs=sorted(gpu_procs,
                                 key=lambda x:
                                 (x["gpu"] is None, x["gpu"], -x["mem"])),
                top=top)


def judge(text, rules):
    """Judges a finished job's output tail.

    Args:
        text: The tail of the job's output.
        rules: Merged rules; uses `outcome.fail` and `outcome.ok`.

    Returns:
        ("OK" | "FAIL", matching line), or ("?", None). The last line
        matching either list wins.
    """
    fail, ok = rx(rules["outcome"]["fail"]), rx(rules["outcome"]["ok"])
    for line in reversed(
        [clean(l) for l in (text or "").splitlines() if l.strip()][-60:]):
        if fail.search(line):
            return "FAIL", line[:200]
        if ok.search(line):
            return "OK", line[:200]
    return "?", None


def low_disks(r, min_free_gb=30, min_free_frac=0.1):
    return [
        d for d in r.get("disks", []) if d["avail"] < min_free_gb or
        (d["avail"] < d["size"] * min_free_frac and d["avail"] < 100)
    ]


def free_gpus(r):
    return sum(
        1 for g in r.get("gpus", []) if g["util"] < 10 and g["used"] < 2000)


def gpu_full(r):
    """True when the host has GPUs and none of them is free."""
    return bool(r.get("gpus")) and not free_gpus(r)


@contextlib.contextmanager
def file_lock(path, block=True):
    CACHE.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | (0 if block else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
            return
        yield True


def read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def read_jsonl(path):
    """Returns the records of a JSONL file, skipping lines that don't parse.

    A crash mid-append can leave a NUL-filled line; one bad line must not
    hide every record after it.
    """
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    out = []
    for line in text.splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict):
            out.append(rec)
    return out


def write_lines(path, recs):
    """Rewrites a JSONL file atomically."""
    tmp = path.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(r, default=str) + "\n" for r in recs),
                   encoding="utf-8")
    tmp.replace(path)


def write_json(path, obj):
    CACHE.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, default=str), encoding="utf-8")
    tmp.replace(path)


def append_lines(path, objs):
    if not objs:
        return
    CACHE.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write("".join(json.dumps(o) + "\n" for o in objs))


# ---------- notifications ----------
def run_hook(rules, text, event=None):
    """Runs the `notify.cmd` shell hook, if one is configured.

    Args:
        rules: Merged rules; uses `notify.cmd` (empty = off).
        text: Message, exported as $SERVERCLAIM_TEXT.
        event: Event dict, exported as JSON in $SERVERCLAIM_EVENT.

    Returns:
        A short status string, or None when no hook is configured.
    """
    cmd = rules.get("notify", {}).get("cmd")
    if not cmd:
        return None
    ev = json.dumps(event or {}, default=str)
    # SERVERMON_*: hooks written before the rename
    environ = dict(os.environ,
                   SERVERCLAIM_TEXT=text,
                   SERVERCLAIM_EVENT=ev,
                   SERVERMON_TEXT=text,
                   SERVERMON_EVENT=ev)
    try:
        p = subprocess.run(cmd,
                           shell=True,
                           env=environ,
                           timeout=10,
                           capture_output=True,
                           check=False)
        return f"cmd rc={p.returncode}"
    except (OSError, subprocess.SubprocessError) as e:
        return f"cmd failed: {str(e)[:60]}"


def desktop_notify(rules, text, event=None):
    """Shows `text` as a desktop notification when notify.desktop is on.

    Works from cron / systemd too: the session bus is found under
    /run/user/<uid> when DBUS_SESSION_BUS_ADDRESS is not set.

    Returns:
        A short status string, or None when off or unavailable.
    """
    if not rules.get("notify",
                     {}).get("desktop") or not shutil.which("notify-send"):
        return None
    env = dict(os.environ)
    bus = f"/run/user/{os.getuid()}/bus"
    if not env.get("DBUS_SESSION_BUS_ADDRESS") and os.path.exists(bus):
        env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={bus}"
    bad = (event or {}).get("outcome") == "FAIL" or (event or
                                                     {}).get("new") == "STALL"
    title, _, body = text.removeprefix("[serverclaim] ").partition(": ")
    try:
        p = subprocess.run([
            "notify-send", "-a", "serverclaim", "-u",
            "critical" if bad else "normal", f"serverclaim: {title}", body
        ],
                           env=env,
                           timeout=10,
                           capture_output=True,
                           check=False)
        return f"desktop rc={p.returncode}"
    except (OSError, subprocess.SubprocessError) as e:
        return f"desktop failed: {str(e)[:60]}"


def end_text(name, e):
    s = (f"[serverclaim] {name}: {e.get('old')} \"{e.get('what') or '?'}\""
         f" ended after {fmt_dur(e.get('dur'))}")
    s += f" -> {e.get('outcome', '?')}"
    if e.get("why"):
        s += f" ({e['why']})"
    if e.get("log"):
        s += f"  log: {e['log']}" + (f" [container {e['cid']}]"
                                     if e.get("cid") else "")
    return s


def keep_cpu_sample(state, name, r):
    """Keeps up to two CPU samples, at least 5 min apart, none over 10 min."""
    sample = r.pop("cpu_sample", None)
    if sample is None:
        return
    now = r.get("checked", time.time())
    # its own key: state[name] is the last result and gets replaced
    cs = state.setdefault("_cpu", {})
    kept = [x for x in cs.get(name, []) if now - x[0] <= 600]
    if not kept or now - kept[-1][0] >= 300:
        kept.append([now, sample])
    cs[name] = kept[-2:]


class Monitor:
    """Probe results, state and claims for all servers.

    Readers call reload(); only collect() probes and writes (serialized by a
    file lock).
    """

    def __init__(self, cfg):
        self.cfg = cfg
        self.rules = cfg["rules"]
        self.servers = cfg["servers"]
        self.names = [s["name"] for s in self.servers]
        self.results = {n: dict(status="?", acts=[]) for n in self.names}
        self.last_check = None
        self.history = {n: [] for n in self.names}
        self.events = []
        self.claims = {}
        self.waiters = {}
        self.collecting = False
        self._mtimes = {}

    # ---------- reading ----------
    def reload(self):
        """Re-reads the cache files that changed; returns True if any did."""
        changed = False
        for path, fn in ((LATEST, self._load_latest),
                         (HISTORY, self._load_history), (EVENTS,
                                                         self._load_events),
                         (CLAIMS, self._load_claims), (WAITERS,
                                                       self._load_waiters)):
            try:
                m = path.stat().st_mtime
            except OSError:
                m = None
            if m != self._mtimes.get(path):
                self._mtimes[path] = m
                fn()
                changed = True
        now = time.time()
        self.claims = {
            k: c
            for k, c in self.claims.items()
            if c.get("expires", now + 1) > now
        }
        return changed

    def _load_latest(self):
        snap = read_json(LATEST, {})
        for n, r in snap.get("results", {}).items():
            if n in self.results:
                self.results[n] = r
        self.last_check = snap.get("t")

    def _load_history(self):
        cutoff = time.time() - HISTORY_KEEP_SEC
        hist = {n: [] for n in self.names}
        for h in read_jsonl(HISTORY):
            t = h.get("t")
            if isinstance(
                    t, (int, float)) and t >= cutoff and h.get("name") in hist:
                hist[h["name"]].append(h)
        self.history = hist

    def _load_events(self):
        self.events = read_jsonl(EVENTS)[-200:]

    def _load_claims(self):
        self.claims = read_json(CLAIMS, {})

    def _load_waiters(self):
        self.waiters = read_json(WAITERS, {})

    def age(self):
        return time.time() - self.last_check if self.last_check else None

    def utilization(self, name, window=HISTORY_KEEP_SEC):
        cutoff = time.time() - window
        hs = [
            h for h in self.history.get(name, [])
            if h["t"] >= cutoff and h["st"] not in ("DOWN", "?")
        ]
        if not hs:
            return None, 0
        return sum(h["st"] in BUSY for h in hs) / len(hs), len(hs)

    # ---------- writing ----------
    def collect(self, block=True):
        """Probes every host once and records the result.

        Args:
            block: Wait for another collector instead of skipping.

        Returns:
            False if skipped because another collect holds the lock.
        """
        with file_lock(COLLECT_LOCK, block) as got:
            if not got:
                return False
            self.collecting = True
            try:
                self._collect_locked()
            finally:
                self.collecting = False
        self.reload()
        return True

    def _probe(self, s):
        try:
            cfg = dict(self.cfg, _cpu_prev=self._cpu_prev(s["name"]))
            r = analyze(run_probe(s.get("host"), self.rules), cfg)
        # Any probe error marks the host DOWN.
        except Exception as e:  # pylint: disable=broad-exception-caught
            r = dict(status="DOWN",
                     acts=[],
                     error=str(e)[:80] or type(e).__name__)
        r["checked"] = time.time()
        return r

    @staticmethod
    def _cpu_prev(name):
        """The oldest CPU sample kept for `name` (5-10 minutes back)."""
        samples = read_json(STATE, {}).get("_cpu", {}).get(name, [])
        return samples[0][1] if samples else None

    def _collect_locked(self):
        """Probes, tracks state and writes the cache; COLLECT_LOCK held."""
        self.reload()
        state = read_json(STATE, {})
        with futures.ThreadPoolExecutor(max_workers=len(self.servers)) as ex:
            fresh = list(ex.map(self._probe, self.servers))
        events, hist = [], []
        for s, r in zip(self.servers, fresh):
            name = s["name"]
            keep_cpu_sample(state, name, r)
            r = self._track(state, s, r, events)
            self._safe(self._progress, state, name, r)
            self._safe(self._stalls, state, name, r, events)
            self.results[name] = r
            h = dict(t=r["checked"], name=name, st=r["status"])
            if r["status"] not in ("DOWN", "?") and "load" in r:
                h["cpu"] = round(r["load"] / max(r["ncpu"], 1), 3)
                h["mem"] = round(1 - r["mem_avail"] / max(r["mem_total"], 1), 3)
                h["gpu"] = round(
                    sum(g["util"] for g in r["gpus"]) /
                    len(r["gpus"]), 1) if r["gpus"] else None
            hist.append(h)
        self._safe(self._code, state)
        events += self._update_claims(state)
        self._safe(self._notify, events)
        now = time.time()
        write_json(STATE, state)
        write_json(LATEST, dict(t=now, results=self.results))
        append_lines(HISTORY, hist)
        append_lines(EVENTS, events)
        self._trim()

    def _safe(self, fn, *a):
        # extras (ETA, stall, drift, notify) must never stop the status record
        # itself
        try:
            fn(*a)
        # Extras must never stop the status record.
        except Exception as e:  # pylint: disable=broad-exception-caught
            print(f"serverclaim: {fn.__name__} failed: {type(e).__name__}: {e}",
                  file=sys.stderr)

    def _track(self, state, server, r, events):
        """Debounces status changes and appends end events."""
        name = server["name"]
        now = r["checked"]
        st = r["status"]
        prev = state.get(name)
        prev_res = self.results.get(name, {})
        if st == "DOWN":
            fails = (prev or {}).get("fails", 0) + 1
            if prev is not None:
                prev["fails"] = fails
            # one failed ssh is usually a blip: keep showing the last good data
            if fails < 2 and prev_res.get("status") not in (None, "DOWN", "?"):
                keep = dict(prev_res, probe_error=r["error"], stale_data=True)
                keep["state_since"] = prev["since"] if prev else None
                keep["last_end"] = (prev or {}).get("last_end")
                return keep
        elif prev is not None:
            prev.pop("fails", None)

        if prev and st == "IDLE" and prev["status"] not in ("IDLE", "DOWN",
                                                            "?"):
            # sim batches go briefly idle between runs: commit IDLE only on the
            # 2nd idle check
            if not prev.get("idle_seen"):
                prev["idle_seen"] = now
                # read the finished job's output now, while its container is
                # likely still up
                try:
                    prev["outcome"] = self._outcome(server,
                                                    prev.get("acts", []))
                # Never lose the end event over a log read.
                except Exception as e:  # pylint: disable=broad-exception-caught
                    prev["outcome"] = dict(
                        result="?", line=f"judge failed: {type(e).__name__}")
                r["state_since"] = now
                r["last_end"] = prev.get("last_end")
                return r
            out = prev.get("outcome") or {}
            snap = (prev.get("acts") or [{}])[0]
            e = dict(t=now,
                     name=name,
                     old=prev["status"],
                     new=st,
                     dur=prev["idle_seen"] - prev["since"],
                     what=snap.get("note") or snap.get("what"),
                     outcome=out.get("result", "?"),
                     why=out.get("line"),
                     log=snap.get("log"),
                     cid=snap.get("cid"))
            events.append(e)
            last_end = {
                k: e[k] for k in ("t", "old", "what", "outcome", "why", "log",
                                 "cid", "dur")
            }
            state[name] = dict(status=st,
                               since=prev["idle_seen"],
                               last_end=last_end)
        elif prev is None or prev["status"] != st:
            if prev:
                events.append(
                    dict(t=now,
                         name=name,
                         old=prev["status"],
                         new=st,
                         dur=now - prev["since"]))
            keep = {
                k: prev[k]
                for k in ("fails", "last_end", "code")
                if prev and k in prev
            }
            state[name] = dict(status=st, since=now, **keep)
        else:
            prev.pop("idle_seen", None)
            prev.pop("outcome", None)
        if st in BUSY:
            state[name]["acts"] = [{
                k: a.get(k) for k in ("kind", "what", "note", "pid", "log",
                                     "cid", "last", "ev", "since")
            } | {
                "kn": ((a.get("progress") or {}).get("k"),
                       (a.get("progress") or {}).get("n"))
            } for a in r["acts"]]
        r["state_since"] = state[name]["since"]
        r["last_end"] = state[name].get("last_end")
        return r

    def _outcome(self, server, acts):
        """Judges the job that just ended from its log tail or last lines."""
        text = "\n".join(
            filter(None,
                   [x for a in acts for x in (a.get("ev"), a.get("last"))]))
        script = ""
        for i, a in enumerate(acts):
            if not a.get("log"):
                continue
            q = shlex.quote(a["log"])
            tail = f"tail -c 6000 {q} 2>/dev/null"
            if a.get("cid"):
                tail = f"docker exec {shlex.quote(a['cid'])} {tail} || {tail}"
            script += f"echo @@T{i}; {tail}\n"
        if script:
            try:
                p = run_script(server.get("host"), script, timeout=15)
                if p.stdout.strip():
                    text = text + "\n" + p.stdout
            except (OSError, subprocess.SubprocessError):
                pass
        res, line = judge(text, self.rules)
        if res == "?":
            # training that printed k/N with k == N counts as finished
            for a in acts:
                k, n = (a.get("kn") or [None, None])
                if n and k == n:
                    return dict(result="OK", line=f"reached {k}/{n}")
        return dict(result=res, line=line)

    def _progress(self, state, name, r):
        """Sets rate-based ETA (train) and run/batch ETA (sim) on r's acts."""
        now = r.get("checked", time.time())
        st = state.setdefault(name, {})
        samples = st.get("prog", {})
        sim = st.get("sim", {})
        live = set()
        for a in r.get("acts", []):
            p = a.get("progress") or {}
            if a["kind"] in STEP_KINDS and p.get("n"):
                key = str(a["pid"])
                live.add(key)
                ss = [
                    s for s in samples.get(key, [])
                    if now - s[0] <= 1800 and s[1] <= p["k"]
                ][-30:]
                ss.append([now, p["k"]])
                samples[key] = ss
                (t0, k0), (t1, k1) = ss[0], ss[-1]
                if k1 > k0 and t1 - t0 >= 120:
                    p["eta"] = (p["n"] - k1) * (t1 - t0) / (k1 - k0)
                    p["eta_src"] = "rate"
            elif a["kind"] == "SIM":
                elapsed = p.get("elapsed") or a.get("run_since")
                cur = sim.get("cur")
                if cur and cur["pid"] != a["pid"] and not str(
                        cur.get("phase", "")).startswith("FAIL"):
                    sim.setdefault("durs", []).append(cur["elapsed"])
                sim["cur"] = dict(pid=a["pid"],
                                  elapsed=elapsed,
                                  phase=p.get("phase"))
                durs = sim.get("durs", [])[-10:]
                sim["durs"] = durs
                if len(durs) >= 2 and elapsed is not None:
                    med = statistics.median(durs)
                    a["run_eta"] = max(0, med - elapsed)
                    a["run_typical"] = med
                    if a.get("batch"):
                        b = a["batch"]
                        a["batch_eta"] = a["run_eta"] + max(
                            0, b["n"] - b["k"]) * med
        if r.get("status") in ("IDLE",) and sim.get("cur"):
            c = sim.pop("cur")
            if not str(c.get("phase",
                             "")).startswith("FAIL") and c.get("elapsed"):
                sim.setdefault("durs", []).append(c["elapsed"])
        st["prog"] = {k: v for k, v in samples.items() if k in live}
        st["sim"] = sim

    def _stalls(self, state, name, r, events):
        """Appends one STALL event per stalled job."""
        st = state.setdefault(name, {})
        seen = set(st.get("stalled", []))
        now_stalled = set()
        for a in r.get("acts", []):
            if a.get("stall"):
                key = f"{a['kind']}:{a['pid']}"
                now_stalled.add(key)
                if key not in seen:
                    events.append(
                        dict(t=r["checked"],
                             name=name,
                             old=a["kind"],
                             new="STALL",
                             dur=a.get("since"),
                             what=a.get("note") or a.get("what"),
                             why=a["stall"],
                             log=a.get("log"),
                             cid=a.get("cid")))
        st["stalled"] = sorted(now_stalled)

    def _code(self, state):
        """Records code versions per server every few minutes; marks drift."""
        code = self.rules.get("code", {})
        items = code.get("items", [])
        cs = state.setdefault("_code", {})
        if not items:
            for n in self.names:
                self.results[n].pop("code", None)
            return
        if time.time() - cs.get("t", 0) >= code.get("every_minutes", 10) * 60:

            def one(s):
                if self.results[s["name"]].get("status") == "DOWN":
                    return s["name"], None
                calls = []
                for it in items:
                    only = it.get("servers")
                    if only and s["name"] not in resolve(self.cfg, only):
                        continue
                    path = re.sub(r"^~(?=/|$)", "$HOME", it["path"])
                    label = shlex.quote(it.get("label") or it["path"])
                    call = f"cv {label} \"{path}\""
                    if it.get("container"):
                        inner = CODE_FN + call + "\n"
                        call = (f"docker exec {shlex.quote(it['container'])}"
                                f" bash -c {shlex.quote(inner)} 2>/dev/null")
                    calls.append(call)
                try:
                    p = run_script(s.get("host"),
                                   CODE_FN + "\n".join(calls) + "\n",
                                   timeout=40)
                except (OSError, subprocess.SubprocessError):
                    return s["name"], None
                vals = {}
                for line in p.stdout.splitlines():
                    parts = line.split("\t")
                    if len(parts) == 3:
                        label, path, v = parts
                        # one value per item; a glob item gets one per matched
                        # path
                        it = next((i for i in items
                                   if (i.get("label") or i["path"]) == label),
                                  {})
                        globbed = any(ch in it.get("path", "") for ch in "*?[")
                        vals[f"{label}: {path}" if globbed else label] = v
                return s["name"], vals

            with futures.ThreadPoolExecutor(
                    max_workers=len(self.servers)) as ex:
                got = dict(ex.map(one, self.servers))
            cs["t"] = time.time()
            kept = {
                n: v
                for n, v in cs.get("vals", {}).items()
                if got.get(n) is None
            }
            cs["vals"] = {n: v for n, v in got.items() if v is not None} | kept
        vals = cs.get("vals", {})
        keys = sorted({k for v in vals.values() for k in v})
        for n in self.names:
            mine = vals.get(n)
            if mine is None:
                continue
            diff = []
            for k in keys:
                if k not in mine:
                    continue
                others = {o: v[k] for o, v in vals.items() if o != n and k in v}
                if not others:
                    continue
                allv = list(others.values()) + [mine[k]]
                maxc = max(allv.count(v) for v in allv)
                tops = {v for v in allv if allv.count(v) == maxc}
                # drift = not in the single most common version (a tie flags
                # everyone)
                if mine[k] not in tops or len(tops) > 1:
                    diff.append(
                        dict(key=k,
                             mine=mine[k],
                             others={
                                 o: v for o, v in others.items() if v != mine[k]
                             }))
            self.results[n]["code"] = dict(t=cs.get("t"), vals=mine, diff=diff)

    def _update_claims(self, state):
        """Expires, auto-releases and frees unused claims; returns events."""
        events = []
        now = time.time()
        with file_lock(CLAIMS_LOCK):
            claims = read_json(CLAIMS, {})
            changed = False
            for name in list(claims):
                c = claims[name]
                st = self.results.get(name, {}).get("status")
                committed = state.get(name, {})
                if c.get("expires", now + 1) <= now:
                    events.append(
                        dict(t=now,
                             name=name,
                             old="CLAIM",
                             new="expired",
                             dur=now - c["t"],
                             note=c.get("note"),
                             never_started=not c.get("seen_busy")))
                    del claims[name]
                    changed = True
                    continue
                if st in BUSY and not c.get("seen_busy"):
                    c["seen_busy"] = True
                    changed = True
                # nothing launched within the grace period: free the host for
                # others
                if not c.get("seen_busy") and c.get(
                        "start_by") and now > c["start_by"]:
                    events.append(
                        dict(t=now,
                             name=name,
                             old="CLAIM",
                             new="unused",
                             dur=now - c["t"],
                             note=c.get("note"),
                             never_started=True))
                    del claims[name]
                    changed = True
                    continue
                if st in BUSY and c.get("ended"):
                    c.pop("ended")
                    changed = True
                # the claimed job has run and the server is (debounced) idle
                # again
                if (c.get("seen_busy") and committed.get("status") == "IDLE" and
                        not committed.get("idle_seen") and not c.get("ended")):
                    if c.get("auto", True):
                        events.append(
                            dict(t=now,
                                 name=name,
                                 old="CLAIM",
                                 new="released",
                                 dur=now - c["t"],
                                 note=c.get("note")))
                        del claims[name]
                    else:
                        c["ended"] = now
                    changed = True
            if changed:
                write_json(CLAIMS, claims)
        return events

    def _notify(self, events):
        """Runs the notify hook for job ends, stalls and unused claims."""
        for e in events:
            name = e["name"]
            text = None
            if e.get("new") == "IDLE" and e.get("old") in BUSY:
                text = end_text(name, e)
            elif e.get("new") == "STALL":
                text = (
                    f"[serverclaim] {name}: {e['old']}"
                    f" \"{e.get('what') or '?'}\" looks stalled: {e['why']}" +
                    (f"  log: {e['log']}" if e.get("log") else ""))
            elif e.get("old") == "CLAIM" and e.get("new") in (
                    "expired", "unused") and e.get("never_started"):
                text = (
                    f"[serverclaim] {name}: claim \"{e.get('note')}\" released"
                    f" after {fmt_dur(e.get('dur'))}: no job was ever seen"
                    " running (launch failed, or not matched by the detect"
                    " patterns?)")
            if text and TEAM and e.get("user") not in (None, getpass.getuser()):
                text = None  # team mode: only my own jobs pop up
            if text:
                done = [
                    x for x in (desktop_notify(self.rules, text, e),
                                run_hook(self.rules, text, e)) if x
                ]
                if done:
                    e["notified"] = ", ".join(done)

    def _trim(self):
        """Drops history older than HISTORY_KEEP_SEC and old events."""
        cutoff = time.time() - HISTORY_KEEP_SEC
        try:
            with HISTORY.open("rb") as f:
                head = f.readline()
            first = json.loads(head)["t"]
        except (OSError, ValueError, KeyError, TypeError):
            first = None  # unreadable first line: rewrite to repair
        if first is None or first < cutoff - 600:
            recs = read_jsonl(HISTORY)
            if recs or HISTORY.exists():
                write_lines(HISTORY, [
                    h for h in recs
                    if isinstance(h.get("t"), (int, float)) and h["t"] >= cutoff
                ])
        try:
            n = sum(1 for _ in EVENTS.open("rb"))
        except OSError:
            n = 0
        if n > EVENTS_KEEP + 50:
            write_lines(EVENTS, read_jsonl(EVENTS)[-EVENTS_KEEP:])


# ---------- name matching / claims / pick ----------
def norm(x):
    return re.sub(r"[\s_()-]", "", x.lower())


def _keys(s):
    out = [norm(s["name"])] + [norm(a) for a in s.get("aliases", [])]
    if s.get("host"):
        out += [norm(s["host"]), norm(s["host"].split("@")[-1])]
    return out


def resolve(cfg, queries):
    """Resolves host queries to server names.

    Args:
        cfg: Loaded config.
        queries: Names, aliases, ssh hosts, bare numbers ("50") or name
            substrings, tried in that order; "a,b" is split.

    Returns:
        Matching server names, in config order, without duplicates.
    """
    picked = []
    for q in queries:
        for part in filter(None, (p.strip() for p in q.split(","))):
            nq = norm(part)
            hit = [s["name"] for s in cfg["servers"] if nq in _keys(s)]
            if not hit and nq.isdigit():
                # "50" means gpu 50, not "box (5090)"
                hit = [
                    s["name"]
                    for s in cfg["servers"]
                    if nq in re.findall(r"\d+", s["name"])
                ]
            if not hit:
                hit = [
                    s["name"] for s in cfg["servers"] if nq in norm(s["name"])
                ]
            picked += [h for h in hit if h not in picked]
    return picked


def resolve_each(cfg, q):
    """Resolves "a,b" where each part must match exactly one server.

    Raises:
        SystemExit: EXIT_NAME when a part matches none or several.
    """
    names = []
    for part in filter(None, (p.strip() for p in q.split(","))):
        hit = resolve(cfg, [part])
        if len(hit) != 1:
            all_ = ", ".join(f"{s['name']} ({'/'.join(s.get('aliases', []))})"
                             for s in cfg["servers"])
            print(f"'{part}' matches {hit or 'nothing'}; servers: {all_}",
                  file=sys.stderr)
            sys.exit(EXIT_NAME)
        names += [h for h in hit if h not in names]
    if not names:
        print("no server given", file=sys.stderr)
        sys.exit(EXIT_NAME)
    return names


def resolve_one(cfg, q):
    names = resolve_each(cfg, q)
    if len(names) != 1:
        print(f"'{q}' is {len(names)} servers; give one", file=sys.stderr)
        sys.exit(EXIT_NAME)
    return names[0]


def default_by():
    """Human-readable label for a claim."""
    if setting("BY"):
        return setting("BY")
    if os.environ.get("TMUX"):
        try:
            name = subprocess.run(["tmux", "display", "-p", "#S"],
                                  capture_output=True,
                                  text=True,
                                  timeout=2,
                                  check=False).stdout.strip()
            if name:
                return name
        except (OSError, subprocess.SubprocessError):
            pass
    sid = os.environ.get("CLAUDE_CODE_SESSION_ID")
    user = os.environ.get("USER", "?")
    if sid:
        return f"{user}/claude-{sid[:8]}" if TEAM else f"claude-{sid[:8]}"
    return user


def session_owner():
    """Returns the identity that decides whether a claim is "mine"."""
    base = next((os.environ[k]
                 for k in ("SERVERCLAIM_OWNER", "SERVERMON_OWNER",
                           "CLAUDE_CODE_SESSION_ID", "CODEX_SESSION_ID")
                 if os.environ.get(k)), None) or default_by()
    # team: sessions on different machines/accounts must never collide
    if TEAM:
        return f"{os.environ.get('USER', '?')}@{socket.gethostname()}:{base}"
    return base


def claim_owner(c):
    return c.get("owner") or c.get("by")


def do_claim(mon,
             names,
             note,
             by,
             hours,
             auto,
             force,
             owner=None,
             grace=None,
             allow_busy=False,
             human=False):
    """Claims one or more hosts, all or nothing.

    Your own claim is renewed. Another session's claim gives EXIT_CLAIMED
    and a busy host EXIT_BUSY, unless `force` (or `allow_busy` for busy).

    Returns:
        (exit code, list of messages).
    """
    if isinstance(names, str):
        names = [names]
    owner = owner or session_owner()
    if grace is None:
        grace = mon.rules.get("claim", {}).get("start_grace_minutes", 30)
    now = time.time()
    msgs, codes = [], []
    with file_lock(CLAIMS_LOCK):
        claims = read_json(CLAIMS, {})
        for name in names:
            r = mon.results[name]
            cur = claims.get(name)
            live = cur and cur.get("expires", now + 1) > now
            mine = bool(live and claim_owner(cur) == owner)
            if live and not mine and not force:
                codes.append(EXIT_CLAIMED)
                msgs.append(holder_text(name, cur, now))
            elif r["status"] in BUSY and not (force or allow_busy or mine):
                what = (r.get("acts") or [{}])[0].get("what", "")
                codes.append(EXIT_BUSY)
                msgs.append(f"{name} is busy ({r['status']}: {what[:60]})")
        if codes:
            if len(names) > 1:
                msgs.append("nothing claimed (all-or-nothing over"
                            f" {len(names)} servers)")
            return (EXIT_CLAIMED if EXIT_CLAIMED in codes else EXIT_BUSY), msgs
        for name in names:
            cur = claims.get(name) or {}
            renew = bool(cur and claim_owner(cur) == owner and
                         cur.get("expires", now + 1) > now)
            c = dict(human=True, by=by) if human else dict(by=by)
            c.update(by=by,
                     owner=owner,
                     note=note,
                     t=cur["t"] if renew else now,
                     expires=now + hours * 3600,
                     auto=auto)
            if mon.results[name]["status"] in BUSY or (renew and
                                                       cur.get("seen_busy")):
                c["seen_busy"] = True
            elif grace:
                c["start_by"] = now + grace * 60
            claims[name] = c
            tail = ", auto-release when the job ends" if auto else ""
            if c.get("start_by"):
                tail += f", released if nothing starts within {grace:g} min"
            verb = "renewed" if renew else "claimed"
            msgs.append(f"{verb} {name} for {by}: {note}"
                        f" (expires in {hours:g}h{tail})")
        write_json(CLAIMS, claims)
    append_lines(EVENTS, [
        dict(t=now,
             name=n,
             old="CLAIM",
             new="claimed",
             dur=0,
             note=f"{by}: {note}") for n in names
    ])
    mon.claims = {**mon.claims, **{n: claims[n] for n in names}}
    return 0, msgs


def do_release(name, owner=None, force=True):
    """Returns (exit code, claim or None, message)."""
    with file_lock(CLAIMS_LOCK):
        claims = read_json(CLAIMS, {})
        c = claims.get(name)
        if c and not force and claim_owner(c) != (owner or session_owner()):
            return EXIT_CLAIMED, c, (
                f"{name} is claimed by another session ({c['by']}):"
                f" {c['note']}; --force to release")
        if c:
            del claims[name]
            write_json(CLAIMS, claims)
    if c:
        append_lines(EVENTS, [
            dict(t=time.time(),
                 name=name,
                 old="CLAIM",
                 new="released",
                 dur=time.time() - c["t"],
                 note=c.get("note"))
        ])
        return 0, c, f"released {name} ({c['by']}: {c['note']})"
    # say what happened to it instead of a bare "was not claimed"
    last = None
    for e in read_jsonl(EVENTS)[-EVENTS_KEEP:]:
        if e.get("name") == name and e.get("old") == "CLAIM" and e.get(
                "new") != "claimed":
            last = e
    if last:
        how = {
            "released": "released (job ended or by hand)",
            "expired": "expired",
            "unused": "released: nothing started"
        }.get(last["new"], last["new"])
        at = time.strftime("%H:%M", time.localtime(last["t"]))
        return 0, None, f"{name} not claimed: already {how} at {at}"
    return 0, None, f"{name} was not claimed"


def pid_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def live_waiters():
    """Returns live waiters; drops local ones whose process is gone.

    Call with CLAIMS_LOCK held.
    """
    w = read_json(WAITERS, {})
    me = socket.gethostname()
    keep = {
        k: v
        for k, v in w.items()
        if v.get("host") != me or pid_alive(v.get("pid", 0))
    }
    if keep != w:
        write_json(WAITERS, keep)
    return keep


def rank_servers(mon, kind):
    """Ranks free servers for a job kind.

    Args:
        mon: Monitor with fresh results.
        kind: "sim" or "train".

    Returns:
        (free server names, best first; [(name, reason)] for the others).
    """
    ok, excluded = [], []
    for s in mon.servers:
        name = s["name"]
        rank = s.get(f"{kind}_rank")
        r = mon.results[name]
        c = mon.claims.get(name)
        if rank is None:
            excluded.append((name, s.get(f"{kind}_note") or
                             f"not set up for {kind}"))
        elif r["status"] != "IDLE":
            excluded.append(
                (name, r["status"] +
                 (f" ({r['acts'][0]['what'][:40]})" if r.get("acts") else "")))
        elif r.get("stale_data"):
            excluded.append((name, "last probe failed"))
        elif c:
            excluded.append((name, f"claimed by {c['by']}: {c['note']}"))
        elif kind == "train" and r.get("gpus") and not free_gpus(r):
            excluded.append((name, "all GPUs used by others"))
        else:
            ok.append((rank, -free_gpus(r) if kind == "train" else 0,
                       r["load"] / max(r["ncpu"], 1), name))
    ok.sort()
    return [n for *_, n in ok], excluded


# ---------- text output ----------
def memo(a, claim):
    if a.get("note"):
        return a["note"]
    if claim and claim.get("note") and not claim["note"].startswith("manual"):
        return claim["note"]
    return a["what"]


def progress_text(a):
    """Returns a one-line progress summary for a job ("" if none)."""
    p = a.get("progress") or {}
    out = []
    if a["kind"] == "SIM":
        if p:
            s = p["phase"]
            if p.get("elapsed") is not None:
                s += f" {fmt_dur(p['elapsed'])}" + (
                    f"/{fmt_dur(p['cap'])} cap ({p['frac'] * 100:.0f}%)"
                    if p.get("cap") else "")
            out.append(s)
        if a.get("run_eta") is not None:
            out.append(f"run ETA ~{fmt_dur(a['run_eta'])}"
                       f" (typical {fmt_dur(a['run_typical'])})")
        if a.get("batch"):
            b = a["batch"]
            s = f"batch {b['k']}/{b['n']}"
            if a.get("batch_eta") is not None:
                s += f" ETA ~{fmt_dur(a['batch_eta'])}"
            out.append(s)
    elif a["kind"] in STEP_KINDS and p.get("n"):
        s = f"{p['k']}/{p['n']} ({p['frac'] * 100:.0f}%)"
        if p.get("eta"):
            s += f" ETA ~{fmt_dur(p['eta'])}"
        out.append(s)
    if a.get("stall"):
        out.append(f"STALL: {a['stall']}")
    elif a.get("out_age") is not None and a["out_age"] > 600:
        out.append(f"no output for {fmt_dur(a['out_age'])}")
    return ", ".join(out)


def last_end_text(le):
    if not le:
        return ""
    s = (f"last job \"{(le.get('what') or '?')[:50]}\""
         f" {le.get('outcome', '?')} {fmt_dur(time.time() - le['t'])} ago")
    if le.get("outcome") == "FAIL" and le.get("why"):
        s += f" ({le['why'][:80]})"
    return s


def code_diff_text(r, n=3):
    d = (r.get("code") or {}).get("diff") or []
    if not d:
        return ""
    parts = []
    for x in d[:n]:
        others = sorted(set(x["others"].values()))
        parts.append(f"{x['key']} {x['mine']} vs {'/'.join(others)[:40]}")
    return f"CODE DRIFT {len(d)}: " + "; ".join(parts)


def is_human(c):
    """True for a claim a person made by hand (dashboard), not an agent."""
    return bool(c.get("human") or c.get("note") == "manual (dashboard)")


def holder_text(name, c, now=None):
    """Why `name` is not yours: another session, or a person by hand."""
    now = now or time.time()
    ago = fmt_dur(now - c["t"])
    if is_human(c):
        return (f"{name} is held by hand by {c['by']} (dashboard, {ago} ago):"
                " ask the user before using it")
    return (f"{name} is claimed by another session ({c['by']}): {c['note']}"
            f" ({ago} ago)")


def claim_text(c, act_memo=None):
    """Returns the CLAIMED ... text for --brief."""
    now = time.time()
    s = f"CLAIMED by {c['by']}"
    if is_human(c):
        s += " by hand"
    if c.get("owner") and c["owner"] == session_owner():
        s += " (you)"
    if c.get("note") and c["note"] != act_memo:
        s += f": {c['note']}"
    s += f" ({fmt_dur(now - c['t'])} ago"
    if not c.get("seen_busy"):
        s += ", nothing started yet"
        if c.get("start_by"):
            left = fmt_dur(max(0, c["start_by"] - now))
            s += f"; released in {left} if still nothing"
    return s + ")"


def brief(mon, names, cached, header=True, short=False):
    """Returns --brief output: header lines plus one line per server.

    Args:
        mon: Monitor with loaded results.
        names: Servers to show, in order.
        cached: Whether the data came from the cache (shown in the header).
        header: Include the "checked" and idle/busy summary lines.
        short: Leave out pid/command, GPU/CPU/MEM and detail lists.
    """
    res = mon.results
    claimed = {n for n in names if n in mon.claims}
    idle = [n for n in names if res[n]["status"] == "IDLE" and n not in claimed]
    busy = [
        f"{n}({res[n]['status']})" for n in names if res[n]["status"] in BUSY
    ]
    down = [n for n in names if res[n]["status"] == "DOWN"]
    age = int(mon.age() or 0)
    out = []
    checked = time.strftime("%H:%M:%S", time.localtime(mon.last_check))
    if header:
        head = (f"idle: {', '.join(idle) or 'none'}"
                f" | busy: {', '.join(busy) or 'none'}")
        if claimed:
            head += f" | claimed: {', '.join(sorted(claimed))}"
        if down:
            head += f" | down: {', '.join(down)}"
        if mon.waiters:
            kinds = [w["kind"] for w in mon.waiters.values()]
            head += " | waiting: " + ", ".join(
                f"{kinds.count(k)} {k}" for k in sorted(set(kinds)))
        out += [
            f"checked {checked} ({age}s ago{', cached' if cached else ''})",
            head
        ]
    w = max(len(n) for n in names) if names else 0
    for n in names:
        r = res[n]
        st = r["status"]
        since = fmt_dur(time.time() -
                        r["state_since"]) if r.get("state_since") else "-"
        line = f"{n:<{w}}  {st:<9} {since:>6}  "
        if st == "DOWN":
            out.append(line + r.get("error", ""))
            continue
        parts = []
        c = mon.claims.get(n)
        first_memo = None
        for i, a in enumerate(r["acts"]):
            m = memo(a, c if i == 0 else None)
            first_memo = first_memo or m
            pt = progress_text(a)
            who = f"{a['user']} " if TEAM and a.get("user") else ""
            if short:
                parts.append(f"{a['kind']} {who}\"{m}\"" +
                             (f" [{pt}]" if pt else ""))
            else:
                parts.append(
                    f"{a['kind']} {who}\"{m}\" (running {fmt_dur(a['since'])},"
                    f" pid {a['pid']}, "
                    f"cmd: {a.get('cmd', a['what'])})" +
                    (f" [{pt}]" if pt else ""))
        segs = ["; ".join(parts) or "-"]
        if c:
            segs.append(claim_text(c, first_memo))
        if st == "IDLE" and r.get(
                "last_end") and time.time() - r["last_end"]["t"] < 6 * 3600:
            segs.append(last_end_text(r["last_end"]))
        if not short:
            ng = len(r.get("gpus", []))
            others = r.get("busy_gpus") and r.get(
                "other_gpu_mem", 0) > 1000 and r.get("my_gpu_mem", 0) < 1000
            segs.append(f"GPU {r.get('busy_gpus', 0)}/{ng} busy" +
                        (" (others)" if others else "") if ng else "GPU -")
            if "load" in r:
                segs.append(f"CPU {r['load']:.1f}/{r['ncpu']}")
                segs.append(f"MEM {r['mem_avail'] / 1024:.0f}G free")
        low = low_disks(r)
        if low:
            segs.append("DISK LOW " + ", ".join(
                f"{d['mount']} {d['avail']}G free" for d in low))
        cd = code_diff_text(r, 1 if short else 3)
        if cd:
            segs.append(cd)
        if r.get("stale"):
            segs.append(f"STALE {len(r['stale'])}" +
                        ("" if short else ": " + "; ".join(
                            f"pid {s['pid']} {s['args'][:40]} ({s['why']})"
                            for s in r["stale"][:3])))
        if r.get("zombies", 0) >= 50:
            segs.append(f"ZOMBIES {r['zombies']}")
        if r.get("stale_data"):
            segs.append(f"last probe failed: {r.get('probe_error', '')}")
        out.append(line + " | ".join(segs))
    return "\n".join(out)


TSV_COLS = [
    "name", "status", "state_sec", "free", "claim_by", "claim_mine",
    "claim_note", "kind", "what", "pid", "progress", "eta_sec", "stall", "log",
    "last_outcome", "gpu_free", "gpu_total", "load", "ncpu", "mem_free_gb",
    "disk_low", "code_drift"
]


def tsv(mon, names, header=True):
    """Returns fixed-column TSV (TSV_COLS), one row per server."""
    me = session_owner()
    rows = [TSV_COLS] if header else []
    now = time.time()
    for n in names:
        r, c = mon.results[n], mon.claims.get(n)
        a = (r.get("acts") or [{}])[0]
        p = a.get("progress") or {}
        eta = p.get("eta") or a.get("batch_eta") or a.get("run_eta")
        mine = bool(c and claim_owner(c) == me)
        free = (r["status"] == "IDLE" and not r.get("stale_data") and
                (not c or mine) and (mine or not gpu_full(r)))
        le = r.get("last_end") or {}
        row = [
            n, r["status"],
            int(now - r["state_since"]) if r.get("state_since") else "",
            int(free), c["by"] if c else "",
            int(mine), c["note"] if c else "",
            a.get("kind", ""),
            memo(a, c) if a else "",
            a.get("pid", ""),
            progress_text(a) if a else "",
            int(eta) if eta else "",
            a.get("stall", ""),
            a.get("log", ""),
            le.get("outcome", ""),
            free_gpus(r) if r.get("gpus") else "",
            len(r.get("gpus", [])),
            r.get("load", ""),
            r.get("ncpu", ""),
            round(r["mem_avail"] / 1024) if "mem_avail" in r else "",
            ",".join(d["mount"] for d in low_disks(r)),
            len((r.get("code") or {}).get("diff") or [])
        ]
        rows.append(row)
    return "\n".join(
        "\t".join(re.sub(r"[\t\n]", " ", str(x)) for x in row) for row in rows)


def ensure_fresh(mon, max_age, fresh):
    mon.reload()
    age = mon.age()
    if fresh or age is None or age > max_age:
        mon.collect(block=True)
        mon.reload()
        return False
    return True


def main():
    """Entry point for the `serverclaim` command."""
    sub = sys.argv[1] if len(sys.argv) > 1 else None
    if sub == "init":
        return cmd_init(sys.argv[2:])
    if sub == "mode":
        return cmd_mode(sys.argv[2:])
    if sub == "mcp":
        from serverclaim import mcp  # pylint: disable=import-outside-toplevel
        return mcp.serve()
    if sub == "hook":
        from serverclaim import hook  # pylint: disable=import-outside-toplevel
        mode = sys.argv[2] if len(sys.argv) > 2 else setting("HOOK", "deny")
        return hook.main(mode=mode)
    if sub == "collector":
        return cmd_collector(sys.argv[2:])
    if sub == "doctor":
        from serverclaim import doctor  # pylint: disable=import-outside-toplevel
        return doctor.main(sys.argv[2:])
    if sub in ("pick", "wait", "claim", "note", "watch", "release", "claims",
               "code", "stats", "status", "log"):
        return main_sub(sub, sys.argv[2:])
    ap = argparse.ArgumentParser(
        description=USAGE, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--once",
                    action="store_true",
                    help="probe now and print one line per server")
    ap.add_argument("--json",
                    action="store_true",
                    help="print a snapshot as JSON")
    ap.add_argument("--tsv",
                    action="store_true",
                    help="one tab-separated row per server, fixed columns")
    ap.add_argument("--collect",
                    action="store_true",
                    help="probe and record once (cron)")
    ap.add_argument("--brief",
                    action="store_true",
                    help="one line per server (compact, for Claude/scripts)")
    ap.add_argument("--short",
                    action="store_true",
                    help="with --brief: memo, progress and warnings only")
    ap.add_argument("--wrap",
                    action="store_true",
                    help="with --brief in a terminal: wrap long lines instead"
                    " of cutting them at the terminal width")
    ap.add_argument("--no-header",
                    action="store_true",
                    help="with --brief/--tsv: server lines only")
    ap.add_argument(
        "--fresh",
        action="store_true",
        help="with --brief/--json: always probe, ignore cached snapshot")
    ap.add_argument("--max-age",
                    type=int,
                    default=90,
                    help="max cached snapshot age in seconds (default 90)")
    ap.add_argument(
        "servers",
        nargs="*",
        help="only these servers (name, alias, number, ssh host; commas ok)")
    ap.add_argument("--config", default=None)
    args = ap.parse_args()

    cfg = load_cfg(args.config)
    mon = Monitor(cfg)
    if args.collect:
        mon.collect(block=False)
        return
    if args.brief or args.once or args.json or args.tsv or args.short:
        cached = ensure_fresh(mon, args.max_age, args.fresh or args.once)
        names = resolve(cfg, args.servers) if args.servers else mon.names
        if args.json:
            print(
                json.dumps(dict(checked=mon.last_check,
                                claims=mon.claims,
                                waiters=mon.waiters,
                                results={
                                    n: {
                                        k: v
                                        for k, v in mon.results[n].items()
                                        if k not in ("top", "gpu_procs")
                                    } | {
                                        "host":
                                            next(
                                                s.get("host")
                                                for s in cfg["servers"]
                                                if s["name"] == n)
                                    } for n in names
                                }),
                           indent=1,
                           default=str))
        elif args.tsv:
            print(tsv(mon, names, not args.no_header))
        else:
            text = brief(mon,
                         names,
                         cached,
                         header=not args.no_header,
                         short=args.short)
            if sys.stdout.isatty() and not args.wrap:
                text = fit_width(text, shutil.get_terminal_size().columns)
            print(text)
        return
    # Textual loads only when the dashboard runs.
    from serverclaim import dashboard  # pylint: disable=import-outside-toplevel
    dashboard.run_dashboard(cfg)


def cron_line():
    exe = shutil.which("serverclaim") or f"{sys.executable} -m serverclaim"
    return ("* * * * * flock -n /tmp/serverclaim-collect.lock"
            f" {exe} --collect >/dev/null 2>&1")


def set_mode(cfg, mode, cache_dir=None, users=None):
    """Sets cfg["mode"] (and the team block) in place."""
    if mode == "team":
        team = dict(cfg.get("team") or {})
        if cache_dir:
            team["cache_dir"] = cache_dir
        if users:
            team["users"] = "*" if users == "*" else [
                u.strip() for u in users.split(",") if u.strip()
            ]
        if not team.get("cache_dir") or team[
                "cache_dir"] == "/shared/serverclaim" and not cache_dir:
            sys.exit("team mode needs --cache-dir DIR: a directory every member"
                     " can read and write")
        team.setdefault("users", "*")
        cfg["team"] = team
    cfg["mode"] = mode
    return cfg


def cmd_init(argv):
    """`serverclaim init`: writes servers.json from the example."""
    ap = argparse.ArgumentParser(
        prog="serverclaim init",
        description="create ~/.config/serverclaim/servers.json")
    ap.add_argument("--mode", choices=MODES, default="personal")
    ap.add_argument(
        "--cache-dir",
        help="team mode: shared directory for the cache, claims and wait queue")
    ap.add_argument(
        "--users",
        help='team mode: whose jobs count, comma-separated or "*" (default "*")'
    )
    ap.add_argument("--force",
                    action="store_true",
                    help="overwrite an existing servers.json")
    ap.add_argument("--from-ssh-config",
                    nargs="?",
                    const="~/.ssh/config",
                    metavar="PATH",
                    help="hosts from an ssh config (default ~/.ssh/config)")
    ap.add_argument("--hosts",
                    help="with --from-ssh-config: only these aliases, comma-"
                    "separated")
    args = ap.parse_args(argv)
    dst = pathlib.Path(setting("CONFIG") or CONF_DIR / "servers.json")
    if dst.exists() and not args.force:
        sys.exit(
            f"{dst} exists; use `serverclaim mode {args.mode}` to switch modes,"
            " or --force to start over")
    cfg = json.loads(
        (HERE / "servers.example.json").read_text(encoding="utf-8"))
    cfg = set_mode(cfg, args.mode, args.cache_dir, args.users)
    if args.from_ssh_config:
        from serverclaim import install  # pylint: disable=import-outside-toplevel
        only = set(args.hosts.split(",")) if args.hosts else None
        cfg["servers"] = install.servers_from_ssh(
            only, os.path.expanduser(args.from_ssh_config))
        print(f"{len(cfg['servers']) - 1} hosts from {args.from_ssh_config}:"
              f" {', '.join(s['name'] for s in cfg['servers'][1:]) or '-'}")
    if args.mode == "personal":
        cfg.pop("team", None)
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {dst} ({args.mode} mode). Next:")
    print("  1. edit the hosts (ssh key auth; host null = this machine);"
          " give sim_rank / train_rank to the hosts `pick` may offer")
    print(f"  2. optional rule overrides: {dst.parent / 'rules.json'}"
          f" (defaults: {DEFAULT_RULES})")
    who = ("one member (whose ssh keys reach every host)"
           if args.mode == "team" else "you")
    print(f"  3. probe every minute ({who}): serverclaim collector install")
    return 0


def cmd_collector(argv):
    """`serverclaim collector install|uninstall|status`."""
    from serverclaim import install  # pylint: disable=import-outside-toplevel
    ap = argparse.ArgumentParser(
        prog="serverclaim collector",
        description="probe every minute: systemd user timer, else crontab")
    ap.add_argument("action",
                    choices=["install", "uninstall", "status"],
                    nargs="?",
                    default="status")
    ap.add_argument("--cron",
                    action="store_true",
                    help="use crontab even where systemd is available")
    args = ap.parse_args(argv)
    if args.action == "install":
        msgs = install.install(use_cron=args.cron)
    elif args.action == "uninstall":
        msgs = install.uninstall()
    else:
        msgs = install.status()
    print("\n".join(msgs))
    return 0


def cmd_mode(argv):
    """`serverclaim mode`: prints or switches personal / team mode."""
    ap = argparse.ArgumentParser(
        prog="serverclaim mode",
        description="show or switch personal / team mode")
    ap.add_argument("mode", nargs="?", choices=MODES)
    ap.add_argument(
        "--cache-dir",
        help="team mode: shared directory for the cache, claims and wait queue")
    ap.add_argument("--users",
                    help='team mode: whose jobs count, comma-separated or "*"')
    ap.add_argument("--config", default=None)
    args = ap.parse_args(argv)
    path = find_config(args.config)
    if not path.exists():
        sys.exit(f"config not found: {path}; run `serverclaim init`")
    cfg = json.loads(path.read_text(encoding="utf-8"))
    if not args.mode:
        mode = cfg.get("mode", "personal")
        team = cfg.get("team") or {}
        print(mode + (
            f"  cache {team.get('cache_dir')}  users {team.get('users', '*')}"
            if mode == "team" else
            f"  cache {pathlib.Path.home() / '.cache' / 'serverclaim'}"))
        return 0
    cfg = set_mode(cfg, args.mode, args.cache_dir, args.users)
    path.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n",
                    encoding="utf-8")
    print(f"{path}: mode = {args.mode}" +
          (f", cache {cfg['team']['cache_dir']}, users {cfg['team']['users']}"
           if args.mode == "team" else ""))
    if args.mode == "team":
        print("claims and the wait queue now live in the shared cache;"
              " only one member should run the collector cron")
    return 0


def cmd_wait(mon, cfg, args):
    """Queues for a free server of this kind, then claims it (FIFO)."""
    del cfg  # Same signature as the other cmd_* functions.
    wid = f"{socket.gethostname()}:{os.getpid()}"
    by = args.by or default_by()
    deadline = time.time() + args.timeout * 3600
    with file_lock(CLAIMS_LOCK):
        w = live_waiters()
        w[wid] = dict(kind=args.kind,
                      t=time.time(),
                      by=by,
                      owner=session_owner(),
                      note=args.claim,
                      host=socket.gethostname(),
                      pid=os.getpid())
        write_json(WAITERS, w)
    last_msg = None
    try:
        while True:
            ensure_fresh(mon, 90, False)
            order, excluded = rank_servers(mon, args.kind)
            with file_lock(CLAIMS_LOCK):
                w = live_waiters()
                queue = sorted(
                    (k for k, v in w.items() if v["kind"] == args.kind),
                    key=lambda k: w[k]["t"])
            pos = queue.index(wid) if wid in queue else 0
            if pos < len(order):
                code, msgs = do_claim(mon, order[pos], args.claim, by,
                                      args.hours, True, False)
                if code == 0:
                    print("\n".join(msgs), flush=True)
                    print(f"server: {order[pos]}", flush=True)
                    return 0
            if time.time() > deadline:
                print(f"timed out after {args.timeout:g}h waiting for a"
                      f" {args.kind} server (queue position {pos + 1})")
                for n, why in excluded:
                    print(f"  {n}: {why}")
                return 1
            busy = "; ".join(
                f"{n}: {why}" for n, why in excluded if "not set up" not in why)
            ahead = f"{len(order)} free, taken by sessions ahead in the queue"
            msg = (f"waiting for a {args.kind} server: queue position"
                   f" {pos + 1}/{len(queue)}; " + (busy or ahead))
            if msg != last_msg:
                print(time.strftime("%H:%M ") + msg[:400], flush=True)
                last_msg = msg
            time.sleep(args.interval)
    finally:
        with file_lock(CLAIMS_LOCK):
            w = read_json(WAITERS, {})
            if w.pop(wid, None) is not None:
                write_json(WAITERS, w)


def cmd_watch(mon, cfg, args):
    """Blocks until the job on SERVER ends or stalls.

    Returns:
        EXIT_OK / EXIT_FAIL / EXIT_UNKNOWN on end, EXIT_STALL on stall,
        EXIT_TIMEOUT on timeout.
    """
    name = resolve_one(cfg, args.server)
    t0 = time.time()
    deadline = t0 + args.timeout * 3600
    grace = t0 + args.grace * 60
    ensure_fresh(mon, 90, False)
    seen_busy = mon.results[name]["status"] in BUSY
    print(f"watching {name} ({mon.results[name]['status']})", flush=True)
    while True:
        mon.reload()
        for e in mon.events:
            if e["name"] != name or e["t"] < t0:
                continue
            if e.get("new") == "IDLE" and e.get("old") in BUSY:
                print(end_text(name, e))
                return {
                    "OK": EXIT_OK,
                    "FAIL": EXIT_FAIL
                }.get(e.get("outcome"), EXIT_UNKNOWN)
            if e.get("new") == "STALL" and not args.ignore_stall:
                print(f"{name}: {e['old']} \"{e.get('what')}\" looks stalled:"
                      f" {e['why']}" +
                      (f"  log: {e['log']}" if e.get("log") else ""))
                return EXIT_STALL
        st = mon.results[name]["status"]
        seen_busy = seen_busy or st in BUSY
        if not seen_busy and time.time() > grace and name not in mon.claims:
            print(
                f"{name}: nothing ran within {args.grace:g} min (status {st})")
            return EXIT_UNKNOWN
        if time.time() > deadline:
            print(f"timed out after {args.timeout:g}h; {name} is {st}")
            return EXIT_TIMEOUT
        if mon.age() is None or mon.age() > 150:
            ensure_fresh(mon, 90, False)  # cron not running: probe ourselves
        time.sleep(args.interval)


def cmd_code(mon, cfg):
    """`serverclaim code`: prints code versions per server, DIFF marked."""
    mon.reload()
    items = cfg["rules"].get("code", {}).get("items", [])
    if not items:
        print("no code items configured (rules.json: code.items);"
              f" config dir {CONF_DIR}")
        return 0
    rows = {n: (mon.results[n].get("code") or {}) for n in mon.names}
    keys = sorted({k for c in rows.values() for k in (c.get("vals") or {})})
    t = next((c.get("t") for c in rows.values() if c.get("t")), None)
    print(f"checked {fmt_dur(time.time() - t) + ' ago' if t else 'never'}")
    names = [n for n in mon.names if rows[n].get("vals") is not None]
    for k in keys:
        vals = {n: rows[n]["vals"].get(k, "-") for n in names}
        present = {v for v in vals.values() if v != "-"}
        flag = "DIFF " if len(present) > 1 else "     "
        print(f"{flag}{k}")
        for n in names:
            print(f"        {n:<16} {vals[n]}")
    return 0


def queued_for(mon, name):
    """Returns the `by` of another session's waiter that `wait` would give
    `name` to next, or None."""
    me = session_owner()
    with file_lock(CLAIMS_LOCK):
        w = live_waiters()
    for kind in ("sim", "train"):
        queue = sorted((v for v in w.values() if v["kind"] == kind),
                       key=lambda v: v["t"])
        if not queue:
            continue
        order, _ = rank_servers(mon, kind)
        if name in order and order.index(name) < len(queue):
            v = queue[order.index(name)]
            if (v.get("owner") or v["by"]) != me:
                return v["by"]
    return None


def status_of(mon, name):
    """Returns (word, reason, text, exit code) for `serverclaim status`.

    word: IDLE / MINE (0), BUSY / DOWN (1), RESERVED (2). reason: the job
    kind, GPU-FULL, CLAIMED or QUEUED.
    """
    r, c = mon.results[name], mon.claims.get(name)
    mine = bool(c and claim_owner(c) == session_owner())
    acts = r.get("acts") or []
    job = ""
    if acts:
        job = f'"{acts[0]["what"][:60]}"'
        prog = progress_text(acts[0])
        job += f" {prog}" if prog else ""
    if r["status"] == "DOWN" or r.get("stale_data"):
        return "DOWN", "", r.get("probe_error", ""), EXIT_BUSY
    if c and not mine:
        return "RESERVED", "CLAIMED", holder_text(name, c), EXIT_CLAIMED
    if r["status"] in BUSY:
        kind = "TRAIN" if r["status"] == "SIM+TRAIN" else r["status"]
        return ("MINE", kind, job, 0) if mine else ("BUSY", kind, job,
                                                    EXIT_BUSY)
    if mine:
        return "MINE", "", "claimed by you, nothing running", 0
    waiter = queued_for(mon, name)
    if waiter:
        return ("RESERVED", "QUEUED", f"{waiter} is next in the wait queue",
                EXIT_CLAIMED)
    gpus = r.get("gpus") or []
    if gpu_full(r):
        users = sorted({u for g in gpus for u in (g.get("users") or [])})
        return ("BUSY", "GPU-FULL", f"{len(gpus)}/{len(gpus)} GPUs used" +
                (f" by {', '.join(users)}" if users else ""), EXIT_BUSY)
    return "IDLE", "", "", 0


def cmd_status(mon, cfg, args):
    """Prints `WORD [REASON [TEXT]]` per server, tab-separated.

    Returns:
        0 if all are usable by you, EXIT_BUSY if any is busy or down,
        EXIT_CLAIMED if any is reserved by another session.
    """
    names = resolve_each(cfg, args.server)
    ensure_fresh(mon, 90, False)
    worst = 0
    for n in names:
        word, reason, text, code = status_of(mon, n)
        cols = [word] + ([reason, text] if text else [reason] if reason else [])
        print("\t".join([n] + cols if len(names) > 1 else cols))
        worst = max(worst, code)
    return worst


def cmd_log(mon, cfg, args):
    """Tails the log of the job on SERVER (or of the last finished one)."""
    name = resolve_one(cfg, args.server)
    ensure_fresh(mon, 90, False)
    host = next(s.get("host") for s in cfg["servers"] if s["name"] == name)
    r = mon.results[name]
    acts = [a for a in r.get("acts", []) if a.get("log")]
    if args.pid:
        acts = [a for a in acts if a["pid"] == args.pid]
    src = None
    if acts:
        a = acts[0]
        src = dict(
            log=a["log"],
            cid=a.get("cid"),
            what=
            f"{a['kind']} \"{memo(a, mon.claims.get(name))}\" pid {a['pid']}")
    elif (r.get("last_end") or {}).get("log") and not args.pid:
        le = r["last_end"]
        src = dict(log=le["log"],
                   cid=le.get("cid"),
                   what=f"last job \"{le.get('what')}\" ({le.get('outcome')})")
    if not src:
        print(f"{name}: no job with a log" +
              (f" (pid {args.pid})" if args.pid else "") +
              f"; status {r['status']}")
        return 1
    tail = f"tail -n {int(args.n)} {shlex.quote(src['log'])}"
    if src.get("cid"):
        tail = (f"docker exec {shlex.quote(src['cid'])} {tail} 2>/dev/null"
                f" || {tail}")
    print(f"== {name}: {src['what']}  {src['log']}" +
          (f" [container {src['cid']}]" if src.get("cid") else ""))
    p = run_script(host, tail + "\n", timeout=20)
    sys.stdout.write(p.stdout or p.stderr)
    return 0 if p.stdout else 1


def main_sub(sub, argv):
    """Runs a subcommand (pick, wait, claim, ...); returns its exit code."""
    ap = argparse.ArgumentParser(prog=f"serverclaim {sub}")
    ap.add_argument("--config", default=None)
    hosts_help = ("server name, alias, number or ssh host;"
                  " comma-separated for several (all or nothing)")
    if sub == "pick":
        ap.add_argument("kind", choices=["sim", "train"])
        ap.add_argument("--claim",
                        metavar="NOTE",
                        help="claim the picked server with this note")
        ap.add_argument("--by", default=None)
        ap.add_argument("--hours", type=float, default=12)
    elif sub == "wait":
        ap.add_argument("kind", choices=["sim", "train"])
        ap.add_argument("--claim",
                        metavar="NOTE",
                        required=True,
                        help="note for the claim taken when a server frees up")
        ap.add_argument("--by", default=None)
        ap.add_argument("--hours",
                        type=float,
                        default=12,
                        help="claim expiry (default 12)")
        ap.add_argument("--timeout",
                        type=float,
                        default=12,
                        help="give up after this many hours (default 12)")
        ap.add_argument("--interval",
                        type=float,
                        default=30,
                        help="seconds between checks (default 30)")
    elif sub == "claim":
        ap.add_argument("server", help=hosts_help)
        ap.add_argument("note")
        ap.add_argument("--by", default=None)
        ap.add_argument("--hours",
                        type=float,
                        default=12,
                        help="expire after this many hours (default 12)")
        ap.add_argument(
            "--grace",
            type=float,
            default=None,
            help=("release if no job starts within this many minutes"
                  " (default from rules, 0 = never)"))
        ap.add_argument("--keep",
                        action="store_true",
                        help="don't auto-release when the job ends")
        ap.add_argument("--force",
                        action="store_true",
                        help="claim even if busy or claimed by another session")
    elif sub == "note":
        ap.add_argument("server", help=hosts_help)
        ap.add_argument("note")
        ap.add_argument("--by", default=None)
        ap.add_argument("--force",
                        action="store_true",
                        help="even if another session holds the claim")
    elif sub == "watch":
        ap.add_argument("server")
        ap.add_argument("--timeout",
                        type=float,
                        default=24,
                        help="hours (default 24)")
        ap.add_argument("--interval", type=float, default=30)
        ap.add_argument("--grace",
                        type=float,
                        default=10,
                        help="minutes to wait for a job to appear (default 10)")
        ap.add_argument("--ignore-stall",
                        action="store_true",
                        help="keep watching through stalls")
    elif sub == "release":
        ap.add_argument("server", help=hosts_help)
        ap.add_argument("--force",
                        action="store_true",
                        help="release another session's claim")
    elif sub == "status":
        ap.add_argument("server", help=hosts_help)
    elif sub == "log":
        ap.add_argument("server")
        ap.add_argument("pid", nargs="?", type=int)
        ap.add_argument("-n", type=int, default=40, help="lines (default 40)")
    elif sub == "stats":
        ap.add_argument("--hours", type=float, default=12)
    args = ap.parse_args(argv)
    cfg = load_cfg(args.config)
    mon = Monitor(cfg)

    if sub == "claims":
        mon.reload()
        me = session_owner()
        if not mon.claims:
            print("no claims")
        for n, c in mon.claims.items():
            print(f"{n}: {c['by']}{' (you)' if claim_owner(c) == me else ''}:"
                  f" {c['note']} ({fmt_dur(time.time() - c['t'])} ago,"
                  f" expires in {fmt_dur(c['expires'] - time.time())}"
                  f"{', auto-release' if c.get('auto', True) else ''}"
                  f"{'' if c.get('seen_busy') else ', nothing started yet'})")
        with file_lock(CLAIMS_LOCK):
            w = live_waiters()
        for i, (k, v) in enumerate(sorted(w.items(), key=lambda x: x[1]["t"])):
            print(f"waiting #{i + 1} {v['kind']}: {v['by']}: {v['note']}"
                  f" ({fmt_dur(time.time() - v['t'])})")
        return 0
    if sub == "release":
        code = 0
        for name in resolve_each(cfg, args.server):
            c_, _, msg = do_release(name, force=args.force)
            print(msg)
            code = max(code, c_)
        return code
    if sub == "stats":
        mon.reload()
        win = args.hours * 3600
        for n in mon.names:
            u, k = mon.utilization(n, win)
            print(f"{n:<14} " +
                  (f"busy {u * 100:5.1f}%  ({k} samples / {args.hours:g}h)"
                   if u is not None else "no data"))
        return 0
    if sub == "code":
        return cmd_code(mon, cfg)
    if sub == "watch":
        return cmd_watch(mon, cfg, args)
    if sub == "wait":
        return cmd_wait(mon, cfg, args)
    if sub == "status":
        return cmd_status(mon, cfg, args)
    if sub == "log":
        return cmd_log(mon, cfg, args)

    ensure_fresh(mon, 90, False)
    if sub == "note":
        # memo for a job that is already running; ends with the job. Never
        # overrides another session's claim.
        names = resolve_each(cfg, args.server)
        code, msgs = do_claim(mon,
                              names,
                              args.note,
                              args.by or default_by(),
                              12,
                              True,
                              args.force,
                              grace=0,
                              allow_busy=True)
        print("\n".join(msgs))
        return code
    if sub == "claim":
        names = resolve_each(cfg, args.server)
        code, msgs = do_claim(mon,
                              names,
                              args.note,
                              args.by or default_by(),
                              args.hours,
                              not args.keep,
                              args.force,
                              grace=args.grace)
        print("\n".join(msgs))
        for name in names if code == 0 else []:
            cd = code_diff_text(mon.results[name])
            if cd:
                print(f"  warning on {name}: {cd}")
        return code
    # pick
    order, excluded = rank_servers(mon, args.kind)
    with file_lock(CLAIMS_LOCK):
        nwait = sum(
            1 for v in live_waiters().values() if v["kind"] == args.kind)
    if not order:
        print(f"no free server for {args.kind}" +
              (f" ({nwait} already waiting)" if nwait else "") +
              f"; queue with `serverclaim wait {args.kind} --claim ...`")
        for n, why in excluded:
            print(f"  {n}: {why}")
        return 1
    best = order[0]
    note = next((s.get(f"{args.kind}_note")
                 for s in cfg["servers"]
                 if s["name"] == best), None)
    print(f"best for {args.kind}: {best}" + (f"  ({note})" if note else ""))
    if len(order) > 1:
        print(f"  also free: {', '.join(order[1:])}")
    for n, why in excluded:
        print(f"  {n}: {why}")
    cd = code_diff_text(mon.results[best])
    if cd:
        print(f"  warning on {best}: {cd}")
    if args.claim:
        # sessions already queued in `wait` go first
        if nwait >= len(order):
            print(f"{nwait} session(s) are already waiting for {args.kind};"
                  f" join with `serverclaim wait {args.kind} --claim ...`")
            return 1
        best = order[nwait]
        code, msgs = do_claim(mon, best, args.claim, args.by or default_by(),
                              args.hours, True, False)
        print("\n".join(msgs))
        if code == 0:
            print(f"server: {best}")
        return code
    return 0


if __name__ == "__main__":
    sys.exit(main() or 0)
