"""Detail view: every server shows the same sections in the same order."""
import io
import re

from rich import console as rich_console

from conftest import result
from serverclaim import claims
from serverclaim import config
from serverclaim import dashboard
from serverclaim import monitor
from serverclaim import store

HEADS = ("probe", "claim", "last job", "code", "Activities", "GPUs",
         "GPU processes", "Disks", "Stale processes", "My top processes",
         "Timeline", "Recent changes")


def layout(mon, name):
    con = rich_console.Console(file=io.StringIO(), width=160, record=True)
    con.print(dashboard.DetailScreen(name, mon).build())
    text = con.export_text()
    found = []
    for line in text.splitlines():
        for h in HEADS:
            if re.match(rf"\s*{re.escape(h)}\b", line) and h not in found:
                found.append(h)
    return found


def test_same_sections_for_busy_idle_and_down(env):
    mon = monitor.Monitor(env.load())
    mon.results["alpha"] = result(
        "TRAIN",
        [dict(kind="TRAIN", what="x", cmd="train.py", pid=1, since=60)],
        gpus=[dict(idx=0, util=90, used=9000, total=24000, users=["me"])],
        gpu_procs=[dict(gpu=0, pid=1, user="me", mem=9000, args="train.py")],
        disks=[dict(mount="/", size=900, avail=400)],
        top=[dict(pid=1, cpu=99, etimes=60, args="train.py")])
    mon.results["beta"] = result()
    mon.results["gpu 50"] = result("DOWN", error="ssh: timeout")
    mon.results["box (5090)"] = result()
    mon.history = {n: [] for n in mon.names}
    mon.events = []
    claims.do_claim(mon,
                    "beta",
                    "manual (dashboard)",
                    "me",
                    12,
                    False,
                    False,
                    grace=0,
                    human=True)
    mon.claims = store.read_json(config.CLAIMS, {})
    layouts = {n: layout(mon, n) for n in ("alpha", "beta", "gpu 50")}
    assert layouts["alpha"] == list(HEADS)
    assert layouts["beta"] == layouts["alpha"] == layouts["gpu 50"]
