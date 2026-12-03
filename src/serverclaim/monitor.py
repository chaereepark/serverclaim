"""Monitor: collects every host, keeps state, history and events."""
from concurrent import futures
import getpass
import json
import re
import shlex
import statistics
import subprocess
import sys
import time

from serverclaim import analyze
from serverclaim import claims
from serverclaim import config
from serverclaim import fmt
from serverclaim import notify
from serverclaim import probe
from serverclaim import store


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
        for path, fn in ((config.LATEST, self._load_latest),
                         (config.HISTORY, self._load_history),
                         (config.EVENTS, self._load_events),
                         (config.CLAIMS, self._load_claims),
                         (config.WAITERS, self._load_waiters)):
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
        snap = store.read_json(config.LATEST, {})
        for n, r in snap.get("results", {}).items():
            if n in self.results:
                self.results[n] = r
        self.last_check = snap.get("t")

    def _load_history(self):
        cutoff = time.time() - config.HISTORY_KEEP_SEC
        hist = {n: [] for n in self.names}
        for h in store.read_jsonl(config.HISTORY):
            t = h.get("t")
            if isinstance(
                    t, (int, float)) and t >= cutoff and h.get("name") in hist:
                hist[h["name"]].append(h)
        self.history = hist

    def _load_events(self):
        self.events = store.read_jsonl(config.EVENTS)[-200:]

    def _load_claims(self):
        self.claims = store.read_json(config.CLAIMS, {})

    def _load_waiters(self):
        self.waiters = store.read_json(config.WAITERS, {})

    def age(self):
        return time.time() - self.last_check if self.last_check else None

    def utilization(self, name, window=config.HISTORY_KEEP_SEC):
        cutoff = time.time() - window
        hs = [
            h for h in self.history.get(name, [])
            if h["t"] >= cutoff and h["st"] not in ("DOWN", "?")
        ]
        if not hs:
            return None, 0
        return sum(h["st"] in config.BUSY for h in hs) / len(hs), len(hs)

    # ---------- writing ----------
    def collect(self, block=True):
        """Probes every host once and records the result.

        Args:
            block: Wait for another collector instead of skipping.

        Returns:
            False if skipped because another collect holds the lock.
        """
        with store.file_lock(config.COLLECT_LOCK, block) as got:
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
            r = analyze.analyze(probe.run_probe(s.get("host"), self.rules), cfg)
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
        samples = store.read_json(config.STATE, {}).get("_cpu",
                                                        {}).get(name, [])
        return samples[0][1] if samples else None

    def _collect_locked(self):
        """Probes, tracks state and writes the cache; COLLECT_LOCK held."""
        self.reload()
        state = store.read_json(config.STATE, {})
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
        store.write_json(config.STATE, state)
        store.write_json(config.LATEST, dict(t=now, results=self.results))
        store.append_lines(config.HISTORY, hist)
        store.append_lines(config.EVENTS, events)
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
        if st in config.BUSY:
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
                p = probe.run_script(server.get("host"), script, timeout=15)
                if p.stdout.strip():
                    text = text + "\n" + p.stdout
            except (OSError, subprocess.SubprocessError):
                pass
        res, line = analyze.judge(text, self.rules)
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
            if a["kind"] in config.STEP_KINDS and p.get("n"):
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
                    if only and s["name"] not in claims.resolve(self.cfg, only):
                        continue
                    path = re.sub(r"^~(?=/|$)", "$HOME", it["path"])
                    label = shlex.quote(it.get("label") or it["path"])
                    call = f"cv {label} \"{path}\""
                    if it.get("container"):
                        inner = probe.CODE_FN + call + "\n"
                        call = (f"docker exec {shlex.quote(it['container'])}"
                                f" bash -c {shlex.quote(inner)} 2>/dev/null")
                    calls.append(call)
                try:
                    p = probe.run_script(s.get("host"),
                                         probe.CODE_FN + "\n".join(calls) +
                                         "\n",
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
        """Expires, auto-releases and frees unused held; returns events."""
        events = []
        now = time.time()
        with store.file_lock(config.CLAIMS_LOCK):
            held = store.read_json(config.CLAIMS, {})
            changed = False
            for name in list(held):
                c = held[name]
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
                    del held[name]
                    changed = True
                    continue
                if st in config.BUSY and not c.get("seen_busy"):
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
                    del held[name]
                    changed = True
                    continue
                if st in config.BUSY and c.get("ended"):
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
                        del held[name]
                    else:
                        c["ended"] = now
                    changed = True
            if changed:
                store.write_json(config.CLAIMS, held)
        return events

    def _notify(self, events):
        """Runs the notify hook for job ends, stalls and unused claims."""
        for e in events:
            name = e["name"]
            text = None
            if e.get("new") == "IDLE" and e.get("old") in config.BUSY:
                text = notify.end_text(name, e)
            elif e.get("new") == "STALL":
                text = (
                    f"[serverclaim] {name}: {e['old']}"
                    f" \"{e.get('what') or '?'}\" looks stalled: {e['why']}" +
                    (f"  log: {e['log']}" if e.get("log") else ""))
            elif e.get("old") == "CLAIM" and e.get("new") in (
                    "expired", "unused") and e.get("never_started"):
                text = (
                    f"[serverclaim] {name}: claim \"{e.get('note')}\" released"
                    f" after {fmt.fmt_dur(e.get('dur'))}: no job was ever seen"
                    " running (launch failed, or not matched by the detect"
                    " patterns?)")
            if text and config.TEAM and e.get("user") not in (
                    None, getpass.getuser()):
                text = None  # team mode: only my own jobs pop up
            if text:
                done = [
                    x for x in (notify.desktop_notify(self.rules, text, e),
                                notify.run_hook(self.rules, text, e)) if x
                ]
                if done:
                    e["notified"] = ", ".join(done)

    def _trim(self):
        """Drops history older than HISTORY_KEEP_SEC and old events."""
        cutoff = time.time() - config.HISTORY_KEEP_SEC
        try:
            with config.HISTORY.open("rb") as f:
                head = f.readline()
            first = json.loads(head)["t"]
        except (OSError, ValueError, KeyError, TypeError):
            first = None  # unreadable first line: rewrite to repair
        if first is None or first < cutoff - 600:
            recs = store.read_jsonl(config.HISTORY)
            if recs or config.HISTORY.exists():
                store.write_lines(config.HISTORY, [
                    h for h in recs
                    if isinstance(h.get("t"), (int, float)) and h["t"] >= cutoff
                ])
        try:
            n = sum(1 for _ in config.EVENTS.open("rb"))
        except OSError:
            n = 0
        if n > config.EVENTS_KEEP + 50:
            store.write_lines(
                config.EVENTS,
                store.read_jsonl(config.EVENTS)[-config.EVENTS_KEEP:])
