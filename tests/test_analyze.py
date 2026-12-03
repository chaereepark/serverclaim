"""analyze(): job classification, progress, stall and outcome rules."""
import conftest
from serverclaim import analyze

ME = 1000


def test_idle_host(env):
    cfg = env.load()
    r = analyze.analyze(
        conftest.probe_raw(procs=[(1, 0, 0, "root", 9999, 0.0, "/sbin/init")]),
        cfg)
    assert r["status"] == "IDLE" and not r["acts"]
    assert r["disks"] == [dict(mount="/home", size=900, avail=400)]


def test_train_job_with_note_progress_and_eta(env):
    cfg = env.load()
    raw = conftest.probe_raw(
        procs=[(100, 1, ME, "me", 600, 99.0,
                "python -u train_ppo.py --sigma 0.05"),
               (101, 100, ME, "me", 590, 50.0,
                "python -u train_ppo.py --sigma 0.05")],  # dataloader worker
        envs=[(100, "PPO ablation sigma 0.05", "")],
        logs=[(100, 5, "", "/runs/ppo.log", "", "", "",
               "step 300/1200 loss=0.1")])
    r = analyze.analyze(raw, cfg)
    assert r["status"] == "TRAIN"
    assert len(r["acts"]) == 1
    a = r["acts"][0]
    assert a["what"] == "PPO ablation sigma 0.05" and a["pid"] == 100 and a[
        "user"] == "me"
    p = a["progress"]
    assert (p["k"], p["n"]) == (300, 1200)
    assert p[
        "eta"] == 600 * 900 / 300  # since-based until the collector has a rate
    assert "stall" not in a


def test_unmatched_gpu_python_counts_as_training(env):
    cfg = env.load()
    raw = conftest.probe_raw(procs=[(200, 1, ME, "me", 100, 90.0,
                                     "python finetune_model.py")],
                             gpus=[(0, "GPU-a", 90, 20000, 24000)],
                             gpuprocs=[(200, 18000, "GPU-a")])
    r = analyze.analyze(raw, cfg)
    assert r["status"] == "TRAIN" and r["my_gpu_mem"] == 18000


def test_other_users_job_only_counts_in_team_mode(env, tmp_path):
    procs = [(300, 1, 1001, "alice", 100, 90.0, "python train_big.py")]
    cfg = env.load()
    assert analyze.analyze(conftest.probe_raw(procs=procs),
                           cfg)["status"] == "IDLE"
    cfg = env.load(mode="team",
                   team={
                       "cache_dir": str(tmp_path / "s"),
                       "users": ["alice"]
                   })
    r = analyze.analyze(conftest.probe_raw(procs=procs), cfg)
    assert r["status"] == "TRAIN" and r["acts"][0]["user"] == "alice"
    cfg = env.load(mode="team",
                   team={
                       "cache_dir": str(tmp_path / "s"),
                       "users": ["bob"]
                   })
    assert analyze.analyze(conftest.probe_raw(procs=procs),
                           cfg)["status"] == "IDLE"


def test_root_simulator_needs_sim_count_root(env):
    procs = [(400, 1, 0, "root", 300, 80.0, "gzserver hospital.world")]
    assert analyze.analyze(conftest.probe_raw(procs=procs),
                           env.load())["status"] == "IDLE"
    r = analyze.analyze(conftest.probe_raw(procs=procs),
                        env.load(rules={"detect": {
                            "sim_count_root": True
                        }}))
    assert r["status"] == "SIM" and "hospital" in r["acts"][0]["what"]


def test_sim_runner_progress_batch_and_heartbeat_stall(env):
    cfg = env.load(rules={"stall_minutes": {"SIM": 10}})
    raw = conftest.probe_raw(
        procs=[(500, 1, ME, "me", 3000, 1.0,
                "bash run_sim_test.sh run7 --world office"),
               (501, 500, ME, "me", 2900, 80.0, "gzserver office.world"),
               (490, 1, ME, "me", 20000, 0.1, "bash my_queue.sh")],
        logs=[(500, 30, "3600", "/tmp/run7.log", "abcdef123456", 900,
               "EVENT EXPLORE elapsed=1500", "EVENT EXPLORE elapsed=1500"),
              (490, 40, "", "/home/me/q.log", "", "", "", "starting run 7/12")])
    r = analyze.analyze(raw, cfg)
    assert len(r["acts"]) == 1
    a = r["acts"][0]
    assert r["status"] == "SIM"
    assert a["progress"]["phase"] == "EXPLORE" and a["progress"][
        "frac"] == 1500 / 3600
    assert a["batch"]["k"] == 7 and a["batch"]["n"] == 12
    assert a["cid"] == "abcdef123456"
    assert a["stall"].startswith("no run logs output for 15m")


def test_build_only_when_nothing_else_runs(env):
    cfg = env.load()
    build = (600, 1, ME, "me", 100, 50.0, "bazel build //nav:all")
    assert analyze.analyze(conftest.probe_raw(procs=[build]),
                           cfg)["status"] == "BUILD"
    both = [build, (601, 1, ME, "me", 100, 90.0, "python train_x.py")]
    assert analyze.analyze(conftest.probe_raw(procs=both),
                           cfg)["status"] == "TRAIN"


def test_stdout_stall_for_training(env):
    cfg = env.load(rules={"stall_minutes": {"TRAIN": 30}})
    raw = conftest.probe_raw(procs=[(700, 1, ME, "me", 7200, 99.0,
                                     "python train_x.py")],
                             logs=[(700, 2460, "", "/r.log", "", "", "",
                                    "epoch 3/50")])
    assert analyze.analyze(
        raw, cfg)["acts"][0]["stall"] == "no stdout output for 41m"


def test_stale_script_flagged(env):
    cfg = env.load()
    raw = conftest.probe_raw(procs=[(800, 1, ME, "me", 30 * 3600, 0.0,
                                     "python old_eval.py")])
    r = analyze.analyze(raw, cfg)
    assert [s["pid"] for s in r["stale"]] == [800]


def test_judge_last_match_wins():
    rules = {
        "outcome": {
            "fail": [
                "Traceback \\(most recent call last\\)", "^\\w*Error: ",
                "\\bKilled\\b"
            ],
            "ok": ["EVENT PASS", "(?i)\\btraining complete\\b"]
        }
    }
    assert analyze.judge(
        "step 3/20\nTraceback (most recent call last):\nRuntimeError: boom",
        rules) == ("FAIL", "RuntimeError: boom")
    assert analyze.judge("EVENT FAIL x\nEVENT PASS elapsed=3", rules)[0] == "OK"
    assert analyze.judge("Training complete!", rules)[0] == "OK"
    assert analyze.judge("EVENT PASS\nKilled", rules)[0] == "FAIL"
    assert analyze.judge("nothing useful", rules) == ("?", None)


def test_eval_and_data_jobs(env):
    cfg = env.load()

    def kind(cmd, gpu=True):
        raw = conftest.probe_raw(procs=[(70, 1, ME, "me", 900, 95.0, cmd)],
                                 gpus=[(0, "GPU-a", 90, 20000,
                                        24000)] if gpu else (),
                                 gpuprocs=[(70, 9000, "GPU-a")] if gpu else ())
        return analyze.analyze(raw, cfg)["status"]

    assert kind("python eval_policy.py --ckpt last") == "EVAL"
    assert kind("python -m pytest tests") == "EVAL"
    assert kind("python run_infer.py") == "EVAL"
    assert kind("python preprocess_bags.py", gpu=False) == "DATA"
    assert kind("python train_eval.py") == "TRAIN"  # train pattern wins
    assert kind("python latest.py") == "TRAIN"  # "test" only as a word
    assert kind("python serve.py") == "TRAIN"


def test_status_prefers_training_over_other_kinds(env):
    cfg = env.load()
    procs = [(80, 1, ME, "me", 900, 95.0, "python train_x.py"),
             (81, 1, ME, "me", 900, 95.0, "python preprocess.py"),
             (82, 1, ME, "me", 100, 50.0, "/usr/bin/gzserver w.world")]
    assert analyze.analyze(conftest.probe_raw(procs=procs),
                           cfg)["status"] == "TRAIN"
