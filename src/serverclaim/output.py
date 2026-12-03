"""Text output: --brief, --tsv and the job summary lines."""
import re
import time

from serverclaim import analyze
from serverclaim import claims
from serverclaim import config
from serverclaim import fmt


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
                s += f" {fmt.fmt_dur(p['elapsed'])}" + (
                    f"/{fmt.fmt_dur(p['cap'])} cap ({p['frac'] * 100:.0f}%)"
                    if p.get("cap") else "")
            out.append(s)
        if a.get("run_eta") is not None:
            out.append(f"run ETA ~{fmt.fmt_dur(a['run_eta'])}"
                       f" (typical {fmt.fmt_dur(a['run_typical'])})")
        if a.get("batch"):
            b = a["batch"]
            s = f"batch {b['k']}/{b['n']}"
            if a.get("batch_eta") is not None:
                s += f" ETA ~{fmt.fmt_dur(a['batch_eta'])}"
            out.append(s)
    elif a["kind"] in config.STEP_KINDS and p.get("n"):
        s = f"{p['k']}/{p['n']} ({p['frac'] * 100:.0f}%)"
        if p.get("eta"):
            s += f" ETA ~{fmt.fmt_dur(p['eta'])}"
        out.append(s)
    if a.get("stall"):
        out.append(f"STALL: {a['stall']}")
    elif a.get("out_age") is not None and a["out_age"] > 600:
        out.append(f"no output for {fmt.fmt_dur(a['out_age'])}")
    return ", ".join(out)


def last_end_text(le):
    if not le:
        return ""
    s = (f"last job \"{(le.get('what') or '?')[:50]}\""
         f" {le.get('outcome', '?')} {fmt.fmt_dur(time.time() - le['t'])} ago")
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
    ago = fmt.fmt_dur(now - c["t"])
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
    if c.get("owner") and c["owner"] == claims.session_owner():
        s += " (you)"
    if c.get("note") and c["note"] != act_memo:
        s += f": {c['note']}"
    s += f" ({fmt.fmt_dur(now - c['t'])} ago"
    if not c.get("seen_busy"):
        s += ", nothing started yet"
        if c.get("start_by"):
            left = fmt.fmt_dur(max(0, c["start_by"] - now))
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
        f"{n}({res[n]['status']})" for n in names
        if res[n]["status"] in config.BUSY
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
        since = fmt.fmt_dur(time.time() -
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
            who = f"{a['user']} " if config.TEAM and a.get("user") else ""
            if short:
                parts.append(f"{a['kind']} {who}\"{m}\"" +
                             (f" [{pt}]" if pt else ""))
            else:
                parts.append(f"{a['kind']} {who}\"{m}\" "
                             f"(running {fmt.fmt_dur(a['since'])},"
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
        low = analyze.low_disks(r)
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
    me = claims.session_owner()
    rows = [TSV_COLS] if header else []
    now = time.time()
    for n in names:
        r, c = mon.results[n], mon.claims.get(n)
        a = (r.get("acts") or [{}])[0]
        p = a.get("progress") or {}
        eta = p.get("eta") or a.get("batch_eta") or a.get("run_eta")
        mine = bool(c and claims.claim_owner(c) == me)
        free = (r["status"] == "IDLE" and not r.get("stale_data") and
                (not c or mine) and (mine or not analyze.gpu_full(r)))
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
            analyze.free_gpus(r) if r.get("gpus") else "",
            len(r.get("gpus", [])),
            r.get("load", ""),
            r.get("ncpu", ""),
            round(r["mem_avail"] / 1024) if "mem_avail" in r else "",
            ",".join(d["mount"] for d in analyze.low_disks(r)),
            len((r.get("code") or {}).get("diff") or [])
        ]
        rows.append(row)
    return "\n".join(
        "\t".join(re.sub(r"[\t\n]", " ", str(x)) for x in row) for row in rows)
