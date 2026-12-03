#!/usr/bin/env python3
"""serverclaim command line: argument parsing and subcommands.

Every reader uses the cache written by `serverclaim --collect` (cron); USAGE
below is the --help text.
"""
import argparse
import json
import os
import pathlib
import shlex
import shutil
import socket
import sys
import time

from serverclaim import analyze
from serverclaim import claims
from serverclaim import config
from serverclaim import fmt
from serverclaim import monitor
from serverclaim import notify
from serverclaim import output
from serverclaim import probe
from serverclaim import store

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
        mode = sys.argv[2] if len(sys.argv) > 2 else config.setting(
            "HOOK", "deny")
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

    cfg = config.load_cfg(args.config)
    mon = monitor.Monitor(cfg)
    if args.collect:
        mon.collect(block=False)
        return
    if args.brief or args.once or args.json or args.tsv or args.short:
        cached = ensure_fresh(mon, args.max_age, args.fresh or args.once)
        names = claims.resolve(cfg, args.servers) if args.servers else mon.names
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
            print(output.tsv(mon, names, not args.no_header))
        else:
            text = output.brief(mon,
                                names,
                                cached,
                                header=not args.no_header,
                                short=args.short)
            if sys.stdout.isatty() and not args.wrap:
                text = fmt.fit_width(text, shutil.get_terminal_size().columns)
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
    ap.add_argument("--mode", choices=config.MODES, default="personal")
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
    dst = pathlib.Path(
        config.setting("CONFIG") or config.CONF_DIR / "servers.json")
    if dst.exists() and not args.force:
        sys.exit(
            f"{dst} exists; use `serverclaim mode {args.mode}` to switch modes,"
            " or --force to start over")
    cfg = json.loads(
        (config.HERE / "servers.example.json").read_text(encoding="utf-8"))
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
          f" (defaults: {config.DEFAULT_RULES})")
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
    ap.add_argument("mode", nargs="?", choices=config.MODES)
    ap.add_argument(
        "--cache-dir",
        help="team mode: shared directory for the cache, claims and wait queue")
    ap.add_argument("--users",
                    help='team mode: whose jobs count, comma-separated or "*"')
    ap.add_argument("--config", default=None)
    args = ap.parse_args(argv)
    path = config.find_config(args.config)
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
    by = args.by or claims.default_by()
    deadline = time.time() + args.timeout * 3600
    with store.file_lock(config.CLAIMS_LOCK):
        w = claims.live_waiters()
        w[wid] = dict(kind=args.kind,
                      t=time.time(),
                      by=by,
                      owner=claims.session_owner(),
                      note=args.claim,
                      host=socket.gethostname(),
                      pid=os.getpid())
        store.write_json(config.WAITERS, w)
    last_msg = None
    try:
        while True:
            ensure_fresh(mon, 90, False)
            order, excluded = claims.rank_servers(mon, args.kind)
            with store.file_lock(config.CLAIMS_LOCK):
                w = claims.live_waiters()
                queue = sorted(
                    (k for k, v in w.items() if v["kind"] == args.kind),
                    key=lambda k: w[k]["t"])
            pos = queue.index(wid) if wid in queue else 0
            if pos < len(order):
                code, msgs = claims.do_claim(mon, order[pos], args.claim, by,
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
        with store.file_lock(config.CLAIMS_LOCK):
            w = store.read_json(config.WAITERS, {})
            if w.pop(wid, None) is not None:
                store.write_json(config.WAITERS, w)


def cmd_watch(mon, cfg, args):
    """Blocks until the job on SERVER ends or stalls.

    Returns:
        EXIT_OK / EXIT_FAIL / EXIT_UNKNOWN on end, EXIT_STALL on stall,
        EXIT_TIMEOUT on timeout.
    """
    name = claims.resolve_one(cfg, args.server)
    t0 = time.time()
    deadline = t0 + args.timeout * 3600
    grace = t0 + args.grace * 60
    ensure_fresh(mon, 90, False)
    seen_busy = mon.results[name]["status"] in config.BUSY
    print(f"watching {name} ({mon.results[name]['status']})", flush=True)
    while True:
        mon.reload()
        for e in mon.events:
            if e["name"] != name or e["t"] < t0:
                continue
            if e.get("new") == "IDLE" and e.get("old") in config.BUSY:
                print(notify.end_text(name, e))
                return {
                    "OK": config.EXIT_OK,
                    "FAIL": config.EXIT_FAIL
                }.get(e.get("outcome"), config.EXIT_UNKNOWN)
            if e.get("new") == "STALL" and not args.ignore_stall:
                print(f"{name}: {e['old']} \"{e.get('what')}\" looks stalled:"
                      f" {e['why']}" +
                      (f"  log: {e['log']}" if e.get("log") else ""))
                return config.EXIT_STALL
        st = mon.results[name]["status"]
        seen_busy = seen_busy or st in config.BUSY
        if not seen_busy and time.time() > grace and name not in mon.claims:
            print(
                f"{name}: nothing ran within {args.grace:g} min (status {st})")
            return config.EXIT_UNKNOWN
        if time.time() > deadline:
            print(f"timed out after {args.timeout:g}h; {name} is {st}")
            return config.EXIT_TIMEOUT
        if mon.age() is None or mon.age() > 150:
            ensure_fresh(mon, 90, False)  # cron not running: probe ourselves
        time.sleep(args.interval)


def cmd_code(mon, cfg):
    """`serverclaim code`: prints code versions per server, DIFF marked."""
    mon.reload()
    items = cfg["rules"].get("code", {}).get("items", [])
    if not items:
        print("no code items configured (rules.json: code.items);"
              f" config dir {config.CONF_DIR}")
        return 0
    rows = {n: (mon.results[n].get("code") or {}) for n in mon.names}
    keys = sorted({k for c in rows.values() for k in (c.get("vals") or {})})
    t = next((c.get("t") for c in rows.values() if c.get("t")), None)
    print(f"checked {fmt.fmt_dur(time.time() - t) + ' ago' if t else 'never'}")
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
    me = claims.session_owner()
    with store.file_lock(config.CLAIMS_LOCK):
        w = claims.live_waiters()
    for kind in ("sim", "train"):
        queue = sorted((v for v in w.values() if v["kind"] == kind),
                       key=lambda v: v["t"])
        if not queue:
            continue
        order, _ = claims.rank_servers(mon, kind)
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
    mine = bool(c and claims.claim_owner(c) == claims.session_owner())
    acts = r.get("acts") or []
    job = ""
    if acts:
        job = f'"{acts[0]["what"][:60]}"'
        prog = output.progress_text(acts[0])
        job += f" {prog}" if prog else ""
    if r["status"] == "DOWN" or r.get("stale_data"):
        return "DOWN", "", r.get("probe_error", ""), config.EXIT_BUSY
    if c and not mine:
        return "RESERVED", "CLAIMED", output.holder_text(name,
                                                         c), config.EXIT_CLAIMED
    if r["status"] in config.BUSY:
        kind = "TRAIN" if r["status"] == "SIM+TRAIN" else r["status"]
        return ("MINE", kind, job, 0) if mine else ("BUSY", kind, job,
                                                    config.EXIT_BUSY)
    if mine:
        return "MINE", "", "claimed by you, nothing running", 0
    waiter = queued_for(mon, name)
    if waiter:
        return ("RESERVED", "QUEUED", f"{waiter} is next in the wait queue",
                config.EXIT_CLAIMED)
    gpus = r.get("gpus") or []
    if analyze.gpu_full(r):
        users = sorted({u for g in gpus for u in (g.get("users") or [])})
        return ("BUSY", "GPU-FULL", f"{len(gpus)}/{len(gpus)} GPUs used" +
                (f" by {', '.join(users)}" if users else ""), config.EXIT_BUSY)
    return "IDLE", "", "", 0


def cmd_status(mon, cfg, args):
    """Prints `WORD [REASON [TEXT]]` per server, tab-separated.

    Returns:
        0 if all are usable by you, EXIT_BUSY if any is busy or down,
        EXIT_CLAIMED if any is reserved by another session.
    """
    names = claims.resolve_each(cfg, args.server)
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
    name = claims.resolve_one(cfg, args.server)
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
            f"{a['kind']} \"{output.memo(a, mon.claims.get(name))}\" pid {a['pid']}"
        )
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
    p = probe.run_script(host, tail + "\n", timeout=20)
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
    cfg = config.load_cfg(args.config)
    mon = monitor.Monitor(cfg)

    if sub == "claims":
        mon.reload()
        me = claims.session_owner()
        if not mon.claims:
            print("no claims")
        for n, c in mon.claims.items():
            print(
                f"{n}: {c['by']}{' (you)' if claims.claim_owner(c) == me else ''}:"
                f" {c['note']} ({fmt.fmt_dur(time.time() - c['t'])} ago,"
                f" expires in {fmt.fmt_dur(c['expires'] - time.time())}"
                f"{', auto-release' if c.get('auto', True) else ''}"
                f"{'' if c.get('seen_busy') else ', nothing started yet'})")
        with store.file_lock(config.CLAIMS_LOCK):
            w = claims.live_waiters()
        for i, (k, v) in enumerate(sorted(w.items(), key=lambda x: x[1]["t"])):
            print(f"waiting #{i + 1} {v['kind']}: {v['by']}: {v['note']}"
                  f" ({fmt.fmt_dur(time.time() - v['t'])})")
        return 0
    if sub == "release":
        code = 0
        for name in claims.resolve_each(cfg, args.server):
            c_, _, msg = claims.do_release(name, force=args.force)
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
        names = claims.resolve_each(cfg, args.server)
        code, msgs = claims.do_claim(mon,
                                     names,
                                     args.note,
                                     args.by or claims.default_by(),
                                     12,
                                     True,
                                     args.force,
                                     grace=0,
                                     allow_busy=True)
        print("\n".join(msgs))
        return code
    if sub == "claim":
        names = claims.resolve_each(cfg, args.server)
        code, msgs = claims.do_claim(mon,
                                     names,
                                     args.note,
                                     args.by or claims.default_by(),
                                     args.hours,
                                     not args.keep,
                                     args.force,
                                     grace=args.grace)
        print("\n".join(msgs))
        for name in names if code == 0 else []:
            cd = output.code_diff_text(mon.results[name])
            if cd:
                print(f"  warning on {name}: {cd}")
        return code
    # pick
    order, excluded = claims.rank_servers(mon, args.kind)
    with store.file_lock(config.CLAIMS_LOCK):
        nwait = sum(
            1 for v in claims.live_waiters().values() if v["kind"] == args.kind)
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
    cd = output.code_diff_text(mon.results[best])
    if cd:
        print(f"  warning on {best}: {cd}")
    if args.claim:
        # sessions already queued in `wait` go first
        if nwait >= len(order):
            print(f"{nwait} session(s) are already waiting for {args.kind};"
                  f" join with `serverclaim wait {args.kind} --claim ...`")
            return 1
        best = order[nwait]
        code, msgs = claims.do_claim(mon, best, args.claim, args.by or
                                     claims.default_by(), args.hours, True,
                                     False)
        print("\n".join(msgs))
        if code == 0:
            print(f"server: {best}")
        return code
    return 0


if __name__ == "__main__":
    sys.exit(main() or 0)
