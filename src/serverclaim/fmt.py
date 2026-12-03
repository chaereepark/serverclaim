"""Small text helpers: durations, widths, escape stripping, styles."""
import re
import unicodedata

# pylint: enable=line-too-long

ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]|\[\d+(;\d+)*m")

STYLE = {
    "IDLE": "bold green",
    "SIM": "bold cyan",
    "TRAIN": "bold magenta",
    "EVAL": "bold bright_magenta",
    "DATA": "bold dark_orange",
    "JOB": "bold blue",
    "SIM+TRAIN": "bold red",
    "BUILD": "bold yellow",
    "DOWN": "bold red",
    "?": "dim"
}


def fmt_dur(sec):
    if sec is None:
        return "-"
    sec = int(sec)
    d, r = divmod(sec, 86400)
    h, r = divmod(r, 3600)
    m = r // 60
    if d:
        return f"{d}d{h:02d}h"
    if h:
        return f"{h}h{m:02d}m"
    return f"{m}m"


def clean(s):
    return ANSI_RE.sub("", s or "").strip()


def display_width(s):
    """Terminal columns of s (CJK wide characters count as two)."""
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in s)


def fit_width(text, width):
    """Cuts each line to `width` terminal columns, marking cuts with "…"."""
    out = []
    for line in text.splitlines():
        if display_width(line) <= width:
            out.append(line)
            continue
        cut, w = [], 0
        for c in line:
            cw = display_width(c)
            if w + cw > width - 1:
                break
            cut.append(c)
            w += cw
        out.append("".join(cut) + "…")
    return "\n".join(out)
