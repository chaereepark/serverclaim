"""Jobs found without a detect pattern (kind JOB)."""
from conftest import probe_raw
from serverclaim import analyze
from serverclaim import config
from serverclaim import monitor
from serverclaim import probe

ME = 1000


def test_noted_tree_counts_once_at_its_top(env):
    raw = probe_raw(procs=[(10, 1, ME, "me", 900, 0.0, "bash -c ./solve.sh"),
                           (11, 10, ME, "me", 890, 95.0, "./solver --mesh big"),
                           (12, 11, ME, "me", 880, 90.0, "./solver --worker")],
                    noted=[(10, "mesh sweep 3"), (11, "mesh sweep 3"),
                           (12, "mesh sweep 3")],
                    logs=[(10, 5, "", "/w/solve.log", "", "", "", "iter 4/10")])
    r = analyze.analyze(raw, env.load())
    assert r["status"] == "JOB"
    a = r["acts"][0]
    assert len(r["acts"]) == 1
    assert (a["pid"], a["what"], a["log"]) == (10, "mesh sweep 3",
                                               "/w/solve.log")


def test_noted_login_shell_and_matched_jobs_are_not_extra_jobs(env):
    raw = probe_raw(procs=[(20, 1, ME, "me", 9000, 0.0, "-bash"),
                           (21, 1, ME, "me", 600, 99.0, "python train_x.py")],
                    noted=[(20, "left over export"), (21, "x run")])
    r = analyze.analyze(raw, env.load())
    assert r["status"] == "TRAIN"
    assert [a["kind"] for a in r["acts"]] == ["TRAIN"]
    assert r["acts"][0]["what"] == "x run"


def test_gpu_process_of_any_name(env):
    raw = probe_raw(procs=[(30, 1, ME, "me", 300, 40.0, "./llama-server -m q4")
                          ],
                    gpus=[(0, "GPU-a", 80, 20000, 24000)],
                    gpuprocs=[(30, 15000, "GPU-a")])
    r = analyze.analyze(raw, env.load())
    assert r["status"] == "JOB" and r["acts"][0]["pid"] == 30


def test_long_cpu_heavy_python(env):
    cfg = env.load()
    busy = (40, 1, ME, "me", 1800, 97.0, "python3 analyze_bags.py --all")
    child = (41, 40, ME, "me", 1700, 95.0, "python3 analyze_bags.py --all")
    r = analyze.analyze(probe_raw(procs=[busy, child]), cfg)
    assert r["status"] == "JOB" and [a["pid"] for a in r["acts"]] == [40]
    short = (42, 1, ME, "me", 120, 99.0, "python3 quick.py")
    light = (43, 1, ME, "me", 9000, 3.0, "python3 server.py")
    assert analyze.analyze(probe_raw(procs=[short, light]),
                           cfg)["status"] == "IDLE"


def test_generic_cpu_rule_can_be_turned_off(env):
    cfg = env.load(rules={"detect": {"generic": {"cpu_match": ""}}})
    busy = (40, 1, ME, "me", 1800, 97.0, "python3 analyze_bags.py --all")
    assert analyze.analyze(probe_raw(procs=[busy]), cfg)["status"] == "IDLE"


def test_job_is_busy_for_claims():
    assert "JOB" in config.BUSY


def test_pipeline_helpers_and_idle_leftovers_are_not_jobs(env):
    note = "VLM eval zs"
    raw = probe_raw(procs=[(50, 1, ME, "me", 700, 0.0, "bash -c run"),
                           (51, 50, ME, "me", 700, 134.0, "python vlm_eval.py"),
                           (52, 50, ME, "me", 700, 0.0, "grep -E ^done"),
                           (53, 50, ME, "me", 700, 0.0, "tail -3"),
                           (60, 1, ME, "me", 779128, 0.0, "Xvfb :99")],
                    noted=[(51, note), (52, note), (53, note), (60, "old run")],
                    gpus=[(0, "GPU-a", 90, 20000, 24000)],
                    gpuprocs=[(51, 9000, "GPU-a")])
    r = analyze.analyze(raw, env.load())
    assert [(a["kind"], a["pid"]) for a in r["acts"]] == [("EVAL", 51)]


def test_recent_cpu_beats_lifetime_average(env):
    # busy for an hour, idle for the last 10 minutes: ps still says ~85%
    proc = (70, 1, ME, "me", 4200, 85.0, "python3 sweep.py")
    cfg = env.load()
    raw = probe_raw(procs=[proc], cput=[(70, 3600)])
    assert analyze.analyze(raw, cfg)["status"] == "JOB"  # no sample yet
    cfg["_cpu_prev"] = {"70": [3600, 3600]}
    r = analyze.analyze(raw, cfg)
    assert r["status"] == "IDLE"
    assert r["cpu_sample"] == {"70": [4200, 3600]}
    # and the other way round: started slow, busy now
    slow = (71, 1, ME, "me", 4200, 20.0, "python3 sweep.py")
    cfg["_cpu_prev"] = {"71": [3600, 300]}
    raw = probe_raw(procs=[slow], cput=[(71, 870)])
    assert analyze.analyze(raw, cfg)["status"] == "JOB"


def test_reused_pid_is_not_compared(env):
    cfg = env.load()
    cfg["_cpu_prev"] = {"72": [9000, 100]}  # older process with the same pid
    raw = probe_raw(procs=[(72, 1, ME, "me", 1200, 90.0, "python3 new.py")],
                    cput=[(72, 1080)])
    assert analyze.analyze(raw,
                           cfg)["status"] == "JOB"  # falls back to ps's 90%


def test_cpu_samples_kept_5_to_10_minutes():
    state = {}
    for t in (0, 60, 120, 300, 360, 600, 660):
        monitor.keep_cpu_sample(state, "h", {
            "checked": t,
            "cpu_sample": {
                "1": [t, t]
            }
        })
    assert [x[0] for x in state["_cpu"]["h"]] == [300, 600]
    assert "h" not in state  # never mixed into the last-result entry


def test_probe_lists_cpu_time(env):
    s = probe.probe_script(env.load()["rules"])
    assert 'ps -u "$(id -u)" -o pid=,times=' in s
