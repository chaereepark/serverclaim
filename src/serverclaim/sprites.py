"""The mascot as pixel art for the terminal, one look per server state.

Two pixels per cell with "▀" (foreground = top pixel, background = bottom),
so a 16 x 12 sprite takes 16 columns and 6 rows.
"""
from rich import text as rich_text

# . clear, B body, T body top, P front panel, K eye, W eye shine, M mouth,
# C cheek, A antenna, L antenna light, D limbs, S pole, F flag
BASE = [
    "......L......SFF",
    "......A......SFF",
    "..TTTTTTTTT..S..",
    ".TTTTTTTTTTT.S..",
    ".TT{e1}TTT{e1}TTDS..",
    ".TT{e2}TTT{e2}TT.S..",
    ".BBBBBBBBBBB.S..",
    ".BCB{m}BCB.S..",
    "DBBBBBBBBBBB.S..",
    ".BPPPPPPPPPB....",
    ".BBBBBBBBBBB....",
    "..DD.....DD.....",
]
# claim released: the flag hangs low on the pole
LOWERED = [
    "......L.........",
    "......A.........",
    "..TTTTTTTTT.....",
    ".TTTTTTTTTTT.S..",
    ".TT{e1}TTT{e1}TTDS..",
    ".TT{e2}TTT{e2}TT.S..",
    ".BBBBBBBBBBB.S..",
    ".BCB{m}BCB.S..",
    "DBBBBBBBBBBB.SFF",
    ".BPPPPPPPPPB.SFF",
    ".BBBBBBBBBBB.S..",
    "..DD.....DD.....",
]
EYES = {  # (row 1, row 2), 2 px each
    "open": ("KW", "KK"),
    "happy": ("KK", "TT"),
    "x": ("KT", "TK"),
    "sleepy": ("TT", "KK"),
}
MOUTHS = {  # 5 px under the eyes
    "smile": "BMMMB",
    "flat": "BMMMB",
    "small": "BBMBB",
    "wobbly": "MBMBM",
}
INK, SHINE, LIMB, POLE, FLAG, CHEEK = ("#1f2430", "#ffffff", "#4a5468",
                                       "#8a94a8", "#ff8fab", "#e58aa3")
# state -> body colours (main, top, panel), antenna light, eyes, mouth, flag
LOOKS = {
    "busy": (
        ("#6c7fa8", "#7d90ba", "#5a6c93"), "#98e2a0", "open", "smile", BASE),
    "free": (
        ("#5fa577", "#72b98a", "#4d8a62"), "#98e2a0", "happy", "smile", BASE),
    "stall": (
        ("#c9a04f", "#d8b264", "#a8843d"), "#ffd27a", "sleepy", "small", BASE),
    "fail": (("#c8606b", "#d9737d", "#a94e58"), "#e06c75", "x", "wobbly", BASE),
    "off": (
        ("#8a8f9c", "#9ca1ad", "#737885"), "#8a94a8", "open", "flat", LOWERED),
}


def pixels(state):
    """Rows of colours (None = clear) for `state`."""
    body, led, eyes, mouth, rows = LOOKS[state]
    e1, e2 = EYES[eyes]
    colour = {
        "B": body[0],
        "T": body[1],
        "P": body[2],
        "K": INK,
        "W": SHINE,
        "M": INK,
        "C": CHEEK,
        "A": LIMB,
        "L": led,
        "D": LIMB,
        "S": POLE,
        "F": FLAG,
    }
    out = []
    for row in rows:
        row = row.format(e1=e1, e2=e2, m=MOUTHS[mouth])
        out.append([colour.get(c) for c in row])
    return out


WIDTH, ROWS = 16, 6  # terminal cells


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
