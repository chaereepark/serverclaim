"""Writes fictional demo hosts into a cache for the README images.

    python tools/demo_data.py <cache dir>
"""
import json
import pathlib
import random
import sys
import time

C = pathlib.Path(sys.argv[1])
now = time.time()
random.seed(7)


def gpus(n, total, busy, users):
    return [
        dict(idx=i,
             util=(random.randint(70, 99) if i < busy else 0),
             used=(int(total * 0.8) if i < busy else 300),
             total=total,
             users=(users if i < busy else [])) for i in range(n)
    ]


def base(load, ncpu, mem, gl, disk=(900, 400)):
    return dict(
        me="me",
        load=load,
        ncpu=ncpu,
        mem_total=128000,
        mem_avail=mem,
        disks=[dict(mount="/", size=disk[0], avail=disk[1])],
        gpus=gl,
        busy_gpus=sum(1 for g in gl if g["util"] > 10),
        my_gpu_mem=sum(g["used"] for g in gl if "me" in g["users"]),
        other_gpu_mem=sum(
            g["used"] for g in gl if g["users"] and "me" not in g["users"]),
        stale=[],
        zombies=0,
        gpu_procs=[],
        top=[],
        checked=now)


R = {}
R["workstation"] = dict(base(3.1, 16, 41000, gpus(1, 32000, 1, ["me"])),
                        status="TRAIN",
                        state_since=now - 2 * 3600,
                        acts=[
                            dict(kind="TRAIN",
                                 what="PPO reward ablation, sigma=0.05",
                                 note="PPO reward ablation, sigma=0.05",
                                 cmd="train_ppo.py --sigma 0.05",
                                 since=7200,
                                 pid=48211,
                                 log="/home/me/runs/ppo_s005.log",
                                 out_age=12,
                                 progress=dict(
                                     k=1340,
                                     n=2000,
                                     frac=0.67,
                                     eta=3480,
                                     line="step 1340/2000 reward=0.71"))
                        ])
R["gpu-1"] = dict(base(22.0, 64, 60000, gpus(8, 81920, 8, ["me"])),
                  status="TRAIN",
                  state_since=now - 9 * 3600,
                  acts=[
                      dict(kind="TRAIN",
                           what="detector fine-tune, 8xGPU, lr 2e-4",
                           note="detector fine-tune, 8xGPU, lr 2e-4",
                           cmd="torchrun train_det.py",
                           since=32400,
                           pid=9921,
                           log="/home/me/det/ft.log",
                           out_age=2460,
                           stall="no stdout output for 41m",
                           progress=dict(k=31,
                                         n=50,
                                         frac=0.62,
                                         eta=19800,
                                         line="epoch 31/50"))
                  ])
R["gpu-2"] = dict(base(30.2, 64, 40000, gpus(8, 81920, 8, ["alice"])),
                  status="IDLE",
                  state_since=now - 3 * 3600,
                  acts=[],
                  last_end=dict(
                      t=now - 2400,
                      old="TRAIN",
                      what="tokenizer sweep v3",
                      outcome="FAIL",
                      why="torch.OutOfMemoryError: CUDA out of memory",
                      log="/home/me/tok/v3.log",
                      dur=5400))
R["sim-1"] = dict(base(11.5, 20, 70000, gpus(2, 24000, 1, ["me"])),
                  status="SIM",
                  state_since=now - 5 * 3600,
                  acts=[
                      dict(
                          kind="SIM",
                          what="nav regression, hospital world, branch fix-gap",
                          note="nav regression, hospital world, branch fix-gap",
                          cmd="run_sim_test.sh · sim_world · world=hospital",
                          since=1500,
                          run_since=1500,
                          pid=7710,
                          log="/tmp/sim/run.log",
                          out_age=30,
                          progress=dict(phase="EXPLORE",
                                        elapsed=1500,
                                        cap=3600,
                                        frac=0.42),
                          run_eta=900,
                          run_typical=2400,
                          batch=dict(k=7, n=12, src="queue.sh"),
                          batch_eta=12900)
                  ],
                  code=dict(diff=[]))
R["sim-2"] = dict(base(0.4, 20, 100000, gpus(2, 24000, 0, [])),
                  status="IDLE",
                  state_since=now - 1800,
                  acts=[],
                  code=dict(diff=[
                      dict(key="sim runner",
                           mine="3fa9c01b77e2",
                           others={
                               "sim-1": "a41d0e9c5b13",
                               "sim-3": "a41d0e9c5b13"
                           })
                  ]),
                  last_end=dict(t=now - 1800,
                                old="SIM",
                                what="nav regression, office world",
                                outcome="OK",
                                why="EVENT PASS elapsed=2310",
                                dur=2400))
R["sim-3"] = dict(base(0.2, 16, 90000, gpus(1, 24000, 0, []), disk=(500, 18)),
                  status="IDLE",
                  state_since=now - 600,
                  acts=[])
json.dump(dict(t=now, results=R), open(C / "latest.json", "w",
                                       encoding="utf-8"))
claims = {
    "sim-3":
        dict(by="claude-3b8f2d10",
             owner="other-session",
             note="mapping smoke test, warehouse world",
             t=now - 240,
             expires=now + 12 * 3600,
             auto=True,
             start_by=now + 1560)
}
json.dump(claims, open(C / "claims.json", "w", encoding="utf-8"))
json.dump(
    {
        "w1":
            dict(kind="train",
                 t=now - 300,
                 by="claude-a02f",
                 note="ranker retrain",
                 host="nohost",
                 pid=1)
    }, open(C / "waiters.json", "w", encoding="utf-8"))
pat = {
    "workstation": ["IDLE"] * 20 + ["TRAIN"] * 52,
    "gpu-1": ["TRAIN"] * 72,
    "gpu-2": ["TRAIN"] * 40 + ["IDLE"] * 32,
    "sim-1": ["IDLE"] * 10 + ["SIM"] * 30 + ["IDLE"] * 4 + ["SIM"] * 28,
    "sim-2": ["SIM"] * 55 + ["IDLE"] * 17,
    "sim-3": ["IDLE"] * 30 + ["SIM"] * 20 + ["IDLE"] * 22
}
with open(C / "history.jsonl", "w", encoding="utf-8") as f:
    for name, sts in pat.items():
        for i, st in enumerate(sts):
            t = now - 12 * 3600 + i * 600
            for j in range(10):
                f.write(
                    json.dumps(
                        dict(t=t + j * 60,
                             name=name,
                             st=st,
                             cpu=random.random() * 0.6,
                             mem=0.3 + random.random() * 0.3,
                             gpu=random.randint(0, 90) if st != "IDLE" else 0))
                    + "\n")
ev = [
    dict(t=now - 1800,
         name="sim-2",
         old="SIM",
         new="IDLE",
         dur=2400,
         what="nav regression, office world",
         outcome="OK"),
    dict(t=now - 2400,
         name="gpu-2",
         old="TRAIN",
         new="IDLE",
         dur=5400,
         what="tokenizer sweep v3",
         outcome="FAIL",
         why="torch.OutOfMemoryError: CUDA out of memory"),
    dict(t=now - 2460 + 2460 - 60,
         name="gpu-1",
         old="TRAIN",
         new="STALL",
         dur=32000,
         what="detector fine-tune",
         why="no stdout output for 41m"),
    dict(t=now - 240,
         name="sim-3",
         old="CLAIM",
         new="claimed",
         dur=0,
         note="claude-3b8f2d10: mapping smoke test, warehouse world")
]
with open(C / "events.jsonl", "w", encoding="utf-8") as f:
    for e in sorted(ev, key=lambda e: e["t"]):
        f.write(json.dumps(e) + "\n")
