"""Renders docs/dashboard.gif: a walk through the dashboard on demo hosts.

    python tools/render_gif.py

Needs google-chrome (SVG -> PNG) and ffmpeg (PNG -> GIF) on PATH.
"""
import asyncio
import html
import pathlib
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import render_docs  # pylint: disable=wrong-import-position

DOCS = render_docs.DOCS
WIDTH = 1280  # px of the final GIF
CAPTION_H = 56

# (keys to press, caption, seconds on screen)
STEPS = [
    ([], "One card per server: what is being tested, progress, ETA, claim",
     2.2),
    (["right"], "Arrow keys move between servers", 0.9),
    (["enter"], "Enter: details of the running job, its progress and log", 2.4),
    (["escape", "right"], "gpu-2: last job FAILED; others now fill its GPUs",
     1.4),
    (["enter"], "The failed job's error line, read from its log", 2.2),
    (["escape", "right", "right"], "sim-2 is free", 0.9),
    (["c"], "c: hold a host by hand; agent sessions are told to ask you", 2.0),
    (["t"], "t: timeline 1h / 4h / 12h", 1.8),
]


async def shoot(cli, out):
    """Drives the dashboard and saves one SVG per step into `out`."""
    from serverclaim import dashboard as dash  # pylint: disable=import-outside-toplevel
    app = dash.ServerClaimApp(cli.load_cfg())
    async with app.run_test(size=(156, 50)) as pilot:
        await pilot.pause(2)
        list(app.cards.values())[0].focus()
        for i, (keys, _, _) in enumerate(STEPS):
            for k in keys:
                await pilot.press(k)
                await pilot.pause(0.3)
            await pilot.pause(0.8)
            app.save_screenshot(f"{i:02d}.svg", str(out))


def to_png(svg, png):
    """Draws the SVG under a caption bar; returns the content height.

    The window is taller than the content because headless Chrome's viewport
    is smaller than --window-size; the GIF is cropped back afterwards.
    """
    text = svg.read_text(encoding="utf-8")
    vb = re.search(r'viewBox="0 0 ([\d.]+) ([\d.]+)"', text)
    w, h = float(vb.group(1)), float(vb.group(2))
    img_h = round(WIDTH * h / w)
    caption = html.escape(STEPS[int(svg.stem)][1])
    page = svg.with_suffix(".html")
    page.write_text(
        "<!DOCTYPE html><html><body style='margin:0;background:#0c0c0c'>"
        f"<div style='height:{CAPTION_H}px;display:flex;align-items:center;"
        "padding-left:24px;font:600 22px system-ui,sans-serif;color:#e5e5e5;"
        f"background:#1a1d23'>{caption}</div>"
        f"<img src='{svg.name}' style='display:block;width:{WIDTH}px'>"
        "</body></html>",
        encoding="utf-8")
    subprocess.run([
        "google-chrome", "--headless", "--disable-gpu", "--hide-scrollbars",
        f"--window-size={WIDTH},{img_h + CAPTION_H + 200}",
        f"--screenshot={png}",
        page.as_uri()
    ],
                   check=True,
                   capture_output=True)
    return img_h + CAPTION_H


def to_gif(pngs, gif, height):
    lst = pngs[0].parent / "frames.txt"
    lines = []
    for png, (_, _, secs) in zip(pngs, STEPS):
        lines += [f"file '{png}'", f"duration {secs}"]
    lines.append(f"file '{pngs[-1]}'")  # concat needs the last one twice
    lst.write_text("\n".join(lines) + "\n", encoding="utf-8")
    subprocess.run([
        "ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0",
        "-i",
        str(lst), "-vf", f"crop={WIDTH}:{height}:0:0,split[a][b];"
        "[a]palettegen=stats_mode=full[p];[b][p]paletteuse", "-loop", "0",
        str(gif)
    ],
                   check=True)


def main():
    with tempfile.TemporaryDirectory() as tmp:
        cli = render_docs.setup(tmp)
        out = pathlib.Path(tmp) / "frames"
        out.mkdir()
        asyncio.run(shoot(cli, out))
        pngs, height = [], 0
        for svg in sorted(out.glob("*.svg")):
            png = svg.with_suffix(".png")
            height = max(height, to_png(svg, png))
            pngs.append(png)
        to_gif(pngs, DOCS / "dashboard.gif", height)
    print("wrote", DOCS / "dashboard.gif")


if __name__ == "__main__":
    main()
