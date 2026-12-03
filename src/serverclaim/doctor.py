"""`serverclaim doctor`: checks the setup and every host, prints what to fix."""
import concurrent.futures
import json
import os
import shutil
import subprocess
import sys
import time

from serverclaim import config
from serverclaim import fmt
from serverclaim import install
from serverclaim import mascot
from serverclaim import probe
from serverclaim import store

HOST_CHECK = r"""
echo @@OK
command -v nvidia-smi >/dev/null 2>&1 && echo gpu=$(nvidia-smi -L 2>/dev/null | wc -l)
command -v pgrep >/dev/null 2>&1 && echo pgrep
command -v docker >/dev/null 2>&1 && echo docker
"""
OK, WARN, FAIL = "ok", "warn", "FAIL"


def check_host(s, timeout=20):
    """Returns (level, detail) for one host: reachable, pgrep, GPUs."""
    t0 = time.time()
    try:
        p = probe.run_script(s.get("host"), HOST_CHECK, timeout)
    except subprocess.TimeoutExpired:
        return FAIL, f"no answer in {timeout}s"
    except OSError as e:
        return FAIL, str(e)[:80]
    out = p.stdout.split()
    if "@@OK" not in out:
        err = (p.stderr.strip().splitlines() or ["no output"])[-1][:100]
        hint = ("; check ssh key auth: ssh -o BatchMode=yes"
                f" {s['host']} true") if s.get("host") else ""
        return FAIL, err + hint
    ms = (time.time() - t0) * 1000
    if "pgrep" not in out:
        return FAIL, "pgrep missing (procps); jobs cannot be found"
    gpu = next((x.split("=")[1] for x in out if x.startswith("gpu=")), None)
    parts = [f"{ms:.0f} ms", f"{gpu} GPU(s)" if gpu else "no nvidia-smi"]
    if "docker" in out:
        parts.append("docker")
    return (WARN if ms > 5000 else OK), ", ".join(parts)


def checks(cfg, path):
    """Yields (level, item, detail) rows."""
    yield OK, "config", f"{path} ({cfg['mode']} mode, {len(cfg['servers'])}" \
        " servers)"
    ranked = [
        s["name"]
        for s in cfg["servers"]
        if s.get("sim_rank") or s.get("train_rank")
    ]
    if not ranked:
        yield WARN, "ranks", ("no host has sim_rank / train_rank, so pick and"
                              " wait never offer one")
    col = install.status()
    if col[0].startswith("no collector"):
        yield WARN, "collector", ("none; readers probe on demand (slower)."
                                  " Fix: serverclaim collector install")
    else:
        yield OK, "collector", "; ".join(col)
    latest = store.read_json(config.LATEST, {})
    age = time.time() - latest.get("t", 0)
    if not latest:
        yield (WARN, "cache",
               f"empty ({config.CACHE}); run serverclaim --collect")
    elif age > 180 and not col[0].startswith("no collector"):
        yield WARN, "cache", (f"last probe {fmt.fmt_dur(age)} ago; is the"
                              " collector running?")
    else:
        yield OK, "cache", f"last probe {fmt.fmt_dur(age)} ago ({config.CACHE})"
    if cfg["rules"].get("notify", {}).get("desktop"):
        bus = os.environ.get("DBUS_SESSION_BUS_ADDRESS") or os.path.exists(
            f"/run/user/{os.getuid()}/bus")
        if not shutil.which("notify-send"):
            yield WARN, "desktop", ("notify-send not found (libnotify-bin);"
                                    " no pop-ups")
        elif not bus:
            yield WARN, "desktop", ("no session bus; pop-ups only while"
                                    " logged in")
        else:
            yield OK, "desktop", "notify-send"
    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as ex:
        futs = {s["name"]: ex.submit(check_host, s) for s in cfg["servers"]}
        for name, f in futs.items():
            level, detail = f.result()
            yield level, name, detail


def main(argv):
    """Prints one row per check; exit 1 when anything failed."""
    as_json = "--json" in argv
    path = config.find_config()
    if not path or not os.path.exists(path):
        print(f"{FAIL:<5} config  none found. Fix: serverclaim init"
              " --from-ssh-config")
        return 1
    cfg = config.load_cfg()
    rows = list(checks(cfg, path))
    if as_json:
        print(
            json.dumps([dict(level=l, item=i, detail=d) for l, i, d in rows],
                       ensure_ascii=False))
    else:
        w = max(len(i) for _, i, _ in rows)
        for level, item, detail in rows:
            print(f"{level:<5} {item:<{w}}  {detail}")
        if sys.stdout.isatty():
            print("\n" + verdict(rows))
    return 1 if any(l == FAIL for l, _, _ in rows) else 0


def verdict(rows):
    """The mascot's one-line summary of the checks."""
    fails = sum(l == FAIL for l, _, _ in rows)
    warns = sum(l == WARN for l, _, _ in rows)
    if fails:
        return mascot.banner(";ω;", f"{fails} to fix (see FAIL rows above)")
    if warns:
        return mascot.banner("•ω•", f"works; {warns} warning(s) worth a look")
    return mascot.banner("^ω^", "all good")
