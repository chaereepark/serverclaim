"""Renders docs/dashboard.svg and docs/demo.svg from fictional demo hosts.

    python tools/render_docs.py

Nothing here touches real servers: the cache is filled by tools/demo_data.py
and the collector never runs (the cache is fresh, so readers don't probe).
"""
import asyncio
import contextlib
import html
import io
import os
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"


def setup(tmp):
    """Fills a demo cache under `tmp`; returns the serverclaim.cli module."""
    cache = pathlib.Path(tmp) / "cache"
    cache.mkdir()
    os.environ["SERVERCLAIM_CACHE"] = str(cache)
    os.environ["SERVERCLAIM_CONFIG"] = str(ROOT / "tools" / "demo_servers.json")
    os.environ["CLAUDE_CODE_SESSION_ID"] = "7c1e9a02-demo"
    subprocess.run(
        [sys.executable,
         str(ROOT / "tools" / "demo_data.py"),
         str(cache)],
        check=True)
    # Imported after the environment above is set.
    from serverclaim import cli  # pylint: disable=import-outside-toplevel
    from serverclaim import config  # pylint: disable=import-outside-toplevel
    config.use_cache(cache)
    return cli


def run(cli, argv):
    """Runs serverclaim in-process; returns (output lines, exit code)."""
    buf = io.StringIO()
    old = sys.argv
    sys.argv = ["serverclaim", *argv]
    try:
        with contextlib.redirect_stdout(buf):
            code = cli.main() or 0
    except SystemExit as e:
        code = e.code
    finally:
        sys.argv = old
    return buf.getvalue().rstrip("\n").splitlines(), code


async def dashboard():
    """Saves a screenshot of the dashboard as docs/dashboard.svg."""
    # Imported after setup() pointed serverclaim at the demo cache.
    from serverclaim import dashboard as dash  # pylint: disable=import-outside-toplevel
    app = dash.ServerClaimApp(dash.config.load_cfg())
    async with app.run_test(size=(156, 50)) as pilot:
        await pilot.pause(2)
        app.save_screenshot("dashboard.svg", str(DOCS))


# ---------- animated terminal ----------
W, LINE, TOP, LEFT, MAXCH = 1000, 19, 56, 22, 132
SCENE = 7.0
BG, FG, DIM, ACC = "#1e2127", "#d7dae0", "#7f848e", "#61afef"
OK, BAD, PROMPT = "#98c379", "#e06c75", "#c678dd"


def color(line):
    if line.startswith("$ "):
        return FG
    if " FAIL" in line or "exit 2" in line or "STALL" in line:
        return BAD
    if line.startswith(
        ("claimed", "server:", "IDLE", "MINE")) or "-> OK" in line:
        return OK
    if line.startswith(("checked", "idle:", "watching", "==", "  ")):
        return DIM
    return FG


def scene_lines(cli):
    brief, _ = run(cli, ["--brief", "--short", "--max-age", "999999"])
    st_free, c1 = run(cli, ["status", "sim-2"])
    st_busy, c2 = run(cli, ["status", "gpu-1"])
    return [
        ["$ serverclaim --brief --short", *brief],
        [
            "$ serverclaim status sim-2; echo \"exit $?\"", *st_free,
            f"exit {c1}", "$ serverclaim status gpu-1; echo \"exit $?\"",
            *st_busy, f"exit {c2}",
            "$ serverclaim claim gpu-1 \"my experiment\"",
            "gpu-1 is busy (TRAIN: detector fine-tune, 8xGPU, lr 2e-4)",
            "exit 1"
        ],
        [
            "$ serverclaim wait train --claim \"ranker retrain, lr 1e-4\"     #"
            " run in the background",
            "20:41 waiting for a train server: queue position 1/1;"
            " workstation: TRAIN (PPO reward ablation, sigma=0.05); "
            "gpu-1: TRAIN (detector fine-tune, 8xGPU, lr 2e-4); gpu-2: all"
            " GPUs used by others",
            "21:38 waiting for a train server: queue position 1/1; gpu-1:"
            " TRAIN (detector fine-tune, 8xGPU, lr 2e-4); "
            "gpu-2: all GPUs used by others",
            "claimed workstation for claude-7c1e9a02: ranker retrain, lr 1e-4"
            " (expires in 12h, auto-release when the job "
            "ends, released if nothing starts within 30 min)",
            "server: workstation"
        ],
        [
            "$ SERVERCLAIM_NOTE=\"ranker retrain, lr 1e-4\" nohup python"
            " train_ranker.py > ranker.log 2>&1 &",
            "$ serverclaim watch workstation                                  #"
            " run in the background", "watching workstation (TRAIN)",
            "[serverclaim] workstation: TRAIN \"ranker retrain, lr 1e-4\" ended"
            " after 1h12m -> FAIL "
            "(torch.OutOfMemoryError: CUDA out of memory)  log:"
            " /home/me/ranker.log", "exit 2",
            "$ serverclaim log workstation -n 3",
            "== workstation: last job \"ranker retrain, lr 1e-4\" (FAIL) "
            " /home/me/ranker.log", "  step 1890/4000 loss=0.412",
            "  File \"train_ranker.py\", line 88, in <module>",
            "torch.OutOfMemoryError: CUDA out of memory. Tried to allocate"
            " 2.00 GiB"
        ],
    ]


def demo_svg(scenes):
    """Returns an animated terminal SVG; each scene shows for SCENE s."""
    total = SCENE * len(scenes)
    n_lines = max(len(s) for s in scenes)
    height = TOP + n_lines * LINE + 24
    css, body = [], []
    uid = 0
    for i, lines in enumerate(scenes):
        start = i * SCENE
        t, prev_cmd = start + 0.2, False
        for j, line in enumerate(lines):
            text = line if len(line) <= MAXCH else line[:MAXCH - 1] + "…"
            is_cmd = line.startswith("$ ")
            t += (0.9 if is_cmd and j else 0.5) if is_cmd or prev_cmd else 0.12
            prev_cmd = is_cmd
            on, off = t / total * 100, (start + SCENE - 0.15) / total * 100
            uid += 1
            css.append(f"#l{uid}{{animation:k{uid} {total}s infinite}}"
                       f"@keyframes k{uid}{{0%,{on - 0.01:.3f}%{{opacity:0}}"
                       f"{on:.3f}%,{off:.3f}%{{opacity:1}}"
                       f"{off + 0.01:.3f}%,100%{{opacity:0}}}}")
            y = TOP + j * LINE
            if is_cmd:
                body.append(f'<text id="l{uid}" x="{LEFT}" y="{y}" fill="{FG}">'
                            f'<tspan fill="{PROMPT}">$</tspan>'
                            f"{html.escape(text[1:])}</text>")
            else:
                body.append(f'<text id="l{uid}" x="{LEFT}" y="{y}"'
                            f' fill="{color(line)}">{html.escape(text)}</text>')
    font = "ui-monospace, 'DejaVu Sans Mono', Menlo, Consolas, monospace"
    dots = "".join(f'<circle cx="{x}" cy="20" r="6" fill="{c}"/>'
                   for x, c in ((24, "#e06c75"), (44, "#e5c07b"), (64,
                                                                   "#98c379")))
    return "\n".join([
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {height}"'
        f' width="{W}" height="{height}" font-family="{font}"'
        ' font-size="12">',
        f"<style>text{{opacity:0;white-space:pre}}{''.join(css)}</style>",
        f'<rect width="{W}" height="{height}" rx="12" fill="{BG}"/>',
        dots,
        f'<text x="{W / 2}" y="24" fill="{DIM}" text-anchor="middle"'
        ' style="opacity:1">serverclaim (demo hosts)</text>',
        *body,
        "</svg>",
        "",
    ])


def main():
    DOCS.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        cli = setup(tmp)
        asyncio.run(dashboard())
        (DOCS / "demo.svg").write_text(demo_svg(scene_lines(cli)),
                                       encoding="utf-8")
    print("wrote", DOCS / "dashboard.svg", DOCS / "demo.svg")


if __name__ == "__main__":
    main()
