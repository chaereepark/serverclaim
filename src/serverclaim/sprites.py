"""The mascot as pixel art for the terminal, one look per server state.

Two pixels per cell with "▀" (foreground = top pixel, background = bottom),
so an 8 x 6 sprite takes 8 columns and 3 rows.
"""
from rich import text as rich_text

# . clear, B body, T body top, P front panel, K eye, M mouth, A antenna,
# L antenna light, D feet, S pole, F flag
BASE = [
    "...L..SF",
    ".TTTTTSF",
    ".T{e}T{e}TS.",
    ".B{m}BS.",
    ".BPPPBS.",
    "..D.D...",
]
# down / not checked yet: the flag hangs low on the pole
LOWERED = [
    "...L....",
    ".TTTTT..",
    ".T{e}T{e}TS.",
    ".B{m}BSF",
    ".BPPPBSF",
    "..D.D...",
]
EYES = {"open": "K", "closed": "P"}  # 1 px each
MOUTHS = {  # 3 px under the eyes
    "smile": "MMM",
    "small": "BMB",
    "none": "BBB",
    "wobbly": "MBM",
}
INK, LIMB, POLE, FLAG = "#1f2430", "#4a5468", "#8a94a8", "#ff8fab"
# state -> body colours (main, top, panel), antenna light, eyes, mouth, flag
LOOKS = {
    "busy": (
        ("#6c7fa8", "#7d90ba", "#5a6c93"), "#98e2a0", "open", "small", BASE),
    "free": (
        ("#5fa577", "#72b98a", "#4d8a62"), "#98e2a0", "open", "smile", BASE),
    "stall": (
        ("#c9a04f", "#d8b264", "#a8843d"), "#ffd27a", "closed", "none", BASE),
    "fail": (
        ("#c8606b", "#d9737d", "#a94e58"), "#e06c75", "open", "wobbly", BASE),
    "off": (
        ("#8a8f9c", "#9ca1ad", "#737885"), "#8a94a8", "open", "small", LOWERED),
}


def pixels(state):
    """Rows of colours (None = clear) for `state`."""
    body, led, eyes, mouth, rows = LOOKS[state]
    eye = EYES[eyes]
    colour = {
        "B": body[0],
        "T": body[1],
        "P": body[2],
        "K": INK,
        "M": INK,
        "A": LIMB,
        "L": led,
        "D": LIMB,
        "S": POLE,
        "F": FLAG,
    }
    out = []
    for row in rows:
        row = row.format(e=eye, m=MOUTHS[mouth])
        out.append([colour.get(c) for c in row])
    return out


WIDTH, ROWS = 8, 3  # terminal cells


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
