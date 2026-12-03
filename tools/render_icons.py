"""Writes the notification icons in src/serverclaim/icons/: the logo mascot
without a face, coloured per result.

    python tools/render_icons.py
"""
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / "src/serverclaim/icons"
# README strip: (icon, label) in order
STRIP = [("ok", "job OK"), ("fail", "job FAIL"), ("stall", "stalled"),
         ("claim", "claim released")]
# body colours (main, top, front panel) per result
BLUE = ("#6c7fa8", "#7d90ba", "#5a6c93")
GREEN = ("#5fa577", "#72b98a", "#4d8a62")
RED = ("#c8606b", "#d9737d", "#a94e58")
AMBER = ("#c9a04f", "#d8b264", "#a8843d")
GRAY = ("#8a8f9c", "#9ca1ad", "#737885")

# no faces: the colour, antenna light and flag carry the result
LOOKS = {
    "serverclaim": dict(led="#98e2a0"),  # anything else
    "ok": dict(led="#98e2a0", body=GREEN),
    "fail": dict(led="#e06c75", body=RED),
    "stall": dict(led="#ffd27a", body=AMBER),
    "claim": dict(led="#8a94a8", flag="down", body=GRAY),  # flag lowered
}


def svg(led, flag="up", body=BLUE):
    if flag == "up":
        pole = ('<rect x="104" y="6" width="5" height="70" rx="2.5" '
                'fill="#8a94a8"/><path d="M109 8 Q124 4 136 12 Q124 20 109 22 '
                'Z" fill="#ff8fab"/>'
                '<path d="M96 68 Q104 62 106 54" stroke="#4a5468" '
                'stroke-width="7" stroke-linecap="round" fill="none"/>')
    else:
        # lowered: the flag hangs at the bottom of the pole
        pole = ('<rect x="104" y="44" width="5" height="70" rx="2.5" '
                'fill="#8a94a8"/><path d="M109 92 Q124 88 136 96 Q124 104 109 '
                '106 Z" fill="#c9a3b0"/>'
                '<path d="M96 68 Q104 62 106 54" stroke="#4a5468" '
                'stroke-width="7" stroke-linecap="round" fill="none"/>')
    # pylint: disable=line-too-long
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 160 160" width="160" height="160">
  <g transform="translate(14 14)">
    {pole}
    <rect x="22" y="112" width="20" height="10" rx="5" fill="#4a5468"/>
    <rect x="62" y="112" width="20" height="10" rx="5" fill="#4a5468"/>
    <path d="M8 70 Q-4 78 2 90" stroke="#4a5468" stroke-width="7" stroke-linecap="round" fill="none"/>
    <rect x="6" y="30" width="92" height="86" rx="20" fill="{body[0]}"/>
    <rect x="6" y="30" width="92" height="40" rx="20" fill="{body[1]}"/>
    <rect x="16" y="96" width="72" height="10" rx="5" fill="{body[2]}"/>
    <circle cx="24" cy="101" r="3" fill="{led}"/>
    <circle cx="34" cy="101" r="3" fill="#ffd27a"/>
    <rect x="50" y="16" width="4" height="16" rx="2" fill="#4a5468"/>
    <circle cx="52" cy="14" r="6" fill="{led}"/>
  </g>
</svg>
"""
    # pylint: enable=line-too-long


def strip():
    """docs/notify-icons.svg: the result icons side by side, labelled."""
    cells = []
    for i, (name, label) in enumerate(STRIP):
        inner = svg(**LOOKS[name]).split(">", 1)[1].rsplit("</svg>", 1)[0]
        cells.append(
            f'<g transform="translate({i * 150} 0)"><svg width="130" '
            f'height="130" viewBox="0 0 160 160">{inner}</svg>'
            f'<text x="65" y="150" text-anchor="middle">{label}</text></g>')
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 580 160" '
            'width="580" height="160" font-family="system-ui, sans-serif" '
            'font-size="15" font-weight="600" fill="#8b95a7">' +
            "".join(cells) + "</svg>\n")


def main():
    OUT.mkdir(exist_ok=True)
    for name, spec in LOOKS.items():
        (OUT / f"{name}.svg").write_text(svg(**spec), encoding="utf-8")
    (ROOT / "docs/notify-icons.svg").write_text(strip(), encoding="utf-8")
    print("wrote", ", ".join(f"{n}.svg" for n in LOOKS), "in", OUT,
          "and docs/notify-icons.svg")


if __name__ == "__main__":
    main()
