"""Writes the notification icons in src/serverclaim/icons/ from the logo mascot.

    python tools/render_icons.py
"""
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / "src/serverclaim/icons"
# README strip: (icon, label) in order
STRIP = [("ok", "job OK"), ("fail", "job FAIL"), ("stall", "stalled"),
         ("claim", "claim released")]
INK = "#1f2430"

EYES_OPEN = (f'<ellipse cx="36" cy="58" rx="7" ry="9" fill="{INK}"/>'
             f'<ellipse cx="68" cy="58" rx="7" ry="9" fill="{INK}"/>'
             '<circle cx="38.5" cy="54.5" r="2.6" fill="#fff"/>'
             '<circle cx="70.5" cy="54.5" r="2.6" fill="#fff"/>')
SMILE = (f'<path d="M45 72 Q52 80 59 72" stroke="{INK}" stroke-width="3.5" '
         'stroke-linecap="round" fill="none"/>')
CHEEKS = ('<ellipse cx="24" cy="74" rx="7" ry="4" fill="#ff8fab" '
          'opacity="0.75"/><ellipse cx="80" cy="74" rx="7" ry="4" '
          'fill="#ff8fab" opacity="0.75"/>')
# body colours (main, top, front panel) per result
BLUE = ("#6c7fa8", "#7d90ba", "#5a6c93")
GREEN = ("#5fa577", "#72b98a", "#4d8a62")
RED = ("#c8606b", "#d9737d", "#a94e58")
AMBER = ("#c9a04f", "#d8b264", "#a8843d")
GRAY = ("#8a8f9c", "#9ca1ad", "#737885")
LINE = f'stroke="{INK}" stroke-width="4" stroke-linecap="round" fill="none"'

FACES = {
    # the app icon
    "serverclaim":
        dict(face=EYES_OPEN + SMILE + CHEEKS, led="#98e2a0"),
    # job ended OK: happy closed eyes, big smile
    "ok":
        dict(face=(f'<path d="M29 60 Q36 50 43 60" {LINE}/>'
                   f'<path d="M61 60 Q68 50 75 60" {LINE}/>'
                   f'<path d="M42 70 Q52 84 62 70 Z" fill="{INK}"/>' + CHEEKS),
             led="#98e2a0",
             body=GREEN),
    # job FAILED: X eyes, wobbly mouth, sweat drop
    "fail":
        dict(face=(f'<path d="M30 52 L42 64 M42 52 L30 64" {LINE}/>'
                   f'<path d="M62 52 L74 64 M74 52 L62 64" {LINE}/>'
                   f'<path d="M43 76 Q47 72 52 76 Q57 80 61 76" {LINE}/>'
                   '<path d="M16 38 Q21 46 16 50 Q11 46 16 38 Z" '
                   'fill="#8fd3ff"/>'),
             led="#e06c75",
             body=RED),
    # job STALLED: sleepy eyes, small mouth, z z
    "stall":
        dict(face=(f'<path d="M30 60 L42 60" {LINE}/>'
                   f'<path d="M62 60 L74 60" {LINE}/>'
                   f'<ellipse cx="52" cy="75" rx="4" ry="3" fill="{INK}"/>'
                   '<text x="0" y="22" font-family="sans-serif" '
                   'font-weight="800" font-size="16" fill="#ffd27a">z'
                   '<tspan dx="1" dy="-8" font-size="12">z</tspan></text>'),
             led="#ffd27a",
             body=AMBER),
    # claim released / unused: neutral face, flag lowered
    "claim":
        dict(face=EYES_OPEN + f'<path d="M45 75 L59 75" {LINE}/>',
             led="#8a94a8",
             flag="down",
             body=GRAY),
}


def svg(face, led, flag="up", body=BLUE):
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
    {face}
  </g>
</svg>
"""
    # pylint: enable=line-too-long


def strip():
    """docs/notify-icons.svg: the result icons side by side, labelled."""
    cells = []
    for i, (name, label) in enumerate(STRIP):
        inner = svg(**FACES[name]).split(">", 1)[1].rsplit("</svg>", 1)[0]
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
    for name, spec in FACES.items():
        (OUT / f"{name}.svg").write_text(svg(**spec), encoding="utf-8")
    (ROOT / "docs/notify-icons.svg").write_text(strip(), encoding="utf-8")
    print("wrote", ", ".join(f"{n}.svg" for n in FACES), "in", OUT,
          "and docs/notify-icons.svg")


if __name__ == "__main__":
    main()
