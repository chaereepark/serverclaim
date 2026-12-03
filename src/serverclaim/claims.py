"""Host name matching, claims, the wait queue and picking a host."""
import os
import re
import socket
import subprocess
import sys
import time

from serverclaim import analyze
from serverclaim import config
from serverclaim import output
from serverclaim import store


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
            sys.exit(config.EXIT_NAME)
        names += [h for h in hit if h not in names]
    if not names:
        print("no server given", file=sys.stderr)
        sys.exit(config.EXIT_NAME)
    return names


def resolve_one(cfg, q):
    names = resolve_each(cfg, q)
    if len(names) != 1:
        print(f"'{q}' is {len(names)} servers; give one", file=sys.stderr)
        sys.exit(config.EXIT_NAME)
    return names[0]


def default_by():
    """Human-readable label for a claim."""
    if config.setting("BY"):
        return config.setting("BY")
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
        short = f"claude-{sid[:8]}"
        return f"{user}/{short}" if config.TEAM else short
    return user


def session_owner():
    """Returns the identity that decides whether a claim is "mine"."""
    base = next((os.environ[k]
                 for k in ("SERVERCLAIM_OWNER", "SERVERMON_OWNER",
                           "CLAUDE_CODE_SESSION_ID", "CODEX_SESSION_ID")
                 if os.environ.get(k)), None) or default_by()
    # team: sessions on different machines/accounts must never collide
    if config.TEAM:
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
    with store.file_lock(config.CLAIMS_LOCK):
        claims = store.read_json(config.CLAIMS, {})
        for name in names:
            r = mon.results[name]
            cur = claims.get(name)
            live = cur and cur.get("expires", now + 1) > now
            mine = bool(live and claim_owner(cur) == owner)
            if live and not mine and not force:
                codes.append(config.EXIT_CLAIMED)
                msgs.append(output.holder_text(name, cur, now))
            elif r["status"] in config.BUSY and not (force or allow_busy or
                                                     mine):
                what = (r.get("acts") or [{}])[0].get("what", "")
                codes.append(config.EXIT_BUSY)
                msgs.append(f"{name} is busy ({r['status']}: {what[:60]})")
        if codes:
            if len(names) > 1:
                msgs.append("nothing claimed (all-or-nothing over"
                            f" {len(names)} servers)")
            return (config.EXIT_CLAIMED
                    if config.EXIT_CLAIMED in codes else config.EXIT_BUSY), msgs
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
            if mon.results[name]["status"] in config.BUSY or (
                    renew and cur.get("seen_busy")):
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
        store.write_json(config.CLAIMS, claims)
    store.append_lines(config.EVENTS, [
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
    with store.file_lock(config.CLAIMS_LOCK):
        claims = store.read_json(config.CLAIMS, {})
        c = claims.get(name)
        if c and not force and claim_owner(c) != (owner or session_owner()):
            return config.EXIT_CLAIMED, c, (
                f"{name} is claimed by another session ({c['by']}):"
                f" {c['note']}; --force to release")
        if c:
            del claims[name]
            store.write_json(config.CLAIMS, claims)
    if c:
        store.append_lines(config.EVENTS, [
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
    for e in store.read_jsonl(config.EVENTS)[-config.EVENTS_KEEP:]:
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
    w = store.read_json(config.WAITERS, {})
    me = socket.gethostname()
    keep = {
        k: v
        for k, v in w.items()
        if v.get("host") != me or pid_alive(v.get("pid", 0))
    }
    if keep != w:
        store.write_json(config.WAITERS, keep)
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
        elif kind == "train" and r.get("gpus") and not analyze.free_gpus(r):
            excluded.append((name, "all GPUs used by others"))
        else:
            ok.append((rank, -analyze.free_gpus(r) if kind == "train" else 0,
                       r["load"] / max(r["ncpu"], 1), name))
    ok.sort()
    return [n for *_, n in ok], excluded
