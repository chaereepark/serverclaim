"""Turns one probe result into job kinds, progress, ETA and outcome."""
import os
import re

from serverclaim import config
from serverclaim import fmt
from serverclaim import probe

STEP_RE = re.compile(
    r"(?i)\b(?:epoch|ep|episode|iter(?:ation)?|step|run|batch|spec|job|item)\b"
    r"\D{0,4}(\d+)\s*/\s*(\d+)")
PYSCRIPT_RE = re.compile(r"^\S*python[\d.]*\s+(-u\s+)?\S+\.py\b")
DEFAULT_STALE_IGNORE = [
    "mcp", "claude", "codex", "jupyter", "ipykernel", "tensorboard",
    "http\\.server", "gnome", "ibus", "dbus", "snap/"
]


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
    for m in STEP_RE.finditer(fmt.clean(line)):
        pass
    if not m:
        return None
    k, n = int(m.group(1)), int(m.group(2))
    return (k, n) if 0 < n and k <= n else None


def sim_progress(log):
    """Returns the sim phase and progress from the last EVENT line, or None."""
    ev = fmt.clean(log.get("ev"))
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
    last = fmt.clean(log.get("last"))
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
        cpu_re = probe.rx(g["cpu_match"])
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
    stale_ignore = probe.rx(DEFAULT_STALE_IGNORE +
                            rules.get("stale_ignore", []))
    sim_re, train_re, build_re = probe.rx(d["sim"]), probe.rx(
        d["train"]), probe.rx(d["build"])
    eval_re, data_re = probe.rx(d.get("eval") or
                                []), probe.rx(d.get("data") or [])
    runner_re, launch_re, ignore_re, queue_re = probe.rx(d["runner"]), probe.rx(
        d["launch"]), probe.rx(d["ignore"]), probe.rx(d["queue"])
    stall_min = rules.get("stall_minutes", {})

    sec = probe.parse(raw)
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
        if not config.TEAM:
            return False
        return p["uid"] >= 1000 if config.TEAM["users"] == "*" else p[
            "user"] in config.TEAM["users"]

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
                     last=fmt.clean(lg["last"])[:240],
                     ev=fmt.clean(lg["ev"])[:240])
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
            a["stall"] = f"no {src} output for {fmt.fmt_dur(age)}"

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
            why = f"no output for {fmt.fmt_dur(lg['age'])}"
        elif p["cpu"] < 0.5:
            why = f"~0% CPU for {fmt.fmt_dur(p['etimes'])}"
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
    status = next((k for k in config.KINDS if k in kinds), "IDLE")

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
    fail, ok = probe.rx(rules["outcome"]["fail"]), probe.rx(
        rules["outcome"]["ok"])
    for line in reversed(
        [fmt.clean(l) for l in (text or "").splitlines() if l.strip()][-60:]):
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
