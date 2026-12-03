"""Mascot: notification icons, card faces, loading screen, doctor verdict."""
import asyncio
import io
import pathlib
import time

import pytest
from rich import console as rich_console

from conftest import result
from serverclaim import dashboard
from serverclaim import doctor
from serverclaim import mascot
from serverclaim import monitor


@pytest.mark.parametrize("event, icon", [
    ({
        "outcome": "OK"
    }, "ok"),
    ({
        "outcome": "FAIL"
    }, "fail"),
    ({
        "outcome": "?"
    }, "serverclaim"),
    ({
        "new": "STALL"
    }, "stall"),
    ({
        "old": "CLAIM",
        "new": "unused"
    }, "claim"),
    (None, "serverclaim"),
])
def test_icon_per_event(event, icon):
    path = pathlib.Path(mascot.icon_for(event))
    assert path.name == f"{icon}.svg" and path.exists()


def test_card_moods():
    busy = dict(kind="TRAIN", what="x", pid=1, since=1)
    assert mascot.card_mood(result()) == "free"
    assert mascot.card_mood(result("TRAIN", [busy])) == "busy"
    assert mascot.card_mood(result("TRAIN",
                                   [dict(busy, stall="no output")])) == "stall"
    assert mascot.card_mood(result(), gpu_full=True) == "full"
    assert mascot.card_mood(result("DOWN")) == "down"
    assert mascot.card_mood(result("?")) == "unknown"
    failed = dict(outcome="FAIL", t=time.time() - 60)
    assert mascot.card_mood(result(last_end=failed)) == "fail"
    old = dict(failed, t=time.time() - 7 * 3600)  # the card no longer shows it
    assert mascot.card_mood(result(last_end=old)) == "free"


def test_faces_are_one_cell_per_character():
    for face in mascot.FACES.values():
        assert all(dashboard.rich_text.Text(c).cell_len == 1 for c in face)


def test_doctor_verdict():
    assert "all good" in doctor.verdict([("ok", "a", "")])
    assert "1 to fix" in doctor.verdict([("ok", "a", ""), ("FAIL", "b", "")])
    assert "1 warning" in doctor.verdict([("warn", "a", "")])


def _run_app(cfg, results, check):

    async def go():
        app = dashboard.ServerClaimApp(cfg)
        async with app.run_test(size=(160, 50)) as pilot:
            app.mon.results.update(results)
            app._tick()  # pylint: disable=protected-access
            await pilot.pause(0.1)
            check(app)

    asyncio.run(go())


@pytest.fixture(name="no_probe")
def fixture_no_probe(monkeypatch):
    monkeypatch.setattr(monitor.Monitor, "collect", lambda self, **kw: None)
    monkeypatch.setattr(monitor.Monitor, "reload", lambda self: False)


def test_loading_until_first_result(env, no_probe):
    del no_probe
    cfg = env.load()

    def waiting(app):
        assert app.query_one("#loading").display
        assert not app.query_one("#cards").display
        assert "probing 4 servers" in str(app.query_one("#loading").render())

    _run_app(cfg, {}, waiting)

    def ready(app):
        assert not app.query_one("#loading").display
        assert app.query_one("#cards").display

    _run_app(cfg, {"alpha": result()}, ready)


def test_card_face_can_be_turned_off(env, no_probe):
    del no_probe
    for faces in (True, False):
        cfg = env.load(faces=faces)

        def check(app, faces=faces):
            con = rich_console.Console(file=io.StringIO(), width=60)
            con.print(app.cards["alpha"].render())
            text = con.file.getvalue()
            assert (mascot.FACES["free"] in text) == faces

        _run_app(cfg, {n: result() for n in ("alpha", "beta")}, check)
