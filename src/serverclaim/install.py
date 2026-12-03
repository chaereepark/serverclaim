"""Setup helpers: hosts from ~/.ssh/config, and the collector timer."""
import getpass
import glob
import os
import pathlib
import re
import shutil
import subprocess
import sys

GIT_HOSTS = re.compile(
    r"(^|\.)(github\.com|gitlab\.com|bitbucket\.org|ssh\.dev\.azure\.com)$")
UNIT = "serverclaim-collect"
OLD_UNIT = "servermon-collect"  # before the rename
SYSTEMD_DIR = pathlib.Path(
    os.environ.get("XDG_CONFIG_HOME") or
    pathlib.Path.home() / ".config") / "systemd" / "user"
CRON_MARK = re.compile(r"(serverclaim|servermon)(\.py)?\s+--collect\b")


def ssh_hosts(path=None, seen=None):
    """Concrete host aliases in an ssh config, following Include.

    Wildcard patterns, negations and git forges are skipped.

    Returns:
        List of (alias, hostname) in file order; hostname may be None.
    """
    path = pathlib.Path(path or pathlib.Path.home() / ".ssh" / "config")
    seen = seen if seen is not None else set()
    if path in seen or not path.is_file():
        return []
    seen.add(path)
    out, cur = [], []
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        parts = re.split(r"[\s=]+", line, maxsplit=1)
        key, val = parts[0].lower(), (parts[1] if len(parts) > 1 else "")
        if key == "include":
            for pat in val.split():
                pat = os.path.expanduser(pat)
                if not os.path.isabs(pat):
                    pat = str(pathlib.Path.home() / ".ssh" / pat)
                for f in sorted(glob.glob(pat)):
                    out += ssh_hosts(f, seen)
        elif key == "host":
            cur = [[h, None] for h in val.split() if not re.search(r"[*?!]", h)]
            out += cur
        elif key == "match":
            cur = []
        elif key == "hostname":
            for h in cur:
                h[1] = h[1] or val
    return [(a, h) for a, h in out if not GIT_HOSTS.search(h or a)]


def servers_from_ssh(only=None, path=None):
    """servers.json entries: this machine first, then each ssh host."""
    servers = [dict(name="local", host=None, aliases=["localhost"])]
    names = set()
    for alias, hostname in ssh_hosts(path):
        if alias in names or (only and alias not in only):
            continue
        names.add(alias)
        s = dict(name=alias, host=alias)
        if hostname and hostname != alias:
            s["aliases"] = [hostname]
        servers.append(s)
    return servers


def serverclaim_cmd():
    exe = shutil.which("serverclaim")
    return [exe] if exe else [sys.executable, "-m", "serverclaim"]


def _run(cmd, **kw):
    return subprocess.run(cmd,
                          capture_output=True,
                          text=True,
                          check=False,
                          **kw)


def _crontab():
    p = _run(["crontab", "-l"])
    return p.stdout if p.returncode == 0 else ""


def _set_crontab(text):
    return _run(["crontab", "-"], input=text).returncode == 0


def has_systemd():
    return shutil.which("systemctl") is not None and _run(
        ["systemctl", "--user", "show-environment"]).returncode == 0


def cron_lines():
    return [l for l in _crontab().splitlines() if CRON_MARK.search(l)]


def active_unit():
    """The running collector timer (new or pre-rename name), or None."""
    if not has_systemd():
        return None
    return next((u for u in (UNIT, OLD_UNIT)
                 if _run(["systemctl", "--user", "is-active", f"{u}.timer"
                         ]).stdout.strip() == "active"), None)


def timer_active():
    return active_unit() is not None


def install(use_cron=False):
    """Records a probe every minute: systemd user timer, else crontab.

    Returns:
        Lines describing what was done.
    """
    exe = " ".join(serverclaim_cmd())
    msgs = []
    if not use_cron and has_systemd():
        SYSTEMD_DIR.mkdir(parents=True, exist_ok=True)
        (SYSTEMD_DIR / f"{UNIT}.service").write_text(
            "[Unit]\nDescription=serverclaim: probe servers once\n\n"
            f"[Service]\nType=oneshot\nExecStart={exe} --collect\n",
            encoding="utf-8")
        (SYSTEMD_DIR / f"{UNIT}.timer").write_text(
            "[Unit]\nDescription=serverclaim: probe servers every minute\n\n"
            "[Timer]\nOnCalendar=*-*-* *:*:00\nAccuracySec=5s\n\n"
            "[Install]\nWantedBy=timers.target\n",
            encoding="utf-8")
        _run(["systemctl", "--user", "daemon-reload"])
        p = _run(["systemctl", "--user", "enable", "--now", f"{UNIT}.timer"])
        if p.returncode:
            return [f"systemctl failed: {p.stderr.strip()}"]
        msgs.append(f"systemd user timer {UNIT}.timer enabled ({SYSTEMD_DIR})")
        if _remove_unit(OLD_UNIT):
            msgs.append(f"removed the old {OLD_UNIT}.timer")
        old = cron_lines()
        if old:
            keep = [
                l for l in _crontab().splitlines() if not CRON_MARK.search(l)
            ]
            _set_crontab("\n".join(keep) + "\n")
            msgs.append(f"removed {len(old)} old crontab line(s)")
        linger = _run(
            ["loginctl", "show-user",
             getpass.getuser(), "-p", "Linger"]).stdout.strip()
        if linger != "Linger=yes":
            msgs.append(
                "note: the timer stops when you log out; keep it"
                f" running with `loginctl enable-linger {getpass.getuser()}`")
        return msgs
    if cron_lines():
        return ["crontab already has a collector line"]
    line = ("* * * * * flock -n /tmp/serverclaim-collect.lock"
            f" {exe} --collect >/dev/null 2>&1")
    if not _set_crontab(_crontab() + line + "\n"):
        return ["crontab update failed"]
    return [f"crontab: {line}"]


def _remove_unit(unit):
    if not (has_systemd() and (SYSTEMD_DIR / f"{unit}.timer").exists()):
        return False
    _run(["systemctl", "--user", "disable", "--now", f"{unit}.timer"])
    for ext in ("timer", "service"):
        (SYSTEMD_DIR / f"{unit}.{ext}").unlink(missing_ok=True)
    _run(["systemctl", "--user", "daemon-reload"])
    return True


def uninstall():
    """Removes the timer and any crontab collector line."""
    msgs = []
    for unit in (UNIT, OLD_UNIT):
        if _remove_unit(unit):
            msgs.append(f"systemd timer {unit} removed")
    if cron_lines():
        keep = [l for l in _crontab().splitlines() if not CRON_MARK.search(l)]
        _set_crontab("\n".join(keep) + "\n" if keep else "")
        msgs.append("crontab line removed")
    return msgs or ["no collector installed"]


def status():
    out = []
    unit = active_unit()
    if unit:
        out.append(f"systemd: {unit}.timer active" +
                   (" (old name: rerun `serverclaim collector install`)"
                    if unit == OLD_UNIT else ""))
    out += [f"crontab: {l}" for l in cron_lines()]
    return out or [
        "no collector: readers probe by themselves when the cache"
        " is older than --max-age"
    ]
