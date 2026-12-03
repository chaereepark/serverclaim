"""Textual dashboard for serverclaim.

Layout borrowed from all-smi / nvitop-cluster: LED summary row, one card per
server (status badge, activity + progress, claim, CPU/MEM/GPU/DISK gauges,
status timeline + busy share), event log, detail screen. It only reads what
`serverclaim --collect` (cron) writes; it probes itself only on `r` or when the
collector has gone quiet.
"""
import time

from rich import console as rich_console
from rich import table as rich_table
from rich import text as rich_text
from textual import app as textual_app
from textual import binding
from textual import containers
from textual import screen
from textual import widgets

from serverclaim import analyze
from serverclaim import claims
from serverclaim import config
from serverclaim import fmt
from serverclaim import monitor
from serverclaim import output
from serverclaim import sprites

COLOR = {
    "IDLE": "#98c379",
    "SIM": "#56b6c2",
    "TRAIN": "#c678dd",
    "EVAL": "#e8a5f2",
    "DATA": "#d19a66",
    "JOB": "#61afef",
    "SIM+TRAIN": "#e06c75",
    "BUILD": "#e5c07b",
    "DOWN": "#e06c75",
    "?": "#5c6370",
    "CLAIM": "#61afef"
}
CSS_CLASS = {
    "IDLE": "idle",
    "SIM": "sim",
    "TRAIN": "train",
    "EVAL": "eval",
    "DATA": "data",
    "JOB": "job",
    "SIM+TRAIN": "both",
    "BUILD": "build",
    "DOWN": "down",
    "?": "unk"
}
# which status wins when several fall into one timeline bucket
PRIORITY = [
    "?", "DOWN", "IDLE", "BUILD", "JOB", "DATA", "SIM", "EVAL", "TRAIN",
    "SIM+TRAIN"
]
WINDOWS = [3600, 4 * 3600, 12 * 3600]
DIM = "#5c6370"
WARN = "#e5c07b"
BAD = "#e06c75"
MINE, OTHERS = "#61afef", "#d19a66"
SPARK = " ▁▂▃▄▅▆▇█"


def span(s="", style=""):
    """Returns Text styled for this span only.

    Text(style=...) would leak the style into later appends.
    """
    t = rich_text.Text()
    t.append(s, style=style)
    return t


def load_color(frac):
    return "#98c379" if frac < 0.6 else ("#e5c07b" if frac < 0.8 else "#e06c75")


def bar(frac, width, color=None):
    frac = max(0.0, min(1.0, frac))
    color = color or load_color(frac)
    n, rem = divmod(round(frac * width * 8), 8)
    t = rich_text.Text("█" * n, style=color)
    if n < width:
        if rem:
            t.append(" ▏▎▍▌▋▊▉"[rem], style=color)
        t.append("·" * (width - n - (1 if rem else 0)), style="#3b4048")
    return t


def win_label(sec):
    return f"{sec // 3600}h" if sec >= 3600 else f"{sec // 60}m"


def timeline(hist, width, window):
    """Returns (status strip, CPU sparkline) over the last `window` s."""
    now = time.time()
    step = window / width
    buckets = [None] * width
    loads = [None] * width
    for h in hist:
        i = int((h["t"] - (now - window)) / step)
        if 0 <= i < width:
            cur = buckets[i]
            if cur is None or PRIORITY.index(h["st"]) > PRIORITY.index(cur):
                buckets[i] = h["st"]
            if h.get("cpu") is not None:
                loads[i] = max(loads[i] or 0, h["cpu"])
    tl = rich_text.Text()
    for b in buckets:
        tl.append("▆" if b else "·", style=COLOR[b] if b else "#3b4048")
    sp = rich_text.Text()
    for v in loads:
        if v is None:
            sp.append(" ")
        else:
            sp.append(SPARK[min(8, max(1, round(v * 8)))], style=load_color(v))
    return tl, sp


def gpu_cells(r):
    """Returns (util, mem) cells, one per GPU.

    Util is the block height; memory is colored by owner (blue = me,
    orange = others).
    """
    util, mem = rich_text.Text(), rich_text.Text()
    for g in r["gpus"]:
        u = g["util"] / 100
        util.append(SPARK[min(8, max(1, round(u * 8)))] if g["util"] else "▁",
                    style=load_color(u) if g["util"] else DIM)
        m = g["used"] / max(g["total"], 1)
        owner = DIM
        if g["used"] >= 1000:
            mine = any(p["gpu"] == g["idx"] and p["user"] == r.get("me")
                       for p in r.get("gpu_procs", []))
            owner = MINE if mine else OTHERS
        mem.append(SPARK[min(8, max(1, round(m * 8)))], style=owner)
    return util, mem


def progress_row(a, bw):
    p = a.get("progress") or {}
    frac = p.get("frac")
    t = span("    ")
    if frac is not None:
        t.append(bar(frac, max(6, bw // 2), COLOR[a["kind"]]))
        t.append(" ")
    t.append(output.progress_text(a) or (p.get("line", "")[:bw] if p else ""),
             style=DIM)
    return t


def fmt_event(e):
    """Returns one event-log line for a status change or claim event."""
    t = span(time.strftime("%m-%d %H:%M  ", time.localtime(e["t"])), style=DIM)
    t.append(f"{e['name']:<14}", style="bold")
    if e["old"] == "CLAIM":
        t.append(f"claim {e['new']}", style=COLOR["CLAIM"])
        if e.get("note"):
            t.append(f"  {e['note']}", style=DIM)
        if e["new"] != "claimed":
            t.append(f"   (held {fmt.fmt_dur(e['dur'])})", style=DIM)
        return t
    if e["new"] == "STALL":
        t.append(f"{e['old']} stalled", style=BAD)
        t.append(f"  {e.get('what') or ''}  {e.get('why') or ''}", style=DIM)
        return t
    t.append(e["old"], style=COLOR.get(e["old"], ""))
    t.append(" → ", style=DIM)
    t.append(e["new"], style=COLOR.get(e["new"], ""))
    if e.get("outcome"):
        t.append(f"  {e['outcome']}",
                 style=BAD if e["outcome"] == "FAIL" else
                 "bold green" if e["outcome"] == "OK" else DIM)
        if e.get("outcome") == "FAIL" and e.get("why"):
            t.append(f" {e['why'][:60]}", style=DIM)
    t.append(f"   (previous lasted {fmt.fmt_dur(e['dur'])})", style=DIM)
    return t


class ServerCard(widgets.Static, can_focus=True):
    """One server's card: status, job, claim, gauges and timeline."""

    def __init__(self, server, mon):
        super().__init__(classes="card unk")
        self.server = server
        self.mon = mon
        self.border_title = server["name"]
        self.border_subtitle = server.get("host") or "localhost"

    def update_status(self):
        r = self.mon.results[self.server["name"]]
        for c in CSS_CLASS.values():
            self.remove_class(c)
        self.add_class(CSS_CLASS.get(r["status"], "unk"))
        self.set_class(self.server["name"] in self.mon.claims, "claimed")
        self.refresh()

    def on_click(self):
        self.app.show_detail(self.server["name"])

    def render(self):
        """Renders the card from the latest results."""
        name = self.server["name"]
        r = self.mon.results[name]
        st = r["status"]
        w = max(20, self.size.width - 4)
        bw = max(8, w - 18)
        # the mascot sits beside the first rows when the card is wide enough
        icon = getattr(self.app, "icons", True) and w >= 36
        wt = w - sprites.WIDTH - 2 if icon else w
        now = time.time()
        lines = []

        head = span(f" {st} ", style=f"bold #1e2127 on {COLOR[st]}")
        if r.get("state_since") and st != "?":
            head.append(f"  for {fmt.fmt_dur(now - r['state_since'])}",
                        style=DIM)
        if r.get("stale_data"):
            head.append("  ⚠ probe failed, showing last data", style=WARN)
        lines.append(head)

        c = self.mon.claims.get(name)
        if st == "DOWN":
            lines.append(span(r.get("error", "unreachable"), style=BAD))
        elif st == "?":
            lines.append(span("waiting for first check…", style=DIM))
        else:
            acts = r["acts"]
            if acts:
                a = acts[0]
                t = span("▸ ", style=COLOR[a["kind"]])
                t.append(output.memo(a, c), style="bold")
                t.truncate(w, overflow="ellipsis")
                lines.append(t)
                t = span(f"  {a.get('cmd', '')}", style=DIM)
                t.truncate(w, overflow="ellipsis")
                lines.append(t)
                meta = span(
                    f"  running {fmt.fmt_dur(a['since'])} · pid {a['pid']}",
                    style=DIM)
                if len(acts) > 1:
                    meta.append(f" · +{len(acts) - 1} more",
                                style=COLOR[acts[1]["kind"]])
                lines.append(meta)
                lines.append(progress_row(a, max(8, wt - 18)))
            else:
                if c:
                    text, color = "free, but claimed", COLOR["CLAIM"]
                elif analyze.gpu_full(r):
                    text, color = "no job of yours, but every GPU is used", WARN
                else:
                    text, color = "free to use", COLOR["IDLE"]
                lines.append(span(text, style=color))
                le = r.get("last_end")
                if le and now - le["t"] < 6 * 3600:
                    ok = le.get("outcome")
                    t = span(f"  last: {(le.get('what') or '?')} ", style=DIM)
                    t.append(ok or "?",
                             style=BAD if ok == "FAIL" else
                             COLOR["IDLE"] if ok == "OK" else DIM)
                    t.append(f" {fmt.fmt_dur(now - le['t'])} ago", style=DIM)
                    if ok == "FAIL" and le.get("why"):
                        t.append(f" · {le['why']}", style=DIM)
                    t.truncate(w, overflow="ellipsis")
                    lines.append(t)
                else:
                    lines.append(rich_text.Text(""))
                cd = output.code_diff_text(r, 1)
                lines.append(
                    span(f"  ⚠ {cd}", style=WARN) if cd else rich_text.Text(""))
                if cd:
                    lines[-1].truncate(w, overflow="ellipsis")
        if c:
            t = span("🔒 ", style=COLOR["CLAIM"])
            t.append(f"{c['by']}: {c['note']}", style=COLOR["CLAIM"])
            t.append(f"  ({fmt.fmt_dur(now - c['t'])} ago)", style=DIM)
            t.truncate(w, overflow="ellipsis")
            lines.append(t)
        else:
            lines.append(rich_text.Text(""))
        if icon:
            while len(lines) < sprites.ROWS:
                lines.append(rich_text.Text(""))
            look = sprites.card_state(r, analyze.gpu_full(r), bool(c), now)
            for i, row in enumerate(sprites.render(look)):
                lines[i].truncate(wt, overflow="ellipsis", pad=True)
                lines[i].append("  ")
                lines[i].append_text(row)

        if st not in ("DOWN", "?"):
            cpu = r["load"] / max(r["ncpu"], 1)
            t = span("CPU  ", style="bold")
            t.append(bar(cpu, bw))
            t.append(f" {r['load']:>4.1f}/{r['ncpu']}")
            lines.append(t)
            used = r["mem_total"] - r["mem_avail"]
            t = span("MEM  ", style="bold")
            t.append(bar(used / max(r["mem_total"], 1), bw))
            t.append(f" {used / 1024:>3.0f}/{r['mem_total'] / 1024:.0f}G")
            lines.append(t)
            gpus = r["gpus"]
            if len(gpus) == 1:
                g = gpus[0]
                t = span("GPU  ", style="bold")
                t.append(bar(g["util"] / 100, bw))
                t.append(f" {g['util']:>3}% {g['used'] / 1024:.0f}"
                         f"/{g['total'] / 1024:.0f}G")
                lines.append(t)
            elif gpus:
                util, mem = gpu_cells(r)
                t = span("GPU  ", style="bold")
                t.append("util ", style=DIM)
                t.append(util)
                t.append("  mem ", style=DIM)
                t.append(mem)
                t.append(f"  {r['busy_gpus']}/{len(gpus)} busy",
                         style=COLOR["IDLE"] if not r["busy_gpus"] else WARN)
                lines.append(t)
            else:
                lines.append(span("GPU  -", style=DIM))
            low = {d["mount"] for d in analyze.low_disks(r)}
            t = span("DISK ", style="bold")
            for d in r.get("disks", []):
                t.append(f"{d['mount']} ", style=DIM)
                t.append(f"{d['avail']}G free  ",
                         style=BAD if d["mount"] in low else "")
            if r.get("stale"):
                t.append(f"⚠ {len(r['stale'])} stale proc  ", style=WARN)
            if r.get("zombies", 0) >= 50:
                t.append(f"⚠ {r['zombies']} zombies", style=WARN)
            lines.append(t)

        window = self.app.window
        tw = max(10, w - 18)
        tl, sp = timeline(self.mon.history[name], tw, window)
        u, _ = self.mon.utilization(name, window)
        row = span(f"{win_label(window):>4} ", style=DIM)
        row.append(tl)
        row.append(" now", style=DIM)
        if u is not None:
            row.append(f"  busy {u * 100:3.0f}%",
                       style=WARN if u > 0.8 else DIM)
        lines.append(row)
        row = span(" cpu ", style=DIM)
        row.append(sp)
        lines.append(row)
        return rich_console.Group(*lines)


class DetailScreen(screen.ModalScreen):
    """Full details for one server: jobs, GPUs, disks, timeline, events."""
    BINDINGS = [binding.Binding("escape,q,enter", "app.pop_screen", "close")]

    def __init__(self, name, mon):
        super().__init__()
        self.sname = name
        self.mon = mon

    def compose(self) -> textual_app.ComposeResult:
        with containers.VerticalScroll(id="detail"):
            yield widgets.Static(self.build())
        yield widgets.Footer()

    def build(self):
        """Builds the detail view for this server."""
        name = self.sname
        r = self.mon.results[name]
        st = r["status"]
        out = []
        h = span(f" {name} ", style="bold")
        h.append(f" {st} ", style=f"bold #1e2127 on {COLOR[st]}")
        if r.get("state_since"):
            h.append(f"  for {fmt.fmt_dur(time.time() - r['state_since'])}",
                     style=DIM)
        u, k = self.mon.utilization(name)
        if u is not None:
            h.append(f"   busy {u * 100:.0f}% of the last 12h", style=DIM)
        out.append(h)

        # every server gets the same sections in the same order; empty ones
        # say so instead of disappearing
        def field(label, text, style=""):
            return span(f"{label:<10}",
                        style=DIM).append(text or "-",
                                          style=style if text else DIM)

        if st == "DOWN":
            out.append(field("probe", r.get("error", "failed"), BAD))
        elif r.get("stale_data"):
            out.append(
                field(
                    "probe", f"last probe failed ({r.get('probe_error', '')});"
                    " showing previous data", WARN))
        else:
            out.append(field("probe", "ok"))
        c = self.mon.claims.get(name)
        if c:
            auto = (", auto-release when the job ends"
                    if c.get("auto", True) else "")
            who = (f"held by hand by {c['by']}"
                   if output.is_human(c) else f"claimed by {c['by']}")
            out.append(
                field(
                    "claim", f"{who}: {c['note']}"
                    f"  ({fmt.fmt_dur(time.time() - c['t'])} ago, "
                    f"expires in {fmt.fmt_dur(c['expires'] - time.time())}"
                    f"{auto})", COLOR["CLAIM"]))
        else:
            out.append(field("claim", ""))
        le = r.get("last_end")
        out.append(
            field("last job",
                  output.last_end_text(le).removeprefix("last job "), BAD if
                  (le or {}).get("outcome") == "FAIL" else ""))
        out.append(field("code", output.code_diff_text(r), WARN))

        def table(title, *cols):
            t = rich_table.Table(title=title,
                                 title_justify="left",
                                 title_style="bold",
                                 expand=True,
                                 header_style=DIM,
                                 box=None,
                                 padding=(0, 1))
            for col in cols:
                t.add_column(col, overflow="fold")
            return t

        def section(t, empty):
            if t.row_count:
                out.append(t)
            else:
                out.append(span(f"\n{t.title.strip()}", style="bold"))
                out.append(span(f"  {empty}", style=DIM))

        t = table("\nActivities", "kind", "pid", "running", "memo", "command",
                  "progress")
        for i, a in enumerate(r.get("acts", [])):
            t.add_row(span(a["kind"], style=COLOR.get(a["kind"], "")),
                      str(a["pid"]), fmt.fmt_dur(a["since"]),
                      span(output.memo(a, c if i == 0 else None), style="bold"),
                      span(a.get("cmd", ""), style=DIM),
                      output.progress_text(a))
        section(t, "no job running")
        for a in r.get("acts", []):
            if a.get("log"):
                p = a.get("progress") or {}
                out.append(
                    span(f"  {a['kind']} log: {a['log']}", style=DIM).append(
                        f"  (last write {fmt.fmt_dur(a.get('out_age'))}"
                        " ago)",
                        style=DIM))
                if p.get("line"):
                    out.append(span(f"    {p['line'][:200]}", style=DIM))

        t = table("\nGPUs", "#", "util", "memory", "users")
        for g in r.get("gpus", []):
            ut = rich_text.Text().append(bar(g["util"] / 100,
                                             20)).append(f" {g['util']:>3}%")
            m = rich_text.Text().append(
                bar(g["used"] / max(g["total"], 1), 20,
                    MINE if r.get("me") in g["users"] else None))
            m.append(f" {g['used'] / 1024:>4.1f}/{g['total'] / 1024:.0f}G")
            t.add_row(str(g["idx"]), ut, m, ", ".join(g["users"]) or
                      span("-", style=DIM))
        section(t, "no NVIDIA GPU")

        t = table("\nGPU processes", "gpu", "pid", "user", "mem", "command")
        for p in r.get("gpu_procs", []):
            t.add_row(
                str(p["gpu"]), str(p["pid"]),
                span(p["user"],
                     style=MINE if p["user"] == r.get("me") else OTHERS),
                f"{p['mem'] / 1024:.1f}G", p["args"])
        section(t, "none")

        t = table("\nDisks", "mount", "free", "size", "")
        low = {d["mount"] for d in analyze.low_disks(r)}
        for d in r.get("disks", []):
            t.add_row(
                d["mount"],
                span(f"{d['avail']}G", style=BAD if d["mount"] in low else ""),
                f"{d['size']}G", bar(1 - d["avail"] / max(d["size"], 1), 24))
        section(t, "no data")

        t = table(f"\nStale processes (zombies: {r.get('zombies', 0)})", "pid",
                  "age", "why", "command")
        for s in r.get("stale", []):
            t.add_row(str(s["pid"]), fmt.fmt_dur(s["etimes"]),
                      span(s["why"], style=WARN), s["args"])
        section(t, "none")

        t = table("\nMy top processes (by CPU)", "pid", "cpu%", "running",
                  "command")
        for p in r.get("top", []):
            t.add_row(str(p["pid"]), f"{p['cpu']:.0f}",
                      fmt.fmt_dur(p["etimes"]), p["args"])
        section(t, "nothing above 1% CPU")

        out.append(span("\nTimeline (12h)", style="bold"))
        tl, sp = timeline(self.mon.history[name], 96, 12 * 3600)
        out.append(span("12h ", style=DIM).append(tl).append(" now", style=DIM))
        out.append(span("cpu ", style=DIM).append(sp))
        legend = span("    ")
        for k in ("IDLE", *config.KINDS, "DOWN"):
            legend.append("▆ ", style=COLOR[k]).append(k + "  ", style=DIM)
        out.append(legend)

        evs = [e for e in self.mon.events if e["name"] == name][-15:]
        out.append(span("\nRecent changes", style="bold"))
        for e in reversed(evs):
            out.append(fmt_event(e))
        if not evs:
            out.append(span("  none", style=DIM))
        out.append(span("\nesc / q / enter: close", style=DIM))
        return rich_console.Group(*out)


class ServerClaimApp(textual_app.App):
    """The dashboard: summary row, server cards and the event log."""
    TITLE = "serverclaim"
    # pylint: disable=line-too-long
    CSS = """
    Screen { background: #1e2127; }
    #summary { height: 2; padding: 0 1; }
    #loading { height: 1fr; content-align: center middle; color: #abb2bf; }
    #cards { grid-size: 3; grid-rows: 16; grid-gutter: 0 1; padding: 0 1; height: auto; }
    .card { height: 16; padding: 0 1; border: round #3b4048; border-title-color: #abb2bf;
            border-title-style: bold; border-subtitle-color: #5c6370; }
    .card:focus { background: #262a31; }
    .card.idle { border: round #98c379; }
    .card.sim { border: round #56b6c2; }
    .card.train { border: round #c678dd; }
    .card.eval { border: round #e8a5f2; }
    .card.data { border: round #d19a66; }
    .card.job { border: round #61afef; }
    .card.both { border: heavy #e06c75; }
    .card.build { border: round #e5c07b; }
    .card.down { border: round #e06c75; }
    .card.idle.claimed { border: round #61afef; }
    #events { height: 1fr; min-height: 5; max-height: 12; margin: 0 1; border: round #3b4048;
              border-title-color: #5c6370; background: #1e2127; scrollbar-size-vertical: 1; }
    DetailScreen { align: center middle; background: #1e2127 80%; }
    #detail { width: 92%; height: 90%; border: round #61afef; padding: 0 1; background: #21252b; }
    """
    # pylint: enable=line-too-long
    BINDINGS = [
        binding.Binding("q", "quit", "quit"),
        binding.Binding("r", "refresh_now", "refresh"),
        binding.Binding("enter", "detail", "details"),
        binding.Binding("c", "toggle_claim", "claim/release"),
        binding.Binding("t", "cycle_window", "timeline 1h/4h/12h"),
        binding.Binding("e", "toggle_events", "events"),
        binding.Binding("left,h", "move(-1)", show=False),
        binding.Binding("right,l", "move(1)", show=False),
        binding.Binding("up,k", "move(-3)", show=False),
        binding.Binding("down,j", "move(3)", show=False),
    ]

    def __init__(self, cfg):
        super().__init__()
        self.cfg = cfg
        self.interval = cfg.get("interval_sec", 60)
        self.window = WINDOWS[1]
        self.mon = monitor.Monitor(cfg)
        self.cards = {}
        self.cols = 3
        self.self_collect = False
        self._ev_seen = 0.0
        self.icons = cfg.get("icons", True)
        self._ticks = 0

    def compose(self) -> textual_app.ComposeResult:
        yield widgets.Static(id="summary")
        yield widgets.Static(id="loading")
        with containers.Grid(id="cards"):
            for s in self.cfg["servers"]:
                c = ServerCard(s, self.mon)
                self.cards[s["name"]] = c
                yield c
        log = widgets.RichLog(id="events", markup=False, wrap=False)
        log.border_title = "events"
        yield log
        yield widgets.Footer()

    def on_mount(self):
        self.set_interval(1, self._tick)
        self._relayout()
        next(iter(self.cards.values())).focus()
        self._tick()

    def on_resize(self, event):
        del event  # Only the new size matters.
        self._relayout()

    def _relayout(self):
        self.cols = max(1, min(len(self.cards), self.size.width // 54))
        self.query_one("#cards").styles.grid_size_columns = self.cols

    def _collect(self):
        self.run_worker(lambda: self.mon.collect(block=False),
                        thread=True,
                        exclusive=True,
                        group="collect")

    def _tick(self):
        """Reloads the cache each second; probes only if cron went quiet."""
        changed = self.mon.reload()
        age = self.mon.age()
        # cron normally refreshes every minute; take over only if it has gone
        # quiet
        self.self_collect = age is None or age > self.interval * 2.5
        if self.self_collect and not self.mon.collecting:
            self._collect()
        if changed:
            for c in self.cards.values():
                c.update_status()
            log = self.query_one("#events", widgets.RichLog)
            for e in self.mon.events:
                if e["t"] > self._ev_seen:
                    log.write(fmt_event(e))
                    self._ev_seen = e["t"]
        else:
            for c in self.cards.values():
                c.refresh()
        self._loading()
        self._summary()

    def _loading(self):
        """Shows a waiting line until the first probe result arrives."""
        waiting = all(r["status"] == "?" for r in self.mon.results.values())
        box = self.query_one("#loading", widgets.Static)
        box.display = waiting
        self.query_one("#cards").display = not waiting
        if waiting:
            self._ticks += 1
            dots = "." * (self._ticks % 3 + 1)
            box.update(f"probing {len(self.cards)} servers{dots:<3}")

    def _summary(self):
        """Updates the LED summary row."""
        res = self.mon.results
        t = rich_text.Text()
        for s in self.cfg["servers"]:
            n = s["name"]
            st = res[n]["status"]
            t.append("● ", style=COLOR[st])
            claimed = n in self.mon.claims
            t.append(n + ("🔒" if claimed else "") + "  ",
                     style="bold" if st == "IDLE" and not claimed else DIM)
        t.append("\n")
        counts = {}
        for r in res.values():
            counts[r["status"]] = counts.get(r["status"], 0) + 1
        for k in ("IDLE", *config.KINDS, "SIM+TRAIN", "DOWN"):
            if counts.get(k):
                t.append(f" {k} {counts[k]} ",
                         style=f"bold #1e2127 on {COLOR[k]}")
                t.append(" ")
        if self.mon.claims:
            t.append(f" CLAIMED {len(self.mon.claims)} ",
                     style=f"bold #1e2127 on {COLOR['CLAIM']}")
            t.append(" ")
        age = self.mon.age()
        last = time.strftime("%H:%M:%S", time.localtime(
            self.mon.last_check)) if self.mon.last_check else "-"
        t.append(f"   last check {last}" +
                 (f" ({int(age)}s ago)" if age is not None else ""),
                 style=DIM)
        if self.self_collect:
            t.append("   cron collector quiet: dashboard is probing",
                     style=WARN)
        if self.mon.collecting:
            t.append("  ⟳ checking", style=DIM)
        self.query_one("#summary", widgets.Static).update(t)

    def show_detail(self, name):
        self.push_screen(DetailScreen(name, self.mon))

    def _focused_name(self):
        f = self.focused
        return f.server["name"] if isinstance(f, ServerCard) else None

    def action_detail(self):
        name = self._focused_name()
        if name:
            self.show_detail(name)

    def action_toggle_claim(self):
        """Claims the focused server, or releases its claim."""
        name = self._focused_name()
        if not name:
            return
        if name in self.mon.claims:
            claims.do_release(name)
            self.notify(f"released {name}")
        else:
            code, msgs = claims.do_claim(self.mon,
                                         name,
                                         "manual (dashboard)",
                                         claims.default_by(),
                                         12,
                                         False,
                                         False,
                                         grace=0,
                                         human=True)
            ok, msg = code == 0, "; ".join(msgs)
            self.notify(msg, severity="information" if ok else "warning")
        self.mon.reload()
        self.cards[name].update_status()

    def action_refresh_now(self):
        if not self.mon.collecting:
            self._collect()

    def action_cycle_window(self):
        self.window = WINDOWS[(WINDOWS.index(self.window) + 1) % len(WINDOWS)]
        for c in self.cards.values():
            c.refresh()

    def action_toggle_events(self):
        log = self.query_one("#events")
        log.display = not log.display

    def action_move(self, d):
        cards = list(self.cards.values())
        f = self.focused
        i = cards.index(f) if f in cards else 0
        step = d if abs(d) == 1 else (self.cols if d > 0 else -self.cols)
        cards[(i + step) % len(cards)].focus()


def run_dashboard(cfg):
    ServerClaimApp(cfg).run()
