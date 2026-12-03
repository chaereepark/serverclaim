# Configuration

[← README](../README.md)

## Files

| File | Contents | In git |
|---|---|---|
| `~/.config/serverclaim/servers.json` | Mode, hosts, aliases, ranks, notes | no |
| `src/serverclaim/rules.default.json` | Generic detection patterns, outcome patterns, stall limits, notifications | yes |
| `~/.config/serverclaim/rules.json` | Only the parts you want to change (dicts merge by key, lists replace) | no |
| `src/serverclaim/examples/rules.gazebo-ros.json` | A complete override for a ROS + Gazebo lab: root-owned simulators in Docker, runner scripts, heartbeat logs, a second disk | yes |

Lookup order for `servers.json`: `--config`, `$SERVERCLAIM_CONFIG`, `~/.config/serverclaim/servers.json`. The cache lives in `~/.cache/serverclaim/` (`$SERVERCLAIM_CACHE` overrides it, also in team mode).

## servers.json

```json
{
  "mode": "personal",
  "servers": [
    {"name": "workstation", "host": null, "aliases": ["ws"], "sim_rank": 2, "train_rank": 2},
    {"name": "gpu-1", "host": "me@gpu-1.lab", "aliases": ["g1"], "train_rank": 1, "train_note": "8x A100"},
    {"name": "sim-1", "host": "me@sim-1.lab", "aliases": ["s1"], "sim_rank": 1}
  ]
}
```

`host: null` is the local machine. `sim_rank` / `train_rank` decide which host `pick` and `wait` prefer (lower first); a host without one is never offered for that kind of job.

The dashboard shows a small face next to each card's status (`(^ω^)` free, `(-ω-)zz` stalled, `(;ω;)` last job failed). Turn it off with `"faces": false` at the top level of `servers.json`.

## rules.json

The defaults recognise common simulators (`gzserver`, `gz sim`, Isaac Sim, CARLA, Webots) and training launchers (`train*.py`, `torchrun`, `deepspeed`, `accelerate launch`, …). Anything specific to your lab goes in `rules.json`:

```json
{
  "detect": {"train": ["(^|[\\s/])\\w*train\\w*\\.py", "my_driver\\.py"],
             "runner": "\\b(run_(sim|eval)\\S*\\.sh)"},
  "outcome": {"fail": ["EVENT FAIL", "Traceback \\(most recent call last\\)"], "ok": ["EVENT PASS"]},
  "stall_minutes": {"SIM": 10, "TRAIN": 30},
  "disk_paths": ["$HOME", "/data"],
  "claim": {"start_grace_minutes": 30},
  "code": {"every_minutes": 10, "items": [
    {"label": "nav repo", "path": "~/src/nav"},
    {"label": "sim runner", "path": "~/snap/*@*/run_sim.sh", "container": "sim", "servers": ["s1", "s2"]}
  ]},
  "notify": {"cmd": "notify-send serverclaim \"$SERVERCLAIM_TEXT\""}
}
```

To start from the Gazebo example: `cp src/serverclaim/examples/rules.gazebo-ros.json ~/.config/serverclaim/rules.json`.

**Notifications.** `notify.desktop` (default on) shows a desktop notification through `notify-send`, with the mascot's face for OK, FAIL, stall or a released claim. `notify.cmd` (empty = off) is a shell command the collector runs on every job end, stall and unused claim, with the message in `$SERVERCLAIM_TEXT` and the event as JSON in `$SERVERCLAIM_EVENT`.

## Personal or team mode

| | `personal` (default) | `team` |
|---|---|---|
| Whose jobs count | your uid only; others appear in the GPU columns | every user in `team.users` (`"*"` = all) |
| Cache, claims, queue | `~/.cache/serverclaim/` | `team.cache_dir`, a directory every member can write (e.g. NFS) |
| Claim owner shown as | `claude-3b8f2d10` | `alice/claude-3b8f2d10` |
| Collector | your cron | one cron on one machine is enough; others only read |

```sh
serverclaim mode                                             # print the current mode
serverclaim mode team --cache-dir /shared/serverclaim --users alice,bob
serverclaim mode personal                                    # back; the team cache is left alone
```

## Detection rules

- **SIM**: a simulator from `detect.sim` (root-owned ones count only when `sim_count_root` is true, for simulators in containers) or a runner script matching `detect.runner`. Progress is the last `EVENT <phase> elapsed=<s>` line on the runner's stdout against `HARD_CAP_S`. Run ETA uses the median length of recent finished runs on that host; batch ETA uses `run k/N` printed by a queue script.
- **JOB** (no pattern needed): the top of a process tree started with `SERVERCLAIM_NOTE` (pipeline helpers such as `| grep | tail` and idle leftovers are skipped), any other process using more than `gpu_train_min_mb` of GPU memory, or an interpreter matching `detect.generic.cpu_match` running for `min_minutes` and using ≥ `cpu_min` % CPU over the last 5–10 minutes. Set `cpu_match` to `""` to turn the last one off.
- **TRAIN**: `train*.py`, `*_train*.py`, `torchrun`, `deepspeed`, `accelerate launch`, … or any of your python processes using more than 1 GB of GPU memory. Progress is the last `epoch|step|iter k/N` on stdout; ETA from the rate over the last 30 minutes.
- **BUILD**: `bazel build|run|test`, `docker build`, shown only when nothing else runs.
- **STALL**: no output for `stall_minutes`. For SIM, set `sim_heartbeat` (e.g. `/tmp/simrun_*.log`, read inside the container) when runners print little; the newest matching file is the heartbeat. Empty by default.
- **Outcome**: when a job disappears, its log tail is read again (`docker exec` for container jobs) and the last line matching `outcome.fail` or `outcome.ok` decides. A training run that reached `k == N` counts as OK.
- **STALE**: your scripts alive for `stale_hours` that stopped writing or use ~0% CPU.
- In personal mode only your own uid counts as a job; other users show up in the GPU columns. Team mode counts the users in `team.users`.
