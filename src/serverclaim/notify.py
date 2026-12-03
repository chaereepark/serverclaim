"""Desktop notifications and the notify.cmd hook."""
import json
import os
import pathlib
import shutil
import subprocess

from serverclaim import fmt

ICONS = pathlib.Path(__file__).resolve().parent / "icons"
# notification icon per result; the app icon for anything else
ICON_FOR = {"OK": "ok", "FAIL": "fail", "STALL": "stall"}


def icon_for(event):
    """Path of the notification icon: the mascot's look for this result."""
    head = headline(event)
    name = "claim" if head.startswith("claim") else ICON_FOR.get(
        head, "serverclaim")
    return str(ICONS / f"{name}.svg")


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
    title, _, body = text.removeprefix("[serverclaim] ").partition(": ")
    what = headline(event)
    try:
        # always "normal": GNOME keeps a critical one up until it is closed
        # and queues every later notification behind it
        p = subprocess.run([
            "notify-send", "-a", "serverclaim", "-i",
            icon_for(event), "-u", "normal",
            f"{title} · {what}" if what else title, body
        ],
                           env=env,
                           timeout=10,
                           capture_output=True,
                           check=False)
        return f"desktop rc={p.returncode}"
    except (OSError, subprocess.SubprocessError) as e:
        return f"desktop failed: {str(e)[:60]}"


def headline(event):
    """Short result for a notification title: FAIL, OK, STALL, …"""
    e = event or {}
    if e.get("new") == "STALL":
        return "STALL"
    if e.get("old") == "CLAIM":
        return f"claim {e.get('new')}"
    return e.get("outcome") or ""


def end_text(name, e):
    s = (f"[serverclaim] {name}: {e.get('old')} \"{e.get('what') or '?'}\""
         f" ended after {fmt.fmt_dur(e.get('dur'))}")
    s += f" -> {e.get('outcome', '?')}"
    if e.get("why"):
        s += f" ({e['why']})"
    if e.get("log"):
        s += f"  log: {e['log']}" + (f" [container {e['cid']}]"
                                     if e.get("cid") else "")
    return s
