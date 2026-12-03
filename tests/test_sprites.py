"""Pixel mascot on dashboard cards."""
import asyncio
import io
import time

import pytest
from rich import console as rich_console

from conftest import result
from serverclaim import dashboard
from serverclaim import monitor
from serverclaim import sprites


@pytest.mark.parametrize("state", list(sprites.LOOKS))
def test_every_look_is_a_full_rectangle(state):
    px = sprites.pixels(state)
    assert len(px) == sprites.ROWS * 2
    assert all(len(row) == sprites.WIDTH for row in px)
    rows = sprites.render(state)
    assert len(rows) == sprites.ROWS
    assert all(r.cell_len == sprites.WIDTH for r in rows)


def test_card_states():
    now = time.time()
    job = dict(kind="TRAIN", what="x", pid=1, since=1)
    failed = dict(outcome="FAIL", t=now - 60)
    assert sprites.card_state(result(), now=now) == "free"
    assert sprites.card_state(result(), claimed=True, now=now) == "busy"
    assert sprites.card_state(result(), gpu_full=True, now=now) == "busy"
    assert sprites.card_state(result("TRAIN", [job]), now=now) == "busy"
    assert sprites.card_state(result("TRAIN", [dict(job, stall="quiet")]),
                              now=now) == "stall"
    assert sprites.card_state(result(last_end=failed), gpu_full=True,
                              now=now) == "fail"
    old = dict(failed, t=now - 7 * 3600)
    assert sprites.card_state(result(last_end=old), now=now) == "free"
    assert sprites.card_state(result("DOWN"), now=now) == "off"


def _card_text(env, monkeypatch, width, **top):
    monkeypatch.setattr(monitor.Monitor, "collect", lambda self, **kw: None)
    monkeypatch.setattr(monitor.Monitor, "reload", lambda self: False)
    cfg = env.load(**top)
    out = {}

    async def go():
        app = dashboard.ServerClaimApp(cfg)
        async with app.run_test(size=(width, 50)) as pilot:
            app.mon.results.update({n: result() for n in app.mon.names})
            app._tick()  # pylint: disable=protected-access
            await pilot.pause(0.1)
            con = rich_console.Console(file=io.StringIO(),
                                       width=app.cards["alpha"].size.width)
            con.print(app.cards["alpha"].render())
            out["text"] = con.file.getvalue()
            out["width"] = app.cards["alpha"].size.width

    asyncio.run(go())
    return out


def test_card_shows_the_mascot_when_wide(env, monkeypatch):
    out = _card_text(env, monkeypatch, 160)
    assert out["width"] - 4 >= 46 and "▀" in out["text"]


def test_mascot_can_be_turned_off(env, monkeypatch):
    out = _card_text(env, monkeypatch, 160, icons=False)
    assert "▀" not in out["text"] and "▄" not in out["text"]
