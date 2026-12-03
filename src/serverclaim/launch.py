#!/usr/bin/env python3
"""Desktop-icon launcher for the serverclaim dashboard (X11 only).

Opens (or focuses) a terminal running serverclaim and tags its window with
WM_CLASS=serverclaim, so GNOME groups it under the serverclaim dock icon.
"""
import shutil
import subprocess
import sys
import time

try:
    from Xlib import display
    from Xlib import X
    from Xlib import Xatom
    from Xlib.protocol import event
except ImportError:  # pragma: no cover
    sys.exit("serverclaim-launch needs the desktop extra:"
             " uv tool install 'serverclaim[desktop]'")

TITLE = "serverclaim"


def windows(d):
    """Yields (window, title) for every top-level window."""
    root = d.screen().root
    prop = root.get_full_property(d.intern_atom("_NET_CLIENT_LIST"),
                                  X.AnyPropertyType)
    name_atom = d.intern_atom("_NET_WM_NAME")
    utf8 = d.intern_atom("UTF8_STRING")
    for wid in (prop.value if prop else []):
        w = d.create_resource_object("window", wid)
        # Windows can vanish mid-scan; skip whatever fails.
        try:
            p = w.get_full_property(name_atom, utf8)
            name = p.value.decode() if p else (w.get_wm_name() or "")
        except Exception:  # pylint: disable=broad-exception-caught
            continue
        yield w, name


def tag(d, w):
    w.change_property(Xatom.WM_CLASS, Xatom.STRING, 8,
                      b"serverclaim\0Serverclaim\0")
    d.flush()


def main():
    d = display.Display()
    before = {w.id for w, n in windows(d) if n == TITLE}
    if before:
        # already open: just raise it
        w = d.create_resource_object("window", max(before))
        tag(d, w)
        ev_atom = d.intern_atom("_NET_ACTIVE_WINDOW")
        e = event.ClientMessage(window=w,
                                client_type=ev_atom,
                                data=(32, [2, X.CurrentTime, 0, 0, 0]))
        d.screen().root.send_event(e,
                                   event_mask=X.SubstructureRedirectMask |
                                   X.SubstructureNotifyMask)
        d.flush()
        return
    cmd = [shutil.which("serverclaim")] if shutil.which("serverclaim") else [
        sys.executable, "-m", "serverclaim"
    ]
    subprocess.Popen(  # pylint: disable=consider-using-with
        ["gnome-terminal", f"--title={TITLE}", "--geometry=170x48", "--", *cmd])
    for _ in range(50):
        time.sleep(0.1)
        new = [w for w, n in windows(d) if n == TITLE and w.id not in before]
        if new:
            tag(d, new[0])
            return


if __name__ == "__main__":
    main()
