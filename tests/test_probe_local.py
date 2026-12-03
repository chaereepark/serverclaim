"""Runs the real probe script on this machine against processes it starts."""
import os
import subprocess
import time

import pytest

from serverclaim import probe

LOG_TAIL = 'echo "EVENT start"; printf "half\\tdone\\r\\n"; echo; exec sleep 30'


@pytest.fixture(name="jobs")
def fixture_jobs(tmp_path):
    procs = []

    def start(log, **env):
        with open(tmp_path / log, "w", encoding="utf-8") as out:
            procs.append(
                subprocess.Popen(["bash", "-c", LOG_TAIL],
                                 stdout=out,
                                 env={
                                     **os.environ,
                                     **env
                                 }))
        return procs[-1].pid

    yield start
    for p in procs:
        p.kill()
        p.wait()


def _rows(sections, name, pid):
    return [
        l.split("\t")
        for l in sections.get(name, [])
        if l.split("\t")[0] == str(pid)
    ]


def test_probe_reads_notes_cap_and_log_tail(env, jobs):
    cfg = env.load()
    old = jobs("old.log", SERVERMON_NOTE="old name\tnote", HARD_CAP_S="900")
    new = jobs("new.log", SERVERCLAIM_NOTE="x" * 200)
    time.sleep(0.3)  # let the logs be written
    sec = probe.parse(probe.run_probe(None, cfg["rules"]))
    assert _rows(sec, "NOTED", old) == [[str(old), "old namenote"]]
    assert _rows(sec, "NOTED", new) == [[str(new), "x" * 120]]
    (log,) = _rows(sec, "LOGS", old)
    assert log[2] == "900" and log[3].endswith("old.log")
    assert log[6:] == ["EVENT start", "halfdone"]
    (log,) = _rows(sec, "LOGS", new)
    assert log[2] == ""
