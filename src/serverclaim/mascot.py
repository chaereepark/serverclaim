"""The mascot: notification icons, card faces and a small text banner.

Only for screens people look at; machine-readable output never has it.
"""
import pathlib
import time

ICONS = pathlib.Path(__file__).resolve().parent / "icons"

# card face per mood; plain BMP characters, one cell wide each
FACES = {
    "free": "(^ω^)",
    "busy": "(•ω•)",
    "stall": "(-ω-)zz",
    "fail": "(;ω;)",
    "full": "(•ω•;)",
    "down": "(x_x)",
    "unknown": "(·ω·)?",
}


def event_mood(event):
    """Mood of a notification: ok, fail, stall, claim, or None (plain)."""
    e = event or {}
    if e.get("new") == "STALL":
        return "stall"
    if e.get("old") == "CLAIM":
        return "claim"
    return {"OK": "ok", "FAIL": "fail"}.get(e.get("outcome"))


def icon_for(event):
    """Path of the notification icon for `event`."""
    mood = event_mood(event)
    path = ICONS / f"{mood}.svg" if mood else None
    return str(path if path and path.exists() else ICONS / "serverclaim.svg")


def card_mood(r, gpu_full=False):
    """Mood of a server card from its probe result."""
    st = r.get("status")
    if st == "DOWN":
        return "down"
    if st in (None, "?"):
        return "unknown"
    acts = r.get("acts") or []
    if acts:
        return "stall" if any(a.get("stall") for a in acts) else "busy"
    if gpu_full:
        return "full"
    le = r.get("last_end") or {}
    recent = time.time() - le.get("t",
                                  0) < 6 * 3600  # as long as the card says so
    return "fail" if recent and le.get("outcome") == "FAIL" else "free"


def banner(face, text):
    """Three-line mascot with `text` beside its face."""
    return "\n".join([
        "  ╭─────╮ ⚑",
        f"  │{face:^5}│╯  {text}",
        "  ╰─┬─┬─╯",
    ])
