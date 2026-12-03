"""The mascot as pixel art for the terminal, one look per server state.

Two pixels per cell with "▀" (foreground = top pixel, background = bottom),
so a 6 x 4 sprite takes 6 columns and 2 rows. No face: colour carries the
state.
"""
from rich import text as rich_text

# . clear, B body, T body top, P bottom, L antenna light, S pole, F flag
BASE = [
    "..L.SF",
    "TTTTSF",
    "BBBBS.",
    "PPPPS.",
]
# down / not checked yet: the flag hangs low on the pole
LOWERED = [
    "..L...",
    "TTTT..",
    "BBBBSF",
    "PPPPSF",
]
POLE, FLAG = "#8a94a8", "#ff8fab"
# state -> body colours (top, main, bottom), antenna light, shape
LOOKS = {
    "busy": (("#7d90ba", "#6c7fa8", "#5a6c93"), "#98e2a0", BASE),
    "free": (("#72b98a", "#5fa577", "#4d8a62"), "#98e2a0", BASE),
    "stall": (("#d8b264", "#c9a04f", "#a8843d"), "#ffd27a", BASE),
    "fail": (("#d9737d", "#c8606b", "#a94e58"), "#e06c75", BASE),
    "off": (("#9ca1ad", "#8a8f9c", "#737885"), "#8a94a8", LOWERED),
}


def pixels(state):
    """Rows of colours (None = clear) for `state`."""
    (top, main, bottom), led, rows = LOOKS[state]
    colour = {"T": top, "B": main, "P": bottom, "L": led, "S": POLE, "F": FLAG}
    return [[colour.get(c) for c in row] for row in rows]


WIDTH, ROWS = 6, 2  # terminal cells


def render(state):
    """The sprite as ROWS lines of Rich Text; clear pixels show through."""
    px = pixels(state)
    lines = []
    for top, bottom in zip(px[0::2], px[1::2]):
        t = rich_text.Text()
        for a, b in zip(top, bottom):
            if a and b:
                t.append("▀", style=f"{a} on {b}")
            elif a or b:
                t.append("▀" if a else "▄", style=a or b)
            else:
                t.append(" ")
        lines.append(t)
    return lines


def card_state(r, gpu_full=False, claimed=False, now=None):
    """Which look a server card gets: busy, free, stall, fail or off.

    A recent failure wins over a full GPU or a claim: it is the one to act on.
    """
    st = r.get("status")
    if st in ("DOWN", "?", None):
        return "off"
    acts = r.get("acts") or []
    if acts:
        return "stall" if any(a.get("stall") for a in acts) else "busy"
    le = r.get("last_end") or {}
    if le.get("outcome") == "FAIL" and now is not None and (
            now - le.get("t", 0) < 6 * 3600):
        return "fail"
    return "busy" if gpu_full or claimed else "free"
