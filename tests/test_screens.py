"""Notification titles, the dashboard's waiting line, doctor's summary."""
import asyncio
import pathlib

import pytest

from conftest import result
from serverclaim import dashboard
from serverclaim import doctor
from serverclaim import monitor
from serverclaim import notify


@pytest.mark.parametrize("event, head", [
    ({
        "outcome": "OK"
    }, "OK"),
    ({
        "outcome": "FAIL"
    }, "FAIL"),
    ({
        "new": "STALL"
    }, "STALL"),
    ({
        "old": "CLAIM",
        "new": "unused"
    }, "claim unused"),
    (None, ""),
])
def test_notification_headline(event, head):
    assert notify.headline(event) == head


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
def test_notification_icon(event, icon):
    path = pathlib.Path(notify.icon_for(event))
    assert path.name == f"{icon}.svg" and path.exists()


def test_doctor_summary():
    assert doctor.verdict([("ok", "a", "")]) == "all good"
    assert doctor.verdict([("ok", "a", ""),
                           ("FAIL", "b", "")]).startswith("1 to fix")
    assert "1 warning" in doctor.verdict([("warn", "a", "")])


def test_waiting_line_until_first_result(env, monkeypatch):
    monkeypatch.setattr(monitor.Monitor, "collect", lambda self, **kw: None)
    monkeypatch.setattr(monitor.Monitor, "reload", lambda self: False)
    cfg = env.load()

    def run(results, check):

        async def go():
            app = dashboard.ServerClaimApp(cfg)
            async with app.run_test(size=(160, 50)) as pilot:
                app.mon.results.update(results)
                app._tick()  # pylint: disable=protected-access
                await pilot.pause(0.1)
                check(app)

        asyncio.run(go())

    def waiting(app):
        box = app.query_one("#loading")
        assert box.display and not app.query_one("#cards").display
        assert "probing 4 servers" in str(box.render())

    def ready(app):
        assert not app.query_one("#loading").display
        assert app.query_one("#cards").display

    run({}, waiting)
    run({"alpha": result()}, ready)
